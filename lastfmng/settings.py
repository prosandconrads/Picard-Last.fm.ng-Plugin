import os
import re

try:
    from configparser import ConfigParser, NoOptionError, NoSectionError
except ImportError:
    from .vendor.configparser import ConfigParser, NoOptionError, NoSectionError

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


def load_config(filenames):
    cfg = new_parser()
    for filename in filenames:
        cfg = load_config_file(filename, cfg)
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
        with open(full_path, encoding='utf-8') as fh:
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
    return [item.strip() for item in raw.split(',') if item.strip()]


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
        return self.category_config('threshold', 'float', 0.5)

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
        return self.category_config(f'metatag_{scope}')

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

            # load regexp from category config
            if regexp:
                searchlist = RegexpSearchlist(regexp)
            # use words for string search list
            elif words:
                searchlist = StringSearchlist(words)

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

    def filter_tags(self, all_tags):
        # exclude tags not relevant for this category
        tags = self._filter_by_searchlist(all_tags)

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
DEFAULT_UNKNOWN = 'Unknown'
MIN_SCORE = 1
GLOBAL_EXCLUDE = []
CACHE_ENABLED = True
CACHE_TTL_DAYS = 14
ABBREVIATIONS = set()
DEBUG_STATS = True
DEBUG_STATS_TRACK = False
DEBUG_STATS_ALBUM = True
CONFIG = {}
CATEGORIES = []


def reload_config(filenames=None):
    """Load (or reload) configuration files and refresh all settings."""
    global config
    global LASTFM_HOST, LASTFM_PORT, LASTFM_KEY
    global ENABLE_COLLECT_UNUSED, ENABLE_IGNORE_FEAT_ARTISTS
    global DEFAULT_UNKNOWN, MIN_SCORE, GLOBAL_EXCLUDE
    global CACHE_ENABLED, CACHE_TTL_DAYS
    global ABBREVIATIONS, DEBUG_STATS, DEBUG_STATS_TRACK, DEBUG_STATS_ALBUM
    global CONFIG, CATEGORIES

    config = load_config(filenames or config_files)

    LASTFM_HOST = config.get('global', 'lastfm_host')
    LASTFM_PORT = config.getint('global', 'lastfm_port')
    LASTFM_KEY = config.get('global', 'lastfm_key')
    log.info('host: %s:%s', LASTFM_HOST, LASTFM_PORT)
    log.info('key: %s', _mask_key(LASTFM_KEY))

    ENABLE_COLLECT_UNUSED = config.getboolean('global', 'collect_unused')
    log.info('collect_unused: %s', ENABLE_COLLECT_UNUSED)
    ENABLE_IGNORE_FEAT_ARTISTS = config.getboolean('global', 'ignore_feat_artists')
    log.info('ignore_feat_artists: %s', ENABLE_IGNORE_FEAT_ARTISTS)
    DEFAULT_UNKNOWN = config.get('global', 'default_unknown').strip()
    log.info('default_unknown: %s', DEFAULT_UNKNOWN)
    MIN_SCORE = max(0, _get_int_with_fallback('global', 'min_score', 1))
    GLOBAL_EXCLUDE = _parse_csv(get_config('global', 'exclude'))
    CACHE_ENABLED = _get_bool_with_fallback('global', 'cache_enabled', True)
    CACHE_TTL_DAYS = max(0, _get_int_with_fallback('global', 'cache_ttl_days', 14))

    ABBREVIATIONS = parse_abbreviations(get_config('searchlist', 'abbreviations'))

    DEBUG_STATS = config.getboolean('global', 'print_tag_stats')
    DEBUG_STATS_TRACK = (
        config.getboolean('global', 'print_tag_stats_track')
        if DEBUG_STATS else False
    )
    DEBUG_STATS_ALBUM = (
        config.getboolean('global', 'print_tag_stats_album')
        if DEBUG_STATS else False
    )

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
    log.info('enabled categories: %s', ', '.join([
        f'{c.name} ({c.limit})'
        for c in CATEGORIES
        if c.is_enabled is True
    ]))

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


_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]\s*$')
_OPTION_RE = re.compile(r'^([^\s#;\[][^=:]*?)\s*[=:]')


def update_ini_text(text, updates):
    """
    Apply ``{section: {option: value}}`` to the text of an INI file.

    Only the affected option lines are touched: comments, blank lines, the
    order of sections and every other option stay exactly as the user wrote
    them. Missing options are appended to their section, missing sections to
    the end of the file.
    """
    pending = {
        section: {key.lower(): (key, str(value)) for key, value in options.items()}
        for section, options in updates.items()
    }
    newline = '\r\n' if '\r\n' in text else '\n'
    out = []
    current = None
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
        if skip_continuation:
            # drop the continuation lines of a multi-line value just replaced
            if line[:1] in (' ', '\t') and line.strip():
                continue
            skip_continuation = False

        section_match = _SECTION_RE.match(line)
        if section_match:
            flush(current)
            current = section_match.group(1).strip()
            out.append(line)
            continue

        option_match = _OPTION_RE.match(line)
        if option_match and current in pending:
            key = option_match.group(1).strip().lower()
            if key in pending[current]:
                _, value = pending[current].pop(key)
                ending = line[len(line.rstrip('\r\n')):] or newline
                out.append(f'{option_match.group(1).strip()} = {value}{ending}')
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
    current, new = current.strip(), str(new).strip()
    if current == new:
        return True
    states = ConfigParser.BOOLEAN_STATES
    if current.lower() in states and new.lower() in states:
        return states[current.lower()] == states[new.lower()]
    return False


def changed_only(updates):
    """Reduce ``{section: {option: value}}`` to the values that differ from now."""
    changed = {}
    for section, options in updates.items():
        for key, value in options.items():
            if not _same_value(effective_value(section, key), value):
                changed.setdefault(section, {})[key] = value
    return changed


def _read_text(path):
    try:
        with open(path, encoding='utf-8', newline='') as fh:
            return fh.read(), 'utf-8'
    except UnicodeDecodeError:
        with open(path, encoding='latin_1', newline='') as fh:
            return fh.read(), 'latin_1'


def save_user_config(updates, path=None):
    """
    Persist a dict of ``{section: {option: value}}`` into ``config.ini``
    and immediately reload active configuration.

    The file is edited in place, so hand-written comments and settings that
    are not part of ``updates`` are preserved.
    """
    user_path = path or get_user_config_path()
    text, encoding = '', 'utf-8'
    if os.path.exists(user_path):
        text, encoding = _read_text(user_path)

    new_text = update_ini_text(text, updates)
    if new_text != text:
        parent = os.path.dirname(user_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(user_path, 'w', encoding=encoding, newline='') as fh:
            fh.write(new_text)

    if path is None:
        reload_config()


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


reload_config()
