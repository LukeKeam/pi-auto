# pi-auto

Vehicle telematics: read GPS + OBD-II, buffer locally, upload to
[fleet-track.org](https://fleet-track.org) when the network is up.

This tree was developed as `pi-auto2` and renamed to `pi-auto`; the old
prototype now lives in `pi-auto-old/`. The deployment was renamed to match:
`/opt/pi-auto`, `/etc/pi-auto/tls`, and the units `pi-auto.service` /
`pi-auto-dashboard.service`.

A clean rebuild of the original prototype, written against exactly two pieces of
hardware:

| Unit | Board | HAT | GPS transport | Status |
|---|---|---|---|---|
| bench | Pi Zero W (armv6l) | Waveshare **SIM7080G** Cat-M/NB-IoT | `AT+CGNSINF` | **verified** — modem answers AT over USB (`/dev/ttyUSB3`) |
| car | Pi 4 Model B | Waveshare **SIM7600X** 4G | `AT+CGPSINFO` over UART | **modem verified** — driver answers on `/dev/ttyAMA0`, service running; GNSS engine on but **no satellites in view** (antenna) |

The point of the rewrite is that the loop, the store and the uploader are
**hat-agnostic**; only the HAT knows how to talk to its modem.

## Demo

<!-- TODO: 60-second clip from the real rig — phone cluster reading a live Pi.
     Record once Mode A (Mirror) is deployed; see the build plan checklist. -->
[Demo GIF — phone cluster reading a live Pi 4 + SIM7600X](docs/demo.gif)

## Contributing

GPL-3.0-or-later, contributions under the [Developer Certificate of
Origin](DCO.md) (`git commit -s`). See [CONTRIBUTING.md](CONTRIBUTING.md) —
the most valuable PR is a new HAT driver.

## Quick install

On a freshly flashed Pi, over SSH:

```bash
curl -fsSL https://raw.githubusercontent.com/LukeKeam/pi-auto/main/install.sh | sudo bash
```

It asks for the **pairing code** shown on the dashboard (Vehicles → New
device) and a **friendly name**, then does everything else: detects the board,
installs `python3-serial`, clones the code to `/opt/pi-auto`, writes
`config.json` (mode `600`), installs a systemd unit and starts it, and
redeems the pairing code so the token lands in the config without ever
appearing on the command line. Reboots survive.

Flags (all optional; they make the script non-interactive):

```bash
sudo bash install.sh --name="Hilux" --pair=482913 \
    [--server=https://api.fleet-track.org/gps/] [--hat=sim7600x] \
    [--dry-run | --uninstall]
```

* `--pair CODE` — redeem a dashboard pairing code (recommended).
* `--token TOKEN` — legacy raw-token path; the token is never echoed.
* `--server URL` — non-default fleet-track endpoint.
* `--hat NAME` — override HAT auto-detection (`sim7600x` | `sim7080g`).
* `--dry-run` — print every step, change nothing.
* `--uninstall` — stop the service and remove everything (unit, code, config,
  buffer, user). Leaves nothing behind.

Re-running the installer upgrades in place (`git fetch` + reset); `config.json`
and `data.db` are untouched, so pairing and buffered fixes survive.

> The URL only works once the repo is pushed to GitHub. Until then, copy the
> folder to the Pi and run `sudo bash install.sh` from inside it.

## Layout

```
run.py                      the loop: read fix -> store -> upload on a timer
install.sh                  one-line installer (pairing-first, --dry-run/--uninstall)
version.py                  agent version + PROTOCOL_VERSION (the wire contract number)
contract/                   frozen wire contract: payload.schema.json + fixtures
core/store.py               SQLite: gps rows + the upload marker (standard library)
core/upload.py              store-and-forward to fleet-track (urllib, no requests)
core/local_api.py           read-only LAN API: HTTP :8181, full API on HTTPS :8443 when TLS is live
core/tls.py                 ACME DNS-01 + self-signed fallback (stdlib + openssl binary)
core/pairing.py             --pair/--revoke client; writes the token 0600
core/discovery.py           passive hardware fingerprint (stdlib, never raises)
hats/base.py                Hat ABC + the normalised Fix
hats/fake.py                synthetic route — the whole chain runs with no hardware
hats/sim7080g.py            SIM7080G driver (AT+CGNSINF, Cat-M/NB-IoT)
hats/sim7600x.py            SIM7600X driver (AT+CGPSINFO, 4G)
devices/                    sensor plugin interface + SIM7600X reference plugin
webapp/                     the cluster PWA — one build for cloud and LAN (no framework)
docs/                       api-contract.md, local-api.md, compatibility.md
tests/                      unittest, no hardware, no network (+ webapp parity stubs)
tools/make_icons.py         renders the PWA icons from the SVG source
```

## The contract

`Hat.read_fixes()` yields `Fix(utc, latitude, longitude, speed)` forever.
Whether those come from an AT poll, an NMEA sentence, or a fake route is
invisible to everything downstream.

```python
fix = Fix('20220607222853.000', -27.702122, 153.215115, 1.09)
fix.is_valid()   # False when utc is empty or lat/lon are 0
```

A HAT only has to implement four things:

| Method | Job |
|---|---|
| `open()` / `close()` | acquire and release the serial port |
| `read_fixes()` | yield a `Fix` every poll cycle (empty fix = "no fix yet") |
| `internet_up()` | bring the PDP context up (cellular) or return True (Wi-Fi) |
| `ports()` | report the AT/GPS port names for diagnostics |

## Store-and-forward

Non-negotiable requirement: **data is never dropped.**

- No network → `run()` returns 0, rows stay in the DB.
- 2xx → most-recent-uploaded marker advances, next batch sent.
- non-2xx → marker untouched, retry next cycle.
- Re-sending is safe: the API de-duplicates on `(vehicle_name, utc)`.
- First run initialises the marker to the newest existing row, so a fresh
  install does not dump years of history onto a live vehicle.
- The marker lives in a `meta` table, so copying `data.db` carries the queue
  position with it.

## Running the tests

```bash
python3 -m unittest discover -s tests -v
```

24 tests, ~0.3 s, no dependencies beyond the standard library.

## Portability

The Pi Zero W runs Raspbian 10 / **Python 3.7**. This code must stay 3.7
compatible: no walrus in hot paths, no `importlib.metadata`,
`datetime.timezone` only. Verified warning-free on 3.11+.

No `requests` — `urllib.request` throughout, so the Zero needs only
`python3-serial` added to a stock image.

## Fresh install notes (Pi 4)

```
# /boot/firmware/config.txt
enable_uart=1
dtoverlay=miniuart-bt      # PL011 -> GPIO14/15, Bluetooth keeps working
```

`miniuart-bt` is the line people miss: it moves Bluetooth to the mini-UART so
the SIM7600X gets the reliable PL011 on pins 8/10, and the ELM327 OBD dongle
still works over `rfcomm0`.

After reboot, verify:

```bash
ls -l /dev/serial0                            # -> ttyAMA0
readlink -f /sys/class/bluetooth/hci0/device  # -> .../serial0 (mini-UART)
```

### GNSS diagnostics — "no fix" is usually the antenna

The SIM7600X has **two** u.FL connectors: `MAIN` (cellular) and `GPS`. They are
not interchangeable, and the GPS one is easy to leave off or seat loosely.

Check the receiver itself, not just the fix:

```bash
python3 - <<'EOF'
import serial, time
s = serial.Serial('/dev/ttyAMA0', 115200, timeout=1)
s.write(b'AT+CGPS?\r'); time.sleep(1)
print(s.read(500).decode('ascii','replace'))
s.write(b'AT+CGPSINFO\r'); time.sleep(2)
print(s.read(500).decode('ascii','replace'))
s.close()
EOF
```

Read the result like this:

| Output | Meaning |
|---|---|
| `+CGPS: 1,1` | GNSS engine is on and running — good |
| `+CGPSINFO: ,,,,,,,,` | no fix yet (normal for the first minutes) |
| `+CGPSINFO: 2729.1234,S,15303.5678,E,...` | **fix acquired** — the loop will store it |

To see whether the receiver is hearing satellites at all, capture raw NMEA:

```bash
python3 - <<'EOF'
import serial, time
s = serial.Serial('/dev/ttyAMA0', 115200, timeout=1)
buf = ''
for _ in range(10):
    buf += s.read(8192).decode('ascii', 'replace'); time.sleep(1)
s.close()
gsv = [l for l in buf.splitlines() if 'GSV' in l]
print('GSV lines:', len(gsv))
for l in gsv[:4]: print(l)
EOF
```

- **`GSV lines: 0`** → the receiver sees **no satellites**. That is an antenna
  fault: wrong u.FL port, connector not seated, or no sky view. A cold start
  with a working antenna always emits `GSV` within a minute or two.
- **`GSV` lines with satellites but no fix** → it is hearing the sky and just
  needs time (cold start can take 5–15 minutes; longer with a poor view).

A GGA with fix quality `0` and no `GSV` at all means the antenna is not
connected — nothing in software will fix that.

### Bench note: uploads work over Wi-Fi

The Pi 4 has Wi-Fi, so `run.py` uploads to `api.fleet-track.org` over the LAN
even with no SIM. `internet_up()` is only consulted as a **retry** after a
failed upload, so a Wi-Fi-only bench unit still pushes data. On the car
(cellular only) that retry is what brings the PDP context up.

---

# Roadmap: PWA dashboard

> **Goal**: a customizable, offline-capable Progressive Web App hosted at
> `fleet-track.org` that connects **locally** to the Pi in the vehicle and shows
> real-time telemetry, configurable gauge/card tabs, and GPS maps.

## 1. System architecture

```mermaid
flowchart TD
    subgraph Inputs ["1. Vehicle data ingestion (Pi)"]
        direction TB
        I1["Option A: Bluetooth OBD (ELM327 /dev/rfcomm0)"]
        I2["Option B: USB OBD cable (/dev/ttyUSB0)"]
        I3["Option C: CAN-bus HAT (socketcan can0)"]
        I4["Option D: No OBD (GPS-only mode)"]
        GPS["Waveshare GPS HAT (UART / AT commands)"]
    end

    Inputs --> Core["pi-auto core aggregator (Python)"]

    subgraph Transports ["2. Link to phone (user selectable)"]
        direction TB
        T1["Wi-Fi hotspot / AP (WebSockets :8765)"]
        T2["Bluetooth Low Energy (Web Bluetooth GATT)"]
    end

    Core --> Transports

    subgraph PWA ["3. PWA frontend (phone / tablet)"]
        direction TB
        SW["Offline service worker"]
        Store["Unified telemetry store"]
        Tabs["Tab & card layout engine"]
        Map["Maps & track navigation"]
        Settings["Settings & hardware toggles"]
    end

    Transports --> PWA
    PWA -.->|"deferred phase"| Cloud["fleet-track.org cloud sync"]
```

## 2. Hardware & input configuration (Pi side)

The daemon supports a pluggable input architecture. The choice also decides the
best phone link:

| Mode | Hardware used | Pi Bluetooth state | Best phone link |
|---|---|---|---|
| **BT OBD + GPS** | Wireless ELM327 dongle + Waveshare GPS HAT | Busy (`/dev/rfcomm0`) | **Wi-Fi hotspot** (avoids BT radio collisions) |
| **USB OBD + GPS** | USB-to-OBD cable (`/dev/ttyUSB0`) + Waveshare GPS | Free | **BLE** or Wi-Fi hotspot |
| **CAN HAT + GPS** | SPI CAN HAT (MCP2515 `can0`) + Waveshare GPS | Free | **BLE** or Wi-Fi hotspot |
| **No OBD (GPS only)** | Waveshare GPS HAT only | Free | **BLE** or Wi-Fi hotspot |

## 3. Telemetry stream protocol

Whether over **WebSockets** (Wi-Fi) or **GATT characteristics** (BLE), the
payload is identical:

```json
{
  "timestamp": 1732408600.12,
  "hardware": {
    "obd_connected": true,
    "obd_type": "usb_elm327",
    "gps_fix": true,
    "satellites": 9
  },
  "obd": {
    "speed": 64,
    "rpm": 2150,
    "coolant_temp": 89,
    "oil_temp": 92,
    "intake_temp": 32,
    "fuel_level": 58.4,
    "fuel_rate": 7.2,
    "engine_load": 42.0,
    "run_time": 1420,
    "battery_v": 13.8,
    "dtc_count": 0
  },
  "gps": {
    "lat": -27.702125,
    "lon": 153.215356,
    "speed": 63.8,
    "heading": 142.5,
    "altitude": 45.2
  }
}
```

In GPS-only mode the `obd` object is empty or flagged inactive, so the PWA
adapts automatically.

## 4. PWA frontend features

### 4.1 Custom tab & card engine

- **Dynamic tabs** — unlimited, user-created (e.g. *Daily Drive*, *Track Day*,
  *Eco/Towing*, *Diagnostics*); rename, reorder, delete.
- **Configurable card count** — 1 to 6 cards per tab, auto-reflowing for
  portrait (phone mount) or landscape (tablet/dash mount).
- **Card widget types**:
  1. **Radial gauge / needle** — speedometer, tachometer with configurable redline.
  2. **High-contrast digital box** — value + unit + min/max memory (e.g. coolant
     `91 °C`).
  3. **Linear level bar** — fuel tank level, engine load %, throttle position %.
  4. **Rolling sparkline** — real-time 60-second history for boost, temp, speed.
  5. **Warning thresholds** — card pulses yellow/red past a limit
     (temp > 100 °C, battery < 12.0 V).

### 4.2 Maps tab

- Vector map engine (MapLibre GL or Leaflet).
- Rotated vehicle marker reflecting live GPS heading.
- Real-time breadcrumb trail tracing the current drive.
- Offline vector tile caching in browser `CacheStorage`.

### 4.3 Settings tab

- **Link toggle** — Wi-Fi WebSocket (`ws://192.168.4.1:8765`) vs BLE.
- **Hardware mode toggle** — BT OBD / USB OBD / CAN HAT / no OBD (GPS only).
- **Thresholds & units** — metric (km/h, °C, L) vs imperial (mph, °F, gal),
  custom warning limits.
- **Layout presets** — backup/restore dashboard tab configs to JSON.

## 5. Implementation milestones

### Phase 1 — Pi telemetry server (`pi-auto`)
1. `inputs/` abstraction (Bluetooth OBD, USB OBD, no-OBD GPS).
2. `transports/` module: WebSocket server (FastAPI/websockets, port `8765`) and
   a BLE GATT peripheral via BlueZ.
3. Combine GPS from `at_gps.py` and OBD from `bluetooth_connect.py` into one
   unified broadcast loop.

### Phase 2 — PWA core & transport abstraction
1. Scaffold a lightweight PWA shell with Vite + service worker (100% offline).
2. `TelemetryClient` with dual drivers (`WebSocketDriver`, `WebBluetoothDriver`).
3. **Mock telemetry generator** inside the PWA for UI work without being in the car.

### Phase 3 — Dashboard layout & card engine
1. Tab manager (add/rename/delete).
2. Grid layout system (1–6 cards per tab).
3. Card catalogue (radial gauge, digital stat, progress bar, sparkline).
4. Persist layouts in browser `localStorage`.

### Phase 4 — Maps & offline navigation
1. MapLibre/Leaflet with GPS coordinates from the Pi.
2. Vehicle heading orientation and breadcrumb logging.
3. Offline map tile cache.

### Phase 5 — Cloud sync (deferred)
1. Queue trip records and forward to `https://api.fleet-track.org/gps/` when
   mobile data is available.

## 6. Dashboard (PWA) — built and running

`dashboard/server.py` is a dependency-free HTTP server (stdlib only) that serves
the PWA shell and streams the latest `Fix` to the browser as **Server-Sent
Events** on `/events`. It reads `latest.json`, which `run.py` rewrites on every
fix, so the dashboard never touches the modem or the database directly.

```
/opt/pi-auto/dashboard/
  server.py            # stdlib HTTP server + SSE + TLS
  static/              # index.html, app.js, style.css, sw.js, icons
  setup_https.sh       # certificate installer
```

### HTTPS is mandatory for the PWA

A service worker — and therefore "install to home screen" and offline caching —
only registers on a **secure origin**. `http://192.168.4.1` is not one; only
`localhost` is exempt. So the dashboard must serve over TLS or the PWA half of
the plan does not work at all.

```bash
sudo ./setup_https.sh --selfsigned
```

Generates a self-signed cert into `/etc/pi-auto/tls/`, restarts the service and
verifies TLS. The browser warns once; accept it and the service worker
registers. This is the quick path for testing the install flow.

```bash
sudo ./setup_https.sh --domain app.fleet-track.org --plugin cloudflare
```

Real Let's Encrypt certificate via a **DNS-01** challenge. The challenge is a
TXT record, so the Pi never needs an inbound port — this works behind NAT and
CGNAT. Needs `certbot` plus the matching DNS plugin and its API credentials.
A deploy hook re-copies the renewed pair and restarts the service on every
renewal.

### The permissions pitfall

The script runs as **root**; the dashboard runs as **`pi`**. If the certificate
directory stays `root:root` with `750`, `find_certs()` in `server.py` cannot
`stat` the files, silently falls back to plain HTTP, and the PWA refuses to
install — with no error in the log. `setup_https.sh` therefore reads the unit's
`User=` and `chown`s the directory and both files to that user, including from
the renewal hook. If you ever see the service come up on `http://`, check this
first:

```bash
ls -la /etc/pi-auto/tls/           # must be owned by the service user
journalctl -u pi-auto-dashboard -n 20 | grep 'dashboard on'
```

The startup line prints the real scheme, so `pi-auto dashboard on https://…`
is the proof that TLS is active.

### Verifying

```bash
curl -sk -o /dev/null -w '%{http_code}\n' https://127.0.0.1:8443/api/health
```

`200` means the certificate loaded. Note that HTTP on the same port now fails
by design — the socket is TLS-wrapped, so there is no plaintext listener to
fall back to.

### Testing the PWA from an Android phone

Accepting the certificate warning is **not** enough on Android. Chrome will
render the page, but a service worker cannot register on an origin whose
certificate it does not trust, so "Install app" never appears. Import the
dashboard's own CA instead:

1. On the phone, open `http://<pi-ip>:8080/ca.crt` and download it. This port
   is plain HTTP on purpose — the phone has to be able to fetch the CA before
   it trusts anything.
2. Settings → Security → Encryption & credentials → Install a certificate →
   CA certificate → *Install anyway* → choose the downloaded `ca.crt`.
   (Android 14+ moved this to Settings → Security → More security settings.)
3. Open `https://<pi-ip>:8443/`. The padlock should be clean with no warning.
4. Chrome menu → *Install app*.

The CA is created once and reused by later `setup_https.sh` runs, so this is a
one-time step per phone. Its leaf certificate carries the Pi's IP address in the
SAN, so reserve that address in DHCP first — when the lease moves, the
certificate stops matching and the PWA install breaks.

### Streaming synthetic data for the phone test

A bench Pi has no GPS fix and no OBD link, so every card would read `—`. To
exercise the whole phone → Pi → dashboard path without hardware, run the
collector in demo mode:

```bash
sudo systemctl stop pi-auto
sudo systemctl start pi-auto-demo
```

`--demo` swaps in `FakeHat`, writes its rows to `/tmp/pi-auto-demo.db`, and
keeps publishing `latest.json` exactly where the dashboard reads it — so the
cards move and the map marker walks. Uploads are disabled in demo mode: nothing
synthetic ever reaches `api.fleet-track.org`. `pi-auto-demo.service` is installed
but not enabled, so it never starts on its own.

Switch back to the real hardware with:

```bash
sudo systemctl stop pi-auto-demo
sudo systemctl start pi-auto
```

The end-to-end check, in order:

1. `curl -sk https://<pi-ip>:8443/api/health` → `{"ok": true, ...}`
2. `curl -sk https://<pi-ip>:8443/api/latest` → `gps_fix: true`, non-null `lat`
3. `timeout 5 curl -skN https://<pi-ip>:8443/events` → `data: {...}` frames
4. On the phone: install the CA, open the dashboard, *Install app*, and watch a
   card update within a few seconds and the map marker move.

## 7. Cluster PWA (`webapp/`)

One build, two data sources, no framework and no build step: a single HTML
file, one JS file, one CSS file, a manifest and a service worker. The same
artifact runs against the cloud (Mode A) and a Pi on the LAN (Mode B) — only
`config.json` defaults and the settings sheet differ between deployments.

```
webapp/
  index.html              # tap-to-enable gate + cluster UI + settings <dialog>
  assets/app.js           # Mode A/B polling, units, geo overlay, wake lock
  assets/cluster.css      # dark default + prefers-color-scheme: light
  config.json             # shipped defaults (server, units) — no tokens
  manifest.webmanifest    # standalone, landscape, installable
  sw.js                   # caches the shell only; data always from network
  icons/                  # gauge icon, generated by tools/make_icons.py
```

**Mode A (Mirror)** polls `GET {server}/gps/` every 2 s with the paired token
(`Authorization: Token …`, plus the legacy `User` header when a single vehicle
is selected), exponential backoff on failure. **Mode B (Local)** polls the Pi's
read-only local API (`GET {localBase}/latest?n=60`) at 1 Hz — see
`docs/local-api.md`. A freshness label ("LIVE · updated N s ago", then STALE,
then OFFLINE) is always visible: a speedo without an age indicator is a lie.

The service worker caches **only** the app shell. `/gps/`, `/latest`, `/status`
and every cross-origin call pass through untouched — a stale position is worse
than none, so data is never served from cache. It registers as `./sw.js`
(relative), so the build installs at a site root or under a sub-path
(`/pwa/` on app.fleet-track.org).

Parity testing: `python tests/webapp_stubs.py` serves the real build twice —
once with a fake cloud API (`:8190`, token `test-token-1234`) and once with a
fake Pi local API (`:8191`) — both with the CORS headers the production hosts
send, so cross-origin parity is tested too. Open either URL in a browser, tap
the gate, and set mode/token from Settings (or seed
`localStorage['piAutoPwa.v1']`). `tests/test_webapp.py` keeps the build
self-consistent in CI without a browser.

## 8. Local TLS (Mode B HTTPS)

A service worker only registers on a secure origin (§6), so Mode B needs
HTTPS for the phone to install the PWA from the LAN. `core/tls.py` handles it
inside the agent — **standard library + the `openssl` binary** that ships with
every Debian/Raspberry Pi OS image; no certbot, no Python crypto packages.

* **Real certificates via ACME DNS-01.** The challenge is a TXT record under a
  domain you already own (`_acme-challenge.<name>.<base_domain>`), set through
  your DNS provider's API — so the Pi never needs an inbound port, and it
  works behind NAT/CGNAT.
* **Self-signed fallback.** `tls.self_signed: true` writes a local CA-style
  cert when issuance fails (or as the only option) — Mode B keeps working,
  with the browser warning that comes with it.
* **Renewal is a no-op most days.** A cert with > 30 days of life left is used
  as-is (`openssl x509 -checkend`); otherwise it's re-issued. `install.sh`
  wires `run.py --tls-renew` to the daily `pi-auto-tls.timer`.

```json
"tls": {
  "enabled": true,
  "base_domain": "pi.fleet-track.org",
  "device_name": "pi-auto4",
  "directory": "https://acme-v02.api.letsencrypt.org/directory",
  "dns_provider": "manual",
  "contact": "you@example.com",
  "self_signed": false,
  "https_port": 8443,
  "dir": "/etc/pi-auto/tls"
}
```

`device_name` (defaults to `vehicle_name`) becomes the certificate's CN:
`pi-auto4.pi.fleet-track.org`.

**First issue in `manual` mode** (no API keys needed):

```bash
sudo -u pi-auto python3 run.py --tls-renew
# → prints:  _acme-challenge.pi-auto4.pi.fleet-track.org.  IN  TXT  "<digest>"
# add that TXT record at your DNS provider, then the command keeps polling
# the CA (up to 15 min) until it sees the record, finalizes, and writes the
# cert. The TXT record can be removed afterwards.
```

**`cloudflare` mode** automates the TXT record:

```json
"tls": { "dns_provider": "cloudflare",
         "dns": { "api_token": "…", "zone_id": "…" } }
```

Add your own provider by writing a small class with `set(name, digest)` /
`clear(name)` and naming it in `tls.dns_provider`.

**When TLS is live:** the full local API moves to HTTPS on `https_port`
(8443); plain HTTP on 8181 serves **only `/status`** so first-boot discovery
still works, and answers other paths with `404 {"error": "moved to https",
"https_port": 8443}`. `/status` reports `"tls": true/false` and the HTTPS port
either way. The cert + key live in `tls.dir` (default `/etc/pi-auto/tls`,
owned by `pi-auto` — the same permissions pitfall as §6 applies).

This is distinct from the legacy dashboard's `setup_https.sh`/certbot path in
§6: that one serves `dashboard/`; this one serves the cluster PWA's local API.

## 9. Compatibility

Full matrix with HAT wiring details in [`docs/compatibility.md`](docs/compatibility.md).

| Board | OS | HAT | Status |
|---|---|---|---|
| Pi 4 Model B (4 GB) | Raspberry Pi OS Trixie / Bookworm (64-bit) | SIM7600X 4G | **Verified** — reference rig |
| Pi 5 | Bookworm / Trixie | SIM7600X 4G | Expected to work (same HAT/ports) |
| Zero 2 W | Bookworm (64-bit) | SIM7080G Cat-M/NB-IoT | Supported |

The installer hard-fails with the fix instead of half-installing: wrong OS, no
systemd, or an unrecognised board (pass `--hat=` to override). The original
32-bit Zero W is not supported — buster is EOL.

## 10. Troubleshooting

| Symptom | First check | Fix |
|---|---|---|
| Service keeps restarting | `journalctl -u pi-auto -n 50` | Usually the serial port: `ls -l /dev/serial0 /dev/ttyUSB*` and that the `pi-auto` user is in `dialout` (the installer does this) |
| No GPS fix, AT works | Raw NMEA over a minute: count `$GPGSV` sentences | Zero `GSV` = the receiver hears nothing → **antenna not seated / wrong u.FL socket / passive where active is required**. A cold GNSS restart won't fix a deaf receiver |
| `AT+CGPS=1` returns `ERROR` | — | GNSS is already running. Read `AT+CGPS?` first; only enable when the first field is `0` |
| Uploads queued, nothing sent | `curl -s localhost:8181/status` → `buffered`, `last_post` | Check the token (`run.py --pair CODE` again) and outbound network. The queue is store-and-forward — no data is lost while offline |
| Pairing code rejected | Code is 6 digits, 10-minute TTL, single-use | Generate a fresh code on the dashboard; `--revoke` retires every live code for the account |
| PWA shows CONNECTING forever | Is the phone on the same LAN (Mode B) / can it reach the API host (Mode A)? | Mode B needs `http://<pi>:8181/` reachable; Mode A needs the token from Settings. The freshness label says which one is failing |
| Pi reboots when the modem powers on | Supply current | Cat-M spikes ~2 A: use a proper 5 V supply, and add a 1000 µF low-ESR cap across the HAT's VCC/GND if it persists |
| `sqlite3.OperationalError: attempt to write a readonly database` | `mount | grep pi-auto` | The install dir must be writable by `pi-auto`: `chown -R pi-auto:pi-auto /opt/pi-auto` |
| Upgraded and lost buffered fixes | Did the upgrade re-clone? | The git path keeps `data.db`; only a *fresh* clone (deleted install dir) starts empty. Use the installer's upgrade path, not a manual copy |

## 11. What exists today

Built and running on the Pi 4:

- **`Hat` abstraction** — `sim7600x.py`, `sim7080g.py`, `fake.py`, selected by
  `config.json`.
- **Store-and-forward uploader** — queues to SQLite, drains to
  `https://api.fleet-track.org/gps/` when the network is up. Verified returning
  HTTP 200 from the Pi.
- **Dashboard** — stdlib server, SSE live feed, theme system, gauge/stat/
  sparkline cards, map tab, installable PWA over HTTPS.
- **Cluster PWA** (`webapp/`) — one build for cloud (Mode A) and LAN (Mode B),
  service-worker shell cache, freshness label, wake lock, settings sheet;
  parity-tested against both stubs (§7).
- **Local TLS** — ACME DNS-01 issuance + self-signed fallback for the Mode B
  API, no inbound port needed, daily renewal via `pi-auto-tls.timer` (§8).

Not yet built from the roadmap above: the `inputs/` multi-mode abstraction, OBD
parsing, and the BLE transport. The BLE path is deliberately dropped — Safari on
iOS does not implement Web Bluetooth, and the phone is already on the Pi's
Wi-Fi to receive the data, so a second transport buys nothing but maintenance.

The daemon's job in the remaining phases is to expose the same `Fix` stream to
those layers without changing the contract.
