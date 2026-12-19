from functools import partial
import itertools
import traceback

try:
    from PyQt5 import QtCore, QtNetwork
except ImportError:
    from PyQt6 import QtCore, QtNetwork

from picard import log
from picard.mbjson import medium_to_metadata, track_to_metadata
from picard.metadata import Metadata
from picard.track import Track

try:
    from picard.util import build_qurl
except ImportError:
    build_qurl = None

from . import settings
from .cache import TagCache
from .helpers.tags import apply_tag_weight, join_tags, strip_feat_artist
from .mixins import CollectUnusedMixin, DebugMixin
from .settings import translate_tag

try:
    PREFER_CACHE = QtNetwork.QNetworkRequest.CacheLoadControl.PreferCache
except AttributeError:
    PREFER_CACHE = QtNetwork.QNetworkRequest.PreferCache

# Two-tier cache (in-memory LRU + optional persistent SQLite disk cache)
MAX_CACHE_SIZE = 10000
TAG_CACHE = TagCache(
    max_size=MAX_CACHE_SIZE,
    disk_enabled=settings.CACHE_ENABLED,
    ttl_days=settings.CACHE_TTL_DAYS,
)
# Alias to the in-memory OrderedDict for backward compatibility
CACHE = TAG_CACHE.memory

# In-flight requests mapping canonical request key -> list of waiter callbacks
PENDING = {}

# Monotonic sequence for Picard 3 album task IDs
_TASK_SEQ = itertools.count(1)

# Last.fm API error codes representing permanent "not found" / invalid resource
_PERMANENT_NOT_FOUND_ERRORS = {6, '6'}

# Required non-empty query parameters per Last.fm API method
_REQUIRED_PARAMS = {
    'artist.gettoptags': ('artist',),
    'track.gettoptags': ('artist', 'track'),
    'album.gettoptags': ('artist', 'album'),
}


def _sync_cache_settings():
    TAG_CACHE.configure(
        disk_enabled=settings.CACHE_ENABLED,
        ttl_days=settings.CACHE_TTL_DAYS,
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


def _has_required_params(params):
    method = params.get('method', '')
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


def parse_toptags_response(data, response, error, cache_key=None):
    """
    Parse a Last.fm gettoptags response (JSON dict or Picard XmlNode).

    Returns a tuple ``(tags, should_cache)`` where ``tags`` is a list of
    ``(name, score)`` tuples and ``should_cache`` indicates whether the result
    may safely be stored in CACHE.
    """
    if error:
        log.warning('error response (%s): %s', error, _format_error_data(data))
        return [], False

    score_threshold = settings.MIN_SCORE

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
            name = translate_tag(str(raw_name).strip().lower())
            try:
                score = int(tag.get('count', 0))
            except (TypeError, ValueError):
                continue
            if name and score >= score_threshold:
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
            name = translate_tag(name)
            score = int(tag.count[0].text.strip())
        except (AttributeError, IndexError, TypeError, ValueError):
            continue
        if name and score >= score_threshold:
            parsed.append((name, score))
    return parsed, True


# inherit from QObject to gain access to tagger, logger and config
class TaggerBase(DebugMixin, QtCore.QObject):
    def __init__(self, album, metadata, release_node, load_tracks=False):
        super().__init__()

        # use this to write metatags
        self.metadata = metadata
        self.tracks = []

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

    def filter_and_set_metadata(self, scope, all_tags):
        """
        Processing of a merged toptag list:
        handles disabled categories, sorting into categories,
        determines and enforces score threshold, assigns result to metatags,
        optionally logs toptag statistics.
        """
        result = {}
        for category in settings.CATEGORIES:
            # initialize empty list, unless exists because of an overflow
            result.setdefault(category.name, [])

            # this category is disabled
            if not category.is_enabled:
                continue

            filtered_tags = category.filter_tags(all_tags)
            # use extend, because of how overflow works,
            # directly writing to results
            result[category.name].extend(filtered_tags[:category.limit])
            overflow = filtered_tags[category.limit:]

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
            log.debug('%s: metatag: %s', category, metatag)
            # some categories aren't valid for all scopes (eg occasion in album)
            if metatag is None:
                log.debug('%s: no tag for scope %s', category, scope)
            else:
                value = join_tags(
                    result[category.name],
                    limit=category.limit,
                    separator=category.separator,
                    sort=category.sort,
                    apply_titlecase=category.titlecase
                )
                self._assign_metadata(category, metatag, value)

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
    def __init__(self, album, metadata, release_node, load_tracks=False, api=None):
        super().__init__(album, metadata, release_node, load_tracks=load_tracks)

        # Optional Picard 3 PluginApi instance (None on Picard 2.x)
        self.api = api

        # plugin internal requests counter, similar to the one in album
        # this is necessary to perform tasks before finalizing.
        # other plugins could have pending requests, so album._requests never
        # reaches zero in this plugin, but only later...
        self.requests = 0

        # finalizing is done on album level
        self.album = album

        # list of functions that are called before finalizing the album data
        self.before_finalize = []

    def _use_v3_tasks(self):
        return (
            self.api is not None
            and hasattr(self.api, 'add_album_task')
            and hasattr(self.api, 'complete_album_task')
        )

    def _begin_request(self):
        self.requests += 1
        if self._use_v3_tasks():
            task_id = f'lastfmng_{id(self)}_{next(_TASK_SEQ)}'
            self.api.add_album_task(
                self.album,
                task_id,
                'Fetching Last.fm tags',
            )
            return task_id
        self.album._requests += 1  # noqa
        return None

    def _get_webservice(self):
        if self.api is not None and hasattr(self.api, 'web_service'):
            return self.api.web_service
        tagger = getattr(self.album, 'tagger', None)
        if tagger is not None and hasattr(tagger, 'webservice'):
            return tagger.webservice
        return None

    def _apply_toptags(self, tagtype, tags):
        if tags:
            self.toptags[tagtype].extend(tags)

    def _schedule_local_result(self, tagtype, tags):
        """
        Schedule a cached or empty result on the Qt event loop so request
        counting and album finalization behave identically to network requests.
        """
        task_id = self._begin_request()
        callback = self.finished(partial(self._apply_toptags, tagtype, tags), task_id)
        QtCore.QTimer.singleShot(0, callback)

    def dispatch(self, tagtype, params):
        """
        Implements the caching and in-flight deduplication mechanism.
        Lookup from cache, attach to an in-flight request, or dispatch a new API request.
        """
        if not _has_required_params(params):
            log.debug('skipping empty request for %s: %s', tagtype, params.get('method'))
            self._schedule_local_result(tagtype, [])
            return

        cache_key = make_cache_key(params)
        log.debug('cache key for reading: %s', cache_key)

        cached = _cache_get(cache_key)
        if cached is not None:
            log.debug('cached %s', cache_key)
            self._schedule_local_result(tagtype, cached)
            return

        task_id = self._begin_request()
        waiter = self.finished(partial(self._apply_toptags, tagtype), task_id)

        if cache_key in PENDING:
            log.debug('pending %s', cache_key)
            PENDING[cache_key].append(waiter)
            return

        log.debug('request %s', cache_key)
        PENDING[cache_key] = [waiter]
        self._send_request(cache_key, params)

    def _send_request(self, cache_key, params):
        """
        Queue an HTTP GET request through Picard's WebService.
        Supports Picard 3 (`api.web_service.get_url`), Picard 2.9+ (`get_url` +
        `build_qurl`), and legacy Picard 2.0-2.8 (`get`).
        """
        ws = self._get_webservice()
        if ws is None:
            log.error('Picard webservice unavailable; cannot fetch %s', cache_key)
            self._fail_pending(cache_key)
            return

        request_params = dict(params, format='json')
        handler = partial(self._handle_network_response, cache_key)

        try:
            if hasattr(ws, 'get_url'):
                if build_qurl is not None:
                    url = build_qurl(
                        host=settings.LASTFM_HOST,
                        port=settings.LASTFM_PORT,
                        path=settings.LASTFM_PATH,
                        queryargs=request_params,
                    )
                    ws.get_url(
                        url=url,
                        handler=handler,
                        cacheloadcontrol=PREFER_CACHE,
                        priority=True,
                        parse_response_type='json',
                    )
                else:
                    ws.get_url(
                        url=_build_api_url(),
                        handler=handler,
                        queryargs=request_params,
                        cacheloadcontrol=PREFER_CACHE,
                        priority=True,
                        parse_response_type='json',
                    )
            else:
                ws.get(
                    host=settings.LASTFM_HOST,
                    port=settings.LASTFM_PORT,
                    path=settings.LASTFM_PATH,
                    queryargs=request_params,
                    cacheloadcontrol=PREFER_CACHE,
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
            self._fail_pending(cache_key)

    @staticmethod
    def _fail_pending(cache_key):
        waiters = PENDING.pop(cache_key, [])
        for waiter in waiters:
            QtCore.QTimer.singleShot(0, partial(waiter, []))

    @staticmethod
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
                    # Each waiter is wrapped by finished(), which logs and updates
                    # counters; continue notifying remaining waiters.
                    pass

    def finish_request(self, task_id=None):
        """
        Called at the end of a request handler. Decrements pending request counters
        and triggers `before_finalize` and album finalization when complete.
        """
        self.requests -= 1

        if self.requests == 0:
            # this was the last request in this plugin, work with the data
            for func in self.before_finalize:
                func()

        if self._use_v3_tasks():
            if task_id is not None:
                self.api.complete_album_task(self.album, task_id)
            return

        self.album._requests -= 1  # noqa
        if self.album._requests == 0:  # noqa
            # this was the last request in general, finalize metadata
            log.info('FIN')
            self.album._finalize_loading(None)  # noqa

    def finished(self, func, task_id=None):
        """
        Decorator for wrapping a request handler function for tail call of
        `finish_request()`.
        """
        def decorate(*args, **kwargs):
            try:
                func(*args, **kwargs)
            except Exception:
                log.error(
                    'Problem in handler:\n%s',
                    traceback.format_exc()
                )
                raise
            finally:
                self.finish_request(task_id)

        return decorate

    def request_artist_toptags(self):
        """
        Request toptags of an artist (via artist or albumartist).
        """
        artist = self.metadata['artist'] or self.metadata['albumartist']
        if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
            artist = strip_feat_artist(artist)

        params = {
            'method': 'artist.gettoptags',
            'artist': artist,
            'api_key': settings.LASTFM_KEY,
        }
        self.dispatch('artist', params)

    def request_track_toptags(self):
        """
        Request toptags of a track (via title, artist).
        """
        artist = self.metadata['artist'] or self.metadata['albumartist']
        title = self.metadata['title']

        if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
            artist = strip_feat_artist(artist)

        params = {
            'method': 'track.gettoptags',
            'track': title,
            'artist': artist,
            'api_key': settings.LASTFM_KEY,
        }
        self.dispatch('track', params)

    def request_album_toptags(self):
        """
        Request toptags of an album (via album, albumartist or artist).
        """
        album = self.metadata['album']
        artist = self.metadata['albumartist'] or self.metadata['artist']
        if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
            artist = strip_feat_artist(artist)

        params = {
            'method': 'album.gettoptags',
            'album': album,
            'artist': artist,
            'api_key': settings.LASTFM_KEY,
        }
        self.dispatch('album', params)

    def request_all_track_toptags(self):
        """
        Request toptags of all tracks in the album (via title, artist).
        """
        for track in self.tracks:
            artist = track.metadata['artist'] or self.metadata['albumartist']
            title = track.metadata['title']

            if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
                artist = strip_feat_artist(artist)

            params = {
                'method': 'track.gettoptags',
                'track': title,
                'artist': artist,
                'api_key': settings.LASTFM_KEY,
            }
            self.dispatch('all_track', params)

    def request_all_artist_toptags(self):
        """
        Request toptags of all artists in the album (via artist).
        """
        for track in self.tracks:
            artist = track.metadata['artist'] or self.metadata['albumartist']
            if artist and settings.ENABLE_IGNORE_FEAT_ARTISTS:
                artist = strip_feat_artist(artist)

            params = {
                'method': 'artist.gettoptags',
                'artist': artist,
                'api_key': settings.LASTFM_KEY,
            }
            self.dispatch('all_artist', params)


class LastFMTagger(CollectUnusedMixin, LastFmMixin, TaggerBase):
    def process_album_tags(self):
        super().process_album_tags()
        if settings.ENABLE_COLLECT_UNUSED:
            self.collect_unused()

    def process_track_tags(self):
        super().process_track_tags()
        if settings.ENABLE_COLLECT_UNUSED:
            self.collect_unused()
