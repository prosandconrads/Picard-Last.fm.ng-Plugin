"""Offline, failure and cache scenarios with Picard's event loop simulated."""
import logging
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import test_plugin as stubs
else:
    import test_plugin as stubs

from lastfmng import plugin, settings
from lastfmng.cache import TagCache


ARTIST = {'method': 'artist.gettoptags', 'artist': 'Example'}
BY_ID = {'method': 'artist.gettoptags', 'mbid': 'test-mbid'}
TAGS = [('rock', 90)]


class TestCacheAge(unittest.TestCase):
    def test_positive_entries_expire_in_memory_and_keep_their_original_age_on_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'tags.db')
            cache = TagCache(db_path=path, ttl_days=1, stale_days=2, empty_ttl_days=1)
            cache.set('artist', TAGS)
            cache.set('missing', [])
            now = time.time()
            with patch('time.time', return_value=now + 2 * 86400):
                self.assertIsNone(cache.get('artist'))
                self.assertEqual(cache.lookup('artist'), (TAGS, True))
                self.assertEqual(cache.lookup('missing'), (None, False))
                cold = TagCache(db_path=path, ttl_days=1, stale_days=2)
                self.assertEqual(cold.lookup('artist'), (TAGS, True))
                self.assertEqual(cold.prune_expired(), 0)
            with patch('time.time', return_value=now + 4 * 86400):
                self.assertEqual(cold.lookup('artist'), (None, False))
                self.assertEqual(cold.stats(), (0, 0))


class TestLookups(unittest.TestCase):
    def setUp(self):
        self.cache = TagCache(disk_enabled=False, ttl_days=1, stale_days=30)
        self.ws = stubs._FakeWebService()
        self.results = []
        self.timer = stubs.QtCore.QTimer
        self.timer.clear()
        self.addCleanup(self.timer.clear)
        for change in (
            patch.object(plugin, 'TAG_CACHE', self.cache),
            patch.object(plugin, 'PENDING', {}),
            patch.object(plugin, '_COOLDOWNS', {}),
            patch.object(plugin, 'FORCE_NETWORK', set()),
            patch.dict(plugin._DIAGNOSTICS, {}),
            patch.object(settings, 'OFFLINE', False, create=True),
        ):
            change.start()
            self.addCleanup(change.stop)
        plugin.reset_diagnostics()

    def deliver(self, data, error=0, index=-1):
        self.ws.calls[index][1]['handler'](data, None, error)

    def lookup(self, *queries, force=False):
        plugin.lookup_toptags(self.ws, queries, self.results.append, force_network=force)

    def test_offline_finds_cached_alternative_and_never_connects(self):
        self.cache.set(plugin.make_cache_key(ARTIST), TAGS)
        settings.OFFLINE = True
        self.lookup(BY_ID, ARTIST, force=True)
        self.lookup(BY_ID)
        self.timer.flush()
        self.assertFalse(self.ws.calls)
        self.assertEqual(self.results[0].source, 'offline')
        self.assertTrue(self.results[0].error)
        self.assertEqual(self.results[1], TAGS)
        self.assertEqual(self.results[1].source, 'cache')

    def test_retry_shared_and_stale_never_promoted_to_fresh(self):
        key = plugin.make_cache_key(ARTIST)
        with patch('time.time', return_value=time.time() - 2 * 86400):
            self.cache.set(key, TAGS)
        self.lookup(ARTIST)
        self.lookup(ARTIST)
        self.deliver(None, 504)
        self.timer.flush()
        self.assertEqual(len(self.ws.calls), 2)
        self.assertFalse(self.results)
        self.deliver({'error': 11})
        self.timer.flush()
        self.assertEqual(self.results, [TAGS, TAGS])
        self.assertEqual(self.results[0].source, 'stale')
        self.assertTrue(self.results[0].error)
        self.assertIsNone(self.cache.get(key))
        self.assertFalse(plugin.PENDING)
        self.assertEqual(plugin.diagnostics_stats(reset=True)['retries'], 1)
        self.assertEqual(plugin.diagnostics_stats()['network'], 0)
        settings.OFFLINE = True
        self.lookup(ARTIST)
        self.timer.flush()
        self.assertEqual(self.results[-1].source, 'stale')
        self.assertEqual(len(self.ws.calls), 2)

    def test_cache_only_checks_alternatives_and_skips_without_error(self):
        self.cache.set(plugin.make_cache_key(ARTIST), TAGS)
        for candidates in ([BY_ID], [BY_ID, ARTIST]):
            plugin.lookup_toptags(self.ws, candidates, self.results.append, cache_only=True)
            self.timer.flush()
        self.assertEqual(self.results, [[], TAGS])
        self.assertEqual([result.source for result in self.results], ['skipped', 'cache'])
        self.assertTrue(all(result.error is None for result in self.results))
        self.assertFalse(self.ws.calls)
        self.assertFalse(plugin.PENDING)

    def test_rate_limit_stops_queued_queries_and_retries(self):
        with patch.object(plugin, 'MAX_CONCURRENT_REQUESTS', 2):
            self.lookup(ARTIST)
            self.lookup(BY_ID, ARTIST)
            self.lookup(dict(ARTIST, artist='Another'))
            self.assertEqual(len(self.ws.calls), 2)
            self.deliver(None, 504, 0)
            self.deliver({'error': 29}, index=1)
            self.lookup(dict(ARTIST, artist='Fourth'))
            self.timer.flush()
        self.assertEqual(len(self.ws.calls), 2)
        self.assertEqual(len(self.results), 4)
        self.assertTrue(all(result.error for result in self.results))
        self.assertGreater(plugin.diagnostics_stats()['cooldown_seconds'], 0)
        self.assertFalse(plugin.PENDING)
        with patch('time.monotonic', return_value=time.monotonic() + 31):
            self.lookup(ARTIST)
            self.assertEqual(len(self.ws.calls), 3)
            self.deliver(stubs.NO_TAGS)
        self.assertIsNone(self.results[-1].error)

    def test_error_message_and_network_log_do_not_expose_credentials(self):
        private = 'private-test-key'
        with patch.object(plugin.log, 'warning') as warning:
            self.lookup(dict(BY_ID, api_key=private), dict(ARTIST, api_key=private))
            reply = Mock()
            reply.url.return_value = 'https://example.invalid/?api_key=' + private
            self.ws.calls[-1][1]['handler']({'error': 10, 'message': private}, reply, 0)
            self.timer.flush()
            self.assertNotIn(private, str(warning.call_args_list))
            self.assertNotIn(private, str(plugin.diagnostics_stats()))
            self.assertNotIn(private, self.results[0].error)
        self.assertEqual(len(self.ws.calls), 1)
        self.assertFalse(self.cache.memory)

    def test_network_retry_stops_when_offline_is_enabled(self):
        self.lookup(BY_ID, ARTIST)
        self.deliver(None, 504)
        settings.OFFLINE = True
        self.timer.flush()
        self.assertEqual(len(self.ws.calls), 1)
        self.assertEqual(self.results[0].source, 'offline')
        self.assertFalse(plugin.PENDING)

    def test_picard_network_logger_masks_query_keys_only_during_lookups(self):
        logger = logging.Logger('picard-test')
        url = 'https://example.invalid/?method=track.gettoptags&api_key=private-key&format=json'
        with patch.object(plugin.log, 'main_logger', logger, create=True):
            self.lookup(ARTIST)
            self.lookup(BY_ID)
            with self.assertLogs(logger, 'WARNING') as captured:
                self.deliver(stubs.NO_TAGS)
                logger.warning('Network failure for %s', url)
                logger.warning('Other message: %s', 'example')
            self.deliver(stubs.NO_TAGS, index=0)
            self.assertNotIn('private-key', str(captured.output))
            self.assertIn('api_key=[redacted]&format=json', captured.output[0])
            self.assertIn('Other message: example', captured.output[1])
            self.assertFalse(logger.filters)

    def test_missing_id_tries_name_but_preserves_endpoint_and_cache_isolation(self):
        self.lookup(BY_ID, ARTIST)
        original_url = self.ws.calls[-1][1]['url']
        with patch.object(settings, 'LASTFM_HOST', 'other.invalid'):
            self.deliver(b'{"error":6}', 400)
            self.assertEqual(self.ws.calls[-1][1]['url'], original_url)
            self.deliver(stubs._toptags(*TAGS))
            self.lookup(ARTIST)
            self.assertEqual(len(self.ws.calls), 3)
            self.deliver(stubs.NO_TAGS)
        self.lookup(ARTIST)
        self.timer.flush()
        self.assertEqual(self.results, [TAGS, [], TAGS])

    def test_force_network_skips_both_caches_and_deduplicates(self):
        self.cache.set(plugin.make_cache_key(ARTIST), TAGS)
        self.lookup(ARTIST, force=True)
        self.lookup(ARTIST, force=True)
        self.assertEqual(len(self.ws.calls), 1)
        self.assertEqual(self.ws.calls[0][1]['cacheloadcontrol'], plugin.ALWAYS_NETWORK)
        self.deliver(stubs.NO_TAGS)
        self.assertEqual(self.results, [[], []])
        self.assertIsNone(self.results[0].error)
        self.assertEqual(self.cache.get(plugin.make_cache_key(ARTIST)), [])

    def test_test_key_always_checks_supplied_key_and_respects_offline_mode(self):
        callback = Mock()
        plugin.test_api_key('unsaved-key', callback, self.ws)
        self.assertEqual(self.ws.calls[-1][1]['queryargs']['api_key'], 'unsaved-key')
        self.assertEqual(self.ws.calls[-1][1]['cacheloadcontrol'], plugin.ALWAYS_NETWORK)
        self.deliver(stubs._toptags(*TAGS))
        self.assertTrue(callback.call_args[0][0])
        self.assertFalse(self.cache.memory)
        settings.OFFLINE = True
        plugin.test_api_key('unsaved-key', callback, self.ws)
        self.timer.flush()
        self.assertFalse(callback.call_args[0][0])
        self.assertEqual(len(self.ws.calls), 1)
