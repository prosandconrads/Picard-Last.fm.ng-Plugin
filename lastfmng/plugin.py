from collections import OrderedDict
from contextlib import contextmanager
from functools import partial
import itertools
import time
import traceback
from urllib.parse import quote

from picard import log
from picard.mbjson import medium_to_metadata, track_to_metadata
from picard.metadata import Metadata
from picard.track import Track

from . import settings
from .cache import TagCache
from .compat import QtCore, QtNetwork
from .helpers.artists import lookup_artists, name_candidates, plain_punctuation
from .helpers.tags import apply_tag_weight, join_tags, strip_feat_artist
from .mixins import CollectUnusedMixin, DebugMixin
from .settings import translate_tag

try:
    _CacheLoadControl = QtNetwork.QNetworkRequest.CacheLoadControl
except AttributeError:
    _CacheLoadControl = QtNetwork.QNetworkRequest
PREFER_CACHE = _CacheLoadControl.PreferCache
# used when the user asks for fresh tags: skips Picard's own network cache
ALWAYS_NETWORK = getattr(_CacheLoadControl, 'AlwaysNetwork', PREFER_CACHE)

# Two-tier cache (in-memory LRU + optional persistent SQLite disk cache)
MAX_CACHE_SIZE = 10000
TAG_CACHE = TagCache(
    max_size=MAX_CACHE_SIZE,
    disk_enabled=settings.CACHE_ENABLED,
    ttl_days=settings.CACHE_TTL_DAYS,
    empty_ttl_days=settings.CACHE_TTL_DAYS_EMPTY,
)
# Alias to the in-memory OrderedDict for backward compatibility
CACHE = TAG_CACHE.memory

# In-flight requests mapping canonical request key -> list of waiter callbacks
PENDING = {}

# Cache keys each loaded album was built from (album id -> set of keys), so
# "Refresh Last.fm tags" can drop exactly those entries before reloading.
ALBUM_KEYS = OrderedDict()
MAX_TRACKED_ALBUMS = 500

# Cache keys whose next request has to bypass Picard's network cache as well
FORCE_NETWORK = set()

# Monotonic sequence for Picard 3 album task IDs
_TASK_SEQ = itertools.count(1)

# Picard 3 drops a blocking album task after 30 seconds; renew it well before
TASK_RENEW_SECONDS = 10

# Last.fm API error codes representing permanent "not found" / invalid resource
_PERMANENT_NOT_FOUND_ERRORS = {6, '6'}

# Required non-empty query parameters per Last.fm API method
_REQUIRED_PARAMS = {
    'artist.gettoptags': ('artist',),
    'track.gettoptags': ('artist', 'track'),
    'album.gettoptags': ('artist', 'album'),
}

# Last.fm decodes the artist name passed to artist.gettoptags twice, but the
# names passed to album.gettoptags and track.gettoptags only once. Observed
# against the live API (it is not documented): "artist=Florence%20%2B%20the..."
# finds nothing as an artist lookup and is correct in a track or album lookup,
# while "%252B" behaves the other way round.
_DOUBLE_DECODED_METHODS = {'artist.gettoptags'}

# Methods Last.fm answers when given a MusicBrainz ID instead of names.
# album.gettoptags and track.gettoptags accept the parameter on paper but
# reply "400 Bad Request" to it, so only artists are looked up this way.
_MBID_METHODS = {'artist.gettoptags'}


def _sync_cache_settings():
    TAG_CACHE.configure(
        disk_enabled=settings.CACHE_ENABLED,
        ttl_days=settings.CACHE_TTL_DAYS,
        empty_ttl_days=settings.CACHE_TTL_DAYS_EMPTY,
    )


settings.register_reload_listener(_sync_cache_settings)


def make_cache_key(params):
    """Build a deterministic, case-insensitive cache key for Last.fm query params."""
    return tuple(
        sorted(
            (k, v.strip().lower() if isinstance(v, str) else v)
            for k, v in params.items()
            if k not in ('api_key', 'format')
        )
    )


def _cache_get(key):
    TAG_CACHE.max_size = MAX_CACHE_SIZE
    return TAG_CACHE.get(key)


def _cache_set(key, value):
    TAG_CACHE.max_size = MAX_CACHE_SIZE
    TAG_CACHE.set(key, value)


def _build_api_url():
    scheme = 'https' if settings.LASTFM_PORT == 443 else 'http'
    default_port = 443 if scheme == 'https' else 80
    if settings.LASTFM_PORT == default_port:
        return f'{scheme}://{settings.LASTFM_HOST}{settings.LASTFM_PATH}'
    return (
        f'{scheme}://{settings.LASTFM_HOST}:{settings.LASTFM_PORT}'
        f'{settings.LASTFM_PATH}'
    )


def encode_query_value(value, double_decoded=False):
    """
    Percent-encode a query value for the Last.fm API.

    Picard's webservice expects query arguments to be encoded by the caller;
    raw values are passed through with only minimal fix-ups, so a ``+`` would
    reach Last.fm unencoded and be read as a space.

    ``double_decoded`` is for the methods where Last.fm decodes the value a
    second time (see ``_DOUBLE_DECODED_METHODS``): there a plus sign sent as
    ``%2B`` still ends up as a space and has to be encoded twice to survive
    (``Florence + the Machine``, ``+44``).
    """
    encoded = quote(str(value), safe='')
    if double_decoded:
        encoded = encoded.replace('%2B', '%252B')
    return encoded


def encode_query_args(params):
    double_decoded = params.get('method') in _DOUBLE_DECODED_METHODS
    return {
        key: encode_query_value(value, double_decoded=double_decoded)
        for key, value in params.items()
    }


def _has_required_params(params):
    method = params.get('method', '')
    if method in _MBID_METHODS and str(params.get('mbid', '')).strip():
        return True
    required = _REQUIRED_PARAMS.get(method, ())
    return all(str(params.get(key, '')).strip() for key in required)


def _format_error_data(data):
    if hasattr(data, 'data'):
        try:
            return data.data()
        except Exception:
            pass
    return data


def _get_existing_values(metadata, metatag):
    if hasattr(metadata, 'getall'):
        return [v for v in metadata.getall(metatag) if v]
    existing = metadata.get(metatag)
    if not existing:
        return []
    if isinstance(existing, list):
        return [v for v in existing if v]
    return [existing]


def _merge_unique_values(existing, new_values):
    merged = []
    seen = set()
    for item in itertools.chain(existing, new_values):
        cleaned = str(item).strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            merged.append(cleaned)
    return merged


def normalize_toptags(tags):
    """
    Apply the configured translations and minimum score to raw toptags.

    This runs every time tags are used (not when they are cached), so edits to
    ``[translations]`` or ``min_score`` take effect immediately, including for
    entries that were stored in the disk cache earlier.
    """
    score_threshold = settings.MIN_SCORE
    normalized = []
    for name, score in tags:
        if score < score_threshold:
            continue
        name = translate_tag(name)
        if name:
            normalized.append((name, score))
    return normalized


def parse_toptags_response(data, response, error, cache_key=None):
    """
    Parse a Last.fm gettoptags response (JSON dict or Picard XmlNode).

    Returns a tuple ``(tags, should_cache)`` where ``tags`` is a list of raw
    ``(lowercase name, score)`` tuples exactly as Last.fm reported them (see
    ``normalize_toptags`` for translations and the minimum score) and
    ``should_cache`` indicates whether the result may safely be stored in CACHE.
    """
    if error:
        log.warning('error response (%s): %s', error, _format_error_data(data))
        return [], False

    if isinstance(data, dict):
        if 'error' in data:
            code = data.get('error')
            message = data.get('message', '')
            log.warning('api returned error: %s - %s', code, message)
            if response is not None and hasattr(response, 'url'):
                log.warning(str(response.url()))
            return [], code in _PERMANENT_NOT_FOUND_ERRORS

        toptags = data.get('toptags')
        if not isinstance(toptags, dict):
            log.warning("invalid JSON response: 'toptags' missing (%s)", cache_key)
            return [], False

        raw_tags = toptags.get('tag', [])
        if isinstance(raw_tags, dict):
            raw_tags = [raw_tags]
        elif not isinstance(raw_tags, list):
            raw_tags = []

        parsed = []
        for tag in raw_tags:
            if not isinstance(tag, dict):
                continue
            raw_name = tag.get('name')
            if not raw_name:
                continue
            name = str(raw_name).strip().lower()
            try:
                score = int(tag.get('count', 0))
            except (TypeError, ValueError):
                continue
            if name:
                parsed.append((name, score))
        return parsed, True

    # XML fallback (Picard XmlNode)
    lfm_nodes = getattr(data, 'lfm', None)
    if not lfm_nodes:
        log.warning("invalid response: 'lfm' tag missing (%s)", cache_key)
        return [], False

    lfm = lfm_nodes[0]
    if getattr(lfm, 'attribs', {}).get('status') == 'failed':
        error_nodes = getattr(lfm, 'error', None)
        if error_nodes:
            err = error_nodes[0]
            code = getattr(err, 'attribs', {}).get('code')
            log.warning('api returned error: %s - %s', code, getattr(err, 'text', ''))
            if response is not None and hasattr(response, 'url'):
                log.warning(str(response.url()))
            return [], code in _PERMANENT_NOT_FOUND_ERRORS
        log.warning('api returned unknown error (%s)', cache_key)
        return [], False

    toptags_nodes = getattr(lfm, 'toptags', None)
    if not toptags_nodes:
        return [], True

    parsed = []
    for tag in getattr(toptags_nodes[0], 'tag', []):
        try:
            name = tag.name[0].text.strip().lower()
            score = int(tag.count[0].text.strip())
        except (AttributeError, IndexError, TypeError, ValueError):
            continue
        if name:
            parsed.append((name, score))
    return parsed, True


def _send_request(webservice, cache_key, params):
    """
    Queue an HTTP GET request through Picard's WebService.
    Supports Picard 3 and Picard 2.9+ (`get_url`) and legacy
    Picard 2.0-2.8 (`get`). Both take pre-encoded query arguments.
    """
    if webservice is None:
        log.error('Picard webservice unavailable; cannot fetch %s', cache_key)
        _fail_pending(cache_key)
        return

    request_params = encode_query_args(dict(params, format='json'))
    handler = partial(_handle_network_response, cache_key)
    cacheloadcontrol = PREFER_CACHE
    if cache_key in FORCE_NETWORK:
        FORCE_NETWORK.discard(cache_key)
        cacheloadcontrol = ALWAYS_NETWORK

    try:
        if hasattr(webservice, 'get_url'):
            webservice.get_url(
                url=_build_api_url(),
                handler=handler,
                queryargs=request_params,
                cacheloadcontrol=cacheloadcontrol,
                priority=True,
                parse_response_type='json',
            )
        else:
            webservice.get(
                host=settings.LASTFM_HOST,
                port=settings.LASTFM_PORT,
                path=settings.LASTFM_PATH,
                queryargs=request_params,
                cacheloadcontrol=cacheloadcontrol,
                priority=True,
                handler=handler,
                parse_response_type='json',
            )
    except Exception:
        log.error(
            'Failed to queue Last.fm request %s:\n%s',
            cache_key,
            traceback.format_exc(),
        )
        _fail_pending(cache_key)


def _fail_pending(cache_key):
    waiters = PENDING.pop(cache_key, [])
    for waiter in waiters:
        QtCore.QTimer.singleShot(0, partial(waiter, []))


def _handle_network_response(cache_key, data, response, error):
    tags = []
    try:
        tags, should_cache = parse_toptags_response(data, response, error, cache_key)
        if should_cache:
            _cache_set(cache_key, tags)
            log.debug('cached %s (%d tags)', cache_key, len(tags))
    except Exception:
        log.error(
            'Unexpected error handling Last.fm response %s:\n%s',
            cache_key,
            traceback.format_exc(),
        )
    finally:
        waiters = PENDING.pop(cache_key, [])
        for waiter in waiters:
            try:
                waiter(tags)
            except Exception:
                # A waiter only raises if finishing the album failed inside
                # Picard. Log it and keep notifying the remaining waiters,
                # which may belong to other albums.
                log.error(
                    'Problem finishing Last.fm request %s:\n%s',
                    cache_key,
                    traceback.format_exc(),
                )


def fetch_toptags(webservice, params, callback):
    """
    Get the raw toptags for one Last.fm query: from the cache, by joining a
    request that is already on its way, or by sending a new request.

    ``callback(tags)`` is always called later from the event loop, never
    before this function returns. Returns the cache key of the query (or
    ``None`` if the query is incomplete and was not looked up at all).
    """
    if not _has_required_params(params):
        log.debug('skipping empty request: %s', params.get('method'))
        QtCore.QTimer.singleShot(0, partial(callback, []))
        return None

    cache_key = make_cache_key(params)
    cached = _cache_get(cache_key)
    if cached is not None:
        log.debug('cached %s', cache_key)
        QtCore.QTimer.singleShot(0, partial(callback, cached))
        return cache_key

    if cache_key in PENDING:
        log.debug('pending %s', cache_key)
        PENDING[cache_key].append(callback)
        return cache_key

    log.debug('request %s', cache_key)
    PENDING[cache_key] = [callback]
    _send_request(webservice, cache_key, params)
    return cache_key


def lookup_toptags(webservice, candidates, callback, on_key=None):
    """
    Ask Last.fm for each of the ``candidates`` (query parameter dicts) in
    turn until one of them has tags, then call ``callback(tags)`` once.

    A later candidate is only asked for when the ones before it came back
    empty: an artist by MusicBrainz ID and then by name, or a track under the
    full artist credit and then under the first credited artist.
    """
    usable = []
    seen = set()
    for params in candidates:
        if not _has_required_params(params):
            continue
        key = make_cache_key(params)
        if key not in seen:
            seen.add(key)
            usable.append(params)

    if not usable:
        QtCore.QTimer.singleShot(0, partial(callback, []))
        return

    def step(index):
        def received(tags):
            if tags or index + 1 >= len(usable):
                callback(tags)
                return
            try:
                step(index + 1)
            except Exception:
                log.error(
                    'Problem continuing Last.fm lookup:\n%s',
                    traceback.format_exc(),
                )
                callback([])

        key = fetch_toptags(webservice, usable[index], received)
        if on_key is not None and key is not None:
            on_key(key)

    step(0)


@contextmanager
def _no_context():
    yield


def forget_album(album_id):
    """Drop the cached Last.fm answers the given album was tagged from."""
    keys = ALBUM_KEYS.pop(album_id, None)
    if keys:
        TAG_CACHE.delete(keys)
        FORCE_NETWORK.update(keys)
        while len(FORCE_NETWORK) > MAX_CACHE_SIZE:
            FORCE_NETWORK.pop()
    return len(keys or ())


def categorize(all_tags, scope):
    """
    Sort a merged, weighted toptag list into the configured categories.

    Handles disabled categories, the score threshold, limits, overflow and
    prepending. Returns one dict per category describing what happened to
    each tag, which is used both for tagging and for explaining the result
    in the options page:

    ``category``, ``enabled``, ``metatag`` (for ``scope``), ``matched`` (tags
    on the category's searchlist), ``threshold`` (minimum score), ``dropped``
    (matched but below the threshold), ``overflow`` (beyond the limit),
    ``used`` (tags making up the value) and ``value`` (formatted result).
    ``name``, ``limit``, ``share`` and ``overflow_to`` record the settings the
    category was applied with.
    """
    result = {}
    report = []
    for category in settings.CATEGORIES:
        # initialize empty list, unless exists because of an overflow
        result.setdefault(category.name, [])
        entry = {
            'category': category,
            'name': category.name,
            'enabled': bool(category.is_enabled),
            'limit': category.limit,
            'share': category.threshold,
            'overflow_to': category.overflow,
            'metatag': None,
            'matched': [],
            'threshold': 0,
            'dropped': [],
            'overflow': [],
            'used': [],
            'value': None,
        }
        report.append(entry)

        # this category is disabled
        if not entry['enabled']:
            continue

        matched = category.match_tags(all_tags)
        filtered_tags = category.apply_threshold(matched)
        entry['matched'] = matched
        entry['dropped'] = [tag for tag in matched if tag not in filtered_tags]
        if matched:
            entry['threshold'] = max(score for _, score in matched) * category.threshold

        # use extend, because of how overflow works,
        # directly writing to results
        result[category.name].extend(filtered_tags[:category.limit])
        overflow = filtered_tags[category.limit:]
        entry['overflow'] = overflow

        # if an overflow is configured, put the toptags that exceed the
        # limit in the category configured for overflow
        overflow_target = category.overflow
        if overflow_target and overflow:
            # the overflowed toptags are not considered in the threshold
            # calculation of that category, they are put directly into
            # the result list.
            log.info(
                '%s: overflow to %s: %s',
                category,
                overflow_target,
                ', '.join(f'{t} ({s})' for t, s in overflow) or 'None'
            )
            result.setdefault(overflow_target, []).extend(overflow)

        # if a prepend-category is configured copy the tags from that
        # category in front of this one
        # TODO this works only "downstream" eg from grouping to genre,
        #  not the other way round
        prepend_source = category.prepend
        if prepend_source:
            prepend_ = result.get(prepend_source, [])
            log.info(
                '%s: prepending from %s: %s',
                category,
                prepend_source,
                ', '.join(f'{t} ({s})' for t, s in prepend_) or 'None'
            )
            result[category.name] = prepend_ + result[category.name]

        # category is done; get metatag name for the category
        metatag = category.get_metatag(scope)
        entry['metatag'] = metatag
        log.debug('%s: metatag: %s', category, metatag)
        # the tags that make it into the value: unique, cut to the limit
        seen = set()
        limit = category.limit or None
        for tag, score in result[category.name]:
            if tag.lower() in seen:
                continue
            if limit is not None and len(entry['used']) >= limit:
                break
            seen.add(tag.lower())
            entry['used'].append((tag, score))
        # some categories aren't valid for all scopes (eg occasion in album)
        if metatag is None:
            log.debug('%s: no tag for scope %s', category, scope)
        else:
            entry['value'] = join_tags(
                result[category.name],
                limit=category.limit,
                separator=category.separator,
                sort=category.sort,
                apply_titlecase=category.titlecase
            )
    return report


# inherit from QObject to gain access to tagger, logger and config
class TaggerBase(DebugMixin, QtCore.QObject):
    def __init__(self, album, metadata, release_node, load_tracks=False, tracks=None):
        super().__init__()

        # use this to write metatags
        self.metadata = metadata
        # anything with a ``metadata`` attribute: the tracks of the album
        self.tracks = list(tracks or [])

        # what the last process_*_tags() call did, for the options preview
        self.report = None

        # load the tracks in this album locally only when needed (album processor)
        if load_tracks and release_node is not None:
            self._load_tracks(release_node, album)

        # structure for storing raw toptag data
        self.toptags = {
            'artist': [],
            'album': [],
            'track': [],
            'all_track': [],
            'all_artist': [],
        }

    def _load_tracks(self, release_node, album):
        # this happens after the album metadata processor in picard
        self.tracks = []
        base_metadata = getattr(album, '_new_metadata', None) or self.metadata
        for medium_node in release_node.get('media', []):
            mm = Metadata()
            mm.copy(base_metadata)
            medium_to_metadata(medium_node, mm)
            for track_node in medium_node.get('tracks', []):
                recording_id = track_node.get('recording', {}).get('id', '')
                track = Track(recording_id, album)
                self.tracks.append(track)
                # Get track metadata
                tm = track.metadata
                tm.copy(mm)
                track_to_metadata(track_node, track)
                track._customize_metadata()  # noqa

    def _assign_metadata(self, category, metatag, value):
        mode = category.mode
        fallback = category.default_unknown
        existing = _get_existing_values(self.metadata, metatag)

        if mode == 'fill_empty':
            if existing:
                log.info('%s: keeping existing %s = %s', category, metatag, existing)
                return
            final = value or fallback
            if not final:
                log.info('%s: leaving %s unset (no tags)', category, metatag)
                return
            self.metadata[metatag] = final
            log.info('%s: saving: %s = %s', category, metatag, self.metadata[metatag])
            return

        if mode == 'append' and existing:
            if not value:
                log.info(
                    '%s: keeping existing %s = %s (no new tags)',
                    category, metatag, existing,
                )
                return
            sep = category.separator
            if sep is None:
                new_items = value if isinstance(value, list) else [value]
                merged = _merge_unique_values(existing, new_items)
                self.metadata[metatag] = merged
            else:
                existing_items = []
                for entry in existing:
                    existing_items.extend(str(entry).split(sep))
                new_items = (
                    value if isinstance(value, list) else str(value).split(sep)
                )
                merged = _merge_unique_values(existing_items, new_items)
                self.metadata[metatag] = sep.join(merged)
            log.info('%s: appending: %s = %s', category, metatag, self.metadata[metatag])
            return

        final = value or fallback
        if not final:
            log.info('%s: leaving %s unset (no tags)', category, metatag)
            return
        self.metadata[metatag] = final
        log.info('%s: saving: %s = %s', category, metatag, self.metadata[metatag])

    def _album_fallback_value(self, category):
        """
        The album's value for ``category``, for a track that has no tags of
        its own there.

        Picard builds the tracks after the album tags have arrived and copies
        the album's metadata into each of them, so the album-level result of
        this plugin is already part of the track's metadata.
        """
        if not category.album_fallback:
            return None
        album_tag = category.get_metatag('album')
        if not album_tag or album_tag == category.get_metatag('track'):
            return None
        unknown = category.default_unknown
        values = [
            value for value in _get_existing_values(self.metadata, album_tag)
            if value and value != unknown
        ]
        if not values:
            return None
        separator = category.separator
        if separator is None:
            return values
        return separator.join(str(value) for value in values)

    def filter_and_set_metadata(self, scope, all_tags):
        """
        Processing of a merged toptag list:
        handles disabled categories, sorting into categories,
        determines and enforces score threshold, assigns result to metatags,
        optionally logs toptag statistics.
        """
        entries = categorize(all_tags, scope)
        for entry in entries:
            category, metatag = entry['category'], entry['metatag']
            entry['from_album'] = False
            entry['final'] = []
            if not entry['enabled'] or metatag is None:
                continue
            value = entry['value']
            if not value and scope == 'track':
                fallback = self._album_fallback_value(category)
                if fallback:
                    log.info('%s: no tags, using the album\'s: %s', category, fallback)
                    value = fallback
                    entry['from_album'] = True
            self._assign_metadata(category, metatag, value)
            entry['final'] = _get_existing_values(self.metadata, metatag)

        self.report = {
            'scope': scope,
            'tags': all_tags,
            'categories': entries,
            'unmatched': settings.unmatched_tags(all_tags),
            'sources': {name: len(tags) for name, tags in self.toptags.items()},
        }

    def process_album_tags(self):
        """
        Called after all last.fm data is received to process the
        collected data for album tags.
        """
        log.info(
            '>>> process album tags: %s - %s',
            self.metadata['albumartist'], self.metadata['album'],
        )
        track_count = max(len(self.tracks), 1)
        if settings.DEBUG_STATS_ALBUM:
            self.print_toptag_stats('album', 'album', track_count)
            self.print_toptag_stats('album', 'all_artist')
            self.print_toptag_stats('album', 'all_track')

        # get complete, balanced, sorted list (high first) of tags:
        album_weight = settings.CONFIG['album']['weight']['album'] * track_count
        all_track_weight = settings.CONFIG['album']['weight']['all_track']
        all_artist_weight = settings.CONFIG['album']['weight']['all_artist']
        # album tag score gets multiplied by the total number of tracks
        # in the release to even out weight of all_* tags before merging
        all_tags = apply_tag_weight(
            (self.toptags['album'], album_weight),
            (self.toptags['all_track'], all_track_weight),
            (self.toptags['all_artist'], all_artist_weight)
        )

        self.filter_and_set_metadata('album', all_tags)

    def process_track_tags(self):
        """
        Called after all last.fm data is received to process the
        collected data for track tags.
        """
        log.info(
            '>>> process track tags: %s - %s',
            self.metadata['tracknumber'], self.metadata['title'],
        )
        if settings.DEBUG_STATS_TRACK:
            self.print_toptag_stats('track', 'track')
            self.print_toptag_stats('track', 'artist')

        # get complete, balanced, sorted list (high first) of tags
        all_tags = apply_tag_weight(
            (self.toptags['artist'], settings.CONFIG['track']['weight']['artist']),
            (self.toptags['track'], settings.CONFIG['track']['weight']['track'])
        )

        self.filter_and_set_metadata('track', all_tags)


class LastFmMixin:
    def __init__(self, album, metadata, release_node, load_tracks=False, api=None,
                 tracks=None, detached=False, webservice=None):
        super().__init__(
            album, metadata, release_node, load_tracks=load_tracks, tracks=tracks
        )

        # Optional Picard 3 PluginApi instance (None on Picard 2.x)
        self.api = api

        # A detached tagger looks tags up without holding an album in its
        # loading state: used to preview the result in the options page.
        self.detached = detached
        self._webservice = webservice

        # Wraps every response handler; the preview uses it to apply settings
        # that have not been saved yet.
        self.context = _no_context

        # plugin internal requests counter, similar to the one in album
        # this is necessary to perform tasks before finalizing.
        # other plugins could have pending requests, so album._requests never
        # reaches zero in this plugin, but only later...
        self.requests = 0

        # finalizing is done on album level
        self.album = album

        # list of functions that are called before finalizing the album data
        self.before_finalize = []

        # Picard 3: id of the blocking album task held while requests are open
        self._task_id = None
        self._task_started = 0.0

    def _use_v3_tasks(self):
        return (
            self.api is not None
            and hasattr(self.api, 'add_album_task')
            and hasattr(self.api, 'complete_album_task')
        )

    def _begin_request(self):
        self.requests += 1
        if self.detached:
            return
        if self._use_v3_tasks():
            if self._task_id is None:
                self._task_id = self._add_album_task()
            return
        self.album._requests += 1  # noqa

    def _add_album_task(self):
        """
        Hold the album in its loading state until the Last.fm tags are in.

        The task has to be blocking: Picard runs the tagger scripts and copies
        the metadata to the files when the album finishes loading, so tags
        written after that point would not be used for naming or saving.
        """
        task_id = f'lastfmng_{next(_TASK_SEQ)}'
        self.api.add_album_task(
            self.album,
            task_id,
            'Fetching Last.fm tags',
            blocking=True,
        )
        self._task_started = time.monotonic()
        return task_id

    def _task_is_pending(self, task_id):
        """False if Picard dropped the task (album removed, timed out)."""
        pending = getattr(self.album, '_pending_tasks', None)
        if pending is None:
            return True
        plugin_id = getattr(self.api, 'plugin_id', None)
        return plugin_id is None or f'{plugin_id}_{task_id}' in pending

    def _release_album_task(self):
        """
        Called for every finished request on Picard 3.

        Picard caps a blocking task at 30 seconds, which a large release can
        exceed. While requests are still open, a task that is getting old is
        therefore swapped for a fresh one, so the cap counts from the latest
        response instead of from the first request.
        """
        task_id = self._task_id
        if task_id is None:
            return
        if not self._task_is_pending(task_id):
            # the album was removed or reloaded; nothing left to hold or resume
            self._task_id = None
            return

        if self.requests > 0:
            if time.monotonic() - self._task_started >= TASK_RENEW_SECONDS:
                self._task_id = self._add_album_task()
                self.api.complete_album_task(self.album, task_id)
            return

        self._task_id = None
        self.api.complete_album_task(self.album, task_id)
        if not hasattr(self.album, 'try_finalize_loading'):
            # Picard 3.0.0-3.0.2 (PICARD-3513): completing a blocking task
            # does not resume loading, the album would stay "loading" forever.
            if not self.album.loaded and not self.album.has_critical_tasks():
                log.info('FIN')
                self.album._finalize_loading(None)  # noqa

    def _get_webservice(self):
        if self._webservice is not None:
            return self._webservice
        if self.api is not None and hasattr(self.api, 'web_service'):
            return self.api.web_service
        tagger = getattr(self.album, 'tagger', None)
        if tagger is not None and hasattr(tagger, 'webservice'):
            return tagger.webservice
        return None

    def _apply_toptags(self, tagtype, tags, scale=1):
        if not tags:
            return
        tags = normalize_toptags(tags)
        if scale != 1:
            # several lookups share the weight of one (the artists of a track)
            tags = [(name, round(score * scale, 2)) for name, score in tags]
        self.toptags[tagtype].extend(tags)

    def _remember_key(self, cache_key):
        """Note which cache entries the album was tagged from (for refresh)."""
        album_id = getattr(self.album, 'id', None)
        if self.detached or not album_id:
            return
        keys = ALBUM_KEYS.get(album_id)
        if keys is None:
            keys = ALBUM_KEYS[album_id] = set()
            while len(ALBUM_KEYS) > MAX_TRACKED_ALBUMS:
                ALBUM_KEYS.popitem(last=False)
        else:
            ALBUM_KEYS.move_to_end(album_id)
        keys.add(cache_key)

    def dispatch(self, tagtype, params, alternatives=(), scale=1):
        """
        Look up toptags and add them to ``self.toptags[tagtype]``.

        Results come from the cache, from a request that is already on its
        way (also for another album) or from a new API request. The queries
        in ``alternatives`` are tried in order when ``params`` finds no tags.
        ``scale`` multiplies the scores of whatever is found.

        Counts as one request of this tagger, whatever it takes to answer it.
        """
        self._begin_request()
        done = self.finished(partial(self._apply_toptags, tagtype, scale=scale))
        try:
            lookup_toptags(
                self._get_webservice(),
                [params, *alternatives],
                done,
                on_key=self._remember_key,
            )
        except Exception:
            log.error('Problem starting Last.fm lookup:\n%s', traceback.format_exc())
            QtCore.QTimer.singleShot(0, partial(done, []))

    def finish_request(self):
        """
        Called at the end of a request handler. Decrements pending request counters
        and triggers `before_finalize` and album finalization when complete.
        """
        self.requests -= 1

        if self.requests == 0:
            # this was the last request in this plugin, work with the data
            for func in self.before_finalize:
                try:
                    func()
                except Exception:
                    # never leave the album stuck in "loading" because of us
                    log.error(
                        'Problem processing Last.fm tags:\n%s',
                        traceback.format_exc()
                    )

        if self.detached:
            return

        if self._use_v3_tasks():
            self._release_album_task()
            return

        self.album._requests -= 1  # noqa
        if self.album._requests == 0:  # noqa
            # this was the last request in general, finalize metadata
            log.info('FIN')
            self.album._finalize_loading(None)  # noqa

    def finished(self, func):
        """
        Decorator for wrapping a request handler function for tail call of
        `finish_request()`.
        """
        def decorate(*args, **kwargs):
            with self.context():
                try:
                    func(*args, **kwargs)
                except Exception:
                    # Log instead of raising: these run as Qt callbacks, where
                    # an escaping exception reaches Picard's global exception
                    # handler.
                    log.error(
                        'Problem in handler:\n%s',
                        traceback.format_exc()
                    )
                finally:
                    self.finish_request()

        return decorate

    def _artists_of(self, metadata):
        """The artists to look up for ``metadata``: a list of (name, mbid)."""
        album_level = not metadata['artist']
        source = self.metadata if album_level else metadata
        return lookup_artists(
            source,
            album=album_level,
            split=settings.ENABLE_SPLIT_ARTISTS,
            ignore_featured=settings.ENABLE_IGNORE_FEAT_ARTISTS,
        )

    def _display_artist(self, metadata, album=False):
        """The artist name as a whole, the way scrobblers submit it."""
        if album:
            artist = self.metadata['albumartist'] or self.metadata['artist']
        else:
            artist = metadata['artist'] or self.metadata['albumartist']
        if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
            artist = strip_feat_artist(artist)
        return artist

    def _artist_names(self, metadata, album=False):
        """
        Artist names to try for an album or track lookup: the complete credit
        first, then the first credited artist on their own.
        """
        names = [self._display_artist(metadata, album=album)]
        if settings.ENABLE_SPLIT_ARTISTS:
            if album:
                artists = lookup_artists(
                    self.metadata,
                    album=bool(self.metadata['albumartist']),
                    ignore_featured=settings.ENABLE_IGNORE_FEAT_ARTISTS,
                )
            else:
                artists = self._artists_of(metadata)
            names.extend(name for name, _mbid in artists[:1])
        return name_candidates(*names)

    def _request_artists(self, tagtype, metadata):
        """
        Request the toptags of every artist credited in ``metadata``.

        Together the artists of one track count like a single artist, so a
        track with three credits does not outweigh the other tracks.
        """
        artists = self._artists_of(metadata)
        if not artists:
            self.dispatch(tagtype, {'method': 'artist.gettoptags', 'artist': ''})
            return

        scale = 1 if len(artists) == 1 else 1.0 / len(artists)
        for name, mbid in artists:
            candidates = []
            if mbid and settings.ENABLE_MBID_LOOKUP:
                candidates.append({
                    'method': 'artist.gettoptags',
                    'mbid': mbid,
                    'api_key': settings.LASTFM_KEY,
                })
            candidates.append({
                'method': 'artist.gettoptags',
                'artist': plain_punctuation(name),
                'api_key': settings.LASTFM_KEY,
            })
            self.dispatch(tagtype, candidates[0], candidates[1:], scale=scale)

    def _request_track(self, tagtype, metadata):
        title = plain_punctuation(metadata['title'])
        candidates = [
            {
                'method': 'track.gettoptags',
                'track': title,
                'artist': artist,
                'api_key': settings.LASTFM_KEY,
            }
            for artist in self._artist_names(metadata) or ['']
        ]
        self.dispatch(tagtype, candidates[0], candidates[1:])

    def request_artist_toptags(self):
        """
        Request toptags of the artists of a track (via artist or albumartist).
        """
        self._request_artists('artist', self.metadata)

    def request_track_toptags(self):
        """
        Request toptags of a track (via title, artist).
        """
        self._request_track('track', self.metadata)

    def request_album_toptags(self):
        """
        Request toptags of an album (via album, albumartist or artist).
        """
        album = plain_punctuation(self.metadata['album'])
        candidates = [
            {
                'method': 'album.gettoptags',
                'album': album,
                'artist': artist,
                'api_key': settings.LASTFM_KEY,
            }
            for artist in self._artist_names(self.metadata, album=True) or ['']
        ]
        self.dispatch('album', candidates[0], candidates[1:])

    def request_all_track_toptags(self):
        """
        Request toptags of all tracks in the album (via title, artist).
        """
        for track in self.tracks:
            self._request_track('all_track', track.metadata)

    def request_all_artist_toptags(self):
        """
        Request toptags of all artists in the album (via artist).
        """
        for track in self.tracks:
            self._request_artists('all_artist', track.metadata)


class LastFMTagger(CollectUnusedMixin, LastFmMixin, TaggerBase):
    def process_album_tags(self):
        super().process_album_tags()
        if settings.ENABLE_COLLECT_UNUSED and not self.detached:
            self.collect_unused()

    def process_track_tags(self):
        super().process_track_tags()
        if settings.ENABLE_COLLECT_UNUSED and not self.detached:
            self.collect_unused()
