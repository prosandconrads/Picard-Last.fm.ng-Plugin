"""Explicit category values keyed by artist, or album artist and title."""
import json
import unicodedata


def _key(text):
    return ' '.join(unicodedata.normalize('NFC', text or '').casefold().split())


def parse_rules(value):
    """Validate both the Advanced editor's JSON and entries from the rule editor."""
    if isinstance(value, str):
        try:
            value = json.loads(value.strip() or '[]')
        except ValueError as exc:
            raise ValueError(f'Invalid JSON in [overrides] rules ({exc})') from exc
    if not isinstance(value, list):
        raise ValueError('Override rules must be a list.')
    result = []
    seen = set()
    for number, row in enumerate(value, 1):
        if not isinstance(row, dict) or set(row) - {'artist', 'album', 'category', 'tags'}:
            raise ValueError(f'Invalid fields in override {number}.')
        fields = [row.get(k, '') for k in ('artist', 'album', 'category')]
        if not all(isinstance(s, str) for s in fields):
            raise ValueError(f'Invalid artist, album or category in override {number}.')
        artist, album, category = (s.strip() for s in fields)
        tags = row.get('tags')
        if not artist or not category or not isinstance(tags, list) or not tags or not all(
            isinstance(tag, str) and tag.strip() for tag in tags
        ):
            raise ValueError(f'Override {number} needs an artist, a category and at least one tag.')
        key = (_key(artist), _key(album), _key(category))
        if key in seen:
            raise ValueError(f'Duplicate {category} override for {artist} {album}'.strip())
        seen.add(key)
        result.append(dict(artist=artist, album=album, category=category,
                           tags=[tag.strip() for tag in tags]))
    return result


def matching_rules(rules, scope, metadata):
    """An exact release rule takes priority over an artist rule, per category."""
    if not rules:
        return {}
    artist = _key(metadata.get('artist'))
    album_artist = _key(metadata.get('albumartist')) or artist
    album = _key(metadata.get('album'))
    subject = album_artist if scope == 'album' else artist or album_artist
    matched = {}
    for rule in rules:
        who, title = _key(rule['artist']), _key(rule['album'])
        if title:
            if title == album and who == album_artist:
                matched[rule['category']] = rule['tags']
        elif who == subject:
            matched.setdefault(rule['category'], rule['tags'])
    return matched
