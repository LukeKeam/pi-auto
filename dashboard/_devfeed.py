"""Dev-only: run the dashboard server with a synthetic feed.

    python dashboard/_devfeed.py --port 8444

No modem, no Pi. Useful for working on the PWA from a laptop.
"""
import argparse
import json
import math
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import server as dash  # noqa: E402


def ticker(path, hz=2.0):
    t0 = time.time()
    while True:
        t = time.time() - t0
        snap = {
            'timestamp': time.time(),
            'clock_source': 'gps',
            'vehicle': 'pi-auto4',
            'hardware': {
                'gps_fix': True, 'obd_connected': False,
                'obd_type': None, 'satellites': 9,
            },
            'obd': {},
            'gps': {
                'lat': -27.702125 + t * 0.00002,
                'lon': 153.215356 + t * 0.00003,
                'speed': 55 + 18 * math.sin(t / 6.0),
                'heading': 142.5,
                'altitude': 45.2,
                'utc': '241120120000.000',
            },
        }
        try:
            tmp = path + '.tmp'
            with open(tmp, 'w') as fh:
                json.dump(snap, fh)
            os.replace(tmp, path)
        except OSError:
            pass
        time.sleep(1.0 / hz)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=8444)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--latest', default=os.path.join(HERE, 'latest.json'))
    args = ap.parse_args()

    threading.Thread(target=ticker, args=(args.latest,), daemon=True).start()

    reader = dash.SnapshotReader(args.latest, stale_after=5.0)
    httpd, scheme = dash.build_server(args.host, args.port, None, None, reader, None)
    print('dev feed on %s://%s:%d/' % (scheme, args.host, args.port), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
