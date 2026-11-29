# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for core/tls.py (Phase 5: local TLS, ACME DNS-01).

No network is touched: the ACME client is exercised against a stubbed
_http() and every crypto primitive is delegated to the system openssl,
so the suite runs on any box with openssl (Debian/RPi OS always have it).
"""

import base64
import json
import os
import shutil
import ssl
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import tls  # noqa: E402
from core.local_api import LocalAPI  # noqa: E402
from core.store import Store  # noqa: E402


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


class DigestTest(unittest.TestCase):

    def test_challenge_digest_known_vector(self):
        # b64url(sha256("ATPHjBq7mR5X.NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs"))
        self.assertEqual(
            tls.challenge_digest('ATPHjBq7mR5X',
                                 'NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs'),
            '-3yMD8W2jZIjiHOCWDjhTS2nPWtvRc2CiLJoWpHp0Uk')

    def test_challenge_digest_is_unpadded_base64url(self):
        out = tls.challenge_digest('tok', 'thumb')
        self.assertEqual(len(out), 43)          # 32 sha256 bytes -> 43 b64url
        self.assertNotIn('=', out)


class ThumbprintTest(unittest.TestCase):

    def test_rfc7638_section_3_1_rsa_vector(self):
        # The canonical JSON of this JWK is byte-identical to the octet dump
        # in RFC 7638 section 3.1, so the digest must match the RFC's.
        jwk = {
            'e': 'AQAB',
            'kty': 'RSA',
            'n': ('0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbb'
                  'fAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjBZCiFV4n3ok'
                  'njhMstn64tZ_2W-5JsGY4Hc5n9yBXArwl93lqt7_RN5w6Cf0h4QyQ5v'
                  '-65YGjQR0_FDW2QvzqY368QQMicAtaSqzs8KJZgnYb9c7d0zgdAZHzu'
                  '6qMQvRL5hajrn1n91CbOpbISD08qNLyrdkt-bFTWhAI4vMQFh6WeZu0'
                  'fM4lFd2NcRwr3XPksINHaQ-G_xBniIqbw0Ls1jF44-csFCur-kEgU8a'
                  'wapJzKnqDKgw'),
        }
        self.assertEqual(
            tls.jwk_thumbprint(jwk),
            'NzbLsXh8uDCcd-6MNwXF4W_7noWXFZAfHkxZsRGC9Xs')


class OpenSSLTest(unittest.TestCase):

    def setUp(self):
        if shutil.which('openssl') is None:
            self.skipTest('openssl not available on this host')
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-tls-')
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_gen_key_and_jwk_roundtrip(self):
        key = os.path.join(self.dir, 'acct.key')
        tls._gen_key(key)
        self.assertTrue(os.path.exists(key))
        jwk = tls._rsa_jwk(key)
        self.assertEqual(jwk['kty'], 'RSA')
        self.assertEqual(jwk['e'], _b64url(b'\x01\x00\x01'))   # 65537
        self.assertGreater(len(jwk['n']), 200)                 # ~2048 bits

    def test_sign_rs256_is_deterministic_and_256_bytes(self):
        key = os.path.join(self.dir, 'acct.key')
        tls._gen_key(key)
        sig1 = tls.sign_rs256(key, b'protected.payload')
        sig2 = tls.sign_rs256(key, b'protected.payload')
        other = tls.sign_rs256(key, b'protected.OTHER')
        self.assertEqual(len(sig1), 256)     # RSA-2048 signature
        self.assertEqual(sig1, sig2)         # PKCS#1 v1.5 is deterministic
        self.assertNotEqual(sig1, other)

    def test_self_signed_cert_has_sans_and_is_valid(self):
        cert = os.path.join(self.dir, 'cert.pem')
        key = os.path.join(self.dir, 'key.pem')
        tls.self_signed(cert, key, 'abc123.pi.fleet-track.org', ['abc123'])
        self.assertTrue(tls.cert_valid_for(cert))
        self.assertFalse(tls.cert_valid_for(os.path.join(self.dir, 'nope')))
        text = tls._openssl('x509', '-in', cert, '-noout', '-text').decode()
        self.assertIn('CN=abc123.pi.fleet-track.org', text)
        self.assertIn('DNS:abc123.pi.fleet-track.org', text)
        self.assertIn('DNS:abc123', text)


class EnsureCertTest(unittest.TestCase):

    def setUp(self):
        if shutil.which('openssl') is None:
            self.skipTest('openssl not available on this host')
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-tls-')

    def tearDown(self):
        self._tmp.cleanup()

    def test_disabled_returns_none(self):
        self.assertIsNone(tls.ensure_cert({}))
        self.assertIsNone(tls.ensure_cert({'tls': {'enabled': False}}))

    def test_enabled_without_acme_or_selfsigned_returns_none(self):
        cfg = {'tls': {'enabled': True, 'device_name': 'abc123',
                       'dir': self._tmp.name}}
        self.assertIsNone(tls.ensure_cert(cfg))

    def test_self_signed_fallback_writes_usable_cert(self):
        cfg = {'tls': {'enabled': True, 'self_signed': True,
                       'device_name': 'abc123',
                       'dir': os.path.join(self._tmp.name, 'tls')}}
        result = tls.ensure_cert(cfg)
        self.assertIsNotNone(result)
        cert, key = result
        self.assertTrue(tls.cert_valid_for(cert))
        # Second call is a no-op on the same files (still valid).
        again = tls.ensure_cert(cfg)
        self.assertEqual(again, (cert, key))


class AcmeJwsTest(unittest.TestCase):
    """Exercise the JWS assembly offline: stub _http, inspect every POST."""

    def setUp(self):
        if shutil.which('openssl') is None:
            self.skipTest('openssl not available on this host')
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-tls-')
        self.account_key = os.path.join(self._tmp.name, 'account.key')
        self.client = tls.AcmeClient(
            'https://acme.example/directory', self.account_key,
            contact='ops@example.com')
        self.posted = []          # (url, jws_dict)
        self.client.directory = {
            'newNonce': 'https://acme.example/nonce',
            'newAccount': 'https://acme.example/acct',
            'newOrder': 'https://acme.example/order',
        }

    def tearDown(self):
        self._tmp.cleanup()

    def _stub_http(self):
        def fake_http(method, url, body=None):
            if method == 'HEAD':
                return {}, 'nonce-1', None
            if method == 'GET':
                return {'status': 'valid'}, 'nonce-2', None
            if method == 'POST':
                jws = json.loads(body.decode())
                self.posted.append((url, jws))
                if url.endswith('/acct'):
                    return {}, 'nonce-3', 'https://acme.example/acct/1'
                if url.endswith('/order'):
                    return {'status': 'pending',
                            'finalize': 'https://acme.example/order/finalize',
                            'url': 'https://acme.example/order/1'}, \
                        'nonce-4', None
                if '/challenge/' in url:
                    return {}, 'nonce-5', None
                return {}, 'nonce-6', None
            raise AssertionError('unexpected method %s' % method)
        self.client._http = fake_http

    def _decode(self, jws):
        protected = json.loads(base64.urlsafe_b64decode(
            jws['protected'] + '=' * (-len(jws['protected']) % 4)))
        payload = base64.urlsafe_b64decode(
            jws['payload'] + '=' * (-len(jws['payload']) % 4))
        return protected, payload

    def test_new_account_jws_carries_jwk_and_signs_its_own_input(self):
        self._stub_http()
        self.client.register()
        url, jws = self.posted[0]
        self.assertEqual(url, 'https://acme.example/acct')
        protected, payload = self._decode(jws)
        self.assertEqual(protected['alg'], 'RS256')
        self.assertEqual(protected['nonce'], 'nonce-1')
        self.assertIn('jwk', protected)          # first post: no kid yet
        self.assertNotIn('kid', protected)
        self.assertEqual(protected['jwk']['kty'], 'RSA')
        body = json.loads(payload)
        self.assertTrue(body['termsOfServiceAgreed'])
        self.assertEqual(body['contact'], ['mailto:ops@example.com'])
        # The signature must be a valid RS256 over exactly protected.payload.
        signing_input = (jws['protected'] + '.' + jws['payload']).encode()
        self.assertEqual(jws['signature'], _b64url(
            tls.sign_rs256(self.account_key, signing_input)))
        # newAccount's Location header became the kid for later posts.
        self.assertEqual(self.client.kid, 'https://acme.example/acct/1')

    def test_order_jws_uses_kid_and_null_payload_for_empty_bodies(self):
        self._stub_http()
        self.client.register()
        order = self.client.order_for('abc123.pi.fleet-track.org')
        url, jws = self.posted[1]
        protected, payload = self._decode(jws)
        self.assertEqual(protected['kid'], 'https://acme.example/acct/1')
        self.assertNotIn('jwk', protected)
        body = json.loads(payload)
        self.assertEqual(body['identifiers'], [{
            'type': 'dns', 'value': 'abc123.pi.fleet-track.org'}])
        # Challenge execution posts an empty object -> payload "null"
        # (RFC 8555 section 7.2.3).
        self.client._post('https://acme.example/challenge/9', None)
        _, ch_jws = self.posted[2]
        _, ch_payload = self._decode(ch_jws)
        self.assertEqual(ch_payload, b'null')

    def test_bad_nonce_retries_once(self):
        calls = {'n': 0}

        def fake_http(method, url, body=None):
            if method == 'HEAD':
                return {}, 'nonce-1', None
            if method == 'POST' and url.endswith('/order'):
                calls['n'] += 1
                if calls['n'] == 1:
                    raise tls.AcmeHttpError(
                        400, {'type': 'urn:ietf:params:acme:error:badNonce'},
                        nonce='nonce-fresh')
                return {'status': 'pending',
                        'finalize': 'https://acme.example/order/finalize'}, \
                    'nonce-7', None
            raise AssertionError('unexpected %s %s' % (method, url))
        self.client._http = fake_http
        order = self.client.order_for('abc123.pi.fleet-track.org')
        self.assertEqual(calls['n'], 2)          # retried with the fresh nonce
        self.assertIn('finalize', order)


class LocalApiTlsTest(unittest.TestCase):
    """With a cert present: HTTPS serves the full API, HTTP only /status."""

    def setUp(self):
        if shutil.which('openssl') is None:
            self.skipTest('openssl not available on this host')
        self._tmp = tempfile.TemporaryDirectory(prefix='pi-auto-tls-')
        self.db_path = os.path.join(self._tmp.name, 'data.db')
        self.store = Store(self.db_path)

        class Fix(object):
            def __init__(self, utc, lat, lon, speed):
                self.utc, self.latitude = utc, lat
                self.longitude, self.speed = lon, speed
                self.move_stop = self.move_start = self.alert = 0

            def is_valid(self):
                return True

        for i in range(3):
            self.store.write_fix(Fix('2026-11-29 05:0%d:00' % i,
                                      -27.4 + i, 153.0 + i, 10.0 + i))
        cert = os.path.join(self._tmp.name, 'cert.pem')
        key = os.path.join(self._tmp.name, 'key.pem')
        tls.self_signed(cert, key, 'abc123.pi.fleet-track.org')
        self.cfg = {'vehicle_name': 'Hilux', 'db': self.db_path,
                    'local_api': {'port': 0},
                    'tls': {'enabled': True, 'https_port': 0}}
        self.api = LocalAPI(self.db_path, self.cfg, hat_name='sim7600x',
                            tls=(cert, key))
        self.api.start()
        self.http_port = self.api._server.server_address[1]
        self.https_port = self.api._https_server.server_address[1]

    def tearDown(self):
        self.api.stop()
        self.store.close()
        self._tmp.cleanup()

    def _get(self, url):
        ctx = ssl._create_unverified_context() if url.startswith('https') \
            else None
        try:
            with urllib.request.urlopen(url, timeout=5, context=ctx) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            data = exc.read()
            exc.close()
            return exc.code, json.loads(data)

    def test_https_serves_full_api(self):
        status, body = self._get('https://127.0.0.1:%d/status' % self.https_port)
        self.assertEqual(status, 200)
        self.assertTrue(body['tls'])
        self.assertEqual(body['rows_total'], 3)
        status, rows = self._get(
            'https://127.0.0.1:%d/latest?n=2' % self.https_port)
        self.assertEqual(status, 200)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['utc'], '2026-11-29 05:02:00')

    def test_http_is_restricted_to_status(self):
        status, body = self._get('http://127.0.0.1:%d/status' % self.http_port)
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        status, body = self._get('http://127.0.0.1:%d/latest' % self.http_port)
        self.assertEqual(status, 404)
        self.assertEqual(body['error'], 'moved to https')
        self.assertEqual(body['https_port'], self.https_port)


if __name__ == '__main__':
    unittest.main()
