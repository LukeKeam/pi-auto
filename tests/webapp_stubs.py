"""Parity stubs for the webapp PWA — no third-party dependencies.

Serves the real ``webapp/`` build twice, each with a different fake backend,
so one identical artifact can be exercised against both data sources:

  cloud stub  (default port 8190)   GET /gps/          -> newest row (token auth)
  local stub  (default port 8191)   GET /latest?n=60   -> newest fixes first
                                    GET /status        -> queue health

Both also serve the static PWA files, so you can open
``http://127.0.0.1:8190/`` (Mode A) or ``http://127.0.0.1:8191/`` (Mode B)
in a phone/desktop browser and watch the same build read live-ish data.

Usage:
    python tests/webapp_stubs.py            # both stubs, Ctrl-C to stop
    python tests/webapp_stubs.py --cloud 9000 --local 9001

The rows' ``utc`` is stamped at request time, so the cluster's freshness
label stays in LIVE while you watch.
"""
import argparse
import json
import mimetypes
import os
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEBAPP = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'webapp')
TOKEN = 'test-token-1234'


def now_utc():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def make_row(speed=None):
    row = {
        'utc': now_utc(),
        'vehicle_name': 'Hilux',
        'latitude': -27.4698,
        'longitude': 153.0251,
        'speed': speed if speed is not None else 62.5,
        'course': 181.0,
        'altitude': 24.0,
        'valid': True,
        'protocol': 'stub',
    }
    return row


CORS_HEADERS = (
    ('Access-Control-Allow-Origin', '*'),
    ('Access-Control-Allow-Methods', 'GET, POST, OPTIONS'),
    ('Access-Control-Allow-Headers', 'Authorization, Content-Type, User, X-Pi-Auto-Key'),
)


def _cors(self):
    for k, v in CORS_HEADERS:
        self.send_header(k, v)


class CloudStubHandler(BaseHTTPRequestHandler):
    """Serves webapp/ plus a fake api.fleet-track.org /gps/ endpoint.

    Sends the same CORS headers the real platform's CorsMiddleware sends —
    in production the PWA page (app.fleet-track.org) and this API
    (api.fleet-track.org) are different origins, so parity means testing
    cross-origin with CORS, not same-origin only.
    """

    def log_message(self, format, *args):  # keep the console quiet
        pass

    def cors(self):
        _cors(self)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def _static(self):
        path = self.path.split('?', 1)[0]
        if path in ('', '/'):
            path = '/index.html'
        full = os.path.normpath(os.path.join(WEBAPP, path.lstrip('/')))
        if not full.startswith(os.path.normpath(WEBAPP)) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        with open(full, 'rb') as f:
            body = f.read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/gps/'):
            auth = self.headers.get('Authorization', '')
            if auth != 'Token ' + TOKEN:
                self.send_response(401)
                self.cors()
                self.end_headers()
                return
            # legacy vehicle filter: honour it, but the stub has one vehicle
            row = make_row()
            body = json.dumps([row]).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.cors()
            self.end_headers()
            self.wfile.write(body)
            return
        self._static()


class LocalStubHandler(BaseHTTPRequestHandler):
    """Serves webapp/ plus a fake pi-auto local API (/latest, /status)."""

    def log_message(self, format, *args):
        pass

    def cors(self):
        _cors(self)

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.cors()
        self.end_headers()
        self.wfile.write(body)

    def _static(self):
        path = self.path.split('?', 1)[0]
        if path in ('', '/'):
            path = '/index.html'
        full = os.path.normpath(os.path.join(WEBAPP, path.lstrip('/')))
        if not full.startswith(os.path.normpath(WEBAPP)) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        with open(full, 'rb') as f:
            body = f.read()
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith('/latest'):
            # newest first, like the real local API
            rows = [make_row(speed=58.0 + i * 0.5) for i in range(10)]
            self._json(rows)
            return
        if self.path.startswith('/status'):
            self._json({
                'ok': True, 'version': '0.1.0', 'protocol_version': '1',
                'hat': 'sim7600x', 'vehicle': 'Hilux', 'mode': 'local',
                'uptime_s': 3600, 'rows_total': 100, 'rows_pending': 0,
                'last_fix_utc': now_utc(), 'last_upload_utc': now_utc(),
            })
            return
        self._static()


def serve(handler, port):
    httpd = ThreadingHTTPServer(('127.0.0.1', port), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--cloud', type=int, default=8190)
    ap.add_argument('--local', type=int, default=8191)
    args = ap.parse_args()

    cloud = serve(CloudStubHandler, args.cloud)
    local = serve(LocalStubHandler, args.local)
    print(f'cloud stub (Mode A): http://127.0.0.1:{args.cloud}/   token: {TOKEN}')
    print(f'local stub (Mode B): http://127.0.0.1:{args.local}/')
    print('Ctrl-C to stop.')
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        cloud.shutdown()
        local.shutdown()


if __name__ == '__main__':
    sys.exit(main())
