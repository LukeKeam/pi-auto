# Compatibility matrix

What pi-auto runs on, what is verified against real hardware, and what the
installer does when a combination isn't supported.

## Supported combinations

| Board | OS | HAT | GPS source | Status |
|---|---|---|---|---|
| Raspberry Pi 4 Model B (4 GB) | Raspberry Pi OS Trixie (64-bit), Bookworm (64-bit) | Waveshare SIM7600X 4G (SIM7600E-H) | raw NMEA on `/dev/ttyUSB1` | **Verified** — the reference rig, live on fleet-track.org |
| Raspberry Pi 5 | Bookworm (64-bit) / Trixie | Waveshare SIM7600X 4G | raw NMEA on `/dev/ttyUSB1` | Expected to work (same HAT, same ports as Pi 4); not yet exercised |
| Raspberry Pi Zero 2 W | Bookworm (64-bit) | Waveshare SIM7080G Cat-M/NB-IoT | `AT+CGNSINF` on `/dev/ttyUSB3` | Supported — the original prototype platform |

## Not supported (and what the installer says)

| Combination | Why | Installer behaviour |
|---|---|---|
| Original Raspberry Pi Zero W | 32-bit only; buster is EOL and has no Bookworm image | board string doesn't match a supported model → `ERROR: unrecognised board ... Pass --hat=... and see docs/compatibility.md`. Fix: use a Zero 2 W or Pi 4. |
| Any non-Debian OS (Ubuntu, Alpine, ...) | the installer uses `apt-get` and assumes Raspberry Pi OS paths | `ERROR: unsupported OS: <name>. pi-auto needs Raspberry Pi OS (Debian). See docs/compatibility.md` |
| No systemd | the agent is a systemd service; there is no init fallback | `ERROR: no systemd on PATH ... Boot into multi-user target and retry.` |
| Unknown board with no `--hat=` | we would rather fail loudly than misconfigure the serial port | `ERROR: unrecognised board: '<model>'. Pass --hat=sim7600x or --hat=sim7080g, ...` |

## HAT details

### SIM7600X (Waveshare "SIM7600X 4G HAT")

* AT port: `/dev/serial0` (PL011 on GPIO14/15) — requires
  `enable_uart=1` plus `dtoverlay=miniuart-bt` in `config.txt` so Bluetooth
  stays alive for the OBD dongle.
* GNSS: raw NMEA stream on `/dev/ttyUSB1` (USB, not UART).
* Cellular uplink: PPP on `/dev/ttyUSB2` (sakis3g) when no Wi-Fi is present.
* GPS antenna must be **active** and seated in the GNSS u.FL socket (not MAIN).

### SIM7080G (Waveshare Cat-M/NB-IoT HAT)

* AT + GNSS on `/dev/ttyUSB3` (USB only — the GPIO UART path needs the 40-pin
  header soldered, which a Zero W often lacks).
* Jumper block: **VCC ↔ 3V3** and **PWR ↔ P7**. VCC ↔ 5V will damage the Pi.
* PWRKEY is an inverting toggle, not a power switch — pulse ~2.5 s HIGH to
  turn on; check the LEDs before pulsing (a blind pulse can flip it off).
* GNSS antenna must be **active** (the HAT does not bias the pad).

## Ports

| Port | What |
|---|---|
| 8181 | Local read-only API (`/status`, `/latest`, `/config`) — LAN, see `local-api.md` |
| 8090 | **not used by pi-auto** — that is the fleet-track platform's web container on shared machines |

## Upgrades and data

* Re-running `install.sh` upgrades in place (`git fetch` + `reset --hard`).
  `config.json` and `data.db` are untouched, so pairing and buffered fixes
  survive.
* A *fresh* clone (deleted install dir) starts with an empty buffer — buffered
  but unuploaded fixes are lost. The upgrade path never does this.
* `install.sh --uninstall` removes everything: service, unit file, install
  directory (including `data.db`) and the `pi-auto` system user.
