from contextlib import closing
import os

from picard import log
from picard.const import USER_PLUGIN_DIR

from . import settings
from .helpers.tags import apply_tag_weight


class DebugMixin:
    @staticmethod
    def print_toplist(merged):
        if not merged or merged[0][1] <= 0:
            log.info('None')
            return

        topscore = merged[0][1]
        toplist = [
            f'{n}: {s} ({int(float(s) / float(topscore) * 100.0)}%)'
            for n, s in merged[:10]
        ]
        log.info(', '.join(toplist))

    def print_toptag_stats(self, scope, name, correction=1):
        toptags = self.toptags[name]
        weight = settings.CONFIG[scope]['weight'][name]
        log.info('got %s %s tags', len(toptags), name)
        if toptags:
            log.info('applying weight x%s:', weight)
            merged = apply_tag_weight((toptags, correction))[:10]
            self.print_toplist(merged)


class CollectUnusedMixin:
    def collect_unused(self):
        """
        Collect toptags not matched by any category searchlist.
        Useful for discovering new genres/groupings used on Last.fm.
        """
        log.debug('collecting unused toptags...')
        all_tags = apply_tag_weight(
            (self.toptags['album'], 1),
            (self.toptags['track'], 1),
            (self.toptags['artist'], 1),
            (self.toptags['all_track'], 1),
            (self.toptags['all_artist'], 1)
        )

        searchlists = [
            category.searchlist
            for category in settings.CATEGORIES
            if category.searchlist is not None
        ]
        unknown_toptags = [
            (tag, score)
            for tag, score in all_tags
            if not any(tag in searchlist for searchlist in searchlists)
        ]
        if not unknown_toptags:
            return

        dbfile = os.path.join(USER_PLUGIN_DIR, 'lastfmng.db')
        log.debug('opening database: %s', dbfile)

        try:
            import sqlite3
        except ImportError:
            log.warning('sqlite3 is not available; cannot collect unused toptags')
            return

        try:
            with closing(sqlite3.connect(dbfile)) as conn:
                with conn:
                    conn.execute(
                        'CREATE TABLE IF NOT EXISTS toptags '
                        '(tag TEXT PRIMARY KEY, score INTEGER)'
                    )
                    conn.executemany(
                        'REPLACE INTO toptags (tag, score) '
                        'VALUES (?, coalesce('
                        '(SELECT score FROM toptags WHERE tag = ?), 0) + ?)',
                        [(tag, tag, score) for tag, score in unknown_toptags],
                    )
        except sqlite3.Error as exc:
            log.warning('Failed to write unused toptags to %s: %s', dbfile, exc)
