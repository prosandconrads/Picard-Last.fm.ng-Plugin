"""
Last.fm.ng plugin
-----------------

This plugin is supposed to be used with the following naming rules::

    $rreplace(%subdirectory%/$if2(%albumgrouping%,Unknown)/$if2(%albumartist%,%artist%) - $if($if2(%originalyear%,%originaldate%,%date%),$left($if2(%originalyear%,%originaldate%,%date%),4),0000) - $replace(%album%,...,…)/$replace(%album%,...,…) - $if($ne(1,%totaldiscs%),%discnumber%,)$num(%tracknumber%,2) - %artist% - %title%,[*|:"<>?],~)

It builds a basic directory structure using the `%subdirectory%` and
`%albumgrouping%` variables.

Set this script, to get the proper `%subdirectory%`::

$set(subdirectory,Archive Albums)
$if($in(%releasetype%,soundtrack),
    $set(subdirectory,Archive Soundtracks)
    $set(genre,Soundtrack)
)
$if($in(%releasetype%,compilation),
    $if($eq(%albumartist%,Various Artists),
        $set(subdirectory,Archive Compilations))
)

It puts all albums, that look like soundtracks or compilations in a different
top-level directory, than "normal" albums. Also it adds a tag called
"Soundtrack" to all tracks that are soundtracks. Remove the `set2()` line
if you do not want that.

    The `set2()` script function is non-standard and included in the plugin!
    You may need to restart Picard after activating the plugin, to have it
    recognize the command.

The `%albumgrouping%` is determined per album by the plugin.

Unfortunately the album-plugin processor is not called for non-album tracks, so
you won't have an `%albumgrouping%` set. Use the following script to put those
in a separate directory without grouping-subdirectories::

    $if($eq(%album%,[non-album tracks]),
        $set(subdirectory,Archive Non-Album)
    )

In addition to creating the basic directory structure, the naming rules create
the filename and album-directory with some character cleanup. The resulting
album-directory will consist of::

    %albumartist% or %artist%
    %originalyear% or %date% or "0000"
    %album% (with "..." replaced by "…")

The filenames will be::

    %album% (with "..." replaced by "…")
    %tracknumber% (prepended with %discnumber% if there is more than one)
    %artist%
    %title%

In addition the special characters `*|:"<>?` are replaced by `~` in the whole
string.
"""
from picard import log

from . import settings
from .actions import RefreshLastFmTags, RefreshSelectedLastFmTags
from .compat import IS_PICARD_V3 as _IS_PICARD_V3
from .meta import (
    PLUGIN_API_VERSIONS,
    PLUGIN_AUTHOR,
    PLUGIN_DESCRIPTION,
    PLUGIN_LICENSE,
    PLUGIN_LICENSE_URL,
    PLUGIN_NAME,
    PLUGIN_URL,
    PLUGIN_VERSION,
)
from .options import LastFMOptionsPage
from .plugin import LastFMTagger
from .refresh import load_standalone, remember_inputs
from .script import func_set2

__all__ = [
    'PLUGIN_API_VERSIONS',
    'PLUGIN_AUTHOR',
    'PLUGIN_DESCRIPTION',
    'PLUGIN_LICENSE',
    'PLUGIN_LICENSE_URL',
    'PLUGIN_NAME',
    'PLUGIN_URL',
    'PLUGIN_VERSION',
    'album_metadata_processor',
    'disable',
    'enable',
    'track_metadata_processor',
]


def _run_track_processor(album, metadata, track_node, release_node, api=None, track=None):
    log.info('received track metadata trigger')
    remember_inputs(metadata, 'track')
    if getattr(album, 'id', None) == 'NATS':
        # Picard 2 supplies only the container. A recording can occur more
        # than once, so locate the specific track by its metadata object.
        if track is None:
            track = next((t for t in album.tracks if t.metadata is metadata), None)
        if track is not None:
            load_standalone(track, api)
            return
    lfmws = LastFMTagger(album, metadata, release_node, load_tracks=False, api=api)
    lfmws.before_finalize.append(lfmws.process_track_tags)

    lfmws.request_track_toptags()
    lfmws.request_artist_toptags()


def _run_album_processor(album, metadata, release_node, api=None):
    log.info('received album metadata trigger')
    remember_inputs(metadata, 'album')
    lfmws = LastFMTagger(album, metadata, release_node, load_tracks=True, api=api)
    lfmws.before_finalize.append(lfmws.process_album_tags)

    lfmws.request_album_toptags()
    lfmws.request_all_track_toptags()
    lfmws.request_all_artist_toptags()


def track_metadata_processor(album, metadata, track_node, release_node=None):
    """
    Determine track metadata using track and artist last.fm tags (Picard 2.x).
    """
    _run_track_processor(album, metadata, track_node, release_node)


def album_metadata_processor(album, metadata, release_node):
    """
    Determine album metadata using album, all artist, and all track last.fm
    tags in the album (Picard 2.x).
    """
    _run_album_processor(album, metadata, release_node)


def _album_of(item):
    """
    Picard 3 hands track processors the ``Track``; Picard 2 handed them the
    ``Album``. Requests are counted per album, so resolve it either way.
    """
    if hasattr(item, 'add_task'):
        return item
    return getattr(item, 'album', None) or item


def _track_metadata_processor_v3(api, track, metadata, track_node, release_node=None):
    _run_track_processor(_album_of(track), metadata, track_node, release_node,
                         api=api, track=track)


def _album_metadata_processor_v3(api, album, metadata, release_node):
    _run_album_processor(album, metadata, release_node, api=api)


def _keep_settings_in_picard_config(api):
    """
    Picard 3 removes the plugin folder, and with it a ``config.ini`` kept
    there, when the plugin is uninstalled or reinstalled. Keep the user's
    settings in Picard's own configuration instead, where they survive that.
    """
    section = getattr(api, 'plugin_config', None)
    if section is None or not hasattr(section, 'register_option'):
        return
    try:
        settings.set_user_store(settings.PicardConfigStore(section))
    except Exception as exc:
        # unusable saved settings: run on the defaults, the options page
        # shows the saved text so it can be corrected
        log.error('Last.fm.ng: cannot apply the saved settings: %s', exc)


def enable(api):
    """Picard 3.0 Plugin API v3 entry point."""
    _keep_settings_in_picard_config(api)
    api.register_track_metadata_processor(_track_metadata_processor_v3)
    api.register_album_metadata_processor(_album_metadata_processor_v3)
    if hasattr(api, 'register_script_function'):
        api.register_script_function(func_set2, 'set2')
    if LastFMOptionsPage is not None and hasattr(api, 'register_options_page'):
        api.register_options_page(LastFMOptionsPage)
    for action in (RefreshLastFmTags, RefreshSelectedLastFmTags):
        if action is None:
            continue
        if hasattr(api, 'register_album_action'):
            api.register_album_action(action)
        if hasattr(api, 'register_track_action'):
            api.register_track_action(action)


def disable(api=None):
    """Picard 3.0 Plugin API v3 cleanup hook (Picard unregisters everything)."""
    return None


if not _IS_PICARD_V3:
    from picard.metadata import register_album_metadata_processor
    from picard.metadata import register_track_metadata_processor
    from picard.script import register_script_function

    # Picard 2 files every registered object under the name of the module that
    # defines it and only activates entries filed under the plugin's own name.
    # Anything defined in a submodule (script.py, options.py) would be filed
    # as "lastfmng.script" / "lastfmng.options" and silently never used.
    func_set2.__module__ = __name__
    if LastFMOptionsPage is not None:
        LastFMOptionsPage.__module__ = __name__
    if RefreshLastFmTags is not None:
        RefreshLastFmTags.__module__ = __name__
        RefreshSelectedLastFmTags.__module__ = __name__

    register_track_metadata_processor(track_metadata_processor)
    register_album_metadata_processor(album_metadata_processor)
    register_script_function(func_set2, 'set2')

    if LastFMOptionsPage is not None:
        try:
            from picard.ui.options import register_options_page
            register_options_page(LastFMOptionsPage)
        except ImportError:
            pass

    if RefreshLastFmTags is not None:
        try:
            from picard.ui.itemviews import (
                register_album_action,
                register_track_action,
            )
            for action in (RefreshLastFmTags, RefreshSelectedLastFmTags):
                register_album_action(action)
                register_track_action(action)
        except ImportError:
            pass
