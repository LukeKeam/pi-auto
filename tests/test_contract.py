# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests: the wire format is frozen by fixtures, not by memory.

Every fixture in contract/fixtures/ must validate against
contract/payload.schema.json, and the schema must reject the payloads the
server would reject. Run with:  python -m unittest discover tests -v

Requires `jsonschema` (dev/CI only - never imported by agent code).
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import jsonschema
except ImportError:  # pragma: no cover
    jsonschema = None

CONTRACT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'contract')


def load_json(name):
    with open(os.path.join(CONTRACT_DIR, name), 'r') as fh:
        return json.load(fh)


@unittest.skipIf(jsonschema is None, 'jsonschema not installed (pip install jsonschema)')
class ContractTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.schema = load_json('payload.schema.json')
        cls.validator_cls = jsonschema.Draft7Validator
        cls.validator_cls.check_schema(cls.schema)  # the schema itself is valid

    def _validate(self, payload):
        errors = sorted(self.validator_cls(self.schema).iter_errors(payload),
                        key=lambda e: list(e.path))
        return [e.message for e in errors]

    # --- fixtures must validate -------------------------------------
    def test_all_fixtures_validate_as_arrays(self):
        fixtures_dir = os.path.join(CONTRACT_DIR, 'fixtures')
        names = sorted(f for f in os.listdir(fixtures_dir) if f.endswith('.json'))
        self.assertTrue(names, 'no fixtures found - the contract is empty')
        for name in names:
            with self.subTest(fixture=name):
                payload = load_json(os.path.join('fixtures', name))
                errors = self._validate(payload)
                self.assertEqual(errors, [], '%s: %s' % (name, errors))

    def test_fixtures_validate_as_single_records(self):
        # The server accepts a bare object as well as an array.
        for name in ('at_command', 'teltonika_style', 'obd_only'):
            with self.subTest(fixture=name):
                [record] = load_json('fixtures/%s.json' % name)
                errors = self._validate(record)
                self.assertEqual(errors, [], '%s: %s' % (name, errors))

    # --- the schema must reject what the server rejects -------------
    def test_rejects_non_numeric_speed(self):
        bad = {'utc': '2026-11-28 14:02:11', 'latitude': -27.4,
               'longitude': 153.0, 'speed': 'abc'}
        self.assertTrue(self._validate(bad))

    def test_rejects_out_of_range_coordinates(self):
        bad = {'utc': '2026-11-28 14:02:11', 'latitude': -9500.0,
               'longitude': 153.0}
        self.assertTrue(self._validate(bad))

    def test_rejects_missing_utc(self):
        # utc is load-bearing (resume logic + freshness); it must be present.
        bad = {'latitude': -27.4, 'longitude': 153.0}
        self.assertTrue(self._validate(bad))

    def test_accepts_nmea_style_coordinates(self):
        # Legacy devices post DDMM.MMMM; the server converts it.
        ok = {'utc': '2026-11-28 14:02:11', 'latitude': 2746.188,
              'longitude': 15301.506}
        self.assertEqual(self._validate(ok), [])

    def test_accepts_unit_suffixed_strings(self):
        ok = {'utc': '2026-11-28 14:02:11', 'latitude': -27.4,
              'longitude': 153.0, 'speed': '62 km/h', 'obd_fuel_level': '72%'}
        self.assertEqual(self._validate(ok), [])


class HeaderTests(unittest.TestCase):
    """The agent must identify itself and its wire protocol version."""

    def test_upload_sends_protocol_and_version_headers(self):
        from core.upload import Uploader, default_transport
        from version import PROTOCOL_VERSION, __version__

        seen = {}

        def fake_transport(url, headers, body, timeout=30):
            seen.update(headers)
            return 200, b'[]'

        class FakeStore(object):
            def get_marker(self):
                return '2026-01-01 00:00:00'

            def set_marker(self, value):
                pass

            def rows_after(self, dt, limit=500):
                # One row so the transport (and its headers) is exercised.
                return [(1, '2026-01-02 00:00:00', -27.4, 153.0, 1.0, 0, 0, 0)]

        up = Uploader(FakeStore(), token='t', url='http://x/gps/',
                      vehicle_name='v', transport=fake_transport)
        up.run()
        self.assertEqual(seen.get('X-FP-Protocol'), PROTOCOL_VERSION)
        self.assertIn(__version__, seen.get('User-Agent', ''))


if __name__ == '__main__':
    unittest.main()
