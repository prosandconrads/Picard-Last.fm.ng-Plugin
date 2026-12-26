"""Apply asynchronous lookups to live Picard items without reloading files."""

from picard import log
from picard.metadata import Metadata

from . import plugin, reports, settings


_active = {}


def _fields(scope, only_categories=None):
    names = set()
    for category in settings.CATEGORIES:
        if only_categories is not None and category.name not in only_categories:
            continue
        name = category.get_metatag(scope)
        if category.is_enabled and name:
            names.add(name)
    return names


def _values(metadata, name):
    return list(metadata.getall(name))


def remember_inputs(metadata, scope):
    """Retain the values before Last.fm so append and fill_empty can be repeated."""
    metadata._lastfmng_inputs = {
        name: _values(metadata, name) for name in _fields(scope)
    }


def _copy(metadata):
    copy = Metadata()
    copy.copy(metadata)
    return copy


def _matches(metadata, name, previous):
    return (name not in getattr(metadata, 'deleted_tags', ())
            and _values(metadata, name) == previous)


class _Subject:
    """One snapshot of the fields a refresh is allowed to change."""

    def __init__(self, item, scope, only_categories, album_fields=()):
        self.item = item
        self.live = item.metadata
        self.metadata = _copy(self.live)
        own = _fields(scope, only_categories)
        self.previous = {key: _values(self.live, key) for key in own.union(album_fields)}
        # Recompute from the original input, so an old Last.fm value cannot
        # block a second fill_empty or survive an append after a tag vanished.
        inputs = getattr(self.live, '_lastfmng_inputs', {})
        for key in own.intersection(inputs):
            self.metadata[key] = inputs[key]

    def apply(self, tagger):
        """Leave user edits, script changes, deletions and unrelated fields alone."""
        if self.item.metadata is not self.live:
            return
        orig = getattr(self.item, 'orig_metadata', None)
        scripted = getattr(self.item, 'scripted_metadata', None)
        changed = {}
        before = {key: _values(self.live, key) for key in self.previous}
        for key, previous in self.previous.items():
            new = _values(self.metadata, key)
            if not new or new == previous or not _matches(self.live, key, previous):
                continue
            if tagger.errors and previous:
                continue
            if orig is not None and not _matches(orig, key, previous):
                continue
            changed[key] = new
            self.live[key] = new
            if orig is not None:
                orig[key] = new
            if scripted and _matches(scripted, key, previous):
                scripted[key] = new

        # A dry calculation on a copy can propose different values from what
        # we actually applied, particularly for manual edits and append mode.
        for entry in tagger.report['categories']:
            key = entry['metatag']
            if key not in before or entry['skipped'] or not entry['enabled']:
                continue
            actual = _values(self.live, key)
            if actual != entry['final']:
                entry['preserved'] = True
                entry['from_album'] = False
            entry['before'] = before[key]
            entry['final'] = actual
        reports.record(self.live, tagger.report)
        if settings.ENABLE_COLLECT_UNUSED:
            tagger.collect_unused()
        if not changed:
            return

        # Track.update_file_metadata() would re-run scripts and replace edits
        # outside these fields. A linked file can also have its own overrides.
        for file in getattr(self.item, 'files', ()):
            dirty = False
            for key, new in changed.items():
                if _matches(file.metadata, key, self.previous[key]):
                    file.metadata[key] = new
                    dirty = True
            if dirty:
                file.update()
        if hasattr(self.item, 'update'):
            self.item.update()


def is_refreshing(item):
    """True while a lookup for an item or its album is in progress."""
    return id(item) in _active or id(getattr(item, 'album', None)) in _active


def _request_artist(params):
    return params.get('method') == 'artist.gettoptags'


class _Refresh:
    """A batch for one album, a subset of its tracks or a standalone recording."""

    def __init__(self, album, tracks, full, only_categories, force_network, api):
        self.album = album
        self.full = full
        self.tracks = tracks
        self.subjects = []
        self.jobs = []
        self.album_fields = _fields('album', only_categories) if full else set()
        # Picard's synthetic non-album container is shared by all recordings.
        # Each arriving recording must be free to finish independently.
        self.owner = tracks[0] if getattr(album, 'id', None) == 'NATS' else album
        for item in ([album] if full else []) + tracks:
            is_album = item is album
            subject = _Subject(
                item, 'album' if is_album else 'track', only_categories,
                () if is_album else self.album_fields,
            )
            tagger = plugin.LastFMTagger(
                album, subject.metadata, None, detached=True, api=api,
                tracks=tracks if is_album else None,
            )
            tagger.force_network = force_network
            if force_network is _request_artist:
                tagger.cache_only = lambda params: not _request_artist(params)
            tagger.only_categories = only_categories
            # Record after merging with the live metadata in _Subject.apply.
            tagger.record_history = False
            tagger.before_finalize.append(self._finished)
            self.subjects.append(subject)
            self.jobs.append(tagger)
        self.pending = len(self.jobs)

    def start(self):
        _active[id(self.owner)] = self
        try:
            # Dispatch together. Shared artist and track requests coalesce
            # through the same pending queue as ordinary Picard loads.
            for subject, tagger in zip(self.subjects, self.jobs):
                if subject.item is self.album:
                    tagger.request_album_toptags()
                    tagger.request_all_track_toptags()
                    tagger.request_all_artist_toptags()
                else:
                    tagger.request_track_toptags()
                    tagger.request_artist_toptags()
        except Exception:
            _active.pop(id(self.owner), None)
            raise

    def _finished(self):
        self.pending -= 1
        if self.pending or _active.get(id(self.owner)) is not self:
            return
        try:
            if not getattr(self.album, 'loaded', True):
                return
            if any(job.errors for job in self.jobs):
                log.warning('Last.fm.ng: some lookups failed, keeping existing tags')
            if any(subject.item.metadata is not subject.live for subject in self.subjects):
                return
            attached = {id(track) for track in getattr(self.album, 'tracks', self.tracks)}
            if any(track.album is not self.album or id(track) not in attached
                   for track in self.tracks):
                return
            for subject, tagger in zip(self.subjects, self.jobs):
                if subject.item is self.album:
                    tagger.process_album_tags()
                else:
                    # A normal album load copies the album into each track
                    # before evaluating that track's fallback.
                    if self.full and not self.jobs[0].errors:
                        for key in self.album_fields:
                            subject.metadata[key] = _values(self.subjects[0].metadata, key)
                    tagger.process_track_tags()
            for subject, tagger in zip(self.subjects, self.jobs):
                subject.apply(tagger)
        finally:
            _active.pop(id(self.owner), None)
            # Do not keep a cycle of taggers, Qt objects and loaded albums.
            self.jobs.clear()


def load_standalone(track, api=None):
    """NonAlbumTrack does not wait for album tasks before copying file metadata."""
    _Refresh(track.album, [track], False, None, False, api).start()


def refresh_albums(objs, *, only_categories=None, artist_only=False, api=None):
    """Refresh selected items in place. Selecting an album includes its tracks."""
    targets = {}
    for obj in objs or ():
        full = hasattr(obj, 'tracks')
        album = obj if full else getattr(obj, 'album', None)
        if album is None or not getattr(album, 'loaded', True):
            continue
        if not hasattr(obj, 'metadata') or not getattr(obj, 'loaded', True):
            continue
        if getattr(album, 'id', None) == 'NATS':
            for track in (album.tracks if full else [obj]):
                if getattr(track, 'loaded', True):
                    targets[id(track)] = (album, [track], False)
            continue
        refreshable = getattr(album, 'can_refresh', True)
        if not (refreshable() if callable(refreshable) else refreshable):
            continue
        if full:
            targets[id(album)] = (album, list(album.tracks), True)
        else:
            _, tracks, whole = targets.setdefault(id(album), (album, [], False))
            if not whole and obj not in tracks:
                tracks.append(obj)
    started = []
    for key, (album, tracks, full) in targets.items():
        if key in _active:
            continue
        job = _Refresh(album, tracks, full, only_categories,
                       _request_artist if artist_only else True, api)
        job.start()
        if album not in started:
            started.append(album)
    return started
