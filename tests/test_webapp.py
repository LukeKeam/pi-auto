"""Smoke tests for the webapp/ PWA build (no browser needed).

Full parity (both modes rendering live data) is verified with a real
browser against tests/webapp_stubs.py — see docs/api-contract.md,
"Endpoints the PWA uses". These tests keep the build self-consistent in CI:
every file the manifest and service worker reference exists, the JSON parses,
and the script still speaks the wire contract.
"""
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WEBAPP = os.path.normpath(os.path.join(HERE, '..', 'webapp'))


def read(name):
    with open(os.path.join(WEBAPP, name), encoding='utf-8') as f:
        return f.read()


class WebappBuildTest(unittest.TestCase):

    def test_shell_files_exist(self):
        for name in ('index.html', 'assets/app.js', 'assets/cluster.css',
                     'config.json', 'manifest.webmanifest', 'sw.js'):
            self.assertTrue(
                os.path.isfile(os.path.join(WEBAPP, name)),
                'missing webapp file: %s' % name)

    def test_config_json_parses_and_has_no_token(self):
        cfg = json.loads(read('config.json'))
        self.assertIn('server', cfg)
        # the build ships without credentials — tokens come from --pair or
        # the settings sheet, never from the repo
        self.assertNotIn('token', cfg)

    def test_manifest_is_valid_and_icons_resolve(self):
        man = json.loads(read('manifest.webmanifest'))
        for key in ('name', 'short_name', 'start_url', 'display', 'icons'):
            self.assertIn(key, man)
        self.assertEqual(man['display'], 'standalone')
        for icon in man['icons']:
            path = os.path.normpath(os.path.join(WEBAPP, icon['src'].lstrip('./')))
            self.assertTrue(
                os.path.isfile(path),
                'manifest icon missing on disk: %s' % icon['src'])

    def test_index_references_shell_and_registers_sw(self):
        html = read('index.html')
        for ref in ('assets/app.js', 'assets/cluster.css', 'manifest.webmanifest'):
            self.assertIn(ref, html)
        # the service worker is registered from app.js (relative path so the
        # build works at a root or under /pwa/)
        js = read('assets/app.js')
        self.assertIn('./sw.js', js)

    def test_sw_caches_shell_but_never_data(self):
        sw = read('sw.js')
        for url in ('./index.html', './assets/app.js', './assets/cluster.css'):
            self.assertIn(url, sw)
        # data endpoints must never appear in the cache list
        for banned in ('/gps/', '/latest', '/status'):
            self.assertNotIn("'%s'" % banned, sw.replace(' ', ''))

    def test_app_speaks_the_wire_contract(self):
        js = read('assets/app.js')
        # Mode A: token auth + legacy User vehicle header (frozen contract)
        self.assertIn("'Authorization': 'Token '", js)
        self.assertIn("headers['User'] = cfg.vehicle", js)
        self.assertIn('/gps/', js)
        # Mode B: the Pi's local read-only API
        self.assertIn('/latest?n=60', js)
        # pairing endpoint
        self.assertIn('/api/v1/pair/', js)
        # freshness label — "a speedo without an age indicator is a lie"
        self.assertIn('updated ', js)

    def test_no_baked_absolute_api_urls(self):
        """The same build must run against cloud and LAN: no hardcoded host
        in the request-making code except the overridable default constant.
        (index.html's input placeholders are user-facing examples, not calls.)"""
        for name in ('assets/app.js', 'sw.js'):
            text = read(name)
            hosts = re.findall(r'https?://[a-z0-9.-]+', text)
            allowed = [h for h in hosts if h.startswith('https://api.fleet-track.org')]
            self.assertEqual(hosts, allowed,
                             '%s contains unexpected absolute URLs: %s' % (name, hosts))

    def test_settings_validation_never_blocks_cancel_or_other_mode(self):
        """Regression: a `required` field in the *other* mode silently blocks
        both Save and Cancel (constraint validation skips no hidden rows in
        every engine we trust). Cancel must carry formnovalidate, and the
        mode switch must toggle `required`, not just visibility."""
        html = read('index.html')
        m = re.search(r'<button value="cancel"[^>]*>', html)
        self.assertIsNotNone(m, 'cancel button missing from settings sheet')
        tag = m.group(0) if m else ''
        self.assertIn('formnovalidate', tag)
        js = read('assets/app.js')
        self.assertIn("form.server.required = !local", js)
        self.assertIn("form.localBase.required = local", js)


if __name__ == '__main__':
    unittest.main()
