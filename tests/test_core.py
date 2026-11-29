"""End-to-end tests for the hat-agnostic core.

FakeHat + a fake HTTP transport: runs anywhere, no hardware, no network,
no credentials.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.store import Store          # noqa: E402
from core.upload import Uploader      # noqa: E402
from hats.base import Fix             # noqa: E402
from hats.fake import FakeHat         # noqa: E402

URL = 'https://api.fleet-track.org/gps/'


def make_store(case):
    """Temp SQLite db, closed and removed at test end (Windows-safe)."""
    fd, path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    store = Store(path)

    def cleanup():
        try:
            store.close()
        except Exception:
            pass
        try:
            os.unlink(path)
        except OSError:
            pass

    case.addCleanup(cleanup)
    return store


class Recorder(object):
    """Fake transport. Records payloads, returns a scripted status."""

    def __init__(self, status=200):
        self.status = status
        self.calls = []

    def __call__(self, url, headers, body):
        self.calls.append(json.loads(body.decode('utf-8')))
        return self.status, b'[]'


class TestStore(unittest.TestCase):
    def test_zero_fix_rejected(self):
        st = make_store(self)
        self.assertIsNone(st.write_fix(Fix('', 0, 0)))
        self.assertEqual(st.count(), 0)

    def test_real_fix_written(self):
        st = make_store(self)
        rid = st.write_fix(Fix('20220607222853.000', -27.702122,
                               153.215115, 1.09))
        self.assertIsNotNone(rid)
        self.assertEqual(st.count(), 1)
        row = st.rows_after('20220607222852.000')[0]
        self.assertAlmostEqual(row[2], -27.702122, places=6)
        self.assertAlmostEqual(row[3], 153.215115, places=6)

    def test_marker_roundtrip(self):
        st = make_store(self)
        self.assertIsNone(st.get_marker())
        st.set_marker('20220607222853.000')
        self.assertEqual(st.get_marker(), '20220607222853.000')


class TestUploader(unittest.TestCase):
    def setUp(self):
        self.store = make_store(self)
        self.transport = Recorder()
        self.up = Uploader(self.store, 'tok', URL, 'pi-auto-small',
                           transport=self.transport)

    def _seed(self, n=3):
        for i in range(n):
            self.store.write_fix(
                Fix('2022060722285%d.000' % i,
                    -27.70 + i * 1e-4, 153.21 + i * 1e-4, 1.0))
        # Queue already initialised: every seeded row is pending.
        self.store.set_marker('')

    def test_uploads_pending_rows(self):
        self._seed(3)
        sent = self.up.run()
        self.assertEqual(sent, 3)
        self.assertEqual(len(self.transport.calls), 1)
        pos = self.transport.calls[0]
        self.assertEqual(len(pos), 3)
        self.assertEqual(pos[0]['vehicle_name'], 'pi-auto-small')
        self.assertEqual(pos[0]['utc'], '2022-06-07 22:28:50')
        self.assertIsInstance(pos[0]['latitude'], float)
        self.assertAlmostEqual(pos[0]['latitude'], -27.70, places=4)

    def test_marker_advances_and_second_run_is_noop(self):
        self._seed(3)
        self.up.run()
        marker = self.store.get_marker()
        self.assertEqual(marker, '20220607222852.000')
        self.assertEqual(self.up.run(), 0)
        self.assertEqual(self.store.get_marker(), marker)

    def test_network_down_keeps_data(self):
        self._seed(2)
        self.up.network_is_up = lambda: False
        self.assertEqual(self.up.run(), 0)
        self.assertEqual(len(self.transport.calls), 0)
        self.assertEqual(self.store.count(), 2)
        self.assertEqual(self.store.get_marker(), '')

    def test_non_2xx_does_not_advance_marker(self):
        self._seed(2)
        self.transport.status = 500
        self.assertEqual(self.up.run(), 0)
        self.assertEqual(self.store.get_marker(), '')
        self.assertEqual(self.store.count(), 2)

    def test_first_run_initialises_marker_and_skips_history(self):
        self._seed(2)
        self.store.conn.execute("DELETE FROM meta")   # no marker at all
        self.store.conn.commit()
        self.assertEqual(self.up.run(), 0)
        self.assertEqual(self.store.get_marker(), '20220607222851.000')

    def test_batches_cover_more_than_one_request(self):
        self._seed(5)
        self.up.batch = 2
        sent = self.up.run()
        self.assertEqual(sent, 5)
        self.assertEqual(len(self.transport.calls), 3)

    def test_payload_precision_survives_float_tails(self):
        # Regression: the field unit's real rows round-tripped from SQLite
        # with tails like -27.660101250000004 / speed 48.10884836475866.
        # The API rejects >9 dp lat/lon and >2 dp speed with a 400, which
        # wedged the queue because non-2xx stops the batch loop silently.
        self.store.write_fix(
            Fix('20261129070314.000',
                -27.660101250000004, 153.06131351666667,
                48.10884836475866))
        self.store.set_marker('')
        sent = self.up.run()
        self.assertEqual(sent, 1)
        item = self.transport.calls[0][0]   # Recorder stores parsed JSON
        for key in ('latitude', 'longitude'):
            decimals = len(str(item[key]).split('.')[1]) if '.' in str(item[key]) else 0
            self.assertLessEqual(decimals, 9,
                                 '%s serialises with %d dp' % (key, decimals))
        self.assertLessEqual(len(str(item['speed']).split('.')[1]), 2)
        self.assertAlmostEqual(item['latitude'], -27.66010125, places=9)
        self.assertAlmostEqual(item['longitude'], 153.061313517, places=9)
        self.assertAlmostEqual(item['speed'], 48.11, places=2)

    def test_truncated_legacy_timestamp_is_padded_not_wedged(self):
        # Regression: a legacy row with a 12-digit timestamp ('202611291012',
        # no seconds) was passed to the API unformatted and rejected with a
        # 400. The uploader treats non-2xx as 'stop, retry next cycle', so
        # that single row wedged the field unit's queue silently.
        self.store.conn.execute(
            "INSERT INTO gps (datetime, latitude, longitude, speed)"
            " VALUES ('202611291012', -27.66, 153.06, 0)")
        self.store.conn.commit()
        self.store.set_marker('')
        sent = self.up.run()
        self.assertEqual(sent, 1)
        item = self.transport.calls[0][0]
        self.assertEqual(item['utc'], '2026-11-29 10:12:00')

    def test_rejection_is_logged_not_silent(self):
        # A rejected batch used to break out of the loop with nothing in the
        # journal. Assert the rejection is reported with its status code.
        import contextlib
        import io
        self._seed(2)
        self.transport.status = 400
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.up.run(), 0)
        self.assertIn('HTTP 400', buf.getvalue())


class TestFakeHat(unittest.TestCase):
    def test_yields_valid_fixes(self):
        hat = FakeHat({'interval': 0})
        gen = hat.read_fixes()
        fixes = [next(gen) for _ in range(5)]
        self.assertEqual(len(fixes), 5)
        for f in fixes:
            self.assertTrue(f.is_valid(), f)
            self.assertNotEqual(f.latitude, 0)
            self.assertNotEqual(f.longitude, 0)

    def test_fixes_are_distinct(self):
        hat = FakeHat({'interval': 0})
        gen = hat.read_fixes()
        fixes = [next(gen) for _ in range(3)]
        coords = {(f.latitude, f.longitude) for f in fixes}
        self.assertGreater(len(coords), 1)


class FlakyHat(object):
    """Raises a serial error on the first read_fixes(), then works.

    Models the real failure seen on the Pi: "device reports readiness to read
    but returned no data", which used to kill the collector and trigger a
    systemd restart loop.
    """

    name = 'flaky'

    def __init__(self, cfg=None):
        self.calls = 0
        self.closes = 0

    def read_fixes(self):
        self.calls += 1
        if self.calls == 1:
            raise OSError('device reports readiness to read but returned no data')
        yield Fix('240101120000.000', -27.5, 153.0, 40.0)

    def internet_up(self):
        return False

    def close(self):
        self.closes += 1


class TestRunnerResilience(unittest.TestCase):
    """A serial glitch must not take the collector down."""

    def test_read_error_reopens_port_and_keeps_running(self):
        import run as runner

        made = []

        def factory(cfg):
            hat = FlakyHat(cfg)
            made.append(hat)
            return hat

        runner.HATS['flaky'] = factory
        self.addCleanup(runner.HATS.pop, 'flaky', None)

        slept = []
        real_sleep = runner.time.sleep
        runner.time.sleep = lambda s: slept.append(s)
        self.addCleanup(setattr, runner.time, 'sleep', real_sleep)

        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, 'data.db')
        cfg_path = os.path.join(tmp, 'config.json')
        with open(cfg_path, 'w') as fh:
            json.dump({'hat': 'flaky', 'db': db, 'vehicle_name': 'test',
                       'upload_interval': 9999}, fh)

        self.assertEqual(runner.main(['--config', cfg_path, '--once']), 0)

        hat = made[0]
        self.assertEqual(hat.calls, 2, 'should retry after the read error')
        self.assertGreaterEqual(hat.closes, 1, 'dead port must be closed')

        store = Store(db)
        try:
            self.assertEqual(store.count(), 1, 'fix after the retry must land')
        finally:
            store.close()

        with open(os.path.join(tmp, 'latest.json')) as fh:
            latest = json.load(fh)
        self.assertAlmostEqual(latest['gps']['lat'], -27.5, places=4)

        shutil.rmtree(tmp, ignore_errors=True)


class TestDemoMode(unittest.TestCase):
    """--demo streams synthetic fixes for the phone test.

    It must publish to the same latest.json the dashboard reads, write its
    rows to a throwaway database, and never send anything to fleet-track.org.
    """

    def test_demo_publishes_latest_without_touching_real_db(self):
        import run as runner

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        real_db = os.path.join(tmp, 'data.db')
        demo_db = os.path.join(tmp, 'demo.db')
        latest = os.path.join(tmp, 'latest.json')
        cfg_path = os.path.join(tmp, 'config.json')
        with open(cfg_path, 'w') as fh:
            json.dump({'hat': 'sim7600x', 'db': real_db, 'demo_db': demo_db,
                       'latest': latest, 'vehicle_name': 'demo-test',
                       'token': 'must-not-be-used', 'upload_interval': 1}, fh)

        self.assertEqual(
            runner.main(['--config', cfg_path, '--demo', '--once']), 0)

        with open(latest) as fh:
            snap = json.load(fh)
        self.assertTrue(snap['hardware']['gps_fix'])
        self.assertAlmostEqual(snap['gps']['lat'], -27.702122, places=5)

        self.assertFalse(os.path.exists(real_db),
                         'the real database must be untouched')

        # Demo mode also fills the engine fields so the phone test shows a
        # complete dashboard, not a wall of dashes.
        self.assertEqual(snap['hardware']['obd_type'], 'demo')
        self.assertGreater(snap['obd']['speed'], 0)
        self.assertGreater(snap['obd']['rpm'], 0)
        self.assertIsNotNone(snap['hardware']['satellites'])

        store = Store(demo_db)
        try:
            self.assertEqual(store.count(), 1)
        finally:
            store.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
