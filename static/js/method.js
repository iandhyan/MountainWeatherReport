'use strict';
/* Method: how the numbers are built, computed from the live data. Tabs: Aggregation, Worked example, Sources and status. */
const MTABS = [['double', 'Aggregation'], ['run', 'Worked example'], ['data', 'Sources and status']];
const locName = (id) => ((META.resorts.concat(META.points)).find((r) => r.id === id) || {}).name || id;
const tbl = (head, rows, opts = {}) => h('div', { class: 'tbl-wrap' }, h('table', { class: opts.cls }, h('thead', {}, ...head), h('tbody', {}, ...rows)), opts.after || null);
const th = (...c) => h('tr', {}, ...c.map((x) => h('th', Array.isArray(x) ? { colspan: x[1] } : {}, Array.isArray(x) ? x[0] : x)));
const tr = (...c) => h('tr', {}, ...c.map((x) => h('td', {}, x)));
const kb = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB';
const panel = (title, ...kids) => h('div', { class: 'panel' }, h('h3', { style: 'margin-bottom:8px' }, title), ...kids);
const diff = (text) => h('span', { class: 'small' }, ' ', text);
const dlt = (v, unit) => `Δ ${signed(Math.abs(v) < 0.05 ? 0 : v, unit)}`;

function paneDouble(au, o) {
  const T = `${S.T}${IN}`;
  const order = Object.keys(au.naive).sort((x, y) => o.resorts[y].total.p50 - o.resorts[x].total.p50);
  const rows = order.map((id) => {
    const n = au.naive[id];
    return tr(h('b', {}, resortName(id)),
      inch(n.sum_daily_median), h('span', {}, inch(n.median_total), diff(dlt(n.median_total - n.sum_daily_median, IN))),
      inch(n.sum_daily_mean), h('span', {}, inch(n.mean_total), diff(dlt(n.mean_total - n.sum_daily_mean, IN))),
      pct(n.sum_daily_p), h('span', {}, pct(n.p_any), diff(dlt((n.p_any - n.sum_daily_p) * 100, ' pts'))));
  });
  const t1 = tbl([th('', ['Median', 2], ['Mean', 2], ['Probability', 2]),
    th('Resort', 'Sum of daily values', 'Window result', 'Sum of daily values', 'Window result', `Sum of daily P(≥ ${T})`, `P(any day ≥ ${T})`)], rows);
  return h('div', { class: 'cols2', style: 'grid-template-columns:minmax(0,1fr)' },
    panel('Daily values summed vs window result',
      h('p', { class: 'small', style: 'margin-bottom:10px;max-width:78ch' }, 'Each statistic is computed across ensemble members on the window total, not by adding daily statistics. Means are additive across days. Medians and probabilities are not, so summing them gives a different number. Δ is the window result minus the sum.'),
      t1));
}

async function paneRun() {
  const rid = META.resorts.some((r) => r.id === getParam('r')) ? getParam('r') : 'arapahoe-basin';
  const dayQ = getParam('day');
  const [au, ex] = await Promise.all([api('/api/audit', P()), api('/api/example/' + rid, { orog: S.orog, ...(dayQ ? { day: dayQ } : {}) })]);
  const f = au.formula;
  const selR = h('select', { 'aria-label': 'Resort', onchange: (e) => { setParam('r', e.target.value); setParam('day', null); render(); } }, ...META.resorts.map((r) => h('option', { value: r.id, selected: r.id === rid }, r.name)));
  const selD = h('select', { 'aria-label': 'Day', onchange: (e) => { setParam('day', e.target.value); render(); } }, ...Array.from({ length: META.horizon }, (_, i) => h('option', { value: i + 1, selected: i + 1 === ex.day }, wdMd(dates()[i]))));
  const rows = ex.rows.filter((r) => r.precip_in > 0 || r.snow_in > 0).map((r) => tr(r.time, Math.round(r.temp_f) + '°F', r.precip_in.toFixed(3) + IN, r.snow_gate ? 'Yes' : 'No', r.ratio.toFixed(1) + ':1', r.snow_in.toFixed(2) + IN));
  if (!rows.length) rows.push(tr('No precipitation', '', '', '', '', ''));
  rows.push(h('tr', { class: 'sum' }, ...['Day total', '', ex.totals.precip_in.toFixed(3) + IN, ex.totals.eligible_in.toFixed(3) + IN, '', ex.totals.snow_in.toFixed(2) + IN].map((x) => h('td', {}, x))));
  return h('div', { class: 'cols2', style: 'grid-template-columns:minmax(0,1fr)' },
    h('div', { class: 'formula' }, h('div', {}, `snow = liquid × ratio × multiplier, only when temp ≤ ${f.snow_max_temp_f}°F`), h('div', {}, `ratio = clamp(${f.ratio_base} + ${f.ratio_slope} × (${f.ratio_ref_f} − temp), ${f.ratio_min}, ${f.ratio_max})`)),
    h('p', { class: 'small muted' }, `Rain or mix is the liquid that was not cold enough to fall as snow, in inches of water, with no ratio or multiplier. Freezing rain and ice are not forecast: surface temperature and precipitation cannot tell them apart.`),
    h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('div', { class: 'field' }, selR, selD),h('span', { class: 'small' }, `${ex.model} member ${ex.member}. Member total ${inch(ex.member_total_in)}, ensemble median ${inch(ex.median_total_in)}, multiplier ${S.orog.toFixed(1)}×`)),
      tbl([th('Hour ending', 'Temp', 'Liquid', 'Cold enough', 'Ratio', 'Snow')], rows)));
}

async function paneData(au) {
  const st = await api('/api/status', { detail: 1 }), a = st.archive, u = st.usage, ing = st.ingest;
  const perRow = a.rows ? a.bytes / a.rows : 0, perDay = perRow * (META.resorts.length + META.points.length) * 8;
  const cells = au.audit.cell_groups.map((g) => tr(g.map(locName).join(', '), String(g.length)));
  const recent = st.recent.map((r) => tr(fmtClock(r.ts), r.kind, r.label || '', r.status == null ? '' : String(r.status)));
  return h('div', { class: 'cols2' },
    panel('Archive', kvRows([
      ['Runs stored', META.models.map((m) => `${a.runs[m.id] || 0} ${m.short}`).join(', ')],
      ['Rows', String(a.rows)], ['Size', kb(a.bytes)],
      ['First run', a.first_init ? fmtRun(a.first_init) : '–'],
      ['Growth', `About ${kb(perDay)} per day`],
      ['Next check', ing.next_check ? fmtClock(ing.next_check) : '–'],
      ['Rate-limit cooldown', ing.cooldown_s ? `${ing.cooldown_s} s` : 'None']])),
    panel('API usage (24 h)', kvRows([
      ['Forecast calls', `${u.forecast} (${u.total_forecast} total)`],
      ['Run-time file reads', String(u.meta)], ['SNOTEL calls', String(u.snotel)], ['Errors', String(u.error)]]),
      h('div', { style: 'margin-top:10px' }, tbl([th('Time', 'Kind', 'Detail', 'Status')], recent, { cls: 'txt' }))),
    panel('Models', tbl([th('Model', 'Members', 'Run', 'Fetched')], META.models.map((m) => { const r = st.runs[m.id]; return tr(h('b', {}, m.name), String(m.members), r ? fmtRun(r.init_utc) : '–', r ? ago(Date.now() / 1000 - r.fetched_at) : '–'); }))),
    panel('SNOTEL', kvRows(snotelRows(st.snotel)), h('p', { class: 'small muted', style: 'margin:10px 0 0' }, 'The gauges are also used to score each model: ', h('a', { href: '/performance' }, 'see model performance'), '.')),
    panel('HRRR', kvRows([
      ['Status', !st.hrrr.on ? 'Off' : st.hrrr.state === 'fetching' ? `Downloading ${st.hrrr.progress.done} of ${st.hrrr.progress.total}` : st.hrrr.error ? 'Error' : st.hrrr.state],
      ['Runs stored', String(st.hrrr.runs)], ['Latest run', st.hrrr.last_init ? fmtRun(st.hrrr.last_init) : '–'],
      ['Last error', st.hrrr.error || 'None'], ['Next check', st.hrrr.next_check ? fmtClock(st.hrrr.next_check) : '–']])),
    panel('Grid cells', tbl([th('Locations sharing a 25 km cell', 'Count')], cells)));
}

start({
  nav: 'method', windowTools: true, scope: false,
  async render(my) {
    const tab = MTABS.some(([k]) => k === getParam('tab')) ? getParam('tab') : 'double';
    setTitle('How it works', winLabel());
    const body = clear($('#body'));
    body.append(h('div', { class: 'tabs', role: 'tablist' }, ...MTABS.map(([k, l]) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(k === tab), onclick: () => { setParam('tab', k); render(); } }, l))));
    const host = h('div'); body.append(host);
    let pane;
    if (tab === 'double') { const [au, o] = await Promise.all([api('/api/audit', P()), api('/api/outlook', P())]); pane = paneDouble(au, o); }
    else if (tab === 'run') pane = await paneRun();
    else pane = await paneData(await api('/api/audit', P()));
    if (stale(my)) return;
    host.append(pane);
  },
});

// label/value pairs for the SNOTEL panel; the status text is what the server last reported, not a guess
function snotelRows(sn) {
  return [['Status', !sn.on ? 'Off' : sn.error ? 'Unreachable' : sn.last_ok ? 'OK' : 'Not fetched yet'],
    ['Last error', sn.error || 'None'], ['Stations assigned', String(sn.stations)], ['Rows stored', String(sn.rows)],
    ['Days stored', sn.first ? `${sn.first} to ${sn.last}` : 'None'], ['Next attempt', sn.next_try ? fmtClock(sn.next_try) : '–']];
}
