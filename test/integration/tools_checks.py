"""Options, retries and failure handling with real Picard and local HTTP replies."""
import csv
import logging
import os
from unittest.mock import patch

from lastfm_mock import decode_query
import scenario


def _preview(s, page):
    page._on_preview()
    s.check(s.env.pump(lambda: page.preview_btn.isEnabled(), 20), 'preview completed')
    tree = page.preview_tree
    return {tree.topLevelItem(i).text(0).split('  ')[0]: tree.topLevelItem(i)
            for i in range(tree.topLevelItemCount())}


def _settings(s):
    saved = s.user_text()
    settings = s.settings
    text = saved + '\n[category-genre]\n    limit = 3\n'
    settings.set_user_config_text(text)
    page = s.page()
    page.cat_combo.setCurrentIndex(page.cat_combo.findText('genre'))
    page.cat_limit_spin.setValue(2)
    page.check()
    page.save()
    s.check(s.user_text().count('limit =') == 1 and page.cat_limit_spin.value() == 2,
            'an indented setting is updated in place')
    s.check(settings.get_user_config_backup() == text, 'the previous settings were backed up')
    page._on_restore()
    s.check(page.cat_limit_spin.value() == 3 and s.user_text() != text,
            'restore can be reviewed before saving')
    page.check()
    page.save()
    s.check(page.cat_limit_spin.value() == 3, 'restore survives saving')
    exported = os.path.join(s.env.package_dir, 'test-export.ini')
    settings.export_user_config(exported, s.user_text())
    s.check(settings.import_user_config(exported) == s.user_text(), 'settings export round-trips')
    settings.set_user_config_text(saved)


def _editor(s):
    tools = s.env.plugin_module('tools_ui')
    album = s.albums[scenario.LUNGS]
    s.env.tagger.window.selected_objects = [album]
    page = s.page()
    page.preview_scope_combo.setCurrentIndex(1)
    original = album.tracks[0].metadata['genre']
    def add_rule():
        widgets = tools.W
        dialog = widgets.QApplication.activeModalWidget()
        try:
            artist, title = dialog.findChildren(widgets.QLineEdit)
            artist.setText(album.metadata['albumartist'])
            title.setText(album.metadata['album'])
            dialog.findChild(widgets.QComboBox).setCurrentText('genre')
            dialog.findChild(widgets.QPlainTextEdit).setPlainText('Corrected\nSecond')
            box = widgets.QDialogButtonBox
            flags = getattr(box, 'StandardButton', box)
            dialog.findChild(box).button(flags.Ok).click()
        finally:
            if dialog is not None and dialog.isVisible():
                dialog.reject()

    tools.QtCore.QTimer.singleShot(0, add_rule)
    tools.edit_rule(page)
    s.check(page.rules_tree.topLevelItemCount() == 1, 'the rule editor adds a release override')
    rows = _preview(s, page)
    s.check(rows['genre'].text(3) == original and rows['genre'].text(2).startswith('Corrected, Second'),
            'before and after show the original and unsaved override')
    page.mode_combo.setCurrentIndex(page.mode_combo.findText('fill_empty'))
    s.check(_preview(s, page)['genre'].text(2).startswith(original),
            'preview keeps existing values for fill_empty')
    page.mode_combo.setCurrentIndex(page.mode_combo.findText('append'))
    s.check(_preview(s, page)['genre'].text(2).startswith(original + ', Corrected'),
            'preview shows a merged append')
    s.check(album.tracks[0].metadata['genre'] == original, 'preview did not change the track')
    saved = s.user_text()
    page.check()
    page.save()
    s.check(s.page().rules_tree.topLevelItemCount() == 1, 'the override survives reopening Options')
    s.settings.set_user_config_text(saved)
    page = s.page()
    s.check(page.report_tree.topLevelItemCount() >= len(album.tracks), 'batch history includes tracks')
    page.report_search.setText('Florence')
    output = os.path.join(s.env.package_dir, 'test-report.csv')
    with patch.object(tools.W.QFileDialog, 'getSaveFileName', return_value=(output, 'CSV')):
        tools.export_report(page)
    with open(output, encoding='utf-8-sig', newline='') as fh:
        rows = list(csv.DictReader(fh))
    s.check(rows and all('Florence' in row['Artist'] for row in rows),
            'CSV export is limited to the filtered report')


def _network(s):
    page = s.page()
    mock = s.env.mock
    page.api_key_edit.setText('synthetic-test-key')
    requests = []
    replies = [
        (200, {'toptags': {'tag': []}}),
        (403, {'error': 10, 'message': 'key rejected'}),
        (200, {'error': 29, 'message': 'rate limit'}),
    ]

    def answer(query):
        requests.append(decode_query(query))
        return replies[min(len(requests), len(replies)) - 1]

    with patch.object(mock, 'answer', answer), patch.object(s.plugin, '_COOLDOWNS', {}):
        page.offline_cb.setChecked(True)
        page.test_key_btn.click()
        s.check(not requests and 'offline' in page.connection_status.text().lower(),
                'offline mode prevents even a diagnostic request')
        page.preview_album_combo.setCurrentIndex(page.preview_album_combo.count() - 1)
        page.preview_artist_edit.setText('Uncached example')
        page.preview_title_edit.setText('Uncached recording')
        _preview(s, page)
        s.check(not requests and 'offline' in page.preview_status_label.text().lower(),
                'an offline miss is explained without making a request')
        page.offline_cb.setChecked(False)
        page.test_key_btn.click()
        s.check(s.env.pump(page.test_key_btn.isEnabled, 20) and len(requests) == 1
                and requests[0]['api_key'] == 'synthetic-test-key'
                and 'accepted' in page.connection_status.text(),
                'connection diagnostics test the unsaved key')
        logged = []
        capture = logging.Handler()
        capture.emit = lambda record: logged.append(record.getMessage())
        logger = s.plugin.log.main_logger
        logger.addHandler(capture)
        try:
            page.test_key_btn.click()
            s.check(s.env.pump(page.test_key_btn.isEnabled, 20)
                    and 'failed' in page.connection_status.text().lower(),
                    'connection diagnostics reject a bad key')
        finally:
            logger.removeHandler(capture)
        s.check('synthetic-test-key' not in str(logged) and s.plugin._network_log not in logger.filters,
                'Picard HTTP errors hide the API key and release the temporary filter')
        with patch.object(s.plugin.log, 'warning') as warning:
            _preview(s, page)
            s.check('rate limit' in page.preview_status_label.text().lower(),
                    'Preview distinguishes rate limiting from a valid empty answer')
            s.check('synthetic-test-key' not in str(warning.call_args_list),
                    'network warnings omit the API key')
        s.check(s.plugin.diagnostics_stats()['cooldown_seconds'] > 0, 'diagnostics report a cooldown')
        # Preserve values entered before the track processor gets its results.
        original = s.plugin.LastFMTagger.process_track_tags

        def prefill(tagger):
            tagger.metadata['genre'] = ['Ska', 'Blues']
            original(tagger)

        with patch.dict(s.env.tagger.albums), \
                patch.object(s.plugin, 'TAG_CACHE', s.plugin.TagCache(disk_enabled=False)), \
                patch.object(s.plugin.LastFMTagger, 'process_track_tags', prefill):
            mark = len(requests)
            album = s.env.new_album(scenario.LUNGS)
            s.check(s.load(album, timeout=30) and not album.errors
                    and not s.plugin.PENDING and mark == len(requests),
                    'an uncached album loads during cooldown without more requests')
            s.check(album.tracks and all(
                track.metadata.getall('genre') == ['Ska', 'Blues'] and not track.metadata['mood']
                for track in album.tracks
            ), 'failed lookups preserve every existing genre and leave missing fields empty')
            page.report_filter.setCurrentIndex(1)
            s.check(page.report_tree.topLevelItemCount() >= len(album.tracks) + 1,
                    'the batch report lists failed lookups for the album and its tracks')


def run(s):
    saved = s.user_text()
    try:
        _settings(s)
        _editor(s)
        _network(s)
    finally:
        s.settings.set_user_config_text(saved)
