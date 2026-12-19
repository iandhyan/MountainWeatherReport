'use strict';
/* Changes: every resort's window total now versus the run 24 hours earlier, plus how it moved over stored runs. */
start({
  nav: 'changes', windowTools: true,
  async render(my) {
    const data = await api('/api/changes', P()), o = await api('/api/outlook', P());
    if (stale(my)) return;
    const dod = data.dod;
    setTitle('Forecast changes', dod.available ? `${mdShort(dod.window[0])} to ${mdShort(dod.window[1])}. Compared with the ${fmtRun(dod.prev_init)} run (${dod.models.join(' + ')})` : null);
    const body = clear($('#body'));
    if (!dod.available) {
      const next = STATUS && STATUS.ingest && STATUS.ingest.next_check;
      body.append(h('div', { class: 'panel' }, h('div', { class: 'empty' }, h('div', { class: 't' }, 'Not enough history yet'),
        h('dl', { class: 'kv' },
          h('dt', {}, 'Runs stored'), h('dd', {}, String(data.stored)),
          h('dt', {}, 'First run'), h('dd', {}, data.first_init ? fmtRun(data.first_init) : '–'),
          h('dt', {}, 'Latest run'), h('dd', {}, data.last_init ? fmtRun(data.last_init) : '–'),
          h('dt', {}, 'Next check'), h('dd', {}, next ? fmtClock(next) : '–'),
          h('dt', {}, 'Needs'), h('dd', {}, 'A stored run from 24 h before the latest')))));
      return;
    }
    const rows = Object.entries(dod.by_loc).filter(([id]) => inScope(id)).sort((a, b) => b[1].delta.p50 - a[1].delta.p50);
    const tbl = h('table', { class: 'changes' }, h('thead', {}, h('tr', {}, h('th', {}, 'Resort'), h('th', {}, 'Now'), h('th', {}, '24 h earlier'), h('th', {}, 'Change'), h('th', {}, `P(≥ ${S.TT}${IN})`), h('th', {}, 'Median by run'))));
    const tb = h('tbody');
    for (const [id, c] of rows) {
      const sp = data.spark[id] || [];
      tb.append(h('tr', {}, h('td', {}, h('a', { href: `/resort/${id}?tab=changes` }, stateTab(id), resortName(id))),
        h('td', {}, inch(c.now.p50)), h('td', {}, inch(c.before.p50)), h('td', {}, deltaEl(c.delta.p50)),
        h('td', {}, pct(c.now.p_total_ge), ' ', h('span', { class: 'small' }, c.delta.p_total_ge == null ? '' : signed(c.delta.p_total_ge * 100, ' pts'))),
        h('td', { style: 'width:140px' }, sparkline(sp.map((x) => x.p50), 130, 26))));
    }
    tbl.append(tb);
    body.append(h('div', { class: 'panel' }, h('div', { class: 'tbl-wrap' }, tbl)));
  },
});
