"""Store-and-forward upload to fleet-track.org.

Standard library only (urllib) so the Zero's Python 3.7 needs nothing extra.

Guarantees:
  * No network  -> return immediately, rows stay in the DB.
  * 2xx         -> advance the marker, continue to the next batch.
  * non-2xx     -> stop, leave the marker alone, retry next cycle.
  * Re-sending is safe: the API de-duplicates on (vehicle_name, utc).
"""

import json
import urllib.error
import urllib.request

try:
    from version import __version__, PROTOCOL_VERSION
except ImportError:  # run.py inserts the repo root; direct import is fine too
    __version__ = '0.0.0'
    PROTOCOL_VERSION = '1'


def _fmt_utc(db_dt):
    """'20220607222853.000' -> '2022-06-07 22:28:53'.

    Legacy rows from the pre-rewrite agent occasionally carry a truncated
    12-digit timestamp ('202206072228' — no seconds). Pad it rather than
    passing it through: the API rejects anything it cannot parse with a
    400, and this uploader treats non-2xx as 'stop and retry later', so
    one unparseable row would wedge the queue until someone noticed.
    """
    s = str(db_dt).strip()
    if '.' in s:
        s = s.split('.')[0]
    if len(s) == 14 and s.isdigit():
        return '%s-%s-%s %s:%s:%s' % (s[0:4], s[4:6], s[6:8],
                                      s[8:10], s[10:12], s[12:14])
    if len(s) == 12 and s.isdigit():
        return '%s-%s-%s %s:%s:00' % (s[0:4], s[4:6], s[6:8],
                                      s[8:10], s[10:12])
    return s


def default_transport(url, headers, body, timeout=30):
    req = urllib.request.Request(url, data=body, headers=headers,
                                 method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class Uploader(object):
    def __init__(self, store, token, url, vehicle_name,
                 transport=None, network_is_up=None,
                 batch=500, max_batches=6, hardware=None):
        self.store = store
        self.token = token
        self.url = url
        self.vehicle_name = vehicle_name
        self.transport = transport or default_transport
        self.network_is_up = network_is_up or (lambda: True)
        self.batch = batch
        self.max_batches = max_batches
        # Hardware fingerprint, sent once as telemetry.hardware on the first
        # row of the first acknowledged batch, then cleared (the server keeps
        # it; re-sending every batch would bloat the payload forever).
        self.hardware = hardware

    # --- payload -----------------------------------------------------
    def _payload(self, row):
        # row: id, datetime, latitude, longitude, speed, stop, start, alert
        # Precision matters: the server validates latitude/longitude to 9
        # decimal places and speed to 2. A SQLite REAL round-trips with float
        # tails (e.g. -27.660101250000004) and an unrounded payload is
        # rejected with a 400 — which this uploader treats as "stop, retry
        # later", so one bad row wedges the whole queue forever. Round here,
        # at the wire boundary, so both fresh rows and restored databases
        # always serialise to something the API accepts.
        return {
            'vehicle_name': self.vehicle_name,
            'utc': _fmt_utc(row[1]),
            'latitude': round(float(row[2]), 9),
            'longitude': round(float(row[3]), 9),
            'speed': round(float(row[4] or 0), 2),
        }

    # --- main entry point --------------------------------------------
    def run(self):
        """Upload everything pending. Returns rows sent."""
        if not self.token:
            return 0
        if not self.network_is_up():
            return 0

        marker = self.store.get_marker()
        if marker is None:
            marker = self.store.newest_datetime()
            self.store.set_marker(marker)

        headers = {
            'Content-Type': 'application/json',
            'Authorization': 'Token %s' % self.token,
            # Server logs keep these so a broken fielded unit can be traced
            # to an agent version and a wire contract version.
            'X-FP-Protocol': PROTOCOL_VERSION,
            'User-Agent': 'pi-auto/%s (python-urllib)' % __version__,
        }
        sent = 0
        for _ in range(self.max_batches):
            rows = self.store.rows_after(marker, self.batch)
            if not rows:
                break
            payloads = [self._payload(r) for r in rows]
            if self.hardware:
                payloads[0]['telemetry'] = {'hardware': self.hardware}
            body = json.dumps(payloads).encode('utf-8')
            status, text = self.transport(self.url, headers, body)
            if not 200 <= status < 300:
                # Log loudly and stop. A wedged queue that says nothing in
                # the journal takes hours to find (see the truncated-timestamp
                # incident); keep the retry-next-cycle behaviour for transient
                # failures, but never be silent about a rejection.
                print('upload rejected: HTTP %s: %s'
                      % (status, text[:300].decode('utf-8', 'replace')),
                      flush=True)
                break
            if self.hardware:
                self.hardware = None  # acknowledged — the server keeps it
            marker = str(rows[-1][1])
            self.store.set_marker(marker)
            sent += len(rows)
            if len(rows) < self.batch:
                break
        return sent
