"""Bounded session history. Never retain Picard objects or raw API replies."""
from collections import deque
from datetime import datetime


HISTORY = deque(maxlen=2000)


def _close_call(entry):
    """Flag a close decision at the category limit, not a probability."""
    if entry.get('override') or entry.get('from_album') or entry.get('preserved'):
        return False
    chosen = entry['used']
    if not chosen or not entry['overflow']:
        return False
    cutoff = chosen[-1][1]
    included = {tag for tag, _ in chosen}
    return cutoff > 0 and any(
        tag not in included and score >= cutoff * 0.9
        for tag, score in entry['overflow']
    )


def record(metadata, report):
    album = report['scope'] == 'album'
    artist = metadata.get('albumartist' if album else 'artist') or metadata.get('artist') or ''
    title = metadata.get('album' if album else 'title') or ''
    missing, close, changed, inherited = [], [], [], []
    for entry in report['categories']:
        if not entry['enabled'] or not entry['metatag'] or entry.get('skipped'):
            continue
        name = entry['name']
        if not entry['final'] or entry['final'] == [entry['category'].default_unknown]:
            missing.append(name)
        if _close_call(entry):
            close.append(name)
        if entry.get('from_album'):
            inherited.append(name)
        if entry['before'] != entry['final']:
            changed.append(entry['metatag'])
    row = {
        'time': datetime.now().strftime('%H:%M:%S'), 'scope': report['scope'],
        'artist': artist, 'title': title, 'album': metadata.get('album') or '',
        'errors': ', '.join(report['errors']), 'missing': ', '.join(missing),
        'close': ', '.join(close), 'changed': ', '.join(changed),
        'fallback': ', '.join(inherited), 'sources': ', '.join(report.get('origins', [])),
    }
    HISTORY.appendleft(row)
    return row
