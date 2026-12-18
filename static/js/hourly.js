'use strict';
/* Hourly: today and the next four days for one resort. Temperature and chance of precipitation are hourly; snowfall is in
   3 hour blocks because that is the resolution the models report precipitation at. Four panels share one time axis. */

const HOURLY_TYPES = [['snow', 'Snow', 'var(--cool)'], ['mix', 'Mix', 'var(--mix)'], ['rain', 'Rain', 'var(--warm)']];
const hourOf = (t) => +new Date(t * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, hour: 'numeric', hour12: false }) % 24;
const clockLabel = (t) => new Date(t * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, hour: 'numeric' }).replace(' AM', 'a').replace(' PM', 'p');

function drawHourly(host, d) {
  const n = d.n, H = d.hours, W = Math.max(300, host.clientWidth), mr = 12, iw = W - ML - mr, bw = iw / n;
  const x = (i) => ML + i * bw;
  const PANEL = [{ k: 'temp', title: 'Temperature (°F)', h: 150 }, { k: 'chance', title: 'Chance of precipitation', h: 84 },
    { k: 'amt', title: 'Snowfall per 3 hours', h: 100 }, { k: 'cum', title: `Accumulated snowfall since ${CLOCK_TZ === TZ ? '00:00 today' : `${clockLabel(d.start)} ${TZ_NAME[CLOCK_TZ]}`}`, h: 110 }];
  let y0 = 34;
  for (const p of PANEL) { p.top = y0 + 16; p.bot = p.top + p.h; y0 = p.bot + 16; }
  const total = y0 + 18, svg = s('svg', { viewBox: `0 0 ${W} ${total}`, role: 'img', 'aria-label': 'Hourly forecast for today and the next four days' });
  const top = PANEL[0].top, bottom = PANEL[3].bot;

  // elapsed hours (model values, already past) and day boundaries
  const nowX = d.now_index == null ? null : Math.max(0, Math.min(n, (Date.now() / 1000 - d.start) / 3600));
  if (nowX) for (const p of PANEL) svg.append(s('rect', { x: x(0), y: p.top, width: x(nowX) - x(0), height: p.h, fill: 'var(--ink)', opacity: 0.05 }));
  const edges = [0, ...H.t.map((t, i) => (i > 0 && hourOf(t) === 0 ? i : null)).filter((i) => i != null), n];
  const today = new Date().toLocaleDateString('en-CA', { timeZone: CLOCK_TZ });
  edges.forEach((i, k) => {
    if (i > 0 && i < n) svg.append(s('line', { x1: x(i), x2: x(i), y1: top - 14, y2: bottom, class: 'grid' }));
    // west of the forecast's own clock the window opens with an hour of yesterday: too narrow to name
    if (k < edges.length - 1 && x(edges[k + 1]) - x(i) >= 30) {
      const t = H.t[edges[k]], wd = new Date(t * 1000).toLocaleDateString('en-US', { timeZone: CLOCK_TZ, weekday: 'short' }), md = new Date(t * 1000).toLocaleDateString('en-US', { timeZone: CLOCK_TZ, month: 'short', day: 'numeric' });
      const wide = (x(edges[k + 1]) - x(i)) > 90;
      svg.append(s('text', { x: (x(i) + x(edges[k + 1])) / 2, y: top - 4, 'text-anchor': 'middle', class: 'strong', style: 'font-weight:600' }, (today === new Date(t * 1000).toLocaleDateString('en-CA', { timeZone: CLOCK_TZ }) ? 'Today' : wd) + (wide ? ` ${md}` : '')));
    }
  });
  for (const p of PANEL) svg.append(s('text', { x: ML + 2, y: p.top + 11, class: 'ink2', style: 'font-size:11px' }, p.title));

  // 1. temperature: median, 25-75 and 10-90 bands, 32 F line
  const T = H.temp, all = [...T.p10, ...T.p90].filter((v) => v != null);
  const tmin = Math.floor((Math.min(...all, 30) - 2) / 10) * 10, tmax = Math.ceil((Math.max(...all, 34) + 2) / 10) * 10;
  const P1 = PANEL[0], yt = (v) => P1.bot - ((v - tmin) / (tmax - tmin)) * P1.h;
  for (let v = tmin; v <= tmax; v += 10) { svg.append(s('line', { x1: ML, x2: ML + iw, y1: yt(v), y2: yt(v), class: v === tmin ? 'axis' : 'grid' })); svg.append(s('text', { x: ML - 8, y: yt(v) + 4, 'text-anchor': 'end' }, v + '°')); }
  svg.append(s('line', { x1: ML, x2: ML + iw, y1: yt(32), y2: yt(32), stroke: 'var(--ink-2)', 'stroke-width': 1, 'stroke-dasharray': '2 3' }));
  const band = (lo, hi, op) => svg.append(s('path', { d: T[hi].map((v, i) => `${i ? 'L' : 'M'}${x(i)},${yt(v)}`).join('') + T[lo].map((_, i) => `L${x(n - 1 - i)},${yt(T[lo][n - 1 - i])}`).join('') + 'Z', fill: 'var(--ink-2)', opacity: op }));
  band('p10', 'p90', 0.1); band('p25', 'p75', 0.16);
  svg.append(s('polyline', { points: T.p50.map((v, i) => `${x(i)},${yt(v)}`).join(' '), fill: 'none', stroke: 'var(--ink)', 'stroke-width': 2, 'stroke-linejoin': 'round' }));

  // 2. chance of precipitation per hour, split by what falls
  const P2 = PANEL[1], yp = (v) => P2.bot - v * P2.h, gap = bw > 3.5 ? 1 : 0;
  for (const v of [0, 0.5, 1]) { svg.append(s('line', { x1: ML, x2: ML + iw, y1: yp(v), y2: yp(v), class: v === 0 ? 'axis' : 'grid' })); svg.append(s('text', { x: ML - 8, y: yp(v) + 4, 'text-anchor': 'end' }, Math.round(v * 100) + '%')); }
  H.p_precip.forEach((p, i) => {
    if (!p) return;
    let base = 0;
    for (const [k, , col] of HOURLY_TYPES) {
      const share = H.mix[k][i] || 0; if (!share) continue;
      svg.append(s('rect', { x: x(i) + gap / 2, y: yp(base + p * share), width: Math.max(1, bw - gap), height: p * share * P2.h, fill: col }));
      base += p * share;
    }
  });

  // 3. snowfall per 3 hour block: mean bar, median tick, 25-75 whisker, HRRR marker where it covers the block
  const P3 = PANEL[2], amax = niceMax(Math.max(0.3, ...d.bins.map((b) => Math.max(b.snow.mean || 0, b.snow.p75 || 0))) * 1.15), ya = (v) => P3.bot - (v / amax) * P3.h;
  for (const v of ticksFor(amax, 2)) { svg.append(s('line', { x1: ML, x2: ML + iw, y1: ya(v), y2: ya(v), class: v === 0 ? 'axis' : 'grid' })); svg.append(s('text', { x: ML - 8, y: ya(v) + 4, 'text-anchor': 'end' }, tickFmt(v))); }
  const binOf = new Array(n);
  d.bins.forEach((b, j) => {
    for (let i = b.i0; i < b.i1; i++) binOf[i] = j;
    const x0 = x(b.i0) + 1, x1 = x(b.i1) - 1, cx = (x0 + x1) / 2, m = b.snow.mean || 0;
    if (m > 0) svg.append(s('rect', { x: x0, y: ya(m), width: Math.max(1, x1 - x0), height: P3.bot - ya(m), fill: 'var(--amt)' }));
    if ((b.snow.p75 || 0) > 0) svg.append(s('line', { x1: cx, x2: cx, y1: ya(b.snow.p25 || 0), y2: ya(b.snow.p75), stroke: 'var(--ink-2)', 'stroke-width': 1 }));
    if ((b.snow.p50 || 0) > 0) svg.append(s('line', { x1: x0, x2: x1, y1: ya(b.snow.p50), y2: ya(b.snow.p50), stroke: 'var(--ink)', 'stroke-width': 2 }));
    if (b.hrrr_snow_in != null) { const yy = ya(b.hrrr_snow_in); svg.append(s('path', { d: `M${cx},${yy - 4.5}L${cx + 4.5},${yy}L${cx},${yy + 4.5}L${cx - 4.5},${yy}Z`, fill: 'var(--page)', stroke: 'var(--ink)', 'stroke-width': 1.5 })); }
    if (m >= 0.1 && x1 - x0 > 16) svg.append(s('text', { x: cx, y: ya(Math.max(m, b.snow.p75 || 0)) - 4, 'text-anchor': 'middle', class: 'ink halo', style: 'font-size:11px' }, f1(m)));
  });

  // 4. accumulation since 00:00 today: median and 10-90 band (each member accumulated first)
  const C = d.cum, P4 = PANEL[3], cmax = niceMax(Math.max(...C.p90.map((v) => v || 0), 0.5) * 1.05), yc = (v) => P4.bot - (v / cmax) * P4.h;
  for (const v of ticksFor(cmax, 3)) { svg.append(s('line', { x1: ML, x2: ML + iw, y1: yc(v), y2: yc(v), class: v === 0 ? 'axis' : 'grid' })); svg.append(s('text', { x: ML - 8, y: yc(v) + 4, 'text-anchor': 'end' }, tickFmt(v))); }
  const cx_ = (i) => x(i + 1), pts = (arr) => arr.map((v, i) => `${cx_(i)},${yc(v || 0)}`);
  svg.append(s('path', { d: `M${x(0)},${yc(0)}` + C.p90.map((v, i) => `L${cx_(i)},${yc(v || 0)}`).join('') + C.p10.map((_, i) => `L${cx_(n - 1 - i)},${yc(C.p10[n - 1 - i] || 0)}`).join('') + `L${x(0)},${yc(0)}Z`, fill: 'var(--amt)', opacity: 0.14 }));
  svg.append(s('polyline', { points: [`${x(0)},${yc(0)}`, ...pts(C.p50)].join(' '), fill: 'none', stroke: 'var(--amt)', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
  svg.append(s('text', { x: ML + iw - 4, y: yc(C.p50[n - 1] || 0) - 8, 'text-anchor': 'end', class: 'strong ink halo', style: 'font:600 14px var(--font-num)' }, `${inch(C.p50[n - 1])}  (${f1(C.p10[n - 1])} to ${inch(C.p90[n - 1])})`));

  // hour labels under the last panel; "Now"
  const step = bw * 6 >= 30 ? 6 : 12;
  H.t.forEach((t, i) => { const hr = hourOf(t); if (hr !== 0 && hr % step === 0) svg.append(s('text', { x: x(i), y: bottom + 14, 'text-anchor': 'middle', class: 'ink2', style: 'font-size:11px' }, clockLabel(t))); });
  const cross = s('line', { y1: top, y2: bottom, stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: 0 });
  svg.append(cross);
  if (nowX != null && nowX > 0 && nowX < n) {
    svg.append(s('line', { x1: x(nowX), x2: x(nowX), y1: top, y2: bottom, stroke: 'var(--when)', 'stroke-width': 1.5 }));
    svg.append(s('text', { x: x(nowX) + 4, y: P1.top + 11, style: 'font-size:11px;font-weight:600;fill:var(--when)' }, 'Now'));
  }

  const hit = s('rect', { x: ML, y: top, width: iw, height: bottom - top, fill: 'transparent' });
  hit.addEventListener('pointermove', (e) => {
    const bb = svg.getBoundingClientRect(), px = ((e.clientX - bb.left) / bb.width) * W, i = Math.max(0, Math.min(n - 1, Math.floor((px - ML) / bw))), b = d.bins[binOf[i]];
    cross.setAttribute('x1', x(i + 0.5)); cross.setAttribute('x2', x(i + 0.5)); cross.setAttribute('opacity', 1);
    const past = nowX != null && i + 1 <= nowX ? ' (already past, model)' : '';
    const pp = H.p_precip[i], rows = [['Temperature', `${Math.round(T.p50[i])}°F`, 'var(--ink)'], ['10–90%', `${Math.round(T.p10[i])}° to ${Math.round(T.p90[i])}°`, 'var(--ink-2)'], ['P(precipitation)', pct(pp), 'var(--ink)']];
    if (pp) for (const [k, label, col] of HOURLY_TYPES) if (H.mix[k][i]) rows.push([`  ${label}`, pct(H.mix[k][i]), col]);
    rows.push([`Snow ${clockLabel(b.t0)}–${clockLabel(b.t1)}`, `${b.snow.mean == null ? '–' : b.snow.mean.toFixed(2)}${IN} mean`, 'var(--amt)'],
      ['  Median, 25–75%', `${(b.snow.p50 || 0).toFixed(2)}${IN}, ${(b.snow.p25 || 0).toFixed(2)} to ${(b.snow.p75 || 0).toFixed(2)}${IN}`, 'var(--ink-2)'],
      ['  Liquid, median', `${(b.liquid.p50 || 0).toFixed(2)}${IN}`, 'var(--ink-2)']);
    if (b.hrrr_snow_in != null) rows.push(['  HRRR', `${b.hrrr_snow_in.toFixed(2)}${IN}`, 'var(--ink)']);
    rows.push(['Accumulated', `${inch(C.p50[i])} (${f1(C.p10[i])} to ${inch(C.p90[i])})`, 'var(--amt)']);
    showTip(e.clientX, e.clientY, new Date(H.t[i] * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, weekday: 'short', hour: 'numeric' }) + past, rows);
  });
  hit.addEventListener('pointerleave', () => { cross.setAttribute('opacity', 0); hideTip(); });
  svg.append(hit);

  const legend = legendRow(legendItem('line', 'Median temperature', 'var(--ink)'), legendItem('wash', '25–75% and 10–90%', 'var(--ink-2)'),
    ...HOURLY_TYPES.map(([, label, col]) => legendItem('box', label, col)),
    legendItem('box', 'Mean snow per 3 h', 'var(--amt)'), legendItem('tick', 'Median', 'var(--ink)'), ...(d.hrrr ? [h('span', {}, h('i', { class: 'key-diamond' }), 'HRRR')] : []));
  return h('div', {}, legend, svg);
}

async function drawHourlyTab(host) {
  const d = await api('/api/hourly/' + RID, { orog: S.orog, weight: S.weight, level: S.level, models: modelsParam(), threshold: S.T });
  if (!d.available) {
    clear(host).append(h('div', { class: 'empty' }, h('div', { class: 't' }, 'No hourly data'), kvRows([['Reason', d.reason || 'Not available'], ['Newest run', Object.values(d.runs || {}).length ? fmtRun(Math.max(...Object.values(d.runs).map((r) => r.init_utc))) : '–']])));
    return;
  }
  const n24 = d.next24, C = d.cum, last = d.n - 1;
  const tiles = h('div', { class: 'tiles four' },
    tile('Now', d.now_temp == null ? '–' : `${Math.round(d.now_temp)}°F`, `Median, ${LEVEL_LABEL[d.level].toLowerCase()} ${d.ft.toLocaleString()} ft`),
    tile('Snow, next 24 h', n24 ? inch(n24.p50) : '–', n24 ? `10–90%: ${f1(n24.p10)} to ${inch(n24.p90)}` : 'Outside the window'),
    tile('Snow, today through day 5', inch(C.p50[last]), `10–90%: ${f1(C.p10[last])} to ${inch(C.p90[last])}`),
    tile(`P(next 24 h ≥ ${S.T}${IN})`, n24 ? pct(n24.p_ge) : '–', 'Chance of a snow day'));
  const runs = Object.values(d.runs).map((r) => `${r.name} ${fmtRun(r.init_utc)}`).join(', ');
  const note = h('p', { class: 'small muted', style: 'margin-top:10px;max-width:92ch' },
    `Temperature is hourly. The models report precipitation in ${d.block_h} or 6 hour blocks, so snowfall is shown per ${d.block_h} hours and the chance of precipitation is the share of ensemble members with at least ${d.types.wet_hour_in}${IN} that hour. `
    + `Snow at or below ${d.types.snow_max_f}°F, mix up to ${d.types.mix_max_f}°F, rain above. Hours before now are model values, not observations. Runs: ${runs}.`);
  clear(host).append(tiles, h('div', { style: 'margin-top:14px' }, drawHourly(host, d)), note);
}
