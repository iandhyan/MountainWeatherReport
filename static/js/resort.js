'use strict';
/* Resort detail: stat tiles and one view at a time. */
const RID = location.pathname.split('/').filter(Boolean).pop();
const TABS = [['daily', 'Daily'], ['hourly', 'Hourly'], ['timing', 'Timing'], ['buildup', 'Accumulation'], ['temp', 'Temperature'], ['snowline', 'Snow level'], ['hrrr', 'HRRR (48 h)'], ['models', 'Models'], ['observed', 'SNOTEL'], ['changes', 'History']];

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

start({
  nav: 'resorts', windowTools: true, skeleton: 'tiles',
  async render(my) {
    const data = await api('/api/resort/' + RID, P());
    if (stale(my)) return;
    const o = data.summary, r = data.resort, ch = data.change;
    const tab = TABS.some(([k]) => k === getParam('tab')) ? getParam('tab') : 'daily';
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
    const tabs = h('div', { class: 'tabs', role: 'tablist' }, ...TABS.map(([k, label]) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(k === tab), onclick: () => { setParam('tab', k); render(); } }, label)));
    const host = h('div', { class: 'chart panel' });
    body.append(tabs, host);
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
    else await drawChanges(host, r.name);
  },
});
let rz = null;
addEventListener('resize', () => { clearTimeout(rz); rz = setTimeout(() => { if (PAGE && PAGE.ready) render(); }, 200); });
