# Contributing to pi-auto

pi-auto is GPL-3.0-or-later. Contributions are welcome under the
[Developer Certificate of Origin](DCO.md) — sign off every commit with
`git commit -s`. There is no separate CLA.

## What you can do without asking

* **Report bugs** — use the bug report issue template. Include the output of
  `pi-auto --version`, your board model, HAT and OS release, plus
  `journalctl -u pi-auto --no-pager | tail -50`.
* **Propose or send a new HAT driver** — see "Adding a device" below. This is
  the most valuable kind of contribution: every supported HAT makes the
  README's compatibility matrix one row more credible.
* **Dashboard / PWA improvements** — `webapp/` is plain HTML/CSS/JS with no
  build step; keep it that way.

## Ground rules

1. **Standard library only in the agent.** The Pi runs a stock Raspberry Pi
   OS image plus `python3-serial`. No `requests`, no pip installs at runtime.
   (`jsonschema` is allowed in `tests/` and CI, never imported by agent code.)
2. **Python 3.7 floor** — the Zero W still ships 3.7. No walrus operator in
   hot paths, no `importlib.metadata`, no `datetime.utcnow()` (use
   `datetime.now(timezone.utc)`).
3. **The wire contract is frozen.** See [`docs/api-contract.md`](docs/api-contract.md).
   Payload changes are additive-only inside the current protocol version; a
   rename or type change is a breaking change and needs a new
   `X-FP-Protocol` version agreed with fleet-track.org first. Contract
   fixtures in `contract/` must keep validating, and CI fails if they don't.
4. **Tests run without hardware.** Every test must pass on a laptop: no
   serial ports, no network, no credentials. Use `hats/fake.py` patterns and
   captured samples (see `tests/`).
5. **Never commit secrets.** `config.json`, `.env`, tokens and Wi-Fi PSKs are
   git-ignored for a reason. If a PR adds one, it will be closed.

## Adding a device (HAT / modem)

A device is a driver module in `hats/` implementing the `Hat` interface from
`hats/base.py`:

* `read_fixes()` — yield normalised `Fix(utc, latitude, longitude, speed)`
  objects forever. This is the only method the core needs.
* `ports()` / `power_on()` / `power_off()` — board-specific wiring and power.
* `internet_up()` — optional; bring up a PDP/PPP context and return the real
  answer (check the AT reply for `OK`; a function that always returns True
  hides the exact fault it exists to report).

Copy `hats/sim7600x.py` as a starting point. Then:

1. Register the name in `HATS` at the top of `run.py`.
2. Add a row to the compatibility table in `README.md` (board × HAT × status)
   and to `docs/compatibility.md`.
3. Add unit tests with captured AT/NMEA samples (no live hardware).
4. Run the full suite: `python -m unittest discover tests -v`.

## Running the tests

```bash
python -m unittest discover tests -v
```

No venv, no dependencies beyond the standard library and `jsonschema` for the
contract tests (`pip install jsonschema` once on your dev machine).

## Pull request checklist

* [ ] `git commit -s` on every commit
* [ ] `python -m unittest discover tests -v` passes
* [ ] No new runtime dependency beyond `python3-serial`
* [ ] Payload changes are additive; contract fixtures still validate
* [ ] README compatibility table updated (device PRs)
