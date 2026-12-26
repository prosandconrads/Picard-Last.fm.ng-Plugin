from collections import OrderedDict
from contextlib import contextmanager
from functools import partial
import itertools
import json
import math
import re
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
from .helpers.searchlists import ListSearchlist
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
    stale_days=30,
)
# Alias to the in-memory OrderedDict for backward compatibility
CACHE = TAG_CACHE.memory

# In-flight requests shared between albums, tracks and preview lookups.
PENDING = {}
MAX_CONCURRENT_REQUESTS = 8
RETRY_DELAY_MS = 350
RATE_LIMIT_SECONDS = 30
_COOLDOWNS = {}
_DIAGNOSTICS = {}


class LookupResult(list):
    """Raw tags with provenance. Errors never masquerade as a cached miss."""

    def __init__(self, tags=(), source='network', error=None):
        super().__init__(tags)
        self.source = source
        self.error = error


def reset_diagnostics():
    """Clear counters without changing the cache or the server's cooldown."""
    _DIAGNOSTICS.update(network=0, cache=0, stale=0, offline=0, errors=0,
                        retries=0, last_error='')


reset_diagnostics()


def _endpoint():
    return settings.LASTFM_HOST, settings.LASTFM_PORT, settings.LASTFM_PATH


def _cooldown(endpoint):
    remaining = _COOLDOWNS.get(endpoint, 0) - time.monotonic()
    if remaining <= 0:
        _COOLDOWNS.pop(endpoint, None)
        return 0
    return math.ceil(remaining)


def diagnostics_stats(reset=False):
    """A snapshot safe for the options page. Never includes request parameters."""
    stats = dict(_DIAGNOSTICS, pending=len(PENDING), cooldown_seconds=_cooldown(_endpoint()))
    if reset:
        reset_diagnostics()
    return stats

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


def make_cache_key(params, endpoint=None):
    """Build a deterministic, case-insensitive cache key for Last.fm query params."""
    endpoint = endpoint or _endpoint()
    # Keep existing keys for the public API, isolate custom hosts and ports.
    prefix = ()
    if endpoint != ('ws.audioscrobbler.com', 443, '/2.0/'):
        prefix = (('endpoint', endpoint),)
    return prefix + tuple(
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


def _build_api_url(endpoint=None):
    host, port, path = endpoint or _endpoint()
    scheme = 'https' if port == 443 else 'http'
    default_port = 443 if scheme == 'https' else 80
    if port == default_port:
        return f'{scheme}://{host}{path}'
    return f'{scheme}://{host}:{port}{path}'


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


def _api_error(data):
    """Read only the numeric code. Error bodies and URLs can contain API keys."""
    if hasattr(data, 'data'):
        data = data.data()
    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except (ValueError, TypeError):
            return None
    code = None
    if isinstance(data, dict):
        code = data.get('error')
    elif getattr(data, 'lfm', None):
        lfm = data.lfm[0]
        if (getattr(lfm, 'attribs', {}).get('status') == 'failed'
                and getattr(lfm, 'error', None)):
            code = getattr(lfm.error[0], 'attribs', {}).get('code')
    try:
        return int(code)
    except (ValueError, TypeError, OverflowError):
        return None


def _http_status(response, error):
    # On a failed HTTP request Qt passes a NetworkError, not the HTTP status.
    if response is not None and hasattr(response, 'attribute'):
        request = QtNetwork.QNetworkRequest
        attribute = getattr(getattr(request, 'Attribute', request), 'HttpStatusCodeAttribute', None)
        if attribute is not None:
            status = response.attribute(attribute)
            if isinstance(status, int):
                return status
    return getattr(error, 'value', error)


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
        # Picard may pass the JSON body as bytes on a non-2xx HTTP status.
        return [], _api_error(data) in _PERMANENT_NOT_FOUND_ERRORS
    if isinstance(data, dict):
        if 'error' in data:
            return [], _api_error(data) in _PERMANENT_NOT_FOUND_ERRORS

        toptags = data.get('toptags')
        if not isinstance(toptags, dict):
            return [], False

        raw_tags = toptags.get('tag', [])
        if isinstance(raw_tags, dict):
            raw_tags = [raw_tags]
        elif not isinstance(raw_tags, list):
            return [], False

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
        return parsed, bool(parsed) or not raw_tags

    # XML fallback (Picard XmlNode)
    lfm_nodes = getattr(data, 'lfm', None)
    if not lfm_nodes:
        return [], False

    lfm = lfm_nodes[0]
    if getattr(lfm, 'attribs', {}).get('status') == 'failed':
        return [], _api_error(data) in _PERMANENT_NOT_FOUND_ERRORS

    toptags_nodes = getattr(lfm, 'toptags', None)
    if not toptags_nodes:
        return [], False

    parsed = []
    for tag in getattr(toptags_nodes[0], 'tag', []):
        try:
            name = tag.name[0].text.strip().lower()
            score = int(tag.count[0].text.strip())
        except (AttributeError, IndexError, TypeError, ValueError):
            continue
        if name:
            parsed.append((name, score))
    return parsed, bool(parsed) or not getattr(toptags_nodes[0], 'tag', [])


class _RequestLogFilter:
    """Mask our query keys in Picard's own network log while requests run."""
    _key = re.compile(r'([?&]api_key=)[^&#\s\'"]+', re.IGNORECASE)

    def __init__(self):
        self.active = 0

    def filter(self, record):
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        if '.gettoptags' in message.lower() and 'api_key=' in message.lower():
            record.msg = self._key.sub(r'\1[redacted]', message)
            record.args = ()
        return True

    def protect(self, handler):
        logger = getattr(log, 'main_logger', None)
        if logger is None:
            return handler, lambda: None
        if self.active == 0:
            logger.addFilter(self)
        self.active += 1
        released = False

        def release():
            nonlocal released
            if not released:
                released = True
                self.active -= 1
                if not self.active:
                    logger.removeFilter(self)

        def protected(*args, **kwargs):
            try:
                return handler(*args, **kwargs)
            finally:
                release()

        return protected, release


_network_log = _RequestLogFilter()


def _send_request(webservice, endpoint, params, handler, force_network):
    """Queue one HTTP GET using the API and host selected when the lookup began."""
    query = encode_query_args(dict(params, format='json'))
    handler, release = _network_log.protect(handler)
    options = dict(
        handler=handler, queryargs=query,
        cacheloadcontrol=ALWAYS_NETWORK if force_network else PREFER_CACHE,
        priority=True, parse_response_type='json',
    )
    _DIAGNOSTICS['network'] += 1
    try:
        if hasattr(webservice, 'get_url'):
            webservice.get_url(url=_build_api_url(endpoint), **options)
        else:
            host, port, path = endpoint
            webservice.get(host=host, port=port, path=path, **options)
    except Exception:
        release()
        raise


def _failure(endpoint, data, response, error):
    """Return safe, user-facing text and whether a single retry is appropriate."""
    code = _api_error(data)
    status = _http_status(response, error)
    if code == 29 or status == 429:
        _COOLDOWNS[endpoint] = time.monotonic() + RATE_LIMIT_SECONDS
        return 'Last.fm rate limit reached. Try again shortly.', False
    if code in (10, 26):
        return 'Last.fm rejected the API key. Check the key in Options.', False
    if code is not None:
        return f'Last.fm API error {code}.', code in (8, 11, 16)
    if error:
        # Qt connection errors, HTTP request timeout and server errors.
        retry = status in (1, 2, 3, 4, 7, 8, 99, 408, 500, 502, 503, 504)
        return 'Could not reach Last.fm.', retry
    return 'Invalid response from Last.fm.', False


def _record_error(message):
    _DIAGNOSTICS['errors'] += 1
    _DIAGNOSTICS['last_error'] = message
    log.warning('Last.fm.ng: %s', message)


def _unavailable(message, fallback, source):
    if fallback:
        _DIAGNOSTICS['stale'] += 1
        return LookupResult(fallback, source='stale', error=message)
    return LookupResult(source=source, error=message)


class _Request:
    """A single query shared across taggers, including its one possible retry."""

    def __init__(self, key, webservice, endpoint, params, callback, fallback, force_network):
        self.key = key
        self.webservice = webservice
        self.endpoint = endpoint
        self.params = params
        self.waiters = [callback]
        self.fallback = fallback
        self.force_network = force_network
        self.waiting = True
        self.retried = False

    def send(self):
        if PENDING.get(self.key) is not self:
            return
        self.waiting = False
        # A queued request or retry may have been overtaken by an offline
        # switch or the response that triggered the rate-limit cooldown.
        if settings.OFFLINE:
            _DIAGNOSTICS['offline'] += 1
            result = _unavailable('Offline mode is enabled.', self.fallback, 'offline')
        elif _cooldown(self.endpoint):
            result = _unavailable('Last.fm rate limit reached. Try again shortly.',
                                  self.fallback, 'cooldown')
        else:
            try:
                _send_request(self.webservice, self.endpoint, self.params, self.received,
                              self.force_network or self.retried)
                return
            except Exception:
                # WebService exceptions can contain the entire URL and key.
                message = 'Could not queue the Last.fm request.'
                _record_error(message)
                result = _unavailable(message, self.fallback, 'network')
        QtCore.QTimer.singleShot(0, partial(self.finish, result))

    def received(self, data, response, error):
        if PENDING.get(self.key) is not self:
            return
        try:
            tags, valid = parse_toptags_response(data, response, error, self.key)
            if not valid:
                message, retry = _failure(self.endpoint, data, response, error)
        except Exception:
            valid = False
            message, retry = 'Invalid response from Last.fm.', False
        if valid:
            try:
                _cache_set(self.key, tags)
            except Exception:
                # Cache failures must never discard a good Last.fm response.
                log.warning('Last.fm.ng: could not cache a response.')
            self.finish(LookupResult(tags))
            return
        _record_error(message)
        if retry and not self.retried and not settings.OFFLINE and not _cooldown(self.endpoint):
            self.retried = True
            _DIAGNOSTICS['retries'] += 1
            QtCore.QTimer.singleShot(RETRY_DELAY_MS, self.send)
            return
        self.finish(_unavailable(message, self.fallback, 'network'))

    def finish(self, result):
        if PENDING.get(self.key) is not self:
            return
        del PENDING[self.key]
        # Keep Picard's network queue short. Once a 429 arrives, pending
        # queries can immediately use cached answers without more HTTP calls.
        next_request = next((item for item in PENDING.values() if item.waiting), None)
        if next_request is not None:
            next_request.send()
        for waiter in self.waiters:
            try:
                waiter(result)
            except Exception:
                log.error('Problem finishing Last.fm request:\n%s', traceback.format_exc())


def fetch_toptags(webservice, params, callback, force_network=False, cache_only=False,
                  _endpoint_snapshot=None, _offline=False):
    """Deliver a LookupResult asynchronously. Return the key used, if any."""
    if not _has_required_params(params):
        QtCore.QTimer.singleShot(0, partial(callback, LookupResult(source='skipped')))
        return None

    endpoint = _endpoint_snapshot or _endpoint()
    key = make_cache_key(params, endpoint)
    offline = _offline or settings.OFFLINE
    force_network = force_network or key in FORCE_NETWORK
    if not cache_only and not offline and key in PENDING:
        request = PENDING[key]
        request.force_network |= force_network
        request.waiters.append(callback)
        return key
    TAG_CACHE.max_size = MAX_CACHE_SIZE
    cached, stale = TAG_CACHE.lookup(key)
    if cached is not None and not stale and (cache_only or offline or not force_network):
        _DIAGNOSTICS['cache'] += 1
        result = LookupResult(cached, source='cache')
    elif cache_only:
        # An artist-only refresh can reuse track or album evidence, but does
        # not need those lookups to succeed or to wait for in-flight requests.
        result = LookupResult(source='skipped')
    elif offline:
        _DIAGNOSTICS['offline'] += 1
        result = _unavailable('Offline mode: no fresh cached answer.', cached, 'offline')
    elif _cooldown(endpoint):
        result = _unavailable('Last.fm rate limit reached. Try again shortly.', cached, 'cooldown')
    else:
        FORCE_NETWORK.discard(key)
        request = _Request(key, webservice, endpoint, params, callback, cached, force_network or stale)
        PENDING[key] = request
        if len(PENDING) <= MAX_CONCURRENT_REQUESTS:
            request.send()
        return key
    QtCore.QTimer.singleShot(0, partial(callback, result))
    return key


def lookup_toptags(webservice, candidates, callback, on_key=None, force_network=False,
                   cache_only=False):
    """Try an alternative only for an honest miss or another local, offline lookup."""
    endpoint = _endpoint()
    offline = settings.OFFLINE
    usable = []
    seen = set()
    for params in candidates:
        if not _has_required_params(params):
            continue
        key = make_cache_key(params, endpoint)
        if key not in seen:
            seen.add(key)
            usable.append(params)

    if not usable:
        QtCore.QTimer.singleShot(0, partial(callback, LookupResult(source='skipped')))
        return

    def step(index, previous_error=None):
        def received(tags):
            if tags or (tags.error and tags.source != 'offline'):
                callback(tags)
            elif index + 1 >= len(usable):
                callback(previous_error if previous_error is not None else tags)
            else:
                try:
                    step(index + 1, tags if tags.error else previous_error)
                except Exception:
                    callback(LookupResult(error='Could not continue the Last.fm lookup.'))

        key = fetch_toptags(webservice, usable[index], received, force_network, cache_only,
                            _endpoint_snapshot=endpoint, _offline=offline)
        if on_key is not None and key is not None:
            on_key(key)

    step(0)


def test_api_key(api_key, callback, webservice=None):
    """Check the supplied key directly with Last.fm, without using the tag cache."""
    endpoint = _endpoint()
    api_key = api_key.strip()

    def received(data, response, error):
        try:
            _, valid = parse_toptags_response(data, response, error)
            if valid and _api_error(data) is None:
                message = None
            else:
                message, _ = _failure(endpoint, data, response, error)
        except Exception:
            message = 'Invalid response from Last.fm.'
        if message:
            _record_error(message)
        callback(not message, message or 'Last.fm accepted the API key.')

    if settings.OFFLINE:
        reason = 'Turn off offline mode to test the API key.'
    elif not api_key:
        reason = 'Enter an API key first.'
    elif _cooldown(endpoint):
        reason = 'Last.fm rate limit reached. Try again shortly.'
    else:
        params = {'method': 'artist.gettoptags', 'artist': 'Cher', 'api_key': api_key}
        try:
            _send_request(webservice, endpoint, params, received, True)
            return
        except Exception:
            reason = 'Could not queue the Last.fm request.'
            _record_error(reason)
    QtCore.QTimer.singleShot(0, partial(callback, False, reason))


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
    # Values arriving through overflow or prepend don't have to match the
    # destination's include list, but its exclusions still apply.
    def allowed(category, candidates):
        searchlist = category.searchlist
        if searchlist is None:
            searchlist = ListSearchlist(exclude=settings.GLOBAL_EXCLUDE + category.exclude)
        return [(tag, score) for tag, score in candidates if not searchlist.is_excluded(tag)]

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

    # Resolve transfers after matching all categories, including sources
    # that appear later in the configuration. Do not follow cycles.
    by_name = {entry['name']: entry['category'] for entry in report if entry['enabled']}

    def combined(category, visiting):
        if category.name in visiting:
            return []
        values = result[category.name]
        prepend_source = category.prepend
        if prepend_source in by_name:
            values = combined(by_name[prepend_source], visiting | {category.name}) + values
        return allowed(category, values)

    for entry in report:
        if not entry['enabled']:
            continue
        category = entry['category']
        values = combined(category, set())
        metatag = category.get_metatag(scope)
        entry['metatag'] = metatag
        log.debug('%s: metatag: %s', category, metatag)
        # the tags that make it into the value: unique, cut to the limit
        seen = set()
        limit = category.limit or None
        for tag, score in values:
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
                values,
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
        self.errors = []
        self.origins = set()
        self.only_categories = None
        self.force_network = False
        self.cache_only = False
        self.record_history = False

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
        from . import overrides, reports

        entries = categorize(all_tags, scope)
        corrections = overrides.matching_rules(settings.OVERRIDES, scope, self.metadata)
        for entry in entries:
            category, metatag = entry['category'], entry['metatag']
            entry['from_album'] = False
            entry['before'] = []
            entry['final'] = []
            entry['override'] = False
            entry['skipped'] = self.only_categories is not None and category.name not in self.only_categories
            if not entry['enabled'] or metatag is None:
                continue
            entry['before'] = _get_existing_values(self.metadata, metatag)
            entry['final'] = entry['before']
            if entry['skipped']:
                continue
            if category.mode == 'fill_empty' and entry['before']:
                entry['preserved'] = True
                continue
            value = entry['value']
            if category.name in corrections:
                # Explicit corrections bypass classification. Keep the spelling
                # the user supplied, while respecting the target and write mode.
                value = join_tags(
                    [(tag, 1) for tag in corrections[category.name]],
                    limit=category.limit, separator=category.separator,
                    sort=category.sort, apply_titlecase=False,
                )
                entry['value'] = value
                entry['override'] = True
            elif self.errors and (entry['before'] or not value):
                # Even partial failures can change the winner. Never replace
                # existing values, or write Unknown based on missing evidence.
                entry['preserved'] = True
                continue
            elif not value and scope == 'track':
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
            'errors': list(self.errors),
            'origins': sorted(self.origins),
        }
        if self.record_history:
            reports.record(self.metadata, self.report)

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
        self.record_history = not detached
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
        source = getattr(tags, 'source', None)
        if source:
            self.origins.add(source)
        error = getattr(tags, 'error', None)
        if error and error not in self.errors:
            self.errors.append(error)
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
        scope = 'track' if tagtype in ('artist', 'track') else 'album'
        if settings.CONFIG[scope]['weight'][tagtype] <= 0:
            QtCore.QTimer.singleShot(0, partial(done, []))
            return
        try:
            force = self.force_network
            cache_only = self.cache_only
            lookup_toptags(
                self._get_webservice(),
                [params, *alternatives],
                done,
                on_key=self._remember_key,
                force_network=force(params) if callable(force) else force,
                cache_only=cache_only(params) if callable(cache_only) else cache_only,
            )
        except Exception:
            self.errors.append('Unable to start a Last.fm lookup.')
            log.error('Problem starting Last.fm lookup for %s', tagtype)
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
                    self.errors.append('Unable to process Last.fm data.')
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
