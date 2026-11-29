"""A HAT that invents fixes. This is how the whole chain gets tested
without an antenna, without a SIM, and without either Raspberry Pi.

Give it a route and it walks it at a fixed interval, producing Fix objects
indistinguishable from a real modem's output.
"""

import datetime
import math
import time

from .base import Fix, Hat


class FakeHat(Hat):
    name = 'fake'

    def __init__(self, cfg=None):
        Hat.__init__(self, cfg)
        cfg = self.cfg
        # A short route in Brisbane, near the last real 2022 fix.
        self.route = cfg.get('route') or [
            (-27.702122, 153.215115),
            (-27.702115, 153.215106),
            (-27.702106, 153.215097),
            (-27.702092, 153.215089),
            (-27.702083, 153.215087),
        ]
        self.speed = cfg.get('speed', 1.09)
        self.interval = cfg.get('interval', 1.0)
        self.clock = cfg.get('clock')          # injectable for tests
        self._i = 0

    def _now(self):
        if self.clock is not None:
            return self.clock()
        # timezone-aware: utcnow() is deprecated on modern Python and still
        # works on the Zero's 3.7 (datetime.timezone exists since 3.2).
        return datetime.datetime.now(datetime.timezone.utc)

    def ports(self):
        return {'at': None, 'gps': None, 'data': None}

    def read_fixes(self):
        while True:
            lat, lon = self.route[self._i % len(self.route)]
            # A real vehicle never holds one speed. A slow sine keeps the
            # dashboard's gauge visibly alive during a bench test.
            speed = self.speed * (1.0 + 0.12 * math.sin(self._i / 3.0))
            self._i += 1
            utc = self._now().strftime('%Y%m%d%H%M%S') + '.000'
            yield Fix(utc, lat, lon, speed)
            time.sleep(self.interval)

    def internet_up(self):
        return True     # pretend the network is fine
