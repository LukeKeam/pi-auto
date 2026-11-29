# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the pairing client (core/pairing.py).

The network is faked by swapping pairing._post; the config file is a real
temp file so write_token's atomic replace + 0600 are exercised for real.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import pairing  # noqa: E402


class PairingClientTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pi-auto-pair-')
        self.cfg_path = os.path.join(self.tmp.name, 'config.json')
        with open(self.cfg_path, 'w', encoding='utf-8') as f:
            json.dump({
                'hat': 'sim7600x',
                'vehicle_name': 'Hilux',
                'url': 'https://api.fleet-track.org/gps/',
                'token': '',
                'db': os.path.join(self.tmp.name, 'data.db'),
            }, f)
        self.calls = []
        self._orig_post = pairing._post

        def fake_post(url, payload, timeout=30):
            self.calls.append((url, payload))
            if 'token' in payload:  # revoke path
                return {'ok': True, 'revoked': 1}
            return {'token': 'tok-secret-123', 'vehicle_id': 7,
                    'vehicle_name': 'Hilux',
                    'server': 'https://api.fleet-track.org'}

        pairing._post = fake_post

    def tearDown(self):
        pairing._post = self._orig_post
        self.tmp.cleanup()

    def test_pair_writes_token_and_preserves_other_keys(self):
        with open(self.cfg_path, encoding='utf-8') as f:
            cfg = json.load(f)
        data = pairing.do_pair(cfg, '482913', self.cfg_path)
        self.assertEqual(data['vehicle_id'], 7)
        with open(self.cfg_path, encoding='utf-8') as f:
            saved = json.load(f)
        self.assertEqual(saved['token'], 'tok-secret-123')
        self.assertEqual(saved['vehicle_name'], 'Hilux')   # untouched
        self.assertEqual(saved['hat'], 'sim7600x')         # untouched
        if os.name != 'nt':  # Windows only honours the read-only bit
            self.assertEqual(os.stat(self.cfg_path).st_mode & 0o777, 0o600)

    def test_pair_posts_fingerprint_to_derived_url(self):
        with open(self.cfg_path, encoding='utf-8') as f:
            cfg = json.load(f)
        pairing.do_pair(cfg, '482913', self.cfg_path)
        url, payload = self.calls[0]
        self.assertEqual(url, 'https://api.fleet-track.org/api/v1/pair/')
        self.assertEqual(payload['code'], '482913')
        self.assertEqual(payload['hat'], 'sim7600x')
        self.assertEqual(payload['name'], 'Hilux')
        self.assertIn('agent_version', payload)
        self.assertIn('model', payload)

    def test_pair_url_variants(self):
        self.assertEqual(
            pairing.pair_url({'url': 'https://api.fleet-track.org/gps/'}),
            'https://api.fleet-track.org/api/v1/pair/')
        self.assertEqual(
            pairing.pair_url({'url': 'http://localhost:8090/api/v1/gps/'}),
            'http://localhost:8090/api/v1/pair/')
        self.assertEqual(pairing.pair_url({}),
                         'https://api.fleet-track.org/api/v1/pair/')

    def test_revoke_posts_the_current_token(self):
        with open(self.cfg_path, encoding='utf-8') as f:
            cfg = json.load(f)
        cfg['token'] = 'existing-token'
        data = pairing.do_revoke(cfg)
        self.assertEqual(data.get('ok'), True)
        url, payload = self.calls[0]
        self.assertEqual(payload, {'token': 'existing-token'})

    def test_revoke_without_token_raises(self):
        with open(self.cfg_path, encoding='utf-8') as f:
            cfg = json.load(f)
        with self.assertRaises(RuntimeError):
            pairing.do_revoke(cfg)

    def test_http_error_surfaces_server_detail(self):
        import io
        import urllib.error
        import urllib.request
        # Let the REAL _post handle the error: fake only the socket layer.
        real_urlopen = urllib.request.urlopen
        pairing._post = self._orig_post

        def fake_urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 429, 'rate limited', {},
                io.BytesIO(b'{"detail": "rate limited"}'))

        urllib.request.urlopen = fake_urlopen
        try:
            with open(self.cfg_path, encoding='utf-8') as f:
                cfg = json.load(f)
            with self.assertRaises(RuntimeError) as ctx:
                pairing.do_pair(cfg, '482913', self.cfg_path)
            self.assertIn('rate limited', str(ctx.exception))
        finally:
            urllib.request.urlopen = real_urlopen


if __name__ == '__main__':
    unittest.main()
