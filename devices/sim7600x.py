"""The SIM7600X 4G HAT — the reference plugin.

Detection is passive: the HAT owns a UART on the Pi (ttyAMA0 on Pi 4/5,
ttyUSB3 on Zero 2 W per install.sh), so "present" means "its port node
exists". The modem itself is only ever spoken to by hats/sim7600x.py.
"""

import os

from .base import DevicePlugin


class SIM7600XPlugin(DevicePlugin):
    name = 'sim7600x'

    DEFAULT_PORT = '/dev/ttyAMA0'

    def _port(self):
        return self.cfg.get('port') or self.DEFAULT_PORT

    def detect(self):
        return os.path.exists(self._port())

    def read(self):
        return {
            'port': self._port(),
            'baud': int(self.cfg.get('baud', 115200)),
        }

    def capabilities(self):
        return ['gnss', 'cellular']
