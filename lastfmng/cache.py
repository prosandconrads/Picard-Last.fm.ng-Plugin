from collections import OrderedDict
from contextlib import closing
import json
import os
import time

from picard import log

try:
    from picard.const import USER_PLUGIN_DIR
except ImportError:
    USER_PLUGIN_DIR = os.path.dirname(__file__)


def default_cache_db_path():
    return os.path.join(USER_PLUGIN_DIR, 'lastfmng_cache.db')


class TagCache:
    """
    Two-tier Last.fm tag cache:
      1. Fast bounded in-memory LRU (`OrderedDict`)
      2. Optional persistent SQLite disk cache with configurable TTL
    """

    def __init__(
        self,
        max_size=10000,
        db_path=None,
        disk_enabled=True,
        ttl_days=14,
    ):
        self.max_size = max_size
        self.db_path = db_path
        self.disk_enabled = disk_enabled
        self.ttl_days = ttl_days
        self.memory = OrderedDict()
        self._initialized_db = None
        self._pruned = False

    def configure(self, disk_enabled=None, ttl_days=None, db_path=None):
        if disk_enabled is not None:
            self.disk_enabled = bool(disk_enabled)
        if ttl_days is not None:
            self.ttl_days = max(0, float(ttl_days))
        if db_path is not None:
            self.db_path = db_path
            self._initialized_db = None

    def _get_db_path(self):
        return self.db_path or default_cache_db_path()

    def _ttl_seconds(self):
        return self.ttl_days * 86400.0 if self.ttl_days > 0 else 0.0

    @staticmethod
    def _serialize_key(key):
        return json.dumps(key, ensure_ascii=False, separators=(',', ':'))

    def _ensure_table(self, conn, db_path):
        if self._initialized_db == db_path:
            return
        conn.execute(
            'CREATE TABLE IF NOT EXISTS tag_cache ('
            'cache_key TEXT PRIMARY KEY, '
            'tags_json TEXT NOT NULL, '
            'updated_at REAL NOT NULL)'
        )
        self._initialized_db = db_path

    def _memory_set(self, key, value):
        self.memory[key] = value
        self.memory.move_to_end(key)
        while len(self.memory) > self.max_size:
            self.memory.popitem(last=False)

    def get(self, key):
        if key in self.memory:
            self.memory.move_to_end(key)
            return self.memory[key]

        if not self.disk_enabled:
            return None

        try:
            import sqlite3
        except ImportError:
            return None

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return None

        serialized = self._serialize_key(key)
        ttl_secs = self._ttl_seconds()
        now = time.time()

        try:
            with closing(sqlite3.connect(db_path)) as conn:
                self._ensure_table(conn, db_path)
                row = conn.execute(
                    'SELECT tags_json, updated_at FROM tag_cache WHERE cache_key = ?',
                    (serialized,),
                ).fetchone()
                if row is None:
                    return None
                tags_json, updated_at = row
                if ttl_secs > 0 and (now - updated_at) > ttl_secs:
                    with conn:
                        conn.execute(
                            'DELETE FROM tag_cache WHERE cache_key = ?',
                            (serialized,),
                        )
                    return None
                raw_tags = json.loads(tags_json)
                tags = [(str(name), int(score)) for name, score in raw_tags]
                self._memory_set(key, tags)
                return tags
        except (sqlite3.Error, ValueError, TypeError) as exc:
            log.warning('Failed to read tag cache %s: %s', db_path, exc)
            return None

    def set(self, key, value):
        tags = [(str(name), int(score)) for name, score in value]
        self._memory_set(key, tags)

        if not self.disk_enabled:
            return

        try:
            import sqlite3
        except ImportError:
            return

        db_path = self._get_db_path()
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        if not self._pruned:
            # Expired rows are otherwise only removed when the same key is
            # looked up again, so the file would grow without bound.
            self._pruned = True
            self.prune_expired()

        serialized = self._serialize_key(key)
        payload = json.dumps(tags, ensure_ascii=False, separators=(',', ':'))

        try:
            with closing(sqlite3.connect(db_path)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    conn.execute(
                        'REPLACE INTO tag_cache (cache_key, tags_json, updated_at) '
                        'VALUES (?, ?, ?)',
                        (serialized, payload, time.time()),
                    )
        except sqlite3.Error as exc:
            log.warning('Failed to write tag cache %s: %s', db_path, exc)

    def prune_expired(self):
        """Remove expired entries from the disk cache. Returns rows deleted."""
        ttl_secs = self._ttl_seconds()
        if not self.disk_enabled or ttl_secs <= 0:
            return 0

        try:
            import sqlite3
        except ImportError:
            return 0

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return 0

        cutoff = time.time() - ttl_secs
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    cursor = conn.execute(
                        'DELETE FROM tag_cache WHERE updated_at < ?',
                        (cutoff,),
                    )
                    return cursor.rowcount
        except sqlite3.Error as exc:
            log.warning('Failed to prune tag cache %s: %s', db_path, exc)
            return 0

    def clear(self, clear_disk=True):
        """Clear memory cache and optionally the SQLite disk cache."""
        self.memory.clear()
        if not clear_disk:
            return

        try:
            import sqlite3
        except ImportError:
            return

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return

        try:
            with closing(sqlite3.connect(db_path)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    conn.execute('DELETE FROM tag_cache')
        except sqlite3.Error as exc:
            log.warning('Failed to clear tag cache %s: %s', db_path, exc)

    def stats(self):
        """Return ``(memory_count, disk_count)``."""
        mem_count = len(self.memory)
        disk_count = 0
        if self.disk_enabled:
            try:
                import sqlite3
                db_path = self._get_db_path()
                if os.path.exists(db_path):
                    with closing(sqlite3.connect(db_path)) as conn:
                        self._ensure_table(conn, db_path)
                        row = conn.execute(
                            'SELECT COUNT(*) FROM tag_cache'
                        ).fetchone()
                        if row:
                            disk_count = int(row[0])
            except Exception:
                pass
        return mem_count, disk_count
