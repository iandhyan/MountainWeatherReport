'use strict';
/* Pattern: the large-scale weather pattern from the analysis to day 16 (NOAA GEFS ensemble mean), drawn over a map.
   Contours, shading, high and low centers are computed here from the fields the server sends; nothing is typed. */

const PT = { meta: null, data: {}, j: 0, mean: null, view: 'storm', opts: {}, playing: false, timer: null, urls: new Map(), point: null, map: null, overlay: null, sizes: null, tracks: [], reliable: 168, trackLayer: null, events: [], extent: 'sel', slow: false };
const STEP_MS = 800;                 // time on each 6-hour frame while playing; midnight UTC frames (a new day) are held twice as long
const SLOW = 1.6;                    // multiplier when the Slow button is on
const CO = { lat: 39.5, lon: -106.0 };

// ---- banded color scales: colors has one more entry than edges; band k = number of edges <= value; null = not painted ----
const SHADES = {
  z500_anom: { title: 'Height vs normal', unit: 'm', edges: [-120, -90, -60, -40, -20, -8, 8, 20, 40, 60, 90, 120],
    colors: ['#26408f', '#2f5fb8', '#4a85d0', '#78a9e0', '#a6c7ec', '#d0e1f4', null, '#f6dcc0', '#f2bd8c', '#ea9a5c', '#dd7336', '#c4501f', '#9a3412'] },
  mslp: { title: 'Sea-level pressure', unit: 'hPa', edges: [1000, 1006, 1012, 1018, 1024, 1030],
    colors: ['#8fb0dd', '#b4c9e8', '#d9e3f2', null, '#f6e2cf', '#f0cba6', '#e6b07d'] },
  jet: { title: '250 mb wind speed', unit: 'm/s', edges: [20, 30, 40, 50, 60, 70, 80],
    colors: [null, '#e8e3f4', '#cdc3e8', '#ad9fd8', '#8a78c4', '#6a52ab', '#4b3590', '#2f1f6b'] },
  front: { title: '850 mb temperature gradient (front proxy)', unit: 'K per 100 km', edges: [0.5, 1, 1.5, 2, 3, 4],
    colors: [null, '#fde7c8', '#fbcf94', '#f6b062', '#ee8a35', '#d9631a', '#a8430f'] },
  z500_sd: { title: '500 mb height spread between members', unit: 'm', edges: [10, 20, 30, 45, 60, 80, 100],
    colors: [null, '#e3efe9', '#c2dfd1', '#98c9b5', '#6cae98', '#478f7d', '#2f7062', '#1b5247'] },
};
// what each tab draws: shading, contour lines, and whether high and low centers are marked
const VIEWS = [
  { id: 'storm', label: '500 mb', title: '500 mb height anomaly', shade: 'z500_anom', contour: null, hl: false, labels: true, arrows: false, tracks: true,
    key: ['Blue: 500 mb height below normal (trough). Orange: above normal (ridge).', 'Red line: track of a surface low, one dot per day, dashed beyond day 7 (low confidence). The label is the first day the low enters the Rockies region (35–46°N, 104–115°W).', 'Bold lines enter that region; thin grey lines do not.'] },
  { id: 'mslp', label: 'Pressure', title: 'Sea-level pressure', shade: 'mslp', contour: { layer: 'mslp', step: 4, major: 20, unit: 'hPa' }, hl: true, arrows: false, tracks: true,
    key: ['H and L: surface high and low pressure centers, with central pressure in hPa.', 'Red line: track of a low. Closely spaced isobars indicate strong wind.'] },
  { id: 'jet', label: 'Jet', title: '250 mb jet stream', shade: 'jet', contour: { layer: 'z500', step: 60, major: 300, unit: 'm', faint: true }, hl: false, labels: false, arrows: false, tracks: false,
    key: ['Purple: 250 mb wind speed (about 30,000 ft). Contours: 500 mb height.', 'A jet from the west or southwest toward the Rockies favors storms; a jet well north or south does not.'] },
  { id: 'spread', label: 'Spread', title: 'Ensemble spread', shade: 'z500_sd', contour: { layer: 'z500', step: 60, major: 300, unit: 'm', faint: true }, hl: false, labels: false, arrows: false, tracks: false,
    key: ['Green: standard deviation of 500 mb height across the 31 members. Darker = lower agreement.', 'Spread grows with lead time; weigh long-range features accordingly.'] },
];
// Winds and Tracks are on or off per tab; a tab starts with its own default until the user flips it
const optOn = (name) => { const k = `${PT.view}.${name}`; return k in PT.opts ? PT.opts[k] : !!view()[name]; };
const view = () => VIEWS.find((v) => v.id === PT.view) || VIEWS[0];
const PRESETS = [['Single frame', null], ['Days 1–5 mean', [24, 120]], ['Days 6–10 mean', [144, 240]], ['Days 8–14 mean', [192, 336]], ['Days 11–15 mean', [264, 360]]];

// ---- packed frames ----
function unpack(fr, cells) {
  const u8 = b64Bytes(fr.frames), raw = new Uint16Array(u8.buffer, u8.byteOffset, u8.byteLength >> 1);
  const frame = (j) => { const o = new Float32Array(cells); for (let i = 0; i < cells; i++) { const v = raw[j * cells + i]; o[i] = v === 65535 ? NaN : v / fr.scale - fr.offset; } return o; };
  return { frame, count: fr.count };
}
async function needLayer(name) {
  if (PT.data[name]) return PT.data[name];
  const g = PT.meta.grid, fr = await api('/api/pattern/frames', { layer: name });
  return (PT.data[name] = unpack(fr, g.nx * g.ny));
}
const stepsOf = () => PT.meta.hours.length;
const hoursOf = (j) => PT.meta.hours[j];
function fieldOf(name) {
  const d = PT.data[name];
  if (!d) return null;
  if (!PT.mean) return d.frame(PT.j);
  const idx = PT.meta.hours.map((hh, j) => [hh, j]).filter(([hh]) => hh >= PT.mean[0] && hh <= PT.mean[1]).map(([, j]) => j);
  const first = d.frame(idx[0]), n = first.length, sum = new Float32Array(n), cnt = new Float32Array(n);
  for (const j of idx) { const f = d.frame(j); for (let i = 0; i < n; i++) if (!Number.isNaN(f[i])) { sum[i] += f[i]; cnt[i]++; } }
  for (let i = 0; i < n; i++) sum[i] = cnt[i] ? sum[i] / cnt[i] : NaN;
  return sum;
}

// ---- time ----
const validDate = (hh) => new Date((PT.meta.init_utc + hh * 3600) * 1000);
const dayFmt = new Intl.DateTimeFormat('en-US', { timeZone: TZ, weekday: 'short', month: 'short', day: 'numeric' });
const hourFmt = new Intl.DateTimeFormat('en-US', { timeZone: TZ, hour: 'numeric' });
const daysOf = (hh) => { const d = hh / 24; return d % 1 ? d.toFixed(2).replace(/0$/, '') : String(d); };
const stepLabel = (hh) => [dayFmt.format(validDate(hh)), `${hourFmt.format(validDate(hh))} · +${daysOf(hh)} d`];
const meanLabel = () => `${dayFmt.format(validDate(PT.mean[0]))} to ${dayFmt.format(validDate(PT.mean[1]))}`;

// ---- geometry: the grid is even in latitude; the map is Mercator ----
function blur(a, nx, ny) {
  const o = new Float32Array(a.length);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
    let s = 0, n = 0;
    for (let dj = -1; dj <= 1; dj++) for (let di = -1; di <= 1; di++) { const jj = j + dj, ii = i + di; if (jj < 0 || ii < 0 || jj >= ny || ii >= nx) continue; const v = a[jj * nx + ii]; if (!Number.isNaN(v)) { s += v; n++; } }
    o[j * nx + i] = n ? s / n : NaN;
  }
  return o;
}
const bandIndex = (v, edges) => { let k = 0; while (k < edges.length && v >= edges[k]) k++; return k; };

// contour segments by marching squares; calls seg(x1, y1, x2, y2) in grid coordinates
function contours(a, nx, ny, level, seg) {
  const at = (i, j) => a[j * nx + i];
  for (let j = 0; j < ny - 1; j++) for (let i = 0; i < nx - 1; i++) {
    const A = at(i, j), B = at(i + 1, j), C = at(i + 1, j + 1), D = at(i, j + 1);       // top-left, top-right, bottom-right, bottom-left
    if (Number.isNaN(A + B + C + D)) continue;
    const c = (A >= level ? 8 : 0) | (B >= level ? 4 : 0) | (C >= level ? 2 : 0) | (D >= level ? 1 : 0);
    if (c === 0 || c === 15) continue;
    const e = {
      t: () => [i + (level - A) / (B - A), j], r: () => [i + 1, j + (level - B) / (C - B)],
      b: () => [i + (level - D) / (C - D), j + 1], l: () => [i, j + (level - A) / (D - A)],
    };
    const pairs = { 1: ['l', 'b'], 2: ['b', 'r'], 3: ['l', 'r'], 4: ['t', 'r'], 6: ['t', 'b'], 7: ['t', 'l'], 8: ['t', 'l'], 9: ['t', 'b'], 11: ['t', 'r'], 12: ['l', 'r'], 13: ['b', 'r'], 14: ['l', 'b'] };
    const list = c === 5 ? [['t', 'l'], ['b', 'r']] : c === 10 ? [['t', 'r'], ['l', 'b']] : [pairs[c]];
    for (const [p, q] of list) { const P1 = e[p](), P2 = e[q](); seg(P1[0], P1[1], P2[0], P2[1]); }
  }
}

// the smallest or largest value of the smoothed field inside a square of +-R cells
function extremes(a, nx, ny, R) {
  const out = [];
  for (let j = R; j < ny - R; j++) for (let i = R; i < nx - R; i++) {
    const v = a[j * nx + i];
    if (Number.isNaN(v)) continue;
    let lo = true, hi = true;
    for (let dj = -R; dj <= R && (lo || hi); dj++) for (let di = -R; di <= R; di++) {
      if (!dj && !di) continue;
      const w = a[(j + dj) * nx + i + di];
      if (w < v) lo = false; if (w > v) hi = false;
      if (!lo && !hi) break;
    }
    if (lo) out.push({ low: true, i, j, v }); else if (hi) out.push({ low: false, i, j, v });
  }
  return out;
}
// surface high and low centers
const centers = (a, nx, ny) => extremes(a, nx, ny, 8).filter((e) => (e.low ? e.v < 1012 : e.v > 1018)).map((e) => ({ ...e, kind: e.low ? 'L' : 'H' }));
// upper-air troughs (height well below normal) and ridges (well above)
const TROUGH_M = 60;
function upperFeatures(a, nx, ny) {
  const all = extremes(a, nx, ny, 10).filter((e) => (e.low ? e.v <= -TROUGH_M : e.v >= TROUGH_M)).sort((p, q) => Math.abs(q.v) - Math.abs(p.v)), keep = [];
  for (const e of all) if (!keep.some((k) => k.low === e.low && Math.hypot(k.i - e.i, k.j - e.j) < 16)) keep.push(e);      // one label per feature: the strongest within 8 degrees
  return keep.map((e) => ({ ...e, kind: e.low ? 'Trough' : 'Ridge' }));
}

// ---- painting one frame ----
const W = 1100;
// the full grid is painted once at about 10 px per degree; the Colorado view paints a smaller window at about 125 px per degree
const HI = { lat_max: 42.5, lat_min: 35.5, lon_min: -111.5, lon_max: -99.5, w: 1500 };
function paintFrame(R) {
  const v = view(), g = PT.meta.grid, nx = g.nx, ny = g.ny;
  R = R || { lat_max: g.lat_max, lat_min: g.lat_min, lon_min: g.lon_min, lon_max: g.lon_max, w: W };
  const ytop = mercY(R.lat_max), ybot = mercY(R.lat_min), w = R.w, lonSpan = R.lon_max - R.lon_min;
  const hh = Math.round((w * (ytop - ybot)) / ((lonSpan * Math.PI) / 180)), fs = R === HI ? 1.5 : 1;      // the sharper Colorado picture is shown at a larger scale, so its text and lines are drawn larger
  const cv = document.createElement('canvas'); cv.width = w; cv.height = hh;
  const ctx = cv.getContext('2d'), img = ctx.createImageData(w, hh);
  const sh = SHADES[v.shade] && fieldOf(v.shade), spec = SHADES[v.shade];
  const px = (x) => ((g.lon_min + (x / (nx - 1)) * (g.lon_max - g.lon_min) - R.lon_min) / lonSpan) * w;
  const py = (y) => { const lat = g.lat_max - (y / (ny - 1)) * (g.lat_max - g.lat_min); return ((ytop - mercY(lat)) / (ytop - ybot)) * hh; };
  if (sh) {
    const rgb = spec.colors.map((c) => (c ? [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)] : null));
    for (let r = 0; r < hh; r++) {
      const lat = unMercY(ytop + ((r + 0.5) / hh) * (ybot - ytop)), sy = Math.min(ny - 1.001, Math.max(0, ((g.lat_max - lat) / (g.lat_max - g.lat_min)) * (ny - 1))), r0 = Math.floor(sy), fr = sy - r0;
      for (let c = 0; c < w; c++) {
        const lon = R.lon_min + ((c + 0.5) / w) * lonSpan, sx = Math.min(nx - 1.001, Math.max(0, ((lon - g.lon_min) / (g.lon_max - g.lon_min)) * (nx - 1))), c0 = Math.floor(sx), fc = sx - c0;
        const a = sh[r0 * nx + c0], b = sh[r0 * nx + c0 + 1], d = sh[(r0 + 1) * nx + c0], e = sh[(r0 + 1) * nx + c0 + 1];
        const val = (a * (1 - fc) + b * fc) * (1 - fr) + (d * (1 - fc) + e * fc) * fr;
        if (Number.isNaN(val)) continue;
        const col = rgb[bandIndex(val, spec.edges)];
        if (!col) continue;
        const o = (r * w + c) * 4; img.data[o] = col[0]; img.data[o + 1] = col[1]; img.data[o + 2] = col[2]; img.data[o + 3] = 255;
      }
    }
  }
  ctx.putImageData(img, 0, 0);
  const font = (wt, px_) => `${wt} ${Math.round(px_ * fs)}px Archivo, system-ui, sans-serif`;
  const cs = v.contour || { layer: null }, cf = cs.layer ? fieldOf(cs.layer) : null;
  if (cf) {
    const sm = blur(cf, nx, ny);
    let lo = Infinity, hi = -Infinity; for (const x of sm) if (!Number.isNaN(x)) { if (x < lo) lo = x; if (x > hi) hi = x; }
    ctx.lineJoin = 'round'; ctx.lineCap = 'round';
    for (let L = Math.ceil(lo / cs.step) * cs.step; L <= hi; L += cs.step) {
      const major = L % cs.major === 0;
      ctx.beginPath();
      contours(sm, nx, ny, L, (x1, y1, x2, y2) => { ctx.moveTo(px(x1), py(y1)); ctx.lineTo(px(x2), py(y2)); });
      ctx.strokeStyle = cs.faint ? 'rgba(20,30,40,.45)' : 'rgba(20,30,40,.85)';
      ctx.lineWidth = (major ? (cs.faint ? 1.6 : 2.4) : (cs.faint ? 0.8 : 1.2)) * fs;
      ctx.stroke();
    }
    if (v.hl) {
      const mf = blur(blur(fieldOf('mslp'), nx, ny), nx, ny);
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      for (const c of centers(mf, nx, ny)) {
        const x = px(c.i), y = py(c.j), col = c.kind === 'H' ? cssVar('--cool') : cssVar('--storm');
        ctx.font = font(700, 30); ctx.lineWidth = 5 * fs; ctx.strokeStyle = cssVar('--halo'); ctx.strokeText(c.kind, x, y); ctx.fillStyle = col; ctx.fillText(c.kind, x, y);
        ctx.font = font(600, 14); ctx.lineWidth = 4 * fs; ctx.strokeText(String(Math.round(c.v)), x, y + 22 * fs); ctx.fillText(String(Math.round(c.v)), x, y + 22 * fs);
      }
    }
  }
  if (v.labels && PT.data.z500_anom) {
    const af = blur(blur(fieldOf('z500_anom'), nx, ny), nx, ny);
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    for (const f of upperFeatures(af, nx, ny).slice(0, 4)) {
      const x = px(f.i), y = py(f.j), col = f.low ? cssVar('--cool') : cssVar('--warm'), sgn = f.v > 0 ? '+' : '\u2212';
      ctx.font = font(700, 17); ctx.lineWidth = 5 * fs; ctx.strokeStyle = cssVar('--halo'); ctx.strokeText(f.kind, x, y); ctx.fillStyle = col; ctx.fillText(f.kind, x, y);
      ctx.font = font(600, 13); ctx.lineWidth = 4 * fs; const t = `${sgn}${Math.abs(Math.round(f.v))} m`; ctx.strokeText(t, x, y + 17 * fs); ctx.fillText(t, x, y + 17 * fs);
    }
  }
  if (optOn('arrows') && PT.data.u700 && PT.data.v700) {
    const u = fieldOf('u700'), vv = fieldOf('v700'), every = v.arrows ? 10 : 8;
    ctx.strokeStyle = 'rgba(10,20,30,.7)'; ctx.fillStyle = 'rgba(10,20,30,.7)'; ctx.lineWidth = 1.4 * fs;
    for (let j = 4; j < ny; j += (R === HI ? 2 : every)) for (let i = 4; i < nx; i += (R === HI ? 2 : every)) {
      const x = px(i), y = py(j);
      if (x < -40 || y < -40 || x > w + 40 || y > hh + 40) continue;
      const U = u[j * nx + i], V = vv[j * nx + i];
      if (Number.isNaN(U + V)) continue;
      const sp = Math.hypot(U, V); if (sp < 6) continue;
      const len = Math.min(34, 6 + sp * 1.3) * fs, ang = Math.atan2(-V, U), x2 = x + Math.cos(ang) * len, y2 = y + Math.sin(ang) * len, hd = 7 * fs;
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.beginPath(); ctx.moveTo(x2, y2); ctx.lineTo(x2 - Math.cos(ang - 0.5) * hd, y2 - Math.sin(ang - 0.5) * hd); ctx.lineTo(x2 - Math.cos(ang + 0.5) * hd, y2 - Math.sin(ang + 0.5) * hd); ctx.closePath(); ctx.fill();
    }
  }
  return cv.toDataURL('image/png');
}
function frameUrl(hi) {
  const key = `${hi ? 'hi' : 'all'}|${PT.view}|${PT.mean ? PT.mean.join('-') : PT.j}|${optOn('arrows') ? 1 : 0}`;
  if (!PT.urls.has(key)) { if (PT.urls.size > 70) PT.urls.delete(PT.urls.keys().next().value); PT.urls.set(key, paintFrame(hi ? HI : undefined)); }
  return PT.urls.get(key);
}
// The Colorado view swaps in a sharper picture of just that window; every other view uses the full-region picture
function applyExtent(kind, refit = true) {
  PT.extent = kind;
  const co = kind === 'co';
  PT.overlay.setOpacity(co ? 0 : 0.74); PT.overlayHi.setOpacity(co ? 0.74 : 0);
  PT.map.setMaxBounds(co ? PT.hiBounds : PT.fullBounds);
  if (refit) PT.fit(kind);
  show();
}

// ---- the page ----
let ui = {};
function show() {
  if (PT.extent === 'co') PT.overlayHi.setUrl(frameUrl(true)); else PT.overlay.setUrl(frameUrl());
  const mode = PT.mean != null;
  if (mode) { ui.tkDay.textContent = meanLabel(); ui.tkHalf.textContent = 'Mean'; }
  else { const [d, t] = stepLabel(hoursOf(PT.j)); ui.tkDay.textContent = d; ui.tkHalf.textContent = t; }
  ui.slider.value = PT.j; ui.slider.disabled = mode;
  ui.slider.style.opacity = mode ? 0.4 : '';
  ui.btn.disabled = mode;
  document.querySelectorAll('#pat-presets button').forEach((b) => b.setAttribute('aria-pressed', String((b.dataset.k === '') === !mode && (!mode || b.dataset.k === PT.mean.join('-')))));
  if (ui.cursor) ui.cursor();
  drawLegend();
  drawTracks();
  syncToggles();
}
function syncToggles() {
  if (!ui.winds || !ui.extent) return;
  ui.winds.setAttribute('aria-pressed', String(optOn('arrows')));
  ui.tracksBtn.setAttribute('aria-pressed', String(optOn('tracks')));
  ui.extent.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.k === PT.extent)));
}

// ---- storm tracks: surface lows of the ensemble mean, linked through time (computed on the server) ----
const dowFmt = new Intl.DateTimeFormat('en-US', { timeZone: TZ, weekday: 'short' });
function drawTracks() {
  if (!PT.map) return;
  if (!PT.trackLayer) PT.trackLayer = L.layerGroup().addTo(PT.map);
  PT.trackLayer.clearLayers();
  if (!optOn('tracks')) return;
  const cur = PT.mean ? null : hoursOf(PT.j), RED = cssVar('--storm'), GREY = cssVar('--track-off'), HALO = cssVar('--halo');
  const arrivals = [];
  for (const tr of PT.tracks) {
    const pts = tr.points, ll = (p) => [p[1], p[2]];
    const hit = pts.find((p) => p[1] >= 35 && p[1] <= 46 && p[2] >= -115 && p[2] <= -104);      // first point inside the Rockies box
    if (!hit) { L.polyline(pts.map(ll), { color: GREY, weight: 1.6, opacity: 0.6, interactive: false, pane: 'trk' }).addTo(PT.trackLayer); continue; }
    arrivals.push(hit);
    L.marker(ll(hit), { interactive: false, pane: 'trk', icon: L.divIcon({ className: `trk-arrive ${arrivals.length % 2 ? 'up' : 'down'}`, html: `<span>${dowFmt.format(validDate(hit[0]))}</span>`, iconSize: [0, 0] }) }).addTo(PT.trackLayer);
    const near = pts.filter((p) => p[0] <= PT.reliable), far = pts.filter((p) => p[0] >= PT.reliable);
    if (near.length > 1) L.polyline(near.map(ll), { color: RED, weight: 2.5, opacity: cur == null ? 0.85 : 0.5, interactive: false, pane: 'trk' }).addTo(PT.trackLayer);
    if (far.length > 1) L.polyline(far.map(ll), { color: RED, weight: 2, opacity: 0.45, dashArray: '6 6', interactive: false, pane: 'trk' }).addTo(PT.trackLayer);
    if (cur != null) {
      const past = pts.filter((p) => p[0] <= cur);
      if (past.length > 1) L.polyline(past.map(ll), { color: RED, weight: 4, opacity: 0.95, interactive: false, pane: 'trk' }).addTo(PT.trackLayer);
      const here = pts.find((p) => p[0] === cur);
      if (here) L.circleMarker(ll(here), { radius: 12, color: RED, weight: 3, fillColor: HALO, fillOpacity: 1, interactive: false, pane: 'trk' }).addTo(PT.trackLayer)
        .bindTooltip(String(Math.round(here[3])), { permanent: true, direction: 'center', className: 'trk-now', interactive: false });
    }
    for (const p of pts) {
      if (p[0] % 24 || p[0] === cur) continue;
      const late = p[0] > PT.reliable;
      L.circleMarker(ll(p), { radius: 4, color: HALO, weight: 1.5, fillColor: RED, fillOpacity: late ? 0.5 : 1, opacity: late ? 0.6 : 1, pane: 'trk' }).addTo(PT.trackLayer)
        .bindTooltip(dowFmt.format(validDate(p[0])), { permanent: true, direction: 'top', offset: [0, -3], className: 'trk-label', interactive: false })
        .on('mousemove', (e) => showTip(e.originalEvent.clientX, e.originalEvent.clientY, `Surface low, ${stepLabel(p[0]).join(', ')}`, [['Central pressure', `${p[3].toFixed(0)} hPa`], ['Lead time', `+${daysOf(p[0])} d`], ...(late ? [['Beyond day 7', 'Low confidence']] : [])]))
        .on('mouseout', hideTip);
    }
  }
}
function drawLegend() {
  const v = view(), spec = SHADES[v.shade], host = clear(ui.legend);
  if (spec) {
    const sw = spec.colors.map((c, k) => h('span', { class: 'band' }, h('i', { style: `background:${c || 'transparent'};${c ? '' : 'box-shadow:inset 0 0 0 1px var(--hair)'}` }), h('b', {}, k > 0 ? spec.edges[k - 1] : '')));
    host.append(h('div', { class: 'bands', role: 'img', 'aria-label': `${spec.title}, ${spec.unit}` }, ...sw), h('span', { class: 'small' }, `${spec.title}, ${spec.unit}`));
  }
  host.append(h('ul', { class: 'how' }, ...(v.key || []).map((t) => h('li', {}, t))));
}
function setStep(j) { PT.j = Math.max(0, Math.min(stepsOf() - 1, j)); show(); }
function stop() { clearTimeout(PT.timer); PT.timer = null; PT.playing = false; if (ui.btn) ui.btn.textContent = 'Play'; }
function tick() {
  const hold = STEP_MS * (hoursOf(PT.j) % 24 === 0 ? 2 : 1) * (PT.slow ? SLOW : 1);
  PT.timer = setTimeout(() => {
    if (!PT.playing) return;
    setStep(PT.j + 1);
    if (PT.j >= stepsOf() - 1) { stop(); return; }
    tick();
  }, hold);
}
async function loadFor() {
  const v = view();
  const need = [v.shade, v.contour && v.contour.layer, ...(v.hl ? ['mslp'] : []), ...(v.labels ? ['z500_anom'] : []), ...(optOn('arrows') ? ['u700', 'v700'] : [])];
  await Promise.all([...new Set(need)].filter((n) => n && PT.meta.layers.includes(n)).map(needLayer));
}
async function setView(id) {
  PT.view = id; store.set('snow.pattern.view', id);
  stop();
  await loadFor();
  document.querySelectorAll('#pat-view button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === id)));
  show();
}


// ---- reference layers: state and province borders, names, mountain ranges, resorts ----
const ABBR = { Alabama: 'AL', Arizona: 'AZ', Arkansas: 'AR', California: 'CA', Colorado: 'CO', Connecticut: 'CT', Florida: 'FL', Georgia: 'GA', Idaho: 'ID', Illinois: 'IL', Indiana: 'IN', Iowa: 'IA', Kansas: 'KS', Kentucky: 'KY', Louisiana: 'LA', Maine: 'ME', Maryland: 'MD', Massachusetts: 'MA', Michigan: 'MI', Minnesota: 'MN', Mississippi: 'MS', Missouri: 'MO', Montana: 'MT', Nebraska: 'NE', Nevada: 'NV', 'New Hampshire': 'NH', 'New Jersey': 'NJ', 'New Mexico': 'NM', 'New York': 'NY', 'North Carolina': 'NC', 'North Dakota': 'ND', Ohio: 'OH', Oklahoma: 'OK', Oregon: 'OR', Pennsylvania: 'PA', 'South Carolina': 'SC', 'South Dakota': 'SD', Tennessee: 'TN', Texas: 'TX', Utah: 'UT', Vermont: 'VT', Virginia: 'VA', Washington: 'WA', 'West Virginia': 'WV', Wisconsin: 'WI', Wyoming: 'WY',
  'British Columbia': 'BC', Alberta: 'AB', Saskatchewan: 'SK', Manitoba: 'MB', Ontario: 'ON', 'Yukon Territory': 'YT' };
const LABEL_AT = { Michigan: [44.3, -85.2], Florida: [28.4, -82.3], Louisiana: [31.0, -92.2], Idaho: [44.4, -114.6], Virginia: [37.6, -78.8], 'British Columbia': [54.5, -125.5], Ontario: [50.5, -86.5], California: [37.2, -119.6], Texas: [31.3, -99.3] };
const REGIONS = [['Pacific Ocean', 36, -141, 0], ['Gulf of Alaska', 57.5, -146, 0], ['Canada', 60.5, -108, 0], ['Mexico', 25, -104.5, 0], ['Gulf of Mexico', 25.6, -91, 0], ['Atlantic Ocean', 36, -66, 0],
  ['Great Basin', 40.0, -117.5, 1], ['Desert Southwest', 33.8, -112.2, 1], ['Great Plains', 41.2, -99.5, 1]];
// [name, lat, lon, tier]: tier 0 is always shown, tier 1 once zoomed in on the Rockies
const RANGES = [['Cascades', 45.9, -121.6, 0], ['Sierra Nevada', 37.6, -119.1, 0], ['Northern Rockies', 47.6, -115.6, 0], ['Coast Mountains', 53.2, -127.3, 0], ['Wasatch', 40.6, -111.6, 1], ['Uinta Mts', 40.85, -110.2, 1],
  ['Medicine Bow', 41.2, -106.3, 1], ['Park Range', 40.62, -106.78, 1], ['Front Range', 39.45, -105.35, 1], ['Gore Range', 39.78, -106.24, 1], ['Sawatch Range', 38.95, -106.3, 1], ['Elk Mountains', 39.05, -107.05, 1], ['San Juan Mts', 37.85, -107.5, 1], ['Sangre de Cristo', 37.75, -105.5, 1]];
const RESORT_SIDE = { 'winter-park': 'right', eldora: 'right', copper: 'left', 'arapahoe-basin': 'right', loveland: 'top', vail: 'left', breckenridge: 'bottom', keystone: 'bottom', aspen: 'left', 'crested-butte': 'right', steamboat: 'right' };
const KEY_RESORTS = ['vail', 'winter-park', 'steamboat', 'aspen'];
// sel is the visitor's chosen resorts (set when the page loads): the synoptic fields are coarse (0.5 degrees), so it never frames tighter than about 4 degrees
const EXTENTS = { sel: null, west: [[26, -166], [60, -74]], wide: null, co: [[38.3, -108.5], [41.1, -103.8]] };
const boundsPair = (b) => [[b.getSouth(), b.getWest()], [b.getNorth(), b.getEast()]];
const scopeCenter = () => { const rs = scopedResorts(); return { lat: rs.reduce((a, r) => a + r.lat, 0) / rs.length, lon: rs.reduce((a, r) => a + r.lon, 0) / rs.length }; };
const labelIcon = (cls, html, w = 90, hh = 16) => L.divIcon({ className: cls, html, iconSize: [w, hh], iconAnchor: [w / 2, hh / 2] });

async function addReference(map) {
  const load = (f) => fetch(`/static/vendor/geo/${f}`).then((r) => r.json()).catch(() => null);
  const [states, provinces, mexico] = await Promise.all([load('states.json'), load('provinces.json'), load('mexico.json')]);
  if (!PT.map || PT.map !== map) return;
  // borders: a white underline then a dark line, so they read over both the shading and the plain map
  for (const gj of [states, provinces, mexico]) {
    if (!gj) continue;
    for (const st of [{ color: cssVar('--halo'), weight: 4.2, opacity: 0.55 }, { color: cssVar('--geo'), weight: 1.4, opacity: 0.85 }]) L.geoJSON(gj, { pane: 'geo', interactive: false, style: { fill: false, ...st } }).addTo(map);
  }
  const small = new Set(['Rhode Island', 'Delaware', 'Connecticut', 'New Jersey', 'Maryland', 'District of Columbia', 'Vermont', 'New Hampshire', 'Massachusetts', 'Puerto Rico', 'Hawaii', 'Alaska', 'Maine', 'Quebec', 'Newfoundland and Labrador', 'Nunavut', 'Northwest Territories', 'New Brunswick', 'Nova Scotia', 'Prince Edward Island']);
  for (const gj of [states, provinces]) {
    if (!gj) continue;
    for (const f of gj.features) {
      const name = f.properties.name; if (small.has(name) || !ABBR[name] || name === 'Colorado') continue;
      const c = LABEL_AT[name] || (() => { const b = L.geoJSON(f).getBounds().getCenter(); return [b.lat, b.lng]; })();
      L.marker(c, { interactive: false, icon: labelIcon(`geo-state${['Nebraska', 'Kansas', 'Oklahoma'].includes(name) ? ' t2' : c[1] > -95 ? ' t1' : ''}`, `<span class="s">${ABBR[name]}</span><span class="l">${name === 'Yukon Territory' ? 'Yukon' : name}</span>`, 140, 16) }).addTo(map);
    }
  }
  for (const [name, lat, lon, tier] of REGIONS) L.marker([lat, lon], { interactive: false, icon: labelIcon(`geo-label t${tier}`, name, 140, 16) }).addTo(map);
  for (const [name, lat, lon, tier] of RANGES) L.marker([lat, lon], { interactive: false, icon: labelIcon(`geo-range t${tier}`, name, 110, 14) }).addTo(map);
  for (const r of PT.meta.resorts.filter((x) => inScope(x.id))) {
    const side = RESORT_SIDE[r.id] || 'right', key = KEY_RESORTS.includes(r.id);
    L.marker([r.lat, r.lon], { interactive: false, icon: L.divIcon({ className: `rz side-${side}${key ? ' key' : ''}`, html: `<i></i><span>${r.name}</span>`, iconSize: [0, 0] }) }).addTo(map);
  }
  // Zoomed out the four resorts are too close together to name beside their markers, so their names stand in a column just east of
  // Colorado, each joined to its triangle by a thin line. Zoomed in, the names sit next to the triangles instead.
  PT.callouts = L.layerGroup().addTo(map);
  const keyResorts = KEY_RESORTS.filter(inScope).map((id) => PT.meta.resorts.find((r) => r.id === id)).filter(Boolean).sort((a, b) => b.lat - a.lat);
  const layoutCallouts = () => {
    PT.callouts.clearLayers();
    const z = map.getZoom(); if (z >= 6.2) return;
    const east = map.project([39, -102.05], z), mid = (keyResorts.length - 1) / 2;
    keyResorts.forEach((r, i) => {
      const dy = (i - mid) * 17, edge = map.unproject(east.add([20, dy]), z), tag = map.unproject(east.add([28, dy]), z);
      L.polyline([[r.lat, r.lon], [edge.lat, edge.lng], [tag.lat, tag.lng]], { color: cssVar('--site'), weight: 1.4, opacity: 0.9, pane: 'geo', interactive: false }).addTo(PT.callouts);
      L.marker(tag, { interactive: false, icon: L.divIcon({ className: 'callout', html: `<span>${r.name}</span>`, iconSize: [0, 0] }) }).addTo(PT.callouts);
    });
  };
  const zoomClass = () => { const z = map.getZoom(), c = map.getContainer().classList; c.toggle('z-mid', z >= 5.4); c.toggle('z-hi', z >= 6.2); c.toggle('z-xhi', z >= 7.4); layoutCallouts(); };
  map.on('zoomend', zoomClass); zoomClass();
}

function buildMap(host) {
  const g = PT.meta.grid, bounds = L.latLngBounds([g.lat_min, g.lon_min], [g.lat_max, g.lon_max]);
  const wide = innerWidth > 1000, top = host.getBoundingClientRect().top;
  host.style.width = '100%'; host.style.height = (wide ? Math.max(360, Math.min(700, innerHeight - top - 250)) : Math.round(Math.min(480, innerWidth * 0.75))) + 'px';
  if (PT.map) { try { PT.map.remove(); } catch { /* detached */ } }
  PT.trackLayer = null;
  const map = PT.map = L.map(host, { zoomSnap: 0.1, minZoom: 2.5, maxZoom: 8, maxBounds: bounds.pad(0.05), zoomControl: false, attributionControl: true });
  L.control.zoom({ position: 'topright' }).addTo(map);
  const esri = (kind, o) => L.tileLayer(`https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/${kind}/MapServer/tile/{z}/{y}/{x}`, { maxZoom: 8, ...o });
  esri('World_Light_Gray_Base', { attribution: 'Tiles &copy; Esri', className: 'pat-tiles' }).addTo(map);
  PT.fit = (kind) => map.fitBounds(EXTENTS[kind] ? L.latLngBounds(EXTENTS[kind]) : bounds, { padding: [2, 2], animate: false });
  PT.fit(PT.extent);
  PT.fullBounds = bounds.pad(0.05); PT.hiBounds = L.latLngBounds([HI.lat_min, HI.lon_min], [HI.lat_max, HI.lon_max]);
  PT.overlay = L.imageOverlay(frameUrl(), bounds, { opacity: PT.extent === 'co' ? 0 : 0.74, interactive: false }).addTo(map);
  PT.overlayHi = L.imageOverlay(PT.extent === 'co' ? frameUrl(true) : 'data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==', PT.hiBounds, { opacity: PT.extent === 'co' ? 0.74 : 0, interactive: false }).addTo(map);
  // Colorado's border is a rectangle, so it can be drawn exactly; zoomed out, its label lists the resort areas inside it
  map.createPane('geo'); map.getPane('geo').style.zIndex = 402; map.getPane('geo').style.pointerEvents = 'none';
  map.createPane('trk'); map.getPane('trk').style.zIndex = 410;
  const coRect = L.rectangle([[37, -109.05], [41, -102.05]], { pane: 'geo', color: cssVar('--geo'), weight: 3, fill: false, interactive: false }).addTo(map)
    .bindTooltip('Colorado', { permanent: true, direction: 'bottom', offset: [0, 4], className: 'map-label co-label', interactive: false });
    addReference(map);
  const tkDay = h('span', { class: 'tk-day' }), tkHalf = h('span', { class: 'tk-half' });
  const Readout = L.Control.extend({ onAdd() { const el = h('div', { class: 'readout overlay', role: 'status', 'aria-live': 'off' }, tkDay, tkHalf); L.DomEvent.disableClickPropagation(el); return el; } });
  new Readout({ position: 'bottomleft' }).addTo(map);
  ui.tkDay = tkDay; ui.tkHalf = tkHalf;

  const cellAt = (ll) => {
    const ix = Math.round(((ll.lng - g.lon_min) / (g.lon_max - g.lon_min)) * (g.nx - 1)), iy = Math.round(((g.lat_max - ll.lat) / (g.lat_max - g.lat_min)) * (g.ny - 1));
    return ix < 0 || iy < 0 || ix >= g.nx || iy >= g.ny ? null : iy * g.nx + ix;
  };
  const rows = [['z500', '500 mb height', 'm', 0], ['z500_anom', 'Height vs normal', 'm', 0, true], ['mslp', 'Sea-level pressure', ' hPa', 0], ['jet', '250 mb wind', ' m/s', 0], ['front', '850 mb temp. gradient', ' K/100 km', 1], ['z500_sd', '500 mb height spread', ' m', 0]];
  map.on('mousemove', (e) => {
    const c = cellAt(e.latlng); if (c == null) return hideTip();
    const out = [];
    for (const [name, label, unit, dp, signedV] of rows) {
      if (!PT.data[name]) continue;
      const v = fieldOf(name)[c]; if (Number.isNaN(v)) continue;
      out.push([label, (signedV && v > 0 ? '+' : '') + v.toFixed(dp) + unit.replace(/^m$/, ' m')]);
    }
    showTip(e.originalEvent.clientX, e.originalEvent.clientY, `${Math.abs(e.latlng.lat).toFixed(1)}°${e.latlng.lat >= 0 ? 'N' : 'S'} ${Math.abs(e.latlng.lng).toFixed(1)}°${e.latlng.lng >= 0 ? 'E' : 'W'}`, out);
  });
  map.on('mouseout', hideTip);
  requestAnimationFrame(() => PT.map && PT.map.invalidateSize());
}

// ---- Colorado readout ----
function chartCO(pt, evs) {
  const w = 520, hgt = 190, l = 44, r = 10, t = 12, b = 26, x = (hh) => l + (hh / 384) * (w - l - r);
  const z = pt.z500, sd = pt.z500_sd, an = pt.z500_anom;
  const norm = an ? z.map((v, i) => (v == null || an[i] == null ? null : v - an[i])) : null;
  const all = [...z.map((v, i) => (v == null ? null : v + (sd[i] || 0))), ...z.map((v, i) => (v == null ? null : v - (sd[i] || 0)))].filter((v) => v != null);
  const lo = Math.floor(Math.min(...all) / 50) * 50, hi = Math.ceil(Math.max(...all) / 50) * 50, y = (v) => t + (1 - (v - lo) / (hi - lo)) * (hgt - t - b);
  const hrs = pt.hours, svg = s('svg', { viewBox: `0 0 ${w} ${hgt}`, role: 'img', 'aria-label': '500 mb height over Colorado with member spread' });
  for (let v = lo; v <= hi; v += 50) { svg.append(s('line', { x1: l, x2: w - r, y1: y(v), y2: y(v), class: 'grid' }), s('text', { x: l - 6, y: y(v) + 4, 'text-anchor': 'end' }, String(v))); }
  for (let d = 0; d <= 16; d += 2) svg.append(s('text', { x: x(d * 24), y: hgt - 8, 'text-anchor': 'middle' }, d === 0 ? 'Now' : `+${d}d`));
  const up = hrs.map((hh, i) => (z[i] == null ? null : `${x(hh).toFixed(1)},${y(z[i] + (sd[i] || 0)).toFixed(1)}`)).filter(Boolean);
  const dn = hrs.map((hh, i) => (z[i] == null ? null : `${x(hh).toFixed(1)},${y(z[i] - (sd[i] || 0)).toFixed(1)}`)).filter(Boolean).reverse();
  svg.append(s('polygon', { points: [...up, ...dn].join(' '), fill: 'var(--amt)', opacity: 0.16 }));
  if (norm) svg.append(s('polyline', { points: hrs.map((hh, i) => (norm[i] == null ? null : `${x(hh).toFixed(1)},${y(norm[i]).toFixed(1)}`)).filter(Boolean).join(' '), fill: 'none', stroke: 'var(--muted)', 'stroke-width': 1.5, 'stroke-dasharray': '4 3' }));
  svg.append(s('polyline', { points: hrs.map((hh, i) => (z[i] == null ? null : `${x(hh).toFixed(1)},${y(z[i]).toFixed(1)}`)).filter(Boolean).join(' '), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2.2 }));
  markEvents(svg, evs, x, t, hgt - b, (e) => y(z[e.i]));
  const cur = s('line', { y1: t, y2: hgt - b, stroke: 'var(--ink)', 'stroke-width': 1 });
  svg.append(cur);
  const sync = () => { const hh = PT.mean ? (PT.mean[0] + PT.mean[1]) / 2 : hoursOf(PT.j); cur.setAttribute('x1', x(hh)); cur.setAttribute('x2', x(hh)); };
  const pick = (e) => { const b = svg.getBoundingClientRect(); return Math.max(0, Math.min(stepsOf() - 1, Math.round((((e.clientX - b.left) / b.width) * w - l) / (w - l - r) * (stepsOf() - 1)))); };
  svg.addEventListener('pointermove', (e) => { const i = pick(e), [d, tm] = stepLabel(hrs[i]); showTip(e.clientX, e.clientY, `${d}, ${tm}`, [['500 mb height', `${Math.round(z[i])} m`], ...(an && an[i] != null ? [['Height vs normal', `${an[i] > 0 ? '+' : ''}${Math.round(an[i])} m`]] : []), ['Member spread (1 s.d.)', `${Math.round(sd[i] || 0)} m`], ['Sea-level pressure', `${pt.mslp[i].toFixed(1)} hPa`]]); });
  svg.addEventListener('pointerleave', hideTip);
  svg.addEventListener('click', (e) => { PT.mean = null; stop(); setStep(pick(e)); });
  return { el: h('div', { class: 'chart' }, svg), sync };
}
function chartSnow(pt, evs) {
  const sn = pt.snow;
  if (!sn) return { el: h('div', { class: 'small muted' }, 'Snowfall data not loaded.'), sync: () => {} };
  const w = 520, hgt = 110, l = 44, r = 10, t = 8, b = 22, x = (hh) => l + (hh / 384) * (w - l - r);
  const init = new Date(pt.init_utc * 1000), vals = sn.median_in.map((v) => v || 0), mx = Math.max(1, ...vals), top = niceMax(mx);
  const y = (v) => t + (1 - v / top) * (hgt - t - b);
  const svg = s('svg', { viewBox: `0 0 ${w} ${hgt}`, role: 'img', 'aria-label': 'Median daily snowfall, average across the resorts' });
  svg.append(s('line', { x1: l, x2: w - r, y1: y(0), y2: y(0), class: 'axis' }), s('line', { x1: l, x2: w - r, y1: y(top), y2: y(top), class: 'grid' }), s('text', { x: l - 6, y: y(top) + 4, 'text-anchor': 'end' }, top + IN));
  const bw = ((w - l - r) / 16) * 0.7;
  sn.dates.forEach((d, i) => {
    const noon = new Date(`${d}T12:00:00-07:00`), hh = (noon - init) / 3600000;
    if (hh < 0 || hh > 384) return;
    svg.append(s('rect', { x: x(hh) - bw / 2, width: bw, y: y(vals[i]), height: Math.max(0, y(0) - y(vals[i])), rx: 2, fill: 'var(--amt)', opacity: 0.85 }));
  });
  markEvents(svg, evs, x, t, hgt - b, null);
  const cur = s('line', { y1: t, y2: hgt - b, stroke: 'var(--ink)', 'stroke-width': 1 });
  svg.append(cur);
  const sync = () => { const hh = PT.mean ? (PT.mean[0] + PT.mean[1]) / 2 : hoursOf(PT.j); cur.setAttribute('x1', x(hh)); cur.setAttribute('x2', x(hh)); };
  svg.addEventListener('pointermove', (e) => {
    const b2 = svg.getBoundingClientRect(), hh = ((((e.clientX - b2.left) / b2.width) * w - l) / (w - l - r)) * 384;
    let best = -1, bd = 1e9; sn.dates.forEach((d, i) => { const dd = Math.abs((new Date(`${d}T12:00:00-07:00`) - init) / 3600000 - hh); if (dd < bd) { bd = dd; best = i; } });
    if (best >= 0 && bd < 14) showTip(e.clientX, e.clientY, wdMd(sn.dates[best]), [['Median snowfall (resort average)', inch(sn.median_in[best])]]); else hideTip();
  });
  svg.addEventListener('pointerleave', hideTip);
  return { el: h('div', { class: 'chart' }, svg), sync };
}
// Troughs and ridges passing over Colorado: the low and high points of the 500 mb height departure, at least 2 days apart
const isoDay = new Intl.DateTimeFormat('en-CA', { timeZone: TZ });
function eventsCO(pt) {
  const a = pt.z500_anom, out = [];
  if (!a) return out;
  const W = 8;
  for (let i = 0; i < a.length; i++) {
    const v = a[i]; if (v == null) continue;
    let isMin = true, isMax = true;
    for (let k = Math.max(0, i - W); k <= Math.min(a.length - 1, i + W); k++) {
      const w = a[k]; if (k === i || w == null) continue;
      if (k < i ? w <= v : w < v) isMin = false;
      if (k < i ? w >= v : w > v) isMax = false;
    }
    if (isMin && v <= -30) out.push({ kind: 'trough', i, v });
    else if (isMax && v >= 40) out.push({ kind: 'ridge', i, v });
  }
  const sn = pt.snow;
  for (const e of out) {
    e.hour = pt.hours[e.i]; e.date = validDate(e.hour);
    if (sn) {
      const day = isoDay.format(e.date), at = sn.dates.indexOf(day), near = [at - 1, at, at + 1].filter((k) => k >= 0 && k < sn.dates.length).map((k) => sn.median_in[k]).filter((x) => x != null);
      e.snow = at >= 0 ? Math.max(...near) : null;
    }
  }
  return out;
}
function eventChips(evs) {
  if (!evs.length) return h('div', { class: 'small muted' }, 'No trough or ridge over Colorado in the 16-day window.');
  return h('div', { class: 'events' }, ...evs.map((e) => h('button', { type: 'button', class: `ev ${e.kind}`, onclick: () => { PT.mean = null; stop(); setStep(e.i); } },
    h('b', {}, `${e.kind === 'trough' ? 'Trough' : 'Ridge'} · ${dayFmt.format(e.date)}`),
    h('span', {}, `${e.v > 0 ? '+' : '−'}${Math.abs(Math.round(e.v))} m vs normal${e.snow != null ? `, snowfall ${inch(e.snow)}` : ''}`))));
}
function markEvents(svg, evs, x, y0, y1, dot) {
  for (const e of evs) {
    const col = e.kind === 'trough' ? cssVar('--cool') : cssVar('--warm');
    svg.append(s('line', { x1: x(e.hour), x2: x(e.hour), y1: y0, y2: y1, stroke: col, 'stroke-width': 1.5, 'stroke-dasharray': '2 3', opacity: 0.7 }));
    if (dot) svg.append(s('circle', { cx: x(e.hour), cy: dot(e), r: 5, fill: cssVar('--halo'), stroke: col, 'stroke-width': 2.5 }));
  }
}
function tilesCO(pt) {
  const day = (d) => Math.min(pt.hours.length - 1, d * 4);
  return h('div', { class: 'tiles four' }, ...[0, 5, 10, 15].map((d) => {
    const i = day(d), an = pt.z500_anom && pt.z500_anom[i];
    return h('div', { class: 'tile' }, h('div', { class: 'k' }, d === 0 ? 'Now' : `Day ${d}`), h('div', { class: 'v' }, `${Math.round(pt.z500[i])} m`),
      h('div', { class: 's' }, an == null ? '' : `${an > 0 ? '+' : '−'}${Math.abs(Math.round(an))} m vs normal`), h('div', { class: 's' }, `±${Math.round(pt.z500_sd[i] || 0)} m spread`));
  }));
}

start({
  nav: 'pattern', windowTools: false, needsData: false,
  onScope() { location.reload(); },                  // the markers, the map frame and the point forecast are all built for one choice
  async render() {
    if (PT.map) return;
    EXTENTS.sel = boundsPair(scopeBounds(0.25, 2));
    setTitle('Storm tracks', 'GEFS ensemble mean, 0 to 16 days');
    const body = clear($('#body'));
    const msg = waitNote('Loading GEFS data…', 'panel');
    body.append(msg);
    let meta;
    for (;;) {
      try { meta = await api('/api/pattern/meta'); break; } catch (e) {
        if (e.loading) { const st = (await api('/api/status')).pattern || {}; msg.set(st.error ? `GEFS download failed: ${st.error}` : st.progress && st.progress.total ? `Downloading GEFS cycle: ${st.progress.done} of ${st.progress.total}` : 'Waiting for first GEFS cycle'); await sleep(3000); continue; }
        msg.set('Server unreachable'); await sleep(3000);
      }
    }
    PT.meta = meta;
    const saved = store.get('snow.pattern.view'); if (saved && VIEWS.some((v) => v.id === saved)) PT.view = saved;
    const [pt, trk] = await Promise.all([api('/api/pattern/point', scopeIsAll() ? CO : { ...scopeCenter(), resorts: S.resorts.join(',') }), api('/api/pattern/tracks'), loadFor()]);
    PT.point = pt; PT.tracks = trk.tracks; PT.reliable = trk.reliable_hours;
    PT.events = eventsCO(pt);

    const mapHost = h('div', { class: 'map', id: 'pat-map', role: 'img', 'aria-label': 'Map of the GEFS ensemble-mean pattern' });
    const tabs = h('div', { class: 'seg wrap', id: 'pat-view', role: 'group', 'aria-label': 'Map layer' }, ...VIEWS.map((v) => h('button', { type: 'button', 'data-v': v.id, 'aria-pressed': String(v.id === PT.view), onclick: () => setView(v.id) }, v.label)));
    ui.legend = h('div', { class: 'map-legend' });
    ui.slider = h('input', { type: 'range', min: 0, max: stepsOf() - 1, step: 1, value: 0, 'aria-label': 'Forecast step', oninput: () => { stop(); setStep(+ui.slider.value); } });
    ui.btn = h('button', { type: 'button', class: 'btn play', onclick: () => {
      if (PT.playing) { stop(); return; }
      PT.mean = null; PT.playing = true; ui.btn.textContent = 'Pause';
      if (PT.j >= stepsOf() - 1) setStep(0);
      tick();
    } }, 'Play');
    ui.speed = h('button', { type: 'button', class: 'btn', 'aria-pressed': 'false', title: 'Play more slowly', onclick: () => { PT.slow = !PT.slow; ui.speed.setAttribute('aria-pressed', String(PT.slow)); } }, 'Slow');
    const presets = h('div', { class: 'seg wrap', id: 'pat-presets', role: 'group', 'aria-label': 'Single frame or multi-day mean' }, ...PRESETS.map(([t, k]) => h('button', { type: 'button', 'data-k': k ? k.join('-') : '', onclick: () => { stop(); PT.mean = k; show(); } }, t)));
    ui.winds = h('button', { type: 'button', class: 'btn', 'aria-pressed': 'false', title: 'Wind vectors at 700 mb (about 10,000 ft)', onclick: async () => {
      PT.opts[`${PT.view}.arrows`] = !optOn('arrows'); await loadFor(); show();
    } }, 'Winds');
    ui.tracksBtn = h('button', { type: 'button', class: 'btn', 'aria-pressed': 'false', title: 'Surface low tracks', onclick: () => { PT.opts[`${PT.view}.tracks`] = !optOn('tracks'); show(); } }, 'Tracks');
    ui.extent = h('div', { class: 'seg wrap', role: 'group', 'aria-label': 'Map extent' }, ...[['sel', scopeIsAll() ? 'All resorts' : 'My resorts'], ['west', 'West'], ['wide', 'Wide'], ['co', 'Colorado']].map(([k, t]) =>
      h('button', { type: 'button', 'data-k': k, onclick: () => applyExtent(k) }, t)));
    const mapPanel = h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h2', {}, 'Synoptic map'), h('div', { class: 'tools' }, tabs, ui.tracksBtn, ui.winds)), mapHost,
      h('div', { class: 'anim' }, ui.btn, ui.speed, ui.slider, ui.extent), presets, ui.legend);
    const co1 = chartCO(pt, PT.events), co2 = chartSnow(pt, PT.events);
    ui.cursor = () => { co1.sync(); co2.sync(); };
    const side = h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h2', {}, scopeIsAll() ? 'Colorado point forecast' : `${scopeText()}: point forecast`), h('span', { class: 'small' }, `${pt.lat.toFixed(1)}°N ${Math.abs(pt.lon).toFixed(1)}°W`)),
      h('h3', { class: 'sub-h first' }, 'Trough and ridge timing'), eventChips(PT.events),
      h('h3', { class: 'sub-h' }, '500 mb height'), h('div', { class: 'legend' }, h('span', {}, h('i', { class: 'key-line', style: 'border-color:var(--amt)' }), 'Ensemble mean'), h('span', {}, h('i', { class: 'key-line dash', style: 'border-color:var(--muted)' }), 'Climatological normal'), h('span', {}, h('i', { class: 'key-wash', style: 'background:var(--amt)' }), '±1 member spread')), co1.el,
      h('h3', { class: 'sub-h' }, 'Modeled snowfall'), co2.el,
      h('div', { class: 'small foot-note' }, `NOAA GEFS ensemble mean, ${meta.members} members. Cycle ${fmtRun(meta.init_utc)}.`));
    clear(body).append(h('div', { class: 'grid-hero pat-grid' }, mapPanel, side));
    buildMap(mapHost);
    await setView(PT.view);
    $('#pat-presets button').setAttribute('aria-pressed', 'true');
  },
});
