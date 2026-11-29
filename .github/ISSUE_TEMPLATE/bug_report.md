---
name: Bug report
about: Something is broken — no fix, no upload, wrong data
labels: bug
---

## What happened

<!-- A clear description. "It stopped working" is not enough. -->

## Environment

* pi-auto version: `pi-auto --version` (or `git log -1` of /opt/pi-auto)
* Board: <!-- e.g. Raspberry Pi 4 Model B Rev 1.2 (aarch64) -->
* OS: <!-- e.g. Raspberry Pi OS 64-bit, release date -->
* HAT: <!-- e.g. Waveshare SIM7600X 4G -->
* SIM fitted: yes / no
* Uplink: Wi-Fi / cellular

## How to reproduce

1.
2.

## Expected vs actual

* Expected:
* Actual:

## Logs

```
$ journalctl -u pi-auto --no-pager | tail -50
(paste here)
```

## Data check

```
$ sqlite3 /opt/pi-auto/data.db "SELECT COUNT(*) FROM gps;"
$ sqlite3 /opt/pi-auto/data.db "SELECT * FROM gps ORDER BY datetime DESC LIMIT 3;"
```
