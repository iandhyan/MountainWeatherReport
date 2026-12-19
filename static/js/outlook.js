'use strict';
/* Outlook: snowfall accumulating half day by half day over a plain light gray base (left) and the resort ranking (right). */

const resortHref = (id) => `/resort/${id}`;
let omap = null, omapView = null;
const ANIM = { j: -1, playing: false, timer: null };    // -1 = not chosen yet: the map rests on the last step. Position survives a metric or settings change.
const STEP_MS = 650;

const isProb = () => S.metric === 'p_total_ge';
function metricLabel() {
  return { median: 'Median total', mean: 'Mean total', p_total_ge: `Chance of ${S.TT}${IN} or more` }[S.metric];
}

// Weather-map color bands: a fixed set of break points, one color per band, nothing drawn below the first.
const BANDS_IN = [0.1, 1, 2, 4, 6, 8, 12, 18, 24];
const BANDS_P = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9];
const bandsFor = () => (isProb() ? BANDS_P : BANDS_IN);
const bandOf = (v, edges) => { let k = -1; for (let i = 0; i < edges.length; i++) if (v >= edges[i]) k = i; return k; };
// The snow-forecast convention (NWS, Pivotal): light blue, blue, violet, magenta, pink as totals climb. One color per band in both views.
// Tuned for the dark base: the first band is a clear sky blue (not near-white) and every step stays distinct from the gray.
const WEATHER = ['#8ec9f0', '#5fb0ee', '#3c93e8', '#3a6fe0', '#5a52da', '#8a48d0', '#b845bf', '#e0489f', '#ff7fb0'];
const bandRgb = (k, n) => hexToRgb(WEATHER[n >= WEATHER.length ? k : Math.round((k * (WEATHER.length - 1)) / Math.max(1, n - 1))]);
const edgeLabel = (e) => (isProb() ? `${Math.round(e * 100)}%` : String(e));
function bandText(v) {
  const edges = bandsFor(), k = bandOf(v, edges);
  if (k < 0) return isProb() ? `under ${edgeLabel(edges[0])}` : 'trace';
  return k === edges.length - 1 ? `${edgeLabel(edges[k])}${isProb() ? '+' : IN + '+'}` : `${edgeLabel(edges[k])} to ${edgeLabel(edges[k + 1])}${isProb() ? '' : IN}`;
}

// ---- frames arrive packed: one little-endian uint16 per cell per half day (65535 = empty) ----
function unpackFrames(fr) {
  const cells = fr.grid.nx * fr.grid.ny, a8 = b64Bytes(fr.alpha), u8 = b64Bytes(fr.frames);
  const raw = new Uint16Array(u8.buffer, u8.byteOffset, u8.byteLength >> 1), alpha = new Float32Array(cells);
  for (let i = 0; i < cells; i++) alpha[i] = a8[i] / 100;
  const frame = (j) => { const out = new Float32Array(cells); for (let i = 0; i < cells; i++) { const v = raw[j * cells + i]; out[i] = v === 65535 ? NaN : v / fr.scale; } return out; };
  return { cells, alpha, frame, count: fr.steps.length };
}

// The field is on an even latitude grid; Leaflet places an image on a Mercator map, so rows are resampled onto even Mercator steps.
// Values (premultiplied by alpha) are smoothed up 4x and only then sorted into bands, so band edges are crisp contours.
function heatDataUrl(g, values, alphaIn, edges) {
  const nx = g.nx, ny = g.ny, val = new Float32Array(nx * ny), alp = new Float32Array(nx * ny);
  for (let i = 0; i < nx * ny; i++) { const v = values[i]; if (!Number.isNaN(v)) { alp[i] = alphaIn[i]; val[i] = v * alphaIn[i]; } }
  const SC = 4, OW = nx * SC, OH = ny * SC, cv = document.createElement('canvas');
  cv.width = OW; cv.height = OH;
  const ctx = cv.getContext('2d'), img = ctx.createImageData(OW, OH);
  const ytop = mercY(g.lat_max), ybot = mercY(g.lat_min), colors = edges.map((_, k) => bandRgb(k, edges.length).map(Math.round));
  const kArr = new Int8Array(OW * OH).fill(-1), aArr = new Float32Array(OW * OH);
  for (let r = 0; r < OH; r++) {
    const lat = unMercY(ytop + ((r + 0.5) / OH) * (ybot - ytop));
    const sr = Math.min(ny - 1, Math.max(0, ((g.lat_max - lat) / (g.lat_max - g.lat_min)) * (ny - 1))), r0 = Math.floor(sr), r1 = Math.min(ny - 1, r0 + 1), fr = sr - r0;
    for (let c = 0; c < OW; c++) {
      const sc = Math.min(nx - 1, Math.max(0, ((c + 0.5) / OW) * (nx - 1))), c0 = Math.floor(sc), c1 = Math.min(nx - 1, c0 + 1), fc = sc - c0;
      const i00 = r0 * nx + c0, i01 = r0 * nx + c1, i10 = r1 * nx + c0, i11 = r1 * nx + c1;
      const a = (alp[i00] * (1 - fc) + alp[i01] * fc) * (1 - fr) + (alp[i10] * (1 - fc) + alp[i11] * fc) * fr;
      if (a < 0.02) continue;
      const v = ((val[i00] * (1 - fc) + val[i01] * fc) * (1 - fr) + (val[i10] * (1 - fc) + val[i11] * fc) * fr) / a;
      kArr[r * OW + c] = bandOf(v, edges); aArr[r * OW + c] = Math.min(1, a);
    }
  }
  for (let r = 0; r < OH; r++) {
    for (let c = 0; c < OW; c++) {
      const i = r * OW + c, k = kArr[i];
      if (k < 0) continue;
      const o = i * 4, rgb = colors[k];
      img.data[o] = rgb[0]; img.data[o + 1] = rgb[1]; img.data[o + 2] = rgb[2]; img.data[o + 3] = Math.round(aArr[i] * 255);
    }
  }
  ctx.putImageData(img, 0, 0);
  return cv.toDataURL('image/png');
}

const SHORT = { 'winter-park': 'Winter Park', copper: 'Copper', 'arapahoe-basin': 'A-Basin', loveland: 'Loveland', eldora: 'Eldora', vail: 'Vail', 'beaver-creek': 'Beaver Creek', 'park-city': 'Park City', breckenridge: 'Breck', keystone: 'Keystone', aspen: 'Aspen Mtn', 'aspen-highlands': 'Highlands', buttermilk: 'Buttermilk', snowmass: 'Snowmass', 'crested-butte': 'Crested Butte', steamboat: 'Steamboat', 'jackson-hole': 'Jackson Hole', alta: 'Alta', 'deer-valley': 'Deer Valley', brighton: 'Brighton', 'big-sky': 'Big Sky', 'palisades-tahoe': 'Palisades', northstar: 'Northstar', heavenly: 'Heavenly', kirkwood: 'Kirkwood', mammoth: 'Mammoth', 'big-bear': 'Big Bear', 'smugglers-notch': 'Smuggs', 'mad-river-glen': 'Mad River', 'bolton-valley': 'Bolton', magic: 'Magic', 'bretton-woods': 'Bretton', 'waterville-valley': 'Waterville', 'mount-sunapee': 'Sunapee', ragged: 'Ragged', 'pleasant-mountain': 'Pleasant' };
// label side keeps the Summit County cluster apart
const LABEL_SIDE = { 'winter-park': 'left', eldora: 'right', copper: 'left', 'arapahoe-basin': 'right', loveland: 'top', vail: 'bottom', 'beaver-creek': 'left', 'park-city': 'left', breckenridge: 'bottom', keystone: 'bottom', aspen: 'right', 'aspen-highlands': 'bottom', buttermilk: 'top', snowmass: 'left', 'crested-butte': 'right', steamboat: 'right', 'jackson-hole': 'right', alta: 'left', 'deer-valley': 'right', brighton: 'bottom', snowbird: 'bottom', solitude: 'top', snowbasin: 'right', 'big-sky': 'right', 'palisades-tahoe': 'left', northstar: 'right', heavenly: 'right', kirkwood: 'bottom', mammoth: 'right', 'big-bear': 'right', pico: 'left', stratton: 'bottom', sugarbush: 'left', stowe: 'right', okemo: 'left', 'mount-snow': 'bottom', 'jay-peak': 'top', 'mad-river-glen': 'left', 'smugglers-notch': 'left', 'bolton-valley': 'left', bromley: 'left', loon: 'bottom', cannon: 'left', 'bretton-woods': 'top', 'waterville-valley': 'bottom', 'mount-sunapee': 'bottom', gunstock: 'bottom', ragged: 'left', 'sunday-river': 'right', sugarloaf: 'top', saddleback: 'left', 'pleasant-mountain': 'right' };
// zoomed out the Colorado cluster is too tight to name every resort: the busier names wait until the map is zoomed in
const LABEL_ZOOM = { copper: 7.5, 'arapahoe-basin': 7.5, loveland: 7.5, eldora: 7.5, breckenridge: 7.5, keystone: 7.5, brighton: 7.5, 'beaver-creek': 7.5, 'park-city': 7.5, 'aspen-highlands': 7.5, buttermilk: 7.5, snowmass: 7.5, snowbird: 7.5, solitude: 7.5, 'winter-park': 6.8, 'palisades-tahoe': 7.5, northstar: 7.5, heavenly: 7.5, kirkwood: 7.5,
  // New England packs 28 areas into a few degrees: the best known are named first, the rest as the map is zoomed in
  killington: 6, sugarloaf: 6, stowe: 7, 'sunday-river': 7, loon: 7, 'mount-snow': 7, 'jay-peak': 7.5, stratton: 7.5, sugarbush: 7.5, okemo: 7.5, 'bretton-woods': 7.5, saddleback: 7.5,
  pico: 9, 'mad-river-glen': 8.5, 'smugglers-notch': 8.5, 'bolton-valley': 8.5, burke: 8, bromley: 8.5, magic: 9, cannon: 8, 'waterville-valley': 8, wildcat: 8, attitash: 8.5, 'mount-sunapee': 8, cranmore: 8.5, gunstock: 8, ragged: 8.5, 'pleasant-mountain': 8 };
const OFFSET = { right: [4, 0], left: [-4, 0], top: [0, -4], bottom: [0, 4] };
// All resorts: frame every resort and forecast point (the field around them is part of the picture). A chosen few: frame just those.
const pointsBounds = () => { if (!scopeIsAll()) return scopeBounds(0.25, 0.3); const all = [...META.resorts, ...META.points]; return L.latLngBounds(all.map((p) => [p.lat, p.lon])).pad(0.12); };
const kmBetween = (la1, lo1, la2, lo2) => Math.hypot((la1 - la2) * 111.2, (lo1 - lo2) * 111.32 * Math.cos((((la1 + la2) / 2) * Math.PI) / 180));
const nearestResort = (lat, lng) => scopedResorts().map((r) => [r, kmBetween(lat, lng, r.lat, r.lon)]).sort((a, b) => a[1] - b[1])[0];
const stepText = (st) => `${wdMd(st.date)} ${st.half ? 'PM' : 'AM'}`;

function stopAnim() { clearTimeout(ANIM.timer); ANIM.timer = null; }

// frs: one /api/frames answer per map grid the chosen resorts lie on (Rockies, California, New England). Each is drawn as its own image on the one map.
function drawMap(host, frs) {
  const fr = frs[0], edges = bandsFor(), n = fr.steps.length;
  const layers = frs.map((f) => ({ fr: f, g: f.grid, packed: unpackFrames(f), bounds: L.latLngBounds([f.grid.lat_min, f.grid.lon_min], [f.grid.lat_max, f.grid.lon_max]), urls: new Map(), vals: new Map() }));
  const bounds = layers.reduce((b, l) => b.extend(l.bounds), L.latLngBounds(layers[0].bounds.getSouthWest(), layers[0].bounds.getNorthEast()));
  const valueOf = (id, j) => { for (const l of layers) if (l.fr.values[id]) return l.fr.values[id][j]; return undefined; };
  const wide = innerWidth > 1000, top = host.getBoundingClientRect().top;
  const H = wide ? Math.max(440, Math.min(760, innerHeight - top - 150)) : Math.round(Math.min(560, innerWidth * 0.95));
  host.style.width = '100%'; host.style.height = H + 'px';
  stopAnim();
  if (ANIM.j < 0 || ANIM.j >= n) { ANIM.j = n - 1; ANIM.playing = false; }

  if (omap) { try { omap.remove(); } catch { /* already detached */ } omap = null; }
  omap = L.map(host, { zoomSnap: 0.25, minZoom: bounds.getEast() - bounds.getWest() > 30 ? 3 : layers.length > 1 ? 4 : 5, maxZoom: 12, maxBounds: bounds.pad(0.4), attributionControl: true, zoomControl: false });
  L.control.zoom({ position: 'topright' }).addTo(omap);
  baseTiles(omap, { relief: true, maxNativeZoom: 10, maxZoom: 12 });
  stateBorders(omap);
  if (omapView) omap.setView(omapView.c, omapView.z); else omap.fitBounds(pointsBounds(), { padding: [6, 6] });
  L.control.scale({ metric: true, imperial: false, position: 'bottomleft' }).addTo(omap);

  // frames are painted when first needed and kept
  const valuesAt = (l, j) => { if (!l.vals.has(j)) l.vals.set(j, l.packed.frame(j)); return l.vals.get(j); };
  const urlAt = (l, j) => { if (!l.urls.has(j)) l.urls.set(j, heatDataUrl(l.g, valuesAt(l, j), l.packed.alpha, edges)); return l.urls.get(j); };
  for (const l of layers) l.overlay = L.imageOverlay(urlAt(l, ANIM.j), l.bounds, { opacity: 0.82, interactive: false }).addTo(omap);

  // readout (top left): the day and AM / PM the map is accumulated through
  const tkDay = h('span', { class: 'tk-day' }), tkHalf = h('span', { class: 'tk-half' });
  const Readout = L.Control.extend({ onAdd() { const el = h('div', { class: 'readout overlay', role: 'status', 'aria-live': 'off' }, tkDay, tkHalf); L.DomEvent.disableClickPropagation(el); return el; } });
  new Readout({ position: 'topleft' }).addTo(omap);

  // resort names: plain labels, short when zoomed out, name and value when zoomed in
  const labels = [];
  const labelEl = (r, v, z) => h('span', {}, z < 10 ? SHORT[r.id] || r.name : r.name, z < 9 && scopedResorts().length > 3 || v == null ? null : h('span', { class: 'val' }, ' ' + metricFmt(S.metric, v)));
  for (const r of scopedResorts()) {
    const side = LABEL_SIDE[r.id] || 'right';
    const m = L.circleMarker([r.lat, r.lon], { radius: 1, opacity: 0, fillOpacity: 0, interactive: false }).addTo(omap);
    m.bindTooltip(labelEl(r, valueOf(r.id, ANIM.j), omap.getZoom()), { permanent: true, direction: side, offset: OFFSET[side], className: 'map-label', interactive: false });
    labels.push([m, r]);
  }

  const slider = h('input', { type: 'range', min: 0, max: n - 1, step: 1, value: ANIM.j, 'aria-label': 'Forecast step', oninput: () => { ANIM.playing = false; stopAnim(); setFrame(+slider.value); syncBtn(); } });
  // Play runs once from the first step to the last and stops there; click again to replay, or while running to pause.
  const btn = h('button', { type: 'button', class: 'btn play', onclick: () => {
    ANIM.playing = !ANIM.playing;
    if (ANIM.playing && ANIM.j >= n - 1) setFrame(0);
    syncBtn();
    if (ANIM.playing) schedule(); else stopAnim();
  } });
  const syncBtn = () => { btn.textContent = ANIM.playing ? 'Pause' : 'Play'; btn.setAttribute('aria-pressed', String(!!ANIM.playing)); };

  const placeLabels = (j) => labels.forEach(([m, r]) => {
    m.setTooltipContent(labelEl(r, valueOf(r.id, j), omap.getZoom()));
    const el = m.getTooltip() && m.getTooltip().getElement();
    if (el) el.style.display = omap.getZoom() >= (scopedResorts().length <= 6 ? 0 : LABEL_ZOOM[r.id] || 0) ? '' : 'none';
  });
  function setFrame(j) {
    ANIM.j = j;
    for (const l of layers) l.overlay.setUrl(urlAt(l, j));
    const st = fr.steps[j];
    tkDay.textContent = wdMd(st.date); tkHalf.textContent = st.half ? 'PM' : 'AM'; tkHalf.className = 'tk-half ' + (st.half ? 'pm' : 'am');
    slider.value = j;
    placeLabels(j);
  }
  function schedule() {
    stopAnim();
    ANIM.timer = setTimeout(() => {
      if (!omap || !ANIM.playing) return;
      setFrame(ANIM.j + 1);
      if (ANIM.j >= n - 1) { ANIM.playing = false; syncBtn(); return; }      // played once: rest on the end state
      schedule();
    }, STEP_MS);
  }
  omap.on('zoomend', () => placeLabels(ANIM.j));

  const cellAt = (latlng) => {
    for (const l of layers) {
      const g = l.g, ix = Math.round(((latlng.lng - g.lon_min) / (g.lon_max - g.lon_min)) * (g.nx - 1)), iy = Math.round(((g.lat_max - latlng.lat) / (g.lat_max - g.lat_min)) * (g.ny - 1));
      if (ix < 0 || iy < 0 || ix >= g.nx || iy >= g.ny) continue;
      const v = valuesAt(l, ANIM.j)[iy * g.nx + ix];
      if (!Number.isNaN(v)) return v;
    }
    return null;
  };
  omap.on('mousemove', (e) => {
    const v = cellAt(e.latlng), x = e.originalEvent.clientX, y = e.originalEvent.clientY;
    host.style.cursor = '';
    const [r, km] = nearestResort(e.latlng.lat, e.latlng.lng), near = km <= 20;
    if (near) host.style.cursor = 'pointer';
    if (v == null) return near ? showTip(x, y, r.name, [['Click', 'Open resort page']]) : hideTip();
    const own = valueOf(r.id, ANIM.j);
    showTip(x, y, metricFmt(S.metric, v), [
      [metricLabel(), bandText(v)],
      ['Through end of', stepText(fr.steps[ANIM.j])],
      ['Nearest resort', `${r.name}, ${Math.round(km)} km`],
      ...(near && own != null ? [[`${r.name} forecast`, metricFmt(S.metric, own)], ['Click', 'Open resort page']] : [])]);
  });
  omap.on('mouseout', hideTip);
  omap.on('click', (e) => { const [r, km] = nearestResort(e.latlng.lat, e.latlng.lng); if (km <= 20) location.href = resortHref(r.id); });
  omap.on('moveend', () => { omapView = { c: omap.getCenter(), z: omap.getZoom() }; });
  requestAnimationFrame(() => omap && omap.invalidateSize());

  setFrame(ANIM.j);
  syncBtn();
  if (ANIM.playing) schedule();

  const swatches = edges.map((e, k) => h('span', { class: 'band' }, h('i', { style: `background:${rgbCss(bandRgb(k, edges.length))}` }), h('b', {}, edgeLabel(e))));
  return h('div', {},
    h('div', { class: 'anim' }, btn, slider, h('span', { class: 'small anim-range' }, `${stepText(fr.steps[0])} to ${stepText(fr.steps[n - 1])}`)),
    h('div', { class: 'map-legend' },
      h('div', { class: 'bands', role: 'img', 'aria-label': `Color bands for ${metricLabel()}` }, ...swatches),
      h('span', { class: 'small' }, `${metricLabel()}, accumulated from ${stepText(fr.steps[0])}. Interpolated from ${META.resorts.length + META.points.length} forecast points; ${scopeIsAll() ? 'all resorts shown' : 'zoomed to ' + scopeText()}.`)));
}
const rgbCss = (rgb) => `rgb(${rgb.map(Math.round).join(',')})`;

function drawRank(host, outlook) {
  const rs = Object.entries(outlook.resorts).filter(([id]) => inScope(id)).sort((a, b) => b[1].total.p50 - a[1].total.p50);
  const max = niceMax(Math.max(...rs.map(([, r]) => r.total.p90)));
  const ch = outlook.change;
  clear(host).append(h('div', { class: 'rank-head' }, h('span', {}, 'Resort'), h('span', {}, '10–90% range'), h('span', {}, 'Median'), h('span', { title: `Probability the window total is at least ${S.TT}${IN}` }, `≥${S.TT}${IN}`), h('span', { title: ch.available ? `Change in the median since the run 24 hours earlier (${ch.models.join(' + ')})` : ch.reason }, 'Change, 24 h')));
  for (const [id, r] of rs) {
    const meta = META.resorts.find((x) => x.id === id);
    const L = (r.total.p10 / max) * 100, W = ((r.total.p90 - r.total.p10) / max) * 100, M = (r.total.p50 / max) * 100;
    const d = ch.available ? (ch.by_resort[id] || {}).p50 : null;
    const row = h('a', {
      class: 'rank-row', href: resortHref(id),
      'aria-label': `${meta.name}: median ${inch(r.total.p50)}, 10 to 90 percent range ${f1(r.total.p10)} to ${inch(r.total.p90)}, ${pct(r.p_total_ge)} probability of ${S.TT} inches or more`,
      onpointermove: (e) => showTip(e.clientX, e.clientY, meta.name, [['Median total', inch(r.total.p50)], ['Mean total', inch(r.total.mean)], ['10–90% range', `${f1(r.total.p10)} to ${inch(r.total.p90)}`], [`Chance of ${S.TT}${IN} or more`, pct(r.p_total_ge)], [`Chance of a ${S.T}${IN}+ day`, pct(r.p_any_ge)]]),
      onpointerleave: hideTip,
    },
    h('span', { class: 'nm' }, stateTab(id), meta.name, h('small', {}, `${meta.elev_ft.toLocaleString()} ft${meta.state && meta.state !== 'CO' ? ' · ' + meta.state : ''}`)),
    h('span', { class: 'rb' }, h('i', { class: 'range', style: `left:${L}%;width:${Math.max(W, 1.2)}%` }), h('i', { class: 'dot', style: `left:${M}%` })),
    h('span', { class: 'v big' }, inch(r.total.p50)),
    h('span', { class: 'v' }, pct(r.p_total_ge)),
    h('span', { class: 'v' }, d == null ? h('span', { class: 'delta flat' }, '–') : deltaEl(d)));
    host.append(row);
  }
}

// The page's first thing: the chosen resort with the most snow in the window, as one big number.
function heroEl(outlook) {
  const rs = Object.entries(outlook.resorts).filter(([id]) => inScope(id));
  if (!rs.length) return null;
  const [id, r] = rs.reduce((a, b) => ((b[1].total.p50 || 0) > (a[1].total.p50 || 0) ? b : a)), [d1, d2] = outlook.window, span = d1 === d2 ? mdShort(d1) : `${mdShort(d1)} to ${mdShort(d2)}`;
  return h('a', { class: 'hero', href: resortHref(id), 'aria-label': `${rs.length > 1 ? 'Highest median' : 'Median'}: ${resortName(id)}, ${f1(r.total.p50)} inches over ${span}` },
    h('span', { class: 'hero-v' }, f1(r.total.p50), h('i', {}, '″')),
    h('span', { class: 'hero-t' },
      h('span', { class: 'hero-k' }, `${rs.length > 1 ? 'Most snow in the window' : 'Median snowfall'}, ${span}`),
      h('span', { class: 'hero-n' }, stateTab(id), resortName(id)),
      h('span', { class: 'hero-r' }, `10–90% range ${f1(r.total.p10)} to ${f1(r.total.p90)}″`)));
}

// Open terrain: what newly opened (left) and how much is open at each chosen resort (right). From the terrain job's stored digest.
const NEW_DAYS = 3, ALERTS_SHOWN = 6, ROWS_SHOWN = 8;
// What to say under "New terrain" besides the entries: that nothing changed, or that we have not been recording long enough to know.
function newTerrainNotes(rows, shown) {
  const fresh = rows.filter((r) => justStarted(r, NEW_DAYS));
  const none = (where) => `No run or lift has opened or closed at ${where} in the last ${NEW_DAYS} days.`;
  if (!fresh.length) return shown ? [] : [none('the chosen resorts')];
  const who = fresh.length <= 2 ? fresh.map((r) => r.name).join(' and ') : `${fresh.length} of the chosen resorts`;
  if (fresh.length < rows.length) return [...(shown ? [] : [none('the other chosen resorts')]),
    `We’ve only just started recording run and lift status at ${who}, so changes there may not show yet.`];
  const where = rows.length === 1 ? 'this resort' : 'these resorts';
  if (shown) return [`We’ve only just started recording run and lift status at ${where}, so this list is still filling in.`];
  const first = fresh.map((r) => r.since).sort()[0];
  return [isToday(first) ? `We’ve only just started recording run and lift status at ${where}. New openings and closures will show from tomorrow.`
    : `We only started recording run and lift status at ${where} ${sinceDay(first)}. No openings or closures recorded since then.`];
}

function drawTerrain(dg) {
  if (!dg) return null;
  const rows = dg.resorts.filter((r) => inScope(r.id));
  if (!rows.length) return null;
  const now = Date.now() / 1000, events = dg.events.filter((e) => inScope(e.id) && now - e.t < NEW_DAYS * 86400);
  const open = (r) => r.trail[0] + (r.lift[0] ? 0.001 : 0);
  rows.sort((a, b) => open(b) - open(a) || b.lift[0] - a.lift[0] || a.name.localeCompare(b.name));
  const opened = rows.filter((r) => r.trail[0] || r.lift[0]), shut = rows.filter((r) => !r.trail[0] && !r.lift[0]);
  const rowEl = (r) => h('a', { class: 'to-row', href: `/resort/${r.id}?tab=terrain` },
    h('span', { class: 'to-nm' }, stateTab(r.id), r.name),
    h('span', { class: 'to-v' }, r.lifts_only ? h('span', { class: 'muted' }, 'lifts only') : h('span', {}, h('b', {}, r.trail[0]), ` of ${r.trail[1]} runs`)),
    h('span', { class: 'to-v' }, h('b', {}, r.lift[0]), ` of ${r.lift[1]} lifts`));
  const shown = opened.slice(0, ROWS_SHOWN), rest = [...opened.slice(ROWS_SHOWN), ...shut];
  const table = h('div', { class: 'to-list' },
    ...(shown.length ? shown.map(rowEl) : [h('p', { class: 'small muted' }, 'No run or lift is open yet at the chosen resorts.')]),
    rest.length ? h('details', { class: 'small' }, h('summary', {}, `${shown.length ? 'The other' : 'All'} ${rest.length} ${rest.length === 1 ? 'resort' : 'resorts'}`), ...rest.map(rowEl)) : null);
  const alerts = h('div', { class: 'to-new' },
    ...(events.length ? events.slice(0, ALERTS_SHOWN).map((e) => terrainEvent(e, true)) : []),
    ...newTerrainNotes(rows, events.length).map((t) => h('p', { class: 'small muted' }, t)),
    events.length > ALERTS_SHOWN ? h('p', { class: 'small muted' }, `${events.length - ALERTS_SHOWN} older changes not shown.`) : null);
  return h('section', { class: 'panel open-panel', 'aria-label': 'Open terrain' },
    h('div', { class: 'panel-head' }, h('h2', {}, 'Open terrain'),
      h('span', { class: 'small' }, dg.updated ? `Checked ${ago(now - dg.updated)}` : null, ' ', h('a', { href: '/terrain' }, 'Trail maps'))),
    h('div', { class: 'cols2' },
      h('div', {}, h('h3', { class: 'sub-h first' }, 'New terrain'),
        h('p', { class: 'small muted' }, 'Compared with the day before. Closures appear once a day is over.'), alerts),
      h('div', {}, h('h3', { class: 'sub-h first' }, 'Open now'), table)));
}

start({
  nav: 'outlook', windowTools: true, skeleton: 'hero',
  onScope() { omapView = null; render(); },                // a new choice zooms the map to it
  async render(my) {
    if (S.metric === 'p_any_ge') S.metric = 'median';      // a snow-day chance has no running total; the animation uses the three below
    const p = P();
    // one map grid per area the chosen resorts lie on; an area no stored run covers yet (404) is left off rather than failing the page
    const areas = [...new Set(scopedResorts().map((r) => r.region))];
    const [outlook, dg, ...got] = await Promise.all([api('/api/outlook', p), terrainDigest(), ...areas.map((region) => api('/api/frames', { ...p, metric: S.metric, region }).catch((e) => { if (/HTTP 404/.test(e.message)) return null; throw e; }))]);
    const frames = got.filter(Boolean);
    if (stale(my)) return;
    setTitle('Overview', null, 'Rope Drop Report: ski snow forecast and open terrain for Rockies and New England resorts');
    const body = clear($('#body'));
    body.append(...[heroEl(outlook), drawTerrain(dg)].filter(Boolean));
    const mapHost = h('div', { class: 'map', id: 'map', role: 'img', 'aria-label': 'Animated map of accumulated forecast snowfall around the resorts' });
    const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Map metric' }, ...[['median', 'Median'], ['mean', 'Mean'], ['p_total_ge', `Chance of ${S.TT}${IN}+`]].map(([v, t]) =>
      h('button', { type: 'button', 'aria-pressed': String(S.metric === v), onclick: () => { S.metric = v; changed(); } }, t)));
    const mapPanel = h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h2', {}, 'Forecast snowfall map'), seg), mapHost);
    const rankHost = h('div', { id: 'rank' });
    body.append(h('div', { class: 'grid-hero' }, mapPanel, h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h2', {}, 'Forecast snow by resort'), h('span', { class: 'small' }, `${outlook.resorts[scopedResorts()[0].id].n_members} ensemble members`)), rankHost)));
    drawRank(rankHost, outlook);
    if (frames.length) mapPanel.append(drawMap(mapHost, frames));
    else mapHost.replaceWith(h('p', { class: 'small muted' }, 'No map yet: the forecast for these resorts has not been stored.'));
  },
});
onWidthChange(() => { if (PAGE && PAGE.ready) render(); });
