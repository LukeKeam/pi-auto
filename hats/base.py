"""The one abstraction in pi-auto: a HAT.

A HAT knows three things:
  * which serial ports it owns
  * how to power itself on/off
  * how to produce normalised Fix objects

Everything downstream (storage, upload, OBD, logging) is hat-agnostic.
"""


class Fix(object):
    """One position. Normalised so the core never learns a modem's AT dialect."""

    __slots__ = ('utc', 'latitude', 'longitude', 'speed',
                 'move_stop', 'move_start', 'alert')

    def __init__(self, utc, latitude, longitude, speed=0.0,
                 move_stop=0, move_start=0, alert=0):
        self.utc = utc                # 'yyyymmddhhmmss.sss' or ''
        self.latitude = latitude      # decimal degrees
        self.longitude = longitude    # decimal degrees
        self.speed = speed            # km/h
        self.move_stop = move_stop
        self.move_start = move_start
        self.alert = alert

    def is_valid(self):
        try:
            return bool(self.utc) and float(self.latitude) != 0 \
                and float(self.longitude) != 0
        except (TypeError, ValueError):
            return False

    def __repr__(self):
        return 'Fix(%s, %.6f, %.6f, %.2f)' % (
            self.utc, self.latitude, self.longitude, self.speed)


class Hat(object):
    """Base class. Subclasses implement ports/power/read_fixes."""

    name = 'base'

    def __init__(self, cfg=None):
        self.cfg = cfg or {}

    # --- lifecycle ---------------------------------------------------
    def open(self):
        """Acquire the modem. May raise; the loop decides what to do."""
        return self

    def close(self):
        pass

    # --- discovery ---------------------------------------------------
    def ports(self):
        """Return {'at': path, 'gps': path-or-None, 'data': path-or-None}."""
        raise NotImplementedError

    def power_on(self):
        """Bring the module up. No-op for always-on hats."""
        return False

    def power_off(self):
        return False

    # --- the only method the core really needs ----------------------
    def read_fixes(self):
        """Yield Fix objects forever (or raise on fatal error)."""
        raise NotImplementedError

    # --- optional ----------------------------------------------------
    def internet_up(self):
        """Bring up a PDP/PPP context. Return True if it came up."""
        return False

    def internet_down(self):
        pass
