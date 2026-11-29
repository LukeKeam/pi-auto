"""Local read-only HTTP API on the Pi (Mode B).

Serves the PWA when the car has no uplink: the phone talks to the Pi over
LAN instead of to fleet-track.org. Standard library only, one daemon thread,
port 8181 (8090 belongs to the platform web container, 8091 to the nuc
Postgres — avoid both).

Endpoints (contract: docs/api-contract.md):
    GET /status          health + queue state
    GET /latest?n=60     newest fixes from the local store
    GET /config          sanitized config (the token is NEVER served)

The PWA shell (``webapp/`` — the same artifact app.fleet-track.org serves in
Mode A) is also served from this port, so a phone on the LAN can open
``http://<pi>:8181/`` and install the cluster without any other host. When a
TLS cert is live (core/tls.py) the full API *and* the shell move to HTTPS on
``https_port``; plain HTTP keeps only ``/status`` for first-boot discovery.

All responses are JSON (or the static shell) with Cache-Control: no-store.
CORS is open for GET/OPTIONS — the PWA may be hosted elsewhere and point at
the Pi. If config.json sets "local_api": {"key": "..."}, every API request
must carry ?key=... or an X-Pi-Auto-Key header — off by default because the
API is read-only and LAN-bound.
"""

import json
import mimetypes
import os
import sqlite3
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    from version import PROTOCOL_VERSION, __version__
except ImportError:  # running from a checkout without version.py on the path
    PROTOCOL_VERSION = '1'
    __version__ = '0.0.0'

DEFAULT_PORT = 8181

# The PWA build lives beside core/ in both the repo and /opt/pi-auto.
WEBAPP_DIR = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'webapp')

# mimetypes misses a couple of the webapp's extensions on some stdlib versions.
_MIME_FALLBACK = {
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.html': 'text/html; charset=utf-8',
    '.webmanifest': 'application/manifest+json; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.ico': 'image/x-icon',
}

CORS_HEADERS = (
    ('Access-Control-Allow-Origin', '*'),
    ('Access-Control-Allow-Methods', 'GET, OPTIONS'),
    ('Access-Control-Allow-Headers', 'Authorization, Content-Type, User, X-Pi-Auto-Key'),
)


class LocalAPI(object):
    """Runs the local API in a daemon thread; safe to start/stop from run.py.

    The collector's Store owns the write connection and is never touched
    here: each request opens its own read-only connection to the same file,
    so the handler threads can never race the writer (sqlite connections are
    not shareable across threads).
    """

    def __init__(self, db_path, cfg, hat_name='unknown', port=DEFAULT_PORT,
                 host='0.0.0.0', tls=None):
        self.db_path = db_path
        self.cfg = cfg
        self.hat_name = hat_name
        api_cfg = cfg.get('local_api') or {}
        self.port = int(api_cfg.get('port', port))
        self.host = api_cfg.get('host', host)
        self.key = api_cfg.get('key') or None
        # PWA shell to serve alongside the API (the same webapp/ build that
        # app.fleet-track.org serves in Mode A); overridable for tests.
        self.webapp_dir = api_cfg.get('webapp_dir') or WEBAPP_DIR
        # tls=(cert_path, key_path) when a usable cert exists (core/tls.py);
        # then the HTTPS server carries the full API and plain HTTP is
        # restricted to /status (first-boot discovery only).
        self.tls = tls
        tls_cfg = cfg.get('tls') or {}
        self.https_port = int(tls_cfg.get('https_port', 8443))
        self.started_at = time.time()
        self._server = None
        self._https_server = None
        self._thread = None
        self._https_thread = None

    # --- lifecycle -----------------------------------------------------
    def _usable_tls(self):
        if not self.tls:
            return False
        cert, key = self.tls
        return bool(cert and key and os.path.exists(cert) and os.path.exists(key))

    def start(self):
        if self._server is not None:
            return
        api = self  # closure
        has_tls = self._usable_tls()
        handler = _make_handler(api, restricted=has_tls)
        self._server = ThreadingHTTPServer((self.host, self.port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name='pi-auto-local-api')
        self._thread.daemon = True
        self._thread.start()
        if has_tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(self.tls[0], self.tls[1])
            https_handler = _make_handler(api, restricted=False)
            https_server = ThreadingHTTPServer((self.host, self.https_port),
                                               https_handler)
            https_server.socket = ctx.wrap_socket(https_server.socket,
                                                  server_side=True)
            https_server.daemon_threads = True
            self._https_server = https_server
            if self.https_port == 0:      # ephemeral bind: learn the real port
                self.https_port = https_server.server_address[1]
            self._https_thread = threading.Thread(
                target=https_server.serve_forever, name='pi-auto-local-api-https')
            self._https_thread.daemon = True
            self._https_thread.start()

    def stop(self):
        for server, attr in ((self._server, '_server'),
                             (self._https_server, '_https_server')):
            if server is not None:
                server.shutdown()
                server.server_close()
                setattr(self, attr, None)

    # --- data ----------------------------------------------------------
    def _ro_conn(self):
        """Fresh read-only connection per call — never shared between threads."""
        return sqlite3.connect('file:%s?mode=ro' % self.db_path, uri=True)

    def status(self):
        # NB: `with conn` manages the transaction, NOT the connection —
        # close explicitly or the handle leaks (Windows keeps the file locked).
        conn = self._ro_conn()
        try:
            rows_total = conn.execute("SELECT COUNT(*) FROM gps").fetchone()[0]
            last_fix = conn.execute("SELECT MAX(datetime) FROM gps").fetchone()[0]
            marker_row = conn.execute(
                "SELECT value FROM meta WHERE key='last_upload_utc'").fetchone()
            marker = marker_row[0] if marker_row else None
            if marker:
                pending = conn.execute(
                    "SELECT COUNT(*) FROM gps WHERE datetime > ?",
                    (marker,)).fetchone()[0]
            else:
                pending = rows_total
        finally:
            conn.close()
        return {
            'ok': True,
            'version': __version__,
            'protocol_version': PROTOCOL_VERSION,
            'hat': self.hat_name,
            'vehicle': self.cfg.get('vehicle_name', 'pi-auto'),
            'mode': 'local',
            'tls': self._usable_tls(),
            'https_port': self.https_port if self._usable_tls() else None,
            'uptime_s': int(time.time() - self.started_at),
            'rows_total': rows_total,
            'rows_pending': pending,
            'last_fix_utc': last_fix or None,
            'last_upload_utc': marker,
        }

    def latest(self, n=60):
        try:
            n = max(1, min(int(n), 1000))
        except (TypeError, ValueError):
            n = 60
        conn = self._ro_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM gps ORDER BY datetime DESC LIMIT ?", (n,)
            ).fetchall()
        finally:
            conn.close()
        return [{
            'utc': r[1],
            'latitude': r[2],
            'longitude': r[3],
            'speed': r[4],
            'vehicle_move_stop': r[5],
            'vehicle_move_start': r[6],
            'alert': r[7],
        } for r in rows]

    def sanitized_config(self):
        """Config without secrets: the token must never leave the Pi this way."""
        out = {}
        for key, value in self.cfg.items():
            if key in ('token',):
                continue
            out[key] = value
        return out


def _make_handler(api, restricted=False):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'pi-auto/' + __version__

        def log_message(self, format, *args):  # keep the collector's stdout clean
            pass

        # --- helpers ---------------------------------------------------
        def _cors(self):
            # The PWA may be hosted on app.fleet-track.org and point at the
            # Pi across the LAN — cross-origin GETs must preflight cleanly.
            for name, value in CORS_HEADERS:
                self.send_header(name, value)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.end_headers()

        def _authorized(self, query):
            if not api.key:
                return True
            supplied = (query.get('key', [None])[0]
                        or self.headers.get('X-Pi-Auto-Key'))
            return supplied is not None and supplied == api.key

        def _send_json(self, payload, status=200):
            body = json.dumps(payload).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            # The PWA polls at 1 Hz; a caching proxy must never age a fix.
            self.send_header('Cache-Control', 'no-store')
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def _static(self):
            """Serve the PWA shell (webapp/) with path-traversal protection."""
            path = urlparse(self.path).path
            if path in ('', '/'):
                path = '/index.html'
            webapp_root = os.path.normpath(api.webapp_dir)
            full = os.path.normpath(os.path.join(webapp_root, path.lstrip('/')))
            if (not full.startswith(webapp_root + os.sep)
                    and full != webapp_root) or not os.path.isfile(full):
                self._send_json({'error': 'not found'}, status=404)
                return
            ctype = (mimetypes.guess_type(full)[0]
                     or _MIME_FALLBACK.get(os.path.splitext(full)[1].lower())
                     or 'application/octet-stream')
            with open(full, 'rb') as f:
                body = f.read()
            self.send_response(200)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            # The service worker owns shell caching; the network stays fresh.
            self.send_header('Cache-Control', 'no-store')
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            try:
                if parsed.path in ('/status', '/latest', '/config'):
                    if not self._authorized(query):
                        self._send_json({'error': 'unauthorized'}, status=401)
                        return
                    if restricted and parsed.path != '/status':
                        # TLS is live: data endpoints move to HTTPS so the LAN
                        # can't snoop fixes in plaintext; /status stays open for
                        # first-boot discovery (and it carries no GPS data).
                        self._send_json({'error': 'moved to https',
                                         'https_port': api.https_port}, status=404)
                    elif parsed.path == '/status':
                        self._send_json(api.status())
                    elif parsed.path == '/latest':
                        n = query.get('n', ['60'])[0]
                        self._send_json(api.latest(n))
                    elif parsed.path == '/config':
                        self._send_json(api.sanitized_config())
                    return
                if restricted:
                    # TLS is live and this is not /status: the shell and data
                    # both live on HTTPS now.
                    self._send_json({'error': 'moved to https',
                                     'https_port': api.https_port}, status=404)
                    return
                self._static()
            except Exception as exc:  # the API must never take the Pi down
                self._send_json({'error': str(exc)}, status=500)

    return Handler
