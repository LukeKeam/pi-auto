"""SIM7600X 4G HAT - GNSS over the UART AT port.

AT+CGPSINFO returns one line:

    +CGPSINFO: 3112.123456,N,12123.123456,E,151021,075644.0,0.0,0.0,0.0
                lat      N/S lon       E/W  date   time    alt spd crs

lat/lon are in ddmm.mmmm / dddmm.mmmm form and must be converted to
decimal degrees. Speed is knots; the Fix contract wants km/h.

The serial object is injectable so the parser and the poll loop can be
tested without a modem.
"""

import time

from .base import Fix, Hat


def _dm_to_decimal(value, hemisphere):
    """'3112.123456' + 'N' -> -27.7-ish decimal degrees."""
    if not value:
        return 0.0
    v = float(value)
    deg = int(v // 100)
    minutes = v - deg * 100
    dec = deg + minutes / 60.0
    if hemisphere in ('S', 'W'):
        dec = -dec
    return dec


def _utc_from(date_ddmmyy, time_hhmmss):
    """'151021' + '075644.0' -> '20211015075644.0'."""
    d = (date_ddmmyy or '').strip()
    t = (time_hhmmss or '').strip()
    if len(d) != 6 or not t:
        return ''
    dd, mm, yy = d[0:2], d[2:4], d[4:6]
    return '20%s%s%s%s' % (yy, mm, dd, t)


def parse_cgpsinfo(line):
    """Parse one +CGPSINFO line into a Fix, or None when there is no fix."""
    if not line or '+CGPSINFO:' not in line:
        return None
    payload = line.split('+CGPSINFO:', 1)[1].strip()
    if not payload:
        return None
    parts = [p.strip() for p in payload.split(',')]
    if len(parts) < 6:
        return None
    lat_s, ns, lon_s, ew, date_s, time_s = parts[0:6]
    if not lat_s or not lon_s:
        return None
    try:
        lat = _dm_to_decimal(lat_s, ns)
        lon = _dm_to_decimal(lon_s, ew)
    except ValueError:
        return None
    speed = 0.0
    if len(parts) > 7 and parts[7]:
        try:
            speed = float(parts[7]) * 1.852      # knots -> km/h
        except ValueError:
            speed = 0.0
    return Fix(_utc_from(date_s, time_s), lat, lon, speed)


class Sim7600xHat(Hat):
    name = 'sim7600x'

    def __init__(self, cfg=None):
        Hat.__init__(self, cfg)
        cfg = self.cfg
        self.port = cfg.get('port', '/dev/ttyAMA0')
        self.baud = int(cfg.get('baud', 115200))
        self.poll_interval = float(cfg.get('poll_interval', 5.0))
        self.apn = cfg.get('apn', 'telstra.internet')
        self.serial_factory = cfg.get('serial_factory')
        self.ser = None
        self._gnss_on = False

    # --- lifecycle ---------------------------------------------------
    def ports(self):
        return {'at': self.port, 'gps': self.port}

    def open(self):
        if self.ser is None:
            factory = self.serial_factory
            if factory is None:
                import serial
                factory = serial.Serial
            self.ser = factory(self.port, self.baud, timeout=0.2)
        return self

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    # --- AT plumbing -------------------------------------------------
    def _write(self, cmd):
        self.ser.write((cmd + '\r').encode('ascii'))

    def _read_until(self, prefixes, timeout):
        deadline = time.time() + timeout
        lines = []
        while time.time() < deadline:
            raw = self.ser.readline()
            if not raw:
                continue
            text = raw.decode('ascii', 'replace').strip()
            if not text:
                continue
            lines.append(text)
            for p in prefixes:
                if text.startswith(p):
                    return lines
        return lines

    def _at(self, cmd, timeout=2.0,
            expect=('OK', 'ERROR', '+CME ERROR')):
        self._write(cmd)
        return self._read_until(expect, timeout)

    def _ensure_gnss(self):
        if self._gnss_on:
            return
        # +CGPS: <on>,<running>. Sending AT+CGPS=1 when already on returns
        # ERROR, so check first and only enable when it is actually off.
        lines = self._at('AT+CGPS?', 3.0)
        already_on = any(l.startswith('+CGPS: 1') for l in lines)
        if not already_on:
            self._at('AT+CGPS=1', 3.0)
        self._gnss_on = True

    # --- Hat API -----------------------------------------------------
    def power_on(self):
        self.open()
        self._ensure_gnss()
        return True

    def internet_up(self):
        """Bring up a PDP context. True only when the modem actually accepted it.

        No SIM, no registration or no coverage all end in ERROR here, so the
        caller can skip the upload instead of burning a 30 s timeout on a
        request that cannot succeed.
        """
        self.open()
        self._at('AT+CGDCONT=1,"IP","%s"' % self.apn, 3.0)
        lines = self._at('AT+CGACT=1,1', 15.0)
        return any(l == 'OK' for l in lines)

    def read_fixes(self):
        """Yield a Fix every poll cycle; an empty Fix means 'no fix yet'."""
        self.open()
        self._ensure_gnss()
        while True:
            lines = self._at('AT+CGPSINFO', 2.0)
            fix = None
            for line in lines:
                fix = parse_cgpsinfo(line)
                if fix is not None:
                    break
            yield fix if fix is not None else Fix('', 0.0, 0.0, 0.0)
            time.sleep(self.poll_interval)
