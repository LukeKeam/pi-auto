"""Local read-only HTTP API on the Pi (Mode B).

Serves the PWA when the car has no uplink: the phone talks to the Pi over
LAN instead of to fleet-track.org. Standard library only, one daemon thread,
port 8181 (8090 belongs to the platform web container, 8091 to the nuc
Postgres — avoid both).

Endpoints (contract: docs/api-contract.md):
    GET /status          health + queue state
    GET /latest?n=60     newest fixes from the local store
    GET /config          sanitized config (the token is NEVER served)

All responses are JSON with Cache-Control: no-store. If config.json sets
"local_api": {"key": "..."}, every request must carry ?key=... or an
X-Pi-Auto-Key header — off by default because the API is read-only and
LAN-bound.
"""

import json
import sqlite3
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


class LocalAPI(object):
    """Runs the local API in a daemon thread; safe to start/stop from run.py.

    The collector's Store owns the write connection and is never touched
    here: each request opens its own read-only connection to the same file,
    so the handler threads can never race the writer (sqlite connections are
    not shareable across threads).
    """

    def __init__(self, db_path, cfg, hat_name='unknown', port=DEFAULT_PORT, host='0.0.0.0'):
        self.db_path = db_path
        self.cfg = cfg
        self.hat_name = hat_name
        api_cfg = cfg.get('local_api') or {}
        self.port = int(api_cfg.get('port', port))
        self.host = api_cfg.get('host', host)
        self.key = api_cfg.get('key') or None
        self.started_at = time.time()
        self._server = None
        self._thread = None

    # --- lifecycle -----------------------------------------------------
    def start(self):
        if self._server is not None:
            return
        api = self  # closure
        handler = _make_handler(api)
        self._server = ThreadingHTTPServer((self.host, self.port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name='pi-auto-local-api')
        self._thread.daemon = True
        self._thread.start()

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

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


def _make_handler(api):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'pi-auto/' + __version__

        def log_message(self, format, *args):  # keep the collector's stdout clean
            pass

        # --- helpers ---------------------------------------------------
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
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            if not self._authorized(query):
                self._send_json({'error': 'unauthorized'}, status=401)
                return
            try:
                if parsed.path == '/status':
                    self._send_json(api.status())
                elif parsed.path == '/latest':
                    n = query.get('n', ['60'])[0]
                    self._send_json(api.latest(n))
                elif parsed.path == '/config':
                    self._send_json(api.sanitized_config())
                else:
                    self._send_json({'error': 'not found'}, status=404)
            except Exception as exc:  # the API must never take the Pi down
                self._send_json({'error': str(exc)}, status=500)

    return Handler
