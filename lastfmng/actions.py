"""
Context menu actions for albums and tracks.
"""
from picard import log

from . import plugin

try:
    from picard.plugin3.api import BaseAction as _BaseAction
except ImportError:
    try:
        from picard.ui.itemviews import BaseAction as _BaseAction
    except ImportError:
        _BaseAction = None

REFRESH_TITLE = 'Refresh Last.fm tags'


def albums_of(objs):
    """The albums behind a selection of albums and tracks, each of them once."""
    albums = []
    for obj in objs or []:
        album = obj if hasattr(obj, 'tracks') else getattr(obj, 'album', None)
        if album is None or not hasattr(album, 'load') or not getattr(album, 'id', None):
            continue
        if not any(album is known for known in albums):
            albums.append(album)
    return albums


def _can_refresh(album):
    # a method on Picard 2, a property on Picard 3
    value = getattr(album, 'can_refresh', True)
    return bool(value() if callable(value) else value)


def refresh_albums(objs):
    """
    Fetch the Last.fm tags of the selected albums again.

    Drops the cached answers the albums were tagged from, then reloads them,
    which runs the plugin's lookups against Last.fm instead of the cache.
    Returns the albums that were reloaded.
    """
    refreshed = []
    for album in albums_of(objs):
        if not _can_refresh(album):
            continue
        dropped = plugin.forget_album(album.id)
        log.info('Refreshing Last.fm tags of %s (%d cached lookups dropped)',
                 album.id, dropped)
        album.load(priority=True, refresh=True)
        refreshed.append(album)
    return refreshed


if _BaseAction is not None:
    class RefreshLastFmTags(_BaseAction):
        NAME = REFRESH_TITLE   # Picard 2
        TITLE = REFRESH_TITLE  # Picard 3

        def callback(self, objs):
            refresh_albums(objs)
else:
    RefreshLastFmTags = None
