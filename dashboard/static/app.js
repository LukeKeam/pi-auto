/* pi-auto dashboard — vanilla JS, no build step.
 *
 * One EventSource drives the whole page. Cards are built once and only their
 * text/attributes update, so a 2 Hz feed never re-lays out the page.
 *
 * Demo mode synthesises the same payload shape so the dashboard can be tested
 * (and installed as a PWA) with no hardware attached.
 */
'use strict';

// ---------------------------------------------------------------- metrics

/* digits = default decimals. RANGES = default gauge scale and warning bands. */
const METRICS = {
  speed:      { unit: 'km/h', label: 'Speed',      digits: 0 },
  rpm:        { unit: 'rpm',  label: 'RPM',        digits: 0 },
  coolant:    { unit: '\u00b0C', label: 'Coolant',  digits: 0 },
  intake:     { unit: '\u00b0C', label: 'Intake',   digits: 0 },
  fuel:       { unit: '%',    label: 'Fuel',       digits: 1 },
  battery:    { unit: 'V',    label: 'Battery',    digits: 2 },
  load:       { unit: '%',    label: 'Engine load', digits: 0 },
  satellites: { unit: '',     label: 'Satellites', digits: 0 },
  lat:        { unit: '\u00b0', label: 'Latitude',  digits: 5 },
  lon:        { unit: '\u00b0', label: 'Longitude', digits: 5 },
  altitude:   { unit: 'm',    label: 'Altitude',   digits: 1 },
  heading:    { unit: '\u00b0', label: 'Heading',   digits: 0 },
  gps_speed:  { unit: 'km/h', label: 'GPS speed',  digits: 1 },
};

const RANGES = {
  speed:      { min: 0, max: 160, warn: 120, danger: 140 },
  rpm:        { min: 0, max: 7000, warn: 5500, danger: 6500 },
  coolant:    { min: 40, max: 130, warn: 105, danger: 118 },
  intake:     { min: -10, max: 80 },
  fuel:       { min: 0, max: 100, warn: 15 },
  battery:    { min: 10, max: 15, warn: 11.8 },
  load:       { min: 0, max: 100 },
  satellites: { min: 0, max: 16 },
  lat:        { min: -90, max: 90 },
  lon:        { min: -180, max: 180 },
  altitude:   { min: 0, max: 500 },
  heading:    { min: 0, max: 360 },
  gps_speed:  { min: 0, max: 160 },
};

const WIDGETS = ['gauge', 'digital', 'bar', 'spark', 'map', 'list'];

const DEFAULT_TABS = [
  {
    name: 'Drive',
    cols: 2,
    cards: [
      { widget: 'gauge', metric: 'speed' },
      { widget: 'gauge', metric: 'rpm' },
      { widget: 'digital', metric: 'coolant' },
      { widget: 'digital', metric: 'satellites' },
    ],
  },
  {
    name: 'Map',
    cols: 1,
    cards: [{ widget: 'map', metric: 'lat' }],
  },
  {
    name: 'All',
    cols: 2,
    cards: [
      { widget: 'list', metric: 'speed' },
      { widget: 'bar', metric: 'fuel' },
      { widget: 'spark', metric: 'speed' },
    ],
  },
];

// ---------------------------------------------------------------- storage

const LS = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch (e) { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* quota */ }
  },
  del(key) { try { localStorage.removeItem(key); } catch (e) { /* ignore */ } },
};

const settings = {
  theme: LS.get('pa.theme', 'dark'),
  gauge: LS.get('pa.gauge', 'analog'),
  units: LS.get('pa.units', 'metric'),
  demo: LS.get('pa.demo', false),
  wake: LS.get('pa.wake', false),
  hw: LS.get('pa.hw', 'gps'),
  token: LS.get('pa.token', ''),
};

const THEMES = ['dark', 'light', 'contrast', 'amber'];

function clone(value) { return JSON.parse(JSON.stringify(value)); }

let uidSeq = 0;
function uid(prefix) {
  uidSeq += 1;
  return prefix + Date.now().toString(36).slice(-4) + uidSeq.toString(36);
}

function normaliseTabs(raw) {
  /* Defaults are plain data with no ids, so they must go through the same
   * mapping as saved layouts — otherwise every tab has id === undefined and
   * the tab bar cannot tell them apart. */
  const source = Array.isArray(raw) && raw.length ? raw : clone(DEFAULT_TABS);
  const out = [];
  source.forEach(tab => {
    if (!tab || !Array.isArray(tab.cards)) return;
    out.push({
      id: tab.id || uid('t'),
      name: tab.name || 'Tab',
      cols: Math.max(1, Math.min(4, Number(tab.cols) || 1)),
      cards: tab.cards.filter(card => card && METRICS[card.metric]).map(card => ({
        id: card.id || uid('c'),
        widget: WIDGETS.indexOf(card.widget) >= 0 ? card.widget : 'digital',
        metric: card.metric,
        title: card.title || '',
        min: card.min,
        max: card.max,
        warn: card.warn,
        danger: card.danger,
      })),
    });
  });
  if (out.length) return out;
  // Only reachable if DEFAULT_TABS itself is malformed; keep the app alive.
  return [{ id: uid('t'), name: 'Drive', cols: 2, cards: [] }];
}

let tabs = normaliseTabs(LS.get('pa.tabs', null));

// ---------------------------------------------------------------- state

const savedTab = LS.get('pa.activeTab', null);
const state = {
  snap: null,
  source: 'off',            // 'live' | 'demo' | 'off'
  activeTab: tabs.some(tab => tab.id === savedTab) ? savedTab : tabs[0].id,
  track: LS.get('pa.track', []),
  hist: {},
};

const HISTORY_SECONDS = 300;
const TRACK_POINTS = 2000;

// ---------------------------------------------------------------- helpers

function num(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return isFinite(n) ? n : null;
}

function pick(snap, metric) {
  if (!snap) return null;
  const gps = snap.gps || {};
  const obd = snap.obd || {};
  const hardware = snap.hardware || {};
  switch (metric) {
    /* A GPS-only unit has no OBD bus, so fall back to the speed the modem
       already reports. Without this the speed card reads "—" on a unit that
       is plainly moving. */
    case 'speed': return num(obd.speed) !== null ? num(obd.speed) : num(gps.speed);
    case 'rpm': return num(obd.rpm);
    case 'coolant': return num(obd.coolant_temp);
    case 'intake': return num(obd.intake_temp);
    case 'fuel': return num(obd.fuel_level);
    case 'battery': return num(obd.battery_v);
    case 'load': return num(obd.engine_load);
    case 'satellites': return num(hardware.satellites);
    case 'lat': return num(gps.lat);
    case 'lon': return num(gps.lon);
    case 'altitude': return num(gps.altitude);
    case 'heading': return num(gps.heading);
    case 'gps_speed': return num(gps.speed);
    default: return null;
  }
}

function digitsFor(card) {
  const metric = METRICS[card.metric] || {};
  return metric.digits === undefined ? 0 : metric.digits;
}

function fmt(value, digits) {
  if (value === null || value === undefined) return '\u2014';
  return Number(value).toFixed(digits === undefined ? 0 : digits);
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

const SVG_NS = 'http://www.w3.org/2000/svg';
function svg(tag, attrs) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  return node;
}

function cssVar(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

function tabById(id) {
  return tabs.filter(tab => tab.id === id)[0] || tabs[0];
}

// ---------------------------------------------------------------- cards

/* Each builder returns {root, update(snap), destroy()}.
 * update() must never touch the DOM structure. */

function buildGauge(card) {
  const range = RANGES[card.metric] || {};
  const min = card.min !== undefined ? card.min : (range.min !== undefined ? range.min : 0);
  const max = card.max !== undefined ? card.max : (range.max !== undefined ? range.max : 100);
  const warn = card.warn !== undefined ? card.warn : range.warn;
  const danger = card.danger !== undefined ? card.danger : range.danger;
  const metric = METRICS[card.metric];

  const root = el('div', 'card gauge-card');
  root.appendChild(el('div', 'card-title', card.title || metric.label));

  /* Speedometer convention: 225° (bottom-left) sweeping clockwise 270° to
   * -45° (bottom-right), so the gap sits at the bottom under the needle. */
  const W = 200, H = 130, cx = W / 2, cy = H - 26, r = 74;
  const START = 225, SWEEP = 270;

  const node = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'gauge' });
  const polar = deg => {
    const rad = (deg * Math.PI) / 180;
    return [cx + r * Math.cos(rad), cy - r * Math.sin(rad)];
  };
  const arc = (from, to) => {
    const a = polar(from);
    const b = polar(to);
    const large = Math.abs(to - from) > 180 ? 1 : 0;
    return 'M ' + a[0].toFixed(2) + ' ' + a[1].toFixed(2) +
      ' A ' + r + ' ' + r + ' 0 ' + large + ' 1 ' + b[0].toFixed(2) + ' ' + b[1].toFixed(2);
  };
  const fraction = value => {
    if (max === min) return 0;
    return Math.max(0, Math.min(1, (value - min) / (max - min)));
  };

  node.appendChild(svg('path', { d: arc(START, START - SWEEP), class: 'gauge-track' }));
  if (warn !== undefined) {
    node.appendChild(svg('path', { d: arc(START - fraction(warn) * SWEEP, START - SWEEP), class: 'gauge-warn' }));
  }
  if (danger !== undefined) {
    node.appendChild(svg('path', { d: arc(START - fraction(danger) * SWEEP, START - SWEEP), class: 'gauge-danger' }));
  }

  const valueArc = svg('path', { d: '', class: 'gauge-value' });
  node.appendChild(valueArc);

  const needle = svg('line', { x1: cx, y1: cy, x2: cx, y2: cy - r + 10, class: 'gauge-needle' });
  node.appendChild(needle);
  node.appendChild(svg('circle', { cx: cx, cy: cy, r: 3.5, class: 'gauge-hub' }));

  const big = svg('text', { x: cx, y: cy - 14, class: 'gauge-big' });
  big.textContent = '\u2014';
  node.appendChild(big);

  const unit = svg('text', { x: cx, y: cy + 2, class: 'gauge-unit' });
  unit.textContent = metric.unit;
  node.appendChild(unit);

  root.appendChild(node);

  return {
    root,
    update(snap) {
      const value = pick(snap, card.metric);
      big.textContent = fmt(value, digitsFor(card));
      if (value === null) {
        /* Park the needle on the start of the scale. rotate(0) would leave it
         * pointing straight up, which reads as a mid-scale reading. */
        needle.setAttribute('transform', 'rotate(' + (90 - START).toFixed(2) + ' ' + cx + ' ' + cy + ')');
        valueArc.setAttribute('d', '');
        root.classList.add('nodata');
        return;
      }
      root.classList.remove('nodata');
      const angle = START - fraction(value) * SWEEP;
      needle.setAttribute('transform', 'rotate(' + (90 - angle).toFixed(2) + ' ' + cx + ' ' + cy + ')');
      valueArc.setAttribute('d', fraction(value) < 0.005 ? '' : arc(START, angle));
      root.classList.toggle('warn', warn !== undefined && value >= warn && (danger === undefined || value < danger));
      root.classList.toggle('danger', danger !== undefined && value >= danger);
    },
    destroy() {},
  };
}

function buildDigital(card) {
  const metric = METRICS[card.metric];
  const range = RANGES[card.metric] || {};
  const root = el('div', 'card');
  root.appendChild(el('div', 'card-title', card.title || metric.label));
  const value = el('div', 'card-value');
  const text = document.createTextNode('\u2014');
  value.appendChild(text);
  value.appendChild(el('span', 'card-unit', metric.unit));
  root.appendChild(value);

  return {
    root,
    update(snap) {
      const v = pick(snap, card.metric);
      text.nodeValue = fmt(v, digitsFor(card));
      if (v === null) { root.classList.add('nodata'); return; }
      root.classList.remove('nodata');
      const warn = card.warn !== undefined ? card.warn : range.warn;
      const danger = card.danger !== undefined ? card.danger : range.danger;
      root.classList.toggle('warn', warn !== undefined && v >= warn && (danger === undefined || v < danger));
      root.classList.toggle('danger', danger !== undefined && v >= danger);
    },
    destroy() {},
  };
}

function buildBar(card) {
  const metric = METRICS[card.metric];
  const range = RANGES[card.metric] || {};
  const min = card.min !== undefined ? card.min : (range.min !== undefined ? range.min : 0);
  const max = card.max !== undefined ? card.max : (range.max !== undefined ? range.max : 100);

  const root = el('div', 'card');
  root.appendChild(el('div', 'card-title', card.title || metric.label));
  const value = el('div', 'card-value');
  const text = document.createTextNode('\u2014');
  value.appendChild(text);
  value.appendChild(el('span', 'card-unit', metric.unit));
  root.appendChild(value);
  const track = el('div', 'bar-track');
  const fill = el('div', 'bar-fill');
  track.appendChild(fill);
  root.appendChild(track);

  return {
    root,
    update(snap) {
      const v = pick(snap, card.metric);
      text.nodeValue = fmt(v, digitsFor(card));
      if (v === null) {
        fill.style.width = '0%';
        root.classList.add('nodata');
        return;
      }
      root.classList.remove('nodata');
      const pct = max === min ? 0 : Math.max(0, Math.min(100, ((v - min) / (max - min)) * 100));
      fill.style.width = pct.toFixed(1) + '%';
      const warn = card.warn !== undefined ? card.warn : range.warn;
      root.classList.toggle('warn', warn !== undefined && v >= warn);
    },
    destroy() {},
  };
}

function buildSpark(card) {
  const metric = METRICS[card.metric];
  const root = el('div', 'card');
  root.appendChild(el('div', 'card-title', card.title || metric.label));
  const value = el('div', 'card-value');
  const text = document.createTextNode('\u2014');
  value.appendChild(text);
  value.appendChild(el('span', 'card-unit', metric.unit));
  root.appendChild(value);

  const W = 220, H = 46;
  const node = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'spark', preserveAspectRatio: 'none' });
  const area = svg('path', { d: '', class: 'spark-area' });
  const line = svg('path', { d: '', class: 'spark-line' });
  node.appendChild(area);
  node.appendChild(line);
  root.appendChild(node);

  return {
    root,
    update(snap) {
      const v = pick(snap, card.metric);
      text.nodeValue = fmt(v, digitsFor(card));
      const series = state.hist[card.metric] || [];
      if (series.length < 2) { area.setAttribute('d', ''); line.setAttribute('d', ''); return; }
      let lo = Infinity, hi = -Infinity;
      series.forEach(point => {
        if (point.v < lo) lo = point.v;
        if (point.v > hi) hi = point.v;
      });
      if (hi === lo) { hi += 1; lo -= 1; }
      const span = hi - lo;
      let d = '';
      series.forEach((point, index) => {
        const x = (index / (series.length - 1)) * W;
        const y = H - ((point.v - lo) / span) * H;
        d += (index === 0 ? 'M ' : ' L ') + x.toFixed(1) + ' ' + y.toFixed(1);
      });
      line.setAttribute('d', d);
      area.setAttribute('d', d + ' L ' + W + ' ' + H + ' L 0 ' + H + ' Z');
    },
    destroy() {},
  };
}

function buildList(card) {
  const keys = ['speed', 'rpm', 'coolant', 'intake', 'fuel', 'battery', 'load', 'satellites', 'lat', 'lon', 'altitude', 'heading'];
  const root = el('div', 'card list-card');
  root.appendChild(el('div', 'card-title', card.title || 'All signals'));
  const table = el('div', 'list');
  const cells = {};
  keys.forEach(key => {
    const row = el('div', 'list-row');
    row.appendChild(el('span', 'list-key', METRICS[key].label));
    const cell = el('span', 'list-value', '\u2014');
    row.appendChild(cell);
    table.appendChild(row);
    cells[key] = cell;
  });
  root.appendChild(table);

  return {
    root,
    update(snap) {
      keys.forEach(key => {
        const v = pick(snap, key);
        cells[key].textContent = v === null ? '\u2014' : fmt(v, METRICS[key].digits) + ' ' + METRICS[key].unit;
      });
    },
    destroy() {},
  };
}

/* Leaflet when the vendored library is present, plain canvas track otherwise. */
function buildMap(card) {
  const root = el('div', 'card map-card');
  const holder = el('div', 'map-holder');
  root.appendChild(holder);
  const hint = el('div', 'map-hint', 'no fix yet');
  root.appendChild(hint);

  let map = null;
  let canvas = null;
  let polyline = null;
  let marker = null;
  let started = false;

  function initLeaflet() {
    if (typeof L === 'undefined' || !L.map) return false;
    try {
      map = L.map(holder, { zoomControl: true, attributionControl: true }).setView([-27.47, 153.03], 15);
      L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
        maxZoom: 19,
        attribution: '&copy; OpenStreetMap',
      }).addTo(map);
      polyline = L.polyline([], { color: cssVar('--accent', '#4ade80'), weight: 4 }).addTo(map);
      marker = L.circleMarker([-27.47, 153.03], {
        radius: 7, color: cssVar('--accent', '#4ade80'), fillColor: cssVar('--accent', '#4ade80'), fillOpacity: 1,
      }).addTo(map);
      return true;
    } catch (e) {
      map = null;
      return false;
    }
  }

  function initCanvas() {
    canvas = el('canvas', 'map-canvas');
    holder.appendChild(canvas);
  }

  function drawCanvas() {
    if (!canvas) return;
    const width = holder.clientWidth || 300;
    const height = holder.clientHeight || 200;
    const dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const points = state.track;
    if (points.length < 2) return;

    let minLat = Infinity, maxLat = -Infinity, minLon = Infinity, maxLon = -Infinity;
    points.forEach(point => {
      minLat = Math.min(minLat, point.lat);
      maxLat = Math.max(maxLat, point.lat);
      minLon = Math.min(minLon, point.lon);
      maxLon = Math.max(maxLon, point.lon);
    });
    const pad = 14;
    const spanLat = Math.max(maxLat - minLat, 1e-6);
    const spanLon = Math.max(maxLon - minLon, 1e-6);
    const scale = Math.min((width - pad * 2) / spanLon, (height - pad * 2) / spanLat);
    const x = lon => pad + (lon - minLon) * scale;
    const y = lat => height - pad - (lat - minLat) * scale;

    ctx.beginPath();
    points.forEach((point, index) => {
      if (index === 0) ctx.moveTo(x(point.lon), y(point.lat));
      else ctx.lineTo(x(point.lon), y(point.lat));
    });
    ctx.strokeStyle = cssVar('--accent', '#4ade80');
    ctx.lineWidth = 3;
    ctx.stroke();
  }

  return {
    root,
    update(snap) {
      if (!started) {
        started = true;
        if (!initLeaflet()) initCanvas();
      }

      const gps = (snap && snap.gps) || {};
      const lat = num(gps.lat);
      const lon = num(gps.lon);
      const fixed = lat !== null && lon !== null && !(lat === 0 && lon === 0);
      hint.hidden = fixed;

      if (fixed) {
        const last = state.track[state.track.length - 1];
        if (!last || last.lat !== lat || last.lon !== lon) {
          state.track.push({ lat: lat, lon: lon, t: Date.now() });
          if (state.track.length > TRACK_POINTS) state.track.splice(0, state.track.length - TRACK_POINTS);
          LS.set('pa.track', state.track.slice(-400));
        }
      }

      if (map) {
        const path = state.track.map(point => [point.lat, point.lon]);
        polyline.setLatLngs(path);
        if (fixed) marker.setLatLng([lat, lon]);
        if (fixed) map.setView([lat, lon], map.getZoom(), { animate: false });
        map.invalidateSize();
      } else if (canvas) {
        drawCanvas();
      }
    },
    destroy() {
      if (map) { try { map.remove(); } catch (e) { /* ignore */ } map = null; }
    },
  };
}

function buildCard(card) {
  /* The gauge style setting turns needle gauges into digital readouts without
   * touching the saved layout — the card stays a "gauge" card. */
  const widget = card.widget === 'gauge' && settings.gauge === 'digital' ? 'digital' : card.widget;
  switch (widget) {
    case 'gauge': return buildGauge(card);
    case 'bar': return buildBar(card);
    case 'spark': return buildSpark(card);
    case 'map': return buildMap(card);
    case 'list': return buildList(card);
    default: return buildDigital(card);
  }
}

// ---------------------------------------------------------------- view

const view = document.getElementById('view');
const tabsBar = document.getElementById('tabs');
const badge = document.getElementById('badge');

let mounted = [];

function renderTabs() {
  tabsBar.innerHTML = '';
  tabs.forEach(tab => {
    const button = el('button', 'tab' + (tab.id === state.activeTab ? ' active' : ''), tab.name);
    button.type = 'button';
    button.onclick = () => {
      state.activeTab = tab.id;
      LS.set('pa.activeTab', tab.id);
      renderTabs();
      renderView();
    };
    tabsBar.appendChild(button);
  });
}

function renderView() {
  mounted.forEach(item => { try { item.instance.destroy(); } catch (e) { /* ignore */ } });
  mounted = [];
  view.innerHTML = '';

  const tab = tabById(state.activeTab);
  view.className = 'cols-' + (tab.cols || 1);

  tab.cards.forEach(card => {
    const instance = buildCard(card);
    mounted.push({ card: card, instance: instance });
    view.appendChild(instance.root);
  });

  if (state.snap) applySnapshot(state.snap);
}

function applySnapshot(snap) {
  mounted.forEach(item => {
    try { item.instance.update(snap); } catch (e) { /* one broken card must not stop the feed */ }
  });
}

// ---------------------------------------------------------------- feed

function setStatus(kind) {
  const dot = document.getElementById('dot');
  if (dot) dot.className = 'dot ' + kind;
}

function onSnapshot(snap, source) {
  if (!snap) return;
  state.snap = snap;
  state.source = source || state.source;

  const now = Date.now();
  Object.keys(METRICS).forEach(key => {
    const value = pick(snap, key);
    if (value === null) return;
    const series = state.hist[key] || (state.hist[key] = []);
    series.push({ t: now, v: value });
    while (series.length && now - series[0].t > HISTORY_SECONDS * 1000) series.shift();
  });

  if (badge) badge.hidden = state.source !== 'demo';
  setStatus(snap.stale ? 'stale' : 'live');
  const title = document.getElementById('title');
  if (title) title.textContent = snap.vehicle || 'pi-auto';
  applySnapshot(snap);
}

let source = null;

function connect() {
  if (source) { try { source.close(); } catch (e) { /* ignore */ } source = null; }
  setStatus('off');
  const query = settings.token ? '?token=' + encodeURIComponent(settings.token) : '';
  source = new EventSource('/events' + query);
  source.onmessage = event => {
    try {
      onSnapshot(JSON.parse(event.data), 'live');
    } catch (e) { /* malformed frame */ }
  };
  source.onerror = () => setStatus('off');
}

/* ---- demo driver ---- */
const demo = {
  timer: null,
  lat: -27.47,
  lon: 153.03,
  heading: 0,
  speed: 0,

  step() {
    const t = Date.now() / 1000;
    this.speed = 55 + 25 * Math.sin(t / 40);
    this.heading = (this.heading + 1.2) % 360;
    const radians = (this.heading * Math.PI) / 180;
    const metres = (this.speed / 3.6) * 2;
    this.lat += (metres * Math.cos(radians)) / 111320;
    this.lon += (metres * Math.sin(radians)) / (111320 * Math.cos((this.lat * Math.PI) / 180));

    return {
      timestamp: t,
      vehicle: 'pi-auto demo',
      stale: false,
      hardware: {
        obd_connected: true,
        gps_fix: true,
        satellites: 9 + Math.round(2 * Math.sin(t / 20)),
      },
      obd: {
        speed: this.speed,
        rpm: 900 + this.speed * 26,
        coolant_temp: 88 + Math.sin(t / 30),
        intake_temp: 31 + Math.sin(t / 25),
        fuel_level: 61 - ((t % 3600) / 3600) * 4,
        battery_v: 13.9,
        engine_load: 25 + this.speed / 2,
      },
      gps: {
        lat: this.lat,
        lon: this.lon,
        speed: this.speed,
        heading: this.heading,
        altitude: 42,
      },
    };
  },

  start() {
    if (this.timer) return;
    const tick = () => onSnapshot(this.step(), 'demo');
    tick();
    this.timer = setInterval(tick, 2000);
  },

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  },
};

// ---------------------------------------------------------------- settings

function openSettings() {
  document.getElementById('set-theme').value = settings.theme;
  document.getElementById('set-gauge').value = settings.gauge;
  document.getElementById('set-units').value = settings.units;
  document.getElementById('set-demo').checked = !!settings.demo;
  document.getElementById('set-wake').checked = !!settings.wake;
  document.getElementById('set-stream').textContent = location.origin + '/events';
  document.getElementById('set-note').textContent = settings.demo
    ? 'Demo mode is on — the cards show synthetic data.'
    : 'Live data from the Pi. Layout and settings are stored on this device.';
  document.getElementById('settings').hidden = false;
}

function closeSettings() {
  document.getElementById('settings').hidden = true;
}

function bindSettings() {
  document.getElementById('btn-settings').onclick = openSettings;
  document.getElementById('btn-close').onclick = closeSettings;

  document.getElementById('set-theme').onchange = event => {
    settings.theme = event.target.value;
    LS.set('pa.theme', settings.theme);
    document.documentElement.dataset.theme = settings.theme;
    renderView();
  };

  document.getElementById('set-gauge').onchange = event => {
    settings.gauge = event.target.value;
    LS.set('pa.gauge', settings.gauge);
    renderView();
  };

  document.getElementById('set-units').onchange = event => {
    settings.units = event.target.value;
    LS.set('pa.units', settings.units);
    renderView();
  };

  document.getElementById('set-demo').onchange = event => {
    settings.demo = event.target.checked;
    LS.set('pa.demo', settings.demo);
    if (settings.demo) {
      if (source) { source.close(); source = null; }
      demo.start();
    } else {
      demo.stop();
      state.track = [];
      LS.del('pa.track');
      connect();
    }
    closeSettings();
  };

  document.getElementById('set-wake').onchange = async event => {
    settings.wake = event.target.checked;
    LS.set('pa.wake', settings.wake);
    if (settings.wake && 'wakeLock' in navigator) {
      try { await navigator.wakeLock.request('screen'); } catch (e) { /* unsupported */ }
    }
  };

  /* Hardware mode is advisory: it records what the Pi is expected to have so
     the dashboard can be read without guessing. */
  const hw = document.getElementById('set-hw');
  if (hw) {
    hw.value = settings.hw;
    hw.onchange = event => {
      settings.hw = event.target.value;
      LS.set('pa.hw', settings.hw);
    };
  }

  /* Only needed when the server is started with --token. */
  const token = document.getElementById('set-token');
  if (token) {
    token.value = settings.token;
    token.onchange = event => {
      settings.token = event.target.value.trim();
      LS.set('pa.token', settings.token);
      connect();
    };
  }

  document.getElementById('btn-export').onclick = () => {
    const blob = new Blob([JSON.stringify(tabs, null, 2)], { type: 'application/json' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'pi-auto-layout.json';
    link.click();
    URL.revokeObjectURL(link.href);
  };

  document.getElementById('btn-import').onclick = () => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'application/json';
    input.onchange = () => {
      const file = input.files && input.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          tabs = normaliseTabs(JSON.parse(String(reader.result)));
          saveTabs();
          state.activeTab = tabs[0].id;
          renderTabs();
          renderView();
          closeSettings();
        } catch (e) {
          alert('That file is not a pi-auto layout.');
        }
      };
      reader.readAsText(file);
    };
    input.click();
  };

  document.getElementById('btn-reset').onclick = () => {
    if (!confirm('Reset tabs and cards to the defaults?')) return;
    tabs = clone(DEFAULT_TABS);
    saveTabs();
    state.activeTab = tabs[0].id;
    renderTabs();
    renderView();
    closeSettings();
  };
}

function saveTabs() {
  LS.set('pa.tabs', tabs);
  LS.set('pa.activeTab', state.activeTab);
}

// ---------------------------------------------------------------- editor

function openEditor() {
  const body = document.getElementById('editor-panel');
  body.innerHTML = '';

  const tab = tabById(state.activeTab);
  body.appendChild(el('h2', '', 'Layout editor'));

  const tabRow = el('div', 'editor-tabs');
  tabs.forEach(item => {
    const button = el('button', 'editor-tab' + (item.id === tab.id ? ' active' : ''), item.name);
    button.type = 'button';
    button.onclick = () => {
      state.activeTab = item.id;
      LS.set('pa.activeTab', item.id);
      renderTabs();
      renderView();
      openEditor();
    };
    tabRow.appendChild(button);
  });
  body.appendChild(tabRow);

  const nameRow = el('label', 'row');
  nameRow.appendChild(el('span', '', 'Tab name'));
  const nameInput = el('input', 'editor-input');
  nameInput.type = 'text';
  nameInput.value = tab.name;
  nameInput.onchange = () => {
    tab.name = nameInput.value.trim() || tab.name;
    saveTabs();
    renderTabs();
    openEditor();
  };
  nameRow.appendChild(nameInput);
  body.appendChild(nameRow);

  const colsRow = el('label', 'row');
  colsRow.appendChild(el('span', '', 'Cards per row'));
  const colsSelect = document.createElement('select');
  [1, 2, 3, 4].forEach(n => {
    const option = document.createElement('option');
    option.value = String(n);
    option.textContent = String(n);
    if (tab.cols === n) option.selected = true;
    colsSelect.appendChild(option);
  });
  colsSelect.onchange = () => {
    tab.cols = Number(colsSelect.value);
    saveTabs();
    renderView();
  };
  colsRow.appendChild(colsSelect);
  body.appendChild(colsRow);

  body.appendChild(el('h3', '', 'Cards'));
  tab.cards.forEach((card, index) => {
    body.appendChild(cardEditor(tab, card, index));
  });

  const actions = el('div', 'editor-actions');

  const addCard = el('button', '', '+ Add card');
  addCard.type = 'button';
  addCard.onclick = () => {
    tab.cards.push({ id: uid('c'), widget: 'digital', metric: 'speed' });
    saveTabs();
    renderView();
    openEditor();
  };
  actions.appendChild(addCard);

  const addTab = el('button', '', '+ Add tab');
  addTab.type = 'button';
  addTab.onclick = () => {
    const fresh = { id: uid('t'), name: 'New tab', cols: 2, cards: [] };
    tabs.push(fresh);
    state.activeTab = fresh.id;
    saveTabs();
    renderTabs();
    renderView();
    openEditor();
  };
  actions.appendChild(addTab);

  const delTab = el('button', 'danger', 'Delete tab');
  delTab.type = 'button';
  delTab.onclick = () => {
    if (tabs.length <= 1) { alert('At least one tab is required.'); return; }
    if (!confirm('Delete the tab "' + tab.name + '"?')) return;
    tabs = tabs.filter(item => item.id !== tab.id);
    state.activeTab = tabs[0].id;
    saveTabs();
    renderTabs();
    renderView();
    openEditor();
  };
  actions.appendChild(delTab);
  body.appendChild(actions);

  const done = el('button', 'wide', 'Done');
  done.type = 'button';
  done.onclick = () => {
    document.getElementById('editor').hidden = true;
    renderView();
  };
  body.appendChild(done);

  document.getElementById('editor').hidden = false;
}

function cardEditor(tab, card, index) {
  const box = el('div', 'editor-card');

  const head = el('div', 'editor-card-head');
  head.appendChild(el('span', '', 'Card ' + (index + 1)));

  const up = el('button', 'mini', '\u2191');
  up.type = 'button';
  up.title = 'Move up';
  up.onclick = () => {
    if (index === 0) return;
    tab.cards.splice(index - 1, 0, tab.cards.splice(index, 1)[0]);
    saveTabs();
    renderView();
    openEditor();
  };
  head.appendChild(up);

  const down = el('button', 'mini', '\u2193');
  down.type = 'button';
  down.title = 'Move down';
  down.onclick = () => {
    if (index >= tab.cards.length - 1) return;
    tab.cards.splice(index + 1, 0, tab.cards.splice(index, 1)[0]);
    saveTabs();
    renderView();
    openEditor();
  };
  head.appendChild(down);

  const remove = el('button', 'mini danger', '\u00d7');
  remove.type = 'button';
  remove.title = 'Remove card';
  remove.onclick = () => {
    tab.cards.splice(index, 1);
    saveTabs();
    renderView();
    openEditor();
  };
  head.appendChild(remove);
  box.appendChild(head);

  const widgetRow = el('label', 'row');
  widgetRow.appendChild(el('span', '', 'Widget'));
  const widgetSelect = document.createElement('select');
  WIDGETS.forEach(widget => {
    const option = document.createElement('option');
    option.value = widget;
    option.textContent = widget;
    if (card.widget === widget) option.selected = true;
    widgetSelect.appendChild(option);
  });
  widgetSelect.onchange = () => {
    card.widget = widgetSelect.value;
    saveTabs();
    renderView();
    openEditor();
  };
  widgetRow.appendChild(widgetSelect);
  box.appendChild(widgetRow);

  const metricRow = el('label', 'row');
  metricRow.appendChild(el('span', '', 'Metric'));
  const metricSelect = document.createElement('select');
  Object.keys(METRICS).forEach(key => {
    const option = document.createElement('option');
    option.value = key;
    option.textContent = METRICS[key].label + ' (' + METRICS[key].unit + ')';
    if (card.metric === key) option.selected = true;
    metricSelect.appendChild(option);
  });
  metricSelect.onchange = () => {
    card.metric = metricSelect.value;
    saveTabs();
    renderView();
    openEditor();
  };
  metricRow.appendChild(metricSelect);
  box.appendChild(metricRow);

  return box;
}

// ---------------------------------------------------------------- boot

document.documentElement.dataset.theme = THEMES.indexOf(settings.theme) >= 0 ? settings.theme : 'dark';
/* A saved tab id can be stale (layout reset, ids regenerated), so only honour
 * it when it still points at a tab that exists. */
const bootTab = LS.get('pa.activeTab', null);
state.activeTab = tabs.some(tab => tab.id === bootTab) ? bootTab : tabs[0].id;
bindSettings();
document.getElementById('btn-edit').onclick = openEditor;
renderTabs();
renderView();
setStatus('off');

if (settings.demo) {
  demo.start();
} else {
  connect();
}

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => { /* http origin */ });
  });
}
