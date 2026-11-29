/* pi-auto cluster — the PWA that reads your rig.
 *
 * Mode A (Mirror): polls GET {server}/gps/ with the account token (2 s,
 * exponential backoff on failure). The vehicle filter is the legacy `User`
 * header — see docs/api-contract.md in this repo.
 * Mode B (Local): polls GET {localBase}/latest?n=60 at 1 Hz from the Pi's
 * local read-only API, plus /status for queue health.
 *
 * No framework, no build step: one HTML file, this script, one stylesheet.
 * The same build runs against the cloud and against a Pi on the LAN — only
 * config.json (fetched at runtime) and the settings sheet differ.
 */
'use strict';

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------ *
 * Config: config.json defaults, localStorage overrides (the sheet)
 * ------------------------------------------------------------------ */

const STORE_KEY = 'piAutoPwa.v1';

let cfg = {
    mode: 'A',
    server: 'https://api.fleet-track.org',
    token: '',
    vehicle: '',
    localBase: '',
    units: 'metric',
    geo: false,
};

function loadConfig() {
    // Precedence: saved settings (the sheet / pairing) > config.json defaults
    // > built-in fallbacks. config.json ships with the build and only fills
    // gaps — it must never clobber a value the user already saved.
    let saved = null;
    try {
        saved = JSON.parse(localStorage.getItem(STORE_KEY) || 'null');
        if (saved && typeof saved === 'object') Object.assign(cfg, saved);
    } catch (e) { /* corrupted store: start clean */ }

    fetch('./config.json', { cache: 'no-store' }).then((r) => {
        if (!r.ok) return;
        return r.json().then((c) => {
            if (typeof c !== 'object' || c === null) return;
            const map = { server: c.server, vehicle: c.vehicle_name, units: c.units };
            for (const [key, val] of Object.entries(map)) {
                if (val && !(saved && key in saved)) cfg[key] = val;
            }
        });
    }).catch(() => { /* offline first load: defaults win */ });
}

function saveConfig() {
    localStorage.setItem(STORE_KEY, JSON.stringify({
        mode: cfg.mode, server: cfg.server, token: cfg.token,
        vehicle: cfg.vehicle, localBase: cfg.localBase,
        units: cfg.units, geo: cfg.geo,
    }));
}

/* ------------------------------------------------------------------ *
 * Freshness state machine
 *   LIVE < 5 s · STALE 5–15 s · OFFLINE > 15 s or transport failing
 * The word (not the colour) carries the state — a11y rule.
 * ------------------------------------------------------------------ */

const state = {
    started: false,
    lastRow: null,          // newest row seen
    lastOkAt: 0,            // Date.now() of last successful fetch
    failures: 0,
    pollDelay: 2000,        // current backoff (ms)
    wakeLock: null,
};

function rowAgeMs(row) {
    if (!row || !row.utc) return Infinity;
    const t = Date.parse(String(row.utc).replace(' ', 'T') + 'Z');
    if (Number.isNaN(t)) return Infinity;
    // clock skew guard: a "future" fix means the clocks disagree — trust
    // the fetch time instead of showing a negative age.
    return Math.max(0, Date.now() - t);
}

function freshnessState() {
    if (!state.lastRow) return state.failures > 0 ? 'offline' : 'connecting';
    const age = rowAgeMs(state.lastRow);
    if (age < 5000) return 'live';
    if (age < 15000) return 'stale';
    return 'offline';
}

function renderFreshness() {
    const el = $('freshness');
    const word = $('fresh-word');
    const ageEl = $('fresh-age');
    el.className = 'freshness state-' + freshnessState();
    if (!state.lastRow) {
        // never received a row: CONNECTING until the first failure proves
        // the transport is down (OFFLINE), then keep the word honest
        word.textContent = state.failures > 0 ? 'OFFLINE' : 'CONNECTING';
        ageEl.textContent = '';
        return;
    }
    const s = Math.floor(rowAgeMs(state.lastRow) / 1000);
    word.textContent = s < 5 ? 'LIVE' : (s < 15 ? 'STALE' : 'OFFLINE');
    ageEl.textContent = '· updated ' + s + ' s ago';
}

/* ------------------------------------------------------------------ *
 * Rendering — text nodes only; the DOM is static
 * ------------------------------------------------------------------ */

function fmtSpeed(kmh) {
    if (kmh == null || Number.isNaN(+kmh)) return '--';
    const v = cfg.units === 'imperial' ? +kmh * 0.621371 : +kmh;
    return String(Math.round(v));
}

function fmtTemp(c) {
    if (c == null || c === '' || Number.isNaN(+c)) return '—';
    const v = cfg.units === 'imperial' ? +c * 9 / 5 + 32 : +c;
    return String(Math.round(v));
}

function renderRow(row) {
    if (!row) return;
    state.lastRow = row;
    $('speed').textContent = fmtSpeed(row.speed);
    $('unit').textContent = cfg.units === 'imperial' ? 'mph' : 'km/h';

    const obd = { rpm: row.obd_rpm, temp: row.obd_coolant_temp, fuel: row.obd_fuel_level };
    $('rpm').textContent = obd.rpm == null ? '—' : Math.round(+obd.rpm);
    $('temp').textContent = fmtTemp(obd.temp) === '—' ? '—'
        : fmtTemp(obd.temp) + (cfg.units === 'imperial' ? '°F' : '°C');
    $('fuel').textContent = obd.fuel == null ? '—' : Math.round(+obd.fuel) + '%';

    // BLE OBD readings override the vehicle's when fresher (see ble.js section)
    if (ble.lastOkAt > Date.now() - 8000) {
        if (ble.rpm != null) { $('rpm').textContent = Math.round(ble.rpm); $('rpm-src').textContent = 'BLE'; }
        if (ble.temp != null) { $('temp').textContent = fmtTemp(ble.temp) + (cfg.units === 'imperial' ? '°F' : '°C'); $('temp-src').textContent = 'BLE'; }
    } else { $('rpm-src').textContent = ''; $('temp-src').textContent = ''; }

    if (row.latitude != null && row.longitude != null) {
        $('coords').textContent = (+row.latitude).toFixed(5) + ', ' + (+row.longitude).toFixed(5);
        if (row.course != null && !Number.isNaN(+row.course)) {
            $('course-arrow').style.transform = 'rotate(' + (+row.course) + 'deg)';
        }
    }
    $('alt').textContent = row.altitude != null ? Math.round(+row.altitude) + ' m' : '';

    if (row.vehicle_name && !cfg.vehicle) {
        $('vehicle-name').textContent = row.vehicle_name;
    }
}

function renderBanner() {
    const b = $('banner');
    const f = freshnessState();
    let text = '';
    if (!state.started) text = '';
    else if (f === 'offline') {
        if (cfg.mode === 'A') {
            text = state.failures > 0
                ? 'OFFLINE — no data from ' + cfg.server + ' (' + state.failures + ' failed fetch' + (state.failures === 1 ? '' : 'es') + '). Retrying…'
                : 'OFFLINE — waiting for the first position.';
        } else {
            text = 'OFFLINE — cannot reach your Pi at ' + cfg.localBase + '. Is it on this network?';
        }
    } else if (f === 'stale') {
        text = 'STALE — data is older than 5 s. The vehicle may be parked or the uplink slow.';
    }
    b.hidden = !text;
    b.textContent = text;
}

/* ------------------------------------------------------------------ *
 * Mode A — Mirror: GET {server}/gps/  (token, optional User header)
 * ------------------------------------------------------------------ */

async function pollMirror() {
    if (!cfg.token) {
        state.failures += 1;
        setBannerOnce('Set your token or a pairing code in Settings ⚙ to start mirroring.');
        return;
    }
    const headers = { 'Authorization': 'Token ' + cfg.token };
    if (cfg.vehicle) headers['User'] = cfg.vehicle; // legacy vehicle filter
    try {
        const r = await fetch(cfg.server.replace(/\/+$/, '') + '/gps/', {
            headers, cache: 'no-store', signal: AbortSignal.timeout(4000),
        });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const rows = await r.json();
        const row = Array.isArray(rows) ? rows[0] : rows;
        state.failures = 0;
        state.pollDelay = 2000;
        state.lastOkAt = Date.now();
        if (row && row.utc) renderRow(row);
    } catch (e) {
        state.failures += 1;
        // exponential backoff: 2 s → 4 → 8 … capped at 30 s
        state.pollDelay = Math.min(30000, 2000 * Math.pow(2, Math.min(state.failures - 1, 4)));
    }
}

/* ------------------------------------------------------------------ *
 * Mode B — Local: GET {localBase}/latest?n=60 at 1 Hz + /status
 * ------------------------------------------------------------------ */

async function pollLocal() {
    if (!cfg.localBase) {
        setBannerOnce('Set your Pi address in Settings ⚙ (http://<pi>:8181).');
        return;
    }
    try {
        const r = await fetch(cfg.localBase.replace(/\/+$/, '') + '/latest?n=60', {
            cache: 'no-store', signal: AbortSignal.timeout(2500),
        });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        const rows = await r.json();
        state.failures = 0;
        state.lastOkAt = Date.now();
        if (Array.isArray(rows) && rows.length) renderRow(rows[0]); // newest first
    } catch (e) {
        state.failures += 1;
    }
}

let bannerLatched = '';
function setBannerOnce(text) {
    if (bannerLatched === text) return;
    bannerLatched = text;
    $('banner').hidden = false;
    $('banner').textContent = text;
    setTimeout(() => { bannerLatched = ''; }, 4000);
}

/* ------------------------------------------------------------------ *
 * Main loop
 * ------------------------------------------------------------------ */

let loopTimer = null;
function scheduleNext() {
    clearTimeout(loopTimer);
    const delay = cfg.mode === 'B' ? 1000 : state.pollDelay;
    loopTimer = setTimeout(tick, delay);
}

async function tick() {
    if (!state.started) return;
    if (cfg.mode === 'A') await pollMirror();
    else await pollLocal();
    renderBanner();
    scheduleNext();
}

/* freshness label ticks at 1 Hz regardless of poll cadence */
setInterval(() => {
    if (state.started) { renderFreshness(); renderBanner(); }
}, 1000);

/* ------------------------------------------------------------------ *
 * Tap gate — the one user gesture that unlocks everything
 * ------------------------------------------------------------------ */

async function startCluster() {
    if (state.started) return;
    state.started = true;
    $('tap-gate').hidden = true;

    // fullscreen + landscape (best effort: iOS Safari refuses both, and
    // that is fine — the PWA added to the home screen is already full-screen)
    try {
        if (!document.fullscreenElement && document.documentElement.requestFullscreen) {
            await document.documentElement.requestFullscreen();
        }
        if (screen.orientation && screen.orientation.lock) {
            await screen.orientation.lock('landscape').catch(() => {});
        }
    } catch (e) { /* not fatal */ }

    acquireWakeLock();
    beepInit();
    startGeo();
    scheduleNext();
}

$('tap-gate').addEventListener('click', startCluster);
$('tap-gate').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') startCluster();
});

/* Screen Wake Lock: re-acquire whenever the tab comes back to view. */
async function acquireWakeLock() {
    try {
        if ('wakeLock' in navigator) {
            state.wakeLock = await navigator.wakeLock.request('screen');
        }
    } catch (e) { /* denied or unsupported — keep going */ }
}
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.started) acquireWakeLock();
});

$('btn-fullscreen').addEventListener('click', async () => {
    try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else if (document.documentElement.requestFullscreen) await document.documentElement.requestFullscreen();
    } catch (e) { /* ignore */ }
});

/* ------------------------------------------------------------------ *
 * Sound gate — a short beep on LIVE → OFFLINE transitions (audio context
 * is created inside the tap gesture, so iOS allows it).
 * ------------------------------------------------------------------ */

let audioCtx = null;
let lastFresh = 'connecting';
function beepInit() {
    try { audioCtx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { /* no audio */ }
}
function beep() {
    if (!audioCtx) return;
    try {
        const o = audioCtx.createOscillator();
        const g = audioCtx.createGain();
        o.type = 'sine'; o.frequency.value = 660;
        g.gain.setValueAtTime(0.12, audioCtx.currentTime);
        g.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.35);
        o.connect(g).connect(audioCtx.destination);
        o.start(); o.stop(audioCtx.currentTime + 0.4);
    } catch (e) { /* ignore */ }
}
setInterval(() => {
    const f = freshnessState();
    if (state.started && lastFresh === 'live' && f === 'offline') beep();
    lastFresh = f;
}, 2000);

/* ------------------------------------------------------------------ *
 * Local sensors — phone GPS (always available) + BLE OBD (Android only)
 * ------------------------------------------------------------------ */

function startGeo() {
    if (!('geolocation' in navigator)) return;
    navigator.geolocation.watchPosition((pos) => {
        const el = $('local-sensor');
        const kmh = pos.coords.speed != null ? pos.coords.speed * 3.6 : null;
        el.hidden = !cfg.geo;
        if (el.hidden) return;
        const spd = kmh != null && !Number.isNaN(kmh)
            ? (cfg.units === 'imperial' ? Math.round(kmh * 0.621371) + ' mph' : Math.round(kmh) + ' km/h')
            : 'no speed';
        el.textContent = 'phone GPS · ' + pos.coords.latitude.toFixed(4) + ', ' +
            pos.coords.longitude.toFixed(4) + ' · ' + spd;
    }, () => { /* denied: the strip stays hidden */ },
    { enableHighAccuracy: true, maximumAge: 5000, timeout: 15000 });
}

/* Web Bluetooth OBD-II (ELM327 over BLE, service 0x1F). Android-only in
 * practice — feature-detected, the button is hidden where unsupported. */
const ble = { device: null, server: null, writeChar: null, readChar: null, rpm: null, temp: null, lastOkAt: 0 };

async function bleAt(cmd) {
    // ELM327 BLE: write command + LF to 0x2A, read the reply from 0x2B.
    const bytes = new TextEncoder().encode(cmd + '\r\n');
    await ble.writeChar.writeValueWithoutResponse(bytes);
    await new Promise((res) => setTimeout(res, 80));
    const buf = await ble.readChar.readValue();
    return new TextDecoder().decode(buf).trim();
}

async function bleConnect() {
    const status = $('obd-status');
    if (!navigator.bluetooth) { status.textContent = 'Web Bluetooth is not available in this browser.'; return; }
    try {
        status.textContent = 'Choose your OBD adapter…';
        ble.device = await navigator.bluetooth.requestDevice({ filters: [{ services: [0x1F] }] });
        ble.server = await ble.device.gatt.connect();
        const service = await ble.server.getPrimaryService(0x1F);
        ble.writeChar = await service.getCharacteristic(0x2A);
        ble.readChar = await service.getCharacteristic(0x2B);
        await bleAt('ATZ');
        await bleAt('ATSP0');
        status.textContent = 'OBD connected: ' + ble.device.name;
        ble.device.addEventListener('gattserverdisconnected', () => {
            ble.server = null; ble.rpm = ble.temp = null;
            $('obd-status').textContent = 'OBD disconnected.';
        });
        setInterval(blePoll, 2000);
        blePoll();
    } catch (e) {
        status.textContent = 'OBD connect failed: ' + e.message;
    }
}

async function blePoll() {
    if (!ble.server || !ble.server.connected) return;
    try {
        const rpmRaw = await bleAt('0C0000000000FF'); // PID 0x0C engine RPM
        if (rpmRaw && !/^ERROR/i.test(rpmRaw)) {
            const hex = rpmRaw.split(/\s+/).slice(1, 3).join('');
            if (/^[0-9A-F]{4}$/i.test(hex)) ble.rpm = (parseInt(hex, 16) - 42) / 4;
        }
        const tRaw = await bleAt('050000000000FF');   // PID 0x05 coolant temp
        if (tRaw && !/^ERROR/i.test(tRaw)) {
            const hex = tRaw.split(/\s+/).slice(1, 2)[0];
            if (/^[0-9A-F]{2}$/i.test(hex)) ble.temp = parseInt(hex, 16) - 48;
        }
        ble.lastOkAt = Date.now();
    } catch (e) { /* adapter dropped: gattserverdisconnected handles it */ }
}

/* ------------------------------------------------------------------ *
 * Settings sheet — native <dialog>, plain form, localStorage
 * ------------------------------------------------------------------ */

const dialog = $('settings');
const form = $('settings-form');

function fillForm() {
    form.mode.value = cfg.mode;
    form.server.value = cfg.server;
    form.token.value = cfg.token;
    form.vehicle.value = cfg.vehicle;
    form.localBase.value = cfg.localBase;
    form.units.value = cfg.units;
    form.geo.checked = !!cfg.geo;
    toggleModeRows();
}

function toggleModeRows() {
    const local = form.mode.value === 'B';
    $('row-server').hidden = local;
    $('row-token').hidden = local;
    $('row-vehicle').hidden = local;
    $('row-localbase').hidden = !local;
    // `hidden` rows are still constraint-validation candidates in some
    // engines, so toggle `required` with the mode too: an empty server must
    // not block a Mode B save (and vice versa).
    form.server.required = !local;
    form.localBase.required = local;
}

form.mode.addEventListener('change', toggleModeRows);

$('btn-settings').addEventListener('click', () => { fillForm(); dialog.showModal(); });

form.addEventListener('submit', (e) => {
    if (form.requestSubmitter && form.requestSubmitter.value !== 'ok') return; // Cancel
    e.preventDefault();
    cfg.mode = form.mode.value;
    cfg.server = form.server.value.trim();
    cfg.token = form.token.value.trim();
    cfg.vehicle = form.vehicle.value.trim();
    cfg.localBase = form.localBase.value.trim();
    cfg.units = form.units.value;
    cfg.geo = form.geo.checked;
    saveConfig();
    $('vehicle-name').textContent = cfg.vehicle || '—';
    $('mode-badge').textContent = cfg.mode === 'A' ? 'MIRROR' : 'LOCAL';
    state.failures = 0;
    state.pollDelay = 2000;
    dialog.close();
    if (state.started) { renderRow(null); startGeo(); scheduleNext(); }
});

/* Pairing: POST {server}/api/v1/pair/ with the 6-digit code. The response
 * carries the token + vehicle name — saved, never echoed into the UI. */
$('btn-pair').addEventListener('click', async () => {
    const status = $('pair-status');
    const code = form.pairCode.value.trim();
    if (!/^[0-9]{6}$/.test(code)) {
        status.className = 'err';
        status.textContent = 'Enter the 6-digit code from the fleet-track dashboard.';
        return;
    }
    status.className = '';
    status.textContent = 'Pairing…';
    try {
        const r = await fetch(form.server.value.trim().replace(/\/+$/, '') + '/api/v1/pair/', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code }),
        });
        const body = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(body.detail || ('HTTP ' + r.status));
        cfg.token = body.token;
        if (body.vehicle_name) { cfg.vehicle = body.vehicle_name; form.vehicle.value = body.vehicle_name; }
        if (body.server) { cfg.server = body.server; form.server.value = body.server; }
        saveConfig();
        $('vehicle-name').textContent = cfg.vehicle || '—';
        status.className = 'ok';
        status.textContent = 'Paired as “' + (cfg.vehicle || 'your vehicle') + '”. Press Save.';
    } catch (e) {
        status.className = 'err';
        status.textContent = 'Pairing failed: ' + e.message;
    }
});

/* BLE button: only where Web Bluetooth exists (Android Chrome). */
if (navigator.bluetooth) $('btn-obd').hidden = false;
$('btn-obd').addEventListener('click', bleConnect);

/* ------------------------------------------------------------------ *
 * Boot
 * ------------------------------------------------------------------ */

// Service worker: relative path so the same build installs at a site root
// or under a sub-path (/pwa/ on app.fleet-track.org). It caches only the
// shell — data always comes from the network.
if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
        navigator.serviceWorker.register('./sw.js').catch(() => { /* http LAN origin: no SW, degraded but functional */ });
    });
}

// Saved settings are applied synchronously by loadConfig(); config.json only
// fills gaps for first-time users, so boot can render immediately.
loadConfig();
$('vehicle-name').textContent = cfg.vehicle || '—';
$('mode-badge').textContent = cfg.mode === 'A' ? 'MIRROR' : 'LOCAL';
$('unit').textContent = cfg.units === 'imperial' ? 'mph' : 'km/h';
