# fleet-track wire contract (X-FP-Protocol: 1)

**Status:** frozen for protocol version 1. Additive-only changes are allowed
without bumping the version; renames, type changes and semantic changes are
breaking and require protocol version 2.

This document is the single source of truth for the wire format between a
`pi-auto` agent (or any tracker) and `api.fleet-track.org`. The machine-checkable
half lives in [`contract/payload.schema.json`](../contract/payload.schema.json)
with examples in [`contract/fixtures/`](../contract/fixtures/) — CI fails if a
PR breaks either.

## Versioning rules

* Every request from the agent carries `X-FP-Protocol: 1` and
  `User-Agent: pi-auto/<version>`, so server logs can trace any fielded unit to
  an agent release and a wire version.
* **Additive-only** inside protocol 1: new optional fields, new endpoints under
  `/api/v1/`. The existing paths (`/gps/`, `/vehicles/`) are load-bearing for
  fielded agents and never move.
* A rename or type change is breaking: it ships as `/api/v2/` alongside v1,
  with a deprecation window announced on fleet-track.org first.
* `utc` and the OBD columns (`obd_rpm`, `obd_coolant_temp`, …) are
  **load-bearing** — the agent's store-and-forward resume logic and the PWA's
  freshness label both read `utc`.

## Authentication

`Authorization: Token <token>` (DRF token; one per account, auto-created on
registration). The server overwrites `auth_user` from the token — a client can
never post rows into another account. Session auth also works for browser
clients. Unauthenticated calls to `/gps/` return 401 (the API host); note the
main host's legacy behaviour differs, so agents always target `api.`.

## POST /gps/ — ingest one or more positions

* **Body:** a single record object **or** an array of records (schema above).
* **Behaviour:**
  * `auth_user` is forced to the token's account.
  * If `vehicle` is missing, the server links the row to a `Vehicle` whose
    `fleet_no` or `vehicle_name` matches `vehicle_name`.
  * Coordinates beyond ±90 (lat) / ±180 (lon) are treated as legacy NMEA
    DDMM.MMMM and converted. New senders must post decimal degrees.
  * Numeric fields tolerate unit-suffixed strings (`"62 km/h"`, `"72%"`) for
    legacy devices; **new senders must post numbers**.
* **Response:** `200` with the created records as JSON (array in, array out).
  For free accounts the response omits premium-only fields (`obd_*`,
  `telemetry`, `trouble_codes`) — see Premium boundary below.
* **Idempotency:** `/gps/` does **not** de-duplicate. The agent's
  store-and-forward marker (advances only on a 2xx) is the idempotency
  mechanism; a retry after a lost response can create a duplicate row, which
  is why the marker, not the network, owns ordering. (The Traccar webhook at
  `/api/v1/traccar/webhook/` does de-duplicate, on
  `(vehicle, utc, protocol, lat, lon)`.)

### Record fields

| Field | Type | Notes |
|---|---|---|
| `utc` | string | `'YYYY-MM-DD HH:MM:SS'`, UTC. **Required.** |
| `vehicle_name` | string ≤150 | Links the row to a vehicle on the account. |
| `latitude` / `longitude` | number | Decimal degrees (NMEA tolerated, converted). |
| `altitude` | number \| null | Metres, ±100 000. |
| `speed` | number \| null | **km/h**, ≤9999.99. Traccar's knots are ×1.852 server-side; direct senders post km/h. |
| `course` | number \| null | Degrees true, 0–360. |
| `valid` | bool | Fix validity. |
| `protocol` | string ≤50 | `'pi-auto'`, `'teltonika'`, … free text, logged. |
| `vehicle_move_stop` / `vehicle_move_start` | int 0/1 | Motion state. |
| `alert` | int 0/1 | Set by the server when a threshold fires (also written back on the row). |
| `obd_speed` | int \| null | km/h (OBD-II PID 0x0D). Premium-only on read. |
| `obd_rpm` | int \| null | RPM. Premium-only on read. |
| `obd_coolant_temp` | number \| null | °C. Premium-only on read. |
| `obd_fuel_level` | number \| null | %, 0–100. Premium-only on read. |
| `obd_engine_load` | number \| null | %, 0–100. Premium-only on read. |
| `obd_odometer_km` | number \| null | km. Premium-only on read. |
| `trouble_codes` | string ≤255 \| null | `'P0420,P0300'`. Premium-only on read. |
| `telemetry` | object \| null | Lossless raw payload, stored as JSONB. See conventions below. |

### `telemetry` conventions

* Anything without a dedicated column goes in `telemetry` losslessly — the
  dashboard shows up to four unmapped scalar entries per row.
* Keys already mapped to columns (`rpm`, `temp`, `coolantTemp`, `engineTemp`,
  `fuel`, `fuelLevel`, `engineLoad`, `load`, `obdSpeed`, `speedObd`,
  `ignition`, `motion`) are excluded from the dashboard summary; don't put
  them in `telemetry` twice.
* **Discovery:** the agent reports its hardware as
  `telemetry.hardware = {model, hat, obd, agent_version}` on its first fix
  after boot. The server copies it onto the vehicle row and the dashboard's
  vehicle card shows it ("we detected your HAT" + a support signal).

## GET /gps/ — the latest position

* **Response:** an array containing **exactly one** record — the newest row
  for the account (`order_by('-utc')[:1]`). This is deliberate and
  load-bearing: the agent's resume logic reads `r[0]['utc']` to know where to
  replay from. Do not turn this into a paginated list.
* **Vehicle filter:** an optional request header literally named `User`
  (i.e. `HTTP_USER`) carries a vehicle name; when present, the newest row is
  scoped to that vehicle. Yes, the header is `User`, not `Vehicle` — legacy,
  and frozen.
* The PWA polls this every 2–5 s in Mode A and renders "last update N s ago"
  from `utc`. A speedo without an age indicator is a lie; the label is
  mandatory in the UI.

## GET /gps/history/ — position history

```
GET /gps/history/?from=2026-11-01&to=2026-11-30&vehicle=TRUCK-01&limit=500&offset=0
GET /gps/history/?from=2026-11-01&export=csv
```

* `vehicle` accepts a name or a numeric vehicle id. `from`/`to` are ISO dates
  or `'yyyy-mm-dd hh:mm:ss'` (naive = UTC).
* Response: `{count, returned, limit, offset, plan, cap, next_offset, results}`.
* Caps: free accounts read at most **96** rows, premium **350 000**; a single
  page is at most 10 000. `export=csv` streams up to the plan cap; free
  exports omit the OBD/telemetry columns.

## Premium boundary (do not "fix")

Free accounts **can post** OBD/CAN data (it is stored and used for alert
thresholds) but **cannot read it back**: the serializer drops `obd_*`,
`telemetry` and `trouble_codes` from responses, and the dashboard blurs those
cards. That asymmetry is a product decision — the owner's call to hide their
own data on the free plan. Keep it.

## POST /api/v1/pair/ — device pairing (new in protocol 1.x)

Onboarding without pasting tokens. The account owner generates a code from
the fleet-track.org dashboard; the Pi redeems it.

**Request**

```json
POST /api/v1/pair/
{
  "code": "482913",
  "name": "Hilux",
  "model": "Raspberry Pi 4 Model B Rev 1.4",
  "hat": "SIM7600X 4G",
  "serial": "10000000ab12cd34",
  "agent_version": "0.1.0"
}
```

* `code` — 6 digits, shown on the dashboard, **10-minute TTL, single use**.
* `name` — friendly vehicle name (becomes the vehicle's `fleet_no`).
* `model` / `hat` / `serial` / `agent_version` — discovery data, stored on the
  vehicle row.

**Response `201`**

```json
{
  "token": "407c…",
  "vehicle_id": 42,
  "vehicle_name": "Hilux",
  "server": "https://api.fleet-track.org"
}
```

The token is the account's existing DRF token (one per account; every paired
device on the account shares it and is distinguished by `vehicle_name`).

**Errors:** `404` unknown or expired code, `429` rate-limited (per IP and per
account: 5 failed redemptions in 10 minutes), `400` malformed body.

**Agent side:** `pi-auto --pair 482913` posts this, writes `config.json`
(mode `0600`) with the returned token + vehicle name, and never echoes the
token to stdout or logs.

**Revoke** (same endpoint, token instead of code): a paired Pi retires every
live pairing code for its account:

```json
POST /api/v1/pair/
{ "token": "407c…" }
```

`200 {"ok": true, "revoked": 1}` — idempotent (already-redeemed codes are not
counted); `401` unknown token. Agent side: `pi-auto --pair --revoke`.

## Local API (Mode B, served by the agent on the Pi)

Read-only HTTP on the Pi's LAN, port **8181** (8090 belongs to the platform's
web container; 8091 is the nuc Postgres — avoid both). Full spec in
[`local-api.md`](local-api.md): `GET /status`, `GET /latest?n=60`,
`GET /config`. All responses carry `Cache-Control: no-store`. No auth by
default (LAN-only); an optional shared secret can be set in `config.json`.

## Endpoints the PWA uses

| Mode | Call | Cadence |
|---|---|---|
| A Mirror | `GET /gps/` (token, optional `User` vehicle header) | 2–5 s, exponential backoff on failure |
| A history | `GET /gps/history/?from=&to=&vehicle=&limit=` | on demand |
| B Local | `GET http://<pi>:8181/latest?n=60`, `GET /status` | 1 Hz |
| Pair | `POST /api/v1/pair/` (code) | once |

CORS: `api.fleet-track.org` allows origin `https://app.fleet-track.org` (and
`http://localhost:*` for development) with the `Authorization` and `User`
headers. Without this, the PWA's preflight fails and the cluster looks dead —
it is a server configuration, not an app bug.
