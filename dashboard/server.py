#!/usr/bin/env python3
"""pi-auto dashboard server.

Serves the PWA over HTTPS and streams live telemetry over Server-Sent Events.

Standard library only. No WebSocket, no framework, no build step.

    python3 dashboard/server.py --cert /etc/pi-auto/tls/fullchain.pem \
                                --key  /etc/pi-auto/tls/privkey.pem \
                                --port 443

The data source is a JSON file written atomically by run.py (latest.json).
The server never touches the modem or the database, so it cannot contend with
the collector for the serial port.

Routes
    GET /                 the PWA shell
    GET /events           Server-Sent Events stream (text/event-stream)
    GET /api/latest       one JSON snapshot
    GET /api/health       liveness probe
    GET /<anything else>  static files from ./static

Auth: pass --token SECRET to require ?token=SECRET (or an X-Pi-Token header)
on /events and /api/*. Static files stay public -- they are just the app.
"""

import argparse
import json
import os
import ssl
import sys
import threading
import time
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, 'static')

# How often to look for a new snapshot, and how often to send a keep-alive
# comment when nothing has changed. SSE proxies drop idle connections.
POLL_SECONDS = 0.4
HEARTBEAT_SECONDS = 15.0

EMPTY_SNAPSHOT = {
    'timestamp': 0,
    'clock_source': 'none',
    'stale': True,
    'hardware': {
        'gps_fix': False,
        'obd_connected': False,
        'obd_type': None,
        'satellites': None,
    },
    'obd': {},
    'gps': {
        'lat': None, 'lon': None, 'speed': None,
        'heading': None, 'altitude': None, 'utc': None,
    },
}


class SnapshotReader(object):
    """Reads latest.json, tolerating the moment where run.py is replacing it."""

    def __init__(self, path, stale_after=10.0):
        self.path = path
        self.stale_after = stale_after
        self._last_raw = None
        self._last_snap = None

    def read(self):
        try:
            with open(self.path, 'r') as fh:
                raw = fh.read()
        except (OSError, IOError):
            return dict(EMPTY_SNAPSHOT, stale=True)

        if raw == self._last_raw and self._last_snap is not None:
            snap = self._last_snap
        else:
            try:
                snap = json.loads(raw)
            except ValueError:
                # A half-written file: keep the previous snapshot.
                return self._last_snap or dict(EMPTY_SNAPSHOT, stale=True)
            self._last_raw = raw
            self._last_snap = snap

        # A snapshot older than stale_after seconds means the collector died
        # or lost its fix. Say so rather than showing a frozen number as live.
        age = time.time() - float(snap.get('timestamp') or 0)
        snap = dict(snap)
        snap['stale'] = age > self.stale_after
        snap['age'] = round(age, 1)
        return snap


class Handler(SimpleHTTPRequestHandler):
    server_version = 'pi-auto-dashboard/1.0'
    protocol_version = 'HTTP/1.1'

    # injected by main()
    reader = None
    token = None

    def log_message(self, fmt, *args):
        # Keep the journal readable: one line per request, no timestamp noise.
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    # --- auth ---------------------------------------------------------
    def _authorised(self, query):
        if not self.token:
            return True
        if query.get('token', [''])[0] == self.token:
            return True
        return self.headers.get('X-Pi-Token', '') == self.token

    def _deny(self):
        body = b'{"error":"token required"}'
        self.send_response(401)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # --- routing ------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path

        if path == '/events':
            if not self._authorised(query):
                return self._deny()
            return self._stream_events()

        if path == '/api/latest':
            if not self._authorised(query):
                return self._deny()
            return self._send_json(self.reader.read())

        if path == '/api/health':
            return self._send_json({
                'ok': True,
                'uptime': round(time.time() - self.server.started, 1),
            })

        # Everything else is a static file. SimpleHTTPRequestHandler serves it
        # from the directory passed to the constructor.
        return SimpleHTTPRequestHandler.do_GET(self)

    # --- responses ----------------------------------------------------
    def _send_json(self, payload):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _stream_events(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-cache, no-transform')
        self.send_header('Connection', 'keep-alive')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()

        # Tell EventSource to retry quickly after a drop.
        self.wfile.write(b'retry: 2000\n\n')
        self.wfile.flush()

        last_payload = None
        last_beat = time.time()
        try:
            while True:
                snap = self.reader.read()
                payload = json.dumps(snap)
                if payload != last_payload:
                    self.wfile.write(b'data: ' + payload.encode('utf-8') + b'\n\n')
                    self.wfile.flush()
                    last_payload = payload
                    last_beat = time.time()
                elif time.time() - last_beat >= HEARTBEAT_SECONDS:
                    # A comment line keeps the connection alive without
                    # triggering the client's onmessage handler.
                    self.wfile.write(b': keep-alive\n\n')
                    self.wfile.flush()
                    last_beat = time.time()
                time.sleep(POLL_SECONDS)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # The phone navigated away or slept. Normal.
            return

    def end_headers(self):
        # The service worker and the shell must never be served stale; the
        # icons and css can be cached hard. Handled per-route below.
        # send_error() can call this before parse_request() sets self.path.
        path = urlparse(getattr(self, 'path', '') or '').path
        if path in ('/', '/index.html', '/sw.js', '/manifest.webmanifest'):
            self.send_header('Cache-Control', 'no-cache')
        elif path.startswith('/static/'):
            self.send_header('Cache-Control', 'public, max-age=31536000, immutable')
        SimpleHTTPRequestHandler.end_headers(self)


DEFAULT_CERT = '/etc/pi-auto/tls/fullchain.pem'
DEFAULT_KEY = '/etc/pi-auto/tls/privkey.pem'
DEFAULT_CA = '/etc/pi-auto/tls/ca.crt'

CA_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>pi-auto dashboard &mdash; install the certificate</title>
<style>
 body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:24px;background:#0b0f14;color:#e6edf3}
 h1{font-size:20px;margin:0 0 16px}
 a.btn{display:block;padding:14px 18px;margin:12px 0;border-radius:10px;
       background:#17a97a;color:#04140f;text-decoration:none;font-weight:600;text-align:center}
 ol{padding-left:22px} li{margin:10px 0}
 code{background:#16202b;padding:2px 6px;border-radius:4px;font-size:14px}
 .dim{color:#8b9bb0;font-size:14px}
</style></head><body>
<h1>pi-auto dashboard</h1>
<p>This page exists only so the phone can install the dashboard's certificate
authority. The dashboard itself is served over HTTPS.</p>
<a class="btn" href="/ca.crt">Download pi-auto CA certificate</a>
<ol>
  <li>Tap the download above. Chrome will warn that the file may be harmful &mdash;
      choose <strong>Download anyway</strong>.</li>
  <li>Open <strong>Settings &rarr; Security &rarr; Encryption &amp; credentials
      &rarr; Install a certificate &rarr; CA certificate</strong>.</li>
  <li>Choose <strong>Install anyway</strong>, then pick the downloaded
      <code>pi-auto-ca.crt</code>.</li>
  <li>Open <a href="%(https)s">%(https)s</a> &mdash; it should load with no warning.</li>
</ol>
<p class="dim">Remove the certificate later in the same settings screen, or set a
screen lock if Android asks for one.</p>
</body></html>
"""


class CaHandler(BaseHTTPRequestHandler):
    """Plain-HTTP helper that hands the phone the CA certificate.

    Android will not trust a self-signed leaf, so the dashboard uses a local CA.
    That CA cannot be fetched over TLS the phone does not trust yet, so this
    runs on its own plain port and serves exactly one file plus a how-to page.
    """

    server_version = 'pi-auto-ca/1.0'
    ca_path = DEFAULT_CA
    https_url = 'https://localhost:8443/'

    def log_message(self, fmt, *args):
        sys.stderr.write('ca %s - %s\n' % (self.address_string(), fmt % args))

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ('/ca.crt', '/ca.pem', '/pi-auto-ca.crt'):
            return self._send_file()
        if path in ('/', '/index.html'):
            return self._send_page()
        self.send_error(404, 'not found')

    def _send_file(self):
        try:
            with open(self.ca_path, 'rb') as fh:
                body = fh.read()
        except (OSError, IOError):
            self.send_error(404, 'CA certificate not installed on this Pi')
            return
        self.send_response(200)
        self.send_header('Content-Type', 'application/x-x509-ca-cert')
        self.send_header('Content-Disposition', 'attachment; filename="pi-auto-ca.crt"')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_page(self):
        raw = (CA_PAGE % {'https': self.https_url}).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)


def start_ca_server(host, port, ca_path, https_url):
    """Run the CA download page on its own thread. Returns the server or None."""
    if not port:
        return None
    handler = type('BoundCaHandler', (CaHandler,), {
        'ca_path': ca_path,
        'https_url': https_url,
    })
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, name='ca-http')
    thread.daemon = True
    thread.start()
    return httpd


def find_certs(cert, key):
    """Use the explicit pair if given, else the conventional install location."""
    if cert and key:
        return cert, key
    if os.path.exists(DEFAULT_CERT) and os.path.exists(DEFAULT_KEY):
        return DEFAULT_CERT, DEFAULT_KEY
    return None, None


def build_server(host, port, cert, key, reader, token):
    # A per-server subclass keeps the reader/token off the shared class, so two
    # servers in one process can never see each other's data.
    class BoundHandler(Handler):
        pass

    BoundHandler.reader = reader
    BoundHandler.token = token
    handler = partial(BoundHandler, directory=STATIC_DIR)

    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    httpd.started = time.time()

    scheme = 'http'
    if cert and key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=cert, keyfile=key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = 'https'
    return httpd, scheme


def main(argv=None):
    ap = argparse.ArgumentParser(description='pi-auto dashboard server')
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=8443)
    ap.add_argument('--cert', default=None, help='PEM certificate chain')
    ap.add_argument('--key', default=None, help='PEM private key')
    ap.add_argument('--latest', default=None,
                    help='path to latest.json (default: sibling of static/)')
    ap.add_argument('--token', default=None,
                    help='shared secret required on /events and /api/*')
    ap.add_argument('--stale-after', type=float, default=10.0,
                    help='seconds before a snapshot is reported stale')
    ap.add_argument('--ca-port', type=int, default=0,
                    help='plain-HTTP port serving the CA certificate to phones (0 = off)')
    ap.add_argument('--ca-file', default=DEFAULT_CA,
                    help='path to the CA certificate offered on --ca-port')
    args = ap.parse_args(argv)

    latest = args.latest or os.path.join(os.path.dirname(HERE), 'latest.json')
    reader = SnapshotReader(latest, stale_after=args.stale_after)

    cert, key = find_certs(args.cert, args.key)
    httpd, scheme = build_server(args.host, args.port, cert, key,
                                 reader, args.token)

    print('pi-auto dashboard on %s://%s:%d  (data: %s)'
          % (scheme, args.host, args.port, latest), flush=True)

    if args.ca_port:
        https_url = 'https://%s:%d/' % (args.host, args.port)
        if args.host == '0.0.0.0':
            https_url = 'https://<this-pi>:%d/' % args.port
        start_ca_server(args.host, args.ca_port, args.ca_file, https_url)
        print('certificate download page on http://%s:%d/'
              % (args.host, args.ca_port), flush=True)
    if scheme == 'http':
        print('WARNING: no certificate supplied. Service workers will NOT '
              'register and the PWA will not install. Use --cert/--key.',
              file=sys.stderr, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print('\nstopping', flush=True)
    finally:
        httpd.server_close()


if __name__ == '__main__':
    main()
