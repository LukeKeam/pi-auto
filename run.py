"""pi-auto runner: read fixes, store them, upload when the network is up.

Config is a JSON file (default ./config.json) written by install.sh:

    {
      "hat": "sim7600x",
      "vehicle_name": "pi-auto",
      "token": "...",
      "url": "https://api.fleet-track.org/gps/",
      "db": "/opt/pi-auto/data.db",
      "upload_interval": 60,
      "hat_config": {"port": "/dev/ttyAMA0", "baud": 115200}
    }

The loop is deliberately dumb: read a fix, write it, occasionally upload.
Everything interesting lives in the hat, the store and the uploader.
"""

import argparse
import json
import os
import sys
import tempfile
import time

from core.store import Store
from core.upload import Uploader
from hats.fake import FakeHat
from hats.sim7080g import Sim7080gHat
from hats.sim7600x import Sim7600xHat

try:
    from version import PROTOCOL_VERSION, __version__
except ImportError:  # running from a checkout without version.py on the path
    PROTOCOL_VERSION = '1'
    __version__ = '0.0.0'

# A fix older than this is reported as stale to the dashboard.
STALE_AFTER = 10.0


def write_latest(path, fix, vehicle, clock_source='gps', demo=False):
    """Publish the current snapshot for the dashboard, atomically.

    The dashboard server reads this file and never touches the modem, so the
    collector stays the only owner of the serial port. os.replace is atomic on
    POSIX and Windows, so a reader never sees a half-written file.
    """
    if not path:
        return
    valid = fix.is_valid() if fix is not None else False
    snap = {
        'timestamp': time.time(),
        'clock_source': clock_source if valid else 'system',
        'vehicle': vehicle,
        'hardware': {
            'gps_fix': valid,
            'obd_connected': False,
            'obd_type': None,
            'satellites': None,
        },
        'obd': {},
        'gps': {
            'lat': fix.latitude if valid else None,
            'lon': fix.longitude if valid else None,
            'speed': fix.speed if valid else None,
            'heading': None,
            'altitude': None,
            'utc': fix.utc if valid else None,
        },
    }
    if demo:
        # Bench testing only: a real unit reports exactly what the HAT
        # measured. Synthetic engine data keeps every card populated so the
        # phone test exercises the whole dashboard rather than a wall of
        # dashes. Never reachable without --demo.
        speed = fix.speed if (valid and fix is not None) else 0.0
        snap['hardware']['satellites'] = 9
        snap['hardware']['obd_connected'] = True
        snap['hardware']['obd_type'] = 'demo'
        snap['obd'] = {
            'speed': round(speed, 1),
            'rpm': int(850 + speed * 26),
            'coolant_temp': 88,
            'intake_temp': 32,
            'fuel_level': 62.0,
            'battery_v': 13.8,
            'engine_load': 28,
        }
    directory = os.path.dirname(os.path.abspath(path))
    try:
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        tmp = path + '.tmp'
        with open(tmp, 'w') as fh:
            json.dump(snap, fh)
        os.replace(tmp, path)
    except OSError as exc:
        # A dashboard that cannot read the file is not worth crashing the
        # collector over.
        print('latest.json write failed: %s' % exc, file=sys.stderr, flush=True)

HATS = {
    'fake': FakeHat,
    'sim7080g': Sim7080gHat,
    'sim7600x': Sim7600xHat,
}

DEFAULT_URL = 'https://api.fleet-track.org/gps/'


def load_config(path):
    if not path or not os.path.exists(path):
        return {}
    with open(path, 'r') as fh:
        return json.load(fh)


def build_hat(cfg):
    name = cfg.get('hat', 'fake')
    cls = HATS.get(name)
    if cls is None:
        raise SystemExit('unknown hat %r (known: %s)'
                         % (name, ', '.join(sorted(HATS))))
    return cls(cfg.get('hat_config') or {})


def main(argv=None):
    ap = argparse.ArgumentParser(description='pi-auto runner')
    ap.add_argument('--config',
                    default=os.environ.get('PI_AUTO_CONFIG', 'config.json'))
    ap.add_argument('--once', action='store_true',
                    help='run one cycle then exit (for testing)')
    ap.add_argument('--demo', action='store_true',
                    help='stream synthetic fixes so the dashboard can be '
                         'tested without hardware (no hardware, no uploads)')
    ap.add_argument('--pair', metavar='CODE',
                    help='redeem a 6-digit pairing code from the dashboard '
                         'and store the returned token in the config file')
    ap.add_argument('--revoke', action='store_true',
                    help='retire every live pairing code for this account')
    ap.add_argument('--version', action='store_true',
                    help='print the agent version and protocol version, then exit')
    ap.add_argument('--tls-renew', action='store_true',
                    help='check/renew the Mode B TLS certificate (ACME DNS-01) '
                         'and exit — wired to a daily systemd timer by install.sh')
    args = ap.parse_args(argv)

    if args.version:
        print('pi-auto %s (protocol %s)' % (__version__, PROTOCOL_VERSION))
        return 0

    cfg = load_config(args.config)

    # Pairing runs before anything else: no HAT, no store, no network loop.
    if args.revoke or args.pair is not None:
        from core import pairing
        try:
            if args.revoke:
                data = pairing.do_revoke(cfg)
                print('revoked %d live pairing code(s)' % data.get('revoked', 0),
                      flush=True)
            else:
                data = pairing.do_pair(cfg, args.pair, args.config)
                print('paired as %r (vehicle id %s); token saved to %s'
                      % (data.get('vehicle_name'), data.get('vehicle_id'),
                         args.config), flush=True)
        except RuntimeError as exc:
            raise SystemExit(str(exc))
        return 0

    # TLS renewal (the daily timer's entry point): issue or renew the Mode B
    # certificate and exit — never runs the collector. ensure_cert() is a no-op
    # while the current cert has > 30 days left, so the timer is cheap.
    if args.tls_renew:
        from core import tls as tls_mod
        if not (cfg.get('tls') or {}).get('enabled', False):
            print('TLS disabled in config — nothing to renew', flush=True)
            return 0
        result = tls_mod.ensure_cert(cfg)
        if result is None:
            print('TLS renewal failed (see messages above)', flush=True)
            return 1
        print('TLS certificate ready at %s' % result[0], flush=True)
        return 0

    if args.demo:
        # The dashboard reads latest.json, so keep publishing to the same
        # path the real collector uses — otherwise the phone would still see
        # the last real (empty) snapshot. The synthetic rows go to a throwaway
        # database and the token is cleared, so nothing invented ever reaches
        # fleet-track.org.
        real_db = cfg.get('db', 'data.db')
        cfg['latest'] = cfg.get('latest') or os.path.join(
            os.path.dirname(os.path.abspath(real_db)), 'latest.json')
        cfg['db'] = cfg.get('demo_db') or os.path.join(
            tempfile.gettempdir(), 'pi-auto-demo.db')
        cfg['hat'] = 'fake'
        cfg['token'] = ''
        cfg['url'] = ''
        hat_cfg = cfg.get('hat_config') or {}
        hat_cfg.setdefault('speed', 16.7)      # ~60 km/h, so the cards move
        cfg['hat_config'] = hat_cfg
        print('demo mode: synthetic fixes, uploads disabled', flush=True)
    hat = build_hat(cfg)
    db_path = cfg.get('db', 'data.db')
    store = Store(db_path)
    vehicle = cfg.get('vehicle_name', 'pi-auto')
    latest_path = cfg.get('latest') or os.path.join(
        os.path.dirname(os.path.abspath(db_path)), 'latest.json')

    # Hardware fingerprint, reported once as telemetry.hardware on the first
    # fix so the dashboard can show each vehicle's model/HAT. The agent
    # version rides along too, so a fielded unit's release is visible in the
    # data without reading server logs. Skipped in demo mode (nothing real to
    # report, and /proc is absent on dev boxes).
    hardware = None
    if not args.demo:
        from core import discovery
        try:
            hardware = discovery.hardware_info(cfg, hat.name)
            hardware['agent'] = __version__
        except Exception as exc:  # discovery must never block first fix
            print('discovery failed: %s' % exc, flush=True)

    uploader = Uploader(
        store,
        token=cfg.get('token', ''),
        url=cfg.get('url', DEFAULT_URL),
        vehicle_name=vehicle,
        hardware=hardware,
    )
    upload_interval = float(cfg.get('upload_interval', 60))
    last_upload = 0.0

    # Mode B: local read-only API on the Pi's LAN (port 8181). The PWA polls
    # it when there is no uplink. Disabled in demo mode so a bench test never
    # binds a port. With a usable TLS cert (Phase 5) the full API moves to
    # HTTPS; plain HTTP then answers /status only.
    local_api = None
    api_cfg = cfg.get('local_api') or {}
    if not args.demo and api_cfg.get('enabled', True):
        from core.local_api import LocalAPI
        tls_cert = None
        try:
            from core import tls as tls_mod
            tls_cert = tls_mod.ensure_cert(cfg)   # no-op while valid
        except Exception as exc:  # TLS must never take the collector down
            print('TLS setup failed: %s' % exc, flush=True)
        local_api = LocalAPI(db_path, cfg, hat_name=hat.name, tls=tls_cert)
        local_api.start()
        if local_api._usable_tls():
            print('pi-auto: local API on port %d (HTTPS on %d)'
                  % (local_api.port, local_api.https_port), flush=True)
        else:
            print('pi-auto: local API on port %d' % local_api.port, flush=True)

    print('pi-auto: hat=%s db=%s vehicle=%s'
          % (hat.name, cfg.get('db', 'data.db'),
             cfg.get('vehicle_name', 'pi-auto')), flush=True)

    try:
        while True:
            try:
                for fix in hat.read_fixes():
                    if fix.is_valid():
                        store.write_fix(fix)
                    # Publish even when there is no fix, so the dashboard can
                    # show "waiting" instead of a frozen last position.
                    write_latest(latest_path, fix, vehicle,
                                 demo=args.demo)
                    now = time.time()
                    if now - last_upload >= upload_interval:
                        try:
                            sent = uploader.run()
                        except Exception as exc:  # network hiccup, keep going
                            print('upload error: %s' % exc, flush=True)
                            # First failure: bring the cellular PDP context up
                            # and retry once. On Wi-Fi this is a no-op that
                            # costs nothing; on the car it is the only thing
                            # that makes the uplink work at all. A second
                            # failure leaves the rows queued.
                            sent = 0
                            try:
                                if hat.internet_up():
                                    sent = uploader.run()
                            except Exception as exc2:
                                print('upload retry failed: %s' % exc2,
                                      flush=True)
                        last_upload = now
                        if sent:
                            print('uploaded %d fix(es)' % sent, flush=True)
                    if args.once:
                        return 0
            except Exception as exc:
                # A serial glitch — modem reset, USB re-enumeration, a port
                # that answers "ready" but returns nothing — must not take the
                # collector down. Close so the next read_fixes() reopens a
                # fresh port instead of reusing the dead handle.
                print('read error: %s (reopening port)' % exc,
                      file=sys.stderr, flush=True)
                try:
                    hat.close()
                except Exception:
                    pass
                time.sleep(2)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print('fatal: %s' % exc, file=sys.stderr, flush=True)
        return 1
    finally:
        try:
            hat.close()
        except Exception:
            pass
        if local_api is not None:
            local_api.stop()
        store.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
