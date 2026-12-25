"""
Storage for Last.fm tags that matched none of the configured categories.

The tags are collected while tagging (``collect_unused = True``) and shown in
the plugin's options, where they can be added to a category or ignored.
"""
from contextlib import closing
import os

from picard import log

try:
    from picard.const import USER_PLUGIN_DIR
except ImportError:
    USER_PLUGIN_DIR = os.path.dirname(__file__)


def db_path():
    return os.path.join(USER_PLUGIN_DIR, 'lastfmng.db')


def _connect(path=None, create=False):
    """Return an open connection, or None if there is nothing to open."""
    try:
        import sqlite3
    except ImportError:
        log.warning('sqlite3 is not available; cannot store unused toptags')
        return None

    path = path or db_path()
    if not create and not os.path.exists(path):
        return None
    if create:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    conn = sqlite3.connect(path)
    conn.execute(
        'CREATE TABLE IF NOT EXISTS toptags (tag TEXT PRIMARY KEY, score INTEGER)'
    )
    conn.execute('CREATE TABLE IF NOT EXISTS ignored (tag TEXT PRIMARY KEY)')
    return conn


def _run(action, path=None, create=False, default=None):
    """Run ``action(conn)`` in a transaction, logging database problems."""
    try:
        conn = _connect(path, create=create)
        if conn is None:
            return default
        with closing(conn):
            with conn:
                return action(conn)
    except Exception as exc:  # sqlite3.Error, OSError
        log.warning('Problem with unused toptags database %s: %s', path or db_path(), exc)
        return default


def add(tag_scores, path=None):
    """Add ``(tag, score)`` pairs, summing the score of tags already stored."""
    rows = [(tag, int(round(score))) for tag, score in tag_scores if tag]
    if not rows:
        return

    def action(conn):
        ignored = {row[0] for row in conn.execute('SELECT tag FROM ignored')}
        conn.executemany(
            'REPLACE INTO toptags (tag, score) '
            'VALUES (?, coalesce((SELECT score FROM toptags WHERE tag = ?), 0) + ?)',
            [(tag, tag, score) for tag, score in rows if tag not in ignored],
        )

    _run(action, path, create=True)


def top(limit=200, path=None):
    """Return the ``limit`` highest scoring ``(tag, score)`` pairs."""
    def action(conn):
        return conn.execute(
            'SELECT tag, score FROM toptags ORDER BY score DESC, tag LIMIT ?',
            (int(limit),),
        ).fetchall()

    return _run(action, path, default=[]) or []


def count(path=None):
    def action(conn):
        return conn.execute('SELECT COUNT(*) FROM toptags').fetchone()[0]

    return _run(action, path, default=0) or 0


def remove(tags, path=None):
    """Forget the given tags; they are collected again when they reappear."""
    tags = [(tag,) for tag in tags]
    if not tags:
        return

    def action(conn):
        conn.executemany('DELETE FROM toptags WHERE tag = ?', tags)

    _run(action, path)


def ignore(tags, path=None):
    """Forget the given tags and never collect them again."""
    tags = [(tag,) for tag in tags]
    if not tags:
        return

    def action(conn):
        conn.executemany('REPLACE INTO ignored (tag) VALUES (?)', tags)
        conn.executemany('DELETE FROM toptags WHERE tag = ?', tags)

    _run(action, path, create=True)


def ignored(path=None):
    def action(conn):
        return [row[0] for row in conn.execute('SELECT tag FROM ignored ORDER BY tag')]

    return _run(action, path, default=[]) or []


def clear(path=None, include_ignored=False):
    """Empty the list of collected tags (and optionally the ignore list)."""
    def action(conn):
        conn.execute('DELETE FROM toptags')
        if include_ignored:
            conn.execute('DELETE FROM ignored')

    _run(action, path)
