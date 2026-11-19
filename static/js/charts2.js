'use strict';
/* More charts: snow line, per-model comparison, SNOTEL observations. Uses the helpers in charts.js. */

// ---------- Snow line: rain/snow elevation every day (median line, 25 to 75% band), precipitation chance behind it ----------
function drawSnowLine(host, data) {
  const N = dates().length, a = data.start - 1, b = data.end - 1, L = data.levels;
  const W = Math.max(300, host.clientWidth), iw = W - ML - 96, bw = iw / N;
  const vals = data.days.flatMap((d) => [d.p25, d.p75]).filter((v) => v != null);
  const lo = Math.floor(Math.min(...vals, L.base.ft - 400) / 1000) * 1000, hi = Math.ceil(Math.max(...vals, L.top.ft + 400) / 1000) * 1000;
  const y = (v) => MT + IH - ((v - lo) / (hi - lo)) * IH, xAt = (j) => ML + (j + 0.5) * bw;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': `Snow level by day for ${data.name}` });

  // precipitation chance: one shaded column per day, same color as the band's day (green on snow chance days, gray otherwise), darker = more runs with precipitation
  data.days.forEach((d, j) => {
    svg.append(s('rect', { x: ML + j * bw, y: MT, width: bw, height: IH, fill: d.snow_day ? 'var(--amt)' : 'var(--muted)', opacity: 0.04 + 0.3 * d.wet }));
  });
  for (let t = lo; t <= hi; t += 1000) {
    svg.append(s('line', { x1: ML, x2: ML + iw, y1: y(t), y2: y(t), class: t === lo ? 'axis' : 'grid' }));
    svg.append(s('text', { x: ML - 8, y: y(t) + 4, 'text-anchor': 'end' }, t.toLocaleString()));
  }
  const bands = [];
  for (let d = 0; d < N; d++) { const r = s('rect', { x: ML + d * bw, y: MT, width: bw, height: IH, class: 'colband' }); bands.push(r); svg.append(r); }
  for (const [k, nm] of [['top', 'Summit'], ['mid', 'Mid'], ['base', 'Base']]) {
    svg.append(s('line', { x1: ML, x2: ML + iw, y1: y(L[k].ft), y2: y(L[k].ft), stroke: 'var(--muted)', 'stroke-width': 1.25 }));
    svg.append(s('text', { x: ML + iw + 8, y: y(L[k].ft) + 4, class: 'ink' }, `${nm} ${L[k].ft.toLocaleString()}`));
  }

  // One band and one median line across every day. Each day's stretch is green when it is a snow chance day (a 25%+
  // chance of 1 inch or more) and gray otherwise; the stretch past the common horizon (fewer models) is lighter.
  const have = data.days.map((d, j) => [d, j]).filter(([d]) => d.p50 != null);
  const snowy = (d) => d.snow_day;
  if (have.length > 1) {
    const grad = (id, onColor, onOp, offColor, offOp) => {
      const g = s('linearGradient', { id, gradientUnits: 'userSpaceOnUse', x1: ML, x2: ML + iw, y1: 0, y2: 0 });
      data.days.forEach((d, j) => {
        const style = `stop-color:${snowy(d) ? onColor : offColor};stop-opacity:${(snowy(d) ? onOp : offOp) * (d.partial ? 0.5 : 1)}`;
        g.append(s('stop', { offset: j / N, style }), s('stop', { offset: (j + 1) / N, style }));
      });
      return g;
    };
    svg.append(s('defs', {}, grad('slBand', 'var(--r2)', 0.8, 'var(--muted)', 0.3), grad('slLine', 'var(--r5)', 1, 'var(--muted)', 1)));
    const up = have.map(([d, j]) => `${xAt(j)},${y(d.p75)}`), down = [...have].reverse().map(([d, j]) => `${xAt(j)},${y(d.p25)}`);
    svg.append(s('polygon', { points: [...up, ...down].join(' '), fill: 'url(#slBand)' }));
    svg.append(s('polyline', { points: have.map(([d, j]) => `${xAt(j)},${y(d.p50)}`).join(' '), fill: 'none', stroke: 'url(#slLine)', 'stroke-width': 3, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  }
  for (const [d, j] of have) svg.append(s('circle', { cx: xAt(j), cy: y(d.p50), r: 3.5, fill: snowy(d) ? 'var(--r5)' : 'var(--muted)', stroke: 'var(--page)', 'stroke-width': 1.5, opacity: d.partial ? 0.6 : 1 }));
  for (let j = 0; j < N; j++) {
    const d = data.days[j];
    if (j >= a && j <= b) svg.append(s('text', { x: xAt(j), y: MT + IH - 6, 'text-anchor': 'middle', style: 'font-size:10px', class: 'ink2' }, pct(d.wet)));
  }
  dayAxis(svg, ML, iw, N, MT + IH);

  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, j = Math.max(0, Math.min(N - 1, Math.floor((x - ML) / bw))), d = data.days[j];
    bands.forEach((r, i) => r.classList.toggle('on', i === j));
    const ft = (v) => (v == null ? '–' : `${Math.round(v).toLocaleString()} ft`);
    showTip(e.clientX, e.clientY, wdMd(d.date) + (d.partial ? ' (fewer models)' : ''), [
      ['Median', ft(d.p50), 'var(--r5)'], ['25–75%', `${ft(d.p25)} to ${ft(d.p75)}`, 'var(--r2)'],
      [`P(snow ≥ ${data.snow_day_in}${IN})`, pct(d.p_snow)], ['P(precipitation)', pct(d.wet)], ...(d.wet_p50 == null ? [] : [['Median while precipitating', ft(d.wet_p50)]])]);
  });
  hit.addEventListener('pointerleave', () => { bands.forEach((r) => r.classList.remove('on')); hideTip(); });
  svg.append(hit);
  clear(host).append(legendRow(
    legendItem('line', 'Median snow level (snow above, rain below)', 'var(--r5)'), legendItem('box', `25–75% range, snow day (≥ ${Math.round(data.snow_day_chance * 100)}% of members reach ${data.snow_day_in}${IN})`, 'var(--r2)'), legendItem('wash', '25–75% range, other days', 'var(--muted)'),
    h('span', {}, 'Background: probability of precipitation'), legendItem('line', 'Base, mid and summit elevation', 'var(--muted)')), svg);
}

// ---------- Models: each model on its own ----------
function drawModels(host, data) {
  const groups = (data.groups || []).map((g) => ({ name: g.label, short: g.label, members: g.members, total: g.total, p_total_ge: g.p_total_ge, init_utc: null, group: true, note: g.models.join(' + ') }));
  const rows = [...data.models, ...groups, { name: 'All models', short: 'All', members: data.all.members, total: data.all.total, p_total_ge: data.all.p_total_ge, init_utc: null, all: true }];
  const max = niceMax(Math.max(...rows.map((r) => r.total.p90 || 0)));
  const cols = 'grid-template-columns:minmax(110px,1.2fr) minmax(90px,2fr) 56px 58px 96px';
  clear(host).append(h('div', { class: 'rank-head', style: cols }, h('span', {}, 'Model'), h('span', {}, '10–90% range'), h('span', {}, 'Median'), h('span', {}, `≥${S.TT}${IN}`), h('span', {}, 'Run')));
  for (const r of rows) {
    const t = r.total, none = t.p50 == null, L = ((t.p10 || 0) / max) * 100, W = (((t.p90 || 0) - (t.p10 || 0)) / max) * 100, M = ((t.p50 || 0) / max) * 100;
    const tag = r.ai ? 'AI' : '';
    host.append(h('div', {
      class: 'rank-row', style: cols + (r.all || r.group ? ';background:var(--band)' : ''),
      onpointermove: (e) => showTip(e.clientX, e.clientY, r.name, none ? [['Window', `Data ends after day ${r.covers_days || 0}`]] : [['Median', inch(t.p50)], ['Mean', inch(t.mean)], ['10–90% range', `${f1(t.p10)} to ${inch(t.p90)}`], [`P(total ≥ ${S.TT}${IN})`, pct(r.p_total_ge)], ['Members', String(r.members)]]),
      onpointerleave: hideTip,
    },
    h('span', { class: 'nm' }, r.name, h('small', {}, r.note ? r.note : `${r.members} members${tag ? ', ' + tag : ''}`)),
    none ? h('span', { class: 'rb small muted' }, r.covers_days != null ? `Data ends after day ${r.covers_days}` : 'No data for this window')
      : h('span', { class: 'rb' }, h('i', { class: 'range', style: `left:${L}%;width:${Math.max(W, 1.2)}%` }), h('i', { class: 'dot', style: `left:${M}%` })),
    h('span', { class: 'v big' }, inch(t.p50)), h('span', { class: 'v' }, pct(r.p_total_ge)),
    h('span', { class: 'v small' }, r.init_utc ? fmtRun(r.init_utc) : '')));
  }
}

// ---------- Observed: SNOTEL snow depth and daily liquid, with the forecast for the same days ----------
function drawObserved(host, obs) {
  const rows = obs.days;
  const W = Math.max(300, host.clientWidth), iw = W - ML - 12, n = rows.length, bw = iw / n, H1 = 150;
  const step = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 64))));
  const axis = (svg) => rows.forEach((r, j) => { if (j % step === 0) svg.append(s('text', { x: ML + (j + 0.5) * bw, y: MT + H1 + 16, 'text-anchor': 'middle', style: 'font-size:11px' }, mdShort(r.date))); });
  const dmax = niceMax(Math.max(...rows.map((r) => r.snwd).filter((v) => v != null), 1) * 1.05), y1 = (v) => MT + H1 - (v / dmax) * H1;
  const A = s('svg', { viewBox: `0 0 ${W} ${MT + H1 + 28}`, role: 'img', 'aria-label': 'Observed snow depth at the nearest SNOTEL station' });
  yGrid(A, ML, iw, y1, ticksFor(dmax, 3), tickFmt);
  const pts = rows.map((r, j) => (r.snwd == null ? null : `${ML + (j + 0.5) * bw},${y1(r.snwd)}`)).filter(Boolean);
  if (pts.length > 1) A.append(s('polyline', { points: pts.join(' '), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2, 'stroke-linejoin': 'round' }));
  axis(A);
  const hitA = s('rect', { x: ML, y: MT, width: iw, height: H1, fill: 'transparent' });
  hitA.addEventListener('pointermove', (e) => {
    const bb = A.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, j = Math.max(0, Math.min(n - 1, Math.floor((x - ML) / bw))), r = rows[j];
    showTip(e.clientX, e.clientY, wdMd(r.date), [['Snow depth', inch(r.snwd), 'var(--amt)'], ['Depth change', r.depth_day == null ? '–' : signed(r.depth_day, IN)], ['Snow water equivalent', inch(r.wteq)], ['High / low', r.tmax == null ? '–' : `${Math.round(r.tmax)}° / ${Math.round(r.tmin)}°`]]);
  });
  hitA.addEventListener('pointerleave', hideTip);
  A.append(hitA);

  const ver = new Map((obs.verification ? obs.verification.pairs : []).map((p) => [p.date, p]));
  const liq = rows.map((r) => r.prec_day || 0).concat([...ver.values()].map((p) => p.forecast_in));
  const pmax = niceMax(Math.max(...liq, 0.2) * 1.1), y2 = (v) => MT + H1 - (v / pmax) * H1;
  const B = s('svg', { viewBox: `0 0 ${W} ${MT + H1 + 28}`, role: 'img', 'aria-label': 'Observed daily precipitation and the forecast for the same days' });
  yGrid(B, ML, iw, y2, ticksFor(pmax, 3), (v) => v.toFixed(v < 1 ? 2 : 1) + IN);
  rows.forEach((r, j) => {
    const x = ML + (j + 0.5) * bw, wd = Math.min(16, bw * 0.55);
    if (r.prec_day) B.append(s('path', { d: barPath(x - wd / 2, y2(r.prec_day), wd, y2(0), 3), fill: 'var(--amt)' }));
    const p = ver.get(r.date);
    if (p) B.append(s('line', { x1: x - wd / 2 - 3, x2: x + wd / 2 + 3, y1: y2(p.forecast_in), y2: y2(p.forecast_in), stroke: 'var(--ink)', 'stroke-width': 3, 'stroke-linecap': 'round' }));
  });
  axis(B);
  const hitB = s('rect', { x: ML, y: MT, width: iw, height: H1, fill: 'transparent' });
  hitB.addEventListener('pointermove', (e) => {
    const bb = B.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, j = Math.max(0, Math.min(n - 1, Math.floor((x - ML) / bw))), r = rows[j], p = ver.get(r.date);
    showTip(e.clientX, e.clientY, wdMd(r.date), [['Observed precipitation', r.prec_day == null ? '–' : r.prec_day.toFixed(2) + IN, 'var(--amt)'], ['Forecast precipitation', p ? p.forecast_in.toFixed(2) + IN : 'None', 'var(--ink)'], ...(p ? [['Forecast lead', `${Math.round(p.lead_h)} h`]] : [])]);
  });
  hitB.addEventListener('pointerleave', hideTip);
  B.append(hitB);
  clear(host).append(
    h('h3', { style: 'margin:0 0 6px' }, 'Snow depth'), legendRow(legendItem('line', 'Snow depth at station', 'var(--amt)')), A,
    h('h3', { style: 'margin:16px 0 6px' }, 'Daily precipitation'), legendRow(legendItem('box', 'Observed (SNOTEL precipitation)', 'var(--amt)'), legendItem('tick', 'Forecast mean', 'var(--ink)')), B);
}
