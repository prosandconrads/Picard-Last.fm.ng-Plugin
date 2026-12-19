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

try:
    import picard.plugin3  # noqa: F401
    _IS_PICARD_V3 = True
except ImportError:
    _IS_PICARD_V3 = False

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


def _run_track_processor(album, metadata, track_node, release_node, api=None):
    log.info('received track metadata trigger')
    lfmws = LastFMTagger(album, metadata, release_node, load_tracks=False, api=api)
    lfmws.before_finalize.append(lfmws.process_track_tags)

    lfmws.request_track_toptags()
    lfmws.request_artist_toptags()


def _run_album_processor(album, metadata, release_node, api=None):
    log.info('received album metadata trigger')
    lfmws = LastFMTagger(album, metadata, release_node, load_tracks=True, api=api)
    lfmws.before_finalize.append(lfmws.process_album_tags)

    lfmws.request_album_toptags()
    lfmws.request_all_track_toptags()
    lfmws.request_all_artist_toptags()


def track_metadata_processor(album, metadata, track_node, release_node):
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


def _track_metadata_processor_v3(api, album, metadata, track_node, release_node):
    _run_track_processor(album, metadata, track_node, release_node, api=api)


def _album_metadata_processor_v3(api, album, metadata, release_node):
    _run_album_processor(album, metadata, release_node, api=api)


def enable(api):
    """Picard 3.0 Plugin API v3 entry point."""
    api.register_track_metadata_processor(_track_metadata_processor_v3)
    api.register_album_metadata_processor(_album_metadata_processor_v3)
    if hasattr(api, 'register_script_function'):
        api.register_script_function(func_set2, 'set2')
    if LastFMOptionsPage is not None and hasattr(api, 'register_options_page'):
        api.register_options_page(LastFMOptionsPage)


def disable(api=None):
    """Picard 3.0 Plugin API v3 cleanup hook."""
    return None


if not _IS_PICARD_V3:
    from picard.metadata import register_album_metadata_processor
    from picard.metadata import register_track_metadata_processor
    from picard.script import register_script_function

    register_track_metadata_processor(track_metadata_processor)
    register_album_metadata_processor(album_metadata_processor)
    register_script_function(func_set2, 'set2')

    if LastFMOptionsPage is not None:
        try:
            from picard.ui.options import register_options_page
            register_options_page(LastFMOptionsPage)
        except ImportError:
            pass
