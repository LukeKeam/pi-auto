---
name: New device / HAT
about: Propose or contribute a driver for a HAT, modem or OBD reader
labels: device
---

## Device

* Board: <!-- Raspberry Pi model + arch (armv6l / armv7l / aarch64) -->
* HAT / module: <!-- vendor, part number, link if public -->
* Modem chip: <!-- e.g. SIMCom SIM7600G, Quectel EC20 -->
* GPS transport: AT commands / raw NMEA stream / gpsd / other — which port?
* OBD (if any): ELM327 over Bluetooth Classic / USB / SocketCAN

## What works today

<!-- Has anyone driven it by hand? Paste the AT exchange or NMEA sample that
proves the module answers: -->

```
AT+CGMM
SIMCOM_SIM7600G-H
```

## What is missing

* [ ] Driver in `hats/` (see CONTRIBUTING.md → "Adding a device")
* [ ] Board detection row in install.sh
* [ ] Compatibility table entry (README + docs/compatibility.md)
* [ ] Tests with captured samples

## Constraints to know about

<!-- Jumper settings, power requirements (Cat-M1 pulls ~2 A spikes), baud
quirks, antenna type (active vs passive), APN, band config. -->
