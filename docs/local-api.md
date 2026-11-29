# Local API (Mode B) — agent-served HTTP on the Pi's LAN

The PWA talks to this when the car has no uplink: same UI, phone polls the
Pi instead of fleet-track.org. Served by `core/local_api.py` in a daemon
thread; standard library only.

* **Port:** 8181 (8090 is the platform web container, 8091 the nuc Postgres —
  avoid both). Bind `0.0.0.0` so the phone reaches it over Wi-Fi/LAN.
* **All responses:** JSON or the PWA shell, always `Cache-Control: no-store`.
* **CORS:** open for `GET`/`OPTIONS` (LAN + cross-origin PWA deployments).
* **Read-only.** There is no write path; the collector stays the sole owner
  of the database's write connection (each request opens its own read-only
  connection).

## The PWA shell

The same `webapp/` build that app.fleet-track.org serves in Mode A is served
from this port: `GET /` → `index.html`, plus `assets/`, `icons/`, `sw.js`,
`manifest.webmanifest`, `config.json` (the build's defaults — distinct from
the API's `/config`). Any other path 404s as JSON; path traversal is blocked.
This is what makes "open the Pi's address on your phone" a complete install
path with no second host.

## TLS (Phase 5)

When a certificate exists (`tls.enabled` in config, issued by `core/tls.py` —
ACME DNS-01 or self-signed; see README §8), the API splits across two ports:

* **HTTPS on `https_port` (default 8443):** the full API. This is what the PWA
  uses — a service worker needs a secure origin.
* **HTTP on 8181:** `/status` only, so first-boot discovery still works.
  Every other path gets `404 {"error": "moved to https", "https_port": 8443}`.

`/status` reports the state either way: `"tls": true/false` and
`"https_port": 8443` (or `null` when no cert is loaded). Until TLS is live the
plain HTTP port serves everything, exactly as before.

## Authentication (optional)

Off by default — the API only exposes position data and it is LAN-bound. To
require a shared key, set in `config.json`:

```json
"local_api": { "key": "some-long-secret" }
```

Every request must then carry `?key=…` or an `X-Pi-Auto-Key` header;
anything else gets `401 {"error": "unauthorized"}`.

## GET /status

Health + queue state for the PWA's offline banner:

```json
{
  "ok": true,
  "version": "0.1.0",
  "protocol_version": "1",
  "hat": "sim7600x",
  "vehicle": "Hilux",
  "mode": "local",
  "uptime_s": 86400,
  "rows_total": 12345,
  "rows_pending": 0,
  "last_fix_utc": "2026-11-29 04:04:00",
  "last_upload_utc": "2026-11-29 04:04:00",
  "tls": true,
  "https_port": 8443
}
```

`rows_pending > 0` means the uplink is down and fixes are queueing locally.

## GET /latest?n=60

The newest `n` fixes (default 60, clamped to 1..1000), newest first:

```json
[
  { "utc": "2026-11-29 04:04:00", "latitude": -27.4031, "longitude": 153.0301,
    "speed": 62.0, "vehicle_move_stop": 0, "vehicle_move_start": 0, "alert": 0 }
]
```

## GET /config

The agent's config **without secrets** — the token is never served. Useful
for the PWA settings sheet (vehicle name, hat, unit preferences).
