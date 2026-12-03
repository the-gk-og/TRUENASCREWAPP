/* changeovers.js - the "Changeovers" view of an event's running order: under each act, what goes on
 * stage, what comes off and what stays before the next act, worked out on the server from each
 * act's equipment list (services/changeover.py, act.changeover in the running order JSON).
 * Admins can add a "Changeover" act between two acts, with a suggested length they confirm first.
 *
 * Hooks into running-order.js through RunningOrder.onRender / RunningOrder.refresh; the toggle is the
 * #roChangeovers button on the Running order tab and is remembered per browser.
 * Depends on sw-ui.js (SW.api, SW.form, SW.toast, SW.esc). Everything user-typed goes through SW.esc.
 */
(function () {
  'use strict';
  const RO = window.RunningOrder;
  if (!RO) return;
  const KEY = 'showwise-ro-changeovers';
  const esc = (s) => SW.esc(s);
  let on = false, P = null, CFG = null;
  try { on = localStorage.getItem(KEY) === '1'; } catch (e) { /* private window */ }

  const chips = (rows, cls, sign) => rows.map((x) => `<span class="sw-chip co-${cls}">${sign}${esc(x.text)}</span>`).join('');

  function box(a) {
    const c = a.changeover;
    const from = c.next_to_prev ? '' : ` <span class="sw-muted">(from ${esc(c.from_title)})</span>`;
    if (!c.changes) {
      return `<div class="co-box co-same"><div class="co-head"><i class="fas fa-right-left"></i>
        <span>No change before <strong>${esc(c.to_title)}</strong>${from}: same setup.</span></div></div>`;
    }
    const lines = [
      c.add.length ? `<div class="co-line"><span class="co-lab">On</span>${chips(c.add, 'add', '+ ')}</div>` : '',
      c.remove.length ? `<div class="co-line"><span class="co-lab">Off</span>${chips(c.remove, 'off', '− ')}</div>` : '',
      c.keep.length ? `<div class="co-line"><span class="co-lab">Stays</span>${chips(c.keep, 'keep', '')}</div>` : '',
    ].join('');
    const addBtn = CFG.canManage && !c.gap_id
      ? `<button type="button" class="btn btn-ghost btn-sm co-addgap" data-co-add="${a.id}" title="Add a Changeover act before ${esc(c.to_title)}"><i class="fas fa-plus"></i>Add a changeover (${c.minutes} min)</button>` : '';
    const hint = !c.gap_id ? `<span class="sw-chip plain" title="A suggestion from how much changes: it isn\u2019t in the plan until you add a changeover">suggest ~${c.minutes} min</span>` : '';
    return `<div class="co-box"><div class="co-head"><i class="fas fa-right-left"></i>
      <span>Changeover to <strong>${esc(c.to_title)}</strong>${from}</span>${hint}${addBtn}</div>${lines}</div>`;
  }

  function draw(p, list, cfg) {
    P = p; CFG = cfg;
    const btn = document.getElementById('roChangeovers');
    if (btn) { btn.setAttribute('aria-pressed', on ? 'true' : 'false'); btn.classList.toggle('co-on', on); }
    if (!on || !p.acts.length) return;
    let any = false;
    p.acts.forEach((a) => {
      if (!a.changeover) return;
      any = true;
      const el = list.querySelector(`:scope > .ro-act[data-id="${a.id}"]`);
      if (el) el.insertAdjacentHTML('beforeend', box(a));
    });
    if (!any) {
      list.insertAdjacentHTML('afterbegin', `<div class="co-box co-same co-empty"><div class="co-head"><i class="fas fa-circle-info"></i>
        <span>List each act's equipment (Edit an act → Equipment, one item per line like “Vocal mic x2”) to see what changes between acts.</span></div></div>`);
    }
  }

  async function addGap(rowId) {
    const ai = P.acts.findIndex((a) => a.id === rowId);
    const c = ai >= 0 ? P.acts[ai].changeover : null;
    if (!c) return;
    const desc = [c.add.length ? `On: ${c.add.map((x) => x.text).join(', ')}` : '',
      c.remove.length ? `Off: ${c.remove.map((x) => x.text).join(', ')}` : ''].filter(Boolean).join('\n');
    const added = await SW.form({
      title: 'Add a changeover', submitText: 'Add changeover',
      fields: [
        { type: 'info', text: `Adds a changeover between ${c.from_title} and ${c.to_title}. The length is a suggestion from how much changes; change it if you know better.` },
        { name: 'title', label: 'Title', required: true, value: 'Changeover' },
        { name: 'duration', label: 'Length', value: `${c.minutes} min` },
        { name: 'description', label: 'What changes', type: 'textarea', rows: 3, value: desc },
      ],
      onSubmit: async (v) => {
        const r = await SW.api('POST', `/events/${CFG.eventId}/crew-run/add`,
          { title: v.title, duration: v.duration, description: v.description, kind: 'Changeover' });
        const tree = [];
        P.acts.forEach((a, i) => {
          tree.push({ id: a.id, songs: a.songs.map((s) => s.id) });
          if (i === ai) tree.push({ id: r.id, songs: [] });
        });
        await SW.api('POST', `/events/${CFG.eventId}/crew-run/reorder`, { tree });
        return r;
      },
    });
    if (added) { SW.toast('Changeover added'); RO.refresh(); }
  }

  RO.onRender = draw;

  document.addEventListener('click', (e) => {
    if (e.target.closest('#roChangeovers')) {
      on = !on;
      try { localStorage.setItem(KEY, on ? '1' : '0'); } catch (err) { /* private window */ }
      RO.refresh();
      return;
    }
    const b = e.target.closest('[data-co-add]');
    if (b) { e.preventDefault(); addGap(Number(b.dataset.coAdd)).catch((err) => { if (err !== SW.CANCEL) SW.toast(err.message, 'error'); }); }
  });
})();
