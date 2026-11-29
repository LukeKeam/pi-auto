# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the devices/ plugin interface (Phase 3).

Contract: detect() / read() / capabilities(); a broken plugin must never
take the collector down; template.py is a starter, not a live detector.
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import devices  # noqa: E402
from devices import sim7600x, template  # noqa: E402


class PluginContractTest(unittest.TestCase):

    def test_template_is_not_a_live_detector(self):
        self.assertNotIn(template.TemplatePlugin, devices.PLUGINS)
        # ...and it raises if someone forgets to override detect().
        with self.assertRaises(NotImplementedError):
            template.DevicePlugin().detect()

    def test_sim7600x_absent_port(self):
        plugin = sim7600x.SIM7600XPlugin({'port': '/nonexistent-xyz'})
        self.assertFalse(plugin.detect())

    def test_sim7600x_present_port(self):
        tmp = tempfile.NamedTemporaryFile(prefix='pi-auto-port-')
        try:
            plugin = sim7600x.SIM7600XPlugin(
                {'port': tmp.name, 'baud': 9600})
            self.assertTrue(plugin.detect())
            self.assertEqual(plugin.read(),
                             {'port': tmp.name, 'baud': 9600})
            self.assertEqual(plugin.capabilities(), ['gnss', 'cellular'])
        finally:
            tmp.close()

    def test_default_port_is_ttyama0(self):
        plugin = sim7600x.SIM7600XPlugin({})
        self.assertEqual(plugin.read()['port'], '/dev/ttyAMA0')


class DiscoverAllTest(unittest.TestCase):

    def _restore(self, plugins):
        devices.PLUGINS = plugins

    def test_broken_plugin_is_skipped_not_fatal(self):
        tmp = tempfile.NamedTemporaryFile(prefix='pi-auto-port-')
        orig = list(devices.PLUGINS)
        try:
            class Broken(object):
                name = 'broken'

                def detect(self):
                    raise RuntimeError('boom')

            devices.PLUGINS = [Broken, sim7600x.SIM7600XPlugin]
            found = devices.discover_all(
                {'hat_config': {'port': tmp.name}})
            self.assertNotIn('broken', found)
            self.assertIn('sim7600x', found)
        finally:
            self._restore(orig)
            tmp.close()

    def test_nothing_detected_is_empty(self):
        orig = list(devices.PLUGINS)
        try:
            devices.PLUGINS = [sim7600x.SIM7600XPlugin]
            found = devices.discover_all(
                {'hat_config': {'port': '/nonexistent-xyz'}})
            self.assertEqual(found, {})
        finally:
            self._restore(orig)


if __name__ == '__main__':
    unittest.main()
