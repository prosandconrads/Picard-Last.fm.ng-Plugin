import operator
import re

from .. import settings
from ..vendor.titlecase import titlecase

_FEAT_ARTIST_RE = re.compile(
    r'^(.+?)(?:\s*[\(\[,]\s*|\s+)'
    r'(?:(?:feat|ft)\.|\b(?:feat|ft|featuring)\b\s+)\s*\S.*$',
    re.IGNORECASE,
)


def uniq(iterable):
    """
    Make an iterable unique, preserving the order, returns a list.
    """
    return list(dict.fromkeys(iterable))


def abbreviations(word, **kwargs):
    if word.upper() in settings.ABBREVIATIONS:
        return word.upper()


def join_tags(tuples, limit=None, separator=', ', sort=True, apply_titlecase=True):
    """
    Create a metatag string for a list of tag tuples.
    Tag names are title-cased (override using apply_titlecase).
    Tags are sorted alphabetically (override using sort).
    Tags are joined together using ", " (override using separator).
    If separator is None, tags are not joined, and a list is returned.
    """
    # Deduplicate by normalized tag name before applying limit so duplicates
    # (e.g. from category overflow/prepend) do not consume limit slots.
    seen = set()
    unique_tuples = []
    for tag, score in tuples:
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            unique_tuples.append((tag, score))

    # First limit to only the top ones...
    if limit:
        unique_tuples = unique_tuples[:limit]
    # Then sort alphabetically
    if sort:
        unique_tuples = sorted(unique_tuples, key=operator.itemgetter(0), reverse=False)
    # Fix case or not.
    if apply_titlecase:
        rv = [
            titlecase(tag, callback=abbreviations)
            for (tag, score) in unique_tuples
        ]
    else:
        rv = [tag for (tag, score) in unique_tuples]
    rv = uniq(rv)
    if separator is None:
        return rv
    return separator.join(rv)


def apply_tag_weight(*args):
    """
    Accepts a sequence of (tags, weight) pairs where `tags` is an iterable of
    (name, score) tuples and `weight` is a numeric multiplier.
    Returns a list of (name, weighted_score) tuples, sorted by score descending
    with deterministic alphabetical tie-breaking.
    """
    rv = {}
    for tags, weight in args:
        if weight <= 0:
            continue
        for name, score in tags:
            rv[name] = rv.get(name, 0) + score * weight
    return sorted(rv.items(), key=lambda item: (-item[1], item[0]))


def strip_feat_artist(artist):
    if not artist:
        return artist
    match = _FEAT_ARTIST_RE.match(artist)
    if match:
        return match.group(1).strip()
    return artist
