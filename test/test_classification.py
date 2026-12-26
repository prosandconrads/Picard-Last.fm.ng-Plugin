import json
import unittest

if __package__:
    from . import test_plugin as base
else:
    import test_plugin as base
from lastfmng import overrides, plugin, reports, settings
from lastfmng.helpers.tags import apply_tag_weight


class TestClassification(base._WorkflowCase):
    def setUp(self):
        super().setUp()
        reports.HISTORY.clear()
        self.addCleanup(reports.HISTORY.clear)
        self.meta = base.Metadata(artist='Björk', albumartist='Björk', album='Debut',
                                  title='Human Behaviour', genre='Existing')

    def tagger(self, detached=False):
        return plugin.LastFMTagger(None, self.meta, None, detached=detached)

    def test_exclusions_cover_overflow_and_prepend(self):
        with settings.Overrides({'category-genre': {'exclude': 'jaz*, rock', 'prepend': 'grouping'}}):
            tagger = self.tagger()
            tagger.filter_and_set_metadata('track', [('rock', 100), ('jazz', 91), ('synthwave', 80)])
            self.assertEqual(self.meta['grouping'], 'Rock')
            self.assertEqual(self.meta.getall('genre'), ['Synthwave'])

    def test_zero_weight_disables_requests_and_evidence(self):
        self.assertEqual(apply_tag_weight(([('jazz', 100)], 0)), [])
        with settings.Overrides({'weights': {'track_artist': '0'}}):
            ws = base._FakeWebService()
            self.meta['albumgrouping'] = 'Jazz'
            tagger = plugin.LastFMTagger(None, self.meta, None, detached=True, webservice=ws)
            tagger.before_finalize.append(tagger.process_track_tags)
            tagger.request_artist_toptags()
            base.QtCore.QTimer.flush()
            self.assertEqual(ws.calls, [])
            self.assertEqual(self.meta['grouping'], 'Jazz')

    def test_album_override_takes_precedence_and_keeps_spelling(self):
        rules = [
            dict(artist='BJÖRK', album='debut', category='genre', tags=['artPOP', 'IDM']),
            dict(artist='Björk', category='genre', tags=['Vocal']),
        ]
        with settings.Overrides({'overrides': {'rules': json.dumps(rules)}}):
            tagger = self.tagger()
            tagger.filter_and_set_metadata('album', [])
            self.assertEqual(self.meta.getall('albumgenre'), ['artPOP', 'IDM'])
            tagger.filter_and_set_metadata('track', [('synthwave', 88)])
            self.assertEqual(self.meta.getall('genre'), ['artPOP', 'IDM'])
            self.meta['album'] = 'Post'
            tagger.filter_and_set_metadata('track', [])
            self.assertEqual(self.meta.getall('genre'), ['Vocal'])
        self.assertEqual(settings.OVERRIDES, [])

    def test_override_validation(self):
        rule = dict(artist='A', album='', category='genre', tags=['Jazz'])
        for invalid in ('invalid', 'null', '{}', [None], [{}], [dict(rule, tags='Jazz')],
                        [rule, dict(rule, artist=' a ')], [dict(rule, artist='')]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                overrides.parse_rules(invalid)

    def test_preview_preserves_multivalue_write_modes_and_is_not_logged(self):
        for mode, expected in [('append', ['Existing', 'Synthwave']), ('fill_empty', ['Existing'])]:
            with settings.Overrides({'category-genre': {'mode': mode}}):
                self.meta['genre'] = 'Existing'
                tagger = self.tagger(detached=True)
                tagger.filter_and_set_metadata('track', [('synthwave', 100)])
                genre = next(row for row in tagger.report['categories'] if row['name'] == 'genre')
                self.assertEqual(genre['before'], ['Existing'])
                self.assertEqual(genre['final'], expected)
        self.assertFalse(reports.HISTORY)

    def test_partial_failure_never_overwrites_existing_or_invents_unknown(self):
        tagger = self.tagger()
        tagger._apply_toptags('artist', plugin.LookupResult(error='Unavailable'))
        tagger._apply_toptags('track', plugin.LookupResult([('synthwave', 92), ('rock', 80)]))
        tagger.process_track_tags()
        self.assertEqual(self.meta['genre'], 'Existing')
        self.assertEqual(self.meta['grouping'], 'Rock')
        self.assertNotIn('mood', self.meta)
        self.assertEqual(reports.HISTORY[0]['errors'], 'Unavailable')

    def test_report_flags_close_cutoff_and_missing_tags(self):
        tagger = self.tagger()
        tagger.only_categories = {'grouping', 'mood'}
        tagger.filter_and_set_metadata('track', [('rock', 100), ('pop', 92)])
        row = reports.HISTORY[0]
        self.assertEqual(row['close'], 'grouping')
        self.assertEqual(row['missing'], 'mood')
        self.assertEqual(self.meta['genre'], 'Existing')
        self.assertNotIn('genre', row['changed'])
        self.assertEqual(row['title'], 'Human Behaviour')
        self.assertEqual(reports.HISTORY.maxlen, 2000)
