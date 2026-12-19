'use strict';
/* Shared shell: DOM helpers, settings state, formatting, tooltip, API, app bar, settings dialog.
   Every number on every page comes from the FastAPI endpoints; the scripts only draw. */

// ---------- DOM helpers (text always via textContent / createTextNode) ----------
const $ = (s, r = document) => r.querySelector(s);
const SVGNS = 'http://www.w3.org/2000/svg';
function build(ns, tag, attrs, kids) {
  const e = ns ? document.createElementNS(ns, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'text') e.textContent = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids) if (c != null) e.append(c.nodeType ? c : document.createTextNode(String(c)));
  return e;
}
const h = (tag, attrs, ...kids) => build(null, tag, attrs, kids);
const s = (tag, attrs, ...kids) => build(SVGNS, tag, attrs, kids);
const clear = (n) => { while (n.firstChild) n.removeChild(n.firstChild); return n; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const kvRows = (pairs) => h('dl', { class: 'kv' }, ...pairs.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));

// icons: one stroke width, drawn inside .btn (see app.css)
const ICONS = { left: 'M10 3 5 8l5 5', right: 'M6 3l5 5-5 5', back: 'M9 3 4 8l5 5M4 8h9' };
const icon = (name) => s('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, s('path', { d: ICONS[name] }));

// packed grids: base64 -> bytes; the grid is even in latitude but Leaflet draws Mercator, so rows are resampled
function b64Bytes(str) { const bin = atob(str), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return u; }
const mercY = (lat) => Math.log(Math.tan(Math.PI / 4 + (lat * Math.PI) / 360));
const unMercY = (y) => ((2 * Math.atan(Math.exp(y)) - Math.PI / 2) * 180) / Math.PI;

const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

// ---------- settings (shared by every page) ----------
const DEFAULTS = { start: 1, end: null, T: 3, TT: 12, orog: 1, weight: 'run', metric: 'median', level: 'mid', models: null };
const S = { ...DEFAULTS };
let META = null, STATUS = null;
// resorts: undefined = the visitor has not chosen yet (the picker opens first), 'all', or a list of resort ids. The URL key is not 'r': method.js uses that.
const KEYS = { start: 'a', end: 'b', T: 't', TT: 'tt', orog: 'o', weight: 'w', metric: 'm', level: 'lv', models: 'md', resorts: 'sel' };

function loadState() {
  let saved = {};
  try { saved = JSON.parse(store.get('snow.settings') || '{}'); } catch { saved = {}; }
  Object.assign(S, DEFAULTS, saved);
  const q = new URLSearchParams(location.search), num = (k) => (q.has(k) && isFinite(+q.get(k)) ? +q.get(k) : undefined);
  for (const [name, key] of Object.entries(KEYS)) {
    if (name === 'weight') { if (['run', 'model'].includes(q.get(key))) S.weight = q.get(key); }
    else if (name === 'metric') { if (['median', 'mean', 'p_total_ge', 'p_any_ge'].includes(q.get(key))) S.metric = q.get(key); }
    else if (name === 'level') { if (['base', 'mid', 'top'].includes(q.get(key))) S.level = q.get(key); }
    else if (name === 'models') { if (q.has(key)) S.models = q.get(key).split(',').filter(Boolean); }
    else if (name === 'resorts') { if (q.has(key)) S.resorts = q.get(key) === 'all' ? 'all' : q.get(key).split(',').filter(Boolean); }
    else if (num(key) !== undefined) S[name] = num(key);
  }
}
function settingsQuery(extra) {
  const q = new URLSearchParams();
  for (const [name, key] of Object.entries(KEYS)) if (S[name] != null && !(name === 'level' && S.level === 'mid')) q.set(key, Array.isArray(S[name]) ? S[name].join(',') : S[name]);
  for (const [k, v] of Object.entries(extra || {})) q.set(k, v);
  return q;
}
// Settings live in localStorage, not in the address bar: every page reads them from there, so links between pages stay short
// (/resort/winter-park?tab=changes). A link that arrives with settings in it (see shareUrl) is read once by loadState, saved,
// and then tidied here; the view's own parameters (tab, day, r, ...) stay in the address.
function saveState() {
  store.set('snow.settings', JSON.stringify(S));
  const q = new URLSearchParams(location.search);
  for (const key of Object.values(KEYS)) q.delete(key);
  const rest = q.toString();
  history.replaceState(null, '', location.pathname + (rest ? '?' + rest : ''));
}
// The long form, for sending to someone else: their browser has none of this browser's saved settings.
function shareUrl() {
  const q = settingsQuery();
  for (const [k, v] of new URLSearchParams(location.search)) if (!q.has(k)) q.set(k, v);
  return location.origin + location.pathname + '?' + q;
}
async function copyLink(btn) {
  const url = shareUrl();
  try { await navigator.clipboard.writeText(url); btn.textContent = 'Link copied'; } catch { window.prompt('Copy this link', url); }
  setTimeout(() => { btn.textContent = 'Copy link'; }, 2000);
}
const modelsParam = () => (S.models && S.models.length ? S.models.join(',') : '');
const P = () => ({ start: S.start, end: S.end, threshold: S.T, tt: S.TT, orog: S.orog, weight: S.weight, level: S.level, models: modelsParam() });
const LEVEL_LABEL = { base: 'Base', mid: 'Mid-mountain', top: 'Summit' };
function setParam(k, v) {
  const q = new URLSearchParams(location.search);
  if (v == null) q.delete(k); else q.set(k, v);
  history.replaceState(null, '', location.pathname + '?' + q);
}
const getParam = (k) => new URLSearchParams(location.search).get(k);

// ---------- scope: the resorts the visitor chose (every page, map and chart follows it) ----------
// The list comes from /api/resorts, which needs no forecast data, so the picker can open while the server is still waking.
let ROSTER = null;
function normalizeScope() {
  const ids = ROSTER.resorts.map((r) => r.id);
  if (Array.isArray(S.resorts)) {
    S.resorts = ids.filter((id) => S.resorts.includes(id));          // drop ids that no longer exist; keep roster order
    S.resorts = !S.resorts.length ? undefined : S.resorts.length === ids.length ? 'all' : S.resorts;
  } else if (S.resorts !== 'all') S.resorts = undefined;
}
async function loadRoster() {
  for (;;) {
    try { ROSTER = await api('/api/resorts'); break; } catch (e) { showLoading('Server unreachable', String(e.message), 0, true); await sleep(2000); }
  }
  normalizeScope();
}
const rosterResorts = () => (META ? META.resorts : ROSTER.resorts);
const inScope = (id) => S.resorts === 'all' || (Array.isArray(S.resorts) && S.resorts.includes(id));
const scopedResorts = () => rosterResorts().filter((r) => inScope(r.id));
const scopeIsAll = () => S.resorts === 'all';
function scopeText() {
  const rs = scopedResorts();
  if (scopeIsAll()) return `All ${rs.length} resorts`;
  return rs.length <= 2 ? rs.map((r) => r.name).join(', ') : `${rs.length} resorts`;
}
// Map bounds around the chosen resorts. A single resort (or a tight cluster) never zooms closer than minHalf degrees from the centre.
function scopeBounds(pad = 0.12, minHalf = 0.3, rs = scopedResorts()) {
  const lats = rs.map((r) => r.lat), lons = rs.map((r) => r.lon);
  let [la0, la1, lo0, lo1] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
  const dLa = (la1 - la0) * pad, dLo = (lo1 - lo0) * pad;
  [la0, la1, lo0, lo1] = [la0 - dLa, la1 + dLa, lo0 - dLo, lo1 + dLo];
  const cLa = (la0 + la1) / 2, cLo = (lo0 + lo1) / 2, hLa = Math.max((la1 - la0) / 2, minHalf), hLo = Math.max((lo1 - lo0) / 2, minHalf * 1.3);
  return L.latLngBounds([cLa - hLa, cLo - hLo], [cLa + hLa, cLo + hLo]);
}

// The picker: an "All resorts" button, one dropdown per state with a checkbox per resort, the chosen resorts as chips, and Load.
// opts: { onLoad(), onCancel() }. Load writes the choice into S and saves it; the caller decides what to redraw.
function scopePicker(opts) {
  const R = ROSTER.resorts, total = R.length;
  const pending = new Set(S.resorts === 'all' ? R.map((r) => r.id) : Array.isArray(S.resorts) ? S.resorts : []);
  const groups = ROSTER.states.map((st) => ({ ...st, list: R.filter((r) => r.state === st.id).sort((a, b) => a.name.localeCompare(b.name)) })).filter((g) => g.list.length);
  const boxes = new Map(), stateBoxes = new Map(), counts = new Map(), details = [];
  // one button for each side of the country, for a visitor who skis one of them
  const eastern = new Set(ROSTER.states.filter((st) => st.east).map((st) => st.id));
  const sides = [['All West', R.filter((r) => !eastern.has(r.state))], ['All East', R.filter((r) => eastern.has(r.state))]].filter(([, list]) => list.length);
  const sideBtns = sides.map(([label, list]) => h('button', { type: 'button', class: 'btn', onclick: () => { pending.clear(); list.forEach((r) => pending.add(r.id)); sync(); } }, label));

  const allBtn = h('button', { type: 'button', class: 'btn', onclick: () => { if (pending.size === total) pending.clear(); else R.forEach((r) => pending.add(r.id)); sync(); } }, 'All resorts');
  const chips = h('div', { class: 'pick-chips', role: 'group', 'aria-label': 'Selected resorts' });
  const loadBtn = h('button', { type: 'button', class: 'btn btn-primary', onclick: load }, 'Load');
  const clearBtn = h('button', { type: 'button', class: 'btn', onclick: () => { pending.clear(); sync(); } }, 'Clear');
  const note = h('span', { class: 'small muted', role: 'status', 'aria-live': 'polite' });

  const dd = groups.map((g) => {
    const allBox = h('input', { type: 'checkbox', 'aria-label': `All of ${g.name}` });
    allBox.onchange = () => { for (const r of g.list) { if (allBox.checked) pending.add(r.id); else pending.delete(r.id); } sync(); };
    stateBoxes.set(g.id, allBox);
    const items = g.list.map((r) => {
      const box = h('input', { type: 'checkbox', value: r.id });
      box.onchange = () => { if (box.checked) pending.add(r.id); else pending.delete(r.id); sync(); };
      boxes.set(r.id, box);
      return h('label', { class: 'opt' }, box, h('span', {}, r.name), h('small', {}, `${r.elev_ft.toLocaleString()} ft`));
    });
    const ct = h('span', { class: 'ct' }); counts.set(g.id, ct);
    const d = h('details', { class: 'dd' }, h('summary', {}, h('span', { class: 'nm' }, g.name), ct),
      h('div', { class: 'dd-body' }, h('label', { class: 'opt all' }, allBox, h('span', {}, `All ${g.name}`), h('small', {}, String(g.list.length))), ...items));
    d.addEventListener('toggle', () => { if (d.open) details.forEach((o) => { if (o !== d) o.open = false; }); });
    details.push(d);
    return d;
  });

  function sync() {
    for (const [id, box] of boxes) box.checked = pending.has(id);
    for (const g of groups) {
      const n = g.list.filter((r) => pending.has(r.id)).length, all = stateBoxes.get(g.id);
      all.checked = n === g.list.length; all.indeterminate = n > 0 && n < g.list.length;
      counts.get(g.id).textContent = n ? `${n} of ${g.list.length}` : String(g.list.length);
      counts.get(g.id).className = 'ct' + (n ? ' on' : '');
    }
    allBtn.setAttribute('aria-pressed', String(pending.size === total));
    sides.forEach(([, list], i) => sideBtns[i].setAttribute('aria-pressed', String(pending.size === list.length && list.every((r) => pending.has(r.id)))));
    clear(chips);
    if (!pending.size) chips.append(h('span', { class: 'small muted' }, 'No resorts chosen yet'));
    else if (pending.size === total) chips.append(h('span', { class: 'pick-chip' }, `All ${total} resorts`));
    else for (const r of R) if (pending.has(r.id)) chips.append(h('span', { class: 'pick-chip' }, r.name, h('button', { type: 'button', 'aria-label': `Remove ${r.name}`, onclick: () => { pending.delete(r.id); sync(); } }, '×')));
    loadBtn.disabled = !pending.size;
    note.textContent = pending.size ? `${pending.size} of ${total} resorts` : '';
  }
  function load() {
    if (!pending.size) return;
    S.resorts = pending.size === total ? 'all' : R.map((r) => r.id).filter((id) => pending.has(id));
    saveState();
    opts.onLoad();
  }
  const root = h('div', { class: 'picker' },
    h('div', { class: 'pick-row' }, allBtn, ...sideBtns, h('span', { class: 'pick-or' }, 'or by state'), h('div', { class: 'dds' }, ...dd)),
    chips,
    h('div', { class: 'pick-foot' }, note, h('span', { class: 'sp' }), clearBtn, opts.onCancel ? h('button', { type: 'button', class: 'btn', onclick: opts.onCancel }, 'Cancel') : null, loadBtn));
  // a click in the picker outside an open dropdown closes it; so does Escape (which then does not also close the dialog)
  root.addEventListener('click', (e) => details.forEach((d) => { if (d.open && !d.contains(e.target)) d.open = false; }));
  root.addEventListener('keydown', (e) => {
    const open = details.find((d) => d.open);
    if (e.key === 'Escape' && open) { open.open = false; e.stopPropagation(); e.preventDefault(); open.querySelector('summary').focus(); }
  });
  sync();
  return root;
}
// First visit (or a shared link with no selection): the picker is the whole page until Load is pressed.
function showScopeGate() {
  return new Promise((resolve) => {
    clear($('#view')).append(h('div', { class: 'scope-gate' },
      h('h1', {}, 'Which resorts do you want to follow?'),
      h('p', { class: 'muted' }, 'Pick all of them, or choose one or more from each state. Every page, map and chart then focuses on your choice. You can change it any time from the resorts button at the top.'),
      scopePicker({ onLoad: resolve })));
  });
}
function updateScopeChip() {
  const c = $('#scope-chip');
  if (!c || !ROSTER || S.resorts === undefined) return;
  c.hidden = false;
  clear(c).append(h('span', { class: 'pre' }, 'Resorts: '), h('b', {}, scopeText()), h('span', { class: 'caret', 'aria-hidden': 'true' }, '▾'));
  c.title = scopeIsAll() ? 'Showing every resort. Click to change.' : `Showing: ${scopedResorts().map((r) => r.name).join(', ')}. Click to change.`;
  markState();
}
function openScopeDialog() {
  const old = $('#scope-dlg'); if (old) old.remove();
  const dlg = h('dialog', { id: 'scope-dlg', class: 'scope-dlg', 'aria-label': 'Choose resorts' });
  const done = () => { dlg.close(); dlg.remove(); };
  dlg.append(h('div', { class: 'scope-in' }, h('h2', {}, 'Choose resorts'),
    scopePicker({ onCancel: done, onLoad: () => { done(); scopeChanged(); } })));
  dlg.addEventListener('close', () => dlg.remove());
  document.body.append(dlg);
  dlg.showModal();
}
function scopeChanged() {
  updateScopeChip(); updateNavLinks();
  if (!PAGE.ready) location.reload();                   // the page never got going (no data for the old choice): start it afresh
  else if (PAGE.onScope) PAGE.onScope(); else render();
}
// A resort added to the site recently has no stored forecast until the next model run is fetched; a choice made only of those has nothing to show.
function showNoScopeData() {
  clear($('#view')).append(h('div', { class: 'loading' }, h('h2', {}, 'No forecast data for these resorts yet'),
    h('p', { class: 'muted' }, 'They were added recently, and their forecasts appear once the next model run is stored. Choose other resorts, or check back soon.'),
    h('button', { type: 'button', class: 'btn btn-primary', onclick: openScopeDialog }, 'Choose resorts')));
}
async function ensureScope() {
  await loadRoster();
  if (S.resorts === undefined) await showScopeGate();
  else saveState();                                     // a shared link's choice is kept for the other pages too
  updateScopeChip();
}

// ---------- formatting ----------
const IN = '″';
const f1 = (v) => (v == null ? '–' : Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(1));
const inch = (v) => (v == null ? '–' : f1(v) + IN);
const pct = (v) => (v == null ? '–' : Math.round(v * 100) + '%');
const dt = (iso) => new Date(iso + 'T12:00:00');
const wdShort = (iso) => dt(iso).toLocaleDateString('en-US', { weekday: 'short' });
const mdShort = (iso) => dt(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
const TZ = 'America/Denver';          // forecast days are cut on this clock
let CLOCK_TZ = TZ;                    // clock times are shown on this one: a resort page uses the resort's own zone
const TZ_NAME = { 'America/Denver': 'Mountain', 'America/Los_Angeles': 'Pacific', 'America/New_York': 'Eastern' };
const todayIso = () => new Date().toLocaleDateString('en-CA', { timeZone: TZ });
const isToday = (iso) => iso === todayIso();
const wdMd = (iso) => `${isToday(iso) ? 'Today' : wdShort(iso)} ${mdShort(iso)}`;
const todayNote = () => (isToday(META.dates[0]) ? h('p', { class: 'small muted', style: 'margin-top:8px' }, 'Today is the full calendar day, including hours already past (model values).') : '');
const fmtRun = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, month: 'short', day: 'numeric', hour: 'numeric' });
const fmtClock = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, hour: 'numeric', minute: '2-digit' });
const fmtDay = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, weekday: 'short', hour: 'numeric' });
const ago = (sec) => (sec < 90 ? 'just now' : sec < 5400 ? `${Math.round(sec / 60)} min ago` : sec < 172800 ? `${Math.round(sec / 3600)} h ago` : `${Math.round(sec / 86400)} days ago`);
const resortName = (id) => (META.resorts.find((r) => r.id === id) || {}).name || id;
// ---------- state accents: the two stripes on the state's video ticket (colors in app.css) ----------
const resortState = (id) => { const r = ROSTER && ROSTER.resorts.find((x) => x.id === id); return r ? r.state || 'CO' : null; };
const stateTab = (id) => { const st = resortState(id); return st ? h('i', { class: 'stab', 'data-state': st, 'aria-hidden': 'true' }) : null; };
let PAGE_STATE = null;                            // a page about one resort sets its state; otherwise the choice of resorts decides
// The stripe under the app bar, only while one state is in view; no attribute (plain ink) otherwise.
function markState(own) {
  if (own !== undefined) PAGE_STATE = own;
  const chosen = Array.isArray(S.resorts) ? new Set(S.resorts.map(resortState).filter(Boolean)) : null;
  const st = PAGE_STATE || (chosen && chosen.size === 1 ? [...chosen][0] : null);
  if (st) document.body.setAttribute('data-state', st); else document.body.removeAttribute('data-state');
}
const metricFmt = (m, v) => (m === 'p_total_ge' || m === 'p_any_ge' ? pct(v) : inch(v));
const dates = () => META.dates;
const nDays = () => Math.min(S.end, META.horizon) - S.start + 1;
const winLabel = () => `${wdMd(dates()[S.start - 1])} to ${wdMd(dates()[Math.min(S.end, META.horizon) - 1])}`;
const signed = (v, unit) => (v == null ? '–' : (v > 0 ? '+' : v < 0 ? '−' : '') + (Math.abs(v) >= 10 ? Math.abs(v).toFixed(0) : Math.abs(v).toFixed(1)) + unit);
function deltaEl(v, unit = IN, eps = 0.05) {
  if (v == null) return h('span', { class: 'delta flat' }, '–');
  const cls = Math.abs(v) < eps ? 'flat' : v > 0 ? 'up' : 'down';
  return h('span', { class: 'delta ' + cls }, cls === 'flat' ? 'no change' : (Math.abs(v) >= 10 ? Math.abs(v).toFixed(0) : Math.abs(v).toFixed(1)) + unit);
}

// ---------- colour ramp (reads the theme variables) ----------
let RAMP = null;
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function hexToRgb(x) { const n = parseInt(x.slice(1), 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
function rampStops() { if (!RAMP) RAMP = [0, 1, 2, 3, 4, 5, 6].map((i) => hexToRgb(cssVar('--r' + i))); return RAMP; }
function rampRgb(t) { const st = rampStops(), x = Math.max(0, Math.min(1, t)) * 6, i = Math.min(5, Math.floor(x)), f = x - i; return st[i].map((c, k) => c + (st[i + 1][k] - c) * f); }
const rampCss = (t) => `rgb(${rampRgb(t).map(Math.round).join(',')})`;
const rampGradient = () => `linear-gradient(90deg,${[0, 1, 2, 3, 4, 5, 6].map((i) => rampCss(i / 6)).join(',')})`;

const STATE_NAME = { CO: 'Colorado', UT: 'Utah', WY: 'Wyoming', MT: 'Montana', CA: 'California', VT: 'Vermont', NH: 'New Hampshire', ME: 'Maine' };      // in the order the lists show them

// ---------- base map shared by every map page ----------
// A quiet light gray base (no roads, trails or contours) with a faint hillshade so ranges still read, and state lines drawn over the data.
function baseTiles(map, { relief = true, maxNativeZoom = 8, maxZoom = 10 } = {}) {
  const esri = (path, o) => L.tileLayer(`https://server.arcgisonline.com/ArcGIS/rest/services/${path}/MapServer/tile/{z}/{y}/{x}`, { maxNativeZoom, maxZoom, attribution: 'Tiles &copy; Esri', ...o }).addTo(map);
  esri('Canvas/World_Light_Gray_Base', { className: 'base-tiles' });
  if (relief) esri('Elevation/World_Hillshade', { className: 'relief-tiles', attribution: '' });
}
function stateBorders(map) {
  if (!map.getPane('geo')) { map.createPane('geo'); map.getPane('geo').style.zIndex = 402; map.getPane('geo').style.pointerEvents = 'none'; }
  for (const f of ['states.json', 'provinces.json', 'mexico.json']) {
    fetch(`/static/vendor/geo/${f}`).then((r) => r.json()).then((gj) => {
      // one thin, light line: enough to place the states, quiet enough not to compete with the snow colors
      L.geoJSON(gj, { pane: 'geo', interactive: false, style: { fill: false, color: '#B8C4D2', weight: 1, opacity: 0.4 } }).addTo(map);
    }).catch(() => {});                                  // a failed fetch, or a map removed before the file arrived, just leaves the borders off
  }
}

// ---------- tooltip ----------
let tip = null;
function showTip(x, y, title, rows) {
  clear(tip);
  if (title) tip.append(h('div', { class: 't' }, title));
  for (const [label, value, key] of rows || []) {
    const l = h('span', {}, label);
    if (key) l.prepend(h('i', { class: 'kl', style: `border-color:${key}` }));
    tip.append(h('div', { class: 'r' }, l, h('b', {}, value)));
  }
  tip.classList.add('on');
  const pad = 14, w = tip.offsetWidth, hh = tip.offsetHeight, vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
  let tx = x + pad, ty = y + pad;
  if (TOUCH) {                                         // a finger covers what is below it: centre the box on it and lift it clear
    tx = x - w / 2; ty = y - hh - 30;
    if (ty < 8) ty = y + 44;                           // no room above (a chart at the top of the screen): below instead
    tipFrom = touchAt;
  } else {
    if (tx + w > vw - 8) tx = x - w - pad;
    if (ty + hh > vh - 8) ty = y - hh - pad;
  }
  tip.style.left = Math.max(8, Math.min(tx, vw - w - 8)) + 'px';
  tip.style.top = Math.max(8, Math.min(ty, vh - hh - 8)) + 'px';
}
function hideTip() { if (tip) tip.classList.remove('on'); tipFrom = null; }

// ---------- touch: a tap or a sideways drag on a chart shows its numbers and they stay ----------
/* Every chart draws its numbers from pointermove and hides them on pointerleave, which is what a mouse does. A finger sends no
   pointermove for a tap, sends pointerleave the moment it lifts (so the box vanished at once), and a drag across a chart is taken
   over by page scrolling. So, for touch only and in one place instead of in every chart:
   - a pointerdown on a chart (not on a link or button) is passed on to the chart as a pointermove at the same spot;
   - the pointerleave of a lifted finger is swallowed, so the box stays until the next tap elsewhere, a vertical scroll or a cancel;
   - leaving is then sent to the chart ourselves (a synthetic, untrusted event), so each chart still tidies up its own crosshair;
   - charts allow only vertical panning (`touch-action: pan-y` in app.css), so a horizontal drag scrubs and a vertical one scrolls. */
let TOUCH = false, tipFrom = null, touchAt = null, tipScroll = 0;
const touchInk = (e) => e.pointerType && e.pointerType !== 'mouse';
const inChart = (t) => t && t.closest && t.closest('svg, .rank-row') && !t.closest('.leaflet-container, .maplibregl-map');   // charts, and the bar rows of the model list
function dismissTouchTip() {
  const from = tipFrom;
  hideTip();
  if (from && from.isConnected) from.dispatchEvent(new PointerEvent('pointerleave', { pointerType: 'touch', bubbles: false }));
}
document.addEventListener('pointerdown', (e) => {
  TOUCH = touchInk(e);
  if (!TOUCH) return;
  touchAt = e.target;
  if (tipFrom && !(inChart(e.target))) dismissTouchTip();                                   // a tap outside any chart puts the box away
  if (inChart(e.target)) {
    if (e.target.closest('a, button, summary, input, select, label')) return;
    tipScroll = scrollY;
    e.target.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'touch', pointerId: e.pointerId, clientX: e.clientX, clientY: e.clientY, bubbles: true }));
  }
}, true);
document.addEventListener('pointermove', (e) => { if (touchInk(e)) { TOUCH = true; touchAt = e.target; } else TOUCH = false; }, true);
document.addEventListener('pointerleave', (e) => { if (e.isTrusted && touchInk(e) && inChart(e.target)) e.stopImmediatePropagation(); }, true);
document.addEventListener('pointercancel', (e) => { if (touchInk(e) && tipFrom) dismissTouchTip(); }, true);   // the browser took the gesture to scroll the page
document.addEventListener('scroll', () => { if (tipFrom && Math.abs(scrollY - tipScroll) > 12) dismissTouchTip(); }, { passive: true, capture: true });

// Re-draw for a new window WIDTH only. A phone's address bar sliding away resizes the window's height, and a rebuilt page loses
// its place (it collapses for a moment and the browser puts the scroll back at the top).
function onWidthChange(fn, wait = 200) {
  let w = document.documentElement.clientWidth, t = null;
  addEventListener('resize', () => {            // (the nav menu's own resize listener is separate)
    clearTimeout(t);
    t = setTimeout(() => { const now = document.documentElement.clientWidth; if (Math.abs(now - w) >= 2) { w = now; fn(); } }, wait);
  });
}
function tipAtElement(el, title, rows) { const b = el.getBoundingClientRect(); showTip(b.left + b.width / 2, b.top + b.height / 2, title, rows); }

// ---------- API ----------
// A newer render aborts the requests an older one still has in flight (dragging a setting must not queue ten server computations).
// The status poll is exempt: it belongs to no render. Every call is timed in window.__perf next to the server's own Server-Timing.
let SIGNAL = null;
window.__perf = [];
async function api(path, params) {
  const t0 = performance.now();
  const r = await fetch(path + (params ? '?' + new URLSearchParams(params) : ''), { signal: path === '/api/status' ? undefined : SIGNAL || undefined });
  window.__perf.push({ path, status: r.status, ms: Math.round(performance.now() - t0), server: r.headers.get('Server-Timing') || '' });
  if (window.__perf.length > 100) window.__perf.shift();
  if (r.status === 503) {
    // 503 means two things: "still building" (wait and ask again) and "the monthly read budget is spent" (waiting does not help:
    // say so and stop, instead of re-asking forever). The second carries { detail: { paused: true } } and a Retry-After.
    let body = null;
    try { body = await r.json(); } catch { /* not JSON: treat as loading */ }
    if (body && body.detail && body.detail.paused) {
      throw Object.assign(new Error('paused'), { paused: true, retryAfter: +r.headers.get('Retry-After') || 3600 });
    }
    throw Object.assign(new Error('loading'), { loading: true });
  }
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
}
const aborted = (e) => e && e.name === 'AbortError';

// ---------- waiting: the contour spinner, notes, skeletons ----------
// Three wobbly isolines, like the contour lines on the topo basemap, turn against each other around a small peak.
const CONTOURS = ['M0-28C13-29 27-17 28-3C29 12 18 27 2 28C-12 29-27 19-28 4C-29-12-15-27 0-28Z', 'M2-19C13-18 20-8 18 3C16 13 8 20-3 19C-14 18-20 8-18-3C-16-13-9-20 2-19Z', 'M0-10C6-11 11-5 10 1C9 7 4 11-2 10C-8 9-11 4-10-2C-9-7-5-10 0-10Z'];
function spinner(small) {
  return s('svg', { class: 'spin' + (small ? ' sm' : ''), viewBox: '-32 -32 64 64', 'aria-hidden': 'true' },
    ...CONTOURS.map((d, i) => s('path', { class: `ring r${i + 1}`, d })), s('path', { class: 'peak', d: 'M-6 5-1-5 2 1 4-2 7 5Z' }));
}
// a line of status text with a small spinner; el.set(text) changes the words
function waitNote(text, cls) {
  const t = h('span', {}, text), el = h('div', { class: 'wait-note ' + (cls || ''), role: 'status' }, spinner(true), t);
  el.set = (x) => { t.textContent = x; };
  return el;
}
const sk = (cls) => h('i', { class: 'sk ' + cls });
function skeleton(kind) {
  const rows = (n) => Array.from({ length: n }, () => h('div', { class: 'sk-row' }, sk('a'), sk('b'), sk('c')));
  let body;
  if (kind === 'hero') body = h('div', { class: 'grid-hero' }, h('div', { class: 'panel' }, sk('sk-h'), h('div', { class: 'sk-map' }, spinner())), h('div', { class: 'panel' }, sk('sk-h'), ...rows(12)));
  else if (kind === 'tiles') body = h('div', {}, h('div', { class: 'tiles' }, ...[1, 2, 3].map(() => h('div', { class: 'tile' }, sk('sk-k'), sk('sk-v'), sk('sk-s')))), h('div', { class: 'panel' }, sk('sk-h'), h('div', { class: 'sk-map short' }, spinner())));
  else if (kind === 'list') body = h('div', { class: 'panel' }, ...rows(14));
  else body = h('div', { class: 'panel' }, sk('sk-h'), h('div', { class: 'sk-map short' }, spinner()));
  return h('div', { class: 'sk-wrap', role: 'status', 'aria-label': 'Loading' }, body);
}

// ---------- terrain digest: open runs and lifts for every resort, and the log of terrain that newly opened ----------
// One small stored answer (/api/terrain/summary, written by the terrain job). Outlook, Resorts and the resort page all read it, so it
// costs the server one read for all of them. `null` = the answer is not there (no terrain job yet): every page then simply leaves terrain out.
async function terrainDigest() {
  try { return await api('/api/terrain/summary'); } catch (e) {
    if (aborted(e) || e.loading || e.paused) throw e;                    // a missing digest is not worth a failed page
    return null;
  }
}
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
// "3 runs and 1 lift" from {trail: 3, lift: 1}
function kindCounts(c) {
  const parts = [c && c.trail ? plural(c.trail, 'run') : null, c && c.lift ? plural(c.lift, 'lift') : null].filter(Boolean);
  return parts.join(' and ');
}
// a few of the names, then how many more: runs first, lifts marked
function kindNames(names, counts, room) {
  const runs = (names.trail || []).slice(0, room), lifts = (names.lift || []).slice(0, 2), total = (counts.trail || 0) + (counts.lift || 0);
  const shown = [...runs, ...lifts.map((n) => `${n} (lift)`)], more = total - shown.length;
  return shown.join(', ') + (more > 0 ? `, and ${more} more` : '');
}
// The log has one entry per resort and day: what that day had open that the day before did not (closures once the day is over).
const eventDay = (iso) => (isToday(iso) ? 'Today' : iso === new Date(Date.parse(todayIso()) - 864e5).toISOString().slice(0, 10) ? 'Yesterday' : `${wdShort(iso)} ${mdShort(iso)}`);
// "today" or "week" (after the latest Sunday before today): the video's two kinds of new, green and gold. null = older.
function newness(iso) {
  if (isToday(iso)) return 'today';
  const d = new Date(Date.parse(todayIso()));
  d.setUTCDate(d.getUTCDate() - (d.getUTCDay() || 7));
  return iso > d.toISOString().slice(0, 10) ? 'week' : null;
}
// One entry of the new-terrain log. `withResort`: say which resort (Outlook); the resort page already says.
function terrainEvent(e, withResort) {
  const name = resortName(e.id), opened = kindCounts(e.on), closed = kindCounts(e.cn);
  const fresh = opened ? newness(e.day) : null;                  // a badge says it for today, so the day is not written twice
  const when = fresh === 'today' ? null : h('span', { class: 'tev-when' }, eventDay(e.day));
  return h('a', { class: 'tev', href: `/resort/${e.id}?tab=terrain` },
    h('span', { class: 'tev-top' }, withResort ? h('b', { class: 'tev-name' }, stateTab(e.id), name) : null,
      fresh ? h('span', { class: `nbadge ${fresh}` }, fresh === 'today' ? 'New today' : 'New this week') : null,
      e.first ? h('span', { class: 'tev-badge' }, 'First runs open') : null,
      when),
    opened ? h('span', { class: 'tev-line up' }, h('i', { 'aria-hidden': 'true' }, '+'), ` ${opened} opened`, h('span', { class: 'tev-names' }, ': ' + kindNames(e.o, e.on, 3))) : null,
    closed ? h('span', { class: 'tev-line down' }, h('i', { 'aria-hidden': 'true' }, '–'), ` ${closed} closed`, opened ? null : h('span', { class: 'tev-names' }, ': ' + kindNames(e.c, e.cn, 3))) : null);
}

// ---------- shell ----------
// A link is [id, href, label]; a menu is { label, items: [links] }. The id is what a page names in start({ nav }).
const NAV = [['outlook', '/', 'Overview'], ['resorts', '/resorts', 'Resorts'], ['terrain', '/terrain', 'Open terrain'],
  { label: 'Weather', items: [['radar', '/radar', 'Radar'], ['pattern', '/pattern', 'Storm tracks']] },
  { label: 'More', items: [['changes', '/changes', 'Forecast changes'], ['performance', '/performance', 'Model accuracy'], ['method', '/method', 'How it works']] }];
let PAGE = null, renderTimer = null, token = 0;

// A top-bar menu: a button and a short list of links. The button is marked like a link when one of its pages is the current one.
// The list is position:fixed under the button, so the bar's horizontal scroll on a phone cannot clip it.
function navMenu(m, navLink) {
  const pop = h('div', { class: 'nav-pop', role: 'menu', hidden: true }, ...m.items.map(navLink));
  const btn = h('button', { type: 'button', class: 'nav-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-current': m.items.some(([id]) => id === PAGE.nav) ? 'page' : false }, m.label);
  const wrap = h('div', { class: 'nav-menu' }, btn, pop);
  const close = () => { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  const open = () => {
    document.querySelectorAll('.nav-menu .nav-pop').forEach((p) => { if (p !== pop) p.hidden = true; });
    document.querySelectorAll('.nav-menu .nav-btn').forEach((b) => { if (b !== btn) b.setAttribute('aria-expanded', 'false'); });
    const r = btn.getBoundingClientRect();
    pop.style.left = Math.max(4, Math.min(r.left, innerWidth - 190)) + 'px'; pop.style.top = r.bottom + 'px';
    pop.hidden = false; btn.setAttribute('aria-expanded', 'true');
  };
  btn.addEventListener('click', () => (pop.hidden ? open() : close()));
  pop.addEventListener('click', close);
  document.addEventListener('click', (e) => { if (!wrap.contains(e.target)) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !pop.hidden) { close(); btn.focus(); } });
  addEventListener('resize', close);
  document.addEventListener('scroll', close, true);
  return wrap;
}

function buildChrome() {
  const root = $('#root');
  const navLink = ([id, href, label]) => h('a', { href, 'data-nav': id, role: 'menuitem', 'aria-current': PAGE.nav === id ? 'page' : false }, label);
  const nav = h('nav', { class: 'nav', 'aria-label': 'Main' }, ...NAV.map((e) => (Array.isArray(e)
    ? h('a', { href: e[1], 'data-nav': e[0], 'aria-current': PAGE.nav === e[0] ? 'page' : false }, e[2])
    : navMenu(e, navLink))));
  root.append(
    h('header', { class: 'appbar' }, h('div', { class: 'in' },
      h('a', { class: 'brand', href: '/' }, 'Rope Drop Report'),
      nav,
      h('div', { class: 'bar-end' }, h('span', { class: 'busy-chip', id: 'busy-chip', role: 'status' }, spinner(true), h('span', { id: 'busy-text' }, 'Working')),
        PAGE.scope === false ? null : h('button', { type: 'button', class: 'btn btn-ghost', id: 'scope-chip', hidden: true, 'aria-haspopup': 'dialog', onclick: openScopeDialog }),
        h('span', { class: 'chip runs', id: 'runs-chip' }),
        h('button', { type: 'button', class: 'btn btn-ghost', id: 'check-now', title: 'Waiting for the server', disabled: true, onclick: checkNow }, 'Waiting…'),
        h('span', { class: 'bar-msg', id: 'check-msg', role: 'status', 'aria-live': 'polite' }))),
      h('div', { class: 'busy-bar', 'aria-hidden': 'true' }, h('i'))),
    h('main', { class: 'view', id: 'view' }),
    siteFooter());
  tip = h('div', { id: 'tip', role: 'tooltip' });
  document.body.append(tip);
  updateNavLinks();
}
// Credits and the limits of what this is. Open-Meteo asks for attribution and is free for non-commercial use only; the safety line
// matters more than the credit: a snow total is not an avalanche forecast. Hidden on the full-screen map pages (app.css).
function siteFooter() {
  const a = (href, text) => h('a', { href, target: '_blank', rel: 'noopener' }, text);
  return h('footer', { class: 'site-foot', id: 'site-foot' },
    h('p', {}, 'An independent forecast summary, not an official forecast. It says nothing about avalanche danger, road conditions or whether a lift is running. ',
      'For backcountry or travel decisions use ', a('https://avalanche.org', 'your regional avalanche center'), ' and ', a('https://www.weather.gov', 'the National Weather Service'), '.'),
    h('p', {}, h('strong', {}, 'Rope Drop Report'), ' is a ski and snowboard snow forecast. “Rope drop” is the moment ski patrol drops the rope and opens a lift or run for the day; ',
      'this site tracks the snow forecast for ski resorts and which terrain has opened. Nothing to do with theme parks.'),
    h('p', {}, 'Forecast data: ', a('https://open-meteo.com', 'Open-Meteo.com'), ' (ECMWF, NOAA, Environment Canada and Google model output). ',
      'Gauges: USDA NRCS SNOTEL. Maps: Esri, OpenStreetMap contributors.'),
    h('p', { id: 'foot-run' }));
}
function updateNavLinks() { /* the links carry no settings any more (they come from localStorage), so there is nothing to refresh */ }

function showLoading(title, text, frac, err, note) {
  const v = clear($('#view'));
  v.append(h('div', { class: 'loading', role: 'status' }, err ? null : spinner(), h('h2', {}, title), h('p', { class: 'muted' }, text),
    err ? null : h('div', { class: 'mini-bar' }, h('i', { style: `width:${Math.max(4, Math.round(frac * 100))}%` })),
    note ? h('p', { class: 'small wake' }, note) : null));
}
async function waitReady() {
  const t0 = Date.now();
  for (;;) {
    let st;
    try { st = await api('/api/status'); } catch (e) { showLoading('Server unreachable', String(e.message), 0, true); await sleep(2000); continue; }
    STATUS = st;
    refreshButton();                           // a site that never allows refresh drops the button now, not after the forecast has loaded
    if (st.ready) return;
    if (st.state === 'error') {
      // the all-in-one app retries its own download; the read-only website only reads what the data job stored, so it has nothing to retry
      const own = st.role !== 'web';
      showLoading('No forecast data', own ? (st.error || 'The first download failed. Retrying every 30 minutes.') : 'The stored forecast could not be read just now. This page keeps trying.', 0, true);
      await sleep(4000); continue;
    }
    const sec = Math.round((Date.now() - t0) / 1000), total = st.progress.total;
    // the server may have been asleep: say so once the wait is long enough to feel like something is wrong
    const note = sec >= 6 ? `Waiting ${sec} s. The first visit after a quiet spell can take up to a minute while the server wakes and reads the forecast.` : null;
    showLoading('Loading forecast data', `${st.progress.label || 'Reading archive'}${total ? ` (${st.progress.done} of ${total})` : ''}`, total ? st.progress.done / total : 0.05, false, note);
    await sleep(900);
  }
}

// The Refresh button. It says "Waiting…" (and cannot be pressed) until the server has answered and the forecast is loaded, it is
// gone on a site that does not let visitors refresh (the web tier, a public site: the server would answer 403), and otherwise it works.
function refreshButton() {
  const rb = $('#check-now'), m = $('#check-msg');
  if (!rb || checking) return;
  if (STATUS && STATUS.can_refresh === false) { rb.style.display = 'none'; if (m) m.style.display = 'none'; return; }
  const waiting = !STATUS || (!STATUS.ready && !(PAGE && PAGE.needsData === false));     // radar and pattern do not wait for the forecast
  rb.disabled = waiting;
  rb.textContent = waiting ? 'Waiting…' : 'Refresh';
  rb.title = waiting ? 'Waiting for the server to load the forecast' : 'Check for new model runs';
}

// How old the newest model run is. Runs start every 6 h and post 7-10 h later, so a newest run under 12 h old is normal, 12-24 h
// means a pass was probably missed (GitHub's scheduler drops some), and over 24 h means the data job has stopped.
const STALE_WARN_H = 12, STALE_BAD_H = 24;
function runAge(initUtc, now = Date.now() / 1000) {
  const hrs = Math.max(0, (now - initUtc) / 3600);
  const label = hrs < 1 ? '' : hrs < 48 ? `${Math.round(hrs)} h ago` : `${Math.round(hrs / 24)} days ago`;
  return { hrs, label, level: hrs >= STALE_BAD_H ? 'old' : hrs >= STALE_WARN_H ? 'late' : 'ok' };
}
function updateChip() {
  refreshButton();
  const c = $('#runs-chip');
  if (!c || !STATUS || !STATUS.runs) return;
  clear(c);
  const runs = Object.values(STATUS.runs), latest = Math.max(...runs.map((r) => r.init_utc));
  const age = runAge(latest);
  c.append('Latest run: ', h('b', {}, fmtRun(latest)), age.label ? h('span', { class: 'age', 'data-level': age.level }, ` · ${age.label}`) : null);
  c.dataset.level = age.level;
  const fr = $('#foot-run');                  // the bar's chip is hidden on a phone, so the footer says it too
  if (fr) { clear(fr).append('Newest model run: ', h('span', { class: 'foot-run', 'data-level': age.level }, `${fmtRun(latest)}${age.label ? ` (${age.label})` : ''}`)); }
  c.title = [`Forecast model run times (${TZ_NAME[CLOCK_TZ]} time)`, ...runs.map((r) => `${r.short}  ${fmtRun(r.init_utc)}`),
    ...(age.level !== 'ok' ? ['', 'Newer runs are normally stored within a few hours of posting. This one is overdue: the data job may have missed a pass.'] : [])].join('\n');
}

// Look for new forecast runs now. The server only fetches a run it does not already have, so this is cheap when nothing is new.
let checking = false;
async function checkNow() {
  if (checking) return;
  checking = true;
  const btn = $('#check-now'), msg = $('#check-msg');
  btn.disabled = true; btn.textContent = 'Refreshing…'; msg.textContent = '';
  try {
    const r = await fetch('/api/refresh', { method: 'POST' });
    if (r.status === 403) { STATUS = { ...STATUS, can_refresh: false }; return; }          // this site does not allow it: not an error, the button just goes away
    if (!r.ok) throw new Error(r.status === 409 ? 'Offline mode' : `HTTP ${r.status}`);
    for (let i = 0; i < 240; i++) {                           // up to about 4 minutes: a new run takes a few requests spaced out
      await sleep(1000);
      const st = await api('/api/status');
      if (!st.refresh || !st.refresh.running) {
        const before = STATUS && STATUS.latest_init;
        STATUS = st; updateChip();
        msg.textContent = (st.refresh && st.refresh.result && st.refresh.result.message) || 'Done';
        if (st.latest_init !== before && PAGE && PAGE.ready && PAGE.needsData !== false) { META = await api('/api/meta'); S.end = Math.min(S.end, META.horizon); render(); }
        else if (st.refresh && st.refresh.result && st.refresh.result.added.includes('pattern') && PAGE && PAGE.nav === 'pattern') location.reload();
        break;
      }
    }
  } catch (e) { msg.textContent = String(e.message || e); }
  finally { checking = false; refreshButton(); }
  setTimeout(() => { if (!checking) msg.textContent = ''; }, 9000);
}

function buildToolbar() {
  const host = h('div', { class: 'toolbar', id: 'toolbar' });
  host.append(h('div', { class: 'ttl', id: 'ttl' }));
  if (PAGE.windowTools) {
    const H = META.horizon;
    host.append(h('span', { class: 'win', id: 'win' }));
    const ch = h('div', { class: 'chips', id: 'chips', role: 'group', 'aria-label': 'Forecast window' });
    for (const n of [...[3, 5, 7].filter((k) => k < H), H]) {
      ch.append(h('button', { type: 'button', 'data-n': n, onclick: () => { S.start = 1; S.end = Math.min(n, H); changed(); } }, `${n} days`));
    }
    host.append(ch, h('button', { class: 'btn', id: 'open-settings', type: 'button', onclick: () => $('#settings').showModal() }, 'Settings'));
  }
  host.append(h('button', { class: 'btn btn-ghost', id: 'copy-link', type: 'button', title: 'Copy a link that includes your resorts and settings, to send to someone', onclick: (e) => copyLink(e.currentTarget) }, 'Copy link'));
  $('#view').prepend(host);
  const body = $('#body') || h('div', { id: 'body' });
  $('#view').append(body);
}
// `tab` is the tab / search-result title when it should say more than the heading (the home page and a resort say what the site is:
// "Rope Drop Report" alone is also a theme-park term, so the words ski and snow go in the title).
function setTitle(text, sub, tab) {
  const t = clear($('#ttl'));
  document.title = tab || `${text} · Rope Drop Report`;           // the tab, history and a shared link read this, not the heading
  t.append(h('h1', {}, text));
  if (sub) t.append(h('span', { class: 'sub' }, sub));
}
function syncToolbar() {
  if (!PAGE.windowTools) return;
  const win = $('#win'); if (win) win.textContent = winLabel();
  const H = META.horizon;
  document.querySelectorAll('#chips button').forEach((b) => b.setAttribute('aria-pressed', String(S.start === 1 && Math.min(S.end, H) === Math.min(+b.dataset.n, H))));
  const dlg = $('#settings');
  if (dlg) {
    $('#set-start').value = S.start; $('#set-end').value = Math.min(S.end, H);
    for (const [id, key] of [['#set-day', 'T'], ['#set-weight', 'weight'], ['#set-level', 'level']]) document.querySelectorAll(id + ' button').forEach((b) => b.setAttribute('aria-pressed', String(String(S[key]) === b.dataset.v)));
    const on = S.models && S.models.length ? S.models : META.models.map((m) => m.id);
    document.querySelectorAll('#set-models button').forEach((b) => b.setAttribute('aria-pressed', String(on.includes(b.dataset.v))));
    $('#set-tt').value = String(S.TT); $('#set-orog').value = S.orog; $('#set-orog-out').textContent = S.orog.toFixed(1) + '×';
  }
}

function buildSettings() {
  const H = META.horizon, dayOpts = (sel) => { for (let d = 1; d <= H; d++) sel.append(h('option', { value: d }, wdMd(dates()[d - 1]))); };
  const start = h('select', { id: 'set-start', 'aria-label': 'First day' }), end = h('select', { id: 'set-end', 'aria-label': 'Last day' });
  dayOpts(start); dayOpts(end);
  start.onchange = () => { S.start = +start.value; if (S.end < S.start) S.end = S.start; changed(); };
  end.onchange = () => { S.end = +end.value; if (S.start > S.end) S.start = S.end; changed(); };
  const seg = (id, label, key, conv, opts) => h('div', { class: 'row' }, h('span', {}, label),
    h('div', { class: 'seg', id, role: 'group', 'aria-label': label }, ...opts.map(([v, t]) => h('button', { type: 'button', 'data-v': v, onclick: () => { S[key] = conv(v); changed(); } }, t))));
  const tt = h('select', { id: 'set-tt', 'aria-label': 'Large-event threshold' }, ...[6, 12, 18, 24, 36].map((v) => h('option', { value: v }, v + IN)));
  tt.onchange = () => { S.TT = +tt.value; changed(); };
  const orog = h('input', { id: 'set-orog', type: 'range', min: 1, max: 1.6, step: 0.1, value: 1, 'aria-label': 'Orographic multiplier' });
  orog.oninput = () => { S.orog = +orog.value; $('#set-orog-out').textContent = S.orog.toFixed(1) + '×'; changed(); };
  const dlg = h('dialog', { id: 'settings', 'aria-label': 'Settings' }, h('form', { method: 'dialog' },
    h('h2', {}, 'Settings'),
    h('div', { class: 'row' }, h('span', {}, 'Forecast window'), h('div', { class: 'field' }, start, 'to', end)),
    seg('set-day', 'Snow-day threshold', 'T', Number, [['1', '1″'], ['3', '3″'], ['6', '6″']]),
    h('div', { class: 'row' }, h('label', { for: 'set-tt' }, 'Large-event threshold'), tt),
    h('div', { class: 'row' }, h('label', { for: 'set-orog' }, 'Orographic multiplier'), h('div', { class: 'field' }, orog, h('output', { id: 'set-orog-out', for: 'set-orog' }, '1.0×'))),
    seg('set-level', 'Elevation', 'level', String, [['base', 'Base'], ['mid', 'Mid'], ['top', 'Summit']]),
    h('div', { class: 'row' }, h('span', {}, 'Models'), h('div', { class: 'seg wrap', id: 'set-models', role: 'group', 'aria-label': 'Models to include' },
      ...META.models.map((m) => h('button', { type: 'button', 'data-v': m.id, title: `${m.name}, ${m.members} members`, onclick: () => {
        const on = new Set(S.models && S.models.length ? S.models : META.models.map((x) => x.id));
        if (on.has(m.id)) { if (on.size > 1) on.delete(m.id); } else on.add(m.id);
        S.models = on.size === META.models.length ? null : META.models.map((x) => x.id).filter((id) => on.has(id));
        changed();
      } }, m.short)))),
    seg('set-weight', 'Model weighting', 'weight', String, [['run', 'Per member'], ['model', 'Per model']]),
    h('div', { class: 'foot' }, h('button', { class: 'btn', type: 'button', onclick: () => { Object.assign(S, DEFAULTS, { end: H, metric: S.metric }); changed(); } }, 'Reset to defaults'), h('button', { class: 'btn', value: 'close' }, 'Close'))));
  document.body.append(dlg);
}

function changed() {
  syncToolbar();
  clearTimeout(renderTimer);
  renderTimer = setTimeout(() => { saveState(); updateNavLinks(); render(); }, 120);
}
// Busy state: the old view stays on screen (dimmed) while the new one is fetched. The bar and the chip appear only after 250 ms, so an
// answer from the cache never flickers, and the chip says more if the wait drags on.
let ctl = null, busyTimer = null, busyLong = null;
function setBusy(on) {
  clearTimeout(busyTimer); clearTimeout(busyLong);
  if (!on) { document.body.classList.remove('busy'); return; }
  busyTimer = setTimeout(() => { const t = $('#busy-text'); if (t) t.textContent = 'Working'; document.body.classList.add('busy'); }, 250);
  busyLong = setTimeout(() => { const t = $('#busy-text'); if (t) t.textContent = 'Still working. A view this size takes a while the first time'; }, 5000);
}
// A page that draws again (a tab, a setting, a new window width) must stay where the reader is: it is emptied and refilled, so for a
// moment it is short, and the browser would otherwise clamp the scroll to the top. So its height is held while the new content is
// fetched, and the scroll position is put back once it is drawn.
let shown = false;
async function render() {
  const my = ++token;
  if (ctl) ctl.abort();
  ctl = new AbortController(); SIGNAL = ctl.signal;
  setBusy(PAGE.needsData !== false);               // radar and pattern wait on their own, with their own message
  hideTip();
  const keep = shown ? scrollY : 0, held = shown && $('#body');
  if (held) held.style.minHeight = held.offsetHeight + 'px';
  try { await PAGE.render(my); const b = $('#banner'); if (b && my === token) b.remove(); } catch (e) {
    if (aborted(e) || my !== token) return;
    if (e.loading) { await start(PAGE, true); return; }
    if (e.paused) { showPaused(e); return; }
    showBanner(e.message, true);
  } finally {
    if (my === token) {
      setBusy(false);
      if (held) held.style.minHeight = '';
      if (keep && Math.abs(scrollY - keep) > 1) scrollTo(0, keep);
      shown = true;
    }
  }
}
// A banner above the page. `retry` adds a button that draws the page again. The raw message stays visible (it helps a bug report)
// but follows a sentence a visitor can read.
function showBanner(msg, retry) {
  let b = $('#banner');
  if (!b) { b = h('div', { id: 'banner', class: 'banner', role: 'alert' }); document.body.prepend(b); }
  clear(b).append('Something went wrong loading this page. ', h('span', { class: 'muted' }, String(msg || '')));
  if (retry) b.append(' ', h('button', { type: 'button', class: 'btn', onclick: () => { b.remove(); render(); } }, 'Try again'));
}
// The read budget is spent (see app/egress.py): the pages already on screen stay, a new answer has to wait. Say how long, once.
function showPaused(e) {
  const mins = Math.max(1, Math.round((e.retryAfter || 3600) / 60));
  const when = mins >= 90 ? `about ${Math.round(mins / 60)} hours` : mins >= 50 ? 'about an hour' : `about ${mins} minutes`;
  const text = `Reads from the forecast database are paused to stay inside the free-tier limit. Try again in ${when}.`;
  if ($('#body') && $('#body').childElementCount) {
    let b = $('#banner');
    if (!b) { b = h('div', { id: 'banner', class: 'banner', role: 'alert' }); document.body.prepend(b); }
    clear(b).append(text);
  } else showLoading('Reads paused', text, 0, true);
}
window.addEventListener('error', (e) => showBanner(e.message));
window.addEventListener('unhandledrejection', (e) => aborted(e.reason) || (e.reason && e.reason.loading) ? e.preventDefault()
  : e.reason && e.reason.paused ? (e.preventDefault(), showPaused(e.reason)) : showBanner(String((e.reason && e.reason.message) || e.reason)));
const stale = (my) => my !== token;

// Entry point. page = {nav, windowTools, render(my)}; pages fill #body and call setTitle().
async function start(page, again) {
  PAGE = page;
  if (!again) {
    loadState();
    buildChrome();
    if (page.scope !== false) await ensureScope();       // first visit: the resort picker, before anything is fetched
  }
  if (page.needsData === false) {            // e.g. radar: does not wait for the forecast
    try { STATUS = await api('/api/status'); updateChip(); } catch { /* offline */ }
    clear($('#view')); buildToolbar(); page.ready = true; await render();
    return;
  }
  for (;;) {                                 // a "loading" answer (the server is still building, or another machine answered) means wait again
    await waitReady();
    try { META = await api('/api/meta'); break; } catch (e) { if (e.paused) { showPaused(e); return; } if (!e.loading) throw e; }
  }
  if (page.scope !== false && !scopedResorts().length) { showNoScopeData(); return; }
  S.end = Math.min(S.end || META.horizon, META.horizon);
  S.start = Math.min(Math.max(1, S.start), S.end);
  if (S.models) { S.models = S.models.filter((id) => META.models.some((m) => m.id === id)); if (!S.models.length || S.models.length === META.models.length) S.models = null; }
  updateChip();
  clear($('#view'));
  const dlg = $('#settings'); if (dlg) dlg.remove();
  buildToolbar();
  if (page.windowTools) buildSettings();
  syncToolbar();
  if (!again) clear($('#body')).append(skeleton(page.skeleton));       // something shaped like the page while its first answer is computed
  page.ready = true;
  await render();
  if (!again) setInterval(async () => {
    try {
      const st = await api('/api/status'), changedRun = STATUS && st.latest_init !== STATUS.latest_init;
      STATUS = st; updateChip();
      if (changedRun && page.ready) { META = await api('/api/meta'); S.end = Math.min(S.end, META.horizon); render(); }
    } catch { /* offline: keep what is on screen */ }
  }, 60000);
}
