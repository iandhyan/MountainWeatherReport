'use strict';
/* Resorts: one row per resort (most snow first), re-sortable, with a switch to group by state. A row opens the resort page. */
const SORTS = [['snow', 'Most snow'], ['name', 'Name'], ['elev', 'Elevation'], ['state', 'State']];
let RSORT = 'snow';
const stateOf = (m) => m.state || 'CO';      // the registry leaves the state off Colorado's resorts

start({
  nav: 'resorts', windowTools: true, skeleton: 'list',
  async render(my) {
    const [outlook, dg] = await Promise.all([api('/api/outlook', P()), terrainDigest()]);
    if (stale(my)) return;
    setTitle('Resorts', `${scopeText()}. ${winLabel()}`);
    const rows = Object.entries(outlook.resorts).filter(([id]) => inScope(id)).map(([id, r]) => ({ id, r, m: META.resorts.find((x) => x.id === id) }));
    const bySnow = (a, b) => b.r.total.p50 - a.r.total.p50;
    const order = { snow: bySnow, name: (a, b) => a.m.name.localeCompare(b.m.name), elev: (a, b) => b.m.elev_ft - a.m.elev_ft, state: bySnow }[RSORT];
    rows.sort(order);

    // open terrain from the terrain job's digest, under the name; a resort with a feed shows it, others show only the height
    const tb = dg ? Object.fromEntries(dg.resorts.map((t) => [t.id, t])) : {}, nowS = Date.now() / 1000;
    const fresh = new Set(dg ? dg.events.filter((e) => (e.on.trail || e.on.lift) && nowS - e.t < 86400).map((e) => e.id) : []);
    const terrainText = (t) => (t.lifts_only ? `${plural(t.lift[0], 'lift')} open` : `${t.trail[0]} of ${plural(t.trail[1], 'run')} open`);
    const rainText = (x) => `${pct(x.p)} chance of rain or mix${x.p50 >= 0.1 ? `, median ${x.p50.toFixed(1)}${IN}` : ''}`;
    const rowEl = ({ id, r, m }) =>h('a', { class: 'rl-row', href: `/resort/${id}` },
      h('span', { class: 'rl-nm' }, stateTab(id), m.name, fresh.has(id) ? h('span', { class: 'rl-new nbadge today', title: 'Terrain opened in the last 24 hours' }, 'New terrain') : null,
        h('small', {}, `${m.elev_ft.toLocaleString()} ft`, tb[id] ? h('span', { class: 'rl-t' }, ` · ${terrainText(tb[id])}`) : null, r.rain && r.rain.p >= 0.2 ? h('span', { class: 'rl-t' }, ` · ${rainText(r.rain)}`) : null)),
      h('span', { class: 'rl-sp' }, sparkline(r.spark.slice(0, META.horizon), 120, 30)),
      h('span', { class: 'rl-v' }, inch(r.total.p50)),
      h('span', { class: 'rl-r' }, `${f1(r.total.p10)} to ${inch(r.total.p90)}`),
      h('span', { class: 'rl-p' }, pct(r.p_total_ge)));

    const list = h('div', { class: 'panel rl' },
      h('div', { class: 'rl-head' }, h('span', {}, 'Resort'), h('span', {}, 'Snow by day'), h('span', {}, 'Median'), h('span', { title: '10th to 90th percentile of the window total across all ensemble members' }, '10–90% range'),
        h('span', { title: `Probability the window total is at least ${S.TT}${IN}` }, `≥${S.TT}${IN}`)));
    if (RSORT === 'state') {
      const states = [...new Set(rows.map((x) => stateOf(x.m)))].sort((a, b) => Object.keys(STATE_NAME).indexOf(a) - Object.keys(STATE_NAME).indexOf(b));
      for (const st of states) {
        const grp = rows.filter((x) => stateOf(x.m) === st);
        list.append(h('div', { class: 'rl-grp' }, STATE_NAME[st] || st, h('small', {}, `${grp.length} ${grp.length === 1 ? 'resort' : 'resorts'}`)), ...grp.map(rowEl));
      }
    } else list.append(...rows.map(rowEl));

    const sort = h('div', { class: 'rl-sort' }, 'Sort by',
      h('div', { class: 'seg', role: 'group', 'aria-label': 'Sort resorts' }, ...SORTS.map(([k, label]) =>
        h('button', { type: 'button', 'aria-pressed': String(RSORT === k), onclick: () => { RSORT = k; render(); } }, label))));
    clear($('#body')).append(sort, list);
  },
});
