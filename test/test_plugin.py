import configparser
import importlib.util
import io
import os
import re
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock
from urllib.parse import unquote

try:
    import tomllib
except ImportError:
    tomllib = None


def _install_picard_and_qt_stubs():
    """Install lightweight PyQt5 and Picard stubs when running outside Picard."""
    if 'PyQt5' not in sys.modules:
        pyqt5 = types.ModuleType('PyQt5')
        qtcore = types.ModuleType('PyQt5.QtCore')
        qtnetwork = types.ModuleType('PyQt5.QtNetwork')

        class _QObject:
            def __init__(self, *args, **kwargs):
                pass

        class _QTimer:
            _queue = []

            @classmethod
            def singleShot(cls, msec, callback):
                cls._queue.append(callback)

            @classmethod
            def flush(cls):
                while cls._queue:
                    cb = cls._queue.pop(0)
                    cb()

            @classmethod
            def clear(cls):
                cls._queue.clear()

        class _QNetworkRequest:
            PreferCache = 2
            AlwaysNetwork = 0

            class CacheLoadControl:
                PreferCache = 2
                AlwaysNetwork = 0

        qtcore.QObject = _QObject
        qtcore.QTimer = _QTimer
        qtnetwork.QNetworkRequest = _QNetworkRequest
        pyqt5.QtCore = qtcore
        pyqt5.QtNetwork = qtnetwork

        sys.modules['PyQt5'] = pyqt5
        sys.modules['PyQt5.QtCore'] = qtcore
        sys.modules['PyQt5.QtNetwork'] = qtnetwork

    if 'picard' not in sys.modules:
        picard = types.ModuleType('picard')
        picard_log = types.ModuleType('picard.log')
        picard_const = types.ModuleType('picard.const')
        picard_mbjson = types.ModuleType('picard.mbjson')
        picard_metadata = types.ModuleType('picard.metadata')
        picard_track = types.ModuleType('picard.track')
        picard_script = types.ModuleType('picard.script')
        picard_util = types.ModuleType('picard.util')
        picard_webservice = types.ModuleType('picard.webservice')
        picard_ratecontrol = types.ModuleType('picard.webservice.ratecontrol')
        picard_ui = types.ModuleType('picard.ui')
        picard_itemviews = types.ModuleType('picard.ui.itemviews')

        for level in ('debug', 'info', 'warning', 'error'):
            setattr(picard_log, level, lambda *a, **kw: None)

        picard_const.USER_PLUGIN_DIR = tempfile.gettempdir()

        class _Metadata(dict):
            def __getitem__(self, key):
                val = super().get(key, '')
                if isinstance(val, list):
                    return '; '.join(val)
                return val

            def getall(self, key):
                val = super().get(key)
                if val is None:
                    return []
                if isinstance(val, list):
                    return list(val)
                return [val] if val else []

            def copy(self, other):
                self.clear()
                if other:
                    for k, v in dict.items(other):
                        dict.__setitem__(self, k, list(v) if isinstance(v, list) else v)

        class _Track:
            def __init__(self, track_id, album=None):
                self.id = track_id
                self.album = album
                self.metadata = _Metadata()

            def _customize_metadata(self):
                pass

        def _medium_to_metadata(medium_node, metadata):
            if 'position' in medium_node:
                metadata['discnumber'] = str(medium_node['position'])

        def _track_to_metadata(track_node, track):
            if 'title' in track_node:
                track.metadata['title'] = track_node['title']
            if 'artist' in track_node:
                track.metadata['artist'] = track_node['artist']
            if 'number' in track_node:
                track.metadata['tracknumber'] = str(track_node['number'])

        picard_metadata.Metadata = _Metadata
        picard_metadata.register_album_metadata_processor = lambda fn: fn
        picard_metadata.register_track_metadata_processor = lambda fn: fn
        picard_track.Track = _Track
        picard_mbjson.medium_to_metadata = _medium_to_metadata
        picard_mbjson.track_to_metadata = _track_to_metadata
        picard_script.register_script_function = lambda fn, name=None: fn

        picard_ratecontrol.minimum_delays = {}
        picard_ratecontrol.set_minimum_delay = (
            lambda hostkey, delay: picard_ratecontrol.minimum_delays.__setitem__(hostkey, delay)
        )
        picard_webservice.ratecontrol = picard_ratecontrol

        class _BaseAction:
            NAME = 'Unknown'

            def __init__(self):
                pass

        picard_itemviews.BaseAction = _BaseAction
        picard_itemviews.album_actions = []
        picard_itemviews.track_actions = []
        picard_itemviews.register_album_action = picard_itemviews.album_actions.append
        picard_itemviews.register_track_action = picard_itemviews.track_actions.append
        picard_ui.itemviews = picard_itemviews

        picard.log = picard_log
        picard.const = picard_const
        picard.mbjson = picard_mbjson
        picard.metadata = picard_metadata
        picard.track = picard_track
        picard.script = picard_script
        picard.util = picard_util
        picard.webservice = picard_webservice
        picard.ui = picard_ui

        sys.modules['picard'] = picard
        sys.modules['picard.ui'] = picard_ui
        sys.modules['picard.ui.itemviews'] = picard_itemviews
        sys.modules['picard.log'] = picard_log
        sys.modules['picard.const'] = picard_const
        sys.modules['picard.mbjson'] = picard_mbjson
        sys.modules['picard.metadata'] = picard_metadata
        sys.modules['picard.track'] = picard_track
        sys.modules['picard.script'] = picard_script
        sys.modules['picard.util'] = picard_util
        sys.modules['picard.webservice'] = picard_webservice
        sys.modules['picard.webservice.ratecontrol'] = picard_ratecontrol


_install_picard_and_qt_stubs()

from PyQt5 import QtCore  # noqa: E402
from picard.metadata import Metadata  # noqa: E402

import lastfmng  # noqa: E402
from lastfmng import actions, options, plugin, settings, unused  # noqa: E402
from lastfmng.bin import readtags  # noqa: E402
from lastfmng.cache import TagCache  # noqa: E402
from lastfmng.helpers.artists import (  # noqa: E402
    credited_artists,
    lookup_artists,
    plain_punctuation,
)
from lastfmng.helpers.experimental import SearchTree  # noqa: E402
from lastfmng.helpers.searchlists import (  # noqa: E402
    ListSearchlist,
    RegexpSearchlist,
    StringSearchlist,
)
from lastfmng.helpers.tags import (  # noqa: E402
    abbreviations,
    apply_tag_weight,
    join_tags,
    strip_feat_artist,
    uniq,
)
from lastfmng.script import func_set2  # noqa: E402
from lastfmng.vendor.titlecase import titlecase  # noqa: E402


class _FakeWebService:
    """Mock Picard WebService supporting either `get_url` (2.9+) or legacy `get`."""

    def __init__(self, use_get_url=True):
        self.calls = []
        if use_get_url:
            self.get_url = self._get_url
        else:
            self.get = self._get

    def _get_url(self, **kwargs):
        self.calls.append(('get_url', kwargs))
        return kwargs

    def _get(self, **kwargs):
        self.calls.append(('get', kwargs))
        return kwargs


class _FakeTagger:
    def __init__(self, webservice):
        self.webservice = webservice


class _FakeAlbum:
    def __init__(self, webservice, metadata=None):
        self.tagger = _FakeTagger(webservice)
        self._requests = 0
        self._new_metadata = metadata or Metadata()
        self.finalized_count = 0

    def _finalize_loading(self, error):
        self.finalized_count += 1


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NO_TAGS = {'toptags': {'tag': []}}


def _toptags(*pairs):
    return {'toptags': {'tag': [{'name': name, 'count': count} for name, count in pairs]}}


def _sent(ws):
    """The query arguments of every request made, decoded once."""
    return [
        {key: unquote(value) for key, value in kwargs['queryargs'].items()}
        for _, kwargs in ws.calls
    ]


def _category(name):
    return {category.name: category for category in settings.CATEGORIES}[name]


class _FakeConfigSection(dict):
    """Mirrors the part of Picard 3's plugin config section the plugin uses."""

    def register_option(self, name, default):
        self.setdefault(name, default)

TOPTAGS = {'toptags': {'tag': [{'name': 'electronic', 'count': 100}, {'name': 'house', 'count': 80}]}}


class _FakeV3Album:
    """Mirrors the parts of Picard 3's Album the plugin relies on."""

    def __init__(self, metadata=None, auto_resume=True):
        self._requests = 0
        self._new_metadata = metadata or Metadata()
        self._pending_tasks = {}
        self.loaded = False
        self.finalized_count = 0
        self.max_pending = 0
        if auto_resume:
            # Picard 3.0.3+ resumes loading itself (PICARD-3513)
            self.try_finalize_loading = self._try_finalize_loading

    def has_critical_tasks(self):
        return bool(self._pending_tasks)

    def _try_finalize_loading(self):
        if not self.loaded and not self.has_critical_tasks():
            self._finalize_loading(None)

    def _finalize_loading(self, error):
        self.finalized_count += 1
        self.loaded = True


class _FakeV3Api:
    """Mirrors Picard 3's PluginApi task handling (ids are prefixed per plugin)."""

    plugin_id = 'last_fm_ng'

    def __init__(self, webservice):
        self.web_service = webservice
        self.track_processors = []
        self.album_processors = []
        self.script_functions = []
        self.album_actions = []
        self.track_actions = []
        self.blocking_flags = []
        self.completed = []

    def register_track_metadata_processor(self, fn):
        self.track_processors.append(fn)

    def register_album_metadata_processor(self, fn):
        self.album_processors.append(fn)

    def register_script_function(self, fn, name=None):
        self.script_functions.append((fn, name))

    def register_album_action(self, action):
        self.album_actions.append(action)

    def register_track_action(self, action):
        self.track_actions.append(action)

    def add_album_task(self, album, task_id, description, timeout=None,
                       request_factory=None, blocking=False):
        self.blocking_flags.append(blocking)
        album._pending_tasks[f'{self.plugin_id}_{task_id}'] = description
        album.max_pending = max(album.max_pending, len(album._pending_tasks))

    def complete_album_task(self, album, task_id):
        self.completed.append(task_id)
        album._pending_tasks.pop(f'{self.plugin_id}_{task_id}')
        if hasattr(album, 'try_finalize_loading'):
            album.try_finalize_loading()


class TestSearchlists(unittest.TestCase):
    def test_list_searchlist(self):
        sl = ListSearchlist(['Pop', '  Rock  ', 'blues\nrock', ''], exclude=['  Noise '])
        self.assertIn('pop', sl)
        self.assertIn('ROCK', sl)
        self.assertIn('blues rock', sl)
        self.assertNotIn('', sl)
        self.assertNotIn('noise', sl)
        self.assertIs(sl.__contains__('noise'), False)
        self.assertIs(sl.__contains__('pop'), True)
        self.assertIs(sl.__contains__(123), False)

        sl.add_exclude('Pop')
        self.assertNotIn('pop', sl)
        self.assertNotIn(' pop ', sl)
        self.assertIn('ListSearchlist', repr(sl))

    def test_list_searchlist_wildcards(self):
        sl = ListSearchlist(
            include=['*metal', 'post-*', '?0s', 'rock'],
            exclude=['*live*', 'nu-metal'],
        )
        self.assertIn('doom metal', sl)
        self.assertIn('post-rock', sl)
        self.assertIn('80s', sl)
        self.assertIn('rock', sl)
        self.assertNotIn('nu-metal', sl)
        self.assertNotIn('live metal', sl)
        self.assertNotIn('jazz', sl)

    def test_string_searchlist(self):
        sl1 = StringSearchlist('pop, rock, dark\nambient, jazz,')
        self.assertIn('pop', sl1)
        self.assertIn('rock', sl1)
        self.assertIn('dark ambient', sl1)
        self.assertIn('jazz', sl1)
        self.assertNotIn('', sl1)

        sl2 = StringSearchlist('pop rock jazz', ' ')
        self.assertIn('pop', sl2)
        self.assertIn('rock', sl2)
        self.assertIn('jazz', sl2)

    def test_regexp_searchlist(self):
        decade = RegexpSearchlist(r'^([1-9][0-9])*[0-9]0s$')
        for valid in ('80s', '1980s', '1880s', '00s', '2000s', ' 90s '):
            self.assertIn(valid, decade)
        for invalid in ('2001s', '81s', '1881s', '0080s', '080s'):
            self.assertNotIn(invalid, decade)
        self.assertIs(decade.__contains__('80s'), True)
        self.assertIs(decade.__contains__('81s'), False)

        year = RegexpSearchlist(r'^[1-9][0-9]{3}$')
        for valid in ('1000', '2000', '1995', '2011', '3587'):
            self.assertIn(valid, year)
        for invalid in ('0', '1', '10', '100', '10000', 'unknown', '0000'):
            self.assertNotIn(invalid, year)


class TestDefaultsIniIntegrity(unittest.TestCase):
    def test_no_broken_multiline_tags_or_duplicates(self):
        cfg = configparser.ConfigParser()
        ini_path = os.path.join(os.path.dirname(settings.__file__), 'defaults.ini')
        cfg.read(ini_path, encoding='utf-8')

        all_terms = set()
        for key, raw in cfg['searchlist'].items():
            if key == 'abbreviations':
                continue
            items = [item.strip() for item in raw.split(',')]
            self.assertTrue(all(items), f'Empty item in searchlist.{key}')
            for item in items:
                self.assertNotIn('\n', item, f'Line-wrapped tag in {key}: {item!r}')
                self.assertNotIn('\r', item, f'CR in tag in {key}: {item!r}')
            lowered = [item.lower() for item in items]
            self.assertEqual(
                len(lowered),
                len(set(lowered)),
                f'Duplicate entries in searchlist.{key}',
            )
            all_terms.update(lowered)

        # Every translation target must exist in at least one searchlist
        for src, dst in cfg['translations'].items():
            self.assertIn(
                dst.strip().lower(),
                all_terms,
                f'Translation target {dst!r} (from {src!r}) not in any searchlist',
            )

    def test_previously_broken_multiword_and_typo_tags_match(self):
        by_name = {c.name: c.searchlist for c in settings.CATEGORIES}
        for tag in ('blues rock', 'dark ambient', 'modern rock', 'post punk', 'roots reggae'):
            self.assertIn(tag, by_name['genre'])
        self.assertIn('hanging out', by_name['occasion'])
        self.assertIn('one hit wonders', by_name['category'])
        self.assertIn('middle eastern', by_name['country'])
        for city in ('san francisco', 'rio de janeiro', 'new jersey', 'kansas city'):
            self.assertIn(city, by_name['city'])
        for grp in ('psychedelic', 'bebop', 'rhythmic soul', 'thrash metal'):
            self.assertIn(grp, by_name['grouping'])
        for modern in ('shoegaze', 'synthwave', 'vaporwave', 'k-pop', 'math rock', 'city pop', 'edm'):
            self.assertIn(modern, by_name['genre'])
        # Country adjective translations normalize to canonical country names
        for adj, country in (
            ('icelandic', 'iceland'),
            ('french', 'france'),
            ('deutsch', 'germany'),
            ('swedish', 'sweden'),
            ('american', 'usa'),
            ('british', 'uk'),
        ):
            translated = settings.translate_tag(adj)
            self.assertEqual(translated, country)
            self.assertIn(translated, by_name['country'])


class TestTagHelpers(unittest.TestCase):
    def test_uniq(self):
        self.assertEqual(uniq(['b', 'a', 'b', 'c', 'a']), ['b', 'a', 'c'])

    def test_abbreviations_and_titlecase(self):
        self.assertIsInstance(settings.ABBREVIATIONS, set)
        self.assertIn('USA', settings.ABBREVIATIONS)
        self.assertIn('R&B', settings.ABBREVIATIONS)
        self.assertIn('EDM', settings.ABBREVIATIONS)
        # Single letters must NOT match as substrings of 'USA, UK'
        self.assertIsNone(abbreviations('a'))
        self.assertIsNone(abbreviations('s'))
        self.assertEqual(abbreviations('usa'), 'USA')
        self.assertEqual(abbreviations('r&b'), 'R&B')
        self.assertEqual(abbreviations('edm'), 'EDM')

        self.assertEqual(titlecase('r&b', callback=abbreviations), 'R&B')
        self.assertEqual(titlecase('idm', callback=abbreviations), 'IDM')
        self.assertEqual(titlecase('edm', callback=abbreviations), 'EDM')
        self.assertEqual(titlecase('native us', callback=abbreviations), 'Native US')
        self.assertEqual(titlecase('rock a billy', callback=abbreviations), 'Rock a Billy')

    def test_join_tags_deduplicates_before_limit(self):
        tuples = [
            ('hard rock', 100),
            ('hard rock', 80),
            ('metal', 90),
            ('punk', 70),
            ('grunge', 60),
        ]
        result = join_tags(tuples, limit=4, separator=', ', sort=False, apply_titlecase=True)
        self.assertEqual(result, 'Hard Rock, Metal, Punk, Grunge')

    def test_join_tags_list_and_sort(self):
        tuples = [('rock', 100), ('ambient', 80), ('r&b', 60)]
        self.assertEqual(
            join_tags(tuples, limit=3, separator=None, sort=True, apply_titlecase=True),
            ['Ambient', 'R&B', 'Rock'],
        )
        self.assertEqual(
            join_tags(tuples, limit=2, separator=' / ', sort=False, apply_titlecase=False),
            'rock / ambient',
        )

    def test_apply_tag_weight_and_deterministic_ties(self):
        tags = apply_tag_weight(
            ([('zeta', 50), ('alpha', 50), ('rock', 80)], 2),
            ([('rock', 10)], 3),
        )
        self.assertEqual(tags, [('rock', 190), ('alpha', 100), ('zeta', 100)])

    def test_strip_feat_artist(self):
        cases = {
            'Daft Punk feat. Pharrell Williams': 'Daft Punk',
            'Daft Punk feat Pharrell Williams': 'Daft Punk',
            'Daft Punk ft. Pharrell Williams': 'Daft Punk',
            'Daft Punk ft Pharrell Williams': 'Daft Punk',
            'Daft Punk featuring Pharrell Williams': 'Daft Punk',
            'Daft Punk (feat. Pharrell Williams)': 'Daft Punk',
            'Daft Punk [ft. Pharrell Williams]': 'Daft Punk',
            'Daft Punk, feat. Pharrell Williams': 'Daft Punk',
            'Daft Punk FEAT. Pharrell': 'Daft Punk',
            'Little Feat': 'Little Feat',
            'The Feats': 'The Feats',
            'Some Feather Band': 'Some Feather Band',
            'Great Feature': 'Great Feature',
            'Daft Punk': 'Daft Punk',
            '': '',
        }
        for raw, expected in cases.items():
            self.assertEqual(strip_feat_artist(raw), expected, f'Failed for {raw!r}')


class TestScriptAndExperimental(unittest.TestCase):
    def test_func_set2_with_metadata_and_dict(self):
        class _Parser:
            def __init__(self, ctx):
                self.context = ctx

        # Picard Metadata context
        meta = Metadata()
        parser = _Parser(meta)
        self.assertEqual(func_set2(parser, 'genre', 'Soundtrack'), '')
        self.assertEqual(meta.getall('genre'), ['Soundtrack'])
        func_set2(parser, 'genre', 'Score')
        self.assertEqual(meta.getall('genre'), ['Soundtrack', 'Score'])
        # Duplicate is not added again
        func_set2(parser, 'genre', 'Soundtrack')
        self.assertEqual(meta.getall('genre'), ['Soundtrack', 'Score'])
        # Hidden variable maps _foo -> ~foo
        func_set2(parser, '_hidden', 'val')
        self.assertEqual(meta.getall('~hidden'), ['val'])
        # Empty value is no-op
        func_set2(parser, 'genre', '')
        self.assertEqual(meta.getall('genre'), ['Soundtrack', 'Score'])

        # Plain dict fallback with semicolon-space string
        d = {'genre': 'Rock; Pop'}
        d_parser = _Parser(d)
        func_set2(d_parser, 'genre', 'Soundtrack')
        self.assertEqual(d['genre'], ['Rock', 'Pop', 'Soundtrack'])

    def test_search_tree_case_insensitive(self):
        tree = SearchTree('grouping', {'Rock': ['indie rock', 'punk']})
        self.assertEqual(
            tree.get_searchlist({'grouping': [('ROCK', 100)]}),
            ['indie rock', 'punk'],
        )
        self.assertIsNone(tree.get_searchlist({'grouping': []}))
        self.assertIsNone(tree.get_searchlist({}))


class TestSettings(unittest.TestCase):
    def test_get_config_missing_section_and_option(self):
        self.assertIsNone(settings.get_config('nonexistent-section', 'foo'))
        self.assertIsNone(settings.get_config('global', 'nonexistent-option'))

    def test_translate_tag_normalizes_case(self):
        self.assertEqual(settings.translate_tag('Hip Hop'), 'hip-hop')
        self.assertEqual(settings.translate_tag('DnB'), 'drum and bass')
        self.assertEqual(settings.translate_tag('unknown-tag'), 'unknown-tag')

    def test_category_separator_quotes(self):
        cat = settings.Category('grouping')
        self.assertEqual(cat.separator, ', ')
        with mock.patch.object(cat, 'category_config', return_value="'; '"):
            self.assertEqual(cat.separator, '; ')
        with mock.patch.object(cat, 'category_config', return_value=''):
            self.assertIsNone(cat.separator)

    def test_category_without_searchlist_does_not_crash(self):
        cat = settings.Category('nonexistent_custom_category')
        self.assertIsNone(cat.searchlist)
        self.assertEqual(cat.filter_tags([('rock', 100)]), [])

    def test_mask_key(self):
        self.assertEqual(settings._mask_key('0a8b8f968b285654f9b4f16e8e33f2ee'), '***f2ee')
        self.assertEqual(settings._mask_key('1234'), '***')
        self.assertEqual(settings._mask_key(''), '***')


class TestResponseParsing(unittest.TestCase):
    def test_parse_json_list_and_single_dict(self):
        data = {
            'toptags': {
                'tag': [
                    {'name': 'Hip Hop', 'count': 100},
                    {'name': 'zero-tag', 'count': 0},
                    {'name': 'bad-count', 'count': 'nan'},
                    {'name': 'Jazz', 'count': '65'},
                ]
            }
        }
        tags, should_cache = plugin.parse_toptags_response(data, None, 0)
        self.assertTrue(should_cache)
        # raw: lowercased, but neither translated nor score-filtered yet
        self.assertEqual(tags, [('hip hop', 100), ('zero-tag', 0), ('jazz', 65)])
        self.assertEqual(plugin.normalize_toptags(tags), [('hip-hop', 100), ('jazz', 65)])

        single = {'toptags': {'tag': {'name': 'Rock', 'count': 90}}}
        tags2, should_cache2 = plugin.parse_toptags_response(single, None, 0)
        self.assertTrue(should_cache2)
        self.assertEqual(tags2, [('rock', 90)])

    def test_parse_json_errors(self):
        # Permanent not-found error code 6 -> cache empty result
        tags, should_cache = plugin.parse_toptags_response(
            {'error': 6, 'message': 'Artist not found'}, None, 0
        )
        self.assertEqual(tags, [])
        self.assertTrue(should_cache)

        # Transient rate-limit error code 29 -> do NOT cache
        tags, should_cache = plugin.parse_toptags_response(
            {'error': 29, 'message': 'Rate limit exceeded'}, None, 0
        )
        self.assertEqual(tags, [])
        self.assertFalse(should_cache)

    def test_parse_network_error_does_not_crash(self):
        class _QByteArray:
            def data(self):
                return b'server error'

        for payload in (_QByteArray(), b'raw bytes', None, 'str error'):
            tags, should_cache = plugin.parse_toptags_response(payload, None, 500)
            self.assertEqual(tags, [])
            self.assertFalse(should_cache)

    def test_parse_xml_fallback(self):
        def _node(text='', attribs=None, **children):
            n = types.SimpleNamespace(text=text, attribs=attribs or {})
            for k, v in children.items():
                setattr(n, k, v)
            return n

        xml_ok = _node(
            lfm=[
                _node(
                    attribs={'status': 'ok'},
                    toptags=[
                        _node(
                            tag=[
                                _node(name=[_node('Trip Hop')], count=[_node('80')]),
                                _node(name=[_node('Noise')], count=[_node('0')]),
                            ]
                        )
                    ],
                )
            ]
        )
        tags, should_cache = plugin.parse_toptags_response(xml_ok, None, 0)
        self.assertTrue(should_cache)
        self.assertEqual(tags, [('trip hop', 80), ('noise', 0)])
        self.assertEqual(plugin.normalize_toptags(tags), [('trip-hop', 80)])

        xml_err6 = _node(
            lfm=[
                _node(
                    attribs={'status': 'failed'},
                    error=[_node('Not found', attribs={'code': '6'})],
                )
            ]
        )
        tags_err, cache_err = plugin.parse_toptags_response(xml_err6, None, 0)
        self.assertEqual(tags_err, [])
        self.assertTrue(cache_err)


class TestPluginWorkflowAndCaching(unittest.TestCase):
    def setUp(self):
        self._orig_disk_enabled = plugin.TAG_CACHE.disk_enabled
        plugin.TAG_CACHE.configure(disk_enabled=False)
        plugin.TAG_CACHE.clear(clear_disk=False)
        plugin.PENDING.clear()
        plugin.ALBUM_KEYS.clear()
        plugin.FORCE_NETWORK.clear()
        QtCore.QTimer.clear()

    def tearDown(self):
        plugin.TAG_CACHE.clear(clear_disk=False)
        plugin.PENDING.clear()
        plugin.ALBUM_KEYS.clear()
        plugin.FORCE_NETWORK.clear()
        plugin.TAG_CACHE.configure(disk_enabled=self._orig_disk_enabled)
        QtCore.QTimer.clear()

    def _make_release_node(self):
        return {
            'media': [
                {
                    'position': 1,
                    'tracks': [
                        {'recording': {'id': 'r1'}, 'title': 'Song 1', 'artist': 'Daft Punk', 'number': 1},
                        {'recording': {'id': 'r2'}, 'title': 'Song 2', 'artist': 'Daft Punk', 'number': 2},
                    ],
                }
            ]
        }

    def test_pending_deduplication_and_cache_hit(self):
        ws = _FakeWebService(use_get_url=True)
        album_meta = Metadata({'album': 'Discovery', 'albumartist': 'Daft Punk'})
        album = _FakeAlbum(ws, album_meta)
        release = self._make_release_node()

        # Run album processor (1 album + 2 tracks + 2 artists -> only 4 unique HTTP requests)
        lastfmng.album_metadata_processor(album, album_meta, release)
        # Run track processors for both tracks (all 4 lookups already PENDING -> 0 extra HTTP requests!)
        t1_meta = Metadata({'title': 'Song 1', 'artist': 'Daft Punk', 'tracknumber': '1'})
        t2_meta = Metadata({'title': 'Song 2', 'artist': 'Daft Punk', 'tracknumber': '2'})
        lastfmng.track_metadata_processor(album, t1_meta, release['media'][0]['tracks'][0], release)
        lastfmng.track_metadata_processor(album, t2_meta, release['media'][0]['tracks'][1], release)

        # Only 4 unique HTTP calls: album, song 1, song 2, artist (deduplicated across 4 callers!)
        self.assertEqual(len(ws.calls), 4)
        self.assertEqual(album._requests, 9)  # 5 album-level + 2*2 track-level
        self.assertEqual(album.finalized_count, 0)

        # Deliver responses for all 4 HTTP calls
        responses = {
            'album.gettoptags': {'toptags': {'tag': [{'name': 'electronic', 'count': 100}, {'name': 'house', 'count': 80}]}},
            'artist.gettoptags': {'toptags': {'tag': [{'name': 'electronic', 'count': 100}, {'name': 'french', 'count': 90}, {'name': 'paris', 'count': 85}]}},
            'track.gettoptags': {'toptags': {'tag': [{'name': 'electronic', 'count': 100}, {'name': 'disco', 'count': 75}, {'name': 'happy', 'count': 70}]}},
        }
        for call_type, kwargs in ws.calls:
            self.assertEqual(call_type, 'get_url')
            self.assertEqual(kwargs['parse_response_type'], 'json')
            self.assertEqual(kwargs['url'], 'https://ws.audioscrobbler.com/2.0/')
            qargs = kwargs['queryargs']
            self.assertEqual(qargs['format'], 'json')
            method = qargs['method']
            kwargs['handler'](responses[method], None, 0)

        self.assertEqual(len(plugin.PENDING), 0)
        self.assertEqual(album._requests, 0)
        self.assertEqual(album.finalized_count, 1)

        # Verify tags populated for both album and tracks!
        self.assertEqual(album_meta['albumgrouping'], 'Electronic')
        self.assertIn('House', album_meta.getall('albumgenre'))
        self.assertEqual(t1_meta['grouping'], 'Electronic')
        self.assertEqual(t2_meta['grouping'], 'Electronic')
        self.assertIn('Disco', t1_meta.getall('genre'))
        self.assertIn('Happy', t1_meta.getall('mood'))

        # Second run hits CACHE: 0 new HTTP calls, still finalizes via QTimer!
        ws.calls.clear()
        album2_meta = Metadata({'album': 'Discovery', 'albumartist': 'Daft Punk'})
        album2 = _FakeAlbum(ws, album2_meta)
        lastfmng.album_metadata_processor(album2, album2_meta, release)
        self.assertEqual(len(ws.calls), 0)
        self.assertGreater(album2._requests, 0)

        QtCore.QTimer.flush()
        self.assertEqual(album2._requests, 0)
        self.assertEqual(album2.finalized_count, 1)
        self.assertEqual(album2_meta['albumgrouping'], 'Electronic')

    def test_legacy_webservice_get_fallback(self):
        ws = _FakeWebService(use_get_url=False)
        meta = Metadata({'title': 'One More Time', 'artist': 'Daft Punk', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        lastfmng.track_metadata_processor(album, meta, {}, None)
        self.assertEqual(len(ws.calls), 2)
        self.assertTrue(all(call_type == 'get' for call_type, _ in ws.calls))

    def test_network_error_notifies_all_waiters_and_allows_retry(self):
        ws = _FakeWebService(use_get_url=True)
        meta1 = Metadata({'title': 'Track A', 'artist': 'Artist X', 'tracknumber': '1'})
        meta2 = Metadata({'title': 'Track B', 'artist': 'Artist X', 'tracknumber': '2'})
        album = _FakeAlbum(ws)

        lastfmng.track_metadata_processor(album, meta1, {}, None)
        lastfmng.track_metadata_processor(album, meta2, {}, None)

        # 3 HTTP calls: Track A, Artist X (deduped), Track B
        self.assertEqual(len(ws.calls), 3)
        meta1['grouping'] = 'Original'
        for _, kwargs in list(ws.calls):
            kwargs['handler'](b'timeout', None, 504)
        QtCore.QTimer.flush()
        self.assertEqual(len(ws.calls), 6)
        for _, kwargs in ws.calls[3:]:
            kwargs['handler'](b'timeout', None, 504)
        QtCore.QTimer.flush()

        self.assertEqual(len(plugin.PENDING), 0)
        self.assertEqual(len(plugin.CACHE), 0)
        self.assertEqual(album._requests, 0)
        self.assertEqual(album.finalized_count, 1)
        self.assertEqual(meta1['grouping'], 'Original')
        self.assertNotIn('grouping', meta2)

    def test_empty_params_do_not_make_http_requests(self):
        ws = _FakeWebService(use_get_url=True)
        meta = Metadata({'title': '', 'artist': '', 'album': '', 'albumartist': ''})
        album = _FakeAlbum(ws, meta)

        lastfmng.track_metadata_processor(album, meta, {}, None)
        self.assertEqual(len(ws.calls), 0)
        QtCore.QTimer.flush()
        self.assertEqual(album._requests, 0)
        self.assertEqual(album.finalized_count, 1)
        self.assertEqual(meta['grouping'], settings.DEFAULT_UNKNOWN)

    def test_overflow_extends_and_prepend_handles_missing_category(self):
        ws = _FakeWebService(use_get_url=True)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        tagger = plugin.LastFMTagger(album, meta, None)

        # Grouping limit=1, overflow=genre -> 'rock' goes to grouping, 'pop' overflows to genre
        all_tags = [('rock', 100), ('pop', 80), ('indie rock', 90)]
        tagger.filter_and_set_metadata('track', all_tags)
        self.assertEqual(meta['grouping'], 'Rock')
        self.assertEqual(meta.getall('genre'), ['Pop', 'Indie Rock'])

        # Test prepend from upstream category and missing prepend category gracefully
        class _PrependCategory(settings.Category):
            def __init__(self, name, searchlist, prepend_src):
                super().__init__(name, searchlist)
                self._prepend_src = prepend_src

            @property
            def prepend(self):
                return self._prepend_src

        cat_a = _PrependCategory('grouping', ListSearchlist(['rock', 'metal']), 'missing_cat')
        cat_b = _PrependCategory('genre', ListSearchlist(['indie rock']), 'grouping')
        with mock.patch.object(settings, 'CATEGORIES', [cat_a, cat_b]):
            meta2 = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
            tagger2 = plugin.LastFMTagger(album, meta2, None)
            tagger2.filter_and_set_metadata(
                'track', [('rock', 100), ('metal', 90), ('indie rock', 80)]
            )
        self.assertEqual(meta2['grouping'], 'Rock')
        self.assertEqual(meta2.getall('genre'), ['Rock', 'Metal', 'Indie Rock'])

    def test_tag_modes_and_per_category_default_unknown(self):
        ws = _FakeWebService(use_get_url=True)
        album = _FakeAlbum(ws)

        class _CustomCat(settings.Category):
            def __init__(self, name, searchlist, mode='replace', fallback='Unknown', sep=None):
                super().__init__(name, searchlist)
                self._mode = mode
                self._fallback = fallback
                self._sep = sep

            @property
            def mode(self):
                return self._mode

            @property
            def default_unknown(self):
                return self._fallback

            @property
            def separator(self):
                return self._sep

            @property
            def limit(self):
                return 4

            def get_metatag(self, scope):
                return self.name

        # 1. Empty fallback leaves unmatched metatag unset
        cat_blank = _CustomCat('mood', ListSearchlist(['happy']), mode='replace', fallback='')
        meta = Metadata()
        with mock.patch.object(settings, 'CATEGORIES', [cat_blank]):
            plugin.LastFMTagger(album, meta, None).filter_and_set_metadata('track', [('rock', 100)])
        self.assertNotIn('mood', meta)

        # 2. fill_empty preserves existing tag and fills when missing
        cat_fill = _CustomCat('genre', ListSearchlist(['rock', 'jazz']), mode='fill_empty', fallback='')
        meta_existing = Metadata({'genre': ['Classical']})
        with mock.patch.object(settings, 'CATEGORIES', [cat_fill]):
            plugin.LastFMTagger(album, meta_existing, None).filter_and_set_metadata(
                'track', [('rock', 100)]
            )
        self.assertEqual(meta_existing.getall('genre'), ['Classical'])

        meta_empty = Metadata()
        with mock.patch.object(settings, 'CATEGORIES', [cat_fill]):
            plugin.LastFMTagger(album, meta_empty, None).filter_and_set_metadata(
                'track', [('rock', 100)]
            )
        self.assertEqual(meta_empty.getall('genre'), ['Rock'])

        # 3. append merges and deduplicates case-insensitively (list & string separator)
        cat_append_list = _CustomCat(
            'genre', ListSearchlist(['rock', 'indie']), mode='append', fallback='Unknown', sep=None
        )
        meta_app = Metadata({'genre': ['Rock', 'Electronic']})
        with mock.patch.object(settings, 'CATEGORIES', [cat_append_list]):
            plugin.LastFMTagger(album, meta_app, None).filter_and_set_metadata(
                'track', [('rock', 100), ('indie', 80)]
            )
        self.assertEqual(meta_app.getall('genre'), ['Rock', 'Electronic', 'Indie'])

        # append preserves existing when Last.fm returns no matches (does not append fallback)
        meta_app2 = Metadata({'genre': ['Electronic']})
        with mock.patch.object(settings, 'CATEGORIES', [cat_append_list]):
            plugin.LastFMTagger(album, meta_app2, None).filter_and_set_metadata('track', [])
        self.assertEqual(meta_app2.getall('genre'), ['Electronic'])

        # append with string separator
        cat_append_str = _CustomCat(
            'grouping', ListSearchlist(['rock', 'punk']), mode='append', fallback='', sep=', '
        )
        meta_str = Metadata({'grouping': 'Rock, Folk'})
        with mock.patch.object(settings, 'CATEGORIES', [cat_append_str]):
            plugin.LastFMTagger(album, meta_str, None).filter_and_set_metadata(
                'track', [('rock', 100), ('punk', 90)]
            )
        self.assertEqual(meta_str['grouping'], 'Rock, Folk, Punk')

    def test_min_score_filters_low_score_tags(self):
        data = {
            'toptags': {
                'tag': [
                    {'name': 'rock', 'count': 80},
                    {'name': 'pop', 'count': 10},
                ]
            }
        }
        tags, should_cache = plugin.parse_toptags_response(data, None, 0)
        self.assertTrue(should_cache)
        with mock.patch.object(settings, 'MIN_SCORE', 25):
            self.assertEqual(plugin.normalize_toptags(tags), [('rock', 80)])

    def test_cached_tags_follow_later_config_changes(self):
        """min_score and translations must apply to entries cached earlier."""
        ws = _FakeWebService(use_get_url=True)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        lastfmng.track_metadata_processor(album, meta, {}, None)
        for _, kwargs in ws.calls:
            kwargs['handler'](
                {'toptags': {'tag': [{'name': 'Rock', 'count': 100}, {'name': 'Hip Hop', 'count': 60}]}},
                None, 0,
            )
        # what was fetched is cached as Last.fm reported it
        self.assertTrue(all(('hip hop', 60) in tags for tags in plugin.CACHE.values()))
        self.assertIn('Hip-Hop', meta.getall('genre'))

        # raise min_score afterwards: the cached "hip hop" (60) must drop out
        ws.calls.clear()
        meta2 = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album2 = _FakeAlbum(ws, meta2)
        with mock.patch.object(settings, 'MIN_SCORE', 70):
            lastfmng.track_metadata_processor(album2, meta2, {}, None)
            QtCore.QTimer.flush()
        self.assertEqual(len(ws.calls), 0)
        self.assertEqual(meta2['grouping'], 'Rock')
        self.assertNotIn('Hip-Hop', meta2.getall('genre'))

    def test_query_values_are_encoded_for_lastfm(self):
        enc = plugin.encode_query_value
        self.assertEqual(enc('Simon & Garfunkel'), 'Simon%20%26%20Garfunkel')
        self.assertEqual(enc('AC/DC'), 'AC%2FDC')
        self.assertEqual(enc('Sigur R\u00f3s'), 'Sigur%20R%C3%B3s')
        self.assertEqual(enc('100%'), '100%25')
        self.assertEqual(enc('#1 Crush'), '%231%20Crush')
        self.assertEqual(enc('Florence + the Machine'), 'Florence%20%2B%20the%20Machine')
        # where Last.fm decodes a second time, a real plus is encoded twice
        self.assertEqual(
            enc('Florence + the Machine', double_decoded=True),
            'Florence%20%252B%20the%20Machine',
        )
        self.assertEqual(enc('+44', double_decoded=True), '%252B44')

    def test_plus_sign_is_encoded_the_way_each_method_needs_it(self):
        """
        Last.fm decodes the name given to artist.gettoptags twice and the
        names given to album.gettoptags and track.gettoptags once (checked
        against the live API). Getting it wrong finds no tags at all.
        """
        for use_get_url in (True, False):
            ws = _FakeWebService(use_get_url=use_get_url)
            meta = Metadata({
                'title': '1+1', 'artist': 'Florence + the Machine', 'tracknumber': '1',
                'album': 'Lungs +', 'albumartist': 'Florence + the Machine',
            })
            tagger = plugin.LastFMTagger(_FakeAlbum(ws, meta), meta, None)
            tagger.request_track_toptags()
            tagger.request_artist_toptags()
            tagger.request_album_toptags()
            sent = {kw['queryargs']['method']: kw['queryargs'] for _, kw in ws.calls}
            self.assertEqual(
                sent['artist.gettoptags']['artist'], 'Florence%20%252B%20the%20Machine')
            self.assertEqual(
                sent['track.gettoptags']['artist'], 'Florence%20%2B%20the%20Machine')
            self.assertEqual(sent['track.gettoptags']['track'], '1%2B1')
            self.assertEqual(
                sent['album.gettoptags']['artist'], 'Florence%20%2B%20the%20Machine')
            self.assertEqual(sent['album.gettoptags']['album'], 'Lungs%20%2B')
            plugin.PENDING.clear()

    def test_failing_handler_never_leaves_album_loading(self):
        ws = _FakeWebService(use_get_url=True)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        tagger = plugin.LastFMTagger(album, meta, None)

        def boom():
            raise RuntimeError('broken category config')

        tagger.before_finalize.append(boom)
        tagger.request_artist_toptags()
        for _, kwargs in ws.calls:
            kwargs['handler'](TOPTAGS, None, 0)   # must not raise into Qt
        self.assertEqual(album._requests, 0)
        self.assertEqual(album.finalized_count, 1)

    def test_cache_lru_eviction(self):
        with mock.patch.object(plugin, 'MAX_CACHE_SIZE', 2):
            plugin._cache_set(('k1',), [('rock', 100)])
            plugin._cache_set(('k2',), [('pop', 90)])
            # Access k1 so k2 becomes least recently used
            self.assertEqual(plugin._cache_get(('k1',)), [('rock', 100)])
            plugin._cache_set(('k3',), [('jazz', 80)])
            self.assertIn(('k1',), plugin.CACHE)
            self.assertIn(('k3',), plugin.CACHE)
            self.assertNotIn(('k2',), plugin.CACHE)

    def test_track_processor_does_not_load_album_tracks(self):
        ws = _FakeWebService(use_get_url=True)
        meta = Metadata({'title': 'Song 1', 'artist': 'Daft Punk', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        release = self._make_release_node()
        t = plugin.LastFMTagger(album, meta, release, load_tracks=False)
        self.assertEqual(t.tracks, [])
        a = plugin.LastFMTagger(album, meta, release, load_tracks=True)
        self.assertEqual(len(a.tracks), 2)


class TestCustomConfigAndReload(unittest.TestCase):
    def tearDown(self):
        settings.reload_config()

    def test_custom_weights_exclusions_and_custom_category(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_ini = os.path.join(tmpdir, 'custom.ini')
            with open(custom_ini, 'w', encoding='utf-8') as fh:
                fh.write(
                    '[global]\n'
                    'min_score = 15\n'
                    'exclude = *live*, badtag\n'
                    '[weights]\n'
                    'album = 20\n'
                    'album_artists = 50\n'
                    'album_tracks = 30\n'
                    'track_artist = 3\n'
                    'track = 7\n'
                    '[category-instrument]\n'
                    'enabled = True\n'
                    'limit = 2\n'
                    'metatag_track = instrument\n'
                    'metatag_album = albuminstrument\n'
                    'default_unknown =\n'
                    '[searchlist]\n'
                    'instrument = piano, *guitar*, synth\n'
                )

            settings.reload_config(['defaults.ini', custom_ini])
            self.assertEqual(settings.MIN_SCORE, 15)
            self.assertEqual(settings.CONFIG['album']['weight']['album'], 20)
            self.assertEqual(settings.CONFIG['track']['weight']['artist'], 3)

            by_name = {c.name: c for c in settings.CATEGORIES}
            self.assertIn('instrument', by_name)
            inst_cat = by_name['instrument']
            self.assertEqual(inst_cat.default_unknown, '')
            self.assertIn('electric guitar', inst_cat.searchlist)
            self.assertNotIn('live guitar', inst_cat.searchlist)

    def test_save_user_config_and_options_helpers(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, 'config.ini')
            updates = options.build_config_updates(
                lastfm_key='mykey1234',
                ignore_feat_artists=True,
                soundtrack_is_no_genre=False,
                default_unknown='',
                min_score=10,
                default_mode='append',
                cache_enabled=True,
                cache_ttl_days=30,
                category_states={'grouping': True, 'year': False},
            )
            settings.save_user_config(updates, path=cfg_path)
            loaded = settings.load_config_file(cfg_path)
            self.assertEqual(loaded.get('global', 'lastfm_key'), 'mykey1234')
            self.assertTrue(loaded.getboolean('global', 'ignore_feat_artists'))
            self.assertEqual(loaded.get('global', 'default_unknown'), '')
            self.assertEqual(loaded.getint('global', 'min_score'), 10)
            self.assertEqual(loaded.get('category-defaults', 'mode'), 'append')
            self.assertEqual(loaded.getint('global', 'cache_ttl_days'), 30)
            self.assertFalse(loaded.getboolean('category-year', 'enabled'))

            with mock.patch.object(settings, 'get_user_config_path', return_value=os.path.join(tmpdir, 'new.ini')):
                created = options.ensure_user_config_file()
                self.assertTrue(os.path.exists(created))

    def test_saving_keeps_comments_and_untouched_settings(self):
        original = (
            '; my notes\r\n'
            '[global]\r\n'
            '# personal key\r\n'
            'LastFM_Key = abc123\r\n'
            'exclude = seen live,\r\n'
            '          favorites\r\n'
            '\r\n'
            '[translations]\r\n'
            'synth pop = synthpop\r\n'
        )
        updated = settings.update_ini_text(original, {
            'global': {'lastfm_key': 'newkey', 'exclude': 'live', 'min_score': 5},
            'category-mood': {'enabled': 'False'},
        })
        self.assertEqual(updated, (
            '; my notes\r\n'
            '[global]\r\n'
            '# personal key\r\n'
            'LastFM_Key = newkey\r\n'
            'exclude = live\r\n'
            'min_score = 5\r\n'
            '\r\n'
            '[translations]\r\n'
            'synth pop = synthpop\r\n'
            '\r\n'
            '[category-mood]\r\n'
            'enabled = False\r\n'
        ))
        # applying the same values again changes nothing
        self.assertEqual(settings.update_ini_text(updated, {'global': {'min_score': 5}}), updated)
        # and the result is still a valid config
        parsed = settings.new_parser()
        parsed.read_string(updated)
        self.assertEqual(parsed.get('global', 'lastfm_key'), 'newkey')
        self.assertEqual(parsed.get('global', 'exclude'), 'live')

    def test_only_changed_options_are_saved(self):
        current = options.build_config_updates(
            lastfm_key=settings.LASTFM_KEY,
            ignore_feat_artists=settings.ENABLE_IGNORE_FEAT_ARTISTS,
            soundtrack_is_no_genre=settings.get_config('global', 'soundtrack_is_no_genre', 'boolean'),
            default_unknown=settings.DEFAULT_UNKNOWN,
            min_score=settings.MIN_SCORE,
            default_mode='replace',
            cache_enabled=settings.CACHE_ENABLED,
            cache_ttl_days=settings.CACHE_TTL_DAYS,
            category_states={c.name: c.is_enabled for c in settings.CATEGORIES},
        )
        # an untouched options page must not write anything at all
        self.assertEqual(settings.changed_only(current), {})

        current['global']['min_score'] = '9'
        current['category-year']['enabled'] = 'True'
        self.assertEqual(settings.changed_only(current), {
            'global': {'min_score': '9'},
            'category-year': {'enabled': 'True'},
        })

    def test_percent_signs_and_bad_numbers_do_not_break_tagging(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            custom_ini = os.path.join(tmpdir, 'custom.ini')
            with open(custom_ini, 'w', encoding='utf-8') as fh:
                fh.write(
                    '[global]\n'
                    'default_unknown = 100% unknown\n'
                    '[category-genre]\n'
                    'limit = lots\n'
                    '[translations]\n'
                    'hundred percent = 100% pure\n'
                )
            settings.reload_config(['defaults.ini', custom_ini])
            self.assertEqual(settings.DEFAULT_UNKNOWN, '100% unknown')
            self.assertEqual(settings.translate_tag('hundred percent'), '100% pure')
            genre = {c.name: c for c in settings.CATEGORIES}['genre']
            self.assertEqual(genre.limit, 4)   # falls back instead of raising


class TestPersistentTagCache(unittest.TestCase):
    def test_disk_persistence_ttl_prune_and_clear(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'cache.db')
            key = (('artist', 'daft punk'), ('method', 'artist.gettoptags'))

            cache1 = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=7)
            cache1.set(key, [('electronic', 100), ('house', 80)])
            self.assertEqual(cache1.stats(), (1, 1))

            # Cold instance loads from SQLite disk cache
            cache2 = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=7)
            self.assertEqual(cache2.get(key), [('electronic', 100), ('house', 80)])
            self.assertEqual(cache2.stats(), (1, 1))

            # Expired entry returns None and is purged
            cache3 = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=1)
            with mock.patch('lastfmng.cache.time.time', return_value=time.time() + 2 * 86400):
                self.assertIsNone(cache3.get(key))
            self.assertEqual(cache3.stats(), (0, 0))

            # Re-populate, prune_expired, and clear
            cache3.set(key, [('electronic', 100)])
            with mock.patch('lastfmng.cache.time.time', return_value=time.time() + 2 * 86400):
                removed = cache3.prune_expired()
            self.assertEqual(removed, 1)

            cache3.set(key, [('electronic', 100)])
            cache3.clear(clear_disk=True)
            self.assertEqual(cache3.stats(), (0, 0))

    def test_expired_rows_are_pruned_on_first_write_of_a_session(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'cache.db')
            old = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=1)
            with mock.patch('lastfmng.cache.time.time', return_value=time.time() - 5 * 86400):
                old.set(('stale-1',), [('rock', 1)])
                old.set(('stale-2',), [('pop', 1)])
            self.assertEqual(old.stats()[1], 2)

            # a new session that never asks for the stale keys again
            fresh = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=1)
            fresh.set(('new',), [('jazz', 1)])
            self.assertEqual(fresh.stats()[1], 1)


class TestPicardV3Support(unittest.TestCase):
    def setUp(self):
        self._orig_disk_enabled = plugin.TAG_CACHE.disk_enabled
        plugin.TAG_CACHE.configure(disk_enabled=False)
        plugin.TAG_CACHE.clear(clear_disk=False)
        plugin.PENDING.clear()
        plugin.ALBUM_KEYS.clear()
        plugin.FORCE_NETWORK.clear()
        QtCore.QTimer.clear()

    def tearDown(self):
        plugin.TAG_CACHE.clear(clear_disk=False)
        plugin.PENDING.clear()
        plugin.ALBUM_KEYS.clear()
        plugin.FORCE_NETWORK.clear()
        plugin.TAG_CACHE.configure(disk_enabled=self._orig_disk_enabled)
        QtCore.QTimer.clear()

    def test_manifest_toml_is_valid(self):
        if tomllib is None:
            self.skipTest('tomllib requires Python 3.11+')
        # Picard 3 clones the repository and reads MANIFEST.toml from its root
        with open(os.path.join(REPO_ROOT, 'MANIFEST.toml'), 'rb') as fh:
            manifest = tomllib.load(fh)
        self.assertEqual(manifest['name'], 'Last.fm.ng')
        self.assertIn('3.0', manifest['api'])
        self.assertTrue(manifest['authors'])
        self.assertEqual(manifest['version'], lastfmng.PLUGIN_VERSION)
        # same rules as picard.plugin3.validator (it rejects anything else)
        self.assertRegex(
            manifest['uuid'],
            re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'),
        )
        self.assertLessEqual(len(manifest['description']), 200)
        self.assertLessEqual(len(manifest.get('long_description', '')), 2000)
        self.assertNotRegex(manifest.get('long_description', ''), r'<[^>]+>')
        self.assertFalse(os.path.exists(os.path.join(REPO_ROOT, 'lastfmng', 'MANIFEST.toml')))

    def test_repository_root_loads_like_a_picard3_plugin(self):
        """Load the repository root the way picard.plugin3.plugin.Plugin does."""
        module_name = 'picard.plugins.last_fm_ng_test'
        spec = importlib.util.spec_from_file_location(
            module_name, os.path.join(REPO_ROOT, '__init__.py')
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
            self.assertTrue(callable(module.enable))
            self.assertTrue(callable(module.disable))
            self.assertEqual(module.enable.__module__, module_name + '.lastfmng')
            self.assertIsNone(module.disable())
        finally:
            for name in [n for n in sys.modules if n.startswith(module_name)]:
                del sys.modules[name]

    def _enable(self, ws):
        api = _FakeV3Api(ws)
        lastfmng.enable(api)
        return api

    def test_enable_registers_everything(self):
        api = self._enable(_FakeWebService())
        self.assertEqual(len(api.track_processors), 1)
        self.assertEqual(len(api.album_processors), 1)
        self.assertEqual(api.script_functions[0][1], 'set2')
        expected = [actions.RefreshLastFmTags, actions.RefreshSelectedLastFmTags]
        self.assertEqual(api.album_actions, expected)
        self.assertEqual(api.track_actions, expected)
        self.assertIsNone(lastfmng.disable())

    def test_track_processor_receives_track_and_blocks_album(self):
        """Picard 3 passes the Track (not the Album) to track processors."""
        ws = _FakeWebService()
        api = self._enable(ws)
        meta = Metadata({'title': 'Around the World', 'artist': 'Daft Punk', 'tracknumber': '1'})
        album = _FakeV3Album(meta)
        track = types.SimpleNamespace(album=album, metadata=meta)

        api.track_processors[0](api, track, meta, {}, None)

        # one blocking task holds the album while both requests are open
        self.assertEqual(len(ws.calls), 2)
        self.assertEqual(api.blocking_flags, [True])
        self.assertEqual(len(album._pending_tasks), 1)
        self.assertEqual(album._requests, 0)   # deprecated counter untouched

        ws.calls[0][1]['handler'](TOPTAGS, None, 0)
        self.assertEqual(len(album._pending_tasks), 1)
        self.assertEqual(album.finalized_count, 0)
        self.assertEqual(meta['grouping'], '')   # nothing written yet

        ws.calls[1][1]['handler'](TOPTAGS, None, 0)
        self.assertEqual(len(album._pending_tasks), 0)
        self.assertEqual(album.finalized_count, 1)
        # tags are in place before Picard finalizes the album
        self.assertEqual(meta['grouping'], 'Electronic')
        self.assertIn('House', meta.getall('genre'))

    def test_album_processor_blocks_until_all_tags_arrived(self):
        ws = _FakeWebService()
        api = self._enable(ws)
        meta = Metadata({'album': 'Discovery', 'albumartist': 'Daft Punk'})
        album = _FakeV3Album(meta)
        release = {'media': [{'position': 1, 'tracks': [
            {'recording': {'id': 'r1'}, 'title': 'Song 1', 'artist': 'Daft Punk', 'number': 1},
            {'recording': {'id': 'r2'}, 'title': 'Song 2', 'artist': 'Daft Punk', 'number': 2},
        ]}]}
        api.album_processors[0](api, album, meta, release)
        self.assertEqual(len(ws.calls), 4)
        for _, kwargs in ws.calls:
            self.assertEqual(album.finalized_count, 0)
            kwargs['handler'](TOPTAGS, None, 0)
        self.assertEqual(album.finalized_count, 1)
        self.assertEqual(album.max_pending, 1)
        self.assertEqual(meta['albumgrouping'], 'Electronic')

    def test_long_running_task_is_renewed(self):
        """Picard drops blocking tasks after 30s; ours restarts on progress."""
        ws = _FakeWebService()
        api = self._enable(ws)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeV3Album(meta)
        with mock.patch.object(plugin, 'TASK_RENEW_SECONDS', 0):
            api.track_processors[0](api, types.SimpleNamespace(album=album), meta, {}, None)
            first = list(album._pending_tasks)
            ws.calls[0][1]['handler'](TOPTAGS, None, 0)
            renewed = list(album._pending_tasks)
            self.assertEqual(len(renewed), 1)
            self.assertNotEqual(first, renewed)
            self.assertEqual(album.finalized_count, 0)   # never unblocked in between
            ws.calls[1][1]['handler'](TOPTAGS, None, 0)
        self.assertEqual(album._pending_tasks, {})
        self.assertEqual(album.finalized_count, 1)
        self.assertEqual(api.blocking_flags, [True, True])

    def test_album_resumes_on_picard_30_without_auto_resume(self):
        """Picard 3.0.0-3.0.2 do not resume loading after a blocking task."""
        ws = _FakeWebService()
        api = self._enable(ws)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeV3Album(meta, auto_resume=False)
        api.track_processors[0](api, types.SimpleNamespace(album=album), meta, {}, None)
        for _, kwargs in ws.calls:
            kwargs['handler'](TOPTAGS, None, 0)
        self.assertEqual(album.finalized_count, 1)
        self.assertTrue(album.loaded)

    def test_removed_album_is_left_alone(self):
        ws = _FakeWebService()
        api = self._enable(ws)
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeV3Album(meta, auto_resume=False)
        api.track_processors[0](api, types.SimpleNamespace(album=album), meta, {}, None)
        album._pending_tasks.clear()   # what Album.cancel_tasks() does on removal
        for _, kwargs in ws.calls:
            kwargs['handler'](TOPTAGS, None, 0)
        self.assertEqual(api.completed, [])
        self.assertEqual(album.finalized_count, 0)


class TestPicard2Registration(unittest.TestCase):
    def test_submodule_objects_are_registered_under_the_plugin_name(self):
        """
        Picard 2 activates only what is filed under the plugin's own module
        name; objects from submodules must be re-homed or they are ignored.
        """
        self.assertEqual(func_set2.__module__, 'lastfmng')
        self.assertEqual(lastfmng.track_metadata_processor.__module__, 'lastfmng')
        self.assertEqual(lastfmng.album_metadata_processor.__module__, 'lastfmng')
        if options.LastFMOptionsPage is not None:
            self.assertEqual(options.LastFMOptionsPage.__module__, 'lastfmng')
        self.assertEqual(actions.RefreshLastFmTags.__module__, 'lastfmng')
        from picard.ui import itemviews
        self.assertIn(actions.RefreshLastFmTags, itemviews.album_actions)
        self.assertIn(actions.RefreshLastFmTags, itemviews.track_actions)


class TestMixinsAndReadtags(unittest.TestCase):
    def test_collect_unused_and_readtags_cli(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with mock.patch('lastfmng.unused.USER_PLUGIN_DIR', tmpdir):
                ws = _FakeWebService(use_get_url=True)
                meta = Metadata({'title': 'T', 'artist': 'A'})
                album = _FakeAlbum(ws, meta)
                tagger = plugin.LastFMTagger(album, meta, None)
                tagger.toptags['track'] = [
                    ('rock', 100),  # known tag -> ignored
                    ('synthwave-xyz', 75),  # unknown -> saved
                    ('vaporwave-xyz', 50),  # unknown -> saved
                ]
                tagger.collect_unused()
                # Collect again to verify score accumulation
                tagger.collect_unused()

            db_path = os.path.join(tmpdir, 'lastfmng.db')
            self.assertTrue(os.path.exists(db_path))

            rows = readtags.read_top_tags(db_path, count=5)
            self.assertEqual(rows, [('synthwave-xyz', 150), ('vaporwave-xyz', 100)])

            buf = io.StringIO()
            with redirect_stdout(buf):
                exit_code = readtags.main(['1', '--db', db_path])
            self.assertEqual(exit_code, 0)
            self.assertEqual(buf.getvalue().strip(), 'synthwave-xyz (150)')


class _WorkflowCase(unittest.TestCase):
    """Lookups without disk cache, with a clean slate before and after."""

    def setUp(self):
        self._orig_disk_enabled = plugin.TAG_CACHE.disk_enabled
        plugin.TAG_CACHE.configure(disk_enabled=False)
        self._reset()

    def tearDown(self):
        self._reset()
        plugin.TAG_CACHE.configure(disk_enabled=self._orig_disk_enabled)

    @staticmethod
    def _reset():
        plugin.TAG_CACHE.clear(clear_disk=False)
        plugin.PENDING.clear()
        plugin.ALBUM_KEYS.clear()
        plugin.FORCE_NETWORK.clear()
        QtCore.QTimer.clear()


class TestArtistCredits(unittest.TestCase):
    def test_plain_punctuation(self):
        self.assertEqual(plain_punctuation('Sweet Child o\u2019 Mine'), "Sweet Child o' Mine")
        self.assertEqual(plain_punctuation('Del\u2010Tones'), 'Del-Tones')
        self.assertEqual(plain_punctuation('Storm\u2026'), 'Storm...')
        self.assertEqual(plain_punctuation('\u201cHeroes\u201d'), '"Heroes"')
        self.assertEqual(plain_punctuation('Sigur R\u00f3s'), 'Sigur R\u00f3s')   # letters stay
        self.assertEqual(plain_punctuation(''), '')

    def _joint(self):
        return Metadata({
            'artist': 'Ann & Bob feat. Cy',
            'artists': ['Ann', 'Bob', 'Cy'],
            'musicbrainz_artistid': ['id-ann', 'id-bob', 'id-cy'],
        })

    def test_credits_and_featured_artists(self):
        self.assertEqual(credited_artists(self._joint()), [
            ('Ann', 'id-ann', False), ('Bob', 'id-bob', False), ('Cy', 'id-cy', True),
        ])
        # album artists come from their own tags
        album = Metadata({
            'albumartist': 'Ann and Bob',
            '~albumartists': ['Ann', 'Bob'],
            'musicbrainz_albumartistid': ['id-ann', 'id-bob'],
        })
        self.assertEqual(
            credited_artists(album, album=True),
            [('Ann', 'id-ann', False), ('Bob', 'id-bob', False)],
        )
        self.assertEqual(credited_artists(Metadata({'artist': 'Ann'})), [])

    def test_every_credited_artist_is_a_lookup_of_their_own(self):
        meta = self._joint()
        self.assertEqual(
            lookup_artists(meta),
            [('Ann', 'id-ann'), ('Bob', 'id-bob'), ('Cy', 'id-cy')],
        )
        self.assertEqual(
            lookup_artists(meta, ignore_featured=True),
            [('Ann', 'id-ann'), ('Bob', 'id-bob')],
        )
        # switched off: the credit as a whole, which no single ID stands for
        self.assertEqual(lookup_artists(meta, split=False), [('Ann & Bob feat. Cy', '')])
        self.assertEqual(
            lookup_artists(meta, split=False, ignore_featured=True), [('Ann & Bob', '')])

    def test_single_and_missing_credits(self):
        solo = Metadata({
            'artist': 'Ann', 'artists': ['Ann'], 'musicbrainz_artistid': ['id-ann'],
        })
        self.assertEqual(lookup_artists(solo), [('Ann', 'id-ann')])
        self.assertEqual(lookup_artists(solo, split=False), [('Ann', 'id-ann')])
        # no credits in the metadata (non-album tracks, other sources)
        self.assertEqual(lookup_artists(Metadata({'artist': 'Ann ft. Bob'})), [('Ann ft. Bob', '')])
        self.assertEqual(
            lookup_artists(Metadata({'artist': 'Ann ft. Bob'}), ignore_featured=True),
            [('Ann', '')],
        )
        self.assertEqual(lookup_artists(Metadata()), [])

    def test_ids_are_dropped_when_they_do_not_line_up(self):
        meta = Metadata({
            'artist': 'Ann & Bob', 'artists': ['Ann', 'Bob'],
            'musicbrainz_artistid': ['id-ann'],
        })
        self.assertEqual(lookup_artists(meta), [('Ann', ''), ('Bob', '')])
        # names that are not part of the display name: nobody counts as featured
        other = Metadata({
            'artist': 'A. feat. B.', 'artists': ['Ann', 'Bob'],
            'musicbrainz_artistid': ['id-ann', 'id-bob'],
        })
        self.assertEqual(
            lookup_artists(other, ignore_featured=True),
            [('Ann', 'id-ann'), ('Bob', 'id-bob')],
        )


class TestLookupStrategy(_WorkflowCase):
    def _duet(self):
        return Metadata({
            'title': 'Duet', 'tracknumber': '1',
            'artist': 'Ann and Bob',
            'artists': ['Ann', 'Bob'],
            'musicbrainz_artistid': ['id-ann', 'id-bob'],
        })

    def test_artists_are_asked_for_by_mbid_first_and_by_name_second(self):
        ws = _FakeWebService()
        meta = self._duet()
        album = _FakeAlbum(ws, meta)
        tagger = plugin.LastFMTagger(album, meta, None)
        tagger.request_artist_toptags()

        self.assertEqual(
            [(q['method'], q.get('mbid'), q.get('artist')) for q in _sent(ws)],
            [('artist.gettoptags', 'id-ann', None), ('artist.gettoptags', 'id-bob', None)],
        )
        self.assertEqual(album._requests, 2)

        # Last.fm knows Ann's ID but not Bob's: Bob is asked for by name
        ws.calls[0][1]['handler'](_toptags(('rock', 100)), None, 0)
        self.assertEqual(len(ws.calls), 2)
        ws.calls[1][1]['handler'](NO_TAGS, None, 0)
        self.assertEqual(len(ws.calls), 3)
        self.assertEqual(_sent(ws)[2].get('artist'), 'Bob')
        self.assertNotIn('mbid', _sent(ws)[2])
        self.assertEqual(album._requests, 1)    # still the same two requests
        ws.calls[2][1]['handler'](_toptags(('jazz', 80)), None, 0)

        self.assertEqual(album._requests, 0)
        self.assertEqual(album.finalized_count, 1)
        # two artists share the weight of one
        self.assertEqual(sorted(tagger.toptags['artist']), [('jazz', 40.0), ('rock', 50.0)])

    def test_mbid_lookups_can_be_switched_off(self):
        ws = _FakeWebService()
        meta = self._duet()
        with settings.Overrides({'global': {'lookup_by_mbid': 'False'}}):
            plugin.LastFMTagger(_FakeAlbum(ws, meta), meta, None).request_artist_toptags()
        self.assertEqual([q.get('artist') for q in _sent(ws)], ['Ann', 'Bob'])
        self.assertFalse(any('mbid' in q for q in _sent(ws)))

    def test_credit_splitting_can_be_switched_off(self):
        ws = _FakeWebService()
        meta = self._duet()
        with settings.Overrides({'global': {'split_artist_credits': 'False'}}):
            tagger = plugin.LastFMTagger(_FakeAlbum(ws, meta), meta, None)
            tagger.request_artist_toptags()
            tagger.request_track_toptags()
        self.assertEqual(
            [(q['method'], q.get('artist')) for q in _sent(ws)],
            [('artist.gettoptags', 'Ann and Bob'), ('track.gettoptags', 'Ann and Bob')],
        )
        ws.calls[1][1]['handler'](NO_TAGS, None, 0)
        self.assertEqual(len(ws.calls), 2)      # no second try under another name

    def test_track_is_tried_under_the_first_artist_when_the_credit_finds_nothing(self):
        ws = _FakeWebService()
        meta = self._duet()
        album = _FakeAlbum(ws, meta)
        tagger = plugin.LastFMTagger(album, meta, None)
        tagger.request_track_toptags()
        self.assertEqual(
            [(q['artist'], q['track']) for q in _sent(ws)], [('Ann and Bob', 'Duet')])
        self.assertFalse(any('mbid' in q for q in _sent(ws)))   # Last.fm refuses those

        ws.calls[0][1]['handler'](NO_TAGS, None, 0)
        self.assertEqual([q['artist'] for q in _sent(ws)], ['Ann and Bob', 'Ann'])
        self.assertEqual(album._requests, 1)
        ws.calls[1][1]['handler'](_toptags(('rock', 100)), None, 0)
        self.assertEqual(album._requests, 0)
        self.assertEqual(tagger.toptags['track'], [('rock', 100)])

        # both answers are cached: nothing is asked twice
        ws.calls.clear()
        again = plugin.LastFMTagger(_FakeAlbum(ws, meta), meta, None)
        again.request_track_toptags()
        QtCore.QTimer.flush()
        self.assertEqual(ws.calls, [])
        self.assertEqual(again.toptags['track'], [('rock', 100)])

    def test_typographic_punctuation_is_sent_plain(self):
        ws = _FakeWebService()
        meta = Metadata({
            'title': 'Sweet Child o\u2019 Mine', 'tracknumber': '1',
            'artist': 'Guns N\u2019 Roses',
            'album': 'A Hard Day\u2019s Night\u2026', 'albumartist': 'Guns N\u2019 Roses',
        })
        tagger = plugin.LastFMTagger(_FakeAlbum(ws, meta), meta, None)
        tagger.request_track_toptags()
        tagger.request_artist_toptags()
        tagger.request_album_toptags()
        sent = {q['method']: q for q in _sent(ws)}
        self.assertEqual(sent['track.gettoptags']['track'], "Sweet Child o' Mine")
        self.assertEqual(sent['track.gettoptags']['artist'], "Guns N' Roses")
        self.assertEqual(sent['artist.gettoptags']['artist'], "Guns N' Roses")
        self.assertEqual(sent['album.gettoptags']['album'], "A Hard Day's Night...")

    def test_album_tracks_share_artist_lookups(self):
        ws = _FakeWebService()
        meta = Metadata({'album': 'Duets', 'albumartist': 'Ann'})
        tracks = [
            types.SimpleNamespace(metadata=self._duet()),
            types.SimpleNamespace(metadata=Metadata({
                'title': 'Solo', 'artist': 'Ann', 'artists': ['Ann'],
                'musicbrainz_artistid': ['id-ann'],
            })),
        ]
        album = _FakeAlbum(ws, meta)
        tagger = plugin.LastFMTagger(album, meta, None, tracks=tracks)
        tagger.request_all_artist_toptags()
        # Ann twice (one request), Bob once
        self.assertEqual([q['mbid'] for q in _sent(ws)], ['id-ann', 'id-bob'])
        self.assertEqual(album._requests, 3)
        ws.calls[0][1]['handler'](_toptags(('rock', 100)), None, 0)
        ws.calls[1][1]['handler'](_toptags(('jazz', 100)), None, 0)
        self.assertEqual(album._requests, 0)
        # half an Ann and half a Bob for the duet, a whole Ann for the solo
        self.assertEqual(
            apply_tag_weight((tagger.toptags['all_artist'], 1)),
            [('rock', 150.0), ('jazz', 50.0)],
        )


class TestAlbumFallback(_WorkflowCase):
    def _track(self):
        return Metadata({
            'title': 'T', 'artist': 'A', 'tracknumber': '1',
            # what the album processor wrote before Picard created the track
            'albumgrouping': 'Rock',
            'albumgenre': 'Unknown',
            'albummood': ['Calm', 'Dreamy'],
        })

    def test_track_without_tags_takes_the_albums(self):
        meta = self._track()
        tagger = plugin.LastFMTagger(_FakeAlbum(_FakeWebService(), meta), meta, None)
        tagger.filter_and_set_metadata('track', [('jazz', 100)])
        self.assertEqual(meta['grouping'], 'Jazz')                   # its own tag wins
        self.assertEqual(meta.getall('mood'), ['Calm', 'Dreamy'])    # none of its own
        self.assertEqual(meta.getall('genre'), ['Unknown'])          # the album has none either

        by_name = {e['category'].name: e for e in tagger.report['categories']}
        self.assertTrue(by_name['mood']['from_album'])
        self.assertFalse(by_name['grouping']['from_album'])
        self.assertEqual(by_name['mood']['final'], ['Calm', 'Dreamy'])

    def test_fallback_is_a_category_setting(self):
        meta = self._track()
        with settings.Overrides({'category-mood': {'album_fallback': 'False'}}):
            self.assertFalse(_category('mood').album_fallback)
            self.assertTrue(_category('grouping').album_fallback)
            tagger = plugin.LastFMTagger(_FakeAlbum(_FakeWebService(), meta), meta, None)
            tagger.filter_and_set_metadata('track', [])
        self.assertEqual(meta.getall('mood'), ['Unknown'])
        self.assertEqual(meta['grouping'], 'Rock')
        self.assertTrue(_category('mood').album_fallback)

    def test_album_tags_are_not_filled_from_themselves(self):
        meta = Metadata({'album': 'X', 'albumartist': 'A', 'albumgrouping': 'Rock'})
        tagger = plugin.LastFMTagger(_FakeAlbum(_FakeWebService(), meta), meta, None)
        tagger.filter_and_set_metadata('album', [])
        self.assertEqual(meta['albumgrouping'], 'Unknown')


class TestRefreshAction(_WorkflowCase):
    def test_track_refresh_bypasses_cache_and_preserves_edits(self):
        ws = _FakeWebService()
        meta = Metadata({'title': 'T', 'artist': 'A', 'tracknumber': '1'})
        album = _FakeAlbum(ws, meta)
        album.id = 'album-1'
        album.metadata = Metadata({'album': 'Record', 'albumartist': 'A'})
        track = types.SimpleNamespace(album=album, metadata=meta, files=[])
        other_track = types.SimpleNamespace(album=album, metadata=Metadata({'title': 'Other'}))
        album.tracks = [track, other_track]
        album.load = mock.Mock()
        other = _FakeAlbum(ws, meta)
        other.id = 'album-2'
        other.tracks = []
        other.load = mock.Mock()
        other.can_refresh = lambda: False       # e.g. still loading

        lastfmng.track_metadata_processor(album, meta, {}, None)
        for _, kwargs in list(ws.calls):
            kwargs['handler'](TOPTAGS, None, 0)
        self.assertEqual(len(plugin.CACHE), 2)
        self.assertEqual(len(plugin.ALBUM_KEYS['album-1']), 2)
        self.assertTrue(all(kw['cacheloadcontrol'] == plugin.PREFER_CACHE for _, kw in ws.calls))

        # The album-key index may have evicted the album in a large library.
        plugin.ALBUM_KEYS.clear()
        ws.calls.clear()
        refreshed = actions.refresh_albums([track, track, other, object()])
        self.assertEqual(refreshed, [album])
        album.load.assert_not_called()
        other.load.assert_not_called()
        self.assertTrue(actions.is_refreshing(album))
        self.assertEqual(len(ws.calls), 2)
        self.assertTrue(
            all(kw['cacheloadcontrol'] == plugin.ALWAYS_NETWORK for _, kw in ws.calls))
        self.assertNotEqual(plugin.ALWAYS_NETWORK, plugin.PREFER_CACHE)
        self.assertEqual(plugin.FORCE_NETWORK, set())
        meta['mood'] = 'Edited during refresh'
        for _, kwargs in ws.calls:
            kwargs['handler'](_toptags(('rock', 99), ('happy', 90)), None, 0)
        QtCore.QTimer.flush()
        self.assertFalse(actions.is_refreshing(album))
        self.assertEqual(meta['grouping'], 'Rock')
        self.assertEqual(meta['mood'], 'Edited during refresh')
        self.assertEqual(other_track.metadata, {'title': 'Other'})

    def test_action_is_titled_for_both_picard_versions(self):
        self.assertEqual(actions.RefreshLastFmTags.NAME, 'Refresh Last.fm tags')
        self.assertEqual(actions.RefreshLastFmTags.TITLE, 'Refresh Last.fm tags')
        album = mock.Mock(id='a', tracks=[], can_refresh=True)
        with mock.patch.object(actions, 'refresh_albums') as refresh:
            actions.RefreshLastFmTags().callback([album])
        refresh.assert_called_once_with([album], api=None)
        album.load.assert_not_called()
        with mock.patch.object(actions, '_select_categories', return_value=({'genre'}, True)), \
                mock.patch.object(actions, 'refresh_albums') as refresh:
            actions.RefreshSelectedLastFmTags().callback([album])
        refresh.assert_called_once_with([album], only_categories={'genre'}, artist_only=True, api=None)


class TestPreview(_WorkflowCase):
    RESPONSE = _toptags(
        ('electronic', 100), ('idm', 90), ('downtempo', 80), ('weird-xyz', 70),
        ('happy', 60), ('dubstep', 10),
    )

    def _preview(self, updates):
        ws = _FakeWebService()
        meta = Metadata({'album': 'Discovery', 'albumartist': 'Daft Punk'})
        track = types.SimpleNamespace(
            metadata=Metadata({'title': 'Song 1', 'artist': 'Daft Punk'}))
        tagger = plugin.LastFMTagger(
            None, meta, None, tracks=[track], detached=True, webservice=ws)
        overrides = settings.Overrides(updates)
        tagger.context = lambda: overrides
        reports = []
        tagger.before_finalize.append(tagger.process_album_tags)
        tagger.before_finalize.append(lambda: reports.append(tagger.report))
        with overrides:
            tagger.request_album_toptags()
            tagger.request_all_track_toptags()
            tagger.request_all_artist_toptags()
        self.assertEqual(len(ws.calls), 3)
        for _, kwargs in list(ws.calls):
            kwargs['handler'](self.RESPONSE, None, 0)
        self.assertEqual(len(reports), 1)
        return meta, reports[0]

    def test_detached_tagger_explains_the_result(self):
        with mock.patch.object(settings, 'ENABLE_COLLECT_UNUSED', True), \
                mock.patch.object(unused, 'add') as collect:
            meta, report = self._preview({})
        collect.assert_not_called()      # a preview leaves no traces
        self.assertEqual(meta['albumgrouping'], 'Electronic')
        self.assertEqual(meta.getall('albumgenre'), ['IDM', 'Downtempo'])

        rows = {title.split('  ')[0]: (result, children)
                for title, result, children in options.preview_rows(report)}
        self.assertEqual(rows['grouping'][0], 'Electronic')
        result, children = rows['genre']
        self.assertEqual(result, 'IDM, Downtempo')
        self.assertEqual(children, [
            ('idm', '90%', 'used'),
            ('downtempo', '80%', 'used'),
            ('dubstep', '10%', 'too rare: below 40% of the best genre tag'),
        ])
        self.assertEqual(rows['mood'][0], 'Happy')
        self.assertEqual(rows['city'][0], 'Unknown  (nothing found)')
        self.assertEqual(
            rows['Tags without a category (1)'][1], [('weird-xyz', '70%', 'not on any list')])
        self.assertEqual(rows['Received from Last.fm'][1], [
            ('album', '', '6 tags'),
            ('tracks of the album', '', '6 tags'),
            ('artists of the album', '', '6 tags'),
        ])

    def test_preview_uses_unsaved_settings_without_activating_them(self):
        meta, report = self._preview({
            'category-genre': {'limit': '1'},
            'global': {'min_score': '65'},
            'translations': {'idm': 'intelligent dance music'},
            'searchlist-extra': {'genre': 'intelligent dance music'},
        })
        self.assertEqual(meta.getall('albumgenre'), ['Intelligent Dance Music'])
        self.assertEqual(meta['albummood'], 'Unknown')      # "happy" (60) is below 65
        rows = {title.split('  ')[0]: children
                for title, _result, children in options.preview_rows(report)}
        self.assertEqual(rows['genre'], [
            ('intelligent dance music', '90%', 'used'),
            ('downtempo', '80%', 'over the limit of 1'),
        ])
        # the active settings are what they were
        self.assertEqual(_category('genre').limit, 4)
        self.assertEqual(settings.MIN_SCORE, 1)
        self.assertEqual(settings.translate_tag('idm'), 'idm')

    def test_overflow_is_explained(self):
        report = {
            'scope': 'track', 'sources': {'track': 2, 'artist': 0},
            'tags': [('rock', 100), ('pop', 80)],
            'unmatched': [],
        }
        report['categories'] = plugin.categorize(report['tags'], 'track')
        for entry in report['categories']:
            entry['final'] = [entry['value']] if entry['value'] else []
        rows = {title.split('  ')[0]: children
                for title, _result, children in options.preview_rows(report)}
        self.assertEqual(rows['grouping'], [
            ('rock', '100%', 'used'),
            ('pop', '80%', 'over the limit of 1, passed on to genre'),
        ])
        self.assertEqual(
            rows['genre'], [('pop', '80%', 'used (moved here from another category)')])


class TestSettingsStoreAndEditor(unittest.TestCase):
    def tearDown(self):
        settings.set_user_store(None)

    def test_settings_are_kept_in_picards_config_on_picard_3(self):
        section = _FakeConfigSection()
        api = _FakeV3Api(_FakeWebService())
        api.plugin_config = section
        with tempfile.TemporaryDirectory() as tmpdir:
            in_folder = os.path.join(tmpdir, 'config.ini')
            with mock.patch.object(settings, 'get_user_config_path', return_value=in_folder):
                lastfmng.enable(api)
                self.assertEqual(section['user_config'], '')
                self.assertIn('Picard', settings.user_store_description())

                settings.save_user_config({'global': {'min_score': '6'}})
                self.assertEqual(section['user_config'], '[global]\nmin_score = 6\n')
                self.assertEqual(settings.MIN_SCORE, 6)
                self.assertEqual(settings.get_user_config_text(), section['user_config'])
                # nothing is written into the folder Picard deletes on uninstall
                self.assertFalse(os.path.exists(in_folder))

        # uninstalling and installing again: a fresh plugin, the same section
        settings.set_user_store(None)
        self.assertEqual(settings.MIN_SCORE, 1)
        lastfmng.enable(api)
        self.assertEqual(settings.MIN_SCORE, 6)

    def test_broken_saved_settings_do_not_stop_the_plugin(self):
        section = _FakeConfigSection(user_config='[global]\nlastfm_port = eighty\n')
        api = _FakeV3Api(_FakeWebService())
        api.plugin_config = section
        lastfmng.enable(api)            # logs the problem instead of raising
        self.assertEqual(settings.LASTFM_PORT, 443)
        self.assertEqual(len(api.track_processors), 1)
        # the text is still there to be corrected in the options
        self.assertIn('eighty', settings.get_user_config_text())

        section['user_config'] = 'no section header\n'
        settings.reload_config()
        self.assertEqual(settings.LASTFM_PORT, 443)

    def test_settings_are_checked_before_they_are_saved(self):
        self.assertIsNone(settings.check_user_config({'global': {'min_score': '3'}}))
        self.assertIn('abc', settings.check_user_config({'global': {'lastfm_port': 'abc'}}))
        self.assertIsNotNone(
            settings.check_user_config({'category-decade': {'regexp': '([a-'}}))
        self.assertIsNotNone(settings.check_user_config(user_text='[global\nmin_score = 3\n'))
        self.assertIsNone(settings.check_user_config(user_text='[global]\nmin_score = 3\n'))
        # an option on top of the text, the way the options page saves
        self.assertIn('abc', settings.check_user_config(
            {'global': {'lastfm_port': 'abc'}}, user_text='[global]\nmin_score = 3\n'))
        # checking leaves everything as it was
        self.assertEqual(settings.MIN_SCORE, 1)
        self.assertEqual(settings.LASTFM_PORT, 443)

    def test_overrides_only_apply_inside_the_block(self):
        overrides = settings.Overrides({
            'global': {'min_score': '9', 'default_unknown': 'n/a'},
            'category-genre': {'limit': '2', 'metatag_album': ''},
        })
        self.assertEqual(settings.MIN_SCORE, 1)
        with overrides:
            self.assertEqual(settings.MIN_SCORE, 9)
            self.assertEqual(settings.DEFAULT_UNKNOWN, 'n/a')
            self.assertEqual(_category('genre').limit, 2)
            # an emptied tag name switches the category off for that scope
            self.assertIsNone(_category('genre').get_metatag('album'))
            with overrides:                      # nested use, as in callbacks
                self.assertEqual(settings.MIN_SCORE, 9)
            self.assertEqual(settings.MIN_SCORE, 9)
        self.assertEqual(settings.MIN_SCORE, 1)
        self.assertEqual(settings.DEFAULT_UNKNOWN, 'Unknown')
        self.assertEqual(_category('genre').get_metatag('album'), 'albumgenre')

    def test_additional_tags_extend_the_builtin_lists(self):
        with settings.Overrides({'searchlist-extra': {
            'genre': 'phonk-xyz, *core', 'decade': 'oldies', 'newcat': 'alpha, beta',
        }, 'category-newcat': {'metatag_track': 'newtag'}}):
            self.assertIn('phonk-xyz', _category('genre').searchlist)
            self.assertIn('nightcore', _category('genre').searchlist)       # wildcard
            self.assertIn('indie rock', _category('genre').searchlist)      # built in
            self.assertIn('oldies', _category('decade').searchlist)         # with a pattern
            self.assertIn('80s', _category('decade').searchlist)
            self.assertIn('beta', _category('newcat').searchlist)           # no built-in list
        self.assertNotIn('phonk-xyz', _category('genre').searchlist)

    def test_excluded_tags_are_not_reported_as_unknown(self):
        tags = [('soundtrack', 90), ('rock', 80), ('zzz-unknown', 70)]
        self.assertNotIn('soundtrack', _category('genre').searchlist)   # excluded by default
        self.assertEqual(settings.unmatched_tags(tags), [('zzz-unknown', 70)])

    def test_long_lists_are_saved_as_continued_lines(self):
        text = settings.update_ini_text(
            '[searchlist-extra]\ngenre = a,\n    b\n; note\n',
            {'searchlist-extra': {'genre': 'a, b,\nc, d', 'mood': 'x'}},
        )
        self.assertEqual(
            text, '[searchlist-extra]\ngenre = a, b,\n    c, d\n; note\nmood = x\n')
        parsed = settings.new_parser()
        parsed.read_string(text)
        self.assertEqual(parsed.get('searchlist-extra', 'genre'), 'a, b,\nc, d')
        # the same list, wrapped differently, is not a change
        with settings.Overrides({'searchlist-extra': {'genre': 'a, b,\nc, d'}}):
            self.assertEqual(
                settings.changed_only({'searchlist-extra': {'genre': 'a, b, c, d'}}), {})
        self.assertEqual(settings.changed_only({'searchlist-extra': {'genre': ''}}), {})
        self.assertEqual(settings.changed_only({'category-genre': {'threshold': '0.40'}}), {})

    def test_format_tag_list(self):
        self.assertEqual(
            options.format_tag_list(' Phonk ,\n hyper  pop,, phonk\nlo-fi '),
            'Phonk, hyper pop, lo-fi',
        )
        self.assertEqual(options.format_tag_list(None), '')

    def test_category_editor_writes_only_what_was_edited(self):
        initial = {c.name: options.category_state(c) for c in settings.CATEGORIES}
        self.assertEqual(options.build_category_updates(initial, initial), {})
        self.assertEqual(initial['grouping']['separator'], ', ')
        self.assertEqual(initial['genre']['threshold'], 40)
        self.assertEqual(initial['decade']['regexp'], '^([1-9][0-9])*[0-9]0s$')
        self.assertTrue(initial['mood']['album_fallback'])

        edited = {name: dict(state) for name, state in initial.items()}
        edited['genre'].update(limit=2, threshold=55, extra='Phonk-xyz,\n lofi, phonk-xyz',
                               metatag_album='')
        edited['grouping']['separator'] = ' / '
        edited['mood'].update(album_fallback=False, mode='fill_empty')
        updates = options.build_category_updates(initial, edited)
        self.assertEqual(updates, {
            'category-genre': {'limit': '2', 'threshold': '0.55', 'metatag_album': ''},
            'searchlist-extra': {'genre': 'Phonk-xyz, lofi'},
            'category-grouping': {'separator': '" / "'},
            'category-mood': {'album_fallback': 'False', 'mode': 'fill_empty'},
        })
        # every edit is a real change, and it does what the editor says
        self.assertEqual(settings.changed_only(updates), updates)
        self.assertIsNone(settings.check_user_config(updates))
        with settings.Overrides(updates):
            self.assertEqual(_category('genre').limit, 2)
            self.assertEqual(_category('genre').threshold, 0.55)
            self.assertIn('phonk-xyz', _category('genre').searchlist)
            self.assertEqual(_category('grouping').separator, ' / ')
            self.assertEqual(_category('mood').mode, 'fill_empty')
            # and the editor shows it again the way it was entered, tidied up
            self.assertEqual(
                options.category_state(_category('genre')),
                dict(edited['genre'], extra='Phonk-xyz, lofi'),
            )

    def test_general_options_include_the_new_switches(self):
        updates = options.build_config_updates(
            lastfm_key='k', ignore_feat_artists=False, soundtrack_is_no_genre=True,
            default_unknown='Unknown', min_score=1, default_mode='replace',
            cache_enabled=True, cache_ttl_days=14, category_states={},
            split_artist_credits=False, lookup_by_mbid=False,
            cache_ttl_days_empty=3, collect_unused=True,
        )
        self.assertEqual(
            {key: updates['global'][key] for key in (
                'split_artist_credits', 'lookup_by_mbid',
                'cache_ttl_days_empty', 'collect_unused')},
            {'split_artist_credits': 'False', 'lookup_by_mbid': 'False',
             'cache_ttl_days_empty': '3', 'collect_unused': 'True'},
        )
        with settings.Overrides(updates):
            self.assertFalse(settings.ENABLE_SPLIT_ARTISTS)
            self.assertFalse(settings.ENABLE_MBID_LOOKUP)
            self.assertEqual(settings.CACHE_TTL_DAYS_EMPTY, 3)
        self.assertTrue(settings.ENABLE_SPLIT_ARTISTS)
        self.assertEqual(settings.CACHE_TTL_DAYS_EMPTY, 1)


class TestEmptyResultsAndCacheDeletion(unittest.TestCase):
    def test_empty_results_are_asked_for_again_sooner(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'cache.db')
            options_ = dict(max_size=10, db_path=db_path, disk_enabled=True,
                            ttl_days=14, empty_ttl_days=1)
            cache = TagCache(**options_)
            cache.set(('missing',), [])
            cache.set(('found',), [('rock', 1)])
            self.assertEqual(cache.get(('missing',)), [])

            two_days_on = time.time() + 2 * 86400
            # a cold start reads the miss from disk while it is still fresh...
            cold = TagCache(**options_)
            self.assertEqual(cold.get(('missing',)), [])
            with mock.patch('lastfmng.cache.time.time', return_value=two_days_on):
                # ...and both forget it once it is due, in memory and on disk
                self.assertIsNone(cold.get(('missing',)))
                self.assertIsNone(cache.get(('missing',)))
                self.assertEqual(cache.get(('found',)), [('rock', 1)])
            self.assertEqual(cache.stats(), (1, 1))

    def test_empty_results_follow_the_normal_ttl_when_no_other_is_set(self):
        cache = TagCache(max_size=10, disk_enabled=False, ttl_days=14, empty_ttl_days=0)
        cache.set(('missing',), [])
        with mock.patch('lastfmng.cache.time.time', return_value=time.time() + 2 * 86400):
            self.assertEqual(cache.get(('missing',)), [])
        with mock.patch('lastfmng.cache.time.time', return_value=time.time() + 20 * 86400):
            self.assertIsNone(cache.get(('missing',)))

    def test_old_empty_rows_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = TagCache(max_size=10, db_path=os.path.join(tmpdir, 'c.db'),
                             disk_enabled=True, ttl_days=0, empty_ttl_days=1)
            with mock.patch('lastfmng.cache.time.time', return_value=time.time() - 3 * 86400):
                cache.set(('missing',), [])
                cache.set(('found',), [('rock', 1)])
            self.assertEqual(cache.prune_expired(), 1)
            self.assertEqual(cache.stats()[1], 1)

    def test_delete_forgets_entries_in_memory_and_on_disk(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, 'cache.db')
            cache = TagCache(max_size=10, db_path=db_path, disk_enabled=True, ttl_days=7)
            for key in (('a',), ('b',), ('c',)):
                cache.set(key, [('rock', 1)])
            cache.delete([('a',), ('b',), ('never-stored',)])
            self.assertEqual(cache.stats(), (1, 1))
            self.assertIsNone(TagCache(max_size=10, db_path=db_path).get(('a',)))
            self.assertEqual(cache.get(('c',)), [('rock', 1)])
            cache.delete([])

    def test_plugin_cache_follows_the_setting(self):
        with settings.Overrides({'global': {'cache_ttl_days_empty': '5'}}):
            plugin._sync_cache_settings()
            self.assertEqual(plugin.TAG_CACHE.empty_ttl_days, 5)
        plugin._sync_cache_settings()
        self.assertEqual(plugin.TAG_CACHE.empty_ttl_days, 1)


class TestUnusedTags(unittest.TestCase):
    def test_collected_tags_can_be_removed_and_ignored(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'unused.db')
            # nothing collected yet: nothing to read, and no file is created
            self.assertEqual(unused.top(path=path), [])
            self.assertEqual(unused.count(path=path), 0)
            unused.remove(['a'], path=path)
            self.assertFalse(os.path.exists(path))

            unused.add([('a', 10), ('b', 5)], path=path)
            unused.add([('a', 2.6), ('', 9)], path=path)     # scores add up
            self.assertEqual(unused.top(path=path), [('a', 13), ('b', 5)])
            self.assertEqual(unused.top(limit=1, path=path), [('a', 13)])
            self.assertEqual(unused.count(path=path), 2)

            unused.remove(['b'], path=path)
            self.assertEqual(unused.top(path=path), [('a', 13)])
            unused.add([('b', 1)], path=path)                # removed tags may return
            self.assertEqual(unused.count(path=path), 2)

            unused.ignore(['a'], path=path)
            unused.add([('a', 4), ('c', 1)], path=path)      # ignored ones do not
            self.assertEqual(unused.top(path=path), [('b', 1), ('c', 1)])
            self.assertEqual(unused.ignored(path=path), ['a'])

            unused.clear(path=path)
            self.assertEqual(unused.top(path=path), [])
            self.assertEqual(unused.ignored(path=path), ['a'])
            unused.clear(path=path, include_ignored=True)
            self.assertEqual(unused.ignored(path=path), [])


if __name__ == '__main__':
    unittest.main()
