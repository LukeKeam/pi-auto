# SPDX-License-Identifier: GPL-3.0-or-later
"""The hardware fingerprint must ride on the first fix exactly once.

telemetry.hardware is attached to the first row of the first acknowledged
batch, then cleared — the server keeps it, and re-sending it every batch
would bloat the payload forever. A failed upload must NOT clear it.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.store import Store  # noqa: E402
from core.upload import Uploader  # noqa: E402


class _Fix(object):
    def __init__(self, utc, lat, lon, speed=10.0):
        self.utc, self.latitude = utc, lat
        self.longitude, self.speed = lon, speed
        self.move_stop = self.move_start = self.alert = 0

    def is_valid(self):
        return True


class HardwareUploadTest(unittest.TestCase):

    HARDWARE = {'hat': 'sim7600x', 'pi_model': 'Raspberry Pi 4 Model B'}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pi-auto-hw-')
        self.store = Store(os.path.join(self.tmp.name, 'data.db'))
        self.bodies = []

        def transport(url, headers, body, timeout=30):
            self.bodies.append(json.loads(body))
            return 200, b'ok'

        self.uploader = Uploader(
            self.store, token='t', url='https://x/gps/', vehicle_name='V',
            transport=transport, hardware=dict(self.HARDWARE))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _add_fix(self, i):
        self.store.write_fix(
            _Fix('20261129040%d00.000' % i, -27.4 + i, 153.0 + i))

    def _prime_marker(self):
        """First run() initialises the marker to the newest row and sends
        nothing (a fresh DB has no backlog) — do that once up front."""
        self._add_fix(0)
        self.uploader.run()
        self.bodies.clear()

    def test_first_batch_carries_hardware_once(self):
        self._prime_marker()
        self._add_fix(1)
        self.uploader.run()
        self.assertEqual(len(self.bodies), 1)
        batch = self.bodies[0]
        self.assertEqual(batch[0].get('telemetry', {}).get('hardware'),
                         self.HARDWARE)
        self.assertIsNone(self.uploader.hardware)

    def test_later_batches_have_no_hardware(self):
        self._prime_marker()
        self._add_fix(1)
        self.uploader.run()
        self.bodies.clear()
        self._add_fix(2)
        self.uploader.run()
        for row in self.bodies[0]:
            self.assertNotIn('telemetry', row)

    def test_failed_upload_keeps_hardware_for_retry(self):
        def flaky(url, headers, body, timeout=30):
            return 503, b'unavailable'

        self._prime_marker()
        self._add_fix(1)
        self.uploader.transport = flaky
        self.uploader.run()
        self.assertIsNotNone(self.uploader.hardware)
        # ...and the next successful run still sends it.
        self.bodies.clear()

        def good(url, headers, body, timeout=30):
            self.bodies.append(json.loads(body))
            return 200, b'ok'

        self.uploader.transport = good
        self.uploader.run()
        self.assertEqual(self.bodies[0][0]['telemetry']['hardware'],
                         self.HARDWARE)


if __name__ == '__main__':
    unittest.main()
