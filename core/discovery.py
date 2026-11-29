"""Passive hardware discovery — what is this Pi, and what is plugged in?

The fingerprint is reported to fleet-track.org as ``telemetry.hardware``
on the first fix (and at pairing time), so the dashboard can show each
vehicle's model / HAT / dongles without anyone typing it in.

Rules:
  * Standard library only — no lsusb/i2cdetect/mmcli dependencies.
  * Passive: reads /proc and /sys files, never talks to a device. The
    collector is the sole owner of every serial port.
  * Never raises: on a non-Linux dev box (or a stripped OS image) every
    source degrades to empty and the caller still gets a usable dict.
"""

import os

try:
    from devices import discover_all
except ImportError:  # devices/ is optional for the core
    def discover_all(cfg):
        return {}


def _read(path):
    try:
        with open(path, 'rb') as f:
            return f.read()
    except OSError:
        return None


def pi_model():
    """'Raspberry Pi 4 Model B Rev 1.5' or '' off a Pi."""
    raw = _read('/proc/device-tree/model')
    if not raw:
        return ''
    return raw.split(b'\x00')[0].decode('utf-8', 'replace').strip()


def hat_eeprom():
    """The official HAT EEPROM block, or None when no HAT is present."""
    out = {}
    for key in ('vendor', 'product', 'uuid'):
        raw = _read('/proc/device-tree/hat/' + key)
        if raw is not None:
            out[key] = raw.decode('utf-8', 'replace').strip()
    return out or None


def usb_devices(base='/sys/bus/usb/devices'):
    """VID:PID pairs from sysfs (root hubs are filtered out)."""
    devices = []
    try:
        names = os.listdir(base)
    except OSError:
        return devices
    for name in sorted(names):
        d = os.path.join(base, name)
        vid = _read(os.path.join(d, 'idVendor'))
        pid = _read(os.path.join(d, 'idProduct'))
        if not vid or not pid:
            continue
        vid = vid.decode('ascii', 'replace').strip()
        pid = pid.decode('ascii', 'replace').strip()
        if vid == 'ffff' or pid == 'ffff':  # root hub
            continue
        product = _read(os.path.join(d, 'product'))
        devices.append({
            'vid': vid,
            'pid': pid,
            'product': (product.decode('utf-8', 'replace').strip()
                        if product else None),
        })
    return devices


def serial_by_id(base='/dev/serial/by-id'):
    """Human-readable names of every USB serial device."""
    try:
        return sorted(n for n in os.listdir(base)
                      if not n.startswith('.'))
    except OSError:
        return []


def hardware_info(cfg, hat_name):
    """The full fingerprint. Always returns a dict; never raises."""
    info = {'hat': hat_name}
    model = pi_model()
    if model:
        info['pi_model'] = model
    eeprom = hat_eeprom()
    if eeprom:
        info['hat_eeprom'] = eeprom
    usb = usb_devices()
    if usb:
        info['usb'] = usb
    by_id = serial_by_id()
    if by_id:
        info['serial_by_id'] = by_id
    devices = discover_all(cfg)
    if devices:
        info['devices'] = devices
    return info
