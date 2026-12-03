/* input-list.js - an event's input list and mic plan (the "Inputs" tab).
 *
 * Three views of one set of data from GET /events/<id>/inputs:
 *   - channels: number, source, mic / DI, stand, radio, gear, notes (editable by admins)
 *   - per act: which channels each act uses, what for and who is on them
 *   - radio mics: who has each radio mic in each act, and the hand-overs between acts
 * Every change is saved straight away; the server sends the whole state back and we redraw.
 * Depends on sw-ui.js (SW.api, SW.confirm, SW.choice, SW.toast, SW.esc). Inputs and mics only.
 */
(function () {
  'use strict';
  const root = document.getElementById('ilRoot');
  if (!root) return;
  const esc = (s) => SW.esc(s);
  const EID = root.dataset.event;
  const MANAGE = root.dataset.manage === 'true';
  const $ = (id) => document.getElementById(id);
  let S = null;

  const chName = (c) => (c.channel == null ? '–' : c.channel);

  async function call(method, url, data, okMsg) {
    try {
      const r = await SW.api(method, url, data);
      if (r && r.channels) { S = r; draw(); }
      if (okMsg) SW.toast(okMsg, 'success');
      return r;
    } catch (e) {
      SW.toast(e.message, 'error');
      draw();                                       // put the field back to what is saved
      return null;
    }
  }

  async function load() {
    try { S = await SW.api('GET', `/events/${EID}/inputs`); draw(); } catch (e) { $('ilChannels').innerHTML = `<div class="sw-empty">${esc(e.message)}</div>`; }
  }

  /* ---------------------------------------------------------------- drawing */
  function keepFocus(fn) {
    const a = document.activeElement;
    const key = a && a.dataset && a.dataset.key;
    const pos = key && 'selectionStart' in a ? a.selectionStart : null;
    fn();
    if (!key) return;
    const again = document.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (again) { again.focus(); try { if (pos != null) again.setSelectionRange(pos, pos); } catch (e) { /* not a text box */ } }
  }

  function draw() {
    if (!S) return;
    keepFocus(() => { drawChannels(); drawActs(); drawRadio(); });
    document.querySelectorAll('[data-il-count]').forEach((n) => { n.textContent = S.channels.length; });
  }

  function cell(c, field, list, cls) {
    if (!MANAGE) return esc(c[field]);
    return `<input class="sw-input il-in ${cls || ''}" data-ch="${c.id}" data-field="${field}" data-key="c${c.id}-${field}"
      value="${esc(c[field] == null ? '' : c[field])}" ${list ? `list="${list}"` : ''} aria-label="${field}"
      ${field === 'channel' ? 'inputmode="numeric"' : ''}>`;
  }

  function gearCell(c) {
    if (!MANAGE) return esc(c.equipment);
    const opts = S.gear.map((g) => `<option value="${g.id}" ${g.id === c.equipment_id ? 'selected' : ''}>${esc(g.name)}</option>`).join('');
    return `<select class="sw-input il-in" data-ch="${c.id}" data-field="equipment_id" data-key="c${c.id}-gear" aria-label="Gear item">
      <option value="">—</option>${opts}</select>`;
  }

  function drawChannels() {
    const box = $('ilChannels');
    if (!S.channels.length) {
      box.innerHTML = `<div class="sw-empty">No inputs yet.${MANAGE
        ? (S.has_equipment ? ' Use <b>Suggest from running order</b> to start from each act\'s performers and equipment, or add channels by hand.'
          : ' Add performers and equipment to the acts in the Running order (e.g. “Vocal mic x2”, “Guitar/mic”, “Backing track”), then use <b>Suggest from running order</b>, or add channels by hand.')
        : ''}</div>`;
      return;
    }
    const dup = {};
    S.channels.forEach((c) => { if (c.channel != null) dup[c.channel] = (dup[c.channel] || 0) + 1; });
    const rows = S.channels.map((c) => `
      <tr class="${c.radio ? 'il-radio' : ''}">
        <td data-c="ch" class="il-ch ${dup[c.channel] > 1 ? 'il-dup' : ''}" ${dup[c.channel] > 1 ? 'title="Two channels have this number"' : ''}>${cell(c, 'channel', null, 'il-num')}</td>
        <td data-c="source">${cell(c, 'source')}</td>
        <td data-c="kind" data-label="Mic / DI">${cell(c, 'kind', 'ilKinds')}</td>
        <td data-c="stand" data-label="Stand">${cell(c, 'stand', 'ilStands')}</td>
        <td data-c="radio" data-label="Radio" class="il-c">${MANAGE ? `<input type="checkbox" data-ch="${c.id}" data-field="radio" data-key="c${c.id}-radio" ${c.radio ? 'checked' : ''} aria-label="Radio mic">`
          : (c.radio ? '<i class="fas fa-check" aria-label="Radio mic"></i>' : '')}</td>
        ${MANAGE || S.channels.some((x) => x.equipment) ? `<td data-c="gear" data-label="Gear">${gearCell(c)}</td>` : ''}
        <td data-c="notes" data-label="Notes">${cell(c, 'notes')}</td>
        <td data-c="acts" data-label="Acts" class="il-acts">${c.acts.map((n) => `<span class="sw-chip plain">${n}</span>`).join('')}</td>
        ${MANAGE ? `<td data-c="del" class="actions"><button class="btn btn-ghost btn-icon" data-il="del" data-id="${c.id}" title="Delete channel ${esc(chName(c))}" aria-label="Delete channel"><i class="fas fa-trash"></i></button></td>` : ''}
      </tr>`).join('');
    const gearHead = MANAGE || S.channels.some((x) => x.equipment) ? '<th>Gear</th>' : '';
    box.innerHTML = `<div class="sw-table-wrap"><table class="sw-table il-table">
      <thead><tr><th>Ch</th><th>Source</th><th>Mic / DI</th><th>Stand</th><th>Radio</th>${gearHead}<th>Notes</th><th title="Acts that use it">Acts</th>${MANAGE ? '<th></th>' : ''}</tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function drawActs() {
    const box = $('ilActs');
    if (!S.acts.length) { box.innerHTML = '<div class="sw-empty">The running order has no acts yet.</div>'; return; }
    box.innerHTML = S.acts.map((a) => {
      const quiet = !a.inputs.length && !a.equipment;
      if (quiet && !MANAGE) return '';
      const people = a.performers.split(/\n+/).map((s) => s.trim()).filter(Boolean);
      const dl = `ilP${a.id}`;
      const rows = a.inputs.map((i) => MANAGE ? `
        <div class="il-use">
          <span class="il-use-ch" title="${esc(i.source)}${i.kind ? ' · ' + esc(i.kind) : ''}">ch ${esc(i.channel == null ? '–' : i.channel)}</span>
          <input class="sw-input" data-use="${a.id}:${i.channel_id}" data-field="label" data-key="u${a.id}-${i.channel_id}-l" value="${esc(i.label)}" placeholder="${esc(i.source)}" aria-label="Used for">
          <input class="sw-input" data-use="${a.id}:${i.channel_id}" data-field="performer" data-key="u${a.id}-${i.channel_id}-p" value="${esc(i.performer)}" placeholder="Performer" list="${dl}" aria-label="Performer">
          <button class="btn btn-ghost btn-icon" data-il="unuse" data-use="${a.id}:${i.channel_id}" title="Take ch ${esc(i.channel)} off this act" aria-label="Remove"><i class="fas fa-xmark"></i></button>
        </div>` : '').join('');
      const free = S.channels.filter((c) => !a.inputs.some((i) => i.channel_id === c.id));
      const add = MANAGE && free.length ? `<select class="sw-input il-add" data-act="${a.id}" data-key="add${a.id}" aria-label="Add a channel to this act">
          <option value="">+ Add a channel…</option>${free.map((c) => `<option value="${c.id}">ch ${esc(chName(c))} ${esc(c.source)}</option>`).join('')}</select>` : '';
      const from = a.equipment ? `<div class="il-from"><span>Needs:</span> ${esc(a.equipment.replace(/\n+/g, ' · '))}</div>` : '';
      const unknown = MANAGE && a.unknown.length ? `<div class="il-from il-unknown" title="Not turned into inputs: add them by hand if they need a channel"><span>Not recognised:</span> ${esc(a.unknown.join(' · '))}</div>` : '';
      return `<div class="il-act ${quiet ? 'is-quiet' : ''}">
        <div class="il-act-head"><strong>${a.n}. ${esc(a.title)}</strong>${a.kind ? ` <span class="sw-chip plain">${esc(a.kind)}</span>` : ''}</div>
        <div class="il-summary">${a.summary ? esc(a.summary) : '<span class="il-none">No inputs</span>'}</div>
        ${from}${unknown}
        ${MANAGE ? `<datalist id="${dl}">${people.map((p) => `<option value="${esc(p.replace(/\s*[-–—:(].*$/, ''))}">`).join('')}</datalist>${rows}${add}` : ''}
      </div>`;
    }).join('');
  }

  function drawRadio() {
    const box = $('ilRadio');
    const R = S.radio;
    if (!R.channels.length) {
      box.innerHTML = `<div class="sw-empty">No radio mics in the input list.${MANAGE ? ' Tick <b>Radio</b> on a channel to plan who has it in each act.' : ''}</div>`;
      return;
    }
    const acts = S.acts.filter((a) => a.inputs.length || a.equipment);
    const head = R.channels.map((c) => `<th>ch ${esc(chName(c))}<span class="sub">${esc(c.source)}</span></th>`).join('');
    const body = acts.map((a) => `<tr><th scope="row">${a.n}. ${esc(a.title)}</th>${R.channels.map((c) => {
      const v = R.plan[`${c.id}:${a.id}`];
      const used = v !== undefined;
      if (!MANAGE) return `<td>${used ? esc(v || '✓') : ''}</td>`;
      return `<td><input class="sw-input il-rf ${used ? 'is-used' : ''}" data-use="${a.id}:${c.id}" data-field="performer" data-radio="1"
        data-key="r${a.id}-${c.id}" value="${esc(v || '')}" placeholder="${used ? 'in use' : ''}" aria-label="Who has ${esc(c.source)} in ${esc(a.title)}"></td>`;
    }).join('')}</tr>`).join('');
    const swaps = R.swaps.length ? `<h4 class="il-h4">Hand-overs</h4><ul class="il-swaps">${R.swaps.map((s) => `<li>${swapText(s)}</li>`).join('')}</ul>` : '';
    box.innerHTML = `<div class="sw-table-wrap"><table class="sw-table il-matrix"><thead><tr><th>Act</th>${head}</tr></thead><tbody>${body}</tbody></table></div>
      ${MANAGE ? '<p class="sw-hint">Type who has each radio mic in each act. Clear a box to take that mic off the act.</p>' : ''}${swaps}`;
  }

  function swapText(s) {
    const ch = `<strong>${esc(s.channel)}</strong>`;
    if (!s.after) return `${ch}: to ${esc(s.to)} for ${esc(s.before)}`;
    if (!s.to) return `${ch}: back from ${esc(s.from)} after ${esc(s.after)}`;
    if (!s.from) return `${ch}: to ${esc(s.to)} before ${esc(s.before)}`;
    return `${ch}: ${esc(s.from)} → ${esc(s.to)} before ${esc(s.before)}`;
  }

  /* ---------------------------------------------------------------- editing */
  if (MANAGE) {
    root.closest('[data-pane]').addEventListener('change', (e) => {
      const t = e.target;
      if (t.dataset.ch) {
        const v = t.type === 'checkbox' ? t.checked : t.value;
        call('PUT', `/events/inputs/channels/${t.dataset.ch}`, { [t.dataset.field]: v });
      } else if (t.dataset.use) {
        const [act, ch] = t.dataset.use.split(':').map(Number);
        const data = { act_id: act, channel_id: ch, [t.dataset.field]: t.value.trim() };
        if (t.dataset.radio && !t.value.trim()) data.remove = true;
        call('PUT', `/events/${EID}/inputs/use`, data);
      } else if (t.classList.contains('il-add') && t.value) {
        call('PUT', `/events/${EID}/inputs/use`, { act_id: Number(t.dataset.act), channel_id: Number(t.value) });
      }
    });
    root.closest('[data-pane]').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && e.target.matches('input.sw-input')) { e.preventDefault(); e.target.blur(); }
    });
  }

  const actions = {
    async suggest() {
      let mode = 'replace';
      if (S && S.channels.length) {
        mode = await SW.choice('You already have an input list. The suggestion reads every act\'s performers and equipment again.',
          [{ label: 'Replace my list', value: 'replace', danger: true }, { label: 'Add after my list', value: 'add' }],
          { title: 'Suggest from running order' });
        if (!mode) return;
      }
      const r = await call('POST', `/events/${EID}/inputs/suggest`, { mode });
      if (r) SW.toast(`${S.channels.length} channels - check and edit them`, 'success');
    },
    add() { return call('POST', `/events/${EID}/inputs/channels`, {}).then(() => {
      const last = document.querySelector('.il-table tbody tr:last-child [data-field="source"]');
      if (last) { last.focus(); last.select(); }
    }); },
    renumber() { return call('POST', `/events/${EID}/inputs/renumber`, {}, 'Channels renumbered'); },
    async clear() {
      if (await SW.confirm('Delete every channel in the input list, and who is on them? This can\'t be undone.', { danger: true, okText: 'Delete all' }))
        call('DELETE', `/events/${EID}/inputs`, undefined, 'Input list cleared');
    },
    async del(b) {
      const c = S.channels.find((x) => String(x.id) === b.dataset.id);
      if (await SW.confirm(`Delete ch ${chName(c)} ${c.source}${c.acts.length ? ` (used by ${c.acts.length} act${c.acts.length > 1 ? 's' : ''})` : ''}?`, { danger: true, okText: 'Delete' }))
        call('DELETE', `/events/inputs/channels/${c.id}`);
    },
    unuse(b) {
      const [act, ch] = b.dataset.use.split(':').map(Number);
      return call('PUT', `/events/${EID}/inputs/use`, { act_id: act, channel_id: ch, remove: true });
    },
  };
  root.closest('[data-pane]').addEventListener('click', (e) => {
    const b = e.target.closest('[data-il]');
    if (b && actions[b.dataset.il]) { e.preventDefault(); actions[b.dataset.il](b); }
  });

  load();
})();
