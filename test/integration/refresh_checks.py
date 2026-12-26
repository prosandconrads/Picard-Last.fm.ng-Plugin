"""Real Picard tracks and linked files, kept entirely in the test work directory."""
import os
from unittest.mock import MagicMock, patch

from picard.album import NatAlbum
from picard.file import File
from picard.track import NonAlbumTrack

import scenario


def _link(s, track, index):
    # A real File with only in-memory metadata. No file is created, opened or saved.
    path = os.path.join(s.env.package_dir, f'virtual-{index}.mp3')
    file = File(path)
    file.orig_metadata.copy(track.metadata)
    file.metadata.copy(track.metadata)
    file.state = File.State.NORMAL if s.env.major == 3 else File.NORMAL
    file.move(track)
    return file


def _trigger(s, item, actions, action_type):
    window = s.env.tagger.window
    window.selected_objects = [item]
    action = action_type()
    action.trigger()
    s.check(actions.is_refreshing(item), 'the action starts a refresh')
    s.check(s.env.pump(lambda: not actions.is_refreshing(item), 60),
            'the in-place refresh completes')


def _linked_files(s, actions):
    album = s.env.new_album(scenario.LUNGS)
    if not s.check(s.load(album), 'the refresh fixture loads'):
        return
    one, two = album.tracks[:2]
    first, second = _link(s, one, 1), _link(s, two, 2)
    for file in (first, second):
        file.metadata['title'] = 'Unsaved title'
        file.metadata['customnote'] = 'My own note'
        file.update()
    first.metadata['genre'] = 'My genre'
    album.metadata['albumgenre'] = 'My album genre'
    two.metadata['mood'] = 'My mood'
    before_grouping = one.metadata['grouping']
    before_genre = one.metadata['genre']
    s.settings.save_user_config({
        'category-genre': {'titlecase': 'False'},
        'category-grouping': {'titlecase': 'False'},
    })
    mark = s.env.mock.mark()
    QtCore, QtWidgets = actions.import_qt('QtCore', 'QtWidgets')

    class CategoryDialog(QtWidgets.QDialog):
        def showEvent(self, event):
            super().showEvent(event)
            # The offscreen platform may not assign an active modal widget.
            # Drive the actual dialog only once Qt has shown its controls.
            QtCore.QTimer.singleShot(0, self.choose_genre)

        def choose_genre(self):
            try:
                for box in self.findChildren(QtWidgets.QCheckBox):
                    box.setChecked(box.text() in ('genre', 'Refresh only artist lookups'))
            finally:
                self.accept()

    with patch.object(QtWidgets, 'QDialog', CategoryDialog):
        _trigger(s, one, actions, actions.RefreshSelectedLastFmTags)
    requests = s.env.mock.since(mark)
    s.check(requests and all(r['method'] == 'artist.gettoptags' for r in requests),
            'artist refresh reuses cached track results')
    s.check(one.metadata['genre'] and one.metadata['genre'] != before_genre
            and one.metadata['grouping'] == before_grouping,
            'only the selected category is updated')
    s.check(first.metadata['genre'] == 'My genre',
            'a file-specific override of a refreshed field is preserved')

    _trigger(s, album, actions, actions.RefreshLastFmTags)
    s.check(album.loaded and album.tracks[:2] == [one, two],
            'refresh keeps the original tracks attached')
    s.check(album.metadata['albumgenre'] == 'My album genre',
            'manual album edits survive an album refresh')
    history = s.env.plugin_module('reports').HISTORY
    row = next(row for row in history if row['scope'] == 'album')
    s.check('albumgenre' not in row['changed'].split(', '),
            'history excludes a protected manual edit from the changes')
    s.check(two.metadata['mood'] == 'My mood', 'manual track edits survive an album refresh')
    s.check(all(file.metadata['title'] == 'Unsaved title'
                and file.metadata['customnote'] == 'My own note'
                for file in (first, second)), 'both linked files keep unsaved edits')
    s.check(first.metadata['grouping'] == one.metadata['grouping'] != before_grouping,
            'a refreshed tag reaches the linked file')

    mark = s.env.mock.mark()
    with patch.object(s.plugin.TAG_CACHE, 'lookup', return_value=(None, False)):
        actions.refresh_albums([one], artist_only=True)
        s.env.pump(lambda: not actions.is_refreshing(one), 60)
    requests = s.env.mock.since(mark)
    s.check(requests and all(r['method'] == 'artist.gettoptags' for r in requests),
            'artist-only mode skips missing track results on a cold cache')


def _standalone(s, actions):
    tagger = s.env.tagger
    recording = scenario.release_json(scenario.LUNGS)['media'][0]['tracks'][0]['recording']
    with patch.object(tagger, 'nats', NatAlbum(), create=True):
        track = NonAlbumTrack(recording['id'])
        tagger.nats.tracks.append(track)
        if s.env.major == 2:
            tagger.nats.item = MagicMock()
            track.item = MagicMock()

        def get_track(key, handler, **kwargs):
            handler(recording, None, None)

        with patch.object(tagger.mb_api, 'get_track_by_id', get_track):
            track.load()
            file = _link(s, track, 3)
            s.check(s.env.pump(lambda: not actions.is_refreshing(track), 60),
                    'standalone lookup completes')
            s.check(track.loaded and not track.errors and
                    track.metadata['genre'] not in ('', scenario.UNKNOWN)
                    and track.metadata['genre'] == file.metadata['genre']
                    == track.orig_metadata['genre'],
                    'standalone tags reach the track and its linked file')
            file.metadata['customnote'] = 'Keep this'
            mark = s.env.mock.mark()
            _trigger(s, track, actions, actions.RefreshLastFmTags)
            s.check(any(r['method'] == 'track.gettoptags' for r in s.env.mock.since(mark))
                    and file.metadata['customnote'] == 'Keep this',
                    'standalone refresh fetches tags and preserves file edits')


def run(s):
    actions = s.env.plugin_module('actions')
    tagger = s.env.tagger
    settings = s.settings
    saved = s.user_text()
    fixture = (f'[global]\nlastfm_host = {settings.LASTFM_HOST}\n'
               f'lastfm_port = {settings.LASTFM_PORT}\n')
    try:
        settings.set_user_config_text(fixture)
        with patch.dict(tagger.albums), patch.object(tagger.window, 'selected_objects', []), \
                patch.object(tagger, '_acoustid', MagicMock(), create=True), \
                patch.object(tagger, 'acoustidmanager', MagicMock(), create=True), \
                patch.object(tagger, 'isrc_submit_manager', MagicMock(), create=True):
            _linked_files(s, actions)
            _standalone(s, actions)
    finally:
        settings.set_user_config_text(saved)
