'use strict';
/* Resort detail: stat tiles and one view at a time. */
const RID = location.pathname.split('/').filter(Boolean).pop();
// Five top tabs, each a group of views; the less-used views sit one click deeper in the group's own switch.
// ?tab= holds a VIEW id (unchanged from when every view was a tab), so old links such as ?tab=changes still open the right view.
const GROUPS = [
  { id: 'snow', label: 'Snow', views: [['daily', 'Daily'], ['buildup', 'Accumulation'], ['timing', 'Timing']] },
  { id: 'hourly', label: 'Hourly', views: [['hourly', 'Hourly'], ['hrrr', 'HRRR (48 h)']] },
  { id: 'temp', label: 'Temperature', views: [['temp', 'Highs and lows'], ['snowline', 'Snow level']] },
  { id: 'models', label: 'Models', views: [['models', 'By model'], ['changes', 'Run history']] },
  { id: 'conditions', label: 'Conditions', views: [['observed', 'SNOTEL']] },
];

function tile(k, v, sub, extra) {
  return h('div', { class: 'tile' }, h('div', { class: 'k' }, k), h('div', { class: 'v' }, v), h('div', { class: 's' }, sub, extra ? ' ' : null, extra || null));
}

async function drawChanges(host, name) {
  const ser = await api('/api/changes/' + RID, P());
  const have = ser.cycles.filter((c) => c.total);
  if (have.length < 2) {
    const next = STATUS && STATUS.ingest && STATUS.ingest.next_check;
    clear(host).append(h('div', { class: 'empty' }, h('div', { class: 't' }, 'Not enough history yet'),
      kvRows([['Needs', 'At least 2 stored runs'], ['Runs stored', String(ser.stored)], ['First run', ser.first_init ? fmtRun(ser.first_init) : '–'], ['Next check', next ? fmtClock(next) : '–']])));
    return;
  }
  const a = h('div'), b = h('div');
  clear(host).append(h('div', {}, h('h3', { style: 'margin-bottom:6px' }, 'Window total by model run'), a), h('div', {}, h('h3', { style: 'margin:14px 0 6px' }, 'Daily mean by model run'), b));
  drawEvolution(a, ser, name);
  drawRunStrip(b, ser);
}

async function drawSnowLineTab(host) {
  const data = await api('/api/snowline/' + RID, { start: S.start, end: S.end, orog: S.orog, weight: S.weight, level: S.level, models: modelsParam() });
  const chart = h('div');
  const L = data.levels;
  const rows = ['top', 'mid', 'base'].map((k) => h('tr', {}, h('td', {}, h('b', {}, LEVEL_LABEL[k])), h('td', {}, `${L[k].ft.toLocaleString()} ft`),
    h('td', {}, inch(L[k].snow.p50)), h('td', {}, `${f1(L[k].snow.p25)} to ${inch(L[k].snow.p75)}`), h('td', {}, pct(L[k].snow_share))));
  const tbl = h('div', { class: 'tbl-wrap', style: 'margin-top:14px' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Elevation'), h('th', {}, 'Height'), h('th', {}, 'Median snow'), h('th', {}, '25–75% range'), h('th', {}, 'Share as snow'))), h('tbody', {}, ...rows)));
  clear(host).append(chart, tbl);
  drawSnowLine(chart, data);
}

async function drawObservedTab(host) {
  const obs = await api('/api/observed/' + RID, { days: 30 });
  const st = obs.status;
  if (!obs.station || !obs.days.length) {
    clear(host).append(h('div', { class: 'empty' }, h('div', { class: 't' }, 'No SNOTEL data'),
      kvRows([['Source', 'NRCS SNOTEL'], ['Station', obs.station ? obs.station.name : 'Not assigned'], ['Last error', st.error || 'None'],
        ['Rows stored', String(st.stored_rows)], ['Next attempt', st.next_try ? fmtClock(st.next_try) : '–']])));
    return;
  }
  const a = obs.station, v = obs.verification, lat = obs.latest;
  const info = h('div', { class: 'cols2', style: 'margin-bottom:14px' },
    kvRows([['Station', a.name], ['Distance', `${a.km} km`], ['Station elevation', `${Math.round(a.elev_ft).toLocaleString()} ft`]]),
    kvRows([['Snow depth', inch(lat.snwd)], ['Snow water equivalent', inch(lat.wteq)], ['Precipitation since Oct 1', `${f1(lat.prec_wy)}${IN}`]]));
  const verify = v && v.n ? kvRows([['Days compared', String(v.n)], ['Forecast liquid', `${v.forecast_total.toFixed(2)}${IN}`], ['Observed liquid', `${v.observed_total.toFixed(2)}${IN}`], ['Observed / forecast', v.ratio == null ? '–' : String(v.ratio)]]) : null;
  const charts = h('div');
  clear(host).append(info, charts);
  if (verify) host.append(h('div', { style: 'margin-top:14px' }, h('h3', { style: 'margin-bottom:6px' }, 'Forecast vs observed'), verify));
  drawObserved(charts, obs);
}

// ---------- Terrain (only resorts on the Terrain page): the map in a frame, open runs and lifts by day, and what changed ----------
let TERRAIN_IDS = null;                                    // ids from /api/terrain (static on the server, asked once per page)
async function terrainIds() {
  if (!TERRAIN_IDS) { try { TERRAIN_IDS = new Set((await api('/api/terrain')).resorts.map((r) => r.id)); } catch { TERRAIN_IDS = new Set(); } }
  return TERRAIN_IDS;
}

// one count per day, one series, bars from zero (trails and lifts differ ~8x, so each gets its own chart, never two y-scales)
function drawOpenByDay(host, days, kind, label) {
  const N = days.length, W = Math.max(260, host.clientWidth), IH2 = 140, mr = 8, iw = W - ML - mr, bw = iw / N;
  const ymax = niceMax(Math.max(1, ...days.map((d) => d[kind][0])) * 1.1), total = days[N - 1][kind][1];   // scaled to what was open: early season is a few runs of ~170
  const y = (v) => MT + IH2 - (v / ymax) * IH2;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH2 + 22}`, role: 'img', 'aria-label': `${label} by day` });
  yGrid(svg, ML, iw, y, ticksFor(ymax, 3), (v) => String(Math.round(v)));
  const bwid = Math.max(2, Math.min(22, bw - 2));
  const step = Math.max(1, Math.ceil(N / Math.max(1, Math.floor(iw / 48))));          // date labels at most every 48 px
  days.forEach((d, i) => {
    const x = ML + (i + 0.5) * bw;
    if (d[kind][0]) svg.append(s('path', { d: barPath(x - bwid / 2, y(d[kind][0]), bwid, y(0)), fill: 'var(--ink-2)' }));
    if (i % step === 0 || i === N - 1) svg.append(s('text', { x, y: MT + IH2 + 15, 'text-anchor': 'middle', class: 'ink2', style: 'font-size:11px' }, mdShort(d.day)));
  });
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH2, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), i = Math.max(0, Math.min(N - 1, Math.floor((((e.clientX - bb.left) / bb.width) * W - ML) / bw))), d = days[i];
    showTip(e.clientX, e.clientY, wdMd(d.day), [[label, `${d[kind][0]} of ${d[kind][1]}`], ['Status checks', String(d.polls)]]);
  });
  hit.addEventListener('pointerleave', hideTip);
  svg.append(hit);
  clear(host).append(h('h3', { style: 'margin-bottom:6px' }, label, h('span', { class: 'small muted' }, ` of ${total}`)), svg);
}

async function drawTerrainTab(host, name) {
  const hist = await api(`/api/terrain/${RID}/history`, { days: 60 });
  const frame = h('iframe', { class: 'tframe', src: `/terrain?resort=${RID}&embed=1`, title: `Trail map of ${name}`, loading: 'lazy' });
  const head = h('div', { class: 'panel-head', style: 'margin-bottom:8px' }, h('h3', {}, 'Open runs and lifts'),
    h('a', { class: 'btn', href: `/terrain?resort=${RID}` }, 'Open full map'));
  clear(host).append(head, frame);
  if (!hist.days.length) {
    host.append(h('p', { class: 'small muted', style: 'margin-top:12px' }, 'Day-by-day history starts with the first stored status check.'));
    return;
  }
  const a = h('div'), b = h('div');
  host.append(h('h3', { style: 'margin:18px 0 4px' }, 'Open by day'),
    h('p', { class: 'small muted', style: 'margin-bottom:8px' }, 'A run or lift counts as open on a day if any status check that day found it open.'),
    h('div', { class: 'cols2' }, a, b));
  drawOpenByDay(a, hist.days, 'trail', 'Open runs');
  drawOpenByDay(b, hist.days, 'lift', 'Open lifts');
  const names = (list) => (list.length ? list.map((x) => x.name + (x.kind === 'lift' ? ' (lift)' : '')).join(', ') : 'None');
  host.append(h('h3', { style: 'margin:18px 0 6px' }, hist.previous ? `${wdMd(hist.latest)} compared with ${wdMd(hist.previous)}` : 'Since the day before'),
    hist.previous
      ? kvRows([['Opened', names(hist.opened)], ['Closed', names(hist.closed)]])
      : h('p', { class: 'small muted' }, 'Shown once two days have been stored.'),
    h('details', { class: 'small', style: 'margin-top:12px' }, h('summary', {}, 'Table'),
      h('div', { class: 'tbl-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Day'), h('th', {}, 'Runs open'), h('th', {}, 'Lifts open'), h('th', {}, 'Status checks'))),
        h('tbody', {}, ...hist.days.slice().reverse().map((d) => h('tr', {}, h('td', {}, wdMd(d.day)), h('td', {}, `${d.trail[0]} of ${d.trail[1]}`), h('td', {}, `${d.lift[0]} of ${d.lift[1]}`), h('td', {}, String(d.polls)))))))));
}

start({
  nav: 'resorts', windowTools: true, skeleton: 'tiles',
  async render(my) {
    const data = await api('/api/resort/' + RID, P());
    if (stale(my)) return;
    const o = data.summary, r = data.resort, ch = data.change;
    const tids = await terrainIds();
    if (stale(my)) return;
    const groups = GROUPS.map((g) => (g.id === 'conditions' && tids.has(RID) ? { ...g, views: [...g.views, ['terrain', 'Terrain']] } : g));
    const want = getParam('tab'), group = groups.find((g) => g.views.some(([k]) => k === want)) || groups[0];
    const tab = group.views.some(([k]) => k === want) ? want : 'daily';
    // the arrows step through the chosen resorts (all of them when this one was opened from outside the choice)
    const pool = inScope(RID) ? scopedResorts() : META.resorts, ids = pool.map((x) => x.id), i = ids.indexOf(RID);
    const prev = pool[(i + ids.length - 1) % ids.length], next = pool[(i + 1) % ids.length];
    const ft = { base: r.base_ft, mid: r.elev_ft, top: r.top_ft }[S.level];
    setTitle(r.name, `${LEVEL_LABEL[S.level]} ${ft.toLocaleString()} ft`);
    const t = $('#ttl');
    t.prepend(h('a', { class: 'btn', href: '/resorts', 'aria-label': 'All resorts' }, icon('left'), 'Resorts'));
    t.append(ids.length < 2 ? null : h('span', { class: 'pager' }, h('a', { class: 'btn icon', href: `/resort/${prev.id}`, 'aria-label': `Previous: ${prev.name}` }, icon('left')), h('a', { class: 'btn icon', href: `/resort/${next.id}`, 'aria-label': `Next: ${next.name}` }, icon('right'))));
    const body = clear($('#body'));
    const d50 = ch.available && ch.delta ? ch.delta.p50 : null;
    body.append(h('div', { class: 'tiles' },
      tile('Median total', inch(o.total.p50), `10–90%: ${f1(o.total.p10)} to ${inch(o.total.p90)}`, d50 == null ? null : h('span', {}, deltaEl(d50), ' vs 24 h')),
      tile(`P(total ≥ ${S.TT}${IN})`, pct(o.p_total_ge), 'Window total'),
      tile(`P(any day ≥ ${S.T}${IN})`, pct(o.p_any_ge), 'At least one day in window')));
    const go = (k) => { setParam('tab', k); render(); };
    const tabs = h('div', { class: 'tabs', role: 'tablist' }, ...groups.map((g) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(g === group), onclick: () => go(g.views[0][0]) }, g.label)));
    const sub = group.views.length < 2 ? null : h('div', { class: 'seg wrap subviews', role: 'group', 'aria-label': `${group.label} view` },
      ...group.views.map(([k, label]) => h('button', { type: 'button', 'aria-pressed': String(k === tab), onclick: () => go(k) }, label)));
    const host = h('div', { class: 'chart panel' });
    body.append(...[tabs, sub, host].filter(Boolean));
    if (tab === 'daily') drawDaily(host, o, r.name);
    else if (tab === 'buildup') drawCum(host, o, r.name);
    else if (tab === 'temp') drawTemp(host, o, r.name);
    else if (tab === 'timing') {
      const members = await api('/api/members/' + RID, { start: S.start, end: S.end, threshold: S.T, orog: S.orog, level: S.level, models: modelsParam() });
      if (stale(my)) return;
      drawTiming(host, o, members, r.name);
    } else if (tab === 'snowline') await drawSnowLineTab(host);
    else if (tab === 'hrrr') await drawHrrrTab(host);
    else if (tab === 'hourly') await drawHourlyTab(host);
    else if (tab === 'models') {
      // the scenario lines (stored by the data job, one answer for every level and multiplier) and the ranked list below them
      const [sc, md] = await Promise.all([api('/api/scenarios/' + RID), api('/api/models/' + RID, { start: S.start, end: S.end, threshold: S.T, tt: S.TT, orog: S.orog, level: S.level })]);
      if (stale(my)) return;
      const lines = h('div'), rank = h('div');
      clear(host).append(h('h3', { style: 'margin-bottom:6px' }, 'Snow by model, 6 hour steps'), lines, h('h3', { style: 'margin:18px 0 6px' }, 'Window total by model'), rank);
      drawScenarios(lines, sc);
      drawModels(rank, md);
    } else if (tab === 'observed') await drawObservedTab(host);
    else if (tab === 'terrain') await drawTerrainTab(host, r.name);
    else await drawChanges(host, r.name);
  },
});
let rz = null;
addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { if (PAGE && PAGE.ready) render(); }, 200); });
