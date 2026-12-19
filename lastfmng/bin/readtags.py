#!/usr/bin/env python3
import argparse
from contextlib import closing
import os
import sqlite3
import sys


def default_db_path():
    if sys.platform == 'win32':
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
        return os.path.join(base, 'MusicBrainz', 'Picard', 'plugins', 'lastfmng.db')
    return os.path.expanduser('~/.config/MusicBrainz/Picard/plugins/lastfmng.db')


def read_top_tags(db_path, count=10):
    with closing(sqlite3.connect(db_path)) as conn:
        cursor = conn.execute(
            'SELECT tag, score FROM toptags ORDER BY score DESC LIMIT ?',
            (count,),
        )
        return cursor.fetchall()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Display top unused Last.fm tags collected by Last.fm.ng.'
    )
    parser.add_argument(
        'count',
        nargs='?',
        type=int,
        default=10,
        help='Maximum number of tags to print (default: 10)',
    )
    parser.add_argument(
        '--db',
        default=default_db_path(),
        help='Path to lastfmng.db SQLite database',
    )
    args = parser.parse_args(argv)

    if args.count < 0:
        parser.error('count must be non-negative')

    try:
        rows = read_top_tags(args.db, args.count)
    except sqlite3.Error as exc:
        print(f'database error: {exc}', file=sys.stderr)
        return 1

    for tag, score in rows:
        print(f'{tag} ({score})')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
