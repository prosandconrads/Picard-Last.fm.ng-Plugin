"""
Helpers for turning MusicBrainz artist credits into Last.fm lookups.
"""
import re

from .tags import strip_feat_artist, uniq

# MusicBrainz prefers typographic punctuation, Last.fm stores what scrobblers
# send, which is almost always the plain ASCII form. Artist names are matched
# loosely by Last.fm, album and track titles are not: "Sweet Child o’ Mine"
# has no tags, "Sweet Child o' Mine" does.
_PUNCTUATION = str.maketrans({
    '\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'",
    '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201f': '"', '\u2033': '"',
    '\u2010': '-', '\u2011': '-', '\u2012': '-', '\u2013': '-', '\u2014': '-',
    '\u2212': '-',
    '\u2026': '...',
    '\u00a0': ' ', '\u2009': ' ', '\u202f': ' ',
})

# join phrases that introduce a featured artist: " feat. ", " ft ", "featuring"
_FEAT_JOIN_RE = re.compile(r'\b(?:feat|ft|featuring)\b', re.IGNORECASE)


def plain_punctuation(text):
    """Replace typographic quotes, dashes and ellipses with their ASCII form."""
    if not text:
        return text
    return text.translate(_PUNCTUATION)


def _values(metadata, key):
    if hasattr(metadata, 'getall'):
        return [value for value in metadata.getall(key) if value]
    value = metadata.get(key)
    if not value:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _featured_flags(display, names):
    """
    Tell which of the credited ``names`` are featured artists.

    Picard builds the display string by joining the credited names with the
    join phrases from MusicBrainz, so walking along it recovers the phrases.
    """
    flags = []
    position = 0
    featured = False
    for name in names:
        index = display.find(name, position)
        if index < 0:
            # names and display string do not line up (for example when Picard
            # standardises only the multi-value artist names): nobody is
            # known to be featured
            return [False] * len(names)
        if _FEAT_JOIN_RE.search(display[position:index]):
            featured = True
        flags.append(featured)
        position = index + len(name)
    return flags


def credited_artists(metadata, album=False):
    """
    Return the artists credited on a track (or, with ``album``, on a release)
    as a list of ``(name, mbid, is_featured)`` tuples.

    ``mbid`` is an empty string when it is not known. The list is empty when
    the metadata carries no individual artist credits.
    """
    if album:
        display = metadata['albumartist']
        names = _values(metadata, '~albumartists')
        ids = _values(metadata, 'musicbrainz_albumartistid')
    else:
        display = metadata['artist']
        names = _values(metadata, 'artists')
        ids = _values(metadata, 'musicbrainz_artistid')

    if not names:
        return []
    if len(ids) != len(names):
        ids = [''] * len(names)
    flags = _featured_flags(display or '', names)
    return list(zip(names, ids, flags))


def lookup_artists(metadata, album=False, split=True, ignore_featured=False):
    """
    Return the artists to ask Last.fm about, as ``(name, mbid)`` tuples.

    With ``split`` every credited artist is returned on their own, so a joint
    credit such as "Tim Roth and Amanda Plummer" becomes two lookups instead
    of one for a name Last.fm does not know. Without it (or when there are no
    individual credits) the display name is used as a whole.

    ``ignore_featured`` leaves out the artists behind a "feat." join phrase.
    """
    display = metadata['albumartist'] if album else metadata['artist']
    credits = credited_artists(metadata, album=album)

    if split and credits:
        chosen = [credit for credit in credits if not (ignore_featured and credit[2])]
        if not chosen:
            chosen = credits[:1]
        seen = set()
        result = []
        for name, mbid, _featured in chosen:
            key = name.strip().lower()
            if key and key not in seen:
                seen.add(key)
                result.append((name, mbid))
        if result:
            return result

    if not display:
        return []
    name = strip_feat_artist(display) if ignore_featured else display
    # the MusicBrainz ID only identifies the display name if it is the name
    # of the one credited artist
    mbid = ''
    if len(credits) == 1 and credits[0][0] == name:
        mbid = credits[0][1]
    return [(name, mbid)]


def name_candidates(*names):
    """Unique, non-empty names with plain punctuation, in the order given."""
    return uniq(
        plain_punctuation(name).strip()
        for name in names
        if name and name.strip()
    )
