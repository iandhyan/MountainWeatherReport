'use strict';
/* Radar: NOAA model-simulated reflectivity (HRRR then GFS) frames over a Leaflet map. Frames are built by app/radar.py. */
let RM = null, rmap = null, overlay = null, playTimer = null, frameIdx = 0;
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

function radarBuild(m) {
  const wrap = h('div', { class: 'radar-wrap' },
    h('div', { id: 'radar-map', role: 'application', 'aria-label': 'Model-simulated radar map' }),
    h('div', { class: 'radar-title overlay' }, h('h1', {}, 'Radar'), h('span', { class: 'small' }, 'Model-simulated reflectivity (HRRR, then GFS)')),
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
  // the same background as the Pattern page: light gray Esri base with state borders drawn over the radar
  L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}', { maxNativeZoom: 8, maxZoom: 10, attribution: 'Tiles &copy; Esri' }).addTo(rmap);
  rmap.createPane('geo'); rmap.getPane('geo').style.zIndex = 402; rmap.getPane('geo').style.pointerEvents = 'none';
  for (const f of ['states.json', 'provinces.json', 'mexico.json']) {
    fetch(`/static/vendor/geo/${f}`).then((r) => r.json()).then((gj) => {
      for (const st of [{ color: cssVar('--halo'), weight: 4.2, opacity: 0.55 }, { color: cssVar('--geo'), weight: 1.4, opacity: 0.85 }]) L.geoJSON(gj, { pane: 'geo', interactive: false, style: { fill: false, ...st } }).addTo(rmap);
    }).catch(() => {});
  }
  rmap.fitBounds([[38.7, -107.6], [40.9, -104.3]]);
  overlay = L.imageOverlay(m.frames[m.now_index].url, m.bounds, { opacity: 0.8, interactive: false }).addTo(rmap);
  for (const r of m.resorts) L.circleMarker([r.lat, r.lon], { radius: 5, color: cssVar('--ink'), weight: 2, fillColor: cssVar('--page'), fillOpacity: 1 })
    .bindTooltip(r.name).on('click', () => { location.href = `/resort/${r.id}`; }).addTo(rmap);
  const stopPlay = () => { clearTimeout(playTimer); playTimer = null; $('#r-play').textContent = 'Play'; };
  $('#r-slider').oninput = (e) => { stopPlay(); radarShow(+e.target.value); };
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
    if (playTimer) { stopPlay(); return; }
    if (frameIdx >= RM.frames.length - 1) radarShow(0);
    $('#r-play').textContent = 'Pause';
    tick();
  };
  radarShow(m.now_index);
  m.frames.forEach((f) => { new Image().src = f.url; });
}

start({
  nav: 'radar', windowTools: false, needsData: false,
  async render() {
    if (rmap) return;
        const body = clear($('#body'));
    const msg = h('div', { class: 'radar-msg overlay', role: 'status' }, 'Loading radar frames…');
    body.append(h('div', { class: 'radar-wrap' }, msg));
    for (;;) {
      let m;
      try { m = await (await fetch('/api/radar/manifest')).json(); } catch { msg.textContent = 'Server unreachable'; await sleep(3000); continue; }
      if (m.frames && m.frames.length) { RM = m; $('#ttl').remove(); $('#toolbar').remove(); radarBuild(m); return; }
      msg.textContent = m.state === 'error' ? `Radar failed: ${m.error}` : `Building frames: ${m.progress.done} of ${m.progress.total}`;
      await sleep(3000);
    }
  },
});
