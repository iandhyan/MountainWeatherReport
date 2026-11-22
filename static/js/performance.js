'use strict';
/* Model performance: how each model's precipitation forecasts compared with what the SNOTEL gauges recorded, at 1, 5, 10 and 15
   days ahead. Every number is scored by the ingest job and read from one stored document (/api/performance); this file only draws.
   Models are not given identity colours (see MODEL_TONE in charts.js): the page ranks them, and one model at a time is highlighted. */
(() => {
  const WINDOWS = [['14d', '2 weeks'], ['30d', '30 days'], ['season', 'Season']];
  const WIN_TEXT = { '14d': 'the last 2 weeks', '30d': 'the last 30 days', season: 'this season' };
  const LEADS = [['1', '1 day'], ['5', '5 days'], ['10', '10 days'], ['15', '15 days']];
  const LEAD_TEXT = { 1: 'the day before', 5: '5 days ahead', 10: '10 days ahead', 15: '15 days ahead' };
  let hi = null;                                                  // the model highlighted in the line chart

  const pick = (k, ok, dflt) => { const v = getParam(k); return ok.includes(v) ? v : dflt; };
  const model = (d, id) => d.models.find((m) => m.id === id) || { id, name: id, short: id };
  const ord = (n) => ['1st', '2nd', '3rd'][n - 1] || `${n}th`;
  const dayWord = (x) => (Math.abs(x) < 0.5 ? 'on time' : `${Math.abs(x).toFixed(1)} d ${x > 0 ? 'late' : 'early'}`);
  const mean = (a) => a.reduce((x, y) => x + y, 0) / (a.length || 1);
  const row = (label, el) => h('div', { class: 'row' }, h('span', {}, label), el);

  // ---------- controls ----------
  function controls(d, lead) {
    const set = (k, v) => { setParam(k, v); render(); };
    const seg = (cls, label, opts, cur, key) => h('div', { class: cls, role: 'group', 'aria-label': label },
      ...opts.map(([v, t]) => h('button', { type: 'button', 'aria-pressed': String(cur === v), onclick: () => set(key, v) }, t)));
    const region = h('select', { 'aria-label': 'Region', onchange: (e) => set('region', e.target.value) },
      ...d.regions.map((r) => h('option', { value: r.id, selected: r.id === d.region }, r.name)));
    return h('div', { class: 'panel perf-controls' },
      row('Forecast made', seg('seg', 'How far ahead', LEADS, lead, 'lead')),
      row('Period', seg('chips', 'Time window', WINDOWS, d.window, 'window')),
      row('Where', region));
  }

  // ---------- the answer in words ----------
  function headline(d, lead, cell) {
    const ids = Object.keys(cell.models);
    if (!ids.length) {
      return h('div', { class: 'panel' }, h('div', { class: 'empty' }, h('div', { class: 't' }, 'Not enough scored days for this view yet'),
        h('p', {}, `${cell.n} of the ${d.params.min_n} station-days needed so far for forecasts made ${LEAD_TEXT[lead]}. A forecast can only be scored once its day has been observed, so the ${lead}-day view fills in ${lead} days after the first station forecasts were stored.`)));
    }
    const top = cell.ranked[0], mt = cell.models[top], avg = mean(ids.map((i) => cell.models[i].mae));
    const better = avg > 0 ? Math.round((1 - mt.mae / avg) * 100) : 0;
    const second = cell.ranked[1], p = cell.pairs && second ? cell.pairs[`${top}|${second}`] : null;
    const lead2 = second == null || p == null ? '' : p >= 0.9 ? ` It is clearly ahead of ${model(d, second).short}, the next best.`
      : p >= 0.75 ? ` It is probably ahead of ${model(d, second).short}, the next best.` : ` Its lead over ${model(d, second).short} is within the noise: with this much data they cannot be told apart.`;
    const tiles = h('div', { class: 'tiles four' },
      tile('Smallest amount error', model(d, top).short, `${mt.mae.toFixed(2)}${IN} a station-day, ${better >= 0 ? better + '% below' : -better + '% above'} the average model`),
      tile('Station-days scored', String(cell.n), `${d.stations} SNOTEL stations, forecasts made ${LEAD_TEXT[lead]}`),
      tile('Largest suggested weight', pct(Math.max(...ids.map((i) => cell.models[i].weight))), `${model(d, ids.slice().sort((a, b) => cell.models[b].weight - cell.models[a].weight)[0]).short}; equal would be ${pct(1 / ids.length)}`),
      tile('Observed through', d.through ? mdShort(d.through) : '–', `scored over ${WIN_TEXT[d.window]}`));
    return h('div', {}, tiles, h('div', { class: 'panel' },
      h('p', { class: 'perf-lead' }, `Over ${WIN_TEXT[d.window]}, for forecasts made ${LEAD_TEXT[lead]}, ${model(d, top).name} has had the smallest precipitation error against the gauges.${lead2}`),
      cell.excluded && cell.excluded.length ? h('p', { class: 'small muted' }, `${cell.excluded.map((i) => model(d, i).short).join(', ')} left out of this ranking: too few of its forecasts are stored for these days.`) : null));
  }
  const tile = (k, v, sub) => h('div', { class: 'tile' }, h('div', { class: 'k' }, k), h('div', { class: 'v' }, v), h('div', { class: 's' }, sub));

  // ---------- the scoreboard ----------
  function scoreboard(d, cell) {
    const ids = cell.ranked, maxMae = Math.max(...ids.map((i) => cell.models[i].mae), 0.01), equal = 1 / ids.length;
    const th = (t, tip) => h('th', { title: tip }, t);
    const head = h('tr', {}, h('th', {}, 'Model'),
      th('Amount error', 'Average gap between the ensemble-mean forecast and the gauge, inches of liquid per station-day. Lower is better.'),
      th('Bias', 'Total forecast precipitation divided by total observed. 1.00 is right on average; above 1 is wetter than the gauges.'),
      th('Chance score', 'Brier score for "0.25 inch or more in a day". 0 is perfect; always saying 50% scores 0.25. Lower is better.'),
      th('Storm days', 'Of the days a gauge caught 0.25 inch or more: the share the model had at 50% or more (caught). Then, of its 50%-or-more calls: the share that did not happen (false alarms).'),
      th('Timing', 'For observed storms of 0.5 inch or more: the typical gap between when the model and the gauge put the heaviest precipitation, in days, and how many storms were within a day. Needs at least 3 storms.'),
      th('Suggested weight', 'What the recent evidence supports, pulled toward equal when there is little of it. The forecasts on other pages still count every member equally.'));
    const body = h('tbody');
    ids.forEach((id, i) => {
      const m = cell.models[id], t = m.timing || {}, info = model(d, id);
      body.append(h('tr', { onpointerenter: () => highlight(id), 'data-model': id },
        h('td', {}, h('span', { class: 'perf-rank' }, String(i + 1)), h('b', {}, info.short), info.ai ? h('span', { class: 'badge' }, 'AI') : null, h('div', { class: 'small muted' }, `${m.n} station-days`)),
        h('td', {}, h('span', { class: 'perf-val' }, m.mae.toFixed(2) + IN), h('span', { class: 'perf-bar' }, h('i', { style: `width:${Math.max(3, (m.mae / maxMae) * 100)}%` }))),
        h('td', { class: 'num' }, m.bias == null ? '–' : m.bias.toFixed(2) + '×'),
        h('td', { class: 'num' }, m.brier.toFixed(3)),
        h('td', { class: 'num' }, m.pod == null ? '–' : `${pct(m.pod)} caught`, h('div', { class: 'small muted' }, m.far == null ? '' : `${pct(m.far)} false alarms`), h('div', { class: 'small muted' }, m.events ? `${m.events} storm days` : '')),
        h('td', { class: 'num' }, timingCell(t)),
        h('td', {}, h('span', { class: 'perf-val' }, pct(m.weight)), h('span', { class: 'perf-bar w' }, h('i', { style: `width:${Math.min(100, (m.weight / (equal * 2.5)) * 100)}%` }), h('u', { style: `left:${(1 / 2.5) * 100}%`, title: 'equal weight' })))));
    });
    return h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h3', { style: 'margin:0' }, 'Scoreboard'), h('span', { class: 'small muted' }, 'Best first. Hover a heading for what it means.')),
      h('div', { class: 'tbl-wrap' }, h('table', { class: 'perf-tbl' }, h('thead', {}, head), body)));
  }
  function timingCell(t) {
    if (!t || t.median_abs === undefined) return h('span', { class: 'small muted' }, t && t.events != null ? `${t.events} storms: too few` : '–');
    if (t.median_abs == null) return h('span', {}, `all ${t.events} missed`);
    return h('span', {}, `${t.median_abs.toFixed(1)} d off`, h('div', { class: 'small muted' }, `${pct(t.within1)} within a day`), h('div', { class: 'small muted' }, `${Math.abs(t.mean_err) < 0.25 ? 'no lean early or late' : 'leans ' + dayWord(t.mean_err)}${t.missed ? ', ' + t.missed + ' missed' : ''}`));
  }

  // ---------- error over time ----------
  function smooth(a, k = 7) {
    return a.map((_, i) => { const w = a.slice(Math.max(0, i - k + 1), i + 1).filter((v) => v != null); return w.length >= 2 ? mean(w) : null; });
  }
  function drawLines(host, d, lead) {
    const ser = d.series[lead];
    const ids = ser ? d.models.map((m) => m.id).filter((id) => ser.mae[id] && ser.mae[id].some((v) => v != null)) : [];
    if (!ser || ser.days.length < 4 || !ids.length) { clear(host).append(h('p', { class: 'small muted' }, 'The line appears once there are a few days of scored forecasts.')); return; }
    const sm = Object.fromEntries(ids.map((id) => [id, smooth(ser.mae[id])])), n = ser.days.length;
    const W = Math.max(300, host.clientWidth), H1 = 190, iw = W - ML - 12;
    const vmax = niceMax(Math.max(...ids.flatMap((id) => sm[id].filter((v) => v != null)), 0.05) * 1.1);
    const x = (i) => ML + (n <= 1 ? 0 : (i / (n - 1)) * iw), y = (v) => MT + H1 - (v / vmax) * H1;
    const svg = s('svg', { viewBox: `0 0 ${W} ${MT + H1 + 28}`, role: 'img', 'aria-label': `Amount error over time, forecasts made ${LEAD_TEXT[lead]}` });
    yGrid(svg, ML, iw, y, ticksFor(vmax, 3), (v) => v.toFixed(2) + IN);
    const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 64))));
    ser.days.forEach((day, i) => { if (i % step === 0) svg.append(s('text', { x: x(i), y: MT + H1 + 16, 'text-anchor': 'middle', style: 'font-size:11px' }, mdShort(day))); });
    const path = (id) => sm[id].map((v, i) => (v == null ? null : `${x(i)},${y(v)}`)).reduce((acc, p, i) => (p == null ? acc : acc + (i > 0 && sm[id][i - 1] != null ? 'L' : 'M') + p), '');
    for (const id of [...ids.filter((i) => i !== hi), ...ids.filter((i) => i === hi)]) {
      const on = id === hi;
      svg.append(s('path', { d: path(id), fill: 'none', stroke: on ? 'var(--amt)' : 'var(--axis)', 'stroke-width': on ? 2.8 : 1.3, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', opacity: on ? 1 : 0.75 }));
    }
    const hit = s('rect', { x: ML, y: MT, width: iw, height: H1, fill: 'transparent' });
    hit.addEventListener('pointermove', (e) => {
      const bb = svg.getBoundingClientRect(), px = ((e.clientX - bb.left) / bb.width) * W, i = Math.max(0, Math.min(n - 1, Math.round(((px - ML) / iw) * (n - 1))));
      const rows = ids.filter((id) => sm[id][i] != null).sort((a, b) => sm[a][i] - sm[b][i]).map((id) => [model(d, id).short, sm[id][i].toFixed(2) + IN, id === hi ? 'var(--amt)' : 'var(--axis)']);
      showTip(e.clientX, e.clientY, `${wdMd(ser.days[i])}: 7-day average error`, rows);
    });
    hit.addEventListener('pointerleave', hideTip);
    svg.append(hit);
    clear(host).append(svg);
  }
  function lineBlock(d, lead, cell) {
    const ids = Object.keys(cell.models), first = cell.ranked && cell.ranked[0];
    if (!hi || !d.models.some((m) => m.id === hi)) hi = first || (ids[0] || null);
    const host = h('div', { class: 'perf-chart chart' });
    const legend = h('div', { class: 'perf-legend', role: 'group', 'aria-label': 'Highlight a model' },
      ...d.models.map((m) => h('button', { type: 'button', 'data-model': m.id, 'aria-pressed': String(m.id === hi), onclick: () => highlight(m.id) }, m.short)));
    const block = h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h3', { style: 'margin:0' }, 'Error over time'), h('span', { class: 'small muted' }, `7-day average of the daily gap, forecasts made ${LEAD_TEXT[lead]}`)), legend, host);
    lineBlock.draw = () => drawLines(host, d, lead);
    requestAnimationFrame(lineBlock.draw);
    return block;
  }
  function highlight(id) {
    if (hi === id) return;
    hi = id;
    document.querySelectorAll('.perf-legend button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.model === id)));
    document.querySelectorAll('.perf-tbl tbody tr').forEach((r) => r.classList.toggle('hi', r.dataset.model === id));
    if (lineBlock.draw) lineBlock.draw();
  }

  // ---------- recent storms ----------
  function storms(d, lead, cell) {
    const ids = (cell.ranked && cell.ranked.length ? cell.ranked : d.models.map((m) => m.id)), evs = d.events.filter((e) => e.leads[lead]);
    if (!evs.length) return h('div', { class: 'panel' }, h('h3', { style: 'margin:0 0 6px' }, 'Recent storms'), h('p', { class: 'small muted' }, `No observed storm of 0.5${IN} or more has a forecast made ${LEAD_TEXT[lead]} stored yet.`));
    const head = h('tr', {}, h('th', {}, 'Storm'), h('th', {}, 'Gauge'), ...ids.map((id) => h('th', {}, model(d, id).short)));
    const body = h('tbody');
    for (const e of evs) {
      const per = e.leads[lead];
      body.append(h('tr', {},
        h('td', {}, e.start === e.end ? mdShort(e.start) : `${mdShort(e.start)} to ${mdShort(e.end)}`,
          h('div', { class: 'small muted', title: `The gauge recorded ${e.total.toFixed(2)}${IN} on the storm days themselves` }, `${Object.values(per)[0].obs_total.toFixed(2)}${IN} at the gauge`)),
        h('td', {}, e.name, h('div', { class: 'small muted' }, (d.regions.find((r) => r.id === e.region) || {}).name || '')),
        ...ids.map((id) => {
          const c = per[id];
          if (!c) return h('td', { class: 'small muted' }, '–');
          const missed = c.err_days == null, near = !missed && Math.abs(c.err_days) <= 1, big = c.fc_total > 1.5 * c.obs_total || c.fc_total < 0.5 * c.obs_total;
          return h('td', { class: 'perf-cell ' + (missed ? 'miss' : near && !big ? 'hit' : 'off') }, c.fc_total.toFixed(2) + IN, h('div', { class: 'small' }, missed ? 'missed' : dayWord(c.err_days)));
        })));
    }
    return h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h3', { style: 'margin:0' }, 'Recent storms'),
      h('span', { class: 'small muted' }, `What each model had for the storm and the two days either side, forecast made ${LEAD_TEXT[lead]}. Green: within a day and within a third of the amount.`)),
      h('div', { class: 'tbl-wrap' }, h('table', { class: 'perf-tbl storms' }, h('thead', {}, head), body)));
  }

  // ---------- head to head ----------
  function matrix(d, cell) {
    if (!cell.pairs || !cell.ranked || cell.ranked.length < 2) return null;
    const ids = cell.ranked;
    const head = h('tr', {}, h('th', {}), ...ids.map((id) => h('th', {}, model(d, id).short)));
    const body = h('tbody');
    for (const a of ids) {
      body.append(h('tr', {}, h('th', { scope: 'row' }, model(d, a).short), ...ids.map((b) => {
        if (a === b) return h('td', { class: 'small muted' }, '–');
        const p = cell.pairs[`${a}|${b}`];
        if (p == null) return h('td', {}, '–');
        const w = Math.round(Math.abs(p - 0.5) * 2 * 55);
        return h('td', { class: 'num', style: `background:color-mix(in srgb, ${p >= 0.5 ? 'var(--amt)' : 'var(--when)'} ${w}%, transparent)` }, pct(p));
      })));
    }
    return h('div', { class: 'panel' }, h('div', { class: 'panel-head' }, h('h3', { style: 'margin:0' }, 'Head to head'),
      h('span', { class: 'small muted' }, 'Chance the model on the left had the smaller error than the one across the top. 50% means no difference.')),
      h('div', { class: 'tbl-wrap' }, h('table', { class: 'perf-tbl matrix' }, h('thead', {}, head), body)),
      h('p', { class: 'small muted', style: 'margin:8px 0 0' }, 'Found by resampling whole days many times, because every station shares each day’s weather. A short stretch of data keeps most pairs near 50%, which is the honest answer.'));
  }

  // ---------- how to read it ----------
  function notes(d) {
    const al = d.alignment || {}, fmt = (k) => (al[k] && al[k].corr != null ? `${al[k].corr.toFixed(2)} (${al[k].n} pairs)` : al[k] && al[k].n != null ? `too few (${al[k].n})` : '–');
    return h('div', { class: 'panel' }, h('h3', { style: 'margin:0 0 8px' }, 'How to read this'),
      h('ul', { class: 'perf-notes' },
        h('li', {}, 'Each model is scored against SNOTEL gauges at the gauge itself: a forecast point is requested at every station’s own latitude, longitude and elevation. Resort totals are not used.'),
        h('li', {}, `The target is the gauge’s daily precipitation in inches of liquid, so no snow-ratio guess enters. A gauge reads to 0.1${IN} and catches less snow than falls in wind, which affects every model alike and so matters more for the error size than for the ranking.`),
        h('li', {}, 'Forecasts are kept as they stood about 1, 5, 10 and 15 days before each day (the run issued closest to that, within 12 hours), so a 10-day forecast is judged as a 10-day forecast.'),
        h('li', {}, 'Storm track is judged through where and when precipitation arrived: the region menu shows whether a model handled one part of the Rockies better than another, and the timing column shows how early or late it put each storm.'),
        h('li', {}, 'Suggested weights favour recent days (a day’s evidence halves every two weeks) and stay close to equal until there is a lot of data. They are advice: nothing on the other pages is weighted by them.')),
      h('h4', { style: 'margin:14px 0 6px' }, 'Check on the date convention'),
      h('p', { class: 'small muted', style: 'margin:0 0 6px' }, `SNOTEL stamps a daily total with one date and the stamp may belong to the day before. This view uses the setting “${d.shift === 0 ? 'the stamped day' : d.shift === -1 ? 'the day before the stamp' : 'the day after the stamp'}”. Correlation of the 1-day forecasts with the gauge when the stamp is taken to mean:`),
      kvRows([['the day before', fmt('-1')], ['the stamped day', fmt('0')], ['the day after', fmt('1')]]),
      h('p', { class: 'small muted', style: 'margin:8px 0 0' }, `${d.pairs.toLocaleString('en-US')} forecast-and-gauge pairs scored in all, from ${d.stations} stations.`));
  }

  // The gauges are scored by region, not by resort, so the chosen resorts pick the starting region: when they all lie in Utah, Wyoming
  // or Montana, that state's gauges; otherwise every station. The Where menu still overrides it.
  const scopeRegion = () => {
    const states = [...new Set(scopedResorts().map((r) => r.state))];
    return !scopeIsAll() && states.length === 1 && ['UT', 'WY', 'MT'].includes(states[0]) ? states[0].toLowerCase() : 'all';
  };
  start({
    nav: 'performance', windowTools: false, needsData: false,
    onScope() { setParam('region', null); render(); },
    async render(my) {
      const lead = pick('lead', LEADS.map((l) => l[0]), '5'), win = pick('window', WINDOWS.map((w) => w[0]), '30d'), asked = getParam('region');
      let region = (asked || scopeRegion()).slice(0, 12), d;
      try { d = await api('/api/performance', { window: win, region }); } catch (e) {
        if (asked || region === 'all' || aborted(e)) throw e;       // only the region picked for the visitor falls back; their own choice or a real failure shows
        region = 'all'; d = await api('/api/performance', { window: win, region });
      }
      if (stale(my)) return;
      const body = clear($('#body'));
      if (!d.ready) {
        setTitle('Model performance', 'Collecting data');
        body.append(h('div', { class: 'panel' }, h('div', { class: 'empty' }, h('div', { class: 't' }, 'No scores yet'),
          h('p', {}, 'Each model’s forecast for every SNOTEL station is stored as soon as the model run arrives. A forecast can only be scored once its day has been observed, so the first 1-day scores appear about two days after that starts, and the 15-day scores about two weeks after.'),
          kvRows([['Stations with a forecast point', String(d.stations)]]))));
        return;
      }
      setTitle('Model performance', `Forecasts against SNOTEL gauges${d.through ? ', observed through ' + mdShort(d.through) : ''}`);
      const cell = d.cells[lead];
      body.append(controls(d, lead), h('div', { style: 'height:12px' }), headline(d, lead, cell));
      if (Object.keys(cell.models).length) {
        body.append(h('div', { style: 'height:12px' }), scoreboard(d, cell), h('div', { style: 'height:12px' }), lineBlock(d, lead, cell));
      }
      body.append(h('div', { style: 'height:12px' }), storms(d, lead, cell));
      const mx = matrix(d, cell);
      if (mx) body.append(h('div', { style: 'height:12px' }), mx);
      body.append(h('div', { style: 'height:12px' }), notes(d));
      document.querySelectorAll('.perf-tbl tbody tr').forEach((r) => r.classList.toggle('hi', r.dataset.model === hi));
      let t = null;
      addEventListener('resize', () => { clearTimeout(t); t = setTimeout(() => lineBlock.draw && lineBlock.draw(), 200); }, { once: true });
    },
  });
})();
