'use strict';
/* Terrain: which trails and lifts are open. Two views of the same status (stored by the data job, joined by NAME in app/terrain.py):
   - Published map: the resort's own trail-map image, with the names printed on it located in IMAGE pixels
     (/api/terrain/<id>/labels, read off the image by scripts/build_trail_map.py). Open names are lit up, everything else is dimmed.
     No coordinates are involved anywhere in this view.
   - Topo map: OpenStreetMap trail and lift lines (/static/data/terrain/<id>.geojson) on an Esri shaded relief. Drawn in 3D by
     MapLibre GL on our own elevation tiles where WebGL works (see "3D topo view"); otherwise by Leaflet, turned and tilted. */
let TLIST = null, tmap = null, tlayer = null, TGEO = null, TVIEW = null, TID = null, TMODE = 'topo', TPUB = null;
// ?embed=1: shown inside the resort page's Terrain tab (a frame): no site bar, no resort picker, nothing remembered
// ?share=1: one frame source for the share clips (scripts/make_share.py): the 3D map with what opened since yesterday and since last Sunday
// lit up, no controls, a title and a legend. It is an embed that also remembers nothing; see "Share clips" below.
const TSHARE = new URLSearchParams(location.search).get('share') === '1';
const TEMBED = TSHARE || new URLSearchParams(location.search).get('embed') === '1';
if (TEMBED) document.body.classList.add('embed');
if (TSHARE) document.body.classList.add('share');
const TF = { openOnly: false, groomed: false, diff: new Set(['green', 'blue', 'black', 'dbl', 'park']) };

// OSM piste:difficulty -> the North American colour class (the resort's own rating, already one of these classes, wins)
const DIFF = { novice: 'green', easy: 'green', intermediate: 'blue', advanced: 'black', expert: 'dbl', freeride: 'dbl' };
const DIFF_LABEL = { green: 'Green', blue: 'Blue', black: 'Black', dbl: 'Double black', park: 'Terrain park' };
const DIFF_COLOR = { green: '#2e9e4f', blue: '#2f6fd0', black: '#1b1b1b', dbl: '#1b1b1b', park: '#8a4fbf' };
const WAIT = '#d98e04', SCHED = '#f2c200', CLOSED = '#8c9a98', LIFT = '#d62828';     // WAIT (amber) = on hold; SCHED (yellow) = scheduled to open later
const STAT_TEXT = { open: 'open', closed: 'closed', hold: 'on hold', scheduled: 'scheduled to open' };
const LIT = new Set(['open', 'hold', 'scheduled']);     // statuses that get lit up on the published map

const diffOf = (p, st) => (st && DIFF_COLOR[st.difficulty] ? st.difficulty : null) || DIFF[p.difficulty] || 'blue';
const esc = (t) => String(t).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const entry = () => TLIST.resorts.find((r) => r.id === TID);
// a resort whose feed lists lifts and no runs (Aspen Snowmass): its runs stay faint and unnamed, and the page says why
const tlo = () => !!(TLIST && entry() && entry().lifts_only);

// ---------- topo view ----------
function tstyle(p, st) {
  const status = st ? st.status : 'unknown';
  const lift = p.kind === 'lift';
  if (lift) {                                          // lifts are red, as on the resorts' own maps
    if (status === 'open') return { color: LIFT, weight: 3.5, opacity: 1 };
    if (status === 'hold') return { color: WAIT, weight: 3, opacity: 0.95, dashArray: '2 5' };
    if (status === 'scheduled') return { color: SCHED, weight: 3.5, opacity: 1, dashArray: '2 5' };
    if (status === 'closed') return { color: LIFT, weight: 2, opacity: 0.45, dashArray: '4 5' };
    return { color: LIFT, weight: 1, opacity: 0.25 };
  }
  if (status === 'closed') return { color: CLOSED, weight: 1.5, opacity: 0.85, dashArray: '4 5' };
  if (status === 'hold') return { color: WAIT, weight: 3, opacity: 0.95, dashArray: '2 5' };
  if (status === 'scheduled') return { color: SCHED, weight: 3.5, opacity: 1, dashArray: '2 5' };
  if (status === 'unknown') return { color: CLOSED, weight: 1, opacity: 0.35 };
  const d = diffOf(p, st);
  return { color: DIFF_COLOR[d], weight: d === 'dbl' ? 4.5 : 3.2, opacity: 1 };
}

function tshown(p, st) {
  if (p.kind === 'lift') return !TF.openOnly || (st && st.status === 'open');
  if (tlo()) return !TF.openOnly;                      // no run has a status: the difficulty and grooming filters mean nothing
  if (!TF.diff.has(diffOf(p, st))) return false;
  if (TF.openOnly && !(st && st.status === 'open')) return false;
  if (TF.groomed && !(st && st.groomed)) return false;
  return true;
}

// `ago(seconds)` comes from shell.js (a second top-level `ago` here would be a SyntaxError: the scripts share one scope)
const fetchedAgo = (ts) => (ts ? ago(Math.max(0, Date.now() / 1000 - ts)) : 'not yet fetched');
// "checked 12 min ago" is the last good poll; the last CHANGE is added only when it is over an hour older (a resort that reads the same
// overnight is not stale), and the Vail Resorts' six say their run status is a daily snapshot
const statusAge = (v) => `status checked ${fetchedAgo(v.fetched)}${v.changed && v.fetched && v.fetched - v.changed > 3600 ? ` · last change ${fetchedAgo(v.changed)}` : ''}${v.daily_runs ? ' · runs: daily snapshot' : ''}`;

// what the hover box says about a line (both topo views)
function thtml(p, st) {
  const label = p.name || (p.kind === 'lift' ? 'Lift' : 'Trail');
  if (p.kind === 'trail' && tlo()) return `<b>${esc(label)}</b> · run status not published`;
  const stat = st && st.status !== 'unknown' ? (STAT_TEXT[st.status] || st.status) : 'status not matched';
  return `<b>${esc(label)}</b> · ${stat}${p.kind === 'trail' ? ` · ${DIFF_LABEL[diffOf(p, st)]}` : ''}${tnoteHtml(st)}`;
}
// the resort's own note beside a status ("Lower section only", "CLOSES AT 3:00PM"): shown under the name, headed by the same "!" as the labels
const tnoteHtml = (st) => (st && st.note ? `<div class="tnote"><span class="tbang">!</span> ${esc(st.note)}</div>` : '');

function tdrawTopo() {
  tlayer.clearLayers();
  const stById = new Map(TVIEW.features.map((f) => [f.id, f]));
  for (const f of TGEO.features) {
    const p = f.properties, st = stById.get(p.id);
    if (!tshown(p, st)) continue;
    const html = thtml(p, st);
    L.geoJSON(f, { style: () => tstyle(p, st), pane: p.kind === 'lift' ? 'lifts' : 'overlayPane' })
      .on('mouseover mousemove', (e) => thover(html, e.originalEvent)).on('mouseout', () => thover(null)).addTo(tlayer);
  }
  tlabelsLayout();
}

// ---------- topo rotation and tilt ----------
/* Leaflet can neither rotate nor tilt. The map box is a square turned and tilted by CSS (`perspective() rotateX() rotate()`) inside
   a clipping wrapper, and big enough that no corner of the window is ever empty (trotSize). TBEAR = the compass direction at the
   top of the screen; the view opens turned like the resort's published trail map (`bearing` in /api/terrain). TTILT = how far the
   map leans back (0 = straight down), so the far side of the mountain reads as further away. Leaflet reads the pointer with
   getBoundingClientRect, which the transform breaks, so this map's `mouseEventToContainerPoint` projects it back (tunproj: wheel
   zoom, pinch and double-click go through it). Dragging is ours: left button pans, right button turns (across) and tilts (up and
   down). The relief alone cannot raise the ridges, so depth comes from cues: a darker, high-contrast hillshade (`.trelief`) and a
   haze over the far side that grows with the tilt (`.thaze`, `--haze`). */
let TBEAR = 0, TTILT = 0, TPERSP = 1500, TNAMES = true, TLAB = [], TDRAG = null, THOOKED = false, TLAYOUT = 0;
const TTILT_HOME = 45, TTILT_MAX = 55;
const RAD = Math.PI / 180;
const turn = (x, y, deg) => { const c = Math.cos(deg * RAD), s = Math.sin(deg * RAD); return [c * x - s * y, s * x + c * y]; };
const tview = () => $('.trot').getBoundingClientRect();

// A point of the map box (offset from its centre, box pixels) -> [x, y, scale] on screen (offset from the window's centre).
function tproj(x, y) {
  const [u, v] = turn(x, y, -TBEAR), a = TTILT * RAD, k = TPERSP / (TPERSP - v * Math.sin(a));
  return [u * k, v * Math.cos(a) * k, k];
}
// The inverse: a screen offset from the window's centre -> the map-box offset under it.
function tunproj(sx, sy) {
  const a = TTILT * RAD, v = (sy * TPERSP) / (TPERSP * Math.cos(a) + sy * Math.sin(a)), k = TPERSP / (TPERSP - v * Math.sin(a));
  return turn(sx / k, v, TBEAR);
}

function trotSize() {
  const el = $('#terrain-map.rot'), { width: W, height: H } = tview();
  TPERSP = Math.round(Math.max(W, H));    // viewer distance: further for a bigger window, so the tilt looks the same
  // the box must reach the window's corners at any bearing: a circle through the farthest corner, as seen on the tilted plane
  const R = Math.max(...[[-W / 2, -H / 2], [W / 2, -H / 2], [-W / 2, H / 2], [W / 2, H / 2]].map(([x, y]) => Math.hypot(...tunproj(x, y))));
  const S = Math.ceil((2 * R + 8) / 64) * 64;                    // in steps, so a tilt drag does not resize the map every pixel
  if (el.offsetWidth !== S) {
    Object.assign(el.style, { width: `${S}px`, height: `${S}px` });
    if (tmap) tmap.invalidateSize({ pan: true, animate: false });   // pan: keeps the same place in the middle
  }
  Object.assign(el.style, { left: `${(W - S) / 2}px`, top: `${(H - S) / 2}px` });
}

function tapply() {
  const el = $('#terrain-map.rot');
  trotSize();
  el.style.transform = `perspective(${TPERSP}px) rotateX(${TTILT}deg) rotate(${-TBEAR}deg)`;
  el.style.setProperty('--bearing', `${TBEAR}deg`);            // labels turn back by this to stay upright
  el.style.setProperty('--unsquish', `${(1 / Math.cos(TTILT * RAD)).toFixed(4)}`);   // and stretch by this, so the tilt does not flatten them
  $('.trot').style.setProperty('--haze', Math.sin(TTILT * RAD).toFixed(3));   // none when looking straight down
  $('.tctl .tnorth').style.transform = `rotate(${-TBEAR}deg)`;
  const flat = $('.tctl .ttilt');
  if (flat) { flat.textContent = TTILT ? '2D' : '3D'; const t = TTILT ? 'Look straight down' : 'Tilt the map'; flat.title = t; flat.setAttribute('aria-label', t); }
  if (!TLAYOUT) TLAYOUT = requestAnimationFrame(() => { TLAYOUT = 0; tlabelsLayout(); });
}
function tsetBear(b) { TBEAR = ((Math.round(b) % 360) + 360) % 360; tapply(); }
function tsetTilt(t) { TTILT = Math.round(Math.min(TTILT_MAX, Math.max(0, t))); tapply(); }

function trotHook() {
  const el = tmap.getContainer();
  tmap.mouseEventToContainerPoint = (e) => {
    const r = tview(), [x, y] = tunproj(e.clientX - (r.left + r.width / 2), e.clientY - (r.top + r.height / 2));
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
  const dx = e.clientX - d.x, dy = e.clientY - d.y, r = tview(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  if (d.rotate) {                                              // half a degree per pixel: across turns, up tilts back
    if (Math.abs(dx) >= Math.abs(dy)) { if (dx) tsetBear(TBEAR + dx * 0.5); else return; d.x = e.clientX; }
    else { const t = TTILT - dy * 0.5; if (Math.round(t) === TTILT) return; tsetTilt(t); d.y = e.clientY; }
    return;
  }
  // keep the point that was grabbed under the pointer (on a tilted map a pixel near the top covers more ground)
  const [ax, ay] = tunproj(d.x - cx, d.y - cy), [bx, by] = tunproj(e.clientX - cx, e.clientY - cy);
  d.x = e.clientX; d.y = e.clientY;
  if (ax !== bx || ay !== by) tmap.panBy([ax - bx, ay - by], { animate: false });
}
function tdragEnd(e) {
  if (TDRAG && TDRAG.id === e.pointerId) { TDRAG.el.classList.remove('dragging'); TDRAG = null; }
}

// Frame the whole resort at the current angle and tilt: project every vertex onto the screen and fit that box. The tilt makes the
// fit depend on where the middle is, so zoom out a quarter step at a time, re-centring each time, until it fits.
function tframe() {
  const z0 = 14, pad = 24, { width: W, height: H } = tview(), pts = [];
  for (const f of TGEO.features) {
    const g = f.geometry;
    for (const line of g.type === 'Polygon' ? g.coordinates : [g.coordinates]) for (const [lon, lat] of line) pts.push(tmap.project([lat, lon], z0));
  }
  if (!pts.length) { tmap.setView([TVIEW.resort.lat, TVIEW.resort.lon], 14, { animate: false }); return; }
  const box = (f) => {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (const p of pts) { const [x, y] = f(p); x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
    return { x0, x1, y0, y1 };
  };
  const flat = box((p) => turn(p.x, p.y, -TBEAR));               // the turned box without the tilt: the first guess
  const k = Math.min((W - 2 * pad) / Math.max(flat.x1 - flat.x0, 1), (H - 2 * pad) / Math.max(flat.y1 - flat.y0, 1));
  let [cx, cy] = turn((flat.x0 + flat.x1) / 2, (flat.y0 + flat.y1) / 2, TBEAR);
  let z = Math.min(17, Math.floor((z0 + Math.log2(k)) * 4) / 4 + 0.5);
  for (let i = 0; i < 40; i++) {
    const s = 2 ** (z - z0);
    for (let j = 0; j < 3; j++) {                                  // centre the projected box on the screen
      const b = box((p) => tproj((p.x - cx) * s, (p.y - cy) * s)), [mx, my] = tunproj((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2);
      cx += mx / s; cy += my / s;
    }
    const b = box((p) => tproj((p.x - cx) * s, (p.y - cy) * s));
    if (b.x1 - b.x0 <= W - 2 * pad && b.y1 - b.y0 <= H - 2 * pad) break;
    z -= 0.25;
  }
  tmap.setView(tmap.unproject([cx, cy], z0), z, { animate: false });
}

// Zoom buttons and compass sit outside the turned box (Leaflet's own controls would turn with it). The compass shows where north
// is; a click goes back to the trail map's angle, and from there to north up.
function tctl() {
  const b = (title, fn, kid) => h('button', { type: 'button', class: 'btn', title, 'aria-label': title, onclick: fn }, kid);
  return h('div', { class: 'tctl overlay' },
    b('Zoom in', () => (T3 ? T3.zoomIn() : tmap.zoomIn()), '+'),
    b('Zoom out', () => (T3 ? T3.zoomOut() : tmap.zoomOut()), '−'),
    h('button', { type: 'button', class: 'btn ttilt', onclick: () => (T3 ? T3.easeTo({ pitch: T3.getPitch() > 1 ? 0 : T3PITCH }) : tsetTilt(TTILT ? 0 : TTILT_HOME)) }, '2D'),
    b('Reset the orientation', () => {
      const home = entry().bearing || 0;
      if (T3) T3.easeTo({ bearing: tnorm(T3.getBearing()) === home ? 0 : home });
      else tsetBear(TBEAR === home ? 0 : home);
    },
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
// One permanent tooltip per named line at the midpoint of its length, kept upright by counter-rotating with --bearing (and
// stretched by --unsquish against the tilt). A greedy pass in SCREEN space keeps only labels that fit without overlapping; the rest are taken off the map.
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
  if (TMODE !== 'topo' || !(T3 || (tmap && $('.trot')))) return;
  const show = new Set();
  if (TNAMES) {
    const stById = new Map(TVIEW.features.map((f) => [f.id, f])), kept = [];
    // where a label lands on the screen: [x, y, scale]. 3D: MapLibre projects onto the terrain (its zoom is one less than
    // Leaflet's for the same scale). Leaflet: through our own turn and tilt.
    let W, H, at, z;
    if (T3) {
      const c = T3.getContainer();
      W = c.clientWidth; H = c.clientHeight; z = T3.getZoom() + 1;
      if (TSHARE) z = Math.max(z, 13);                  // a share frame names its few new runs at any zoom
      at = (l) => { const q = T3.project([l.ll.lng, l.ll.lat]); return [q.x, q.y, 1]; };
    } else {
      ({ width: W, height: H } = tview()); z = tmap.getZoom();
      const half = tmap.getSize().divideBy(2);
      at = (l) => { const cp = tmap.latLngToContainerPoint(l.ll), [sx, sy, k] = tproj(cp.x - half.x, cp.y - half.y); return [sx + W / 2, sy + H / 2, k]; };
    }
    const rank = (l, st) => (l.p.kind === 'lift' ? 0 : st && st.status === 'open' ? 1 : 2);
    const cands = [], named = new Set();
    for (const l of TLAB) {
      const st = stById.get(l.p.id);
      if (!tshown(l.p, st) || (l.p.kind !== 'lift' && (z < 13 || tlo()))) continue;
      if (TSHARE && !TFRESH.has(l.p.id)) continue;       // a share frame names only the terrain that opened
      cands.push({ l, st, r: rank(l, st) });
    }
    cands.sort((a, b) => a.r - b.r || b.l.len - a.l.len);
    for (const { l, st } of cands) {
      if (TSHARE && (kept.length >= TSHARE_NAMES || named.has(l.p.name))) continue;   // a few names, each once (a run is several map pieces)
      const [x, y, k] = at(l), w = (l.p.name.length * (TSHARE ? 7.2 : 6.2) + 10 + (st && st.note ? 12 : 0)) * k, hh = 16 * k;   // far names print smaller (Leaflet tilt)
      const box = [x - w / 2, y - hh / 2, x + w / 2, y + hh / 2];
      if (box[0] < 0 || box[1] < 0 || box[2] > W || box[3] > H) continue;
      if (kept.some((o) => box[0] < o[2] && o[0] < box[2] && box[1] < o[3] && o[1] < box[3])) continue;
      kept.push(box); show.add(l); named.add(l.p.name);
      const status = st ? st.status : 'unknown';
      const cls = l.p.kind === 'lift' ? 'lift' : status === 'open' ? '' : status === 'hold' ? 'wait' : status === 'scheduled' ? 'sched' : status === 'closed' ? 'closed' : 'unk';
      const color = l.p.kind === 'lift' ? LIFT : status === 'open' ? DIFF_COLOR[diffOf(l.p, st)] : '';
      l.html = `<span class="tl ${cls}"${color ? ` style="color:${color}"` : ''}>${esc(l.p.name)}${st && st.note ? '<span class="tbang">!</span>' : ''}</span>`;
    }
  }
  if (T3) {                                             // 3D: one marker per name; hidden when a ridge is in front of it
    for (const l of TLAB) {
      if (show.has(l)) {
        if (!l.mk) l.mk = new maplibregl.Marker({ element: h('div', { class: 'tlabel' }), opacityWhenCovered: '0' }).setLngLat([l.ll.lng, l.ll.lat]);
        if (l.mk._shown !== l.html) { l.mk.getElement().innerHTML = l.html; l.mk._shown = l.html; }
        if (!l.mk._on) { l.mk.addTo(T3); l.mk._on = true; }
      } else if (l.mk && l.mk._on) { l.mk.remove(); l.mk._on = false; }
    }
    return;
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
    const c = st.status === 'scheduled' ? SCHED : st.status !== 'open' ? WAIT : l.kind === 'lift' ? LIFT : DIFF_COLOR[diffOf({}, st)];
    return sv('g', {}, sv('rect', { ...boxOf(l), fill: 'none', stroke: '#fff', 'stroke-width': 7, opacity: 0.9 }),
      sv('rect', { ...boxOf(l), fill: 'none', stroke: c, 'stroke-width': 3.5, 'stroke-dasharray': st.status === 'open' ? '' : '8 5' }));
  };
  const hit = (l) => {
    const st = stById.get(l.id);
    const stat = st && st.status !== 'unknown' ? (STAT_TEXT[st.status] || st.status) : 'status not matched';
    const r = sv('rect', { ...boxOf(l), fill: 'transparent', 'pointer-events': 'all' }, sv('title', {}, `${l.text} · ${l.kind} · ${stat}${st && st.note ? ` · ${st.note}` : ''}`));
    if (st && st.note) {                                 // a native <title> never shows on touch: a name with a note also opens our own box
      const html = `<b>${esc(l.text)}</b> · ${stat}${tnoteHtml(st)}`;
      r.dataset.note = '1';
      r.addEventListener('mousemove', (e) => thover(html, e));
      r.addEventListener('mouseleave', () => thover(null));
      r.addEventListener('click', (e) => thover(html, e));
    }
    return r;
  };
  // the "!" badge at a name's top right corner, for every name with a note (lit or dimmed)
  const bang = (l) => {
    const b = boxOf(l), x = l.cx + b.width / 2 - 2, y = l.cy - b.height / 2 + 2;
    return sv('g', { transform: b.transform, 'pointer-events': 'none' },
      sv('circle', { cx: x, cy: y, r: 16, style: 'fill:var(--when)', stroke: '#fff', 'stroke-width': 3 }),
      sv('text', { x, y: y + 9, 'text-anchor': 'middle', 'font-size': 26, 'font-weight': 700, fill: '#fff', 'font-family': 'sans-serif' }, '!'));
  };
  return sv('svg', { xmlns: NS, viewBox: `0 0 ${W} ${H}`, width: W, height: H },
    sv('defs', {}, clip),
    sv('image', { href: url, width: W, height: H }),
    lab.available ? sv('rect', { width: W, height: H, fill: '#fff', opacity: 0.66 }) : '',     // dampen everything (unless there is no status to light anything up) ...
    sv('g', { 'clip-path': 'url(#tclip)' }, sv('image', { href: url, width: W, height: H })),   // ... except the names that are open
    sv('g', {}, ...lit.map(outline)),
    sv('g', {}, ...lab.labels.filter((l) => stById.get(l.id) && stById.get(l.id).note).map(bang)),
    sv('g', {}, ...lab.labels.map(hit)));
}

function tdrawPublished() {
  if (TPUB.overlay) TPUB.overlay.remove();
  TPUB.overlay = L.svgOverlay(tpubSvg(), [[0, 0], [TPUB.H, TPUB.W]], { interactive: true }).addTo(tmap);
}

const tdraw = () => (TMODE === 'published' ? tdrawPublished() : T3 ? tdraw3d() : tdrawTopo());

// ---------- panel ----------
function tpanel() {
  const V = TMODE === 'published' ? TPUB.lab : TVIEW, c = V.counts, un = V.unmatched, pub = TMODE === 'published';
  const chk = (label, on, fn) => { const i = h('input', { type: 'checkbox' }); i.checked = on; i.onchange = () => fn(i.checked); return h('label', { class: 'tf' }, i, ' ', label); };
  const sel = h('select', { id: 't-resort', 'aria-label': 'Resort' }, ...TLIST.resorts.map((r) => h('option', { value: r.id }, r.name)));
  sel.value = TID; sel.onchange = () => tload(sel.value);
  const mode = (m, text) => h('button', { type: 'button', class: 'btn' + (TMODE === m ? ' on' : ''), 'aria-pressed': String(TMODE === m), onclick: () => TMODE !== m && tload(TID, m) }, text);
  // The header is all that shows while the panel is folded (the default on a phone, where the open panel hid most of the map):
  // the resort and one line of counts. The body is everything else.
  const lo = tlo();
  const open = tpanelOpen(), sum = V.available ? `${lo ? '' : `${c.trail.open}/${c.trail.total} runs · `}${c.lift.open}/${c.lift.total} lifts open` : 'no live status';
  const toggle = h('button', { type: 'button', class: 'tp-toggle', 'aria-expanded': String(open), 'aria-controls': 'tp-body', 'aria-label': 'Map options and key' },
    h('span', { class: 'tp-name' }, entry().name), h('span', { class: 'tp-sum' }, sum), h('span', { class: 'tp-caret', 'aria-hidden': 'true' }));
  const bodyEl = h('div', { class: 'tp-body', id: 'tp-body', hidden: !open });
  toggle.onclick = () => {
    const now = bodyEl.hidden;                                  // hidden means it is about to open
    bodyEl.hidden = !now; toggle.setAttribute('aria-expanded', String(now)); TPANEL = now;
    if (!TEMBED) try { localStorage.setItem('snow.terrain.panel', now ? '1' : '0'); } catch { /* private mode */ }
  };
  const put = (...kids) => kids.forEach((k) => k && bodyEl.append(k));                // h() skips null children; append() would print them
  put(
    TEMBED ? null : h('h1', {}, 'Open terrain'), TEMBED ? null : sel,
    entry().published_map ? h('div', { class: 'tmode', role: 'group', 'aria-label': 'Map' }, mode('published', 'Published map'), mode('topo', 'Relief map')) : null,
    V.available
      ? h('div', { class: 'small', role: 'status' }, `${lo ? '' : `${c.trail.open} of ${c.trail.total} trails open · `}${c.lift.open} of ${c.lift.total} lifts open${c.lift.scheduled ? ` · ${c.lift.scheduled} lift${c.lift.scheduled === 1 ? '' : 's'} scheduled` : ''}${!lo && c.trail.scheduled ? ` · ${c.trail.scheduled} trail${c.trail.scheduled === 1 ? '' : 's'} scheduled` : ''} · ${statusAge(V)}`)
      : h('div', { class: 'small', role: 'status' }, 'No live status stored for this resort yet: the map is shown as published, nothing is lit up.'),
    lo ? h('div', { class: 'small tlo' }, 'Lifts only: this resort publishes lift status but not run status, so its runs are drawn faint and are not named.') : null,
    pub ? null : h('div', { class: 'small' }, T3ON
      ? 'Right-click and drag (two fingers on a phone) to turn and tilt. It opens turned like the resort\'s trail map; the compass button resets it.'
      : 'Right-click and drag to turn the map. It opens turned like the resort\'s trail map; the compass button resets it.'),
    h('div', { class: 'tfilters' },
      pub ? null : chk('Names', TNAMES, (v) => { TNAMES = v; try { localStorage.setItem('snow.terrain.names', v ? '1' : '0'); } catch { /* private mode */ } tlabelsLayout(); }),
      pub ? null : chk('Open only', TF.openOnly, (v) => { TF.openOnly = v; tdraw(); }),
      lo ? null : chk('Groomed only', TF.groomed, (v) => { TF.groomed = v; tdraw(); }),
      ...(lo ? [] : Object.keys(DIFF_LABEL).map((k) => chk(DIFF_LABEL[k], TF.diff.has(k), (v) => { v ? TF.diff.add(k) : TF.diff.delete(k); tdraw(); })))),
    h('div', { class: 'tkey small' },
      lo ? null : h('span', {}, h('i', { class: 'sw', style: `background:${DIFF_COLOR.green}` }), pub ? ' open run (outline = difficulty)' : ' open (colour = difficulty)'),
      lo ? null : h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${CLOSED}` }), pub ? ' closed: dimmed' : ' closed'),
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${SCHED}` }), ' scheduled to open'),
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${WAIT}` }), ' on hold'),
      h('span', {}, h('i', { class: 'sw', style: `background:${LIFT}` }), pub ? ' open lift' : ' lift (open solid, closed dashed)'),
      lo ? null : h('span', {}, h('b', { class: 'tbang' }, '!'), pub ? ' a note from the resort: hover or tap the name' : ' a note from the resort: hover the line')),
    un.length ? h('details', { class: 'small' }, h('summary', {}, `${un.length} on the resort's list but not ${pub ? 'found on the map image' : 'matched to the map'}`), h('div', {}, un.join(', '))) : null,
    pub
      ? h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. ', h('a', { href: TPUB.lab.map.page, target: '_blank', rel: 'noopener' }, TPUB.lab.map.credit), ' (official PDF on their site); names located on it by this site.')
      : h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. Relief: Tiles © Esri (Esri, USGS, NGA, NASA and others). Trails © OpenStreetMap contributors (ODbL).', T3ON ? ' Elevation: Terrain Tiles on AWS Open Data (USGS 3DEP and others). 3D: MapLibre.' : ''));
  return h('div', { class: 'terrain-panel overlay' }, toggle, bodyEl);
}

// Open or folded: a choice made on this device wins; with none, a phone starts folded and everything wider open. It lives in a
// variable too, because the panel is built again whenever the resort or the view changes. (Embedded: nothing is remembered.)
let TPANEL = null;
function tpanelOpen() {
  if (TPANEL == null) {
    let saved = null;
    if (!TEMBED) try { saved = localStorage.getItem('snow.terrain.panel'); } catch { /* private mode */ }
    TPANEL = saved ? saved === '1' : !matchMedia('(max-width: 640px), (max-height: 500px)').matches;   // a phone, held either way
  }
  return TPANEL;
}

// ---------- 3D topo view (MapLibre) ----------
/* The mountains really rise: MapLibre GL draws the relief on our own elevation tiles (static/data/terrain/dem/<id>/, built once by
   scripts/build_terrain_dem.py from Terrain Tiles on AWS Open Data, which is USGS 3DEP in the US) and drapes the same Esri
   hillshade over it. MapLibre (vendored, about 1 MB) is loaded only for this view. Fine elevation tiles cover only the ski area
   and coarse ones reach the horizon, so a missing tile is a 404 and MapLibre uses its parent. Without WebGL, or if anything here
   fails, tload falls back to the Leaflet view above. Turning, tilting and dragging are MapLibre's own. */
let T3 = null, T3ON = false, T3LIB = null, T3MOVE = 0;
const T3PITCH = 60, T3EXAG = 1.5;
const RELIEF = 'https://server.arcgisonline.com/ArcGIS/rest/services/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}';
const tnorm = (b) => ((Math.round(b) % 360) + 360) % 360;
// MapLibre line dashes are in line widths (Leaflet's are pixels); same looks as tstyle()
const T3LINES = [
  ['unk', { 'line-color': CLOSED, 'line-width': 1, 'line-opacity': 0.35 }],
  ['closed', { 'line-color': CLOSED, 'line-width': 1.5, 'line-opacity': 0.85, 'line-dasharray': [2.7, 3.3] }],
  ['wait', { 'line-color': WAIT, 'line-width': 3, 'line-opacity': 0.95, 'line-dasharray': [0.7, 1.7] }],
  ['sched', { 'line-color': SCHED, 'line-width': 3.5, 'line-opacity': 1, 'line-dasharray': [0.7, 1.7] }],
  ['open', { 'line-color': ['get', 'color'], 'line-width': ['case', ['==', ['get', 'dbl'], 1], 4.5, 3.2] }],
  ['lift-unk', { 'line-color': LIFT, 'line-width': 1, 'line-opacity': 0.25 }],
  ['lift-closed', { 'line-color': LIFT, 'line-width': 2, 'line-opacity': 0.45, 'line-dasharray': [2, 2.5] }],
  ['lift-wait', { 'line-color': WAIT, 'line-width': 3, 'line-opacity': 0.95, 'line-dasharray': [0.7, 1.7] }],
  ['lift-sched', { 'line-color': SCHED, 'line-width': 3.5, 'line-opacity': 1, 'line-dasharray': [0.7, 1.7] }],
  ['lift-open', { 'line-color': LIFT, 'line-width': 3.5 }],
];

function twebgl() {
  try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch { return false; }
}

function tmaplibre() {                                   // inject the vendored library once
  if (!T3LIB) {
    T3LIB = new Promise((ok, no) => {
      document.head.append(h('link', { rel: 'stylesheet', href: '/static/vendor/maplibre/maplibre-gl.css' }));
      const s = h('script', { src: '/static/vendor/maplibre/maplibre-gl.js' });
      s.onload = ok; s.onerror = () => { T3LIB = null; no(new Error('MapLibre did not load')); };
      document.head.append(s);
    });
  }
  return T3LIB;
}

function tcls(p, st) {
  const s = st ? st.status : 'unknown';
  return (p.kind === 'lift' ? 'lift-' : '') + (s === 'open' ? 'open' : s === 'hold' ? 'wait' : s === 'scheduled' ? 'sched' : s === 'closed' ? 'closed' : 'unk');
}

function tdraw3d() {
  const stById = new Map(TVIEW.features.map((f) => [f.id, f])), features = [];
  for (const f of TGEO.features) {
    const p = f.properties, st = stById.get(p.id);
    if (!tshown(p, st)) continue;
    const d = diffOf(p, st);
    const fresh = TSHARE ? TFRESH.get(p.id) || '' : '';       // share clip: 'y' opened since yesterday, 's' earlier since Sunday
    features.push({ type: 'Feature', geometry: f.geometry, properties: { cls: tcls(p, st), color: DIFF_COLOR[d], dbl: d === 'dbl' ? 1 : 0, html: thtml(p, st), fresh, dim: TSHARE && !fresh ? 1 : 0 } });
  }
  T3.getSource('trails').setData({ type: 'FeatureCollection', features });
  tlabelsLayout();
}

function t3ui() {                                        // compass and 2D/3D button follow the camera
  const n = $('.tctl .tnorth'), b = $('.tctl .ttilt');
  if (n) n.style.transform = `rotate(${-T3.getBearing()}deg)`;
  if (b) { const tilted = T3.getPitch() > 1, t = tilted ? 'Look straight down' : 'Tilt the map'; b.textContent = tilted ? '2D' : '3D'; b.title = t; b.setAttribute('aria-label', t); }
}

async function tload3d() {
  T3ON = true;
  const [geo, view, dem, , chg] = await Promise.all([
    fetch(`/static/data/terrain/${TID}.geojson`).then((r) => r.json()),
    api(`/api/terrain/${TID}`),
    fetch(`/static/data/terrain/dem/${TID}/meta.json`).then((r) => { if (!r.ok) throw new Error('no elevation tiles for this resort'); return r.json(); }),
    tmaplibre(),
    TSHARE ? api(`/api/terrain/${TID}/changes`) : null,
  ]);
  TGEO = geo; TVIEW = view;
  if (TSHARE) tshareWindows(chg);
  try { TNAMES = localStorage.getItem('snow.terrain.names') !== '0'; } catch { /* private mode */ }
  const body = clear($('#body'));
  body.append(h('div', { class: 'terrain-wrap' },
    h('div', { id: 'terrain-map', class: 'm3d', role: 'application', 'aria-label': `3D trail map of ${view.resort.name}` }),
    tctl(), h('div', { class: 'thover small', hidden: true }), tpanel()));
  const dsrc = { type: 'raster-dem', tiles: [`${location.origin}/static/data/terrain/dem/${TID}/{z}/{x}/{y}.png`], encoding: 'terrarium',
    tileSize: 256, minzoom: dem.minzoom, maxzoom: dem.maxzoom, bounds: dem.bounds };
  const bearing = entry().bearing || 0, [w, s, e, n] = dem.bounds;
  T3 = new maplibregl.Map({
    container: 'terrain-map', attributionControl: false, maxPitch: 70, minZoom: 10, maxZoom: 17.5,
    maxBounds: [[w, s], [e, n]], center: [view.resort.lon, view.resort.lat], zoom: 13, bearing, pitch: T3PITCH,
    style: {
      version: 8,
      sources: {
        dem: dsrc, dem2: { ...dsrc },                   // MapLibre wants separate sources for the terrain and the hillshade
        relief: { type: 'raster', tiles: [RELIEF], tileSize: 256, maxzoom: 16 },
        trails: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
      },
      layers: [
        { id: 'bg', type: 'background', paint: { 'background-color': '#fbfbf9' } },
        { id: 'relief', type: 'raster', source: 'relief', paint: { 'raster-opacity': 0.8, 'raster-contrast': 0.15 } },
        { id: 'shade', type: 'hillshade', source: 'dem2', paint: { 'hillshade-exaggeration': 0.3, 'hillshade-shadow-color': '#38485a', 'hillshade-highlight-color': '#ffffff', 'hillshade-accent-color': '#5a6a7a' } },
        ...T3LINES.map(([c, paint]) => ({ id: `t3-${c}`, type: 'line', source: 'trails', filter: ['==', ['get', 'cls'], c], layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: TSHARE && (c === 'open' || c === 'lift-open') ? { ...paint, 'line-opacity': ['case', ['==', ['get', 'dim'], 1], 0.4, 1] } : paint })),   // share: what did not just open fades
        ...(TSHARE ? tshareLayers() : []),
        { id: 't3-hit', type: 'line', source: 'trails', paint: { 'line-color': '#000', 'line-width': 12, 'line-opacity': 0.01 } },   // wide, invisible: for hover
      ],
      terrain: { source: 'dem', exaggeration: T3EXAG },
      sky: { 'sky-color': '#8fb9e3', 'horizon-color': '#dfe9f3', 'fog-color': '#eef2f6', 'sky-horizon-blend': 0.7, 'horizon-fog-blend': 0.5, 'fog-ground-blend': 0.25, 'atmosphere-blend': 0.6 },
    },
  });
  T3.on('error', (ev) => { if (!(ev.error && ev.error.status === 404)) console.error(ev.error || ev); });   // a 404 is a tile outside its ring
  await new Promise((ok, no) => {                       // a style that never loads falls back too
    const t = setTimeout(() => no(new Error('3D map did not load')), 20000);
    T3.once('load', () => { clearTimeout(t); ok(); });
  });
  // frame every run and lift at the trail map's angle, then lean back
  let x0 = 180, y0 = 90, x1 = -180, y1 = -90;
  for (const f of geo.features) {
    for (const [lon, lat] of f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates) {
      x0 = Math.min(x0, lon); x1 = Math.max(x1, lon); y0 = Math.min(y0, lat); y1 = Math.max(y1, lat);
    }
  }
  const cam = x0 < x1 ? T3.cameraForBounds([[x0, y0], [x1, y1]], { bearing, padding: 40 }) : null;
  if (cam) T3.jumpTo({ center: cam.center, zoom: Math.max(11, cam.zoom - 0.35), bearing, pitch: T3PITCH });
  tlabelsBuild();
  tdraw3d();
  t3ui();
  T3.on('move', () => { if (!T3MOVE) T3MOVE = requestAnimationFrame(() => { T3MOVE = 0; if (T3) tlabelsLayout(); }); });
  T3.on('moveend', tlabelsLayout);
  T3.on('rotate', t3ui); T3.on('pitch', t3ui);
  T3.on('mousemove', 't3-hit', (ev) => {
    T3.getCanvas().style.cursor = 'pointer';
    thover(T3.isMoving() ? null : ev.features[0].properties.html, ev.originalEvent);
  });
  T3.on('mouseleave', 't3-hit', () => { T3.getCanvas().style.cursor = ''; thover(null); });
  if (TSHARE) await tshareReady(geo, view);
}

// ---------- share clips (?share=1) ----------
/* scripts/make_share.py opens /terrain?resort=<id>&share=1 in a 540 x 540 window (two device pixels per pixel) and turns the camera
   round the mountain one frame at a time through window.__share.frame(bearing). What is lit comes from /api/terrain/<id>/changes: gold
   (--new-1) = opened since yesterday, teal (--new-2) = opened earlier, since last Sunday; everything else fades and only the names
   of what opened are printed. 3D only: with no WebGL the page says why through window.__share.error and the script stops.
   window.__share = { done, error, info, frame(bearing, { pitch }) }; `done` turns true when the first frame can be taken. */
const TSHARE_NAMES = 9, TSHARE_PITCH = 58, TSHARE_PAD = { top: 30, bottom: 130, left: 0, right: 0 };   // room for the legend under the mountain
const TFRESH = new Map();                                // map feature id -> 'y' (since yesterday) | 's' (earlier, since Sunday)
let TSHCAM = null, TSHCHG = null, TSHROWS = [];
if (TSHARE) window.__share = { done: false, error: null, info: null, frame: tshareFrame };

const tshN = (n, one) => `${n} ${one}${n === 1 ? '' : 's'}`;
const tshSay = (runs, lifts) => [runs ? tshN(runs, 'run') : '', lifts ? tshN(lifts, 'lift') : ''].filter(Boolean).join(' and ') || 'nothing new';
function tshDate(day) { const [y, m, d] = day.split('-').map(Number); return new Date(y, m - 1, d).toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }); }

function tshareWindows(chg) {
  TSHCHG = chg;
  const w = chg.windows || [], y = w.find((x) => x.key === 'yesterday'), s = w.find((x) => x.key === 'sunday');
  TFRESH.clear();
  for (const id of s ? s.ids : []) TFRESH.set(id, 's');
  for (const id of y ? y.ids : []) TFRESH.set(id, 'y');      // opened in both windows: the brighter colour
  const key = (o) => `${o.kind}|${o.name}`, inY = new Set((y ? y.opened : []).map(key));
  const count = (list) => [list.filter((o) => o.kind === 'trail').length, list.filter((o) => o.kind === 'lift').length];
  TSHROWS = [];
  if (y) TSHROWS.push({ k: 'y', text: `Opened ${y.label}`, n: tshSay(...count(y.opened)), opened: y.opened });
  if (s && !s.merged) TSHROWS.push({ k: 's', text: `Opened earlier, ${s.label}`, n: tshSay(...count(s.opened.filter((o) => !inY.has(key(o))))), opened: s.opened });
}

function tshareLayers() {                                // a soft glow under a solid line, drawn above the faded ones
  const out = [], layout = { 'line-cap': 'round', 'line-join': 'round' };
  for (const [k, col] of [['s', cssVar('--new-2')], ['y', cssVar('--new-1')]]) {
    const filter = ['==', ['get', 'fresh'], k];
    out.push({ id: `t3-halo-${k}`, type: 'line', source: 'trails', filter, layout, paint: { 'line-color': col, 'line-width': 13, 'line-blur': 7, 'line-opacity': 0.6 } },
      { id: `t3-new-${k}`, type: 'line', source: 'trails', filter, layout, paint: { 'line-color': col, 'line-width': 5 } });
  }
  return out;
}

function tshareFail(err) {
  console.error(err);
  window.__share.error = String((err && err.message) || err);
  const wrap = $('.terrain-wrap') || $('#body');
  if (wrap) wrap.append(h('div', { class: 'sh-top' }, 'Share frame unavailable: ' + window.__share.error));
}

async function tshareSettle() {                          // the next frame is ready when the map has its tiles and has stopped moving
  const raf = () => new Promise((ok) => requestAnimationFrame(ok));
  T3.triggerRepaint(); await raf(); await raf();
  for (let i = 0; i < 400 && !(T3.loaded() && !T3.isMoving()); i++) await sleep(25);
  tlabelsLayout(); await raf(); await raf();
}

async function tshareFrame(bearing, o = {}) {
  T3.jumpTo({ center: TSHCAM.center, zoom: o.zoom ?? TSHCAM.zoom, bearing, pitch: o.pitch ?? TSHARE_PITCH, padding: TSHARE_PAD });
  await tshareSettle();
  return true;
}

async function tshareReady(geo, view) {
  // the camera: the centre of the lines, and a zoom at which the circle round (nearly) all of them fits the square at any bearing
  const pts = [];
  for (const f of geo.features) for (const c of f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates) pts.push(c);
  const lons = pts.map((c) => c[0]), lats = pts.map((c) => c[1]);
  const cx = (Math.min(...lons) + Math.max(...lons)) / 2, cy = (Math.min(...lats) + Math.max(...lats)) / 2, k = Math.cos(cy * RAD);
  const dist = pts.map(([x, y]) => Math.hypot((x - cx) * 111320 * k, (y - cy) * 110574)).sort((a, b) => a - b);
  const R = dist[Math.floor(dist.length * 0.97)] || 3000, box = Math.min(T3.getContainer().clientWidth, T3.getContainer().clientHeight);
  const zoom = Math.min(15.5, Math.max(11, Math.log2((78271.517 * k * box) / (2.2 * R)) - 0.2));
  TSHCAM = { center: [cx, cy], zoom };
  const home = entry().bearing || 0;
  T3.jumpTo({ center: TSHCAM.center, zoom, bearing: home, pitch: TSHARE_PITCH, padding: TSHARE_PAD });
  const dot = (k2) => h('i', { class: 'sw', style: `background:${cssVar(k2 === 'y' ? '--new-1' : '--new-2')}` });
  $('.terrain-wrap').append(
    h('div', { class: 'sh-top' }, h('div', { class: 'sh-resort' }, view.resort.name), h('div', { class: 'sh-sub' }, `What opened · ${tshDate(TSHCHG.today)}`)),
    h('div', { class: 'sh-legend' }, ...(TSHROWS.length ? TSHROWS.map((r) => h('div', {}, dot(r.k), r.text, ': ', h('span', { class: 'n' }, r.n))) : [h('div', {}, 'No earlier day to compare with yet')])),
    h('div', { class: 'sh-credit' }, 'Trails © OpenStreetMap contributors · relief Esri · elevation USGS 3DEP · status from the resort · Rockies snow'));
  tlabelsLayout();
  await tshareSettle();
  window.__share.info = { resort: view.resort.name, id: view.resort.id, bearing: home, today: TSHCHG.today, zoom, pitch: TSHARE_PITCH, rows: TSHROWS.map((r) => ({ k: r.k, text: r.text, n: r.n })) };
  window.__share.done = true;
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
  body.append(h('div', { class: 'terrain-wrap' }, h('div', { id: 'terrain-map', class: 'pubmap', role: 'application', 'aria-label': `Published trail map of ${entry().name}` }),
    h('div', { class: 'thover small', hidden: true }), tpanel()));
  tmap = L.map('terrain-map', { crs: L.CRS.Simple, minZoom: -5, maxZoom: 2, zoomSnap: 0, zoomDelta: 0.5, attributionControl: false, zoomControl: false });   // zoomSnap 0: the first view fits the window exactly
  L.control.zoom({ position: 'bottomright' }).addTo(tmap);       // top left is where the panel is
  const bounds = [[0, 0], [TPUB.H, TPUB.W]];
  tdraw();
  tmap.fitBounds(bounds);
  tmap.setMinZoom(tmap.getZoom() - 1);
  tmap.setMaxBounds(L.latLngBounds(bounds).pad(0.25));
  tmap.on('movestart zoomstart', () => thover(null));
  tmap.getContainer().addEventListener('pointerdown', (e) => { if (!(e.target.dataset && e.target.dataset.note)) thover(null); });   // a tap elsewhere closes a tapped note
}

async function tloadTopo() {
  const [geo, view] = await Promise.all([fetch(`/static/data/terrain/${TID}.geojson`).then((r) => r.json()), api(`/api/terrain/${TID}`)]);
  TGEO = geo; TVIEW = view;
  try { TNAMES = localStorage.getItem('snow.terrain.names') !== '0'; } catch { /* private mode */ }
  const body = clear($('#body'));
  body.append(h('div', { class: 'terrain-wrap' },
    h('div', { class: 'trot' }, h('div', { id: 'terrain-map', class: 'rot', role: 'application', 'aria-label': `Trail map of ${view.resort.name}` }),
      h('div', { class: 'thaze', 'aria-hidden': 'true' })),
    tctl(), h('div', { class: 'thover small', hidden: true }), tpanel()));
  trotSize();
  // no Leaflet controls (they would turn with the map: see tctl) and no Leaflet drag (see trotHook)
  tmap = L.map('terrain-map', { zoomSnap: 0.25, zoomControl: false, attributionControl: false, dragging: false });
  trotHook();
  // shaded relief only (no roads, lettering, contours or boundaries) and faded, so the runs and lifts are what you see
  L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Elevation/World_Hillshade/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 16, maxZoom: 17, opacity: 0.9, className: 'trelief', attribution: 'Tiles &copy; Esri' }).addTo(tmap);
  tmap.createPane('lifts'); tmap.getPane('lifts').style.zIndex = 450;
  tlayer = L.layerGroup().addTo(tmap);
  tlabelsBuild();
  TTILT = TTILT_HOME;                                            // every resort opens leaning back a little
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
  if (T3) { T3.remove(); T3 = null; }
  T3ON = false;
  if (TSHARE) {                                           // a share frame is the 3D map or nothing: no flat fallback, the script is told why
    try { if (!twebgl()) throw new Error('WebGL is not available in this browser'); await tload3d(); } catch (err) { tshareFail(err); }
    return;
  }
  if (TMODE === 'published') {
    try { await tloadPublished(); return; } catch (err) { console.error('published map unavailable, showing the relief map', err); if (tmap) { tmap.remove(); tmap = null; } TMODE = 'topo'; }
  }
  if (twebgl()) {
    try { await tload3d(); return; } catch (err) {
      console.error('3D map unavailable, showing the flat relief map', err);
      if (T3) { try { T3.remove(); } catch { /* half built */ } T3 = null; }
      T3ON = false;
    }
  }
  await tloadTopo();
}

start({
  nav: 'terrain', windowTools: false, needsData: false, scope: false,
  async render() {
    if (tmap || T3) return;
    $('#ttl') && $('#ttl').remove(); $('#toolbar') && $('#toolbar').remove();
    if (!THOOKED) {                                       // once: a second set would pan twice per move
      THOOKED = true;
      addEventListener('pointermove', tdragMove);
      addEventListener('pointerup', tdragEnd);
      addEventListener('pointercancel', tdragEnd);
      addEventListener('resize', () => { if (TMODE === 'topo' && tmap) tapply(); });
    }
    const body = clear($('#body'));
    body.append(h('div', { class: 'terrain-wrap' }, waitNote('Loading terrain…', 'radar-msg overlay')));
    TLIST = await api('/api/terrain');
    let id = null;
    id = new URLSearchParams(location.search).get('resort');
    try { if (!TEMBED && !TLIST.resorts.some((r) => r.id === id)) id = localStorage.getItem('snow.terrain'); } catch { /* ignore */ }
    if (!TLIST.resorts.some((r) => r.id === id)) id = TLIST.resorts[0].id;
    await tload(id, TSHARE ? 'topo' : undefined);
  },
});
