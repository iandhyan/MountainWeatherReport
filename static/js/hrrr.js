'use strict';
/* Short range: HRRR's own snowfall for the next 48 hours, and how it sits against the ensemble on days it covers fully. */

function drawHrrr(host, data) {
  const hrs = data.hours, W = Math.max(300, host.clientWidth), iw = W - ML - 70, n = hrs.length - 1, x = (i) => ML + (i / n) * iw;
  const ymax = niceMax(Math.max(data.total_in, 1) * 1.1), y = (v) => MT + IH - (v / ymax) * IH;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': 'HRRR accumulated snowfall over the next 48 hours' });
  yGrid(svg, ML, iw, y, ticksFor(ymax, 4), tickFmt);
  // local day boundaries and labels
  const hourLocal = (t) => +new Date(t * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, hour: 'numeric', hour12: false }) % 24;
  const marks = [];
  hrs.forEach((p, i) => { if (hourLocal(p.t) === 0) marks.push(i); });
  const edges = [0, ...marks.filter((i) => i > 0), n];
  edges.forEach((i) => svg.append(s('line', { x1: x(i), x2: x(i), y1: MT, y2: MT + IH, class: 'grid' })));
  for (let k = 0; k < edges.length - 1; k++) {
    const mid = (edges[k] + edges[k + 1]) / 2, t = hrs[Math.min(n, Math.round(mid))].t;
    if (edges[k + 1] - edges[k] >= 6) svg.append(s('text', { x: x(mid), y: MT + IH + 18, 'text-anchor': 'middle', class: 'ink2' }, new Date(t * 1000).toLocaleDateString('en-US', { timeZone: CLOCK_TZ, weekday: 'short', month: 'short', day: 'numeric' })));
  }
  const area = `M${x(0)},${y(0)}` + hrs.map((p, i) => `L${x(i)},${y(p.cum_in)}`).join('') + `L${x(n)},${y(0)}Z`;
  svg.append(s('path', { d: area, fill: 'var(--r2)', opacity: 0.55 }));
  svg.append(s('polyline', { points: hrs.map((p, i) => `${x(i)},${y(p.cum_in)}`).join(' '), fill: 'none', stroke: 'var(--r5)', 'stroke-width': 3, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  svg.append(s('circle', { cx: x(n), cy: y(data.total_in), r: 4.5, fill: 'var(--r5)', stroke: 'var(--page)', 'stroke-width': 2 }));
  svg.append(s('text', { x: x(n) + 10, y: y(data.total_in) + 4, class: 'strong', style: 'font:600 14px var(--font-cond);fill:var(--ink)' }, inch(data.total_in)));
  const cross = s('line', { y1: MT, y2: MT + IH, stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: 0 });
  svg.append(cross);
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), px = ((e.clientX - bb.left) / bb.width) * W, i = Math.max(0, Math.min(n, Math.round(((px - ML) / iw) * n))), p = hrs[i];
    cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('opacity', 1);
    const prev = i > 0 ? p.cum_in - hrs[i - 1].cum_in : 0;
    showTip(e.clientX, e.clientY, new Date(p.t * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, weekday: 'short', hour: 'numeric' }), [['Snow since run start', inch(p.cum_in), 'var(--r5)'], ['This hour', prev < 0.005 ? 'None' : `${prev.toFixed(2)}${IN}`]]);
  });
  hit.addEventListener('pointerleave', () => { cross.setAttribute('opacity', 0); hideTip(); });
  svg.append(hit);
  return h('div', {}, legendRow(legendItem('line', 'HRRR accumulated snowfall', 'var(--r5)')), svg);
}

async function drawHrrrTab(host) {
  const data = await api('/api/hrrr/' + RID, { orog: S.orog, weight: S.weight, level: S.level, models: modelsParam() });
  if (!data.available) {
    const pr = data.progress || {};
    clear(host).append(h('div', { class: 'empty' }, h('div', { class: 't' }, 'No HRRR run available'),
      kvRows([['State', data.on ? data.state : 'Off'], ['Progress', pr.total ? `${pr.done} of ${pr.total} hours` : '–'], ['Last error', data.error || 'None'], ['Next check', data.next_check ? fmtClock(data.next_check) : '–']])));
    return;
  }
  const rows = data.days.map((d) => {
    const e = d.ensemble;
    return h('tr', {}, h('td', {}, h('b', {}, wdMd(d.date))), h('td', {}, inch(d.snow_in)),
      h('td', {}, e ? inch(e.p50) : '–'), h('td', {}, e ? `${f1(e.p25)} to ${inch(e.p75)}` : '–'),
      h('td', {}, e && e.pct_below != null ? `Above ${pct(e.pct_below)} of members` : '–'));
  });
  const table = rows.length ? h('div', { class: 'tbl-wrap', style: 'margin-top:14px' }, h('table', {},
    h('thead', {}, h('tr', {}, h('th', {}, 'Day'), h('th', {}, 'HRRR'), h('th', {}, 'Ensemble median'), h('th', {}, '25–75% range'), h('th', {}, 'HRRR vs ensemble'))), h('tbody', {}, ...rows))) : null;
  clear(host).append(
    h('div', { class: 'cols2', style: 'margin-bottom:14px' },
      kvRows([['Run', fmtRun(data.init_utc)], ['Next 48 hours', inch(data.total_in)], ['Grid point', `${data.grid_km} km from resort`]]),
      kvRows([['HRRR terrain height', `${data.terrain_ft.toLocaleString()} ft`], ['Resort mid-mountain', `${data.resort_ft.toLocaleString()} ft`], ['Orographic multiplier', 'Not applied (3 km grid)']])),
    drawHrrr(host, data), table);
}
