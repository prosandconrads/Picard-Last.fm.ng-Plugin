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

    Empty results ("Last.fm has no tags for this") can expire sooner than
    the rest: new releases gain tags over time, and a miss that is kept for
    weeks would hide them.
    """

    def __init__(
        self,
        max_size=10000,
        db_path=None,
        disk_enabled=True,
        ttl_days=14,
        empty_ttl_days=0,
        stale_days=0,
    ):
        self.max_size = max_size
        self.db_path = db_path
        self.disk_enabled = disk_enabled
        self.ttl_days = ttl_days
        self.empty_ttl_days = empty_ttl_days
        # Optional grace period for positive results during an outage. Entries
        # in this period can only be read through lookup(), never get().
        self.stale_days = max(0, stale_days)
        self.memory = OrderedDict()
        self._stored_at = {}
        self._initialized_db = None
        self._pruned = False

    def configure(self, disk_enabled=None, ttl_days=None, db_path=None,
                  empty_ttl_days=None):
        if disk_enabled is not None:
            self.disk_enabled = bool(disk_enabled)
        if ttl_days is not None:
            self.ttl_days = max(0, float(ttl_days))
        if empty_ttl_days is not None:
            self.empty_ttl_days = max(0, float(empty_ttl_days))
        if db_path is not None and db_path != self.db_path:
            self.clear(clear_disk=False)
            self.db_path = db_path
            self._initialized_db = None
            self._pruned = False

    def _get_db_path(self):
        return self.db_path or default_cache_db_path()

    def _ttl_seconds(self):
        return self.ttl_days * 86400.0 if self.ttl_days > 0 else 0.0

    def _empty_ttl_seconds(self):
        """Lifetime of an empty result; never longer than a regular entry."""
        ttl = self._ttl_seconds()
        if self.empty_ttl_days > 0:
            empty_ttl = self.empty_ttl_days * 86400.0
            return min(ttl, empty_ttl) if ttl > 0 else empty_ttl
        return ttl

    def _expiry(self, is_empty, stored_at, now):
        """Return (expired, usable_as_fallback). Never reuse expired misses."""
        ttl = self._empty_ttl_seconds() if is_empty else self._ttl_seconds()
        expired = ttl > 0 and now - stored_at > ttl
        usable = expired and not is_empty and now - stored_at <= ttl + self.stale_days * 86400
        return expired, usable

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

    def _memory_set(self, key, value, stored_at=None):
        self.memory[key] = value
        self.memory.move_to_end(key)
        self._stored_at[key] = time.time() if stored_at is None else stored_at
        while len(self.memory) > self.max_size:
            evicted, _ = self.memory.popitem(last=False)
            self._stored_at.pop(evicted, None)

    def _memory_delete(self, key):
        self.memory.pop(key, None)
        self._stored_at.pop(key, None)

    def get(self, key):
        value, stale = self.lookup(key)
        return None if stale else value

    def lookup(self, key):
        """Return (tags or None, stale). Reading never extends the lifetime."""
        now = time.time()
        if key in self.memory:
            value = self.memory[key]
            stored_at = self._stored_at.setdefault(key, now)
            expired, stale = self._expiry(not value, stored_at, now)
            if not expired or stale:
                self.memory.move_to_end(key)
                return value, stale
            self._memory_delete(key)

        if not self.disk_enabled:
            return None, False

        try:
            import sqlite3
        except ImportError:
            return None, False

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return None, False

        serialized = self._serialize_key(key)

        try:
            with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
                self._ensure_table(conn, db_path)
                row = conn.execute(
                    'SELECT tags_json, updated_at FROM tag_cache WHERE cache_key = ?',
                    (serialized,),
                ).fetchone()
                if row is None:
                    return None, False
                tags_json, updated_at = row
                raw_tags = json.loads(tags_json)
                expired, stale = self._expiry(not raw_tags, updated_at, now)
                if expired and not stale:
                    with conn:
                        conn.execute(
                            'DELETE FROM tag_cache WHERE cache_key = ?',
                            (serialized,),
                        )
                    return None, False
                tags = [(str(name), int(score)) for name, score in raw_tags]
                self._memory_set(key, tags, stored_at=updated_at)
                return tags, stale
        except (sqlite3.Error, ValueError, TypeError, OverflowError) as exc:
            log.warning('Failed to read tag cache %s: %s', db_path, exc)
            return None, False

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
            try:
                os.makedirs(parent, exist_ok=True)
            except OSError as exc:
                log.warning('Failed to create tag cache directory %s: %s', parent, exc)
                return

        if not self._pruned:
            # Expired rows are otherwise only removed when the same key is
            # looked up again, so the file would grow without bound.
            self._pruned = True
            self.prune_expired()

        serialized = self._serialize_key(key)
        payload = json.dumps(tags, ensure_ascii=False, separators=(',', ':'))

        try:
            with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    conn.execute(
                        'REPLACE INTO tag_cache (cache_key, tags_json, updated_at) '
                        'VALUES (?, ?, ?)',
                        (serialized, payload, time.time()),
                    )
        except sqlite3.Error as exc:
            log.warning('Failed to write tag cache %s: %s', db_path, exc)

    def delete(self, keys):
        """Forget the given keys, in memory and on disk."""
        keys = list(keys)
        for key in keys:
            self._memory_delete(key)
        if not keys or not self.disk_enabled:
            return

        try:
            import sqlite3
        except ImportError:
            return

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return

        try:
            with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    conn.executemany(
                        'DELETE FROM tag_cache WHERE cache_key = ?',
                        [(self._serialize_key(key),) for key in keys],
                    )
        except sqlite3.Error as exc:
            log.warning('Failed to delete from tag cache %s: %s', db_path, exc)

    def prune_expired(self):
        """Remove expired entries from the disk cache. Returns rows deleted."""
        ttl_secs = self._ttl_seconds()
        empty_ttl_secs = self._empty_ttl_seconds()
        if not self.disk_enabled or (ttl_secs <= 0 and empty_ttl_secs <= 0):
            return 0

        try:
            import sqlite3
        except ImportError:
            return 0

        db_path = self._get_db_path()
        if not os.path.exists(db_path):
            return 0

        now = time.time()
        try:
            with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
                with conn:
                    self._ensure_table(conn, db_path)
                    deleted = 0
                    if ttl_secs > 0:
                        deleted += conn.execute(
                            'DELETE FROM tag_cache WHERE updated_at < ?',
                            (now - ttl_secs - self.stale_days * 86400,),
                        ).rowcount
                    if empty_ttl_secs > 0:
                        deleted += conn.execute(
                            "DELETE FROM tag_cache "
                            "WHERE tags_json = '[]' AND updated_at < ?",
                            (now - empty_ttl_secs,),
                        ).rowcount
                    return deleted
        except sqlite3.Error as exc:
            log.warning('Failed to prune tag cache %s: %s', db_path, exc)
            return 0

    def clear(self, clear_disk=True):
        """Clear memory cache and optionally the SQLite disk cache."""
        self.memory.clear()
        self._stored_at.clear()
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
            with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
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
                    with closing(sqlite3.connect(db_path, timeout=0.05)) as conn:
                        self._ensure_table(conn, db_path)
                        row = conn.execute(
                            'SELECT COUNT(*) FROM tag_cache'
                        ).fetchone()
                        if row:
                            disk_count = int(row[0])
            except Exception:
                pass
        return mem_count, disk_count
