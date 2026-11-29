"""Copy this file to add a new device plugin.

  1. Save it as ``devices/<name>.py`` (lowercase, no dashes).
  2. Implement detect() / read() / capabilities().
  3. Register the class in ``devices/__init__.py`` (PLUGINS list).

Keep every method passive and fast — discover_all() runs on the collector's
critical path at startup and must never block on a device or raise.
"""

import os

from .base import DevicePlugin


class TemplatePlugin(DevicePlugin):
    """Example: a USB OBD-II dongle recognised by its VID:PID."""

    name = 'template'

    # The USB identity of the hardware you are detecting.
    VID = '1a69'
    PID = '4008'

    def detect(self):
        """True when the hardware is present. sysfs first — no lsusb needed."""
        from core.discovery import usb_devices
        for dev in usb_devices():
            if dev['vid'] == self.VID and dev['pid'] == self.PID:
                return True
        return False

    def read(self):
        """Facts worth showing on the dashboard. No bus access."""
        return {'port': '/dev/ttyUSB0'}

    def capabilities(self):
        """What the PWA may offer once this device is paired in."""
        return ['obd']


# Not registered: __init__.py only imports plugins that are meant to run.
# This file exists so `from devices.template import TemplatePlugin` works as
# a starting point.
