'use strict';
/* SVG charts (hand-built, no library). Moved from the single-page version; each function draws into `host`. */

function niceMax(v) {
  if (!(v > 0)) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v - 1e-9) return m * p;
  return 10 * p;
}
function ticksFor(max, n = 4) { const step = niceMax(max / n), out = []; for (let t = 0; t <= max + 1e-9; t += step) out.push(+t.toFixed(6)); return out; }
const tickFmt = (v) => (Number.isInteger(+v.toFixed(6)) ? String(Math.round(v)) : v.toFixed(1)) + IN;
function barPath(x, y, w, yb, r = 4) {
  const hgt = yb - y;
  if (hgt <= 0.5) return '';
  r = Math.min(r, hgt, w / 2);
  return `M${x},${yb}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${yb}Z`;
}
function dayAxis(svg, ml, iw, N, yb) {
  const bw = iw / N;
  for (let d = 0; d < N; d++) {
    const date = dates()[d], first = d === 0 || date.endsWith('-01');
    svg.append(s('text', { x: ml + (d + 0.5) * bw, y: yb + 14, 'text-anchor': 'middle', style: 'font-size:11px' }, isToday(date) ? (bw >= 34 ? 'Today' : 'To') : wdShort(date).slice(0, 2)));
    svg.append(s('text', { x: ml + (d + 0.5) * bw, y: yb + 27, 'text-anchor': 'middle', class: 'ink2', style: 'font-size:11px' }, first ? mdShort(date) : String(dt(date).getDate())));
  }
}
function yGrid(svg, ml, iw, yOf, tickVals, fmt) {
  for (const t of tickVals) {
    svg.append(s('line', { x1: ml, x2: ml + iw, y1: yOf(t), y2: yOf(t), class: t === tickVals[0] ? 'axis' : 'grid' }));
    svg.append(s('text', { x: ml - 8, y: yOf(t) + 4, 'text-anchor': 'end' }, fmt(t)));
  }
}
function legendItem(kind, label, extra) {
  const k = { box: h('i', { class: 'key-box', style: `background:${extra}` }), line: h('i', { class: 'key-line', style: `border-color:${extra}` }), wash: h('i', { class: 'key-wash', style: `background:${extra}` }), hatch: h('i', { class: 'key-hatch' }), tick: h('i', { class: 'key-line', style: `border-color:${extra};width:10px;border-top-width:3px` }) }[kind];
  return h('span', {}, k, label);
}
const legendRow = (...items) => h('div', { class: 'legend' }, ...items);
const IH = 250, MT = 10, MB = 34, ML = 40;
const MODEL_TONE = ['var(--ink)', 'var(--ink-2)', 'var(--muted)', 'var(--axis)'];   // neutral shades: models are not ranked or colored by identity

// ---------- Daily: mean bars, median tick, 10-90 whisker ----------
function drawDaily(host, o, name) {
  const H = META.horizon, N = dates().length, a = S.start - 1, b = Math.min(S.end, H) - 1;
  const W = Math.max(300, host.clientWidth), mr = 8, iw = W - ML - mr, bw = iw / N;
  const ymax = niceMax(Math.max(...o.daily.p90.map((v) => v || 0), ...o.daily.mean.map((v) => v || 0), 0.5) * 1.05);
  const y = (v) => MT + IH - (v / ymax) * IH;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': `Daily snow for ${name}: mean, median and 10 to 90 percent range` });
  svg.append(s('defs', {}, s('pattern', { id: 'hatch', width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, s('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: 'var(--amt)', 'stroke-width': 1.5 }))));
  yGrid(svg, ML, iw, y, ticksFor(ymax, 4), tickFmt);
  const bands = [];
  for (let d = 0; d < N; d++) { const r = s('rect', { x: ML + d * bw, y: MT, width: bw, height: IH, class: 'colband' }); bands.push(r); svg.append(r); }
  const bwid = Math.min(26, bw * 0.55);
  let peak = 0;
  for (let d = 0; d < N; d++) {
    const mean = o.daily.mean[d], med = o.daily.median[d], lo = o.daily.p10[d], hi = o.daily.p90[d];
    const x = ML + (d + 0.5) * bw, inWin = d >= a && d <= b, partial = d >= H, op = inWin ? 1 : 0.4;
    if (mean > (o.daily.mean[peak] || 0)) peak = d;
    if (mean != null) svg.append(s('path', { d: barPath(x - bwid / 2, y(mean), bwid, y(0)), fill: partial ? 'url(#hatch)' : 'var(--amt)', opacity: partial ? 0.75 : op }));
    if (lo != null && hi != null) svg.append(s('line', { x1: x, x2: x, y1: y(lo), y2: y(hi), stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: op }));
    if (med != null) svg.append(s('line', { x1: x - bwid / 2 - 3, x2: x + bwid / 2 + 3, y1: y(med), y2: y(med), stroke: 'var(--ink)', 'stroke-width': 3, 'stroke-linecap': 'round', opacity: op }));
  }
  if (o.daily.mean[peak]) svg.append(s('text', { x: ML + (peak + 0.5) * bw, y: y(o.daily.p90[peak] || o.daily.mean[peak]) - 6, 'text-anchor': 'middle', class: 'ink halo' }, `${wdShort(dates()[peak])} ${inch(o.daily.mean[peak])}`));
  dayAxis(svg, ML, iw, N, MT + IH);
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  const idx = (e) => { const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W; return Math.max(0, Math.min(N - 1, Math.floor((x - ML) / bw))); };
  hit.addEventListener('pointermove', (e) => {
    const d = idx(e); bands.forEach((r, i) => r.classList.toggle('on', i === d));
    showTip(e.clientX, e.clientY, wdMd(dates()[d]) + (d >= H ? ' (fewer models)' : ''), [
      ['Mean', inch(o.daily.mean[d]), 'var(--amt)'], ['Median', inch(o.daily.median[d]), 'var(--ink)'],
      ['10–90%', `${f1(o.daily.p10[d])} to ${inch(o.daily.p90[d])}`, 'var(--ink-2)'], [`P(≥ ${S.T}${IN})`, pct(o.daily.p_ge[d])], ['Members', String(o.daily.n[d])]]);
  });
  hit.addEventListener('pointerleave', () => { bands.forEach((r) => r.classList.remove('on')); hideTip(); });
  svg.append(hit);
  clear(host).append(legendRow(legendItem('box', 'Mean (additive across days)', 'var(--amt)'), legendItem('tick', 'Median', 'var(--ink)'), legendItem('line', '10–90% range', 'var(--ink-2)'), ...(H < N ? [legendItem('hatch', `Days ${H + 1}+: fewer models`)] : [])), svg, todayNote());
}

// ---------- Rain or mix by day: under the snow chart, on its own scale (inches of liquid, not of snow) ----------
function drawRain(host, rain, name) {
  const d0 = rain && rain.daily;
  if (!d0 || !d0.p_ge.some((p) => p >= 0.1)) return;         // nothing worth a chart: no day has a 10% chance of 0.1″
  const H = META.horizon, N = dates().length, a = S.start - 1, b = Math.min(S.end, H) - 1;
  const W = Math.max(300, host.clientWidth), mr = 8, iw = W - ML - mr, bw = iw / N, hgt = 110;
  const ymax = niceMax(Math.max(...d0.p90.map((v) => v || 0), ...d0.mean.map((v) => v || 0), 0.2) * 1.05);
  const y = (v) => MT + hgt - (v / ymax) * hgt;
  const amt = (v) => (v == null ? '–' : v.toFixed(2) + IN);
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + hgt + MB}`, role: 'img', 'aria-label': `Daily rain or mix for ${name}: mean, median and 10 to 90 percent range` });
  yGrid(svg, ML, iw, y, ticksFor(ymax, 2), tickFmt);
  const bands = [];
  for (let d = 0; d < N; d++) { const r = s('rect', { x: ML + d * bw, y: MT, width: bw, height: hgt, class: 'colband' }); bands.push(r); svg.append(r); }
  const bwid = Math.min(26, bw * 0.55);
  for (let d = 0; d < N; d++) {
    const mean = d0.mean[d], med = d0.median[d], lo = d0.p10[d], hi = d0.p90[d];
    const x = ML + (d + 0.5) * bw, op = d >= a && d <= b ? 1 : 0.4;
    if (mean != null) svg.append(s('path', { d: barPath(x - bwid / 2, y(mean), bwid, y(0)), fill: 'var(--warm)', opacity: op * (d >= H ? 0.5 : 1) }));
    if (lo != null && hi != null) svg.append(s('line', { x1: x, x2: x, y1: y(lo), y2: y(hi), stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: op }));
    if (med != null) svg.append(s('line', { x1: x - bwid / 2 - 3, x2: x + bwid / 2 + 3, y1: y(med), y2: y(med), stroke: 'var(--ink)', 'stroke-width': 3, 'stroke-linecap': 'round', opacity: op }));
  }
  dayAxis(svg, ML, iw, N, MT + hgt);
  const hit = s('rect', { x: ML, y: MT, width: iw, height: hgt, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, d = Math.max(0, Math.min(N - 1, Math.floor((x - ML) / bw)));
    bands.forEach((r, i) => r.classList.toggle('on', i === d));
    showTip(e.clientX, e.clientY, wdMd(dates()[d]) + (d >= H ? ' (fewer models)' : ''), [
      ['Mean', amt(d0.mean[d]), 'var(--warm)'], ['Median', amt(d0.median[d]), 'var(--ink)'],
      ['10–90%', `${amt(d0.p10[d])} to ${amt(d0.p90[d])}`, 'var(--ink-2)'], [`P(≥ ${rain.min_in}${IN})`, pct(d0.p_ge[d])]]);
  });
  hit.addEventListener('pointerleave', () => { bands.forEach((r) => r.classList.remove('on')); hideTip(); });
  svg.append(hit);
  host.append(h('h3', { style: 'margin:18px 0 6px' }, 'Rain or mix'),
    h('p', { class: 'small muted', style: 'margin:0 0 6px' }, 'Precipitation that does not fall as snow, in inches of water.'), svg);
}

// ---------- Build-up: cumulative fan ----------
function drawCum(host, o, name) {
  const H = META.horizon, N = dates().length, a = S.start - 1, b = Math.min(S.end, H) - 1, cum = o.cum, Hn = cum.p50.length;
  const W = Math.max(300, host.clientWidth), mr = 84, iw = W - ML - mr, bw = iw / N, xc = (d) => ML + (d + 0.5) * bw;
  const cmax = niceMax(Math.max(...cum.p90.map((v) => v || 0), 1) * 1.05), yc = (v) => MT + IH - (v / cmax) * IH;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': `Accumulated snow for ${name}` });
  yGrid(svg, ML, iw, yc, ticksFor(cmax, 4), tickFmt);
  svg.append(s('rect', { x: ML + a * bw, y: MT, width: (b - a + 1) * bw, height: IH, fill: 'var(--ink)', opacity: 0.04 }));
  const area = cum.p90.map((v, d) => `${d ? 'L' : 'M'}${xc(d)},${yc(v)}`).join('') + cum.p10.map((v, d) => `L${xc(Hn - 1 - d)},${yc(cum.p10[Hn - 1 - d])}`).join('') + 'Z';
  svg.append(s('path', { d: area, fill: 'var(--amt)', opacity: 0.14 }));
  svg.append(s('polyline', { points: cum.mean.map((v, d) => `${xc(d)},${yc(v)}`).join(' '), fill: 'none', stroke: 'var(--ink-2)', 'stroke-width': 1.5, 'stroke-linejoin': 'round' }));
  svg.append(s('polyline', { points: cum.p50.map((v, d) => `${xc(d)},${yc(v)}`).join(' '), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  const ex = xc(Hn - 1), ey = yc(cum.p50[Hn - 1]);
  svg.append(s('circle', { cx: ex, cy: ey, r: 4.5, fill: 'var(--amt)', stroke: 'var(--page)', 'stroke-width': 2 }));
  svg.append(s('text', { x: ex + 10, y: ey + 4, class: 'strong', style: 'font:600 14px var(--font-cond);fill:var(--ink)' }, inch(cum.p50[Hn - 1])));
  svg.append(s('text', { x: ex + 10, y: ey + 19 }, `${f1(cum.p10[Hn - 1])} to ${inch(cum.p90[Hn - 1])}`));
  dayAxis(svg, ML, iw, N, MT + IH);
  const cross = s('line', { y1: MT, y2: MT + IH, stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: 0 });
  svg.append(cross);
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, d = Math.max(0, Math.min(Hn - 1, Math.floor((x - ML) / bw)));
    cross.setAttribute('x1', xc(d)); cross.setAttribute('x2', xc(d)); cross.setAttribute('opacity', 1);
    showTip(e.clientX, e.clientY, `By end of ${wdMd(dates()[d])}`, [['90th percentile', inch(cum.p90[d]), 'var(--amt)'], ['Median', inch(cum.p50[d]), 'var(--amt)'], ['Mean', inch(cum.mean[d]), 'var(--ink-2)'], ['10th percentile', inch(cum.p10[d]), 'var(--amt)']]);
  });
  hit.addEventListener('pointerleave', () => { cross.setAttribute('opacity', 0); hideTip(); });
  svg.append(hit);
  clear(host).append(legendRow(legendItem('line', 'Median', 'var(--amt)'), legendItem('line', 'Mean', 'var(--ink-2)'), legendItem('wash', '10–90% range', 'var(--amt)')), svg, todayNote());
}

// ---------- Temperature ----------
function drawTemp(host, o, name) {
  const N = dates().length, hi = o.temp.hi, lo = o.temp.lo;
  const W = Math.max(300, host.clientWidth), mr = 84, iw = W - ML - mr, bw = iw / N, xc = (d) => ML + (d + 0.5) * bw;
  const all = [...hi, ...lo].filter((v) => v != null), tmin = Math.floor((Math.min(...all, 30) - 3) / 5) * 5, tmax = Math.ceil((Math.max(...all, 34) + 3) / 5) * 5;
  const yt = (v) => MT + IH - ((v - tmin) / (tmax - tmin)) * IH;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': `Median daily high and low temperature for ${name}` });
  const tt = []; for (let t = tmin; t <= tmax; t += 10) tt.push(t);
  for (const t of tt) { svg.append(s('line', { x1: ML, x2: ML + iw, y1: yt(t), y2: yt(t), class: t === tt[0] ? 'axis' : 'grid' })); svg.append(s('text', { x: ML - 8, y: yt(t) + 4, 'text-anchor': 'end' }, t + '°')); }
  svg.append(s('line', { x1: ML, x2: ML + iw, y1: yt(32), y2: yt(32), stroke: 'var(--ink-2)', 'stroke-width': 1, 'stroke-dasharray': '2 3' }));
  svg.append(s('text', { x: ML + iw - 4, y: yt(32) - 5, 'text-anchor': 'end', class: 'halo' }, '32°F'));
  const line = (arr) => arr.map((v, d) => (v == null ? null : `${xc(d)},${yt(v)}`)).filter(Boolean).join(' ');
  svg.append(s('polyline', { points: line(hi), fill: 'none', stroke: 'var(--ink-2)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  svg.append(s('polyline', { points: line(lo), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  const lastIdx = (arr) => { for (let i = arr.length - 1; i >= 0; i--) if (arr[i] != null) return i; return -1; };
  for (const [arr, nm, col] of [[hi, 'High', 'var(--ink-2)'], [lo, 'Low', 'var(--amt)']]) {
    const i = lastIdx(arr); if (i < 0) continue;
    svg.append(s('circle', { cx: xc(i), cy: yt(arr[i]), r: 4.5, fill: col, stroke: 'var(--page)', 'stroke-width': 2 }));
    svg.append(s('text', { x: xc(i) + 10, y: yt(arr[i]) + 4, class: 'ink2' }, `${nm} ${Math.round(arr[i])}°`));
  }
  dayAxis(svg, ML, iw, N, MT + IH);
  const cross = s('line', { y1: MT, y2: MT + IH, stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: 0 }); svg.append(cross);
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, d = Math.max(0, Math.min(N - 1, Math.floor((x - ML) / bw)));
    cross.setAttribute('x1', xc(d)); cross.setAttribute('x2', xc(d)); cross.setAttribute('opacity', 1);
    showTip(e.clientX, e.clientY, wdMd(dates()[d]), [['High', hi[d] == null ? '–' : Math.round(hi[d]) + '°F', 'var(--ink-2)'], ['Low', lo[d] == null ? '–' : Math.round(lo[d]) + '°F', 'var(--amt)']]);
  });
  hit.addEventListener('pointerleave', () => { cross.setAttribute('opacity', 0); hideTip(); });
  svg.append(hit);
  clear(host).append(legendRow(legendItem('line', 'Daily high', 'var(--ink-2)'), legendItem('line', 'Daily low', 'var(--amt)')), svg, todayNote());
}

// ---------- Timing: one row per run, then the share of runs whose first snow day is each date ----------
function drawTiming(host, o, members, name) {
  const H = members.horizon, rows = members.rows, a = S.start - 1, b = Math.min(S.end, H) - 1, pmf = o.timing.pmf, tm = o.timing;
  const dayPmf = (d) => (d >= a && d <= b ? pmf[d - a] || 0 : 0);
  const sumFirst = pmf.reduce((x, y) => x + (y || 0), 0), T = `${S.T}${IN}`, cap = Math.max(3, S.T * 2);
  const W = Math.max(320, host.clientWidth), narrow = W < 640, gl = narrow ? 8 : 130, gr = narrow ? 8 : 100, pw = W - gl - gr, cw = pw / H;
  const rowH = rows.length > 60 ? 4 : 8, stripH = rows.length * rowH, y0 = 40, bh = 70, yA = y0 + stripH + 44, total = yA + bh + 30;
  const svg = s('svg', { viewBox: `0 0 ${W} ${total}`, role: 'img', 'aria-label': `Timing of snow across ${rows.length} ensemble members for ${name}` });
  const colX = (d) => gl + d * cw, bands = [];
  for (let d = 0; d < H; d++) {
    const inWin = d >= a && d <= b, date = dates()[d], first = d === a || date.endsWith('-01');
    bands.push(s('rect', { x: colX(d), y: 0, width: cw, height: total - 12, class: 'colband' })); svg.append(bands[d]);
    svg.append(s('rect', { x: colX(d), y: 0, width: cw - 1, height: 34, fill: inWin ? 'var(--band)' : 'transparent' }));
    svg.append(s('text', { x: colX(d) + cw / 2, y: 14, 'text-anchor': 'middle', class: inWin ? 'ink2' : '' }, wdShort(date)));
    svg.append(s('text', { x: colX(d) + cw / 2, y: 28, 'text-anchor': 'middle', class: inWin ? 'strong' : '' }, first ? mdShort(date) : String(dt(date).getDate())));
  }
  if (!narrow) { svg.append(s('text', { x: 0, y: 14, class: 'strong' }, 'One row per member')); svg.append(s('text', { x: 0, y: 28 }, 'Sorted by first snow day')); }
  rows.forEach((r, i) => {
    const y = y0 + i * rowH;
    if (!narrow) svg.append(s('rect', { x: gl - 8, y, width: 4, height: rowH - 1, fill: MODEL_TONE[r.model % MODEL_TONE.length] }));
    for (let d = 0; d < H; d++) {
      const v = r.snow[d], inWin = d >= a && d <= b;
      svg.append(s('rect', { x: colX(d) + 0.5, y, width: cw - 1, height: rowH - 1, fill: v == null || v < 0.05 ? 'var(--cell0)' : rampCss(Math.min(1, v / cap)), opacity: inWin ? 1 : 0.4 }));
    }
    if (r.first != null) svg.append(s('rect', { x: colX(a + r.first) + 0.5, y, width: 3, height: rowH - 1, fill: 'var(--when)' }));
  });
  svg.append(s('text', { x: 0, y: yA - 24, class: 'strong', style: 'font-size:13px' }, `First day ≥ ${T}`));
  svg.append(s('text', { x: 0, y: yA - 9 }, 'Share of members'));
  for (const f of [0, 0.5, 1]) {
    const y = yA + bh - f * bh;
    svg.append(s('line', { x1: gl, x2: gl + pw, y1: y, y2: y, class: f === 0 ? 'axis' : 'grid' }));
    if (!narrow) svg.append(s('text', { x: gl - 8, y: y + 4, 'text-anchor': 'end' }, f === 0 ? '0' : pct(f)));
  }
  const bw = Math.min(24, cw * 0.6);
  for (let d = 0; d < H; d++) {
    const v = dayPmf(d); if (!v) continue;
    const hgt = Math.min(1, v) * bh, x = colX(d) + (cw - bw) / 2;
    svg.append(s('path', { d: barPath(x, yA + bh - hgt, bw, yA + bh), fill: 'var(--when)' }));
    if (v >= 0.07) svg.append(s('text', { x: colX(d) + cw / 2, y: yA + bh - hgt - 5, 'text-anchor': 'middle', class: 'ink' }, pct(v)));
  }
  if (!narrow) {
    svg.append(s('text', { x: gl + pw + 12, y: yA + 16, style: 'font:600 15px var(--font-cond);fill:var(--ink)' }, `Total: ${pct(sumFirst)}`));
    svg.append(s('text', { x: gl + pw + 12, y: yA + 32 }, tm.p_none ? `${pct(tm.p_none)} never reach it` : 'All members reach it'));
  }
  const hit = s('rect', { x: 0, y: 0, width: W, height: total, fill: 'transparent' });
  const colAt = (e) => { const bb = svg.getBoundingClientRect(); return Math.floor(((((e.clientX - bb.left) / bb.width) * W) - gl) / cw); };
  const rowAt = (e) => { const bb = svg.getBoundingClientRect(); return Math.floor(((((e.clientY - bb.top) / bb.height) * total) - y0) / rowH); };
  const highlight = (d) => bands.forEach((bd, i) => bd.classList.toggle('on', i === d));
  const colTip = (d, x, y) => {
    const inWin = d >= a && d <= b;
    showTip(x, y, wdMd(dates()[d]), [[`First day ≥ ${T}`, inWin ? pct(pmf[d - a]) + ' of members' : 'Outside window', 'var(--when)'], [`Any day ≥ ${T}`, pct(o.daily.p_ge[d]) + ' of members', 'var(--amt)'], ['Mean snow', inch(o.daily.mean[d])], ['Median snow', inch(o.daily.median[d])]]);
  };
  hit.addEventListener('pointermove', (e) => {
    const d = colAt(e);
    if (d < 0 || d >= H) { highlight(-1); return hideTip(); }
    highlight(d);
    const r = rowAt(e);
    if (r >= 0 && r < rows.length) {
      const run = rows[r];
      showTip(e.clientX, e.clientY, `${META.models[run.model].name} member · ${wdMd(dates()[d])}`, [['Snow that day', inch(run.snow[d])], ['Member total in window', inch(run.total)], ['First day ≥ ' + T, run.first == null ? 'None' : wdMd(dates()[a + run.first]), 'var(--when)']]);
    } else colTip(d, e.clientX, e.clientY);
  });
  hit.addEventListener('pointerleave', () => { highlight(-1); hideTip(); });
  svg.append(hit);
  for (let d = 0; d < H; d++) {
    const k = s('rect', { x: colX(d), y: 0, width: cw, height: 34, fill: 'transparent', tabindex: 0, role: 'img', 'aria-label': `${wdMd(dates()[d])}: ${pct(o.daily.p_ge[d])} of members have a day of ${T} or more, mean ${inch(o.daily.mean[d])}`, style: 'outline:none' });
    k.addEventListener('focus', () => { highlight(d); const bb = k.getBoundingClientRect(); colTip(d, bb.left + bb.width / 2, bb.bottom); });
    k.addEventListener('blur', () => { highlight(-1); hideTip(); });
    svg.append(k);
  }
  clear(host).append(legendRow(
    h('span', {}, h('i', { class: 'key-box', style: `background:${rampGradient()};width:46px` }), `Daily snow, 0 to ${cap}${IN}+`),
    h('span', {}, h('i', { class: 'key-box', style: 'background:var(--when);width:4px;height:12px' }), `First day ≥ ${T}`),
    h('span', {}, ...META.models.flatMap((m, i) => [h('i', { class: 'key-box', style: `background:${MODEL_TONE[i % MODEL_TONE.length]};width:5px;margin-left:${i ? 10 : 0}px` }), `${m.short} `]))), svg);
}

// ---------- Changes: window total by forecast run ----------
function drawEvolution(host, ser, name) {
  const cyc = ser.cycles.filter((c) => c.total), n = cyc.length;
  const W = Math.max(300, host.clientWidth), mr = 20, iw = W - ML - mr, xc = (i) => ML + (n === 1 ? iw / 2 : (i / (n - 1)) * iw);
  const ymax = niceMax(Math.max(...cyc.map((c) => c.total.p90 || 0), 1) * 1.05), y = (v) => MT + IH - (v / ymax) * IH;
  const svg = s('svg', { viewBox: `0 0 ${W} ${MT + IH + MB}`, role: 'img', 'aria-label': `How the forecast window total for ${name} changed from run to run` });
  yGrid(svg, ML, iw, y, ticksFor(ymax, 4), tickFmt);
  if (n > 1) {
    svg.append(s('path', { d: cyc.map((c, i) => `${i ? 'L' : 'M'}${xc(i)},${y(c.total.p90)}`).join('') + [...cyc].reverse().map((c, k) => `L${xc(n - 1 - k)},${y(c.total.p10)}`).join('') + 'Z', fill: 'var(--amt)', opacity: 0.14 }));
    svg.append(s('polyline', { points: cyc.map((c, i) => `${xc(i)},${y(c.total.p50)}`).join(' '), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2, 'stroke-linejoin': 'round' }));
  }
  cyc.forEach((c, i) => svg.append(s('circle', { cx: xc(i), cy: y(c.total.p50), r: 4.5, fill: 'var(--amt)', stroke: 'var(--page)', 'stroke-width': 2 })));
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(iw / 96))));
  cyc.forEach((c, i) => { if (i % every === 0 || i === n - 1) svg.append(s('text', { x: xc(i), y: MT + IH + 16, 'text-anchor': 'middle', style: 'font-size:11px' }, fmtDay(c.t))); });
  const last = cyc[n - 1];
  svg.append(s('text', { x: xc(n - 1), y: y(last.total.p50) - 10, 'text-anchor': n > 1 ? 'end' : 'middle', class: 'ink halo', style: 'font-weight:600' }, inch(last.total.p50)));
  const hit = s('rect', { x: ML, y: MT, width: iw, height: IH, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), x = ((e.clientX - bb.left) / bb.width) * W, i = Math.max(0, Math.min(n - 1, Math.round(n === 1 ? 0 : ((x - ML) / iw) * (n - 1))));
    const c = cyc[i], p = i > 0 ? cyc[i - 1] : null;
    showTip(e.clientX, e.clientY, `As of ${fmtRun(c.t)}`, [['Median', inch(c.total.p50), 'var(--amt)'], ['10–90%', `${f1(c.total.p10)} to ${inch(c.total.p90)}`], ['Models', c.models.join(' + ')], ...(p ? [['Change vs previous run', signed(c.total.p50 - p.total.p50, IN)]] : [])]);
  });
  hit.addEventListener('pointerleave', hideTip);
  svg.append(hit);
  clear(host).append(legendRow(legendItem('line', 'Median window total', 'var(--amt)'), legendItem('wash', '10–90% range', 'var(--amt)'), h('span', {}, 'Same models in every run')), svg);
}

// ---------- Changes: what each stored run said about each date ----------
function drawRunStrip(host, ser) {
  const cyc = ser.cycles.filter((c) => c.daily.some((v) => v != null)).slice(-16).reverse(), D = ser.dates.length;
  const W = Math.max(300, host.clientWidth), gl = 116, gr = 8, cw = (W - gl - gr) / D, rowH = 18, top = 30, total = top + cyc.length * rowH + 6;
  const all = cyc.flatMap((c) => c.daily.filter((v) => v != null)), cap = Math.max(1, niceMax(Math.max(...all, 0.5)));
  const svg = s('svg', { viewBox: `0 0 ${W} ${total}`, role: 'img', 'aria-label': 'Mean snow per date as seen by each stored run' });
  ser.dates.forEach((d, j) => {
    svg.append(s('text', { x: gl + (j + 0.5) * cw, y: 12, 'text-anchor': 'middle', style: 'font-size:11px' }, wdShort(d).slice(0, 2)));
    svg.append(s('text', { x: gl + (j + 0.5) * cw, y: 25, 'text-anchor': 'middle', class: 'ink2', style: 'font-size:11px' }, String(dt(d).getDate())));
  });
  cyc.forEach((c, i) => {
    const y = top + i * rowH, older = cyc[i + 1];
    svg.append(s('text', { x: gl - 8, y: y + 13, 'text-anchor': 'end', class: i === 0 ? 'strong' : '' }, fmtDay(c.t)));
    c.daily.forEach((v, j) => {
      const cell = s('rect', { x: gl + j * cw + 0.5, y: y + 0.5, width: cw - 1, height: rowH - 1, fill: v == null ? 'transparent' : v < 0.05 ? 'var(--cell0)' : rampCss(Math.min(1, v / cap)), stroke: v == null ? 'var(--grid)' : 'none' });
      cell.addEventListener('pointermove', (e) => {
        const pv = older ? older.daily[j] : null;
        showTip(e.clientX, e.clientY, `${wdMd(ser.dates[j])}, as of ${fmtRun(c.t)}`, [['Mean snow', v == null ? 'Not covered' : inch(v)], ...(older && pv != null && v != null ? [['Change vs previous run', signed(v - pv, IN)]] : []), ['Models', c.models.join(' + ')]]);
      });
      cell.addEventListener('pointerleave', hideTip);
      svg.append(cell);
    });
  });
  clear(host).append(legendRow(h('span', {}, h('i', { class: 'key-box', style: `background:${rampGradient()};width:46px` }), `Mean daily snow, 0 to ${cap}${IN}+`), h('span', {}, 'Newest first')), svg);
}

// ---------- small line for lists ----------
function sparkline(vals, w = 120, hh = 34, color = 'var(--amt)') {
  const v = vals.map((x) => (x == null ? null : x)), ok = v.filter((x) => x != null);
  const svg = s('svg', { viewBox: `0 0 ${w} ${hh}`, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
  if (ok.length < 2) return svg;
  const max = Math.max(...ok, 0.1), n = v.length;
  const pts = v.map((x, i) => (x == null ? null : `${(i / (n - 1)) * (w - 4) + 2},${hh - 3 - (x / max) * (hh - 8)}`)).filter(Boolean);
  svg.append(s('polygon', { points: `${pts.join(' ')} ${w - 2},${hh} 2,${hh}`, fill: color, opacity: 0.14, stroke: 'none' }));
  svg.append(s('polyline', { points: pts.join(' '), fill: 'none', stroke: color, 'stroke-width': 1.75, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', 'vector-effect': 'non-scaling-stroke' }));
  return svg;
}
