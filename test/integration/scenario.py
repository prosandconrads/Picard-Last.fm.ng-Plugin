"""
The checks run against the plugin inside real Picard code.

``run_picard2.py`` and ``run_picard3.py`` start Picard's own plugin loader,
web service and album objects (only the main window is a mock), point the
plugin at the Last.fm stand-in from ``lastfm_mock.py`` and then hand over to
``Scenario``. Everything here goes through what a user would touch: loading
albums, the options page, the context menu action.
"""
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
RELEASE_DIR = os.path.join(HERE, 'fixtures')

# releases the scenario loads; their MusicBrainz data is stored in fixtures/
LUNGS = '5cecbef0-ba7c-3ffc-8bb6-27d2216ef9df'          # Florence + the Machine
PULP_FICTION = 'da14004d-f6af-4dd7-aab7-033bef53e805'    # various artists

UNKNOWN = 'Unknown'
TYPOGRAPHIC = '\u2018\u2019\u201c\u201d\u2010\u2011\u2013\u2014\u2026'


def export_plugin(destination):
    """
    Copy the plugin into ``destination`` the way Picard 3 gets it from git:
    ``MANIFEST.toml``, ``__init__.py`` and the ``lastfmng`` package.
    Returns the path of the ``lastfmng`` package folder.
    """
    import shutil

    if os.path.exists(destination):
        shutil.rmtree(destination)
    os.makedirs(destination)
    for name in ('MANIFEST.toml', '__init__.py'):
        shutil.copy(os.path.join(REPO, name), os.path.join(destination, name))
    package = os.path.join(destination, 'lastfmng')
    shutil.copytree(
        os.path.join(REPO, 'lastfmng'), package,
        ignore=shutil.ignore_patterns(
            '__pycache__', 'config.ini', 'config.ini.bak', 'lastfm.ini', '*.db', '.lastfmng-*'
        ),
    )
    return package


def point_plugin_at(package_dir, port):
    """Make the plugin talk to the Last.fm stand-in on ``port``."""
    with open(os.path.join(package_dir, 'config.ini'), 'w', encoding='utf-8') as fh:
        fh.write(
            '; written by the integration test\n'
            '[global]\n'
            'lastfm_host = 127.0.0.1\n'
            f'lastfm_port = {port}\n'
        )


def release_json(mbid):
    import json

    with open(os.path.join(RELEASE_DIR, f'release-{mbid}.json'), encoding='utf-8') as fh:
        return json.load(fh)


class Scenario:
    """
    ``env`` is provided by the runner and offers:

    ``major`` (2 or 3), ``mock`` (LastFmMock), ``tagger``, ``package_dir``,
    ``pump(condition, timeout)``, ``new_album(mbid)``, ``options_pages()``,
    ``actions(kind)``, ``script_function_names()``, ``plugin_module(name)``,
    ``picard_config_text()`` (Picard 3: the settings kept in Picard's config)
    and ``screenshot_dir`` (optional).
    """

    def __init__(self, env):
        self.env = env
        self.problems = []
        self.settings = env.plugin_module('settings')
        self.plugin = env.plugin_module('plugin')
        self.unused = env.plugin_module('unused')
        self.albums = {}

    # -- reporting ---------------------------------------------------------
    def stage(self, title):
        print(f'\n=== {title}', flush=True)

    def check(self, ok, label, detail=''):
        if ok:
            print(f'  ok    {label}', flush=True)
        else:
            print(f'  FAIL  {label}' + (f': {detail}' if detail else ''), flush=True)
            self.problems.append(label)
        return bool(ok)

    def run(self):
        steps = (
            self.registration,
            self.settings_round_trip,
            self.load_albums,
            self.cache_and_refresh,
            self.tools_and_failures,
            self.safe_refresh,
            self.editor_and_preview,
            self.unused_tags,
        )
        for step in steps:
            self.stage(step.__name__.replace('_', ' '))
            try:
                step()
            except Exception:
                traceback.print_exc(file=sys.stdout)
                self.problems.append(f'{step.__name__} raised')
        if self.env.mock.misses and not self.env.mock.record:
            self.stage('requests without a fixture')
            for key in sorted(set(self.env.mock.misses)):
                print('  ', key)
            print('  Re-record the fixtures with --record if these lookups are intended.')
            self.problems.append('fixture misses')
        return self.problems

    def tools_and_failures(self):
        import tools_checks
        tools_checks.run(self)

    def safe_refresh(self):
        import refresh_checks
        refresh_checks.run(self)

    # -- helpers -----------------------------------------------------------
    def page(self):
        pages = self.env.options_pages()
        page = pages[0]()
        page.load()
        return page

    def user_text(self):
        return self.settings.get_user_config_text()

    def load(self, album, timeout=120):
        album.load()
        return self.env.pump(lambda: album.loaded, timeout)

    def track_values(self, album, key):
        return [track.metadata[key] for track in album.tracks]

    def screenshot(self, page, name):
        directory = getattr(self.env, 'screenshot_dir', None)
        if not directory:
            return
        os.makedirs(directory, exist_ok=True)
        page.resize(760, 640)
        for index in range(page.tabs.count()):
            page.tabs.setCurrentIndex(index)
            self.env.pump(lambda: False, 0.05)
            title = page.tabs.tabText(index).lower().replace(' ', '-')
            page.grab().save(os.path.join(directory, f'{name}-{index}-{title}.png'))

    # -- steps -------------------------------------------------------------
    def registration(self):
        pages = self.env.options_pages()
        self.check(len(pages) == 1, 'options page is registered', f'{len(pages)} pages')
        self.check('set2' in self.env.script_function_names(), '$set2 is registered')
        for kind in ('album', 'track'):
            titles = [
                getattr(action, 'TITLE', None) or getattr(action, 'NAME', None)
                for action in self.env.actions(kind)
            ]
            self.check(
                'Refresh Last.fm tags' in titles,
                f'"Refresh Last.fm tags" is in the {kind} context menu', str(titles),
            )

        from picard.metadata import Metadata
        from picard.script import ScriptParser

        metadata = Metadata()
        metadata['genre'] = 'Rock'
        ScriptParser().eval('$set2(genre,Soundtrack)$set2(genre,Rock)', metadata)
        self.check(
            metadata.getall('genre') == ['Rock', 'Soundtrack'],
            '$set2 appends without duplicating', str(metadata.getall('genre')),
        )

    def settings_round_trip(self):
        settings = self.settings
        config_ini = os.path.join(self.env.package_dir, 'config.ini')
        with open(config_ini, encoding='utf-8') as fh:
            config_ini_before = fh.read()
        original = self.user_text()
        try:
            self._settings_round_trip(original, config_ini, config_ini_before)
        finally:
            # the next steps need the defaults (and the real API key) back
            settings.set_user_config_text(original)
        self.check(
            settings.MIN_SCORE == 1 and settings.ENABLE_SPLIT_ARTISTS is True,
            'settings are back to the defaults for the next steps',
        )

    def _settings_round_trip(self, original, config_ini, config_ini_before):
        settings = self.settings
        page = self.page()
        page.check()
        page.save()
        self.check(self.user_text() == original, 'saving an untouched page writes nothing')

        if self.env.major == 3:
            self.check(original == '', "Picard 3 starts without settings in Picard's config")
            self.check(
                'Picard' in settings.user_store_description(),
                "Picard 3 keeps the settings in Picard's config",
                settings.user_store_description(),
            )

        # hand-written settings with comments, as a user would have them
        settings.set_user_config_text(
            original
            + ('' if '[global]' in original else '[global]\n')
            + '; my notes\nlastfm_key = abc123\n\n'
              '[category-mood]\n# moods off\nenabled = False\n'
        )
        page = self.page()
        self.check(page.api_key_edit.text() == 'abc123', 'the page shows the saved API key')
        self.check(not page._category_boxes['mood'].isChecked(), 'the page shows mood as disabled')
        page.min_score_spin.setValue(7)
        page.mode_combo.setCurrentIndex(page.mode_combo.findText('append'))
        page._category_boxes['mood'].setChecked(True)
        page.split_artists_cb.setChecked(False)
        page.check()
        page.save()
        text = self.user_text()
        self.check(
            '; my notes' in text and '# moods off' in text and 'lastfm_key = abc123' in text,
            'comments and untouched settings survive a save',
        )
        self.check(
            'min_score = 7' in text and 'mode = append' in text
            and 'enabled = True' in text and 'split_artist_credits = False' in text,
            'changed settings are written', text,
        )
        self.check('cache_enabled' not in text, 'unchanged settings are not written')
        self.check(
            settings.MIN_SCORE == 7 and settings.ENABLE_SPLIT_ARTISTS is False,
            'saved settings are active at once',
        )

        if self.env.major == 3:
            with open(config_ini, encoding='utf-8') as fh:
                self.check(
                    fh.read() == config_ini_before,
                    'the plugin folder is not written to on Picard 3',
                )
            self.check(
                'min_score = 7' in self.env.picard_config_text(),
                "the settings are in Picard's own configuration",
            )

        # the Advanced tab edits the same text
        page = self.page()
        page.advanced_edit.setPlainText(
            page.advanced_edit.toPlainText() + '\n[translations]\nfoo bar = rock\n'
        )
        page.check()
        page.save()
        self.check(
            settings.translate_tag('foo bar') == 'rock',
            'settings typed into the Advanced tab are applied',
        )

        page = self.page()
        before = self.user_text()
        page.advanced_edit.setPlainText(before + '\n[global]\nlastfm_port = not-a-number\n')
        refused = False
        try:
            page.check()
        except Exception as exc:
            refused = exc.__class__.__name__ == 'OptionsCheckError'
        self.check(refused, 'unusable settings are refused with a message')
        page.save()
        self.check(self.user_text() == before, 'unusable settings are not saved')

        self.screenshot(page, f'picard{self.env.major}-settings')

    def load_albums(self):
        mock = self.env.mock
        for mbid in (LUNGS, PULP_FICTION):
            album = self.env.new_album(mbid)
            self.albums[mbid] = album
            mark = mock.mark()
            started = time.time()
            loaded = self.load(album)
            metadata = album.metadata if loaded else {}
            print(f"  {mbid[:8]}: loaded={loaded} in {time.time() - started:.1f}s, "
                  f'{len(mock.since(mark))} Last.fm requests, '
                  f'{len(getattr(album, "errors", []))} errors')
            if not self.check(loaded, f'{mbid[:8]} finishes loading'):
                continue
            for error in album.errors[:3]:
                print('    ALBUM ERROR:', error.strip().splitlines()[-1])
            self.check(not album.errors, f'{mbid[:8]} loads without errors')
            print(f"  {metadata['albumartist']} - {metadata['album']}: "
                  f"grouping={metadata['albumgrouping']!r} genre={metadata['albumgenre']!r} "
                  f"mood={metadata['albummood']!r}")
            for track in album.tracks[:3]:
                tm = track.metadata
                print(f"    {tm['tracknumber']:>2} {tm['artist'][:30]!r} {tm['title'][:28]!r}: "
                      f"{tm['grouping']!r} / {tm['genre']!r} / {tm['mood']!r}")

            self.check(
                metadata['albumgrouping'] not in ('', UNKNOWN),
                f'{mbid[:8]} has an album grouping', metadata['albumgrouping'],
            )
            groupings = self.track_values(album, 'grouping')
            self.check(
                all(value not in ('', UNKNOWN) for value in groupings),
                f'{mbid[:8]} every track has a grouping when it finishes loading',
                str(groupings),
            )
            # album fallback: no track is left without a value the album has
            for album_tag, track_tag in (('albumgenre', 'genre'), ('albummood', 'mood')):
                if metadata[album_tag] in ('', UNKNOWN):
                    continue
                values = self.track_values(album, track_tag)
                self.check(
                    all(value not in ('', UNKNOWN) for value in values),
                    f'{mbid[:8]} no track is without {track_tag} while the album has one',
                    str(values),
                )

            # tags must not arrive after Picard considers the album loaded
            self.env.pump(lambda: False, 1.0)
            self.check(
                self.track_values(album, 'grouping') == groupings,
                f'{mbid[:8]} no tags arrive late',
            )

        requests = mock.since(0)
        artists = [r.get('artist') for r in requests if r['method'] == 'artist.gettoptags']
        self.check(
            'Florence + the Machine' in artists,
            'a plus sign in a name reaches Last.fm intact', str(sorted(set(filter(None, artists)))[:6]),
        )
        self.check(
            any(r.get('mbid') for r in requests if r['method'] == 'artist.gettoptags'),
            'artists are looked up by MusicBrainz ID first',
        )
        # "Tim Roth and Amanda Plummer" are two artists to MusicBrainz
        credits = release_json(PULP_FICTION)['media'][0]['tracks'][0]['artist-credit']
        credited = {credit['artist']['id']: credit['name'] for credit in credits[:2]}
        asked = {r.get('mbid') for r in requests} | set(artists)
        self.check(
            all(mbid in asked or name in asked for mbid, name in credited.items()),
            'jointly credited artists are looked up one by one', str(credited),
        )
        self.check(
            not any(' and Amanda Plummer' in (artist or '') for artist in artists),
            'a joint credit is not looked up as if it were one artist',
        )
        florence = [r for r in requests if 'Florence' in r.get('artist', '')]
        self.check(
            florence and all(r['artist'] == 'Florence + the Machine' for r in florence),
            'the plus sign is intact in artist, album and track lookups alike',
            str(sorted({r['artist'] for r in florence})),
        )
        lungs = self.albums[LUNGS]
        self.check(
            any(r['method'] == 'track.gettoptags' and r.get('artist') == 'Florence + the Machine'
                for r in requests),
            'tracks of an artist with a plus sign are looked up',
        )
        del lungs
        self.check(
            not any(r.get('mbid') for r in requests if r['method'] != 'artist.gettoptags'),
            'albums and tracks are not looked up by MusicBrainz ID',
        )
        sent = ' '.join(
            str(r.get(name, '')) for r in requests for name in ('artist', 'album', 'track')
        )
        self.check(
            not any(char in sent for char in TYPOGRAPHIC),
            'typographic punctuation is sent as plain ASCII',
        )
        tracks = [r.get('track') for r in requests if r['method'] == 'track.gettoptags']
        self.check("Let's Stay Together" in tracks, 'a curly apostrophe in a title is sent straight')

    def cache_and_refresh(self):
        mock = self.env.mock
        album = self.albums[LUNGS]
        before = dict(grouping=album.metadata['albumgrouping'], genre=album.metadata['albumgenre'])

        mark = mock.mark()
        self.check(self.load(album), 'the album loads again')
        self.check(
            len(mock.since(mark)) == 0, 'a reload is answered from the cache',
            f'{len(mock.since(mark))} requests',
        )
        self.check(
            album.metadata['albumgrouping'] == before['grouping'],
            'the cached result is the same',
        )

        action_class = [
            action for action in self.env.actions('album')
            if 'Refresh Last.fm tags' in (getattr(action, 'TITLE', ''), getattr(action, 'NAME', ''))
        ][0]
        action = action_class()
        mark = mock.mark()
        actions = self.env.plugin_module('actions')
        original_tracks = list(album.tracks)
        action.callback([album])
        self.check(album.loaded, 'refresh leaves the album loaded')
        self.check(self.env.pump(lambda: not actions.is_refreshing(album), 120),
                   'the in-place refresh finishes')
        self.check(all(a is b for a, b in zip(original_tracks, album.tracks)),
                   'refresh preserves the original track objects')
        self.check(
            len(mock.since(mark)) > 10, 'the refresh asks Last.fm again',
            f'{len(mock.since(mark))} requests',
        )
        self.check(
            album.metadata['albumgrouping'] == before['grouping'],
            'the refreshed result is the same',
        )

    def editor_and_preview(self):
        mock = self.env.mock
        settings = self.settings
        album = self.albums[LUNGS]
        self.env.tagger.window.selected_objects = [album]

        def run_preview(page):
            page._on_preview()
            self.env.pump(lambda: page.preview_btn.isEnabled(), 60)
            rows = {}
            tree = page.preview_tree
            for index in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(index)
                rows[item.text(0).split('  ')[0]] = item
            return rows

        page = self.page()
        self.check(
            page.preview_album_combo.count() == len(self.albums) + 1,
            'the preview offers the loaded albums',
        )
        self.check(
            'Lungs' in page.preview_album_combo.currentText(),
            'the album selected in Picard is preselected', page.preview_album_combo.currentText(),
        )

        mark = mock.mark()
        rows = run_preview(page)
        self.check('grouping' in rows and 'genre' in rows, 'the preview lists the categories',
                   str(list(rows)))
        self.check(
            rows['grouping'].text(2) == album.metadata['albumgrouping'],
            'the album preview matches what the album was tagged with',
            f"{rows['grouping'].text(2)!r} vs {album.metadata['albumgrouping']!r}",
        )
        self.check(rows['genre'].childCount() > 0, 'the preview explains the tags of a category')
        self.check(len(mock.since(mark)) == 0, 'previewing a loaded album needs no requests')

        # try a setting without saving it, on the album with several genres
        page.preview_album_combo.setCurrentIndex(1)
        self.check('Pulp Fiction' in page.preview_album_combo.currentText(),
                   'another loaded album can be picked')
        rows = run_preview(page)
        genres_before = [v for v in rows['genre'].text(2).split(', ') if v]
        page.cat_combo.setCurrentIndex(page.cat_combo.findText('genre'))
        self.check(page.cat_limit_spin.value() == 4, 'the editor shows the genre limit')
        page.cat_limit_spin.setValue(1)
        rows = run_preview(page)
        genres_after = [v for v in rows['genre'].text(2).split(', ') if v]
        self.check(
            len(genres_before) > 1 and len(genres_after) == 1,
            'the preview uses the unsaved limit', f'{genres_before} -> {genres_after}',
        )
        genre = [c for c in settings.CATEGORIES if c.name == 'genre'][0]
        self.check(genre.limit == 4, 'previewing does not change the active settings')

        # a single track
        page.preview_album_combo.setCurrentIndex(0)
        page.preview_scope_combo.setCurrentIndex(1)
        rows = run_preview(page)
        track = album.tracks[0]
        self.check(
            rows['grouping'].text(2).split('  ')[0] == track.metadata['grouping'],
            'the track preview matches the track',
            f"{rows['grouping'].text(2)!r} vs {track.metadata['grouping']!r}",
        )

        # typed in by hand
        page.preview_album_combo.setCurrentIndex(page.preview_album_combo.count() - 1)
        page.preview_artist_edit.setText('Florence + the Machine')
        page.preview_album_edit.setText('Lungs')
        rows = run_preview(page)
        self.check(
            rows['grouping'].text(2) not in ('', UNKNOWN),
            'the preview works for an artist typed in by hand', rows['grouping'].text(2),
        )
        self.screenshot(page, f'picard{self.env.major}-preview')

        # now save the edit, together with another category's
        page.cat_combo.setCurrentIndex(page.cat_combo.findText('mood'))
        page.cat_threshold_spin.setValue(80)
        page.cat_extra_edit.setPlainText('wistful,\n  bittersweet, wistful')
        page.check()
        page.save()
        text = self.user_text()
        mood = [c for c in settings.CATEGORIES if c.name == 'mood'][0]
        genre = [c for c in settings.CATEGORIES if c.name == 'genre'][0]
        self.check(genre.limit == 1 and mood.threshold == 0.8, 'category edits are saved',
                   f'{genre.limit} {mood.threshold}')
        self.check(
            'bittersweet' in mood.searchlist and 'happy' in mood.searchlist,
            'additional tags extend the built-in list',
        )
        self.check(
            'limit = 1' in text and 'wistful, bittersweet' in text and 'metatag_track' not in text,
            'only the edited category options are written', text,
        )
        album = self.albums[PULP_FICTION]
        self.check(self.load(album), 'the album loads with the new settings')
        self.check(
            len(album.metadata.getall('albumgenre')) == 1,
            'the saved limit is applied when tagging', str(album.metadata.getall('albumgenre')),
        )

    def unused_tags(self):
        settings = self.settings
        unused = self.unused
        album = self.albums[PULP_FICTION]

        page = self.page()
        page.collect_unused_cb.setChecked(True)
        page.save()
        self.check(settings.ENABLE_COLLECT_UNUSED, 'collecting unused tags can be switched on')
        self.check(self.load(album), 'the album loads while collecting')
        self.check(unused.count() > 0, 'tags without a category are collected',
                   f'{unused.count()} tags')

        page = self.page()
        table = page.unused_table
        self.check(table.rowCount() > 0, 'the options page lists the collected tags')
        if not table.rowCount():
            return
        promoted = table.item(0, 0).text()
        table.selectRow(0)
        page.unused_target_combo.setCurrentIndex(page.unused_target_combo.findText('genre'))
        page._on_unused_add()
        self.check(
            promoted not in [table.item(row, 0).text() for row in range(table.rowCount())],
            'an added tag leaves the list',
        )
        ignored = table.item(0, 0).text() if table.rowCount() else None
        if ignored:
            table.clearSelection()
            table.selectRow(0)
            page._on_unused_ignore()
        self.screenshot(page, f'picard{self.env.major}-unused')
        page.check()
        page.save()

        genre = [c for c in settings.CATEGORIES if c.name == 'genre'][0]
        self.check(promoted in genre.searchlist, f'the added tag ({promoted}) is now a genre')
        self.check(
            promoted in (settings.get_config('searchlist-extra', 'genre') or ''),
            'the added tag is saved as an addition to the built-in list',
        )
        remaining = [tag for tag, _score in unused.top(1000)]
        self.check(promoted not in remaining, 'the added tag is no longer listed as unused')
        if ignored:
            self.check(
                ignored in unused.ignored() and ignored not in remaining,
                f'an ignored tag ({ignored}) is remembered',
            )
            self.check(self.load(album), 'the album loads again')
            self.check(
                ignored not in [tag for tag, _score in unused.top(1000)],
                'an ignored tag is not collected again',
            )
