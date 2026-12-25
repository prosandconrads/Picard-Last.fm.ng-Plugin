from picard import log

from . import settings, unused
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
        Useful for discovering new genres/groupings used on Last.fm; the
        options page lists them and can add them to a category.
        """
        log.debug('collecting unused toptags...')
        all_tags = apply_tag_weight(
            (self.toptags['album'], 1),
            (self.toptags['track'], 1),
            (self.toptags['artist'], 1),
            (self.toptags['all_track'], 1),
            (self.toptags['all_artist'], 1)
        )
        unknown_toptags = settings.unmatched_tags(all_tags)
        if unknown_toptags:
            unused.add(unknown_toptags)
