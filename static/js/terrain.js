'use strict';
/* Terrain: which trails and lifts are open. Two views of the same status (stored by the data job, joined by NAME in app/terrain.py):
   - Published map: the resort's own trail-map image, with the names printed on it located in IMAGE pixels
     (/api/terrain/<id>/labels, read off the image by scripts/build_trail_map.py). Open names are lit up, everything else is dimmed.
     No coordinates are involved anywhere in this view.
   - Topo map: OpenStreetMap trail and lift lines (/static/data/terrain/<id>.geojson) on a faded Esri shaded relief. */
let TLIST = null, tmap = null, tlayer = null, TGEO = null, TVIEW = null, TID = null, TMODE = 'topo', TPUB = null;
// ?embed=1: shown inside the resort page's Terrain tab (a frame): no site bar, no resort picker, nothing remembered
const TEMBED = new URLSearchParams(location.search).get('embed') === '1';
if (TEMBED) document.body.classList.add('embed');
const TF = { openOnly: false, groomed: false, diff: new Set(['green', 'blue', 'black', 'dbl', 'park']) };

// OSM piste:difficulty -> the North American colour class (the resort's own rating, already one of these classes, wins)
const DIFF = { novice: 'green', easy: 'green', intermediate: 'blue', advanced: 'black', expert: 'dbl', freeride: 'dbl' };
const DIFF_LABEL = { green: 'Green', blue: 'Blue', black: 'Black', dbl: 'Double black', park: 'Terrain park' };
const DIFF_COLOR = { green: '#2e9e4f', blue: '#2f6fd0', black: '#1b1b1b', dbl: '#1b1b1b', park: '#8a4fbf' };
const WAIT = '#d98e04', CLOSED = '#8c9a98', LIFT = '#d62828';
const LIT = new Set(['open', 'hold', 'scheduled']);     // statuses that get lit up on the published map

const diffOf = (p, st) => (st && DIFF_COLOR[st.difficulty] ? st.difficulty : null) || DIFF[p.difficulty] || 'blue';
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const entry = () => TLIST.resorts.find((r) => r.id === TID);

// ---------- topo view ----------
function tstyle(p, st) {
  const status = st ? st.status : 'unknown';
  const lift = p.kind === 'lift';
  if (lift) {                                          // lifts are red, as on the resorts' own maps
    if (status === 'open') return { color: LIFT, weight: 3.5, opacity: 1 };
    if (status === 'hold' || status === 'scheduled') return { color: WAIT, weight: 3, opacity: 0.95, dashArray: '2 5' };
    if (status === 'closed') return { color: LIFT, weight: 2, opacity: 0.45, dashArray: '4 5' };
    return { color: LIFT, weight: 1, opacity: 0.25 };
  }
  if (status === 'closed') return { color: CLOSED, weight: 1.5, opacity: 0.85, dashArray: '4 5' };
  if (status === 'hold' || status === 'scheduled') return { color: WAIT, weight: 3, opacity: 0.95, dashArray: '2 5' };
  if (status === 'unknown') return { color: CLOSED, weight: 1, opacity: 0.35 };
  const d = diffOf(p, st);
  return { color: DIFF_COLOR[d], weight: d === 'dbl' ? 4.5 : 3.2, opacity: 1 };
}

function tshown(p, st) {
  if (p.kind === 'lift') return !TF.openOnly || (st && st.status === 'open');
  if (!TF.diff.has(diffOf(p, st))) return false;
  if (TF.openOnly && !(st && st.status === 'open')) return false;
  if (TF.groomed && !(st && st.groomed)) return false;
  return true;
}

// `ago(seconds)` comes from shell.js (a second top-level `ago` here would be a SyntaxError: the scripts share one scope)
const fetchedAgo = (ts) => (ts ? ago(Math.max(0, Date.now() / 1000 - ts)) : 'not yet fetched');

function tdrawTopo() {
  tlayer.clearLayers();
  const stById = new Map(TVIEW.features.map((f) => [f.id, f]));
  for (const f of TGEO.features) {
    const p = f.properties, st = stById.get(p.id);
    if (!tshown(p, st)) continue;
    const label = p.name || (p.kind === 'lift' ? 'Lift' : 'Trail');
    const stat = st && st.status !== 'unknown' ? st.status : 'status not matched';
    const html = `<b>${esc(label)}</b> · ${stat}${p.kind === 'trail' ? ` · ${DIFF_LABEL[diffOf(p, st)]}` : ''}`;
    L.geoJSON(f, { style: () => tstyle(p, st), pane: p.kind === 'lift' ? 'lifts' : 'overlayPane' })
      .on('mouseover mousemove', (e) => thover(html, e.originalEvent)).on('mouseout', () => thover(null)).addTo(tlayer);
  }
  tlabelsLayout();
}

// ---------- topo rotation ----------
/* Leaflet cannot rotate. The map box is a square as wide as the window's diagonal, turned by CSS inside a clipping wrapper (so no
   corner is ever empty). TBEAR = the compass direction at the top of the screen; the view opens turned like the resort's published
   trail map (`bearing` in /api/terrain). Leaflet reads the pointer with getBoundingClientRect, which the turn breaks, so this map's
   `mouseEventToContainerPoint` turns it back (wheel zoom, pinch and double-click go through it). Dragging is ours: left button pans,
   right button rotates. */
let TBEAR = 0, TNAMES = true, TLAB = [], TDRAG = null, THOOKED = false, TLAYOUT = 0;
const RAD = Math.PI / 180;
const turn = (x, y, deg) => { const c = Math.cos(deg * RAD), s = Math.sin(deg * RAD); return [c * x - s * y, s * x + c * y]; };
const tview = () => $('.trot').getBoundingClientRect();

function trotSize() {
  const el = $('#terrain-map.rot'), { width: W, height: H } = tview(), S = Math.ceil(Math.hypot(W, H));
  Object.assign(el.style, { width: `${S}px`, height: `${S}px`, left: `${(W - S) / 2}px`, top: `${(H - S) / 2}px` });
  if (tmap) tmap.invalidateSize({ pan: false });
}

function tsetBear(b) {
  TBEAR = ((Math.round(b) % 360) + 360) % 360;
  const el = $('#terrain-map.rot');
  el.style.transform = `rotate(${-TBEAR}deg)`;
  el.style.setProperty('--bearing', `${TBEAR}deg`);            // labels turn back by this to stay upright
  $('.tctl .tnorth').style.transform = `rotate(${-TBEAR}deg)`;
  if (!TLAYOUT) TLAYOUT = requestAnimationFrame(() => { TLAYOUT = 0; tlabelsLayout(); });
}

function trotHook() {
  const el = tmap.getContainer();
  tmap.mouseEventToContainerPoint = (e) => {
    const r = el.getBoundingClientRect(), [x, y] = turn(e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2), TBEAR);
    return L.point(x + el.clientWidth / 2, y + el.clientHeight / 2);
  };
  el.addEventListener('contextmenu', (e) => e.preventDefault());
  el.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 && e.button !== 2) return;
    // a second finger cancels the drag and Leaflet's pinch zoom takes over
    TDRAG = TDRAG ? null : { id: e.pointerId, rotate: e.button === 2, x: e.clientX, y: e.clientY, el };
    el.classList.toggle('dragging', !!TDRAG);
    thover(null);
    if (e.pointerType === 'mouse') e.preventDefault();
  });
}

// move and up listen on the window (added once in render), so a drag that leaves the map keeps going
function tdragMove(e) {
  const d = TDRAG;
  if (!d || d.id !== e.pointerId || !tmap || tmap.getContainer() !== d.el) return;
  const dx = e.clientX - d.x, dy = e.clientY - d.y;
  d.x = e.clientX; d.y = e.clientY;
  if (d.rotate) { tsetBear(TBEAR + dx * 0.5); return; }       // half a degree per pixel across
  const [x, y] = turn(dx, dy, TBEAR);
  if (x || y) tmap.panBy([-x, -y], { animate: false });
}
function tdragEnd(e) {
  if (TDRAG && TDRAG.id === e.pointerId) { TDRAG.el.classList.remove('dragging'); TDRAG = null; }
}

// Frame the whole resort at the current angle: turn every vertex into screen space and fit that box.
function tframe() {
  const z0 = 14, pad = 24, { width: W, height: H } = tview();
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const f of TGEO.features) {
    const g = f.geometry;
    for (const line of g.type === 'Polygon' ? g.coordinates : [g.coordinates]) {
      for (const [lon, lat] of line) {
        const p = tmap.project([lat, lon], z0), [x, y] = turn(p.x, p.y, -TBEAR);
        x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
    }
  }
  if (x0 === Infinity) { tmap.setView([TVIEW.resort.lat, TVIEW.resort.lon], 14, { animate: false }); return; }
  const k = Math.min((W - 2 * pad) / Math.max(x1 - x0, 1), (H - 2 * pad) / Math.max(y1 - y0, 1));
  const [cx, cy] = turn((x0 + x1) / 2, (y0 + y1) / 2, TBEAR);
  tmap.setView(tmap.unproject([cx, cy], z0), Math.min(17, Math.floor((z0 + Math.log2(k)) * 4) / 4), { animate: false });
}

// Zoom buttons and compass sit outside the turned box (Leaflet's own controls would turn with it). The compass shows where north
// is; a click goes back to the trail map's angle, and from there to north up.
function tctl() {
  const b = (title, fn, kid) => h('button', { type: 'button', class: 'btn', title, 'aria-label': title, onclick: fn }, kid);
  return h('div', { class: 'tctl overlay' },
    b('Zoom in', () => tmap.zoomIn(), '+'),
    b('Zoom out', () => tmap.zoomOut(), '−'),
    b('Reset the orientation', () => { const home = entry().bearing || 0; tsetBear(TBEAR === home ? 0 : home); },
      h('span', { class: 'tnorth', 'aria-hidden': 'true' }, h('i', {}, '▲'), 'N')));
}

// Hover box for a line: drawn outside the turned box so it is always upright.
function thover(html, ev) {
  const tip = $('.thover');
  if (!tip) return;
  if (!html || TDRAG) { tip.hidden = true; return; }
  const r = tip.parentElement.getBoundingClientRect();
  tip.innerHTML = html; tip.hidden = false;
  tip.style.left = `${ev.clientX - r.left + 14}px`; tip.style.top = `${ev.clientY - r.top + 14}px`;
}

// ---------- topo name labels ----------
// One permanent tooltip per named line at the midpoint of its length, kept upright by counter-rotating with --bearing.
// A greedy pass in SCREEN space keeps only labels that fit without overlapping; the rest are taken off the map.
function tlabelsBuild() {
  TLAB = [];
  for (const f of TGEO.features) {
    const p = f.properties, g = f.geometry;
    if (!p.name) continue;
    const line = g.type === 'LineString' ? g.coordinates : g.type === 'Polygon' ? g.coordinates[0] : null;
    if (!line || !line.length) continue;
    const k = Math.cos(line[0][1] * RAD), seg = [];
    let len = 0;
    for (let i = 1; i < line.length; i++) { const d = Math.hypot((line[i][0] - line[i - 1][0]) * k, line[i][1] - line[i - 1][1]); seg.push(d); len += d; }
    let at = line[0], half = len / 2;
    for (let i = 0; i < seg.length; i++) {
      if (half <= seg[i]) { const t = seg[i] ? half / seg[i] : 0; at = [line[i][0] + t * (line[i + 1][0] - line[i][0]), line[i][1] + t * (line[i + 1][1] - line[i][1])]; break; }
      half -= seg[i];
    }
    TLAB.push({ p, ll: L.latLng(at[1], at[0]), len, tt: null, html: '' });
  }
}

function tlabelsLayout() {
  if (!tmap || TMODE !== 'topo' || !$('.trot')) return;
  const show = new Set();
  if (TNAMES) {
    const stById = new Map(TVIEW.features.map((f) => [f.id, f])), z = tmap.getZoom();
    const { width: W, height: H } = tview(), half = tmap.getSize().divideBy(2), kept = [];
    const rank = (l, st) => (l.p.kind === 'lift' ? 0 : st && st.status === 'open' ? 1 : 2);
    const cands = [];
    for (const l of TLAB) {
      const st = stById.get(l.p.id);
      if (!tshown(l.p, st) || (l.p.kind !== 'lift' && z < 13)) continue;
      cands.push({ l, st, r: rank(l, st) });
    }
    cands.sort((a, b) => a.r - b.r || b.l.len - a.l.len);
    for (const { l, st } of cands) {
      const cp = tmap.latLngToContainerPoint(l.ll), [sx, sy] = turn(cp.x - half.x, cp.y - half.y, -TBEAR);
      const x = sx + W / 2, y = sy + H / 2, w = l.p.name.length * 6.2 + 10, hh = 16;
      const box = [x - w / 2, y - hh / 2, x + w / 2, y + hh / 2];
      if (box[0] < 0 || box[1] < 0 || box[2] > W || box[3] > H) continue;
      if (kept.some((o) => box[0] < o[2] && o[0] < box[2] && box[1] < o[3] && o[1] < box[3])) continue;
      kept.push(box); show.add(l);
      const status = st ? st.status : 'unknown';
      const cls = l.p.kind === 'lift' ? 'lift' : status === 'open' ? '' : status === 'hold' || status === 'scheduled' ? 'wait' : status === 'closed' ? 'closed' : 'unk';
      const color = l.p.kind === 'lift' ? LIFT : status === 'open' ? DIFF_COLOR[diffOf(l.p, st)] : '';
      l.html = `<span class="tl ${cls}"${color ? ` style="color:${color}"` : ''}>${esc(l.p.name)}</span>`;
    }
  }
  for (const l of TLAB) {
    if (show.has(l)) {
      if (!l.tt) l.tt = L.tooltip({ permanent: true, direction: 'center', className: 'tlabel', interactive: false, opacity: 1 }).setLatLng(l.ll);
      if (l.tt._shown !== l.html) { l.tt.setContent(l.html); l.tt._shown = l.html; }
      if (!tmap.hasLayer(l.tt)) l.tt.addTo(tmap);
    } else if (l.tt && tmap.hasLayer(l.tt)) {
      l.tt.remove();
    }
  }
}

// ---------- published-map view ----------
const NS = 'http://www.w3.org/2000/svg';
const sv = (tag, attrs, ...kids) => {
  const n = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, v);
  n.append(...kids);
  return n;
};
const PAD = 7;                                           // image pixels of margin around a name's box: positions are read by eye, so be generous

function tpubSvg() {
  const { lab, W, H, url } = TPUB;
  const stById = new Map(lab.features.map((f) => [f.id, f]));
  const boxOf = (l) => {
    const w = Math.max(l.w, 26) + 2 * PAD, hh = Math.max(l.h, 14) + 2 * PAD;
    return { x: l.cx - w / 2, y: l.cy - hh / 2, width: w, height: hh, rx: 7, transform: `rotate(${l.angle || 0} ${l.cx} ${l.cy})` };
  };
  const lit = lab.labels.filter((l) => {
    const st = stById.get(l.id);
    if (!st || !LIT.has(st.status)) return false;
    return l.kind === 'lift' || (TF.diff.has(diffOf({}, st)) && (!TF.groomed || st.groomed));
  });
  const clip = sv('clipPath', { id: 'tclip' }, ...lit.map((l) => sv('rect', boxOf(l))));
  const outline = (l) => {
    const st = stById.get(l.id);
    const c = st.status !== 'open' ? WAIT : l.kind === 'lift' ? LIFT : DIFF_COLOR[diffOf({}, st)];
    return sv('g', {}, sv('rect', { ...boxOf(l), fill: 'none', stroke: '#fff', 'stroke-width': 7, opacity: 0.9 }),
      sv('rect', { ...boxOf(l), fill: 'none', stroke: c, 'stroke-width': 3.5, 'stroke-dasharray': st.status === 'open' ? '' : '8 5' }));
  };
  const hit = (l) => {
    const st = stById.get(l.id);
    const stat = st && st.status !== 'unknown' ? st.status : 'status not matched';
    return sv('rect', { ...boxOf(l), fill: 'transparent', 'pointer-events': 'all' }, sv('title', {}, `${l.text} · ${l.kind} · ${stat}`));
  };
  return sv('svg', { xmlns: NS, viewBox: `0 0 ${W} ${H}`, width: W, height: H },
    sv('defs', {}, clip),
    sv('image', { href: url, width: W, height: H }),
    lab.available ? sv('rect', { width: W, height: H, fill: '#fff', opacity: 0.66 }) : '',     // dampen everything (unless there is no status to light anything up) ...
    sv('g', { 'clip-path': 'url(#tclip)' }, sv('image', { href: url, width: W, height: H })),   // ... except the names that are open
    sv('g', {}, ...lit.map(outline)),
    sv('g', {}, ...lab.labels.map(hit)));
}

function tdrawPublished() {
  if (TPUB.overlay) TPUB.overlay.remove();
  TPUB.overlay = L.svgOverlay(tpubSvg(), [[0, 0], [TPUB.H, TPUB.W]], { interactive: true }).addTo(tmap);
}

const tdraw = () => (TMODE === 'published' ? tdrawPublished() : tdrawTopo());

// ---------- panel ----------
function tpanel() {
  const V = TMODE === 'published' ? TPUB.lab : TVIEW, c = V.counts, un = V.unmatched, pub = TMODE === 'published';
  const chk = (label, on, fn) => { const i = h('input', { type: 'checkbox' }); i.checked = on; i.onchange = () => fn(i.checked); return h('label', { class: 'tf' }, i, ' ', label); };
  const sel = h('select', { id: 't-resort', 'aria-label': 'Resort' }, ...TLIST.resorts.map((r) => h('option', { value: r.id }, r.name)));
  sel.value = TID; sel.onchange = () => tload(sel.value);
  const mode = (m, text) => h('button', { type: 'button', class: 'btn' + (TMODE === m ? ' on' : ''), 'aria-pressed': String(TMODE === m), onclick: () => TMODE !== m && tload(TID, m) }, text);
  return h('div', { class: 'terrain-panel overlay' },
    TEMBED ? null : h('h1', {}, 'Terrain'), TEMBED ? null : sel,
    entry().published_map ? h('div', { class: 'tmode', role: 'group', 'aria-label': 'Map' }, mode('published', 'Published map'), mode('topo', 'Relief map')) : null,
    V.available
      ? h('div', { class: 'small', role: 'status' }, `${c.trail.open} of ${c.trail.total} trails open · ${c.lift.open} of ${c.lift.total} lifts open · status ${fetchedAgo(V.fetched)}`)
      : h('div', { class: 'small', role: 'status' }, 'No live status stored for this resort yet: the map is shown as published, nothing is lit up.'),
    pub ? null : h('div', { class: 'small' }, 'Right-click and drag to turn the map. It opens turned like the resort\'s trail map; the compass button resets it.'),
    h('div', { class: 'tfilters' },
      pub ? null : chk('Names', TNAMES, (v) => { TNAMES = v; try { localStorage.setItem('snow.terrain.names', v ? '1' : '0'); } catch { /* private mode */ } tlabelsLayout(); }),
      pub ? null : chk('Open only', TF.openOnly, (v) => { TF.openOnly = v; tdraw(); }),
      chk('Groomed only', TF.groomed, (v) => { TF.groomed = v; tdraw(); }),
      ...Object.keys(DIFF_LABEL).map((k) => chk(DIFF_LABEL[k], TF.diff.has(k), (v) => { v ? TF.diff.add(k) : TF.diff.delete(k); tdraw(); }))),
    h('div', { class: 'tkey small' },
      h('span', {}, h('i', { class: 'sw', style: `background:${DIFF_COLOR.green}` }), pub ? ' open run (outline = difficulty)' : ' open (colour = difficulty)'),
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${CLOSED}` }), pub ? ' closed: dimmed' : ' closed'),
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${WAIT}` }), ' hold / expected'),
      h('span', {}, h('i', { class: 'sw', style: `background:${LIFT}` }), pub ? ' open lift' : ' lift (open solid, closed dashed)')),
    un.length ? h('details', { class: 'small' }, h('summary', {}, `${un.length} on the resort's list but not ${pub ? 'found on the map image' : 'matched to the map'}`), h('div', {}, un.join(', '))) : null,
    pub
      ? h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. ', h('a', { href: TPUB.lab.map.page, target: '_blank', rel: 'noopener' }, TPUB.lab.map.credit), ' (official PDF on their site); names located on it by this site.')
      : h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. Relief: Tiles © Esri (Esri, USGS, NGA, NASA and others). Trails © OpenStreetMap contributors (ODbL).'));
}

// ---------- loading ----------
function pickMode(e) {
  let m = new URLSearchParams(location.search).get('view');     // ?view=topo|published wins over the remembered choice
  try { if (m !== 'topo' && m !== 'published') m = localStorage.getItem('snow.terrain.view'); } catch { /* private mode */ }
  return e.published_map && m !== 'topo' ? 'published' : 'topo';
}

const imageLoads = (url) => new Promise((ok, no) => { const i = new Image(); i.onload = ok; i.onerror = no; i.src = url; });

async function tloadPublished() {
  const url = `/api/terrain/${TID}/map`;
  const [lab] = await Promise.all([api(`/api/terrain/${TID}/labels`), imageLoads(url)]);   // either failing falls back to the topo view
  TPUB = { lab, W: lab.map.w, H: lab.map.h, url, overlay: null };
  const body = clear($('#body'));
  body.append(h('div', { class: 'terrain-wrap' }, h('div', { id: 'terrain-map', class: 'pubmap', role: 'application', 'aria-label': `Published trail map of ${entry().name}` }), tpanel()));
  tmap = L.map('terrain-map', { crs: L.CRS.Simple, minZoom: -5, maxZoom: 2, zoomSnap: 0, zoomDelta: 0.5, attributionControl: false });   // zoomSnap 0: the first view fits the window exactly
  const bounds = [[0, 0], [TPUB.H, TPUB.W]];
  tdraw();
  tmap.fitBounds(bounds);
  tmap.setMinZoom(tmap.getZoom() - 1);
  tmap.setMaxBounds(L.latLngBounds(bounds).pad(0.25));
}

async function tloadTopo() {
  const [geo, view] = await Promise.all([fetch(`/static/data/terrain/${TID}.geojson`).then((r) => r.json()), api(`/api/terrain/${TID}`)]);
  TGEO = geo; TVIEW = view;
  try { TNAMES = localStorage.getItem('snow.terrain.names') !== '0'; } catch { /* private mode */ }
  const body = clear($('#body'));
  body.append(h('div', { class: 'terrain-wrap' },
    h('div', { class: 'trot' }, h('div', { id: 'terrain-map', class: 'rot', role: 'application', 'aria-label': `Trail map of ${view.resort.name}` })),
    tctl(), h('div', { class: 'thover small', hidden: true }), tpanel()));
  trotSize();
  // no Leaflet controls (they would turn with the map: see tctl) and no Leaflet drag (see trotHook)
  tmap = L.map('terrain-map', { zoomSnap: 0.25, zoomControl: false, attributionControl: false, dragging: false });
  trotHook();
  // shaded relief only (no roads, lettering, contours or boundaries) and faded, so the runs and lifts are what you see
  L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 16, maxZoom: 17, opacity: 0.6, attribution: 'Tiles &copy; Esri' }).addTo(tmap);
  tmap.createPane('lifts'); tmap.getPane('lifts').style.zIndex = 450;
  tlayer = L.layerGroup().addTo(tmap);
  tlabelsBuild();
  tsetBear(entry().bearing || 0);
  tframe();
  tdraw();
  tmap.on('zoomend moveend', tlabelsLayout);
}

async function tload(id, mode) {
  TID = id;
  const e = entry();
  TMODE = mode === 'topo' || mode === 'published' ? mode : pickMode(e);
  if (TMODE === 'published' && !e.published_map) TMODE = 'topo';
  if (!TEMBED) try { localStorage.setItem('snow.terrain', id); if (mode) localStorage.setItem('snow.terrain.view', TMODE); } catch { /* private mode */ }
  if (tmap) { tmap.remove(); tmap = null; }
  if (TMODE === 'published') {
    try { await tloadPublished(); return; } catch (err) { console.error('published map unavailable, showing the relief map', err); if (tmap) { tmap.remove(); tmap = null; } TMODE = 'topo'; }
  }
  await tloadTopo();
}

start({
  nav: 'terrain', windowTools: false, needsData: false, scope: false,
  async render() {
    if (tmap) return;
    $('#ttl') && $('#ttl').remove(); $('#toolbar') && $('#toolbar').remove();
    if (!THOOKED) {                                       // once: a second set would pan twice per move
      THOOKED = true;
      addEventListener('pointermove', tdragMove);
      addEventListener('pointerup', tdragEnd);
      addEventListener('pointercancel', tdragEnd);
      addEventListener('resize', () => { if (TMODE === 'topo' && tmap) { trotSize(); tlabelsLayout(); } });
    }
    const body = clear($('#body'));
    body.append(h('div', { class: 'terrain-wrap' }, waitNote('Loading terrain…', 'radar-msg overlay')));
    TLIST = await api('/api/terrain');
    let id = null;
    id = new URLSearchParams(location.search).get('resort');
    try { if (!TEMBED && !TLIST.resorts.some((r) => r.id === id)) id = localStorage.getItem('snow.terrain'); } catch { /* ignore */ }
    if (!TLIST.resorts.some((r) => r.id === id)) id = TLIST.resorts[0].id;
    await tload(id);
  },
});
