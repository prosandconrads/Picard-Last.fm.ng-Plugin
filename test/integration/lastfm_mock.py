"""
A stand-in for the Last.fm web service, for testing the plugin inside Picard
without depending on the real service.

It answers ``*.gettoptags`` requests from ``fixtures/lastfm.json``. In record
mode it forwards every request to the real Last.fm API and stores the answer,
which is how the fixtures are (re)created::

    python test/integration/run_picard3.py <picard-source> --record

The query string is decoded the way Last.fm was observed to decode it, which
differs by method: ``artist.gettoptags`` decodes its values twice (a literal
plus sign only arrives intact as ``%252B``), ``album.gettoptags`` and
``track.gettoptags`` decode them once (``%2B``). In both cases a bare ``+``
is a space. A plugin change that breaks the encoding makes the request miss
its fixture, and the tags it should have found are missing from the result.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
from urllib.error import HTTPError
from urllib.parse import unquote, unquote_plus
from urllib.request import urlopen

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'lastfm.json')
LASTFM_API = 'https://ws.audioscrobbler.com/2.0/'
KEY_PARAMS = ('method', 'mbid', 'artist', 'album', 'track')


DOUBLE_DECODED_METHODS = {'artist.gettoptags'}


def decode_query(query):
    """Decode a raw query string like Last.fm does. Returns a dict."""
    pairs = [pair.partition('=') for pair in query.split('&') if pair]
    method = next((value for name, _, value in pairs if name == 'method'), '')
    params = {}
    for name, _, value in pairs:
        if method in DOUBLE_DECODED_METHODS:
            value = unquote(value)
        params[unquote(name)] = unquote_plus(value)
    return params


def fixture_key(params):
    return ' | '.join(
        f'{name}={params[name].strip().lower()}'
        for name in KEY_PARAMS
        if params.get(name)
    )


class LastFmMock:
    def __init__(self, path=FIXTURE, record=False):
        self.path = path
        self.record = record
        self.fixtures = {}
        if os.path.exists(path):
            with open(path, encoding='utf-8') as fh:
                self.fixtures = json.load(fh)
        # decoded parameters of every request received, in order
        self.requests = []
        # keys that were asked for but are not in the fixtures
        self.misses = []
        self._lock = threading.Lock()
        self._server = None

    # -- answering ---------------------------------------------------------
    def answer(self, raw_query):
        """Return ``(http_status, json_document)`` for a raw query string."""
        params = decode_query(raw_query)
        key = fixture_key(params)
        with self._lock:
            self.requests.append(params)
            entry = self.fixtures.get(key)
        if entry is None:
            if self.record:
                entry = self._fetch(raw_query)
                with self._lock:
                    self.fixtures[key] = entry
            else:
                with self._lock:
                    self.misses.append(key)
                entry = {'error': 6}
        if 'status' in entry:
            return entry['status'], {}
        if 'error' in entry:
            return 200, {'error': entry['error'], 'message': 'not found'}
        attr = {name: params[name] for name in ('artist', 'album', 'track') if name in params}
        tags = [
            {'name': name, 'count': count, 'url': 'https://www.last.fm/tag/' + name}
            for name, count in entry['tags']
        ]
        return 200, {'toptags': {'tag': tags, '@attr': attr}}

    @staticmethod
    def _fetch(raw_query):
        try:
            with urlopen(f'{LASTFM_API}?{raw_query}', timeout=30) as response:
                document = json.load(response)
        except HTTPError as exc:
            return {'status': exc.code}
        if 'error' in document:
            return {'error': document['error']}
        tags = document.get('toptags', {}).get('tag', [])
        if isinstance(tags, dict):
            tags = [tags]
        return {'tags': [[tag['name'], int(tag['count'])] for tag in tags]}

    def save(self):
        """Write the fixtures, one request per line."""
        lines = [
            f' {json.dumps(key, ensure_ascii=False)}: '
            f'{json.dumps(self.fixtures[key], ensure_ascii=False, separators=(",", ":"))}'
            for key in sorted(self.fixtures)
        ]
        with open(self.path, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write('{\n' + ',\n'.join(lines) + '\n}\n')

    # -- bookkeeping -------------------------------------------------------
    def mark(self):
        """A position in the request log, for ``since()``."""
        with self._lock:
            return len(self.requests)

    def since(self, mark=0):
        with self._lock:
            return list(self.requests[mark:])

    # -- server ------------------------------------------------------------
    def start(self):
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, document = mock.answer(self.path.partition('?')[2])
                body = json.dumps(document).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self._server.server_address[1]

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self.record:
            self.save()
