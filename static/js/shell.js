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
const KEYS = { start: 'a', end: 'b', T: 't', TT: 'tt', orog: 'o', weight: 'w', metric: 'm', level: 'lv', models: 'md' };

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
    else if (num(key) !== undefined) S[name] = num(key);
  }
}
function settingsQuery(extra) {
  const q = new URLSearchParams();
  for (const [name, key] of Object.entries(KEYS)) if (S[name] != null && !(name === 'level' && S.level === 'mid')) q.set(key, Array.isArray(S[name]) ? S[name].join(',') : S[name]);
  for (const [k, v] of Object.entries(extra || {})) q.set(k, v);
  return q;
}
function saveState() {
  store.set('snow.settings', JSON.stringify(S));
  const keep = new URLSearchParams(location.search);
  const q = settingsQuery();
  for (const k of ['tab', 'day']) if (keep.has(k)) q.set(k, keep.get(k));
  history.replaceState(null, '', location.pathname + '?' + q);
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

// ---------- formatting ----------
const IN = '″';
const f1 = (v) => (v == null ? '–' : Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(1));
const inch = (v) => (v == null ? '–' : f1(v) + IN);
const pct = (v) => (v == null ? '–' : Math.round(v * 100) + '%');
const dt = (iso) => new Date(iso + 'T12:00:00');
const wdShort = (iso) => dt(iso).toLocaleDateString('en-US', { weekday: 'short' });
const mdShort = (iso) => dt(iso).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
const TZ = 'America/Denver';
const todayIso = () => new Date().toLocaleDateString('en-CA', { timeZone: TZ });
const isToday = (iso) => iso === todayIso();
const wdMd = (iso) => `${isToday(iso) ? 'Today' : wdShort(iso)} ${mdShort(iso)}`;
const todayNote = () => (isToday(META.dates[0]) ? h('p', { class: 'small muted', style: 'margin-top:8px' }, 'Today is the full calendar day, including hours already past (model values).') : null);
const fmtRun = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: TZ, month: 'short', day: 'numeric', hour: 'numeric' });
const fmtClock = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: TZ, hour: 'numeric', minute: '2-digit' });
const fmtDay = (unix) => new Date(unix * 1000).toLocaleString('en-US', { timeZone: TZ, weekday: 'short', hour: 'numeric' });
const ago = (sec) => (sec < 90 ? 'just now' : sec < 5400 ? `${Math.round(sec / 60)} min ago` : sec < 172800 ? `${Math.round(sec / 3600)} h ago` : `${Math.round(sec / 86400)} days ago`);
const resortName = (id) => (META.resorts.find((r) => r.id === id) || {}).name || id;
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
  const pad = 14, w = tip.offsetWidth, hh = tip.offsetHeight;
  let tx = x + pad, ty = y + pad;
  if (tx + w > innerWidth - 8) tx = x - w - pad;
  if (ty + hh > innerHeight - 8) ty = y - hh - pad;
  tip.style.left = Math.max(8, tx) + 'px';
  tip.style.top = Math.max(8, ty) + 'px';
}
const hideTip = () => tip && tip.classList.remove('on');
function tipAtElement(el, title, rows) { const b = el.getBoundingClientRect(); showTip(b.left + b.width / 2, b.top + b.height / 2, title, rows); }

// ---------- API ----------
async function api(path, params) {
  const r = await fetch(path + (params ? '?' + new URLSearchParams(params) : ''));
  if (r.status === 503) throw Object.assign(new Error('loading'), { loading: true });
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
}

// ---------- shell ----------
const NAV = [['outlook', '/', 'Outlook'], ['resorts', '/resorts', 'Resorts'], ['changes', '/changes', 'Changes'], ['pattern', '/pattern', 'Pattern'], ['radar', '/radar', 'Radar'], ['method', '/method', 'Method']];
let PAGE = null, renderTimer = null, token = 0;

function buildChrome() {
  const root = $('#root');
  const nav = h('nav', { class: 'nav', 'aria-label': 'Main' }, ...NAV.map(([id, href, label]) =>
    h('a', { href, 'data-nav': id, 'aria-current': PAGE.nav === id ? 'page' : false }, label)));
  root.append(
    h('header', { class: 'appbar' }, h('div', { class: 'in' },
      h('a', { class: 'brand', href: '/' + (location.pathname === '/' ? location.search : '') }, 'Rockies snow'),
      nav,
      h('div', { class: 'bar-end' }, h('span', { class: 'chip runs', id: 'runs-chip' }),
        h('button', { type: 'button', class: 'btn btn-ghost', id: 'check-now', title: 'Check for new model runs', onclick: checkNow }, 'Refresh'),
        h('span', { class: 'bar-msg', id: 'check-msg', role: 'status', 'aria-live': 'polite' })))),
    h('main', { class: 'view', id: 'view' }));
  tip = h('div', { id: 'tip', role: 'tooltip' });
  document.body.append(tip);
  updateNavLinks();
}
function updateNavLinks() {
  const q = settingsQuery().toString();
  document.querySelectorAll('.nav a').forEach((a) => { a.href = ['radar', 'pattern'].includes(a.getAttribute('data-nav')) ? NAV.find((n) => n[0] === a.dataset.nav)[1] : `${NAV.find((n) => n[0] === a.dataset.nav)[1]}?${q}`; });
}

function showLoading(title, text, frac, err) {
  const v = clear($('#view'));
  v.append(h('div', { class: 'loading', role: 'status' }, h('h2', {}, title), h('p', { class: 'muted' }, text), err ? null : h('div', { class: 'mini-bar' }, h('i', { style: `width:${Math.max(4, Math.round(frac * 100))}%` }))));
}
async function waitReady() {
  for (;;) {
    let st;
    try { st = await api('/api/status'); } catch (e) { showLoading('Server unreachable', String(e.message), 0, true); await sleep(2000); continue; }
    STATUS = st;
    if (st.ready) return;
    if (st.state === 'error') { showLoading('No forecast data', st.error || 'The first download failed. Retrying every 30 minutes.', 0, true); await sleep(4000); continue; }
    showLoading('Loading forecast data', `${st.progress.label || 'Reading archive'}${st.progress.total ? ` (${st.progress.done} of ${st.progress.total})` : ''}`, st.progress.total ? st.progress.done / st.progress.total : 0.05);
    await sleep(900);
  }
}

function updateChip() {
  const rb = $('#check-now');                  // the server says whether a visitor may trigger a refresh (not on a public site)
  if (rb && STATUS && STATUS.can_refresh === false) { rb.style.display = 'none'; const m = $('#check-msg'); if (m) m.style.display = 'none'; }
  const c = $('#runs-chip');
  if (!c || !STATUS || !STATUS.runs) return;
  clear(c);
  const runs = Object.values(STATUS.runs), latest = Math.max(...runs.map((r) => r.init_utc));
  c.append('Latest run: ', h('b', {}, fmtRun(latest)));
  c.title = ['Forecast model run times (Mountain time)', ...runs.map((r) => `${r.short}  ${fmtRun(r.init_utc)}`)].join('\n');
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
  btn.disabled = false; btn.textContent = 'Refresh'; checking = false;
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
  $('#view').prepend(host);
  const body = $('#body') || h('div', { id: 'body' });
  $('#view').append(body);
}
function setTitle(text, sub) {
  const t = clear($('#ttl'));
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
async function render() {
  const my = ++token, v = $('#view');
  v.style.opacity = '.6';
  try { await PAGE.render(my); } catch (e) {
    if (e.loading) { await start(PAGE, true); return; }
    showBanner(e.message);
  } finally { if (my === token) v.style.opacity = ''; }
}
function showBanner(msg) {
  let b = $('#banner');
  if (!b) { b = h('div', { id: 'banner', class: 'banner', role: 'alert' }); document.body.prepend(b); }
  b.textContent = 'Request failed: ' + msg;
}
window.addEventListener('error', (e) => showBanner(e.message));
window.addEventListener('unhandledrejection', (e) => showBanner(String((e.reason && e.reason.message) || e.reason)));
const stale = (my) => my !== token;

// Entry point. page = {nav, windowTools, render(my)}; pages fill #body and call setTitle().
async function start(page, again) {
  PAGE = page;
  if (!again) {
    loadState();
    buildChrome();
  }
  if (page.needsData === false) {            // e.g. radar: does not wait for the forecast
    try { STATUS = await api('/api/status'); updateChip(); } catch { /* offline */ }
    clear($('#view')); buildToolbar(); page.ready = true; await render();
    return;
  }
  await waitReady();
  META = await api('/api/meta');
  S.end = Math.min(S.end || META.horizon, META.horizon);
  S.start = Math.min(Math.max(1, S.start), S.end);
  if (S.models) { S.models = S.models.filter((id) => META.models.some((m) => m.id === id)); if (!S.models.length || S.models.length === META.models.length) S.models = null; }
  updateChip();
  clear($('#view'));
  const dlg = $('#settings'); if (dlg) dlg.remove();
  buildToolbar();
  if (page.windowTools) buildSettings();
  syncToolbar();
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
