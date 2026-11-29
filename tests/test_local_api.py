# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the local read-only API (Mode B, port 8181).

The PWA polls this on the Pi's LAN when there is no uplink. Contract:
docs/api-contract.md — /status, /latest?n=, /config; JSON with
Cache-Control: no-store; an optional shared key from config.json.
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.local_api import LocalAPI  # noqa: E402
from core.store import Store  # noqa: E402


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read())


class LocalAPITest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-test-')
        self.db_path = os.path.join(self._tmp.name, 'data.db')
        self.store = Store(self.db_path)
        for i in range(5):
            class Fix(object):
                def __init__(self, utc, lat, lon, speed):
                    self.utc, self.latitude = utc, lat
                    self.longitude, self.speed = lon, speed
                    self.move_stop = self.move_start = self.alert = 0

                def is_valid(self):
                    return True

            self.store.write_fix(Fix('2026-11-29 04:0%d:00' % i, -27.4 + i,
                                      153.0 + i, 10.0 + i))
        self.cfg = {'vehicle_name': 'Hilux', 'token': 'super-secret',
                    'db': self.db_path}
        self.api = LocalAPI(self.db_path, self.cfg, hat_name='sim7600x',
                            port=0)
        # Bind an ephemeral port: start() on port 0 then read the real one.
        self.api.start()
        self.port = self.api._server.server_address[1]
        self.base = 'http://127.0.0.1:%d' % self.port

    def tearDown(self):
        self.api.stop()
        self.store.close()
        self._tmp.cleanup()

    def test_status_reports_queue_state(self):
        status, headers, body = _get(self.base + '/status')
        self.assertEqual(status, 200)
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        self.assertTrue(body['ok'])
        self.assertEqual(body['hat'], 'sim7600x')
        self.assertEqual(body['vehicle'], 'Hilux')
        self.assertEqual(body['rows_total'], 5)
        self.assertEqual(body['rows_pending'], 5)  # no marker yet
        self.assertEqual(body['last_fix_utc'], '2026-11-29 04:04:00')
        self.assertEqual(body['protocol_version'], '1')

    def test_latest_returns_newest_first(self):
        status, _, body = _get(self.base + '/latest?n=3')
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 3)
        self.assertEqual(body[0]['utc'], '2026-11-29 04:04:00')
        self.assertEqual(body[-1]['utc'], '2026-11-29 04:02:00')

    def test_latest_clamps_n(self):
        status, _, body = _get(self.base + '/latest?n=999999')
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 5)

    def test_config_never_leaks_the_token(self):
        status, _, body = _get(self.base + '/config')
        self.assertEqual(status, 200)
        self.assertNotIn('token', body)
        self.assertEqual(body['vehicle_name'], 'Hilux')

    def test_unknown_path_is_404_json(self):
        status, headers, body = _get(self.base + '/nope')
        self.assertEqual(status, 404)
        self.assertIn('error', body)


class LocalAPIKeyTest(unittest.TestCase):
    """With local_api.key set, every request needs the key."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-test-')
        self.store = Store(os.path.join(self._tmp.name, 'data.db'))
        self.cfg = {'local_api': {'key': 'lan-secret'}}
        self.api = LocalAPI(os.path.join(self._tmp.name, 'data.db'), self.cfg,
                            port=0)
        self.api.start()
        self.port = self.api._server.server_address[1]
        self.base = 'http://127.0.0.1:%d' % self.port

    def tearDown(self):
        self.api.stop()
        self.store.close()
        self._tmp.cleanup()

    def test_missing_key_is_401(self):
        status, _, body = _get(self.base + '/status')
        self.assertEqual(status, 401)

    def test_query_key_accepted(self):
        status, _, body = _get(self.base + '/status?key=lan-secret')
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])

    def test_wrong_key_is_401(self):
        status, _, _ = _get(self.base + '/status?key=nope')
        self.assertEqual(status, 401)


if __name__ == '__main__':
    unittest.main()
