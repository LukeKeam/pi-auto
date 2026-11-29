"""Parser tests for the modem drivers. No hardware, no network."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hats.sim7600x import parse_cgpsinfo, _dm_to_decimal, _utc_from  # noqa: E402
from hats.sim7080g import parse_cgnsinf                              # noqa: E402


class TestSim7600Parsing(unittest.TestCase):
    def test_dm_south(self):
        # 2712.1234 S -> 27 deg + 12.1234 min, negative
        self.assertAlmostEqual(_dm_to_decimal('2712.1234', 'S'),
                               -27.2020567, places=6)

    def test_dm_north(self):
        self.assertAlmostEqual(_dm_to_decimal('3112.123456', 'N'),
                               31.2020576, places=6)

    def test_dm_west(self):
        self.assertAlmostEqual(_dm_to_decimal('12123.123456', 'W'),
                               -121.385391, places=6)

    def test_utc(self):
        self.assertEqual(_utc_from('151021', '075644.0'), '20211015075644.0')

    def test_utc_rejects_short_date(self):
        self.assertEqual(_utc_from('1510', '075644.0'), '')

    def test_parse_real_line(self):
        line = ('+CGPSINFO: 3112.123456,N,12123.123456,E,'
                '151021,075644.0,0.0,0.0,0.0')
        fix = parse_cgpsinfo(line)
        self.assertIsNotNone(fix)
        self.assertAlmostEqual(fix.latitude, 31.2020576, places=6)
        self.assertAlmostEqual(fix.longitude, 121.385391, places=6)
        self.assertEqual(fix.utc, '20211015075644.0')
        self.assertTrue(fix.is_valid())

    def test_parse_speed_knots_to_kmh(self):
        line = '+CGPSINFO: 2712.1234,S,15312.1234,E,010124,120000.0,0.0,10.0,0.0'
        fix = parse_cgpsinfo(line)
        self.assertAlmostEqual(fix.speed, 18.52, places=2)

    def test_parse_no_fix_returns_none(self):
        self.assertIsNone(parse_cgpsinfo('+CGPSINFO: ,,,,,,,,'))
        self.assertIsNone(parse_cgpsinfo('OK'))
        self.assertIsNone(parse_cgpsinfo(''))

    def test_parse_south_west(self):
        line = '+CGPSINFO: 2712.1234,S,15312.1234,E,010124,120000.0,0.0,0.0,0.0'
        fix = parse_cgpsinfo(line)
        self.assertLess(fix.latitude, 0)
        self.assertGreater(fix.longitude, 0)


class TestSim7080Parsing(unittest.TestCase):
    def test_parse_real_line(self):
        line = ('+CGNSINF: 1,1,20220607222853.000,-27.702122,153.215115,'
                '12.0,0.0,1,0.0,0.0,0.0,,,,,,')
        fix = parse_cgnsinf(line)
        self.assertIsNotNone(fix)
        self.assertAlmostEqual(fix.latitude, -27.702122, places=6)
        self.assertAlmostEqual(fix.longitude, 153.215115, places=6)
        self.assertEqual(fix.utc, '20220607222853.000')

    def test_no_fix_returns_none(self):
        # fix status field is 0 -> not a fix
        line = '+CGNSINF: 1,0,,,,,,,,,,,,,,'
        self.assertIsNone(parse_cgnsinf(line))

    def test_zero_coords_rejected(self):
        line = '+CGNSINF: 1,1,20220607222853.000,0.0,0.0,0.0,0.0,0.0'
        self.assertIsNone(parse_cgnsinf(line))

    def test_garbage_returns_none(self):
        self.assertIsNone(parse_cgnsinf('OK'))
        self.assertIsNone(parse_cgnsinf(''))


if __name__ == '__main__':
    unittest.main(verbosity=2)
