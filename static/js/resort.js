'use strict';
/* Resort detail: stat tiles and one view at a time. */
const RID = location.pathname.split('/').filter(Boolean).pop();
// Up to five top tabs, each a group of views; the less-used views sit one click deeper in the group's own switch.
// ?tab= holds a VIEW id (unchanged from when every view was a tab), so old links such as ?tab=changes still open the right view.
const GROUPS = [
  { id: 'snow', label: 'Snow', views: [['daily', 'Daily'], ['buildup', 'Accumulation'], ['timing', 'Timing']] },
  { id: 'hourly', label: 'Hourly', views: [['hourly', 'Hourly'], ['hrrr', 'HRRR (48 h)']] },
  { id: 'temp', label: 'Temperature', views: [['temp', 'Highs and lows'], ['snowline', 'Snow level']] },
  { id: 'models', label: 'Models', views: [['models', 'By model'], ['changes', 'Forecast history']] },
];
// Conditions (the open runs and lifts) exists only for resorts on the Terrain page, and it is that one view with no switch
const CONDITIONS = { id: 'conditions', label: 'Open terrain', views: [['terrain', 'Terrain']] };

// The resort's own snow report (stored by the data job from the resort's feed; `report` is null for a resort whose feed has none).
// Shown as the resort says it, in whole numbers, with who said it and when. Nothing here is ours or interpreted.
async function snowReport() {
  try { return await api('/api/snowreport/' + RID); } catch (e) {
    if (aborted(e) || e.loading || e.paused) throw e;                   // a missing report is not worth a failed page
    return null;
  }
}
const AREA_LABEL = { base: 'Base area', mid: 'Mid-mountain', summit: 'Summit' };
const rin = (v) => (v == null ? '–' : (Number.isInteger(v) ? String(v) : f1(v)) + IN);
function drawReported(rep, name) {
  const R = rep && rep.report;
  if (!R) return null;
  const head = R.areas[R.headline] || {}, area = AREA_LABEL[R.headline] || '';
  const fromAll = (k) => (R.all[k] != null ? R.all[k] : head[k]);
  const whole = R.all.new24_in != null ? 'Whole mountain' : area;
  const asOf = R.reported ? `Updated ${fmtRun(R.reported)} (${ago(Date.now() / 1000 - R.reported)})` : 'Update time not given';
  const making = R.snowmaking ? `Snowmaking on${R.making_trails ? `, ${R.making_trails} trails` : ''}` : null;
  const names = Object.keys(R.areas);
  const differ = names.length > 1 && names.some((n) => ['base_in', 'new24_in', 'new48_in', 'new7d_in'].some((k) => R.areas[n][k] !== R.areas[names[0]][k]));
  return h('section', { class: 'reported', 'aria-label': 'Snow reported by the resort' },
    h('div', { class: 'rep-head' }, h('h2', {}, `Reported by ${name}`), h('span', { class: 'small muted' }, [asOf, making].filter(Boolean).join(' · '))),
    h('div', { class: 'tiles five' },
      tile('New snow, 24 h', rin(fromAll('new24_in')), whole),
      tile('New snow, 48 h', rin(fromAll('new48_in')), whole),
      tile('New snow, 7 days', rin(fromAll('new7d_in')), whole),
      tile('Base depth', rin(head.base_in ?? R.all.base_in), [area, R.conditions].filter(Boolean).join(' · ')),
      tile('Season total', rin(R.season_in), 'This season')),
    differ ? h('details', { class: 'small' }, h('summary', {}, 'By area'),
      h('div', { class: 'tbl-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, ...['Area', 'Base depth', '24 h', '48 h', '7 days'].map((t) => h('th', {}, t)))),
        h('tbody', {}, ...names.map((n) => h('tr', {}, h('td', {}, AREA_LABEL[n]), ...['base_in', 'new24_in', 'new48_in', 'new7d_in'].map((k) => h('td', {}, rin(R.areas[n][k]))))))))) : null);
}

// The resort's open terrain at a glance, above the forecast: runs and lifts open now, and what newly opened or closed in the last week.
// From the terrain job's stored digest (shared with Outlook); null for a resort without a terrain feed or before the job has run.
const TERRAIN_NEW_DAYS = 7, TERRAIN_NEW_SHOWN = 4;
function drawTerrainNow(dg, name) {
  const row = dg && dg.resorts.find((r) => r.id === RID);
  if (!row) return null;
  const now = Date.now() / 1000, events = dg.events.filter((e) => e.id === RID && now - e.t < TERRAIN_NEW_DAYS * 86400);
  const lastUp = events.find((e) => e.on && (e.on.trail || e.on.lift));
  const lo = !!row.lifts_only;
  const tiles = [
    lo ? null : tile('Runs open', `${row.trail[0]} of ${row.trail[1]}`, row.trail[0] ? 'Open now' : 'None open'),
    tile('Lifts open', `${row.lift[0]} of ${row.lift[1]}`, row.lift[0] ? 'Open now' : 'None open'),
    lastUp ? tile('Last opened', kindCounts(lastUp.on), eventDay(lastUp.day))
      : justStarted(row, TERRAIN_NEW_DAYS) ? tile('Last opened', 'Not known yet', `Status recording started ${sinceDay(row.since)}`)
        : tile('Last opened', 'Nothing new', `In the last ${TERRAIN_NEW_DAYS} days`)].filter(Boolean);
  return h('section', { class: 'reported terrain-now', 'aria-label': `Open terrain at ${name}` },
    h('div', { class: 'rep-head' }, h('h2', {}, 'Open terrain'), h('span', { class: 'small muted' }, `Checked ${ago(now - row.checked)}${lo ? ' · lift status only, the resort publishes no run status' : ''}`),
      h('a', { class: 'small', href: `/resort/${RID}?tab=terrain` }, 'Map and history')),
    h('div', { class: 'tiles' + (tiles.length === 2 ? ' two' : '') }, ...tiles),
    events.length ? h('div', { class: 'to-new' }, h('h3', { class: 'sub-h first' }, 'New terrain'), ...events.slice(0, TERRAIN_NEW_SHOWN).map((e) => terrainEvent(e, false))) : null);
}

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

// ---------- Terrain (only resorts on the Terrain page): the map in a frame, open runs and lifts by day, and what changed ----------
let TERRAIN_LO = new Set();                                // those of them whose feed has lifts and no runs (Aspen Snowmass)
let TERRAIN_IDS = null;                                    // ids from /api/terrain (static on the server, asked once per page)
async function terrainIds() {
  if (!TERRAIN_IDS) { try { const list = (await api('/api/terrain')).resorts; TERRAIN_IDS = new Set(list.map((r) => r.id)); TERRAIN_LO = new Set(list.filter((r) => r.lifts_only).map((r) => r.id)); } catch { TERRAIN_IDS = new Set(); } }
  return TERRAIN_IDS;
}

// one count per day, one series, bars from zero (trails and lifts differ ~8x, so each gets its own chart, never two y-scales)
function drawOpenByDay(host, days, kind, label) {
  const N = days.length, W = Math.max(260, host.clientWidth), IH2 = 140, mr = 8, iw = W - ML - mr, bw = iw / N;
  const ymax = niceMax(Math.max(1, ...days.map((d) => d[kind][0])) * 1.1), total = ([...days].reverse().find((d) => d[kind][1]) || { [kind]: [0, 0] })[kind][1];   // a day with only night polls has no lift count: take the newest day that has one; scaled to what was open: early season is a few runs of ~170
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
    showTip(e.clientX, e.clientY, wdMd(d.day), [[label, d[kind][1] ? `${d[kind][0]} of ${d[kind][1]}` : 'no daytime check'], ['Status checks', String(d.polls)]]);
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
  const lo = TERRAIN_LO.has(RID);                          // lifts only: no run has a status, so no runs chart, column or list
  const a = h('div'), b = h('div');
  host.append(h('h3', { style: 'margin:18px 0 4px' }, 'Open by day'),
    h('p', { class: 'small muted', style: 'margin-bottom:8px' }, `A ${lo ? 'lift' : 'run or lift'} counts as open on a day if any status check that day found it open.${lo ? ' Aspen Snowmass publishes lift status only, not run status.' : ''}`),
    lo ? b : h('div', { class: 'cols2' }, a, b));
  if (!lo) drawOpenByDay(a, hist.days, 'trail', 'Open runs');
  drawOpenByDay(b, hist.days, 'lift', 'Open lifts');
  const names = (list) => (list.length ? list.map((x) => x.name + (x.kind === 'lift' ? ' (lift)' : '')).join(', ') : 'None');
  host.append(h('h3', { style: 'margin:18px 0 6px' }, hist.previous ? `${wdMd(hist.latest)} compared with ${wdMd(hist.previous)}` : 'Since the day before'),
    hist.previous
      ? kvRows([['Opened', names(hist.opened)], ['Closed', hist.complete ? names(hist.closed) : 'Listed once the day is over']])
      : h('p', { class: 'small muted' }, hist.days.length === 1
        ? `We started recording this resort’s status ${sinceDay(hist.days[0].day)}. The comparison shows from the second day.`
        : 'Shown once two days have been stored.'),
    h('details', { class: 'small', style: 'margin-top:12px' }, h('summary', {}, 'Table'),
      h('div', { class: 'tbl-wrap' }, h('table', {}, h('thead', {}, h('tr', {}, h('th', {}, 'Day'), lo ? null : h('th', {}, 'Runs open'), h('th', {}, 'Lifts open'), h('th', {}, 'Status checks'))),
        h('tbody', {}, ...hist.days.slice().reverse().map((d) => h('tr', {}, h('td', {}, wdMd(d.day)), lo ? null : h('td', {}, `${d.trail[0]} of ${d.trail[1]}`), h('td', {}, d.lift[1] ? `${d.lift[0]} of ${d.lift[1]}` : '–'), h('td', {}, String(d.polls)))))))));
}

// ---------- resort switcher: the title is a button that opens the list of resorts, so you can jump straight to another one ----------
let RSW_OFF = null;                                        // removes the last switcher's document listeners (the page re-renders often)
function resortSwitcher(h1, pool) {
  const tab = getParam('tab'), href = (id) => `/resort/${id}${tab ? '?tab=' + encodeURIComponent(tab) : ''}`, stateOf = (r) => r.state || 'CO';
  const btn = h('button', { type: 'button', class: 'rsw-btn', 'aria-expanded': 'false', 'aria-controls': 'rsw-pop', 'aria-label': `${h1.textContent}: choose another resort` }, stateTab(RID), h1.textContent);
  const find = h('input', { type: 'search', class: 'rsw-find', placeholder: 'Find a resort', 'aria-label': 'Find a resort', autocomplete: 'off' });
  const body = h('div');
  const pop = h('div', { class: 'rsw-pop', id: 'rsw-pop', hidden: true }, find, body);
  let medians = null;
  const draw = () => {
    const q = find.value.trim().toLowerCase(), list = pool.filter((r) => !q || r.name.toLowerCase().includes(q));
    clear(body);
    if (!list.length) { body.append(h('div', { class: 'rsw-none' }, 'No resort matches')); return; }
    for (const st of Object.keys(STATE_NAME).filter((k) => list.some((r) => stateOf(r) === k))) {
      body.append(h('div', { class: 'rsw-grp' }, STATE_NAME[st]));
      for (const r of list.filter((x) => stateOf(x) === st).sort((a, b) => a.name.localeCompare(b.name))) {
        body.append(h('a', { class: 'rsw-item', href: href(r.id), 'aria-current': r.id === RID ? 'true' : false }, r.name, medians && medians[r.id] != null ? h('small', {}, `${inch(medians[r.id])} median`) : null));
      }
    }
  };
  const close = () => { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  const open = () => {
    pop.hidden = false; btn.setAttribute('aria-expanded', 'true'); find.value = ''; draw();
    const cur = pop.querySelector('[aria-current="true"]'); if (cur) cur.scrollIntoView({ block: 'center' });
    if (!matchMedia('(pointer: coarse)').matches) find.focus();
    if (!medians) api('/api/outlook', P()).then((o) => { medians = Object.fromEntries(Object.entries(o.resorts).map(([id, v]) => [id, v.total.p50])); if (!pop.hidden) draw(); }).catch(() => {});
  };
  btn.addEventListener('click', () => (pop.hidden ? open() : close()));
  find.addEventListener('input', draw);
  pop.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const items = [find, ...pop.querySelectorAll('.rsw-item')], i = items.indexOf(document.activeElement), n = items[Math.max(0, Math.min(items.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)))];
    if (n) { n.focus(); e.preventDefault(); }
  });
  const away = (e) => { if (!pop.hidden && !wrap.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === 'Escape' && !pop.hidden) { close(); btn.focus(); } };
  if (RSW_OFF) RSW_OFF();
  document.addEventListener('click', away); document.addEventListener('keydown', esc);
  RSW_OFF = () => { document.removeEventListener('click', away); document.removeEventListener('keydown', esc); };
  h1.replaceChildren(btn);
  const wrap = h('div', { class: 'rsw' });
  h1.replaceWith(wrap);
  wrap.append(h1, pop);
}

start({
  nav: 'resorts', windowTools: true, skeleton: 'tiles',
  async render(my) {
    const [data, rep, dg] = await Promise.all([api('/api/resort/' + RID, P()), snowReport(), terrainDigest()]);
    if (stale(my)) return;
    const o = data.summary, r = data.resort, ch = data.change;
    CLOCK_TZ = r.tz || TZ;                   // times on this page are the resort's own
    updateChip();
    const tids = await terrainIds();
    if (stale(my)) return;
    const groups = tids.has(RID) ? [...GROUPS, CONDITIONS] : GROUPS;
    const want = getParam('tab'), group = groups.find((g) => g.views.some(([k]) => k === want)) || groups[0];
    const tab = group.views.some(([k]) => k === want) ? want : 'daily';
    // the arrows step through the chosen resorts (all of them when this one was opened from outside the choice)
    const pool = inScope(RID) ? scopedResorts() : META.resorts, ids = pool.map((x) => x.id), i = ids.indexOf(RID);
    const prev = pool[(i + ids.length - 1) % ids.length], next = pool[(i + 1) % ids.length];
    const ft = { base: r.base_ft, mid: r.elev_ft, top: r.top_ft }[S.level];
    setTitle(r.name, `${LEVEL_LABEL[S.level]} ${ft.toLocaleString()} ft`, `${r.name} snow forecast and open terrain · Rope Drop Report`);
    const t = $('#ttl');
    t.prepend(h('a', { class: 'btn', href: '/resorts', 'aria-label': 'All resorts' }, icon('left'), 'Resorts'));
    resortSwitcher(t.querySelector('h1'), pool);
    t.append(ids.length < 2 ? null : h('span', { class: 'pager' }, h('a', { class: 'btn icon', href: `/resort/${prev.id}`, 'aria-label': `Previous: ${prev.name}` }, icon('left')), h('a', { class: 'btn icon', href: `/resort/${next.id}`, 'aria-label': `Next: ${next.name}` }, icon('right'))));
    const body = clear($('#body'));
    const d50 = ch.available && ch.delta ? ch.delta.p50 : null;
    const reported = drawReported(rep, r.name);                    // null for a resort whose feed publishes no snow report
    if (reported) body.append(reported);
    const nowOpen = drawTerrainNow(dg, r.name);                  // null for a resort with no terrain feed
    if (nowOpen) body.append(nowOpen);
    const wet = o.rain && o.rain.p_any >= 0.1;          // a fourth tile only when rain or mix is worth saying
    body.append(h('div', { class: wet ? 'tiles four' : 'tiles' },
      tile('Median snowfall', inch(o.total.p50), `10–90%: ${f1(o.total.p10)} to ${inch(o.total.p90)}`, d50 == null ? null : h('span', {}, deltaEl(d50), ' vs 24 h')),
      tile(`Chance of ${S.TT}${IN} or more`, pct(o.p_total_ge), 'Window total'),
      tile(`Chance of a ${S.T}${IN}+ day`, pct(o.p_any_ge), 'At least one day in the window'),
      wet ? tile('Chance of rain or mix', pct(o.rain.p_any), `${o.rain.min_in}${IN} of water or more; median ${o.rain.total.p50.toFixed(1)}${IN}`) : null));
    const go = (k) => { setParam('tab', k); render(); };
    const tabs = h('div', { class: 'tabs', role: 'tablist' }, ...groups.map((g) => h('button', { type: 'button', role: 'tab', 'aria-selected': String(g === group), onclick: () => go(g.views[0][0]) }, g.label)));
    const sub = group.views.length < 2 ? null : h('div', { class: 'seg wrap subviews', role: 'group', 'aria-label': `${group.label} view` },
      ...group.views.map(([k, label]) => h('button', { type: 'button', 'aria-pressed': String(k === tab), onclick: () => go(k) }, label)));
    const host = h('div', { class: 'chart panel' });
    body.append(...[tabs, sub, host].filter(Boolean));
    if (tab === 'daily') { drawDaily(host, o, r.name); drawRain(host, o.rain, r.name); }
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
    } else if (tab === 'terrain') await drawTerrainTab(host, r.name);
    else await drawChanges(host, r.name);
  },
});
onWidthChange(() => { if (PAGE && PAGE.ready) render(); });
