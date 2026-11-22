'use strict';
/* Resort picker: one card per resort. */
start({
  nav: 'resorts', windowTools: true, skeleton: 'cards',
  async render(my) {
    const outlook = await api('/api/outlook', P());
    if (stale(my)) return;
    setTitle('Resorts', `${scopeText()}. ${winLabel()}`);
    const grid = h('div', { class: 'cards' });
    const rs = Object.entries(outlook.resorts).filter(([id]) => inScope(id)).sort((a, b) => b[1].total.p50 - a[1].total.p50);
    for (const [id, r] of rs) {
      const m = META.resorts.find((x) => x.id === id);
      grid.append(h('a', { class: 'card', href: `/resort/${id}` },
        h('div', { class: 'nm' }, m.name), h('div', { class: 'el' }, `${m.elev_ft.toLocaleString()} ft`),
        h('div', { class: 'big' }, inch(r.total.p50)), h('div', { class: 'rg' }, `10–90%: ${f1(r.total.p10)} to ${inch(r.total.p90)}. P(≥ ${S.TT}${IN}): ${pct(r.p_total_ge)}`),
        sparkline(r.spark.slice(0, META.horizon))));
    }
    clear($('#body')).append(grid);
  },
});
