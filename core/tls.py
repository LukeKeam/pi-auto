"""Local TLS for the Mode B cluster (Phase 5).

Lets a Pi serve its local API over HTTPS with a *real* certificate issued
by ACME DNS-01 — no port forward, no inbound firewall hole: the challenge
is a TXT record under the domain you already own (``*.pi.fleet-track.org``),
set through your DNS provider's API (or by hand in ``manual`` mode).

Standard library only; cryptography is delegated to the ``openssl`` binary
that ships with every Debian/Raspberry Pi OS image:

* account + server keys, CSR, self-signed fallback  -> openssl subprocesses
* HTTP/HTTPS                                        -> urllib / ssl

Certificate lifecycle (``ensure_cert``):

1. A cert with > 30 days left is used as-is (checked with
   ``openssl x509 -checkend`` — no date parsing).
2. Otherwise a new one is issued via DNS-01 against the configured ACME
   directory (Let's Encrypt by default).
3. If issuance fails and ``tls.self_signed`` is true, a self-signed cert
   keeps Mode B working — with the browser warning that comes with it.

DNS providers: ``manual`` prints the TXT record to add and lets the CA's
own retries do the waiting; ``cloudflare`` is a reference provider
(token + zone id from config). Add your own by writing a small function
with the same two-method shape (``set(name, digest)`` / ``clear(name)``)
and naming it in ``tls.dns_provider``.

Renewal: ``run.py --tls-renew`` (wired to a daily systemd timer by
install.sh) re-runs ensure_cert, which only acts when < 30 days remain.
"""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

try:
    from version import __version__
except ImportError:
    __version__ = '0.0.0'

DEFAULT_DIR = '/etc/pi-auto/tls'
RENEW_AFTER_S = 30 * 24 * 3600          # renew with < 30 days left
LE_STAGING = 'https://acme-staging-v02.api.letsencrypt.org/directory'
LE_PROD = 'https://acme-v02.api.letsencrypt.org/directory'


class TlsError(RuntimeError):
    pass


class AcmeHttpError(Exception):
    """ACME 4xx with the parsed body + nonce/location headers kept."""

    def __init__(self, code, body, nonce=None, location=None):
        super(AcmeHttpError, self).__init__('HTTP %d' % code)
        self.code = code
        self.body = body
        self.nonce = nonce
        self.location = location


# ----------------------------------------------------------------- helpers
def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def challenge_digest(token, jwk_thumbprint):
    """DNS-01 digest: base64url(sha256(token + '.' + thumbprint))."""
    key_authorization = '%s.%s' % (token, jwk_thumbprint)
    return _b64url(hashlib.sha256(key_authorization.encode('ascii')).digest())


def _openssl(*args):
    """Run an openssl subcommand; raise TlsError with stderr on failure."""
    try:
        proc = subprocess.run(['openssl'] + list(args),
                              capture_output=True, timeout=60)
    except FileNotFoundError:
        raise TlsError('openssl not found — install it (apt-get install openssl)')
    except subprocess.TimeoutExpired:
        raise TlsError('openssl %s timed out' % args[0])
    if proc.returncode != 0:
        raise TlsError('openssl %s failed: %s'
                       % (args[0], proc.stderr.decode('utf-8', 'replace').strip()))
    return proc.stdout


def _gen_key(path, bits=2048):
    """Generate an RSA key (PEM) at path; 0600."""
    fd, tmp = tempfile.mkstemp(suffix='.key')
    os.close(fd)
    os.unlink(tmp)
    _openssl('genpkey', '-algorithm', 'RSA',
             '-pkeyopt', 'rsa_keygen_bits:%d' % bits, '-out', tmp)
    os.chmod(tmp, 0o600)
    shutil.move(tmp, path)


def _rsa_jwk(key_path):
    """Extract {e, kty, n} from a PEM RSA key for the ACME JWK."""
    pub = _openssl('rsa', '-in', key_path, '-pubout')
    fd, pub_name = tempfile.mkstemp(suffix='.pub')
    with os.fdopen(fd, 'wb') as fh:
        fh.write(pub)
    try:
        text = _openssl('pkey', '-in', pub_name, '-pubin',
                        '-noout', '-text').decode()
    finally:
        os.unlink(pub_name)
    # openssl -text layout: "Modulus:" on its own line, then indented
    # colon-separated hex lines until "Exponent: 65537 (0x10001)".
    modulus_hex = []
    exponent = None
    in_modulus = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('Modulus'):
            in_modulus = True
            continue
        if in_modulus:
            if re.fullmatch(r'(?:[0-9a-fA-F]{2}:)*[0-9a-fA-F]{2}:?', stripped):
                modulus_hex.append(stripped.replace(':', ''))
            else:
                in_modulus = False
        if stripped.startswith('Exponent'):
            exponent = int(stripped.split(':')[1].split('(')[0].strip())
    if not modulus_hex or exponent is None:
        raise TlsError('could not parse the RSA public key')
    modulus = int(''.join(modulus_hex), 16)
    n_bytes = modulus.to_bytes((modulus.bit_length() + 7) // 8, 'big')
    e_bytes = exponent.to_bytes((exponent.bit_length() + 7) // 8, 'big')
    return {'e': _b64url(e_bytes), 'kty': 'RSA', 'n': _b64url(n_bytes)}


def jwk_thumbprint(jwk):
    """RFC 7638 thumbprint over the canonical (sorted-key) JWK."""
    canonical = json.dumps({'e': jwk['e'], 'kty': jwk['kty'], 'n': jwk['n']},
                           separators=(',', ':')).encode('ascii')
    return _b64url(hashlib.sha256(canonical).digest())


def sign_rs256(key_path, signing_input):
    """Deterministic PKCS#1 v1.5 SHA-256 signature (RS256) via openssl."""
    fd, in_name = tempfile.mkstemp(suffix='.sig_in')
    with os.fdopen(fd, 'wb') as fh:
        fh.write(signing_input)
    try:
        return _openssl('dgst', '-sha256', '-sign', key_path, in_name)
    finally:
        os.unlink(in_name)


# ------------------------------------------------------------------ ACME
class AcmeClient(object):
    """Minimal RFC 8555 client: enough for DNS-01 on one identifier."""

    def __init__(self, directory_url, account_key_path, contact=''):
        self.directory_url = directory_url
        self.account_key_path = account_key_path
        self.contact = contact
        if not os.path.exists(account_key_path):
            _gen_key(account_key_path)
        self.jwk = _rsa_jwk(account_key_path)
        self.thumbprint = jwk_thumbprint(self.jwk)
        self.kid = None          # account URI; set after newAccount
        self.directory = None    # set by load_directory()
        self._nonce = None

    def _http(self, method, url, body=None):
        """(json_body, replay_nonce, location); raises AcmeHttpError on 4xx."""
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header('User-Agent', 'pi-auto/%s' % __version__)
        if body is not None:
            req.add_header('Content-Type', 'application/jose+json')
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
                return (json.loads(data.decode('utf-8')) if data else {},
                        resp.headers.get('Replay-Nonce'),
                        resp.headers.get('Location'))
        except urllib.error.HTTPError as exc:
            data = exc.read().decode('utf-8', 'replace')
            try:
                parsed = json.loads(data) if data else {}
            except ValueError:
                parsed = {'raw': data}
            raise AcmeHttpError(exc.code, parsed,
                                exc.headers.get('Replay-Nonce'),
                                exc.headers.get('Location'))

    def _dir(self, name):
        if not self.directory:
            raise TlsError('call load_directory() before ACME operations')
        return self.directory[name]

    def load_directory(self):
        self.directory, _, _ = self._http('GET', self.directory_url)
        return self.directory

    def _get_nonce(self):
        if not self._nonce:
            try:
                _, nonce, _ = self._http('HEAD', self._dir('newNonce'))
            except AcmeHttpError as exc:  # 405/403 both carry the nonce
                nonce = exc.nonce
            self._nonce = nonce
        if not self._nonce:
            raise TlsError('ACME server sent no Replay-Nonce')

    def _post(self, url, payload):
        """JWS POST with one retry on a stale nonce (the standard failure)."""
        last_error = None
        for attempt in range(2):
            self._get_nonce()
            protected = {'alg': 'RS256', 'nonce': self._nonce, 'url': url}
            if self.kid:
                protected['kid'] = self.kid
            else:
                protected['jwk'] = self.jwk
            protected_b64 = _b64url(
                json.dumps(protected, separators=(',', ':')).encode())
            # RFC 8555 §7.2.3: an empty object body is the payload "null".
            payload_b64 = (_b64url(b'null') if payload is None else
                           _b64url(json.dumps(payload,
                                              separators=(',', ':')).encode()))
            jws = {
                'protected': protected_b64,
                'payload': payload_b64,
                'signature': _b64url(sign_rs256(
                    self.account_key_path,
                    (protected_b64 + '.' + payload_b64).encode())),
            }
            try:
                body, nonce, location = self._http(
                    'POST', url, json.dumps(jws).encode('utf-8'))
                self._nonce = nonce
                return body, location
            except AcmeHttpError as exc:
                last_error = exc
                if exc.code == 400 and attempt == 0 and (
                        'badNonce' in json.dumps(exc.body) or
                        'fresh nonce' in json.dumps(exc.body).lower()):
                    self._nonce = exc.nonce
                    continue
                raise TlsError('ACME POST %s -> HTTP %d: %s'
                               % (url, exc.code, json.dumps(exc.body)))
        raise TlsError('ACME POST %s failed twice: %r' % (url, last_error))

    def register(self):
        body, location = self._post(self._dir('newAccount'), {
            'termsOfServiceAgreed': True,
            'contact': ['mailto:%s' % self.contact] if self.contact else [],
        })
        # The account URI arrives in the Location header (201 or 200).
        self.kid = location or body.get('key', {}).get('uri')
        if not self.kid:
            raise TlsError('ACME newAccount returned no account URI')
        return body

    def order_for(self, common_name):
        body, _ = self._post(self._dir('newOrder'), {
            'identifiers': [{'type': 'dns', 'value': common_name}],
        })
        return body

    def get(self, url):
        body, _, _ = self._http('GET', url)
        return body

    def finalize(self, order, csr_b64url):
        body, _ = self._post(order['finalize'], {'csr': csr_b64url})
        return body

    def download_cert(self, url):
        req = urllib.request.Request(url)
        req.add_header('User-Agent', 'pi-auto/%s' % __version__)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()


def _csr_der(server_key_path, common_name, san_names):
    """DER CSR via openssl (SAN list: the device name + the bare label)."""
    alt = ','.join('DNS:%s' % n for n in sorted(set(san_names)))
    fd, csr_name = tempfile.mkstemp(suffix='.csr')
    os.close(fd)
    os.unlink(csr_name)
    try:
        _openssl('req', '-new', '-key', server_key_path,
                 '-out', csr_name, '-outform', 'DER',
                 '-subj', '/CN=%s' % common_name,
                 '-addext', 'subjectAltName=' + alt)
        with open(csr_name, 'rb') as fh:
            return fh.read()
    finally:
        if os.path.exists(csr_name):
            os.unlink(csr_name)


def _der_chain_to_pem(der):
    """DER chain -> PEM (OpenSSL 3 storeutl; pre-3.0 keeps the leaf only)."""
    fd, der_name = tempfile.mkstemp(suffix='.der')
    with os.fdopen(fd, 'wb') as fh:
        fh.write(der)
    pem_name = der_name[:-4] + '.pem'
    try:
        try:
            _openssl('storeutl', '-certs', '-inform', 'DER',
                     '-in', der_name, '-outform', 'PEM', '-out', pem_name)
        except TlsError:
            _openssl('x509', '-inform', 'DER', '-in', der_name,
                     '-outform', 'PEM', '-out', pem_name)
        with open(pem_name, 'rb') as fh:
            return fh.read()
    finally:
        for name in (der_name, pem_name):
            if os.path.exists(name):
                os.unlink(name)


# ------------------------------------------------------------- DNS hooks
class ManualDns(object):
    """Prints the record; the CA retries validation for ~an hour, so the
    user only has to add it while ``run.py --tls-renew`` is running."""

    def set(self, name, digest):
        print('ACME DNS-01: add this TXT record at your DNS provider:', flush=True)
        print('  %s.  IN  TXT  "%s"' % (name, digest), flush=True)
        print('(pi-auto keeps polling the CA until it appears — up to 15 min)',
              flush=True)

    def clear(self, name):
        print('ACME DNS-01: you can now remove the TXT record for %s.' % name,
              flush=True)


class CloudflareDns(object):
    """Reference provider. Config: tls.dns = {api_token, zone_id}."""

    API = 'https://api.cloudflare.com/client/v4'

    def __init__(self, cfg):
        dns_cfg = (cfg.get('tls') or {}).get('dns') or {}
        self.token = dns_cfg.get('api_token', '')
        self.zone_id = dns_cfg.get('zone_id', '')
        if not self.token or not self.zone_id:
            raise TlsError('cloudflare provider needs tls.dns.api_token and '
                           'tls.dns.zone_id in config.json')

    def _req(self, method, path, body=None):
        req = urllib.request.Request(self.API + path, method=method)
        req.add_header('Authorization', 'Bearer ' + self.token)
        req.add_header('Content-Type', 'application/json')
        data = json.dumps(body).encode() if body is not None else None
        with urllib.request.urlopen(req, data=data, timeout=30) as resp:
            out = json.loads(resp.read().decode())
        if not out.get('success'):
            raise TlsError('Cloudflare API error: %s' % out.get('errors'))
        return out['result']

    def set(self, name, digest):
        self._req('POST', '/zones/%s/dns_records' % self.zone_id, {
            'type': 'TXT', 'name': name, 'content': digest, 'ttl': 120})

    def clear(self, name):
        records = self._req('GET', '/zones/%s/dns_records?type=TXT&name=%s'
                            % (self.zone_id, name))
        for rec in records:
            self._req('DELETE', '/zones/%s/dns_records/%s'
                      % (self.zone_id, rec['id']))


def make_dns_provider(cfg):
    provider = ((cfg.get('tls') or {}).get('dns_provider')) or 'manual'
    if provider == 'manual':
        return ManualDns()
    if provider == 'cloudflare':
        return CloudflareDns(cfg)
    raise TlsError('unknown tls.dns_provider: %r (known: manual, cloudflare)'
                   % provider)


# --------------------------------------------------------------- lifecycle
def cert_paths(cfg):
    base = (cfg.get('tls') or {}).get('dir') or DEFAULT_DIR
    return os.path.join(base, 'cert.pem'), os.path.join(base, 'key.pem')


def cert_valid_for(path, seconds=RENEW_AFTER_S):
    """True while the cert has > `seconds` of life left (-checkend)."""
    if not os.path.exists(path):
        return False
    try:
        _openssl('x509', '-in', path, '-noout', '-checkend', str(seconds))
        return True
    except TlsError:
        return False


def self_signed(cert_path, key_path, common_name, extra_names=(), days=365):
    """A real X.509 cert for the LAN — opt-in (tls.self_signed), not the goal."""
    names = sorted(set([common_name] + list(extra_names)))
    alt = ','.join('DNS:%s' % n for n in names) + ',IP:127.0.0.1'
    tmp_key = key_path + '.tmp'
    _openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes',
             '-keyout', tmp_key, '-out', cert_path,
             '-days', str(days),
             '-subj', '/CN=%s' % common_name,
             '-addext', 'subjectAltName=' + alt)
    os.chmod(tmp_key, 0o600)
    shutil.move(tmp_key, key_path)


def _poll_authz(client, authz, timeout_s=900):
    """Wait for the CA to see the TXT record (it retries for ~an hour)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        status = client.get(authz['url'])
        if status.get('status') == 'valid':
            return True
        if status.get('status') == 'invalid':
            raise TlsError('ACME authorization invalid: %s'
                           % json.dumps(status.get('error', {})))
        time.sleep(15)
    raise TlsError('timed out waiting for ACME authorization (DNS not visible?)')


def acme_issue(cfg, common_name, cert_path, key_path):
    """Full DNS-01 issuance against the configured directory."""
    tls_cfg = cfg.get('tls') or {}
    directory = tls_cfg.get('directory') or LE_PROD
    base_domain = tls_cfg.get('base_domain', 'pi.fleet-track.org')
    contact = tls_cfg.get('contact', '')

    cert_dir = os.path.dirname(cert_path) or '.'
    os.makedirs(cert_dir, exist_ok=True)
    client = AcmeClient(directory, os.path.join(cert_dir, 'account.key'),
                        contact)
    client.load_directory()
    client.register()

    order = client.order_for(common_name)
    dns = make_dns_provider(cfg)
    # RFC 8555 section 8.4: the digest goes in _acme-challenge.<identifier>.
    challenge_name = '_acme-challenge.' + common_name
    for authz_url in order.get('authorizations', []):
        status = client.get(authz_url)
        target = None
        for ch in status.get('challenges', []):
            if ch.get('type') == 'dns-01':
                target = ch
                break
        if target is None:
            raise TlsError('no dns-01 challenge offered')
        digest = challenge_digest(target['token'], client.thumbprint)
        dns.set(challenge_name, digest)
        client._post(target['url'], None)   # execute the challenge (null payload)
        _poll_authz(client, status)
        dns.clear(challenge_name)

    _gen_key(key_path)
    label = common_name.split('.', 1)[0]
    csr = _csr_der(key_path, common_name, [common_name, label])
    client.finalize(order, _b64url(csr))
    deadline = time.time() + 300
    while time.time() < deadline:
        order = client.get(order['url'])
        if order.get('status') == 'valid' and order.get('certificate'):
            pem = _der_chain_to_pem(client.download_cert(order['certificate']))
            with open(cert_path, 'wb') as fh:
                fh.write(pem)
            os.chmod(key_path, 0o600)
            return True
        if order.get('status') == 'invalid':
            raise TlsError('ACME order invalid: %s'
                           % json.dumps(order.get('error', {})))
        time.sleep(5)
    raise TlsError('timed out downloading the certificate')


def ensure_cert(cfg, device_name=None, force=False):
    """Make sure a usable cert exists; return (cert_path, key_path) or None.

    Never raises for the collector's sake — callers treat None as "no TLS".
    """
    tls_cfg = cfg.get('tls') or {}
    if not tls_cfg.get('enabled', False):
        return None
    device_name = device_name or tls_cfg.get('device_name') or \
        cfg.get('vehicle_name', 'pi-auto')
    base_domain = tls_cfg.get('base_domain', 'pi.fleet-track.org')
    common_name = '%s.%s' % (device_name, base_domain)
    cert_path, key_path = cert_paths(cfg)

    if not force and cert_valid_for(cert_path):
        return cert_path, key_path

    try:
        if tls_cfg.get('directory'):
            acme_issue(cfg, common_name, cert_path, key_path)
            print('TLS: issued %s via ACME DNS-01' % common_name, flush=True)
            return cert_path, key_path
        elif not force:
            print('TLS: no tls.directory configured — nothing to issue against',
                  flush=True)
    except (TlsError, OSError, urllib.error.URLError) as exc:
        print('TLS: ACME issuance failed: %s' % exc, flush=True)

    if tls_cfg.get('self_signed', False):
        try:
            os.makedirs(os.path.dirname(cert_path) or '.', exist_ok=True)
            self_signed(cert_path, key_path, common_name, [device_name])
            print('TLS: wrote SELF-SIGNED cert for %s (browser will warn)'
                  % common_name, flush=True)
            return cert_path, key_path
        except TlsError as exc:
            print('TLS: self-signed fallback failed: %s' % exc, flush=True)
    return None
