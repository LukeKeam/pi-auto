"""Pairing client: trade a dashboard code for an API token.

    pi-auto --pair 482913     # redeem the code shown on the dashboard
    pi-auto --pair --revoke   # drop any live pairing code for this account

The token is written straight into config.json (0600) and never printed —
the only thing this module may echo is the vehicle name.
"""

import json
import os
import urllib.error
import urllib.parse
import urllib.request

try:
    from version import __version__
except ImportError:
    __version__ = '0.0.0'


def pair_url(cfg):
    """Derive the pair endpoint from the configured upload URL.

    Both platform hosts mount it at /api/v1/pair/, so only the host matters:
      https://api.fleet-track.org/gps/  -> https://api.fleet-track.org/api/v1/pair/
      http://localhost:8090/api/v1/gps/ -> http://localhost:8090/api/v1/pair/
    """
    url = (cfg.get('url') or 'https://api.fleet-track.org/gps/').rstrip('/')
    parts = urllib.parse.urlsplit(url)
    return '%s://%s/api/v1/pair/' % (parts.scheme, parts.netloc)


def _post(url, payload, timeout=30):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get('detail')
        except (ValueError, AttributeError):
            detail = None
        raise RuntimeError('pairing failed: HTTP %d%s'
                           % (exc.code, ' (%s)' % detail if detail else ''))


def write_token(cfg_path, token):
    """Store the token in config.json without disturbing any other key."""
    with open(cfg_path, 'r', encoding='utf-8') as f:
        cfg = json.load(f)
    cfg['token'] = token
    tmp = cfg_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, indent=2)
        f.write('\n')
    os.replace(tmp, cfg_path)
    os.chmod(cfg_path, 0o600)


def do_pair(cfg, code, cfg_path):
    """Redeem `code`; persist the returned token. Returns the server reply."""
    from core.discovery import pi_model, serial_by_id
    payload = {
        'code': code,
        'name': cfg.get('vehicle_name') or None,
        'model': pi_model() or None,
        'hat': cfg.get('hat'),
        'serial': (serial_by_id() or [None])[0],
        'agent_version': __version__,
    }
    data = _post(pair_url(cfg), payload)
    token = data.get('token')
    if not token:
        raise RuntimeError('pairing response had no token')
    write_token(cfg_path, token)
    return data


def do_revoke(cfg):
    """Retire every live pairing code for the account owning this token."""
    token = cfg.get('token')
    if not token:
        raise RuntimeError('no token in config — nothing to revoke')
    return _post(pair_url(cfg), {'token': token})
