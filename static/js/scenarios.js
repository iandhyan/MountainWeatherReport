'use strict';
/* Models tab, top half: each model's newest run in 6 hour steps, as a running total or as the snow added in each step. Two kinds of
   line per model: the model's median over ALL its members (solid; the same quantile the Accumulation views use), and its scenarios
   (dashed): the members grouped by how their snow builds, e.g. some bring the storm early and big, some late and small. A scenario's
   thickness is the share of members in it, and a model's scenarios add up to 100% of its members. The data job groups them
   (app/scenarios.py); they arrive ready to draw from /api/scenarios/<id>. Per-step values are the differences of the stored running
   totals, worked out here (so 6 h totals is the median accumulation's increments, one step at a time).
   Models keep their own hue for good (--m1..--m6 by the model's place in META.models), so filtering never repaints the others. */

let SCEN_ISO = null;                        // the model isolated by clicking its chip (this page only, not saved)
let SCEN_VIEW = 'scen';                     // which lines are drawn: 'scen' the dashed scenarios, 'med' the solid median of all members, 'both'
let SCEN_METRIC = 'cum';                    // 'cum' the running total, 'step' the snow added in each 6 hour step
const SCEN_VIEWS = [['scen', 'Scenarios', 'The dashed lines: every scenario of every model; each model\'s scenarios hold all of its members'], ['med', 'Median', 'The solid lines: the median of all of each model\'s members'], ['both', 'Both', 'Median and scenarios together']];
const SCEN_METRICS = [['cum', 'Accumulation', 'Running total from the start of the run'], ['step', '6 h totals', 'Snow added in each 6 hour step']];
const SCEN_DASH = '7 4';                    // scenarios are dashed, the median solid (shape, since hue is the model's)
const hueOf = (id) => `var(--m${(Math.max(0, META.models.findIndex((m) => m.id === id)) % 6) + 1})`;

/* Snow added in each step from running totals (a gap stays a gap). */
const stepsOf = (a) => a.map((v, i) => (v == null ? null : Math.max(0, +(v - (i && a[i - 1] != null ? a[i - 1] : 0)).toFixed(2))));
const lastOf = (a) => a.reduce((r, v) => (v == null ? r : v), null);

/* Each scenario's share of the model's members as a whole percentage, the shares adding up to exactly 100 (largest remainder), so
   no model shows 99% or 101%. Worked out from the member counts, the same numbers everywhere a share is printed. */
function sharesOf(groups) {
  const tot = groups.reduce((a, g) => a + g.n, 0) || 1, raw = groups.map((g) => (100 * g.n) / tot), out = raw.map(Math.floor);
  let left = 100 - out.reduce((a, v) => a + v, 0);
  raw.map((r, i) => [r - out[i], i]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).forEach(([, i]) => { if (left-- > 0) out[i] += 1; });
  return out;
}

/* One model's lines at the chosen level and orographic multiplier (the stored totals are at multiplier 1). `p50` is the median of
   all members' running totals; each scenario is the mean of its own members. */
function scenarioLines(m, level, orog) {
  const L = m.levels[level] || m.levels.mid, k = (a) => a.map((v) => (v == null ? null : v * orog)), p50 = k(L.p50), pcs = sharesOf(L.groups);
  return { p50, p50Step: stepsOf(p50), p10: k(L.p10), p90: k(L.p90), groups: L.groups.map((g, i) => { const cum = k(g.cum); return { w: g.w, n: g.n, pc: pcs[i], cum, step: stepsOf(cum) }; }) };
}

/* 'M x,y L x,y ...' from the values of consecutive steps; a running total starts at zero one step before its first value, and a
   gap (null) lifts the pen. */
function scenarioPath(m, vals, x, y, fromZero) {
  let d = '', pen = false;
  const pts = [...(fromZero ? [[m.t0 - m.step, 0]] : []), ...vals.map((v, i) => [m.t0 + i * m.step, v])];
  for (const [t, v] of pts) {
    if (v == null) { pen = false; continue; }
    d += `${pen ? 'L' : 'M'}${x(t).toFixed(1)},${y(v).toFixed(1)}`; pen = true;
  }
  return d;
}

function drawScenarios(host, data) {
  const all = data.models.filter((m) => !S.models || !S.models.length || S.models.includes(m.id));
  if (!all.length) {
    host.append(h('div', { class: 'empty' }, h('div', { class: 't' }, 'No scenario lines yet'), kvRows([['Reason', 'No stored run has been grouped for this resort'], ['Chosen models', S.models && S.models.length ? S.models.join(', ') : 'All']])));
    return;
  }
  if (SCEN_ISO && !all.some((m) => m.id === SCEN_ISO)) SCEN_ISO = null;
  const chips = h('div', { class: 'scen-chips' }), views = h('div', { class: 'seg', role: 'group', 'aria-label': 'Lines shown' }), metrics = h('div', { class: 'seg', role: 'group', 'aria-label': 'Values shown' });
  const split = h('p', { class: 'small', style: 'margin:0 0 8px' }), plot = h('div'), W = Math.max(300, host.clientWidth), level = S.level;
  const lines = new Map(all.map((m) => [m.id, scenarioLines(m, level, S.orog)]));
  const showScen = () => SCEN_VIEW !== 'med', showMed = () => SCEN_VIEW !== 'scen';
  const val = (g) => (SCEN_METRIC === 'cum' ? g.cum : g.step);
  const mr = 12, iw = W - ML - mr, ih = 280, top = MT + 6, bot = top + ih, H = bot + MB;
  const shown = () => all.filter((m) => !SCEN_ISO || m.id === SCEN_ISO);
  let focus = () => {};                       // set by paint(): fades every model but one

  // one time axis for every model (Unix seconds); a running total starts at 0 one step before its first value
  const tmin = Math.min(...all.map((m) => m.t0 - m.step)), tmax = Math.max(...all.map((m) => m.t0 + (m.n - 1) * m.step));
  const x = (t) => ML + ((t - tmin) / (tmax - tmin)) * iw;

  function paint() {
    const cumMode = SCEN_METRIC === 'cum';
    const med = (L) => (cumMode ? L.p50 : L.p50Step);
    // the scale holds still while the lines shown change, and follows the values shown
    const peak = cumMode ? Math.max(0.5, ...all.map((m) => Math.max(...lines.get(m.id).p90.map((v) => v || 0), ...lines.get(m.id).groups.flatMap((g) => g.cum.map((v) => v || 0)))))
      : Math.max(0.3, ...all.flatMap((m) => [...lines.get(m.id).p50Step, ...lines.get(m.id).groups.flatMap((g) => g.step)].map((v) => v || 0)));
    const ymax = niceMax(peak * (cumMode ? 1.05 : 1.1)), y = (v) => bot - (v / ymax) * ih;
    metrics.replaceChildren(...SCEN_METRICS.map(([k, label, tip]) => h('button', { type: 'button', 'aria-pressed': String(SCEN_METRIC === k), title: tip, onclick: () => { SCEN_METRIC = k; paint(); } }, label)));
    views.replaceChildren(...SCEN_VIEWS.map(([k, label, tip]) => h('button', { type: 'button', 'aria-pressed': String(SCEN_VIEW === k), title: tip, onclick: () => { SCEN_VIEW = k; paint(); } }, label)));
    chips.replaceChildren(...all.map((m) => h('button', { type: 'button', class: 'scen-chip', 'aria-pressed': String(SCEN_ISO === m.id), title: SCEN_ISO === m.id ? 'Show all models' : `Show only ${m.name}`,
      onclick: () => { SCEN_ISO = SCEN_ISO === m.id ? null : m.id; paint(); },
      onpointerenter: () => focus(m.id), onpointerleave: () => focus(null), onfocus: () => focus(m.id), onblur: () => focus(null) },
      h('i', { class: 'key-line', style: `border-color:${hueOf(m.id)};border-top-width:3px` }), m.short, m.init_utc ? h('span', { class: 'muted' }, fmtRun(m.init_utc)) : null)));
    // the isolated model in words, whichever lines are drawn: its median, and every scenario with its share (the shares add up to 100%)
    const iso = SCEN_ISO && all.find((m) => m.id === SCEN_ISO);
    split.hidden = !iso;
    if (iso) {
      const L = lines.get(iso.id);
      split.textContent = `${iso.short}, ${iso.members} members. By the end of the run: median ${inch(lastOf(L.p50))}; `
        + (L.groups.length === 1 ? `one scenario, 100% (${inch(lastOf(L.groups[0].cum))})`
          : `scenarios ${L.groups.map((g) => `${g.pc}% (${inch(lastOf(g.cum))})`).join(', ')}; total ${L.groups.reduce((a, g) => a + g.pc, 0)}%`);
    }
    const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `${cumMode ? 'Running snow total' : 'Snow per 6 hours'} by model at ${LEVEL_LABEL[level].toLowerCase()}; each model's median and its scenarios are the lines` });
    yGrid(svg, ML, iw, y, ticksFor(ymax, 4), tickFmt);

    // local midnights: a day tick and its label (every day when it fits, else every second or third)
    const days = [];
    for (let t = Math.ceil(tmin / 3600) * 3600; t <= tmax; t += 3600) if (hourOf(t) === 0) days.push(t);
    const stride = Math.max(1, Math.ceil(46 / Math.max(1, x(days[1] || tmax) - x(days[0] || tmin))));
    days.forEach((t, i) => {
      svg.append(s('line', { x1: x(t), x2: x(t), y1: top, y2: bot, class: 'grid' }));
      if (i % stride === 0) {
        const d = new Date(t * 1000);
        svg.append(s('text', { x: x(t), y: bot + 14, 'text-anchor': 'middle', style: 'font-size:11px' }, d.toLocaleDateString('en-US', { timeZone: CLOCK_TZ, weekday: 'short' }).slice(0, 2)));
        svg.append(s('text', { x: x(t), y: bot + 27, 'text-anchor': 'middle', class: 'ink2', style: 'font-size:11px' }, d.toLocaleDateString('en-US', { timeZone: CLOCK_TZ, month: 'short', day: 'numeric' })));
      }
    });
    const now = Date.now() / 1000;
    if (now > tmin && now < tmax) {
      svg.append(s('line', { x1: x(now), x2: x(now), y1: top, y2: bot, stroke: 'var(--when)', 'stroke-width': 1.5 }));
      svg.append(s('text', { x: x(now) + 4, y: top + 10, style: 'font-size:11px;font-weight:600;fill:var(--when)' }, 'Now'));
    }

    // an isolated model's running total also shows the spread of all its members (10 to 90%); per-step values have no such band
    const one = SCEN_ISO && all.find((m) => m.id === SCEN_ISO);
    if (one && cumMode) {
      const L = lines.get(one.id), up = L.p90.map((v, i) => [one.t0 + i * one.step, v]).filter((p) => p[1] != null), lo = L.p10.map((v, i) => [one.t0 + i * one.step, v]).filter((p) => p[1] != null);
      if (up.length) svg.append(s('path', { d: `M${x(one.t0 - one.step)},${y(0)}` + up.map(([t, v]) => `L${x(t)},${y(v)}`).join('') + [...lo].reverse().map(([t, v]) => `L${x(t)},${y(v)}`).join('') + `L${x(one.t0 - one.step)},${y(0)}Z`, fill: hueOf(one.id), opacity: 0.1 }));
    }
    const dot = (grp, m, t, v) => grp.append(s('circle', { cx: x(t), cy: y(v), r: 4, fill: hueOf(m.id), stroke: 'var(--page)', 'stroke-width': 2 }));
    // end labels of an isolated model: a scenario ending under the median is labelled below its dot, otherwise above, so they stay off the solid line
    const gy = (L, g) => y(lastOf(g.cum)) + (showMed() && lastOf(g.cum) < lastOf(L.p50) ? 17 : -7);
    for (const m of shown()) {
      const L = lines.get(m.id), grp = s('g', { class: 'scen-m', 'data-m': m.id });      // one group per model, so hovering can dim the others
      svg.append(grp);
      if (showScen()) L.groups.forEach((g) => {
        const v = val(g), last = v.reduce((a, q, i) => (q == null ? a : i), -1);
        // thin lines; a scenario holding few of the model's members is fainter (an isolated model's scenarios are all full strength)
        grp.append(s('path', { d: scenarioPath(m, v, x, y, cumMode), fill: 'none', stroke: hueOf(m.id), 'stroke-width': +(1.1 + 1.1 * g.w).toFixed(2), opacity: one ? 1 : +(0.4 + 0.6 * Math.min(1, g.w / 0.5)).toFixed(2), 'stroke-dasharray': SCEN_DASH, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
        if (last < 0) return;
        dot(grp, m, m.t0 + last * m.step, v[last]);
        if (one && cumMode) grp.append(s('text', { x: x(m.t0 + last * m.step) - 8, y: gy(L, g), 'text-anchor': 'end', class: 'ink halo', style: 'font-size:12px;font-weight:600' }, `${inch(v[last])}${L.groups.length > 1 ? ` · ${g.pc}%` : ''}`));
      });
      if (showMed()) {                                       // drawn last, on top of the scenarios
        const v = med(L), last = v.reduce((a, q, i) => (q == null ? a : i), -1);
        grp.append(s('path', { d: scenarioPath(m, v, x, y, cumMode), fill: 'none', stroke: hueOf(m.id), 'stroke-width': 2.5, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
        if (last >= 0) {
          dot(grp, m, m.t0 + last * m.step, v[last]);
          if (one && cumMode) {                              // above its dot, or below it when a scenario's label is already there
            const taken = showScen() ? L.groups.map((g) => gy(L, g)) : [], above = y(v[last]) - 7;
            grp.append(s('text', { x: x(m.t0 + last * m.step) - 8, y: taken.some((q) => Math.abs(q - above) < 15) ? y(v[last]) + 17 : above, 'text-anchor': 'end', class: 'ink halo', style: 'font-size:12px;font-weight:600' }, `median ${inch(v[last])}`));
          }
        }
      }
    }

    // hovering a model's chip or its line fades the other models (no repaint, so the chips and handlers stay)
    focus = (id) => {
      const on = id && !SCEN_ISO;
      svg.querySelectorAll('.scen-m').forEach((g) => g.classList.toggle('scen-dim', !!on && g.getAttribute('data-m') !== id));
    };
    const cross = s('line', { y1: top, y2: bot, stroke: 'var(--ink-2)', 'stroke-width': 1, opacity: 0 });
    svg.append(cross);
    const hit = s('rect', { x: ML, y: top, width: iw, height: ih, fill: 'transparent' });
    hit.addEventListener('pointermove', (e) => {
      const bb = svg.getBoundingClientRect(), px = ((e.clientX - bb.left) / bb.width) * W, py = ((e.clientY - bb.top) / bb.height) * H;
      const t = tmin + ((px - ML) / iw) * (tmax - tmin), rows = [];
      let tt = null, near = null, nd = Infinity;
      for (const m of shown()) {
        const i = Math.round((t - m.t0) / m.step), L = lines.get(m.id);
        if (i < 0 || i >= m.n) continue;
        const parts = [], ys = [];
        if (showMed() && med(L)[i] != null) { parts.push(`median ${f1(med(L)[i])}${IN}`); ys.push(med(L)[i]); }
        // a model with one scenario has nothing to add to its median, so a view showing both does not repeat it
        if (showScen() && !(showMed() && L.groups.length === 1)) for (const g of L.groups) if (val(g)[i] != null) { parts.push(`${f1(val(g)[i])}${IN}${L.groups.length > 1 ? ` ${g.pc}%` : ''}`); ys.push(val(g)[i]); }
        if (!parts.length) continue;
        tt = m.t0 + i * m.step;
        const d = Math.min(...ys.map((v) => Math.abs(y(v) - py)));          // how close this model's nearest line is to the pointer
        const row = [m.short, parts.join('  ·  '), hueOf(m.id)];
        if (d < nd) { nd = d; near = m.id; rows.unshift(row); } else rows.push(row);    // the focused model's row comes first
      }
      if (tt == null) { cross.setAttribute('opacity', 0); hideTip(); focus(null); return; }
      focus(near);
      cross.setAttribute('x1', x(tt)); cross.setAttribute('x2', x(tt)); cross.setAttribute('opacity', 1);
      showTip(e.clientX, e.clientY, (cumMode ? 'Total through ' : 'Snow in the 6 hours to ') + new Date(tt * 1000).toLocaleString('en-US', { timeZone: CLOCK_TZ, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric' }), rows);
    });
    hit.addEventListener('pointerleave', () => { cross.setAttribute('opacity', 0); hideTip(); focus(null); });
    svg.append(hit);
    plot.replaceChildren(svg);
  }
  paint();

  const computed = all.filter((m) => m.source === 'computed').map((m) => m.short);
  const note = h('p', { class: 'small muted', style: 'margin-top:10px;max-width:92ch' },
    `Each model's newest run in 6 hour steps (the models' own precipitation blocks), at ${LEVEL_LABEL[level].toLowerCase()}`
    + `${S.orog !== 1 ? `, with the ${S.orog}× orographic multiplier` : ''}. Accumulation is the running total from the start of the run; 6 h totals is the snow added in each step (the increments of the same line). `
    + `The solid line is the median over all of a model's members, the same quantile as the Accumulation views. `
    + `The dashed lines are scenarios: members whose storms arrive on a similar schedule with a similar total are grouped; thickness and the percentage are the share of the model's members in it, and a model's scenarios add up to 100%. `
    + `Hover a model's name or line to fade the others. Click a model to look at it alone and, in Accumulation, see the 10–90% spread of all its members.`
    + (computed.length ? ` ${computed.join(', ')}: grouped on request, not yet stored by the data job.` : ''));
  host.append(h('div', { class: 'scen-bar' }, metrics, views), chips, split, plot, note);
}
