"""SIM7080G Cat-M/NB-IoT HAT - GNSS over the AT port.

AT+CGNSINF returns one line:

    +CGNSINF: 1,1,20220607222853.000,-27.702122,153.215115,12.0,0.0,1,...

Fields: run, fix, utc, lat, lon, alt, speed, course, ...
lat/lon are already decimal degrees and speed is km/h, so no conversion.

The serial object is injectable so the parser and the poll loop can be
tested without a modem.
"""

import time

from .base import Fix, Hat


def parse_cgnsinf(line):
    """Parse one +CGNSINF line into a Fix, or None when there is no fix."""
    if not line or '+CGNSINF:' not in line:
        return None
    payload = line.split('+CGNSINF:', 1)[1].strip()
    if not payload:
        return None
    parts = [p.strip() for p in payload.split(',')]
    if len(parts) < 5:
        return None
    # 0=run 1=fix 2=utc 3=lat 4=lon 5=alt 6=speed 7=course
    fix_status = parts[1] if len(parts) > 1 else ''
    if fix_status != '1':
        return None
    utc = parts[2]
    try:
        lat = float(parts[3])
        lon = float(parts[4])
    except (ValueError, IndexError):
        return None
    if lat == 0.0 and lon == 0.0:
        return None
    speed = 0.0
    if len(parts) > 6 and parts[6]:
        try:
            speed = float(parts[6])
        except ValueError:
            speed = 0.0
    return Fix(utc, lat, lon, speed)


class Sim7080gHat(Hat):
    name = 'sim7080g'

    def __init__(self, cfg=None):
        Hat.__init__(self, cfg)
        cfg = self.cfg
        self.port = cfg.get('port', '/dev/ttyUSB3')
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
        self._at('AT+CGNSPWR=1', 3.0)
        self._gnss_on = True

    # --- Hat API -----------------------------------------------------
    def power_on(self):
        self.open()
        self._ensure_gnss()
        return True

    def internet_up(self):
        self.open()
        self._at('AT+CGDCONT=1,"IP","%s"' % self.apn, 3.0)
        self._at('AT+CGACT=1,1', 15.0)
        return True

    def read_fixes(self):
        """Yield a Fix every poll cycle; an empty Fix means 'no fix yet'."""
        self.open()
        self._ensure_gnss()
        while True:
            lines = self._at('AT+CGNSINF', 2.0)
            fix = None
            for line in lines:
                fix = parse_cgnsinf(line)
                if fix is not None:
                    break
            yield fix if fix is not None else Fix('', 0.0, 0.0, 0.0)
            time.sleep(self.poll_interval)
