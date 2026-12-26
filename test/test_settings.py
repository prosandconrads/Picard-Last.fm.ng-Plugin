import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

if __package__:
    from .test_plugin import _FakeConfigSection, options, settings
else:
    from test_plugin import _FakeConfigSection, options, settings


class TestSettingsPersistence(unittest.TestCase):
    def setUp(self):
        self.section = _FakeConfigSection()
        self.store = settings.PicardConfigStore(self.section)
        settings.set_user_store(self.store)
        self.addCleanup(settings.set_user_store, None)

    def test_advanced_and_widgets_are_committed_as_one_validated_change(self):
        draft = '[global]\ncollect_unused = pending\n'
        updates = {'global': {'collect_unused': 'True'}}
        self.assertIsNone(settings.check_user_config(updates, draft))
        with mock.patch.object(self.store, 'write', wraps=self.store.write) as write:
            settings.save_user_config(updates, user_text=draft)
            write.assert_called_once_with('[global]\ncollect_unused = True\n')
        self.assertTrue(settings.ENABLE_COLLECT_UNUSED)
        self.assertEqual(settings.get_user_config_backup(), '')
        before = self.store.read()
        with self.assertRaises(ValueError):
            settings.set_user_config_text(draft)
        self.assertEqual(self.store.read(), before)
        self.assertEqual(settings.get_user_config_backup(), '')
        self.assertTrue(settings.ENABLE_COLLECT_UNUSED)

    def test_indented_options_keep_siblings_comments_and_continuations(self):
        original = (
            '[global]\r\n'
            '    exclude = changed,\r\n'
            '        min_score = not a key\r\n'
            '    ; comment\r\n'
            '    Min_Score = 23\r\n'
            '    cache_enabled = True\r\n'
        )
        settings.set_user_config_text(original)
        settings.save_user_config({'global': {'min_score': 11}})
        self.assertEqual(self.store.read(), original.replace('23', '11'))
        self.assertEqual(settings.MIN_SCORE, 11)
        self.assertEqual(settings.get_user_config_backup(), original)
        settings.set_user_config_text(settings.get_user_config_backup())
        self.assertEqual(settings.MIN_SCORE, 23)
        self.assertEqual(settings.get_user_config_backup(), original.replace('23', '11'))

    def test_malformed_saved_text_never_partially_applies(self):
        self.store.write('[global]\nmin_score = 75\nmin_score = 42\n')
        settings.reload_config()
        self.assertEqual(settings.MIN_SCORE, 1)
        self.assertIn('42', settings.get_user_config_text())

    def test_invalid_numbers_modes_and_flags_are_rejected(self):
        for section, key, value in (
            ('category-genre', 'threshold', 'nan'),
            ('category-genre', 'threshold', 'inf'),
            ('category-genre', 'threshold', '1.01'),
            ('category-genre', 'limit', '-1'),
            ('category-defaults', 'limit', 'many'),
            ('category-defaults', 'mode', 'erase'),
            ('global', 'lastfm_port', '65536'),
            ('global', 'cache_ttl_days', '4294967296'),
            ('global', 'offline', 'maybe'),
            ('weights', 'album', '-1'),
        ):
            with self.subTest(key=key, value=value):
                error = settings.check_user_config({section: {key: value}})
                self.assertIn(key, error)
        self.assertEqual(self.store.read(), '')

    def test_offline_preview_does_not_change_the_saved_value(self):
        self.assertFalse(settings.OFFLINE)
        with settings.Overrides({'global': {'offline': True}}):
            self.assertTrue(settings.OFFLINE)
        self.assertFalse(settings.OFFLINE)

    def test_promoting_literal_globs_and_commas_does_not_broaden_a_category(self):
        tags = ['*', '?', ',', 'what?', '[x]*', 'foo, bar']
        extra = options.format_tag_list(', '.join(map(options.literal_tag_pattern, tags)))
        with settings.Overrides({'searchlist-extra': {'genre': extra}}):
            genre = next(c for c in settings.CATEGORIES if c.name == 'genre')
            for tag in tags:
                self.assertIn(tag, genre.searchlist)
            for tag in ('a', 'other ambiguous tag', 'what!', 'foo', 'bar'):
                self.assertNotIn(tag, genre.searchlist)

    def test_import_export_only_stage_the_user_text(self):
        text = '[global]\noffline = True\n; café\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'export.ini'
            settings.export_user_config(path, text)
            self.assertEqual(path.read_text(encoding='utf-8'), text)
            self.assertEqual(settings.import_user_config(path), text)
            path.write_text('[global]\nlastfm_port = 0\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                settings.import_user_config(path)
        self.assertFalse(settings.OFFLINE)
        self.assertEqual(self.store.read(), '')

    def test_picard2_failure_preserves_current_file_and_cleans_temporary_file(self):
        settings.set_user_store(None)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.ini'
            previous = '[global]\r\nmin_score = 4\r\n'
            path.write_bytes(previous.encode('utf-8'))
            replace = os.replace

            def fail_current(src, dst):
                if Path(dst) == path:
                    raise OSError('locked file')
                replace(src, dst)

            with mock.patch.object(settings.os, 'replace', side_effect=fail_current):
                with self.assertRaises(OSError):
                    settings.save_user_config({'global': {'min_score': 17}}, path=path)
            self.assertEqual(path.read_bytes(), previous.encode('utf-8'))
            self.assertEqual(list(Path(folder).glob('.lastfmng-*')), [])
            settings.save_user_config({'global': {'min_score': 17}}, path=path)
            self.assertEqual(path.with_suffix('.ini.bak').read_bytes(), previous.encode('utf-8'))
            self.assertIn('min_score = 17', path.read_text(encoding='utf-8'))
