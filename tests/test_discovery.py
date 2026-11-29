# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for passive hardware discovery (core/discovery.py).

Everything degrades gracefully off a Pi (this suite runs on Windows CI),
and the sysfs/by-id parsers are exercised against a fake directory tree.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import discovery  # noqa: E402


class DiscoveryGracefulTest(unittest.TestCase):

    def test_off_pi_returns_a_usable_dict(self):
        info = discovery.hardware_info(
            {'hat_config': {'port': '/nonexistent-xyz'}}, 'fake')
        self.assertIsInstance(info, dict)
        self.assertEqual(info['hat'], 'fake')
        # No /proc or /sys sources on a dev box: keys are simply absent.
        self.assertNotIn('pi_model', info)
        self.assertNotIn('usb', info)

    def test_pi_model_is_a_string(self):
        self.assertIsInstance(discovery.pi_model(), str)

    def test_hat_eeprom_none_when_absent(self):
        # On a dev box there is no HAT EEPROM block.
        if not os.path.isdir('/proc/device-tree'):
            self.assertIsNone(discovery.hat_eeprom())


class UsbSysfsParsersTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='pi-auto-sysfs-')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_usb(self, name, vid, pid, product=None):
        d = os.path.join(self.tmp, name)
        os.makedirs(d)
        with open(os.path.join(d, 'idVendor'), 'w') as f:
            f.write(vid)
        with open(os.path.join(d, 'idProduct'), 'w') as f:
            f.write(pid)
        if product is not None:
            with open(os.path.join(d, 'product'), 'w') as f:
                f.write(product)

    def test_parses_devices_and_filters_root_hubs(self):
        self._make_usb('usb1', 'ffff', 'ffff')          # root hub
        self._make_usb('1-1', '1a69', '4008', 'OBD Dongle')
        self._make_usb('1-2', '0403', '6001')           # no product string
        devices = discovery.usb_devices(base=self.tmp)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0]['vid'], '1a69')
        self.assertEqual(devices[0]['pid'], '4008')
        self.assertEqual(devices[0]['product'], 'OBD Dongle')
        self.assertIsNone(devices[1]['product'])

    def test_missing_dir_is_empty(self):
        self.assertEqual(discovery.usb_devices(
            base=os.path.join(self.tmp, 'nope')), [])

    def test_serial_by_id_lists_names(self):
        os.makedirs(os.path.join(self.tmp, 'by-id'))
        for name in ('usb-SiliconLabs_CP210x_01', '.systemd-inotify'):
            open(os.path.join(self.tmp, 'by-id', name), 'w').close()
        names = discovery.serial_by_id(base=os.path.join(self.tmp, 'by-id'))
        self.assertEqual(names, ['usb-SiliconLabs_CP210x_01'])

    def test_serial_by_id_missing_dir(self):
        self.assertEqual(discovery.serial_by_id(
            base=os.path.join(self.tmp, 'nope')), [])


if __name__ == '__main__':
    unittest.main()
