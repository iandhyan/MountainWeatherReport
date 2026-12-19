'use strict';
/* Terrain: which trails and lifts are open. Two views of the same status (stored by the data job, joined by NAME in app/terrain.py):
   - Published map: the resort's own trail-map image, with the names printed on it located in IMAGE pixels
     (/api/terrain/<id>/labels, read off the image by scripts/build_trail_map.py). Open names are lit up, everything else is dimmed.
     No coordinates are involved anywhere in this view.
   - Topo map: OpenStreetMap trail and lift lines (/static/data/terrain/<id>.geojson) on aerial imagery (USGS; Esri shaded relief in the Leaflet fallback). Drawn in 3D by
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
const WAIT = '#d98e04', SCHED = '#d6248f', CLOSED = '#8c9a98', LIFT = '#d62828';     // WAIT (amber) = on hold; SCHED (magenta) = expected to open
const STAT_TEXT = { open: 'open', closed: 'closed', hold: 'on hold', scheduled: 'expected' };
// the two "not running, but not simply closed" statuses, said the same way in the key and the hover box
const STAT_DEF = { scheduled: 'not open yet; the resort plans to open it', hold: 'paused or limited now (a hold or delay, or ski school only)' };
const tdefHtml = (st) => (st && STAT_DEF[st.status] ? `<div class="tdef">${STAT_DEF[st.status]}</div>` : '');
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
  return `<b>${esc(label)}</b> · ${stat}${p.kind === 'trail' ? ` · ${DIFF_LABEL[diffOf(p, st)]}` : ''}${tdefHtml(st)}${tnoteHtml(st)}`;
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
    T3ON && !TSHARE ? b('Recenter on the resort', () => { if (T3 && T3HOME) T3.easeTo({ ...T3HOME, bearing: entry().bearing || 0, pitch: T3PITCH, duration: 700 }); }, '◎') : null,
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
    if (!p.name || p.restOf) continue;                // the closed piece of a part-open run: its name is printed once, on the open one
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
  if (TSHARE && TSHSET) {                                // a clip names the same runs in every frame: nothing pops in or out
    for (const l of TSHSET) show.add(l);
  } else if (TNAMES) {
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
    const cands = [], named = new Set(), far = [], keptB = (TSHPROJ || []).map(() => []);
    const hit = (a, b) => a[0] < b[2] && b[0] < a[2] && a[1] < b[3] && b[1] < a[3];
    for (const l of TLAB) {
      const st = stById.get(l.p.id);
      if (!tshown(l.p, st) || (l.p.kind !== 'lift' && (z < 13 || tlo()))) continue;
      if (TSHARE && (l.p.kind !== 'lift' || !st || st.status !== 'open' || !TFRESH.has(l.p.id))) continue;   // a clip prints lift names only, and only for lifts that opened in its windows (since yesterday or Sunday): never run names, never a lift that has long been open
      cands.push({ l, st, r: TSHARE && TFRESH.has(l.p.id) ? -1 : rank(l, st) });       // a lift that just opened first
    }
    const d2 = (l) => (TISL ? (l.ll.lng - TISL.cx) ** 2 + (l.ll.lat - TISL.cy) ** 2 : 0);
    cands.sort((a, b) => a.r - b.r || (TSHARE ? d2(a.l) - d2(b.l) : b.l.len - a.l.len));   // a clip prefers the piece of a run nearest the middle of the island
    for (const { l, st } of cands) {
      if (TSHARE && (kept.length >= TSHARE_NAMES || named.has(l.p.name))) continue;   // a few names, each once (a run is several map pieces)
      const [x, y, k] = at(l), w = (l.p.name.length * (TSHARE ? 5.2 : 6.2) + 10 + (st && st.note ? 12 : 0)) * k, hh = (TSHARE ? 11 : 16) * k;   // far names print smaller (Leaflet tilt)
      const box = [x - w / 2, y - hh / 2, x + w / 2, y + hh / 2];
      if (box[0] < 0 || box[1] < 0 || box[2] > W || box[3] > H) continue;
      if (kept.some((o) => box[0] < o[2] && o[0] < box[2] && box[1] < o[3] && o[1] < box[3])) continue;
      if (TSHPROJ && TSHPROJ.some((m, i) => { const q = m.get(l), b2 = [q[0] - w / 2, q[1] - hh / 2 - 9, q[0] + w / 2, q[1] + hh / 2 - 9]; return keptB[i].some((o) => hit(b2, o)); })) continue;   // two names meet at some bearing of the lap
      if (TSHARE && TISL && far.some((o) => Math.hypot((o.lng - l.ll.lng) * 111320 * TISL.k, (o.lat - l.ll.lat) * 110574) < TISL.R * 0.3)) continue;   // a clip's names stay apart on the ground, so no turn of the camera makes two meet
      if (TSHARE) far.push(l.ll);
      if (TSHPROJ) TSHPROJ.forEach((m, i) => { const q = m.get(l); keptB[i].push([q[0] - w / 2, q[1] - hh / 2 - 9, q[0] + w / 2, q[1] + hh / 2 - 9]); });
      kept.push(box); show.add(l); named.add(l.p.name);
      const status = st ? st.status : 'unknown';
      const cls = l.p.kind === 'lift' ? 'lift' : status === 'open' ? '' : status === 'hold' ? 'wait' : status === 'scheduled' ? 'sched' : status === 'closed' ? 'closed' : 'unk';
      const color = l.p.kind === 'lift' ? LIFT : status === 'open' ? DIFF_COLOR[diffOf(l.p, st)] : '';
      l.html = `<span class="tl ${cls}"${color ? ` style="color:${color}"` : ''}>${esc(l.p.name)}${st && st.note ? '<span class="tbang">!</span>' : ''}</span>`;
    }
    if (TSHARE && TSHLOCK && show.size) TSHSET = new Set(show);
  }
  if (T3) {                                             // 3D: one marker per name; hidden when a ridge is in front of it
    for (const l of TLAB) {
      if (show.has(l)) {
        if (!l.mk) l.mk = new maplibregl.Marker({ element: h('div', { class: 'tlabel' }), opacityWhenCovered: TSHARE ? '1' : '0', offset: TSHARE ? [0, -9] : [0, 0] }).setLngLat([l.ll.lng, l.ll.lat]);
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
    const r = sv('rect', { ...boxOf(l), fill: 'transparent', 'pointer-events': 'all' }, sv('title', {}, `${l.text} · ${l.kind} · ${stat}${st && STAT_DEF[st.status] ? ` (${STAT_DEF[st.status]})` : ''}${st && st.note ? ` · ${st.note}` : ''}`));
    if (st && st.note) {                                 // a native <title> never shows on touch: a name with a note also opens our own box
      const html = `<b>${esc(l.text)}</b> · ${stat}${tdefHtml(st)}${tnoteHtml(st)}`;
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
  const sel = h('select', { id: 't-resort', 'aria-label': 'Resort' }, ...Object.keys(STATE_NAME).filter((st) => TLIST.resorts.some((r) => r.state === st))
    .map((st) => h('optgroup', { label: STATE_NAME[st] }, ...TLIST.resorts.filter((r) => r.state === st).map((r) => h('option', { value: r.id }, r.name)))));
  sel.value = TID; sel.onchange = () => tload(sel.value);
  const mode = (m, text) => h('button', { type: 'button', class: 'btn' + (TMODE === m ? ' on' : ''), 'aria-pressed': String(TMODE === m), onclick: () => TMODE !== m && tload(TID, m) }, text);
  // The header is all that shows while the panel is folded (the default on a phone, where the open panel hid most of the map):
  // the resort and one line of counts. The body is everything else.
  const lo = tlo();
  // " · 1 lift expected · 2 trails on hold": only what there is, so the line stays short
  const waiting = [['scheduled', 'expected'], ['hold', 'on hold']].flatMap(([k, word]) => ['lift', 'trail']
    .filter((kind) => c[kind][k] && !(lo && kind === 'trail')).map((kind) => ` · ${c[kind][k]} ${kind}${c[kind][k] === 1 ? '' : 's'} ${word}`)).join('');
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
      ? h('div', { class: 'small', role: 'status' }, `${lo ? '' : `${c.trail.open} of ${c.trail.total} trails open · `}${c.lift.open} of ${c.lift.total} lifts open${waiting} · ${statusAge(V)}`)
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
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${SCHED}` }), ` ${STAT_TEXT.scheduled}: ${STAT_DEF.scheduled}`),
      h('span', {}, h('i', { class: 'sw dashed', style: `border-color:${WAIT}` }), ` ${STAT_TEXT.hold}: ${STAT_DEF.hold}`),
      h('span', {}, h('i', { class: 'sw', style: `background:${LIFT}` }), pub ? ' open lift' : ' lift (open solid, closed dashed)'),
      lo ? null : h('span', {}, h('b', { class: 'tbang' }, '!'), pub ? ' a note from the resort: hover or tap the name' : ' a note from the resort: hover the line')),
    un.length ? h('details', { class: 'small' }, h('summary', {}, `${un.length} on the resort's list but not ${pub ? 'found on the map image' : 'matched to the map'}`), h('div', {}, un.join(', '))) : null,
    pub
      ? h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. ', h('a', { href: TPUB.lab.map.page, target: '_blank', rel: 'noopener' }, TPUB.lab.map.credit), ' (official PDF on their site); names located on it by this site.')
      : h('div', { class: 'small attrib' }, 'Status from the resort\'s own report and may lag. ' + (T3ON ? 'Imagery: USGS The National Map (USDA NAIP and others); snow is shown by elevation, not observed.' : 'Relief: Tiles © Esri (Esri, USGS, NGA, NASA and others).') + ' Trails © OpenStreetMap contributors (ODbL).', T3ON ? ' Elevation: Terrain Tiles on AWS Open Data (USGS 3DEP and others). 3D: MapLibre.' : ''));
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
let T3 = null, T3ON = false, T3LIB = null, T3MOVE = 0, TISL = null, TI = null, TI_REG = false, T3HOME = null;   // T3HOME: where the Recenter button goes back to
/* How loud the aerial photo is. saturation -1..1 (below 0 greys it), contrast -1..1, lift 0..1 raises the darkest tone so forest is a soft green-grey, not near black. Tune by eye. */
const T3_IMG = { saturation: -0.15, contrast: -0.08, lift: 0.14 };
/* The snow swath under an open run: the run's cleared ground is green grass on the summer photo, so an open run gets a white band `m` metres wide (real ground metres, so it follows
   the zoom) under its line. Closed runs keep the photo. Lifts get none. */
const T3_SWATH = { m: 50, minPx: 9, color: '#f7f9fb', opacity: 0.88 };   // a run's cleared width in metres, and the least it may be drawn (zoomed out it would vanish behind the line)
const t3Swath = (lat, m = T3_SWATH.m) => { const px = (z) => (m * 2 ** z) / (78271.517 * Math.cos(lat * RAD)); return ['interpolate', ['exponential', 2], ['zoom'], ...[11, 13, 15, 18].flatMap((z) => [z, Math.max(px(z), T3_SWATH.minPx)])]; };   // the floor is baked into the stops: MapLibre allows no max() around a zoom expression
const T3PITCH = 60, T3EXAG = 1.5, TSNOW = '#fbfbf9';
/* The island: the 3D map is one free-standing block of mountain on a flat white plane. The ski area (a rectangle round the runs) keeps its
   real heights; its sides drop sheer to the hill's base level, and the ground is flat from there. The elevation tiles are reshaped in the browser
   (`islanddem://`, for the mesh and for the hillshade, so the shading follows the new shape), and the Esri relief is faded out with
   the same distance field (`islandimagery://`), so no tile far from the runs is drawn or even requested. There is no setting: every
   3D view is the island. The maths between the markers is pure (no page, no network): tests/test_terrain_island.py runs it in Node. */
// ---- island maths (pure) ----
const TI_MARGIN = 160, TI_WALL = 30;                     // metres: the block reaches this far past the runs; its side falls from full height to the plain over this width
/* The terrain mesh is a grid (117 m a cell on the zoom-11 tiles a clip uses, 58 m on zoom 12), so its wall is one whole cell wide however steep the data is,
   and every colour layer draped on it is stretched down it: that is the streaks. Both layers therefore treat a band round the wall, TI_IN metres
   in and TI_OUT metres out, as the wall: the drape is one flat grey there and the hillshade is computed from flat ground. */
let TI_IN = 140, TI_OUT = 150;                          // a clip draws a finer mesh and narrows both (tload3d)
/* Ground that is not the resort is flat too: past TI_KEEP metres from the nearest run or lift the heights ease down to the base level over TI_FADE metres
   (a ridge on the far side of a highway is in the rectangle but not on the hill), and the ramp is drawn as a flat grey face, like the wall. */
const TI_KEEP = 250, TI_FADE = 90, TI_CLOSE = 300;        // TI_CLOSE: gaps and bays in the resort narrower than twice this are filled (tiLineDist)
const tiSmooth = (t) => { t = Math.min(1, Math.max(0, t)); return t * t * (3 - 2 * t); };
const tiNear = (dh) => 1 - tiSmooth((dh - TI_KEEP) / TI_FADE);   // dh = metres from the nearest run or lift: 1 on the resort, 0 well off it
const tiW = (d) => 1 - tiSmooth(d / TI_WALL);            // d = metres outside the block: 1 on it, 0 on the plain, a near-vertical wall between
const tiDecode = (r, g, b) => (r * 65536 + g * 256 + b) / 256 - 32768;          // Terrain Tiles' "terrarium" encoding
function tiEncode(h, out, i) {
  const q = Math.min(16777215, Math.max(0, Math.round((h + 32768) * 256)));
  out[i] = (q >>> 16) & 255; out[i + 1] = (q >>> 8) & 255; out[i + 2] = q & 255; out[i + 3] = 255;
}
function tiPercentile(a, p) {
  if (!a.length) return 0;
  const s = Float32Array.from(a).sort();
  return s[Math.min(s.length - 1, Math.max(0, Math.floor(s.length * p)))];
}
function tiLineDist(lines, rect, k) {                     // metres to the resort (its runs and lifts and the ground they enclose) on a 30 m grid over the block (chamfer distance transforms); [lon, lat] -> metres
  const CELL = 30, PAD = Math.ceil((TI_KEEP + TI_CLOSE) / CELL) + 2, mx = 111320 * k, my = 110574;       // PAD cells of grid all round the block, so the closing below has real ground beyond the edge to erode from
  const nx = Math.ceil(((rect[2] - rect[0]) * mx) / CELL) + 1 + 2 * PAD, ny = Math.ceil(((rect[3] - rect[1]) * my) / CELL) + 1 + 2 * PAD, g = new Float32Array(nx * ny).fill(1e9);
  const put = (x, y) => { const i = Math.round(x / CELL) + PAD, j = Math.round(y / CELL) + PAD; if (i >= 0 && i < nx && j >= 0 && j < ny) g[j * nx + i] = 0; };
  for (const ln of lines) for (let p = 0; p < ln.length; p++) {
    const x = (ln[p][0] - rect[0]) * mx, y = (ln[p][1] - rect[1]) * my;
    put(x, y);
    if (p) { const px = (ln[p - 1][0] - rect[0]) * mx, py = (ln[p - 1][1] - rect[1]) * my, n = Math.ceil(Math.hypot(x - px, y - py) / (CELL / 2)); for (let t = 1; t < n; t++) put(px + ((x - px) * t) / n, py + ((y - py) * t) / n); }
  }
  const D = Math.SQRT2, at = (a, i, j) => (i < 0 || i >= nx || j < 0 || j >= ny ? 1e9 : a[j * nx + i]);
  const chamfer = (a) => {                               // distance in cells to the nearest 0, in place
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) a[j * nx + i] = Math.min(a[j * nx + i], at(a, i - 1, j) + 1, at(a, i, j - 1) + 1, at(a, i - 1, j - 1) + D, at(a, i + 1, j - 1) + D);
    for (let j = ny - 1; j >= 0; j--) for (let i = nx - 1; i >= 0; i--) a[j * nx + i] = Math.min(a[j * nx + i], at(a, i + 1, j) + 1, at(a, i, j + 1) + 1, at(a, i + 1, j + 1) + D, at(a, i - 1, j + 1) + D);
  };
  chamfer(g);                                            // cells to the nearest run or lift
  /* The resort is the ground within TI_KEEP of a run or lift plus the ground that mask walls in: first close gaps and bays narrower than 2 * TI_CLOSE (dilate by R, erode by R:
     on this thick mask, not on the thin lines, where a closing cannot bridge a gap), then fill every hole walled in on all sides, whatever its size. Only ground outside
     that is flattened, so no hole opens in the middle of the mountain. A bay open to the block's edge is outside and stays flat. */
  const KC = TI_KEEP / CELL, R = TI_CLOSE / CELL, line = Float32Array.from(g), inside = new Uint8Array(nx * ny), reach = new Float32Array(nx * ny), away = new Float32Array(nx * ny);
  for (let n = 0; n < nx * ny; n++) reach[n] = line[n] <= KC ? 0 : 1e9;
  chamfer(reach);                                        // cells to the nearest ground within TI_KEEP
  for (let n = 0; n < nx * ny; n++) away[n] = reach[n] <= R ? 1e9 : 0;            // 0 = outside the dilated mask
  chamfer(away);
  for (let n = 0; n < nx * ny; n++) inside[n] = line[n] <= KC || (reach[n] <= R && away[n] > R) ? 1 : 0;
  const seen = new Uint8Array(nx * ny), stack = [], push = (i, j) => { const n = j * nx + i; if (!inside[n] && !seen[n]) { seen[n] = 1; stack.push(n); } };
  for (let i = 0; i < nx; i++) { push(i, 0); push(i, ny - 1); }
  for (let j = 0; j < ny; j++) { push(0, j); push(nx - 1, j); }
  while (stack.length) {                                 // everything reachable from the edge without crossing the resort is outside
    const n = stack.pop(), i = n % nx, j = (n - i) / nx;
    if (i > 0) push(i - 1, j);
    if (i < nx - 1) push(i + 1, j);
    if (j > 0) push(i, j - 1);
    if (j < ny - 1) push(i, j + 1);
  }
  for (let n = 0; n < nx * ny; n++) if (!seen[n]) inside[n] = 1;                  // walled-in holes join the resort
  for (let n = 0; n < nx * ny; n++) g[n] = inside[n] ? 0 : 1e9;
  chamfer(g);                                            // cells to the filled resort
  for (let n = 0; n < nx * ny; n++) g[n] = inside[n] ? Math.min(line[n], KC) : KC + g[n];   // on it: the true distance to a line, at most TI_KEEP; off it: TI_KEEP plus the distance to its edge
  return (lon, lat) => {                                 // bilinear between cells; off the grid, the nearest edge cell
    const fx = Math.min(nx - 1, Math.max(0, ((lon - rect[0]) * mx) / CELL + PAD)), fy = Math.min(ny - 1, Math.max(0, ((lat - rect[1]) * my) / CELL + PAD));
    const i = Math.min(nx - 2, Math.floor(fx)), j = Math.min(ny - 2, Math.floor(fy)), u = fx - i, v = fy - j;
    if (nx < 2 || ny < 2) return g[0] * CELL;
    return CELL * ((g[j * nx + i] * (1 - u) + g[j * nx + i + 1] * u) * (1 - v) + (g[(j + 1) * nx + i] * (1 - u) + g[(j + 1) * nx + i + 1] * u) * v);
  };
}
function tiCore(features, cellM = 400) {                // the main body of the resort: features joined to each other through neighbouring 400 m cells; the largest group (outlying runs are left out of a clip's block)
  const pts = features.map((f) => (f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates)), k = Math.cos((pts[0]?.[0]?.[1] || 0) * RAD);
  const cell = (c) => [Math.floor((c[0] * 111320 * k) / cellM), Math.floor((c[1] * 110574) / cellM)], parent = features.map((_, i) => i);
  const find = (i) => { while (parent[i] !== i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; };
  const at = new Map();
  pts.forEach((line, i) => { for (const c of line) { const [x, y] = cell(c), key = `${x},${y}`; if (!at.has(key)) at.set(key, new Set()); at.get(key).add(i); } });
  for (const [key, set] of at) {
    const [x, y] = key.split(',').map(Number);
    for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (const j of at.get(`${x + dx},${y + dy}`) || []) for (const i of set) parent[find(i)] = find(j);
  }
  const size = new Map();
  features.forEach((_, i) => size.set(find(i), (size.get(find(i)) || 0) + 1));
  let best = -1, top = 0;
  for (const [r, n] of size) if (n > top) { best = r; top = n; }
  return features.filter((_, i) => find(i) === best);
}
function tiBlock(lines) {                                // the block: the runs' bounding rectangle plus a margin
  let w = 180, e = -180, s = 90, n = -90, any = false;
  for (const ln of lines) for (const [x, y] of ln) { any = true; w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  if (!any) return null;
  const k = Math.cos(((s + n) / 2) * RAD), mx = TI_MARGIN / (111320 * k), my = TI_MARGIN / 110574;
  const rect = [w - mx, s - my, e + mx, n + my];
  const at = (lon, lat) => Math.hypot(Math.max(rect[0] - lon, 0, lon - rect[2]) * 111320 * k, Math.max(rect[1] - lat, 0, lat - rect[3]) * 110574);   // metres outside the rectangle, 0 inside
    const sd = (lon, lat) => {                             // signed metres from the rectangle's edge: negative inside, positive outside
    const dx = Math.max(rect[0] - lon, lon - rect[2]) * 111320 * k, dy = Math.max(rect[1] - lat, lat - rect[3]) * 110574;
    return dx <= 0 && dy <= 0 ? Math.max(dx, dy) : Math.hypot(Math.max(dx, 0), Math.max(dy, 0));
  };
  const dh = tiLineDist(lines, rect, k);                 // metres from the nearest run or lift
  const ox = TI_OUT / (111320 * k), oy = TI_OUT / 110574;
  return { at, sd, dh, rect, k, bbox: [rect[0] - ox, rect[1] - oy, rect[2] + ox, rect[3] + oy] };   // the tiles that can hold any block, wall or grey band
}
function tiTile(z, x, y) {                               // longitude of each pixel column and latitude of each pixel row of a web-mercator tile
  const n = 2 ** z, lon = new Float64Array(256), lat = new Float64Array(256);
  for (let p = 0; p < 256; p++) {
    lon[p] = ((x + (p + 0.5) / 256) / n) * 360 - 180;
    lat[p] = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + (p + 0.5) / 256)) / n))) * 180) / Math.PI;
  }
  const edge = (a) => [Math.min(a[0], a[255]), Math.max(a[0], a[255])];
  return { lon, lat, lonR: edge(lon), latR: edge(lat) };
}
function tiOutside(f, t) {                               // the tile lies wholly off the island's grid
  return t.lonR[1] < f.bbox[0] || t.lonR[0] > f.bbox[2] || t.latR[1] < f.bbox[1] || t.latR[0] > f.bbox[3];
}
function tiSdTile(f, t) {                               // signed metres from the block's edge at every pixel of a tile
  const s = new Float32Array(65536);
  for (let r = 0; r < 256; r++) for (let c = 0; c < 256; c++) s[r * 256 + c] = f.sd(t.lon[c], t.lat[r]);
  return s;
}
function tiLineTile(f, t) {                              // metres from the nearest run or lift at every pixel of a tile
  const s = new Float32Array(65536);
  for (let r = 0; r < 256; r++) for (let c = 0; c < 256; c++) s[r * 256 + c] = f.dh(t.lon[c], t.lat[r]);
  return s;
}
function tiWeights(f, t, sd, dh) {                       // 1 on the ski area, 0 on the plain (and on ground that is not the resort), per pixel
  const w = new Float32Array(65536), s = sd || tiSdTile(f, t), d = dh || tiLineTile(f, t);
  for (let i = 0; i < 65536; i++) w[i] = tiW(Math.max(s[i], 0)) * tiNear(d[i]);
  return w;
}
function tiBlend(h, w, base) {                           // the island: real height where w is 1, the base level where it is 0
  const o = new Float32Array(65536);
  for (let i = 0; i < 65536; i++) o[i] = base + (h[i] - base) * w[i];
  return o;
}
function tiUpsample(parent, k, cx, cy) {                 // heights of the child tile (cx, cy) of a parent split 2^k ways, bilinear on floats (never on the encoded bytes)
  const s = 2 ** k, o = new Float32Array(65536);
  for (let r = 0; r < 256; r++) {
    const fy = Math.min(255, Math.max(0, ((cy * 256 + r + 0.5) / s) - 0.5)), j = Math.min(254, Math.floor(fy)), v = fy - j;
    for (let c = 0; c < 256; c++) {
      const fx = Math.min(255, Math.max(0, ((cx * 256 + c + 0.5) / s) - 0.5)), i = Math.min(254, Math.floor(fx)), u = fx - i, q = j * 256 + i;
      o[r * 256 + c] = (parent[q] * (1 - u) + parent[q + 1] * u) * (1 - v) + (parent[q + 256] * (1 - u) + parent[q + 257] * u) * v;
    }
  }
  return o;
}
/* Snow on the aerial photo. The photo is summer, so snow is painted on by elevation: none below the snowline, full above it, and none on faces too steep to hold it
   (they stay bare rock). It is illustrative, not observed: the page's credit says so. The snowline is a rough winter line from latitude (higher in the south). */
const TI_SNOWLINE_39 = 3300, TI_SNOWLINE_SLOPE = 70;     // metres at 39 N, and how far it falls per degree north
const TI_SNOW_BAND = 150;                                // metres either side of the snowline over which snow fades in
const TI_SNOW_FLAT_DEG = 32, TI_SNOW_ROCK_DEG = 48;      // snow holds fully below the first slope and not at all above the second
const TI_SNOW_MAX = 0.9, TI_SNOW_RGB = [242, 245, 248];  // how much of a pixel snow can cover (the photo's texture still shows through), and its cool white
// A resort's settings may name its own (`snowline_m`): New England's summits are far below the western rule.
const tiSnowline = (lat, own) => (own != null ? own : Math.min(3600, Math.max(2600, TI_SNOWLINE_39 - TI_SNOWLINE_SLOPE * (lat - 39))));
function tiSlopeDeg(h, mPerPx) {                         // slope in degrees at every pixel of a 256 x 256 heights tile (central differences, edges clamped)
  const o = new Float32Array(65536);
  for (let r = 0; r < 256; r++) {
    const r0 = Math.max(0, r - 1) * 256, r1 = Math.min(255, r + 1) * 256, dr = Math.min(255, r + 1) - Math.max(0, r - 1);
    for (let c = 0; c < 256; c++) {
      const c0 = Math.max(0, c - 1), c1 = Math.min(255, c + 1), dc = c1 - c0, i = r * 256 + c;
      const gx = (h[r * 256 + c1] - h[r * 256 + c0]) / (dc * mPerPx), gy = (h[r1 + c] - h[r0 + c]) / (dr * mPerPx);
      o[i] = (Math.atan(Math.hypot(gx, gy)) * 180) / Math.PI;
    }
  }
  return o;
}
function tiHill(h, mPerPx, ex = T3EXAG, az = 315, alt = 45) {   // hillshade 0..1 at every pixel of a heights tile (flat ground = sin(alt)), light from the north-west; central differences, edges clamped
  const o = new Float32Array(65536), A = (az * Math.PI) / 180, B = (alt * Math.PI) / 180, lx = Math.sin(A) * Math.cos(B), ly = Math.cos(A) * Math.cos(B), lz = Math.sin(B);
  for (let r = 0; r < 256; r++) {
    const r0 = Math.max(0, r - 1), r1 = Math.min(255, r + 1);
    for (let c = 0; c < 256; c++) {
      const c0 = Math.max(0, c - 1), c1 = Math.min(255, c + 1);
      const gx = ((h[r * 256 + c1] - h[r * 256 + c0]) / ((c1 - c0) * mPerPx)) * ex, gn = ((h[r0 * 256 + c] - h[r1 * 256 + c]) / ((r1 - r0) * mPerPx)) * ex;   // east and north slopes (rows run south)
      o[r * 256 + c] = Math.max(0, (-gx * lx - gn * ly + lz) / Math.hypot(gx, gn, 1));
    }
  }
  return o;
}
function tiSnowAlpha(height, slopeDeg, lat, own) {       // 0 (bare photo) to TI_SNOW_MAX (snow) for one pixel
  const up = tiSmooth((height - (tiSnowline(lat, own) - TI_SNOW_BAND)) / (2 * TI_SNOW_BAND));
  const holds = 1 - tiSmooth((slopeDeg - TI_SNOW_FLAT_DEG) / (TI_SNOW_ROCK_DEG - TI_SNOW_FLAT_DEG));
  return TI_SNOW_MAX * up * holds;
}
function tiMix(px, o, alpha) {                           // blend pixel o of an RGBA array toward snow white by alpha
  for (let k = 0; k < 3; k++) px[o + k] = Math.round(px[o + k] + (TI_SNOW_RGB[k] - px[o + k]) * alpha);
}
// ---- end island maths ----
function tisland(geo) {
  const lines = geo.features.map((f) => (f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates)).filter((l) => l.length);
  const field = tiBlock(lines), pts = lines.flat();
  if (!field) return null;
  const lons = pts.map((c) => c[0]), lats = pts.map((c) => c[1]);
  const cx = (Math.min(...lons) + Math.max(...lons)) / 2, cy = (Math.min(...lats) + Math.max(...lats)) / 2, k = Math.cos(cy * RAD);
  const dist = pts.map(([x, y]) => Math.hypot((x - cx) * 111320 * k, (y - cy) * 110574)).sort((a, b) => a - b);
  const RB = Math.hypot((field.rect[2] - field.rect[0]) * 111320 * k, (field.rect[3] - field.rect[1]) * 110574) / 2;   // block corner to centre, metres
  return { cx, cy, k, R: dist[Math.floor(dist.length * 0.97)] || 3000, RB, field, bbox: field.bbox };
}
function tislandLimits(i, px) {                          // [maxBounds, minZoom]: a fence of white plane round the block. It must stay wider than the screen at the
  const big = Math.max((i.bbox[2] - i.bbox[0]) * 111320 * i.k, (i.bbox[3] - i.bbox[1]) * 110574), pad = 3 * big;   // furthest zoom-out, or MapLibre pins that axis
  const dx = pad / (111320 * i.k), dy = pad / 110574, fence = big + 2 * pad;
  const z = Math.log2((px * 1.5 * 78271.517 * i.k) / (fence * 0.75));                                            // a turned, tilted view is wider than the screen: 1.5 x
  return [[[i.bbox[0] - dx, i.bbox[1] - dy], [i.bbox[2] + dx, i.bbox[3] + dy]], Math.min(14, Math.max(9, z))];
}
// tile plumbing: decode, reshape, encode, with small caches so the mesh and the hillshade do not both do the work
const tiCap = (m, max) => { while (m.size > max) m.delete(m.keys().next().value); };
async function tiBitmapPixels(buf) {
  const bmp = await createImageBitmap(new Blob([buf]), { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
  const cv = document.createElement('canvas'); cv.width = 256; cv.height = 256;
  const cx = cv.getContext('2d', { willReadFrequently: true }); cx.drawImage(bmp, 0, 0, 256, 256); bmp.close();
  return cx.getImageData(0, 0, 256, 256);
}
async function tiPng(rgba) {
  const cv = document.createElement('canvas'); cv.width = 256; cv.height = 256;
  const cx = cv.getContext('2d'); cx.putImageData(new ImageData(rgba, 256, 256), 0, 0);
  return (await new Promise((ok) => cv.toBlob(ok, 'image/png'))).arrayBuffer();
}
let TSHERR = 0;                                          // tile failures seen (a clip reports them: a frame drawn after one is suspect)
async function tiGet(url, tries = 5) {                   // a tile file. Only a 404 is an answer ("nothing here"); a busy server or a dropped connection is retried, never mistaken for a missing tile
  for (let i = 0; ; i++) {
    try { const r = await fetch(url); if (r.ok || r.status === 404) return r; if (i >= tries - 1) throw new Error(`tile ${r.status}`); }
    catch (err) { if (i >= tries - 1) { TSHERR++; throw err; } }
    await sleep(150 * 2 ** i);
  }
}
function tiHeights(z, x, y) {                            // real heights of a tile: its own file, or (a 404 outside the rings) its nearest parent's, upsampled
  const key = `${z}/${x}/${y}`;
  if (!TI.raw.has(key)) {
    TI.raw.set(key, (async () => {
      const r = await tiGet(`/static/data/terrain/dem/${TI.id}/${key}.png`);
      if (r.ok) {
        const px = (await tiBitmapPixels(await r.arrayBuffer())).data, h = new Float32Array(65536);
        for (let i = 0; i < 65536; i++) h[i] = tiDecode(px[i * 4], px[i * 4 + 1], px[i * 4 + 2]);
        return h;
      }
      if (z <= TI.minzoom) return null;
      const p = await tiHeights(z - 1, x >> 1, y >> 1);
      return p ? tiUpsample(p, 1, x & 1, y & 1) : null;
    })().catch((err) => { TI.raw.delete(key); throw err; }));   // a failure is not kept: the next ask tries again
    tiCap(TI.raw, 64);
  }
  return TI.raw.get(key);
}
async function tiHeightsAt(z, x, y) {                   // heights for any zoom: above the elevation tiles' maxzoom, the ancestor's, upsampled (never asks for a file that does not exist)
  if (z <= TI.maxzoom) return tiHeights(z, x, y);
  const k = z - TI.maxzoom, p = await tiHeights(TI.maxzoom, x >> k, y >> k);
  return p ? tiUpsample(p, k, x & (2 ** k - 1), y & (2 ** k - 1)) : null;
}
function tiFlat(base) { const px = new Uint8ClampedArray(65536 * 4); for (let i = 0; i < 65536; i++) tiEncode(base, px, i * 4); return px; }
async function tiDemTile(z, x, y) {
  const f = TI.field, t = tiTile(z, x, y);
  if (tiOutside(f, t)) return TI.flatPng || (TI.flatPng = tiPng(tiFlat(TI.base)));
  const h = await tiHeights(z, x, y);
  if (!h) return TI.flatPng || (TI.flatPng = tiPng(tiFlat(TI.base)));
  const o = tiBlend(h, tiWeights(f, t), TI.base), px = new Uint8ClampedArray(65536 * 4);
  for (let i = 0; i < 65536; i++) tiEncode(o[i], px, i * 4);
  return tiPng(px);
}
async function tiShadeTile(z, x, y) {                    // the hillshade's heights: the block's own, but flat from TI_IN metres inside its edge outwards, so its wall shades as plain ground
  const f = TI.field, t = tiTile(z, x, y);
  if (tiOutside(f, t)) return TI.flatPng || (TI.flatPng = tiPng(tiFlat(TI.base)));
  const h = await tiHeights(z, x, y);
  if (!h) return TI.flatPng || (TI.flatPng = tiPng(tiFlat(TI.base)));
  const sd = tiSdTile(f, t), dh = tiLineTile(f, t), o = new Float32Array(65536), px = new Uint8ClampedArray(65536 * 4);
  for (let i = 0; i < 65536; i++) o[i] = sd[i] > -TI_IN || tiNear(dh[i]) < 0.999 ? TI.base : h[i];
  for (let i = 0; i < 65536; i++) tiEncode(o[i], px, i * 4);
  return tiPng(px);
}
async function tiImageryTile(z, x, y) {
  const f = TI.field, t = tiTile(z, x, y), clear = () => TI.clearPng || (TI.clearPng = tiPng(new Uint8ClampedArray(65536 * 4)));
  if (tiOutside(f, t)) return clear();
  const sd = tiSdTile(f, t), dh = tiLineTile(f, t);
  let lo = Infinity, far = Infinity;
  for (let i = 0; i < 65536; i++) { lo = Math.min(lo, sd[i]); far = Math.min(far, dh[i]); }
  if (lo >= TI_OUT || far >= TI_KEEP + TI_FADE) return clear();   // wholly on the plain, or wholly off the resort
  const r = await tiGet(IMAGERY.replace('{z}', z).replace('{y}', y).replace('{x}', x));
  if (!r.ok) return clear();                             // a 404 only: the service has no photo here
  const px = (await tiBitmapPixels(await r.arrayBuffer())).data;
  const h = await tiHeightsAt(z, x, y);                  // no heights: the photo as it is, without snow
  if (h) {                                               // snow by elevation, bare rock on steep faces (decided on the real heights, before the wall is reshaped)
    const slope = tiSlopeDeg(h, (156543.03392 * Math.cos(t.lat[128] * RAD)) / 2 ** z), lat = t.lat[128];
    for (let i = 0; i < 65536; i++) tiMix(px, i * 4, tiSnowAlpha(h[i], slope[i], lat, TI.snowline));
    if (TSHARE) {                                        // a clip bakes the shading into the photo from the real heights: a hillshade layer shades the step down to the plain, and that is painted down the wall as streaks
      const hill = tiHill(h, (156543.03392 * Math.cos(lat * RAD)) / 2 ** z), flat = Math.sin((45 * Math.PI) / 180);
      for (let i = 0; i < 65536; i++) {
        const d = hill[i] - flat, o = i * 4, t = d < 0 ? Math.min(1, -d / flat) * 0.6 : Math.min(1, d / (1 - flat)) * 0.3, to = d < 0 ? [56, 72, 90] : [255, 255, 255];
        px[o] += (to[0] - px[o]) * t; px[o + 1] += (to[1] - px[o + 1]) * t; px[o + 2] += (to[2] - px[o + 2]) * t;
      }
    }
  }
  for (let i = 0; i < 65536; i++) {                      // photo on the block, one flat grey across the whole band the wall can be stretched over, nothing on the plain
    const o = i * 4, a = tiNear(dh[i]), keep = a > 0.02 ? 255 : 0;   // the ramp down off the resort is a flat grey face, like the wall (a photo stretched down it is streaks), and nothing on the plain below
    if (sd[i] <= -TI_IN) {
      if (a < 0.999) { px[o] = 207; px[o + 1] = 207; px[o + 2] = 202; px[o + 3] = keep; }   // the whole ramp is one flat grey, like the wall: any photo on it is stretched into streaks
      continue;
    }
    if (sd[i] < TI_OUT) { px[o] = 207; px[o + 1] = 207; px[o + 2] = 202; px[o + 3] = keep; } else px[o + 3] = 0;
  }
  return tiPng(px);
}
function tiServe(fn, raw) {                              // one cached answer per tile; a failed reshape serves the plain tile, never nothing
  return async (params) => {
    const m = /(\d+)\/(\d+)\/(\d+)$/.exec(params.url);
    const key = `${raw}/${m[1]}/${m[2]}/${m[3]}`;
    if (!TI.out.has(key)) { TI.out.set(key, fn(+m[1], +m[2], +m[3])); tiCap(TI.out, 100); }
    try { return { data: (await TI.out.get(key)).slice(0) }; } catch (err) { TI.out.delete(key); throw err; }   // a copy each time: MapLibre hands the bytes to a worker, which empties the original
  };
}
async function tiBase() {                                // the hill's base: the 5th percentile of the real heights on the ski area (z11 tiles)
  const f = TI.field, z = 11, n = 2 ** z, mer = (lat) => ((1 - Math.log(Math.tan((lat * RAD)) + 1 / Math.cos(lat * RAD)) / Math.PI) / 2) * n;
  const x0 = Math.floor(((f.bbox[0] + 180) / 360) * n), x1 = Math.floor(((f.bbox[2] + 180) / 360) * n), y0 = Math.floor(mer(f.bbox[3])), y1 = Math.floor(mer(f.bbox[1]));
  const on = [], all = [];
  for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
    const h = await tiHeights(z, x, y);
    if (!h) continue;
    const w = tiWeights(f, tiTile(z, x, y));
    for (let i = 0; i < 65536; i += 3) { all.push(h[i]); if (w[i] > 0.999) on.push(h[i]); }
  }
  return tiPercentile(on.length ? on : all, 0.05);
}
function tislandStart(id, geo, dem) {                    // state for the resort about to be drawn; protocols are registered once per page
  TISL = tisland(geo);
  const own = (((TLIST && TLIST.resorts) || []).find((r) => r.id === id) || {}).snowline_m;
  TI = TISL ? { id, field: TISL.field, snowline: own, minzoom: dem.minzoom, maxzoom: dem.maxzoom, base: 0, raw: new Map(), out: new Map(), flatPng: null, clearPng: null } : null;
  if (TI && !TI_REG) {
    TI_REG = true;
    maplibregl.addProtocol('islanddem', (p) => tiServe((z, x, y) => tiDemTile(z, x, y), 'd')(p));
    maplibregl.addProtocol('islandimagery', (p) => tiServe((z, x, y) => tiImageryTile(z, x, y), 'r')(p));
    maplibregl.addProtocol('islandshade', (p) => tiServe((z, x, y) => tiShadeTile(z, x, y), 's')(p));
  }
}
const IMAGERY = 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}';   // USGS The National Map: aerial photos (USDA NAIP and others), public domain, US only, CORS open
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

const T3CASED_W = { 'lift-open': 3.5, wait: 3, sched: 3.5, 'lift-wait': 3, 'lift-sched': 3.5 };   // widths of the lines that get a casing (open runs vary with the difficulty, see above)
const T3CASED = ['open', 'lift-open', 'wait', 'sched', 'lift-wait', 'lift-sched'];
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
    features.push({ type: 'Feature', geometry: f.geometry, properties: { cls: tcls(p, st), color: DIFF_COLOR[d], bold: tbold(p.kind === 'lift' ? LIFT : DIFF_COLOR[d]), dbl: d === 'dbl' ? 1 : 0, html: thtml(p, st), fresh, dim: TSHARE && !fresh ? 1 : 0 } });
  }
  T3.getSource('trails').setData({ type: 'FeatureCollection', features });
  tlabelsLayout();
}

function t3ui() {                                        // compass and 2D/3D button follow the camera
  const n = $('.tctl .tnorth'), b = $('.tctl .ttilt');
  if (n) n.style.transform = `rotate(${-T3.getBearing()}deg)`;
  if (b) { const tilted = T3.getPitch() > 1, t = tilted ? 'Look straight down' : 'Tilt the map'; b.textContent = tilted ? '2D' : '3D'; b.title = t; b.setAttribute('aria-label', t); }
}

/* A run the resort says is open only part of the way ("Upper Too Much is open to the traverse to Oh No Bowl"): the server names the vertex
   where the open part ends (`split.at`: a vertex index plus a fraction of the next segment, see terrain.stop_vertex) and the status of each side of it
   (`split.status`, in the line's own order). Cut the line there: pieces are id*10+1 and id*10+2. The closed one carries `restOf`, so a name
   is printed once, on the open part. Counts and the list come from the feed, not from the pieces. */
function tsplit(geo, view) {
  const cut = new Map(view.features.filter((f) => f.split).map((f) => [f.id, f]));
  if (!cut.size) return [geo, view];
  const features = [], vf = [];
  for (const f of geo.features) {
    const c = cut.get(f.properties.id), n = c && f.geometry.type === 'LineString' ? f.geometry.coordinates.length : 0;
    if (!c || c.split.at <= 0 || c.split.at >= n - 1) { features.push(f); continue; }
    const id = f.properties.id, at = c.split.at, xy = f.geometry.coordinates;
    const i = Math.floor(at), t = at - i, cutAt = t ? [xy[i][0] + t * (xy[i + 1][0] - xy[i][0]), xy[i][1] + t * (xy[i + 1][1] - xy[i][1])] : xy[i];
    const rest = c.split.status.map((s) => (s === 'closed' ? id : undefined));
    features.push({ ...f, properties: { ...f.properties, id: id * 10 + 1, restOf: rest[0] }, geometry: { ...f.geometry, coordinates: [...xy.slice(0, i), ...(t ? [xy[i]] : []), cutAt] } },
                  { ...f, properties: { ...f.properties, id: id * 10 + 2, restOf: rest[1] }, geometry: { ...f.geometry, coordinates: [cutAt, ...xy.slice(i + 1)] } });
  }
  const done = new Set(geo.features.filter((f) => cut.has(f.properties.id) && f.geometry.type === 'LineString').map((f) => f.properties.id));
  for (const f of view.features) {
    if (f.split && done.has(f.id)) vf.push({ ...f, id: f.id * 10 + 1, status: f.split.status[0] }, { ...f, id: f.id * 10 + 2, status: f.split.status[1] });
    else vf.push(f);
  }
  return [{ ...geo, features }, { ...view, features: vf }];
}

async function tload3d() {
  T3ON = true;
  const [geo0, view0, dem, , chg] = await Promise.all([
    fetch(`/static/data/terrain/${TID}.geojson`).then((r) => r.json()),
    api(`/api/terrain/${TID}`),
    fetch(`/static/data/terrain/dem/${TID}/meta.json`).then((r) => { if (!r.ok) throw new Error('no elevation tiles for this resort'); return r.json(); }),
    tmaplibre(),
    TSHARE ? api(`/api/terrain/${TID}/changes`) : null,
  ]);
  const [geoS, view] = TSHARE ? [geo0, view0] : tsplit(geo0, view0);          // a clip lights what opened by whole-run ids from /changes, so it keeps whole runs
  const geo = TSHARE ? { ...geo0, features: tiCore(geo0.features) } : geoS;   // a clip shows the main body of the resort, centred: a few runs far out on their own would stretch the block
  TGEO = geo; TVIEW = view;
  if (TSHARE) tshareWindows(chg);
  try { TNAMES = localStorage.getItem('snow.terrain.names') !== '0'; } catch { /* private mode */ }
  if (TSHARE) TI_OUT = TI_WALL + 10;                    // a clip's grey band stops just outside the wall: further out it only lies flat on the plain, a grey slab round the block's foot
  tislandStart(TID, geo, dem);
  if (TI) TI.base = await tiBase();                      // the plain sits at the hill's base
  const body = clear($('#body'));
  body.append(h('div', { class: 'terrain-wrap' },
    h('div', { id: 'terrain-map', class: 'm3d', role: 'application', 'aria-label': `3D trail map of ${view.resort.name}` }),
    tctl(), h('div', { class: 'thover small', hidden: true }), tpanel()));
  const dsrc = TI   // the island: our own protocol serves reshaped tiles (no `bounds`: a missing tile would read as sea level)
    ? { type: 'raster-dem', tiles: ['islanddem://{z}/{x}/{y}'], encoding: 'terrarium', tileSize: 256, minzoom: dem.minzoom, maxzoom: dem.maxzoom }
    : { type: 'raster-dem', tiles: [`${location.origin}/static/data/terrain/dem/${TID}/{z}/{x}/{y}.png`], encoding: 'terrarium', tileSize: 256, minzoom: dem.minzoom, maxzoom: dem.maxzoom, bounds: dem.bounds };
  const bearing = entry().bearing || 0, [w, s, e, n] = dem.bounds;
  const box = Math.min($('#terrain-map').clientWidth, $('#terrain-map').clientHeight) || 600;
  const [imb, imz] = TISL && !TSHARE ? tislandLimits(TISL, Math.max($('#terrain-map').clientWidth, $('#terrain-map').clientHeight, box)) : [[[w, s], [e, n]], 10];   // a clip's camera is its own: no pan limits
  T3 = new maplibregl.Map({
    container: 'terrain-map', attributionControl: false, fadeDuration: TSHARE ? 0 : 300, maxPitch: 70, minZoom: imz, maxZoom: 17.5,
    maxBounds: imb, center: [view.resort.lon, view.resort.lat], zoom: 13, bearing, pitch: T3PITCH,
    style: {
      version: 8,
      sources: {
        dem: dsrc, dem2: TI ? { ...dsrc, tiles: ['islandshade://{z}/{x}/{y}'] } : { ...dsrc },   // separate sources for the terrain and the hillshade (the island's is flat on its wall)
        imagery: { type: 'raster', tiles: [TI ? 'islandimagery://{z}/{x}/{y}' : IMAGERY], tileSize: 256, maxzoom: 16 },   // aerial photos; the island asks for no tile off the ski area
        trails: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
      },
      layers: [
        { id: 'bg', type: 'background', paint: { 'background-color': TSNOW } },
        { id: 'imagery', type: 'raster', source: 'imagery', paint: { 'raster-opacity': 1, 'raster-saturation': T3_IMG.saturation, 'raster-contrast': T3_IMG.contrast, 'raster-brightness-min': T3_IMG.lift } },   // muted: the photo is background, the runs are the subject
        ...(TSHARE ? [] : [{ id: 'shade', type: 'hillshade', source: 'dem2', paint: { 'hillshade-exaggeration': 0.45, 'hillshade-shadow-color': '#38485a', 'hillshade-highlight-color': '#ffffff', 'hillshade-accent-color': '#5a6a7a' } }]),   // a clip's shading is baked into the photo (tiImageryTile)
        { id: 't3-snow', type: 'line', source: 'trails', filter: ['==', ['get', 'cls'], 'open'], layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': T3_SWATH.color, 'line-width': t3Swath(view.resort.lat), 'line-blur': ['interpolate', ['linear'], ['zoom'], 11, 0.3, 17, 6], 'line-opacity': TSHARE ? ['case', ['==', ['get', 'dim'], 1], 0.45, T3_SWATH.opacity] : T3_SWATH.opacity } },   // an open run's cleared ground (the green grass) painted snow white
        ...T3CASED.map((c) => ({ id: `t3-case-${c}`, type: 'line', source: 'trails', filter: ['==', ['get', 'cls'], c], layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: { 'line-color': '#ffffff', 'line-width': ['+', c === 'open' ? ['case', ['==', ['get', 'dbl'], 1], 4.5, 3.2] : T3CASED_W[c], 3], 'line-blur': 0.8, 'line-opacity': TSHARE ? ['case', ['==', ['get', 'dim'], 1], 0.2, 0.7] : 0.7 } })),   // a pale casing under what is open (or about to be), so the lines read on any ground
        ...T3LINES.map(([c, paint]) => ({ id: `t3-${c}`, type: 'line', source: 'trails', filter: ['==', ['get', 'cls'], c], layout: { 'line-cap': 'round', 'line-join': 'round' },
          paint: TSHARE && (c === 'open' || c === 'lift-open') ? { ...paint, 'line-opacity': ['case', ['==', ['get', 'dim'], 1], 0.28, 1] } : paint })),   // share: what was already open is muted
        ...(TSHARE ? tshareLayers() : []),
        { id: 't3-hit', type: 'line', source: 'trails', paint: { 'line-color': '#000', 'line-width': 12, 'line-opacity': 0.01 } },   // wide, invisible: for hover
      ],
      terrain: { source: 'dem', exaggeration: T3EXAG },
      ...(TI ? {} : { sky: { 'sky-color': '#8fb9e3', 'horizon-color': '#dfe9f3', 'fog-color': '#eef2f6', 'sky-horizon-blend': 0.7, 'horizon-fog-blend': 0.5, 'fog-ground-blend': 0.25, 'atmosphere-blend': 0.6 } }),   // the block stands on a white page: a sky or fog would melt its far side into it
    },
  });
  T3.on('error', (ev) => { if (!(ev.error && ev.error.status === 404)) { TSHERR++; console.error(ev.error || ev); } });   // a 404 is a tile outside its ring
  if (TSHARE && T3.setVerticalFieldOfView) T3.setVerticalFieldOfView(TSHARE_FOV);   // a clip looks at the block through a long lens: less perspective, more like a model on a table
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
  if (cam) { T3HOME = { center: cam.center, zoom: Math.max(11, cam.zoom + 0.15) }; T3.jumpTo({ ...T3HOME, bearing, pitch: T3PITCH }); }
  if (cam && !TSHARE) {                                   // once the heights are in, and unless the visitor has already moved the map
    let moved = false;
    T3.on('movestart', (ev) => { if (ev.originalEvent) moved = true; });
    T3.once('idle', () => { if (!moved) tfit(geo, bearing); });
  }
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

/* cameraForBounds measures the ground as flat, so a small, high resort (Alta) opens far too close. Step out until every run and lift is in
   the picture (`project` reads the terrain's height); the Recenter button goes back to what this found. */
function tfit(geo, bearing) {
  const pts = geo.features.flatMap((f) => (f.geometry.type === 'Polygon' ? f.geometry.coordinates[0] : f.geometry.coordinates));
  const el = T3.getContainer(), w = el.clientWidth, hgt = el.clientHeight;
  const seen = () => pts.every((p) => { const q = T3.project(p); return q.x >= 0 && q.x <= w && q.y >= 0 && q.y <= hgt; });
  for (let i = 0; i < 15 && T3HOME.zoom > 11 && !seen(); i++) {
    T3HOME = { ...T3HOME, zoom: Math.max(11, T3HOME.zoom - 0.2) };
    T3.jumpTo({ ...T3HOME, bearing, pitch: T3PITCH });
  }
}

// ---------- share clips (?share=1) ----------
/* scripts/make_share.py opens /terrain?resort=<id>&share=1 in a 540 x 540 window (two device pixels per pixel) and turns the camera
   round the mountain one frame at a time through window.__share.frame(bearing). What is lit comes from /api/terrain/<id>/changes: a run
   keeps its own difficulty colour; opened since yesterday = a bolder version of it with a soft glow, opened earlier (since last Sunday)
   = the plain colour, everything that was already open is muted; only the names of what opened are printed. Same width in every tier.
   A frame is taken only on MapLibre's `idle` (no tile or label still fading: fadeDuration is 0 in a clip), so no frame is caught half drawn. 3D only: with no WebGL the page says why through window.__share.error and the script stops.
   window.__share = { done, error, info, frame(bearing, { pitch }) }; `done` turns true when the first frame can be taken. */
const TSHARE_CLOSER = 0.07;                              // a little closer than the fit (zoom levels): at the two bearings where the block is widest its ends graze the frame's edge, by owner's choice
const TSH_N = 24;                                        // bearings the fit is tried at (every 15 degrees)
const TSHARE_FOV = 16, TSHARE_NAMES = 6, TSHARE_PITCH = 62, TSHARE_PAD = { top: 30, bottom: 130, left: 0, right: 0 };   // room for the legend under the mountain
const TFRESH = new Map();                                // map feature id -> 'y' (since yesterday) | 's' (earlier, since Sunday)
let TSHCAM = null, TSHCHG = null, TSHROWS = [], TSHSET = null, TSHLOCK = false, TSHPROJ = null;   // TSHSET: the names of the whole lap, chosen once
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

function tbold(hex) {                                    // a bolder version of a status colour: pushed away from grey, a touch darker
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)), m = (c[0] + c[1] + c[2]) / 3;
  return '#' + c.map((v) => Math.max(0, Math.min(255, Math.round((m + (v - m) * 1.6) * 0.9))).toString(16).padStart(2, '0')).join('');
}

function tshareLayers() {                                // what opened since yesterday: its bold colour and a soft glow, same width as every open run
  const filter = ['==', ['get', 'fresh'], 'y'], layout = { 'line-cap': 'round', 'line-join': 'round' };
  const width = ['case', ['==', ['get', 'dbl'], 1], 4.5, 3.2];
  return [
    { id: 't3-halo-y', type: 'line', source: 'trails', filter, layout, paint: { 'line-color': ['get', 'bold'], 'line-width': width, 'line-blur': 4, 'line-opacity': 0.55 } },
    { id: 't3-new-y', type: 'line', source: 'trails', filter, layout, paint: { 'line-color': ['get', 'bold'], 'line-width': width } },
  ];
}

function tshareFail(err) {
  console.error(err);
  window.__share.error = String((err && err.message) || err);
  const wrap = $('.terrain-wrap') || $('#body');
  if (wrap) wrap.append(h('div', { class: 'sh-top' }, 'Share frame unavailable: ' + window.__share.error));
}

async function tshareSettle() {                          // the next frame is ready when MapLibre says `idle`: tiles in, nothing fading, nothing moving
  const raf = () => new Promise((ok) => requestAnimationFrame(ok));
  const idle = () => new Promise((ok) => { const t = setTimeout(() => { TSHERR++; ok(); }, 20000); T3.once('idle', () => { clearTimeout(t); ok(); }); T3.triggerRepaint(); });   // never idle = a failure to report
  await idle();
  T3.setTerrain({ source: 'dem', exaggeration: T3EXAG });   // MapLibre's terrain keeps stale draw textures for some views (whole far tiles come out blank, white on white): ask for them again
  await idle();
  tlabelsLayout(); await raf();
  for (const l of TLAB) if (l.mk && l.mk._on) l.mk.setLngLat(l.mk.getLngLat());   // a marker takes its height from the elevation tiles: ask again now that they are loaded
  await idle(); await raf(); await raf();
}

function tshLook() {                                     // the camera never changes but its bearing: one look-at point, one zoom, one pitch (a circle round the block)
  return TSHCAM;
}

async function tshareFrame(bearing, o = {}) {
  const c = tshLook();
  T3.jumpTo({ center: c.center, zoom: o.zoom ?? c.zoom, bearing, pitch: o.pitch ?? TSHARE_PITCH, padding: TSHARE_PAD });
  await tshareSettle();
  return true;
}

async function tshareReady(geo, view) {
  // the camera: the centre of the lines, and a zoom at which the circle round (nearly) all of them fits the square at any bearing
  const { cx, cy, k, R, RB } = TISL || { cx: view.resort.lon, cy: view.resort.lat, k: Math.cos(view.resort.lat * RAD), R: 3000, RB: 0 };
  const box = Math.min(T3.getContainer().clientWidth, T3.getContainer().clientHeight);
  const home = entry().bearing || 0;
  let zoom = Math.min(15.5, Math.max(11, Math.log2((78271.517 * k * box) / (2.2 * Math.max(R, 0.75 * RB))) - 0.2));   // a first guess, then fitted below
  TSHCAM = { center: [cx, cy], zoom };
  T3.jumpTo({ center: TSHCAM.center, zoom, bearing: home, pitch: TSHARE_PITCH, padding: TSHARE_PAD });
  if (TISL) {                                            // the camera is fitted, not guessed: one zoom for the whole lap
    const [w, s, e, n] = TISL.field.rect, ix = 10 / (111320 * k), iy = 10 / 110574, ox = 120 / (111320 * k), oy = 120 / 110574;
    const pts = [[w - ox, s - oy], [e + ox, s - oy], [w - ox, n + oy], [e + ox, n + oy]];          // the foot of the wall at the four corners
    for (let t = 0; t <= 1.0001; t += 0.125) {                                                     // and the rim all the way round (a peak on an edge can stand above a corner)
      const x = w + ix + t * (e - w - 2 * ix), y = s + iy + t * (n - s - 2 * iy);
      pts.push([x, s + iy], [x, n - iy], [w + ix, y], [e - ix, y]);
    }
    const W = T3.getContainer().clientWidth, H = T3.getContainer().clientHeight, X0 = 5, X1 = W - 5, Y0 = 10, Y1 = H - 104;   // Y1: above the legend
        const look = async (b, zz, c) => {                   // look from bearing b at zoom zz about c, with the tiles in (or a height is read as sea level): does the block fit, and where is it
      T3.jumpTo({ center: c, zoom: zz, bearing: b, pitch: TSHARE_PITCH, padding: TSHARE_PAD });
      await tshareSettle();
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const p of pts) { const q = T3.project(p); x0 = Math.min(x0, q.x); x1 = Math.max(x1, q.x); y0 = Math.min(y0, q.y); y1 = Math.max(y1, q.y); }
      return { ok: x0 >= X0 && x1 <= X1 && y0 >= Y0 && y1 <= Y1, mx: (x0 + x1) / 2, my: (y0 + y1) / 2 };
    };
    const largest = async (b, c, lo, hi) => {            // the largest zoom that fits, by halving; lo is checked, and moved further out until it does fit
      if ((await look(b, hi, c)).ok) return hi;
      while (lo > 10.5 && !(await look(b, lo, c)).ok) { hi = lo; lo = Math.max(10.5, lo - 0.4); }
      for (let i = 0; i < 7; i++) { const mid = (lo + hi) / 2; if ((await look(b, mid, c)).ok) lo = mid; else hi = mid; }
      return lo;
    };
    const base = TSHCAM.center;                          // the look-at point stays at the block's own centre; only the zoom is fitted, once, for the worst bearing
    let zz = zoom + 1.0;
    for (let i = 0; i < TSH_N; i++) zz = Math.min(zz, await largest(i * (360 / TSH_N), base, 10.5, zz));
    zoom = zz - 0.02;
    for (let pass = 0; pass < 12; pass++) {              // then check the whole lap every 3 degrees and step the one zoom out until every frame fits
      let bad = 0;
      for (let i = 0; i < 120; i++) if (!(await look(i * 3, zoom, base)).ok) bad++;
      if (!bad) break;
      zoom -= 0.03;
    }
    zoom += TSHARE_CLOSER;
    TSHCAM = { center: base, zoom };
  }
  { T3.jumpTo({ center: TSHCAM.center, zoom: TSHCAM.zoom, bearing: home, pitch: TSHARE_PITCH, padding: TSHARE_PAD }); }
  const cols = [DIFF_COLOR.green, DIFF_COLOR.blue, DIFF_COLOR.black];          // a sample line is the three difficulty colours side by side
  const stripe = (list) => `linear-gradient(90deg,${list[0]} 0 33%,${list[1]} 33% 66%,${list[2]} 66%)`;
  const dot = (k2) => h('i', { class: 'sw', style: k2 === 'y' ? `background:${stripe(cols.map(tbold))};box-shadow:0 0 6px ${DIFF_COLOR.blue}88` : `background:${stripe(cols)}` });
  $('.terrain-wrap').append(
    h('div', { class: 'sh-top' }, h('div', { class: 'sh-resort' }, view.resort.name), h('div', { class: 'sh-sub' }, `Recent openings · ${tshDate(TSHCHG.today)}`)),
    h('div', { class: 'sh-legend' }, ...(TSHROWS.length ? TSHROWS.map((r) => h('div', {}, dot(r.k), r.text, ': ', h('span', { class: 'n' }, r.n))) : [h('div', {}, 'No earlier day to compare with yet')]),
      h('div', { class: 'dim' }, h('i', { class: 'sw', style: `background:${stripe(cols)};opacity:0.28` }), 'Already open · colour = run difficulty')),
    h('div', { class: 'sh-credit' }, '© OpenStreetMap contributors · USGS imagery, snow by elevation · 3DEP elevation · resort status'));
  TSHPROJ = [];                                          // where every name would land at 12 bearings: the set is picked so that no two ever meet
  for (let i = 0; i < 12; i++) {
    const bb = (home + i * 30) % 360;
    T3.jumpTo({ center: TSHCAM.center, zoom: TSHCAM.zoom, bearing: bb, pitch: TSHARE_PITCH, padding: TSHARE_PAD });
    await tshareSettle();                                // heights in, or every name projects from sea level
    TSHPROJ.push(new Map(TLAB.map((l) => { const q = T3.project([l.ll.lng, l.ll.lat]); return [l, [q.x, q.y]]; })));
  }
  T3.jumpTo({ center: TSHCAM.center, zoom, bearing: home, pitch: TSHARE_PITCH, padding: TSHARE_PAD });
  tlabelsLayout();
  await tshareSettle();
  TSHLOCK = true; tlabelsLayout(); TSHPROJ = null;                       // the names are picked here, at the home bearing, and kept for the lap
  await tshareSettle();
  window.__share.info = { resort: view.resort.name, id: view.resort.id, bearing: home, today: TSHCHG.today, zoom, pitch: TSHARE_PITCH, rows: TSHROWS.map((r) => ({ k: r.k, text: r.text, n: r.n })) };
  window.__share.errors = () => TSHERR;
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
  const [geo0, view0] = await Promise.all([fetch(`/static/data/terrain/${TID}.geojson`).then((r) => r.json()), api(`/api/terrain/${TID}`)]);
  const [geo, view] = tsplit(geo0, view0);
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
    if (!TLIST.resorts.some((r) => r.id === id)) id = (TLIST.resorts.find((r) => inScope(r.id)) || TLIST.resorts[0]).id;   // else one of theirs
    await tload(id, TSHARE ? 'topo' : undefined);
  },
});
