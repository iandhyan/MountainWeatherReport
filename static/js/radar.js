'use strict';
/* Radar: NOAA model-simulated reflectivity (HRRR then GFS) frames over a Leaflet map. Frames are built by app/radar.py. */
let RM = null, rmap = null, overlay = null, playTimer = null, frameIdx = 0, siteLayer = null;
let RAREA = null;                                     // 'west' | 'east': the part of the country the frames cover
let RWANT = null;                                     // the side a visitor picked with the switch, when both are chosen
const radarAreaOf = (r) => (r.lon > -90 ? 'east' : 'west');
const radarAreas = () => ['west', 'east'].filter((a) => scopedResorts().some((r) => radarAreaOf(r) === a));
const STEP_SHORT_MS = 550, STEP_LONG_MS = 1200;      // time on each frame while playing: first 48 hours, then the long range
const rfmt = new Intl.DateTimeFormat('en-US', { timeZone: TZ, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });

function radarShow(i) {
  frameIdx = i;
  const f = RM.frames[i];
  overlay.setUrl(f.url);
  $('#r-slider').value = i;
  $('#r-label').textContent = `${rfmt.format(new Date(f.time))}`;
  $('#r-model').textContent = f.model;
}

// Resort markers and the view follow the chosen resorts. One or a few resorts: a close look (never tighter than about 260 km tall, so the state borders still frame it).
// All resorts: the whole set, which spans Colorado to Montana.
function radarScope(animate) {
  siteLayer.clearLayers();
  const rs = scopedResorts().filter((r) => radarAreaOf(r) === RAREA);
  for (const r of rs) L.circleMarker([r.lat, r.lon], { radius: 5, color: cssVar('--ink'), weight: 2, fillColor: cssVar('--page'), fillOpacity: 1 })
    .bindTooltip(r.name, { permanent: rs.length <= 4, direction: 'right', offset: [6, 0], className: 'map-label' }).on('click', () => { location.href = `/resort/${r.id}`; }).addTo(siteLayer);
  if (rs.length) rmap.fitBounds(scopeBounds(0.2, 1.2, rs), { animate: !!animate, padding: [10, 10] });
}

// West / East, only for a visitor whose resorts are on both sides of the country
function radarSwitch() {
  const areas = radarAreas();
  if (areas.length < 2) return null;
  return h('div', { class: 'seg', role: 'group', 'aria-label': 'Radar area' }, ...areas.map((a) =>
    h('button', { type: 'button', 'aria-pressed': String(a === RAREA), onclick: () => { if (a !== RAREA) { RWANT = a; radarLoad(); } } }, a === 'east' ? 'East' : 'West')));
}

function radarBuild(m) {
  const wrap = h('div', { class: 'radar-wrap' },
    h('div', { id: 'radar-map', role: 'application', 'aria-label': 'Model-simulated radar map' }),
    h('div', { class: 'radar-title overlay' }, h('h1', {}, 'Radar'), h('span', { class: 'small' }, 'Model-simulated reflectivity (HRRR, then GFS)'), radarSwitch()),
    h('div', { class: 'radar-key overlay' }, h('div', {}, 'Reflectivity, dBZ'),
      h('div', { class: 'ramp' }, ...m.legend.map((l) => h('i', { style: `background:${l.color}` }))),
      h('div', { class: 'tk' }, h('span', {}, m.legend[0].dbz), h('span', {}, m.legend[m.legend.length - 1].dbz + '+'))),
    h('div', { class: 'radar-bar overlay' },
      h('button', { class: 'btn', id: 'r-play', type: 'button' }, 'Play'),
      h('input', { id: 'r-slider', type: 'range', min: 0, max: m.frames.length - 1, value: m.now_index, 'aria-label': 'Forecast hour' }),
      h('span', { class: 'lbl', id: 'r-label', role: 'status' }),
      h('span', { class: 'badge', id: 'r-model' }),
      h('button', { class: 'btn', id: 'r-now', type: 'button' }, 'Now')));
  clear($('#body')).append(wrap);
  rmap = L.map('radar-map', { zoomSnap: 0.25, maxBounds: L.latLngBounds(m.bounds).pad(0.1) });
  // the same quiet base as the other map pages: light gray with faint terrain shading, state lines drawn over the radar
  baseTiles(rmap, { relief: true, maxNativeZoom: 8, maxZoom: 10 });
  stateBorders(rmap);
  siteLayer = L.layerGroup().addTo(rmap);
  radarScope(false);
  overlay = L.imageOverlay(m.frames[m.now_index].url, m.bounds, { opacity: 0.8, interactive: false }).addTo(rmap);
  const stopPlay = () => { clearTimeout(playTimer); playTimer = null; $('#r-play').textContent = 'Play'; };
  // Only the frame on screen and its neighbours load with the page; the rest load when the visitor presses Play or touches the
  // slider, so a visit that just looks at the map downloads a few frames, not all of them (every download is bandwidth the host pays for).
  let warmed = false;
  const warm = () => { if (warmed) return; warmed = true; m.frames.forEach((f) => { new Image().src = f.url; }); };
  $('#r-slider').oninput = (e) => { warm(); stopPlay(); radarShow(+e.target.value); };
  $('#r-now').onclick = () => { stopPlay(); radarShow(m.now_index); };
  // Play runs once from the current frame to the last and stops there; at the end it starts again from the first frame.
  // The hourly short range (HRRR) plays a little slower than before, and the 4-hour long range (GFS) more slowly still,
  // because each long-range frame covers more time and the picture changes more between frames.
  const tick = () => {
    playTimer = setTimeout(() => {
      if (frameIdx >= RM.frames.length - 1) { stopPlay(); return; }
      radarShow(frameIdx + 1);
      if (frameIdx >= RM.frames.length - 1) { stopPlay(); return; }
      tick();
    }, RM.frames[frameIdx + 1].model === 'HRRR' ? STEP_SHORT_MS : STEP_LONG_MS);
  };
  $('#r-play').onclick = () => {
    warm();
    if (playTimer) { stopPlay(); return; }
    if (frameIdx >= RM.frames.length - 1) radarShow(0);
    $('#r-play').textContent = 'Pause';
    tick();
  };
  radarShow(m.now_index);
  [m.now_index - 1, m.now_index + 1].forEach((i) => { if (m.frames[i]) new Image().src = m.frames[i].url; });
}

// Fetch one area's frames and draw it, replacing whatever map is on screen. A later call (another area) makes an earlier one give up.
let radarTurn = 0;
async function radarLoad() {
  const turn = ++radarTurn, areas = radarAreas();
  RAREA = areas.includes(RWANT) ? RWANT : areas[0] || 'west';
  clearTimeout(playTimer); playTimer = null;
  if (rmap) { rmap.remove(); rmap = null; }
  const body = clear($('#body'));
  const msg = waitNote('Loading radar frames…', 'radar-msg overlay');
  body.append(h('div', { class: 'radar-wrap' }, msg));
  for (;;) {
    let m;
    try { m = await (await fetch(`/api/radar/manifest?area=${RAREA}`)).json(); } catch { if (turn !== radarTurn) return; msg.set('Server unreachable'); await sleep(3000); continue; }
    if (turn !== radarTurn) return;
    if (m.frames && m.frames.length) { RM = m; $('#ttl')?.remove(); $('#toolbar')?.remove(); radarBuild(m); return; }
    msg.set(m.state === 'error' ? `Radar failed: ${m.error}` : m.state === 'ready' ? 'Radar frames for this area are not built yet' : `Building frames: ${m.progress.done} of ${m.progress.total}`);
    await sleep(3000);
  }
}

start({
  nav: 'radar', windowTools: false, needsData: false,
  onScope() {
    const areas = radarAreas();
    if (!rmap || (areas.length && !areas.includes(RAREA))) radarLoad();
    else { $('.radar-title .seg')?.remove(); const sw = radarSwitch(); if (sw) $('.radar-title').append(sw); radarScope(true); }
  },
  async render() {
    if (rmap) return;
    await radarLoad();
  },
});
