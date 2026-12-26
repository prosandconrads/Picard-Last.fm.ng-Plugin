import math
import os
import re
import tempfile

try:
    from configparser import (
        ConfigParser,
        Error as ConfigError,
        NoOptionError,
        NoSectionError,
    )
except ImportError:
    from .vendor.configparser import (
        ConfigParser,
        Error as ConfigError,
        NoOptionError,
        NoSectionError,
    )

from picard import log

try:
    from picard.webservice import ratecontrol
except ImportError:
    ratecontrol = None

from .helpers.searchlists import RegexpSearchlist, StringSearchlist

config_files = [
    'defaults.ini',
    'config.ini',
    'lastfm.ini',
]

BUILTIN_CATEGORIES = [
    'grouping',
    'genre',
    'mood',
    'occasion',
    'category',
    'country',
    'city',
    'decade',
    'year',
]

VALID_TAG_MODES = ('replace', 'append', 'fill_empty')

_RELOAD_LISTENERS = []

# Where the user's own settings live, when that is not ``config.ini`` in the
# plugin folder. Picard 3 deletes the plugin folder on uninstall, so there the
# settings are kept in Picard's configuration instead (see PicardConfigStore).
_USER_STORE = None


def register_reload_listener(callback):
    if callback not in _RELOAD_LISTENERS:
        _RELOAD_LISTENERS.append(callback)


def get_config_dir():
    return os.path.dirname(__file__)


def get_user_config_path():
    return os.path.join(get_config_dir(), 'config.ini')


def new_parser():
    # No interpolation: a literal "%" in a tag name or separator is just text.
    return ConfigParser(interpolation=None)


class PicardConfigStore:
    """
    Keeps the user's settings as INI text in Picard's own configuration.

    ``section`` is the plugin's private config section (``api.plugin_config``
    on Picard 3). The text has the same format as ``config.ini`` and is read
    on top of ``defaults.ini`` and any ``config.ini`` in the plugin folder.
    """
    OPTION = 'user_config'
    BACKUP_OPTION = 'user_config_backup'
    description = "Picard's configuration"

    def __init__(self, section):
        self.section = section
        section.register_option(self.OPTION, '')
        section.register_option(self.BACKUP_OPTION, '')

    def read(self):
        return self.section[self.OPTION] or ''

    def write(self, text):
        self.section[self.OPTION] = text

    def read_backup(self):
        value = self.section[self.BACKUP_OPTION]
        # Prefix a marker to distinguish a backup of the defaults from no backup.
        return value[1:] if value and value.startswith('1') else None

    def write_backup(self, text):
        self.section[self.BACKUP_OPTION] = '1' + text


def set_user_store(store):
    """Use ``store`` for the user's settings (``None``: ``config.ini``) and reload."""
    global _USER_STORE
    _USER_STORE = store
    reload_config()


def user_store_description():
    """Where the user's settings are saved, for display."""
    if _USER_STORE is not None:
        return _USER_STORE.description
    return get_user_config_path()


def load_config(filenames, user_text=None):
    """
    Read the configuration files in order, then the user's settings from the
    active store. ``user_text`` replaces what the store (or ``config.ini``)
    holds, which is how new settings are checked before they are saved.
    """
    cfg = new_parser()
    for filename in filenames:
        if (
            user_text is not None
            and _USER_STORE is None
            and filename == 'config.ini'
        ):
            cfg.read_string(user_text)
            continue
        cfg = load_config_file(filename, cfg)
    if _USER_STORE is not None:
        text = _USER_STORE.read() if user_text is None else user_text
        if user_text is not None:
            cfg.read_string(text)
        elif text.strip():
            try:
                # ConfigParser retains a partially parsed file on failure.
                # Never let that partial state override the working settings.
                candidate = _with_updates(cfg, None)
                candidate.read_string(text)
                cfg = candidate
            except ConfigError as exc:
                log.error('Ignoring invalid Last.fm.ng settings in %s: %s',
                          _USER_STORE.description, exc)
    return cfg


def load_config_file(filename, cfg=None):
    full_path = (
        filename
        if os.path.isabs(filename)
        else os.path.join(get_config_dir(), filename)
    )
    if cfg is None:
        cfg = new_parser()

    try:
        with open(full_path, encoding='utf-8-sig') as fh:
            cfg.read_file(fh)
    except UnicodeDecodeError:
        log.warning('Configuration is not UTF-8 encoded, trying ISO-8859!')
        with open(full_path, encoding='latin_1') as fh:
            cfg.read_file(fh)
    except OSError:
        pass

    return cfg


def get_config(section, name, dtype=''):
    try:
        return getattr(config, f'get{dtype}')(section, name)
    except (NoSectionError, NoOptionError):
        return None
    except ValueError:
        log.warning(
            'Ignoring invalid %s value for [%s] %s: %r',
            dtype or 'config', section, name, config.get(section, name),
        )
        return None


def _parse_csv(raw):
    if not raw:
        return []
    return [
        item.strip().replace('\\,', ',')
        for item in re.split(r'(?<!\\),', raw) if item.strip()
    ]


def parse_abbreviations(raw):
    return {item.upper() for item in _parse_csv(raw)}


def _mask_key(key):
    if not key or len(key) <= 4:
        return '***'
    return f'***{key[-4:]}'


def _get_int_with_fallback(section, name, fallback):
    value = get_config(section, name, 'int')
    return fallback if value is None else value


def _get_bool_with_fallback(section, name, fallback):
    value = get_config(section, name, 'boolean')
    return fallback if value is None else value


class Category:
    def __init__(self, name, searchlist=None):
        self.name = name
        self.searchlist = self.load_searchlist(searchlist)

    def __str__(self):
        return self.name

    @property
    def is_enabled(self):
        return self.category_config('enabled', 'boolean', True)

    @property
    def mode(self):
        value = self.category_config('mode', default='replace') or 'replace'
        raw = value.strip().lower()
        if raw not in VALID_TAG_MODES:
            log.warning(
                '%s: invalid mode %r, falling back to replace', self, raw
            )
            return 'replace'
        return raw

    @property
    def default_unknown(self):
        value = self.category_config('default_unknown')
        if value is None:
            return DEFAULT_UNKNOWN
        return value.strip()

    @property
    def exclude(self):
        return _parse_csv(self.category_config('exclude'))

    @property
    def threshold(self):
        value = self.category_config('threshold', 'float', 0.5)
        return value if math.isfinite(value) and 0 <= value <= 1 else 0.5

    @property
    def limit(self):
        return self.category_config('limit', 'int', 4)

    @property
    def prepend(self):
        return self.category_config('prepend')

    @property
    def overflow(self):
        return self.category_config('overflow')

    @property
    def sort(self):
        return self.category_config('sort', 'boolean', False)

    @property
    def titlecase(self):
        return self.category_config('titlecase', 'boolean', True)

    @property
    def album_fallback(self):
        """Give a track without tags in this category the album's tags."""
        return self.category_config('album_fallback', 'boolean', True)

    @property
    def regexp(self):
        return self.category_config('regexp')

    @property
    def separator(self):
        value = self.category_config('separator')
        if not value:
            return None
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        return value or None

    def get_metatag(self, scope):
        """
        Return the metatag to assign the category result to.
        """
        assert scope in ('album', 'track')
        # an empty value means "do not write this category for the scope"
        return self.category_config(f'metatag_{scope}') or None

    def category_config(self, key, dtype='', default=None):
        value = get_config(f'category-{self.name}', key, dtype)
        if value is None:
            value = get_config('category-defaults', key, dtype)
        if value is None:
            value = default
        return value

    def load_searchlist(self, searchlist=None):
        # none given: create searchlist according to config
        if not searchlist:
            regexp = self.category_config('regexp')
            words = get_config('searchlist', self.name)
            # tags added by the user on top of the built-in list
            extra = get_config('searchlist-extra', self.name)

            # load regexp from category config
            if regexp:
                searchlist = RegexpSearchlist(regexp)
            # use words for string search list
            elif words or extra:
                searchlist = StringSearchlist(words or '')

            if searchlist is not None:
                for word in _parse_csv(extra):
                    searchlist.add_include(word)

        if searchlist is not None:
            # exclude 'soundtrack' as a tag
            if get_config('global', 'soundtrack_is_no_genre', 'boolean'):
                searchlist.add_exclude('soundtrack')
            # apply global and per-category exclusions (including wildcards)
            for excluded in GLOBAL_EXCLUDE:
                searchlist.add_exclude(excluded)
            for excluded in self.exclude:
                searchlist.add_exclude(excluded)

        return searchlist

    def _get_threshold(self, tags):
        if not tags:
            return 0
        threshold = max(score for _, score in tags) * self.threshold
        log.info(
            '%s: score threshold: %s (%.0f%%)',
            self, threshold, self.threshold * 100
        )
        return threshold

    def _filter_by_searchlist(self, tags):
        """
        Exclude tags not relevant for this category.
        """
        if self.searchlist is None:
            return []
        return [
            (tag, score)
            for tag, score in tags
            if tag in self.searchlist
        ]

    def _filter_by_threshold(self, tags):
        """
        Exclude tags below the threshold.

        The threshold is meant to remove tags that are extremely rare
        compared to the most popular one. When there are only very few tags
        in a category even a very seldom used tag would be considered
        otherwise.

        For example:
          assume we allow 2 tags in the 'decade' category
          found tags are: '90s' with score 900 and '70s' with score 200
          ... so somebody probably tagged this '70s' by mistake
          ... with a configured threshold of 0.5 any tag with score less
              than 450 would not be considered
        """
        threshold = self._get_threshold(tags)
        return [
            (tag, score) for tag, score in tags
            if score >= threshold
        ]

    def match_tags(self, all_tags):
        """The tags relevant for this category, whatever their score."""
        return self._filter_by_searchlist(all_tags)

    def filter_tags(self, all_tags):
        # exclude tags not relevant for this category
        return self.apply_threshold(self.match_tags(all_tags))

    def apply_threshold(self, tags):
        # exclude tags below the threshold
        if tags:
            self._log_tags(tags, 'before threshold filter')
            tags = self._filter_by_threshold(tags)
            self._log_tags(tags, 'filtered')
        else:
            log.info('%s: no tags', self)

        return tags

    def _log_tags(self, tags, message, limit=8):
        log.info('%s: %s tag(s) %s:', self, len(tags), message)
        log.info(
            '%s: %s%s',
            self,
            ', '.join([f'{t} ({s})' for t, s in tags[:limit]]),
            ', ...' if len(tags) > limit else '',
        )


def unmatched_tags(all_tags):
    """
    The ``(tag, score)`` pairs that are on no category's searchlist.

    A tag that is on a list but excluded (``exclude``, ``soundtrack_is_no_genre``)
    is not returned: it is known, just not wanted.
    """
    searchlists = [
        category.searchlist
        for category in CATEGORIES
        if category.searchlist is not None
    ]
    return [
        (tag, score)
        for tag, score in all_tags
        if not any(searchlist.match(tag) for searchlist in searchlists)
    ]


def _discover_category_names(cfg):
    names = list(BUILTIN_CATEGORIES)
    seen = set(names)
    for section in cfg.sections():
        if section.startswith('category-') and section != 'category-defaults':
            name = section[len('category-'):].strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


# Module-level settings initialized by reload_config()
config = new_parser()
LASTFM_HOST = 'ws.audioscrobbler.com'
LASTFM_PORT = 443
LASTFM_KEY = ''
LASTFM_PATH = '/2.0/'
ENABLE_COLLECT_UNUSED = False
ENABLE_IGNORE_FEAT_ARTISTS = False
ENABLE_SPLIT_ARTISTS = True
ENABLE_MBID_LOOKUP = True
OFFLINE = False
OVERRIDES = []
DEFAULT_UNKNOWN = 'Unknown'
MIN_SCORE = 1
GLOBAL_EXCLUDE = []
CACHE_ENABLED = True
CACHE_TTL_DAYS = 14
CACHE_TTL_DAYS_EMPTY = 1
ABBREVIATIONS = set()
DEBUG_STATS = True
DEBUG_STATS_TRACK = False
DEBUG_STATS_ALBUM = True
CONFIG = {}
CATEGORIES = []


# Everything _activate() derives from a parsed configuration. Swapping these
# names in and out is how unsaved settings are tried out (see ``Overrides``).
_STATE_NAMES = (
    'config',
    'LASTFM_HOST', 'LASTFM_PORT', 'LASTFM_KEY',
    'ENABLE_COLLECT_UNUSED', 'ENABLE_IGNORE_FEAT_ARTISTS',
    'ENABLE_SPLIT_ARTISTS', 'ENABLE_MBID_LOOKUP', 'OFFLINE', 'OVERRIDES',
    'DEFAULT_UNKNOWN', 'MIN_SCORE', 'GLOBAL_EXCLUDE',
    'CACHE_ENABLED', 'CACHE_TTL_DAYS', 'CACHE_TTL_DAYS_EMPTY',
    'ABBREVIATIONS', 'DEBUG_STATS', 'DEBUG_STATS_TRACK', 'DEBUG_STATS_ALBUM',
    'CONFIG', 'CATEGORIES',
)


def _snapshot():
    return {name: globals()[name] for name in _STATE_NAMES}


def _restore(state):
    globals().update(state)


def reload_config(filenames=None):
    """Load (or reload) configuration files and refresh all settings."""
    cfg = load_config(filenames or config_files)
    saved = _snapshot()
    try:
        _activate(cfg)
    except Exception:
        # e.g. a typo in a number: keep the settings that were active
        _restore(saved)
        raise

    # From http://www.last.fm/api/tos, 2011-07-30
    # 4.4 (...) You will not make more than 5 requests per originating IP address
    # per second, averaged over a 5 minute period, without prior written consent.
    if ratecontrol is not None and hasattr(ratecontrol, 'set_minimum_delay'):
        ratecontrol.set_minimum_delay((LASTFM_HOST, LASTFM_PORT), 200)

    for listener in list(_RELOAD_LISTENERS):
        try:
            listener()
        except Exception:
            log.warning('Error in config reload listener', exc_info=True)


def _activate(cfg, quiet=False):
    """Make ``cfg`` the active configuration."""
    global config
    global LASTFM_HOST, LASTFM_PORT, LASTFM_KEY
    global ENABLE_COLLECT_UNUSED, ENABLE_IGNORE_FEAT_ARTISTS
    global ENABLE_SPLIT_ARTISTS, ENABLE_MBID_LOOKUP
    global OFFLINE, OVERRIDES
    global DEFAULT_UNKNOWN, MIN_SCORE, GLOBAL_EXCLUDE
    global CACHE_ENABLED, CACHE_TTL_DAYS, CACHE_TTL_DAYS_EMPTY
    global ABBREVIATIONS, DEBUG_STATS, DEBUG_STATS_TRACK, DEBUG_STATS_ALBUM
    global CONFIG, CATEGORIES

    info = (lambda *args: None) if quiet else log.info

    # read everything that can fail before touching the active settings
    host = cfg.get('global', 'lastfm_host')
    port = cfg.getint('global', 'lastfm_port')
    key = cfg.get('global', 'lastfm_key')
    collect_unused = cfg.getboolean('global', 'collect_unused')
    ignore_feat_artists = cfg.getboolean('global', 'ignore_feat_artists')
    default_unknown = cfg.get('global', 'default_unknown').strip()
    print_stats = cfg.getboolean('global', 'print_tag_stats')
    print_stats_track = cfg.getboolean('global', 'print_tag_stats_track')
    print_stats_album = cfg.getboolean('global', 'print_tag_stats_album')
    rules = cfg.get('overrides', 'rules', fallback='').strip()
    if rules:
        from . import overrides
        OVERRIDES = overrides.parse_rules(rules)
    else:
        OVERRIDES = []

    config = cfg
    LASTFM_HOST, LASTFM_PORT, LASTFM_KEY = host, port, key
    info('host: %s:%s', LASTFM_HOST, LASTFM_PORT)
    info('key: %s', _mask_key(LASTFM_KEY))

    ENABLE_COLLECT_UNUSED = collect_unused
    info('collect_unused: %s', ENABLE_COLLECT_UNUSED)
    ENABLE_IGNORE_FEAT_ARTISTS = ignore_feat_artists
    info('ignore_feat_artists: %s', ENABLE_IGNORE_FEAT_ARTISTS)
    ENABLE_SPLIT_ARTISTS = _get_bool_with_fallback('global', 'split_artist_credits', True)
    ENABLE_MBID_LOOKUP = _get_bool_with_fallback('global', 'lookup_by_mbid', True)
    OFFLINE = _get_bool_with_fallback('global', 'offline', False)
    DEFAULT_UNKNOWN = default_unknown
    info('default_unknown: %s', DEFAULT_UNKNOWN)
    MIN_SCORE = max(0, _get_int_with_fallback('global', 'min_score', 1))
    GLOBAL_EXCLUDE = _parse_csv(get_config('global', 'exclude'))
    CACHE_ENABLED = _get_bool_with_fallback('global', 'cache_enabled', True)
    CACHE_TTL_DAYS = max(0, _get_int_with_fallback('global', 'cache_ttl_days', 14))
    CACHE_TTL_DAYS_EMPTY = max(
        0, _get_int_with_fallback('global', 'cache_ttl_days_empty', 1)
    )

    ABBREVIATIONS = parse_abbreviations(get_config('searchlist', 'abbreviations'))

    DEBUG_STATS = print_stats
    DEBUG_STATS_TRACK = print_stats_track if DEBUG_STATS else False
    DEBUG_STATS_ALBUM = print_stats_album if DEBUG_STATS else False

    CONFIG = {
        'album': {
            'weight': {
                'album': _get_int_with_fallback('weights', 'album', 15),
                'all_artist': _get_int_with_fallback('weights', 'album_artists', 55),
                'all_track': _get_int_with_fallback('weights', 'album_tracks', 30),
            },
        },
        'track': {
            'weight': {
                'artist': _get_int_with_fallback('weights', 'track_artist', 2),
                'track': _get_int_with_fallback('weights', 'track', 8),
            },
        },
    }

    CATEGORIES = [Category(name) for name in _discover_category_names(config)]
    info('enabled categories: %s', ', '.join([
        f'{c.name} ({c.limit})'
        for c in CATEGORIES
        if c.is_enabled is True
    ]))


def _validate_options(cfg):
    """Validate explicit user edits before a write or a preview."""
    for section in cfg.sections():
        category = section.startswith('category-')
        if section == 'global':
            booleans = (
                'soundtrack_is_no_genre', 'ignore_feat_artists', 'split_artist_credits',
                'lookup_by_mbid', 'cache_enabled', 'offline', 'collect_unused',
                'print_tag_stats', 'print_tag_stats_album', 'print_tag_stats_track',
            )
            numbers = ('min_score', 'cache_ttl_days', 'cache_ttl_days_empty', 'lastfm_port')
        elif category:
            booleans = ('enabled', 'sort', 'titlecase', 'album_fallback')
            numbers = ('limit', 'threshold')
            if cfg.get(section, 'mode', fallback='replace').strip().lower() not in VALID_TAG_MODES:
                raise ValueError(f'[{section}] mode must be one of {", ".join(VALID_TAG_MODES)}')
        elif section == 'weights':
            booleans = ()
            numbers = ('album', 'album_artists', 'album_tracks', 'track_artist', 'track')
        else:
            continue
        for option in booleans:
            try:
                cfg.getboolean(section, option, fallback=None)
            except ValueError as exc:
                raise ValueError(f'[{section}] {option} must be true or false') from exc
        for option in numbers:
            raw = cfg.get(section, option, fallback=None)
            if raw is None:
                continue
            lower, upper = 0, 2147483647  # QSpinBox takes a signed int.
            if option == 'lastfm_port':
                lower, upper = 1, 65535
            elif option == 'threshold':
                upper = 1
            try:
                number = float(raw) if option == 'threshold' else int(raw)
            except ValueError as exc:
                raise ValueError(f'[{section}] {option} has an invalid number {raw!r}') from exc
            if not lower <= number <= upper:
                raise ValueError(f'[{section}] {option} must be between {lower} and {upper}')


def _with_updates(cfg, updates):
    """A copy of ``cfg`` with ``{section: {option: value}}`` applied."""
    copy = new_parser()
    copy.read_dict({section: dict(cfg.items(section)) for section in cfg.sections()})
    for section, options in (updates or {}).items():
        if not copy.has_section(section):
            copy.add_section(section)
        for key, value in options.items():
            copy.set(section, key, str(value))
    return copy


class Overrides:
    """
    Settings to try out without saving them.

    ``with Overrides(updates):`` makes the current configuration plus
    ``updates`` (and optionally a different text for the user's settings)
    active for the duration of the block. The options page uses this to
    preview unsaved changes and to check settings before saving them.

    Raises ``ValueError`` or a configparser error if the result is unusable.
    """

    def __init__(self, updates=None, user_text=None):
        saved = _snapshot()
        try:
            base = config
            if user_text is not None:
                base = load_config(config_files, user_text=user_text)
            proposal = _with_updates(base, updates)
            if user_text is not None:
                _validate_options(proposal)
            _activate(proposal, quiet=True)
            self._state = _snapshot()
        finally:
            _restore(saved)
        self._saved = []

    def __enter__(self):
        self._saved.append(_snapshot())
        _restore(self._state)
        return self

    def __exit__(self, *exc_info):
        _restore(self._saved.pop())
        return False


_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]')
_OPTION_RE = re.compile(r'^([ \t]*)([^\s#;\[][^=:]*?)\s*[=:]')


def update_ini_text(text, updates):
    """
    Apply ``{section: {option: value}}`` to the text of an INI file.

    Only the affected option lines are touched: comments, blank lines, the
    order of sections and every other option stay exactly as the user wrote
    them. Missing options are appended to their section, missing sections to
    the end of the file.
    """
    newline = '\r\n' if '\r\n' in text else '\n'

    def as_text(value):
        # further lines of a value have to be indented to belong to it
        lines = [line.strip() for line in str(value).splitlines() if line.strip()]
        return f'{newline}    '.join(lines)

    pending = {
        section: {key.lower(): (key, as_text(value)) for key, value in options.items()}
        for section, options in updates.items()
    }
    out = []
    current = None
    option_indent = None
    skip_continuation = False

    def flush(section):
        """Append options that were not present to the end of ``section``."""
        remaining = pending.pop(section, None)
        if not remaining:
            return
        tail = []
        while out and not out[-1].strip():
            tail.append(out.pop())
        if out and not out[-1].endswith(('\n', '\r')):
            out[-1] += newline
        for key, value in remaining.values():
            out.append(f'{key} = {value}{newline}')
        out.extend(reversed(tail))

    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if not stripped or stripped.startswith(('#', ';')):
            out.append(line)
            continue
        # ConfigParser accepts indented keys. Only a deeper indentation
        # continues the preceding value, even when that value contains '='.
        if option_indent is not None and len(line) - len(stripped) > option_indent:
            if not skip_continuation:
                out.append(line)
            continue
        skip_continuation = False

        section_match = _SECTION_RE.match(line)
        if section_match:
            flush(current)
            current = section_match.group(1).strip()
            option_indent = None
            out.append(line)
            continue

        option_match = _OPTION_RE.match(line)
        if option_match:
            indent, original_key = option_match.groups()
            option_indent = len(indent)
            key = original_key.strip().lower()
            if current in pending and key in pending[current]:
                _, value = pending[current].pop(key)
                ending = line[len(line.rstrip('\r\n')):] or newline
                value = value.replace(newline, newline + indent)
                out.append(f'{indent}{original_key.strip()} = {value}{ending}')
                skip_continuation = True
                continue
        out.append(line)

    flush(current)
    for section in list(pending):
        if not pending[section]:
            continue
        if out and not out[-1].endswith(('\n', '\r')):
            out[-1] += newline
        if out and out[-1].strip():
            out.append(newline)
        out.append(f'[{section}]{newline}')
        flush(section)

    return ''.join(out)


def effective_value(section, option):
    """Current raw value of an option, following the category-defaults fallback."""
    value = get_config(section, option)
    if value is None and section.startswith('category-'):
        value = get_config('category-defaults', option)
    return value


def _same_value(current, new):
    if current is None:
        return False
    # line breaks and spacing inside a value (long tag lists) are not a change
    current, new = ' '.join(current.split()), ' '.join(str(new).split())
    if current == new:
        return True
    states = ConfigParser.BOOLEAN_STATES
    if current.lower() in states and new.lower() in states:
        return states[current.lower()] == states[new.lower()]
    try:
        # "0.50" and "0.5" are the same threshold
        return float(current) == float(new)
    except ValueError:
        return False


def changed_only(updates):
    """Reduce ``{section: {option: value}}`` to the values that differ from now."""
    changed = {}
    for section, options in updates.items():
        for key, value in options.items():
            current = effective_value(section, key)
            if current is None and not str(value).strip():
                # nothing set and nothing entered
                continue
            if not _same_value(current, value):
                changed.setdefault(section, {})[key] = value
    return changed


def _read_text(path):
    try:
        with open(path, encoding='utf-8', newline='') as fh:
            text = fh.read()
            if text.startswith('\ufeff'):
                return text[1:], 'utf-8-sig'
            return text, 'utf-8'
    except UnicodeDecodeError:
        with open(path, encoding='latin_1', newline='') as fh:
            return fh.read(), 'latin_1'


def get_user_config_text():
    """The user's own settings as INI text (empty if there are none yet)."""
    if _USER_STORE is not None:
        return _USER_STORE.read()
    path = get_user_config_path()
    if not os.path.exists(path):
        return ''
    return _read_text(path)[0]


def _atomic_write(path, text, encoding='utf-8'):
    """Flush a complete sibling file before replacing a working configuration."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(
        mode='w', dir=parent, prefix='.lastfmng-', encoding=encoding, newline='', delete=False
    )
    try:
        with temporary:
            temporary.write(text)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temporary.name, path)
    finally:
        if os.path.exists(temporary.name):
            os.unlink(temporary.name)


def _write_user_config_text(text, path=None):
    if path is None and _USER_STORE is not None:
        _USER_STORE.write(text)
        return
    user_path = path or get_user_config_path()
    encoding = 'utf-8'
    if os.path.exists(user_path):
        encoding = _read_text(user_path)[1]
        try:
            text.encode(encoding)
        except UnicodeEncodeError:
            encoding = 'utf-8'
    _atomic_write(user_path, text, encoding)


def get_user_config_backup():
    """Return the preceding saved configuration, including an empty one."""
    if _USER_STORE is not None:
        return _USER_STORE.read_backup()
    path = get_user_config_path() + '.bak'
    return _read_text(path)[0] if os.path.exists(path) else None


def import_user_config(path):
    """Read and validate a candidate for the editor, without applying it."""
    text = _read_text(path)[0]
    Overrides(user_text=text)
    return text


def export_user_config(path, text):
    """Export user overrides only. Never overwrite the live configuration."""
    protected = (
        [os.path.join(get_config_dir(), name) for name in config_files]
        + [get_user_config_path(), get_user_config_path() + '.bak']
    )
    if os.path.normcase(os.path.realpath(path)) in {
        os.path.normcase(os.path.realpath(p)) for p in protected
    }:
        raise ValueError('Choose a file outside the active configuration files.')
    Overrides(user_text=text)
    _atomic_write(path, text)


def proposed_user_config(updates=None, user_text=None):
    """Serialize the complete proposal once for validation, preview or saving."""
    text = get_user_config_text() if user_text is None else user_text
    return update_ini_text(text, updates) if updates else text


def set_user_config_text(text):
    """Replace the user's own settings with ``text`` and reload."""
    save_user_config({}, user_text=text)


def check_user_config(updates=None, user_text=None):
    """
    Return a message describing why the settings would not work, or ``None``.

    ``user_text`` is the complete text of the user's settings as it would be
    saved, ``updates`` the single options that would be written on top.
    """
    try:
        Overrides(user_text=proposed_user_config(updates, user_text))
    except Exception as exc:
        return str(exc).strip() or exc.__class__.__name__
    return None


def save_user_config(updates, path=None, user_text=None):
    """
    Persist a dict of ``{section: {option: value}}`` into the user's settings
    (``config.ini``, or Picard's configuration on Picard 3) and immediately
    reload the active configuration.

    The text is edited in place, so hand-written comments and settings that
    are not part of ``updates`` are preserved.
    """
    if path is None:
        text = get_user_config_text()
    else:
        text = _read_text(path)[0] if os.path.exists(path) else ''

    new_text = proposed_user_config(updates, text if user_text is None else user_text)
    if new_text == text:
        if path is None:
            reload_config()
        return
    # Validate the actual bytes' interpretation, including widget edits on
    # top of Advanced. Neither an invalid draft nor a half-merge is saved.
    Overrides(user_text=new_text)
    if path is None and _USER_STORE is not None:
        _USER_STORE.write_backup(text)
    else:
        _atomic_write(os.fspath(path or get_user_config_path()) + '.bak', text)
    _write_user_config_text(new_text, path)
    if path is None:
        try:
            reload_config()
        except Exception:
            _write_user_config_text(text)
            raise


def translate_tag(name):
    current = name
    seen = set()
    for _ in range(5):
        key = current.lower()
        if key in seen:
            break
        seen.add(key)
        try:
            translated = config.get('translations', key)
        except (NoSectionError, NoOptionError):
            break
        if not translated:
            break
        next_val = translated.strip().lower()
        if next_val == key:
            return next_val
        current = next_val
    return current


try:
    reload_config()
except (ConfigError, ValueError, re.error) as exc:
    # An external edit must not prevent loading the page that can repair it.
    log.error('Cannot load Last.fm.ng settings, using defaults: %s', exc)
    reload_config(['defaults.ini'])
