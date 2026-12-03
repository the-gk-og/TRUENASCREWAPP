/* running-order.js - an event's running order: acts / segments (a band, a changeover, the interval),
 * each with its songs. Planned times come from the server (worked out from the order and lengths);
 * the live clock records when each act and song actually starts, and shows how late the show is.
 *
 *   RunningOrder.init({ eventId, canManage, data, title })   // data = page_data.running_order
 *
 * Managers can click a title or length to change it in place (Enter saves, Esc cancels), delete
 * with an Undo toast, and duplicate an act. On a phone a row's tools sit in a ⋯ menu beside Start.
 *
 * Depends on sw-ui.js (SW.api, SW.form, SW.confirm, SW.toast, SW.undoToast, SW.esc) and SortableJS (optional).
 * Everything user-typed is escaped with SW.esc before it touches innerHTML.
 */
(function () {
  'use strict';
  const RO = (window.RunningOrder = {});
  const esc = (s) => SW.esc(s);
  let CFG, P, list, sortables = [], tick = null, poll = null, busy = false;

  /* ---------------------------------------------------------------- time helpers */
  const parse = (iso) => (iso ? new Date(iso) : null);           // naive ISO = the venue's wall clock
  const serverNow = () => SWClock.now();               // the room's shared clock (sw-clock.js)
  function clock(iso) {
    if (!iso) return '';
    const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16);
    return `${h % 12 || 12}:${m} ${h < 12 ? 'am' : 'pm'}`;
  }
  function len(mins) {
    if (mins == null) return '';
    const s = Math.round(mins);
    return s >= 60 ? `${Math.floor(s / 60)} h ${String(s % 60).padStart(2, '0')} min` : `${s} min`;
  }
  function mmss(ms) {
    const t = Math.max(0, Math.floor(ms / 1000)), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
  }
  function late(mins) {
    const m = Math.round(mins);
    if (!m) return 'on time';
    return `${len(Math.abs(m))} ${m > 0 ? 'late' : 'early'}`;
  }
  const lateClass = (mins) => (Math.abs(mins) <= 2 ? 'ok' : mins > 10 ? 'bad' : 'warn');

  /* ---------------------------------------------------------------- data */
  const flat = () => P.acts.flatMap((a) => [a, ...a.songs]);
  const byId = (id) => flat().find((x) => x.id === Number(id));
  function actOf(row) { return row.parent_id ? P.acts.find((a) => a.id === row.parent_id) : null; }

  function load(data) {
    P = data;
    SWClock.hint(P.now);
    render();
  }
  async function refresh() {
    try { load(await SW.api('GET', `/events/${CFG.eventId}/running-order`)); }
    catch (err) { SW.toast(err.message, 'error'); }
  }
  const whenIdle = async () => { for (let i = 0; busy && i < 200; i++) await new Promise((r) => setTimeout(r, 50)); };
  async function mutate(fn) {
    if (busy) return;
    busy = true;
    try { const r = await fn(); if (r && r.acts) load(r); else await refresh(); }
    catch (err) {
      if (err && err.payload && err.payload.acts) load(err.payload);    // out of date: show what's true now
      if (err !== SW.CANCEL) SW.toast(err.message, 'error');
    }
    finally { busy = false; }
  }
  const LONG_UNDO = 30000;                     // a live show: time to look away and still undo
  // After Go / End / Clear times: say what happened, with Undo (the same Undo as the show caller)
  function liveUndoToast() {
    if (!P.undo_what) return;
    const expect = P.undo_what;
    SW.toast(expect, 'ok', { action: 'Undo', duration: LONG_UNDO, onAction: () => undoLive(expect) });
  }
  async function undoLive(expect) {
    await whenIdle();
    mutate(async () => {
      const r = await SW.api('POST', `/events/${CFG.eventId}/running-order/undo`, expect ? { expect } : {});
      SW.toast(`Undone: ${r.undone}`);
      return r;
    });
  }

  /* ---------------------------------------------------------------- drawing */
  function actual(r) {
    if (!r.started_at) return '';
    const parts = [];
    if (r.live) parts.push(`<span class="sw-chip ${lateClass(r.late || 0)}"><i class="fas fa-circle ro-dot"></i>On since ${clock(r.started_at)}${r.late != null && Math.round(r.late) ? ` · ${late(r.late)}` : ''}</span>`);
    else {
      const over = r.length != null && r.actual_length != null ? r.actual_length - r.length : null;
      parts.push(`<span class="sw-chip plain" title="Actual start and length">Started ${clock(r.started_at)}${r.late != null && Math.round(r.late) ? ` (${late(r.late)})` : ''}`
        + `${r.actual_length != null ? ` · ran ${r.actual_length < 1 ? mmss(r.actual_length * 60000) : len(r.actual_length)}` : ''}</span>`);
      if (over != null && Math.round(over) >= 1) parts.push(`<span class="sw-chip ${lateClass(over)}">${Math.round(over)} min over</span>`);
    }
    return parts.join('');
  }
  function buttons(r, song) {
    if (!CFG.canManage) return '';
    const t = song ? 'song' : 'act';
    return `<div class="ro-btns">
      <button class="btn btn-ghost btn-icon ro-go" data-ro="go" data-id="${r.id}" title="Start this ${t} now" aria-label="Start ${esc(r.title)} now"><i class="fas fa-play" aria-hidden="true"></i><span class="ro-go-label">Start</span></button>
      <span class="ro-tools">${TOOLS(song).map(([k, icon, label]) =>
        `<button class="btn btn-ghost btn-icon" data-ro="${k}" data-id="${r.id}" title="${label}" aria-label="${label.replace(/ \(.*\)$/, '')} ${esc(r.title)}"><i class="fas ${icon}" aria-hidden="true"></i></button>`).join('')}</span>
      <button class="btn btn-ghost btn-icon ro-more" data-ro="more" data-id="${r.id}" title="More" aria-label="More for ${esc(r.title)}" aria-haspopup="menu"><i class="fas fa-ellipsis"></i></button></div>`;
  }
  const TOOLS = (song) => [['up', 'fa-arrow-up', 'Move up'], ['down', 'fa-arrow-down', 'Move down'], ['edit', 'fa-pen', 'Edit'],
    ...(song ? [] : [['dup', 'fa-clone', 'Duplicate (with its songs)']]), ['del', 'fa-trash', 'Delete']];
  // Click-to-edit targets: only for people who can change the running order
  function editable(r, field, html, cls) {
    if (!CFG.canManage) return html ? `<span class="${cls || ''}">${html}</span>` : '';
    const tip = field === 'title' ? 'Click to rename' : 'Click to change the length';
    return `<span class="ro-edit ${cls || ''}" data-edit="${field}" data-id="${r.id}" role="button" tabindex="0" title="${tip}">${html}</span>`;
  }
  function state(r) {
    return (r.live ? ' ro-on' : '') + (r.started_at && !r.live ? ' ro-done' : '') + (P.next_id === r.id && P.started ? ' ro-next' : '');
  }
  function songHtml(s) {
    return `<div class="ro-row ro-song${state(s)}" data-id="${s.id}">
      ${CFG.canManage ? '<span class="handle ro-h-song" title="Drag to reorder or move to another act"><i class="fas fa-grip-vertical"></i></span>' : ''}
      <span class="ro-sn">${s.n}</span>
      <span class="ro-time">${P.timed ? clock(s.planned) : ''}</span>
      <div class="ro-main"><div class="ro-title">${editable(s, 'title', esc(s.title))}</div>
        <div class="ro-meta">${s.duration ? editable(s, 'duration', esc(s.duration), 'ro-len')
          : CFG.canManage ? editable(s, 'duration', '+ length', 'ro-len ro-add-len') : ''}${actual(s)}</div>
        ${s.description || s.notes ? `<div class="ro-notes">${esc([s.description, s.notes].filter(Boolean).join('\n'))}</div>` : ''}</div>
      ${buttons(s, true)}</div>`;
  }
  function actHtml(a) {
    const quiet = a.quiet ? ' ro-quiet' : '';
    let length = a.duration ? editable(a, 'duration', `<i class="fas fa-hourglass-half"></i>${esc(a.duration)}`, 'sw-chip plain')
      : CFG.canManage && !a.songs_length ? editable(a, 'duration', '+ length', 'ro-len ro-add-len') : '';
    if (!a.duration && a.songs_length) length = CFG.canManage
      ? editable(a, 'duration', `<i class="fas fa-hourglass-half"></i>${len(a.songs_length)}`, 'sw-chip plain')
      : `<span class="sw-chip plain" title="The songs' lengths added up"><i class="fas fa-hourglass-half"></i>${len(a.songs_length)}</span>`;
    else if (a.duration && a.songs_length && a.minutes != null && Math.round(a.songs_length) > Math.round(a.minutes))
      length += `<span class="sw-chip warn" title="The songs add up to more than the act's length">Songs add up to ${len(a.songs_length)}</span>`;
    const songs = a.songs.length ? `<span class="sw-chip plain">${a.songs.length} song${a.songs.length === 1 ? '' : 's'}</span>` : '';
    return `<div class="ro-act${quiet}" data-id="${a.id}">
      <div class="ro-row ro-act-row${state(a)}">
        ${CFG.canManage ? '<span class="handle ro-h-act" title="Drag to reorder"><i class="fas fa-grip-vertical"></i></span>' : ''}
        <span class="num">${a.n}</span>
        <span class="ro-time">${P.timed ? clock(a.planned) : ''}</span>
        <div class="ro-main">
          <div class="ro-title">${editable(a, 'title', esc(a.title))}${a.kind ? ` <span class="sw-chip ro-kind">${esc(a.kind)}</span>` : ''}</div>
          <div class="ro-meta">${length}${songs}${actual(a)}</div>
          ${a.performers ? `<div class="ro-notes ro-who" title="Performers"><i class="fas fa-users"></i> ${esc(a.performers.split('\n').join(', '))}</div>` : ''}
          ${a.equipment ? `<div class="ro-notes ro-needs" title="Equipment needed"><i class="fas fa-plug"></i> ${esc(a.equipment.split('\n').join(', '))}</div>` : ''}
          ${a.description ? `<div class="ro-notes">${esc(a.description)}</div>` : ''}
          ${a.notes ? `<div class="ro-notes sw-muted">${esc(a.notes)}</div>` : ''}
        </div>
        ${buttons(a, false)}
      </div>
      <div class="ro-songs" data-act="${a.id}">${a.songs.map(songHtml).join('')}</div>
      ${CFG.canManage && !a.quiet || CFG.canManage && a.songs.length ? `<form class="ro-addsong" data-act="${a.id}" autocomplete="off">
        <input type="text" name="title" class="sw-input" maxlength="200" placeholder="+ Add a song to ${esc(a.title)}" aria-label="Add a song to ${esc(a.title)}">
        <input type="text" name="duration" class="sw-input ro-addsong-len" maxlength="50" placeholder="Length" aria-label="Song length">
        <button type="submit" class="btn btn-ghost btn-sm" title="Add song"><i class="fas fa-plus"></i></button></form>` : ''}
    </div>`;
  }

  function render() {
    const focus = document.activeElement && document.activeElement.closest('.ro-addsong');
    const focusAct = focus ? focus.dataset.act : null, focusName = focus ? document.activeElement.name : null;
    list.innerHTML = P.acts.map(actHtml).join('');
    if (RO.onRender) RO.onRender(P, list, CFG);          // add-ons (changeovers.js) draw into the list
    document.getElementById('runEmpty').hidden = P.acts.length > 0;
    document.getElementById('runCount').textContent = P.count;
    document.querySelectorAll('.ev-tabs [data-tab="run"] .n').forEach((n) => { n.textContent = P.count; });
    const total = document.getElementById('runTotal');
    let t = '';
    if (P.timed) {
      t = `Runs ${len(P.total)}, finishing about ${clock(P.end)}`;
      if (P.missing) t += ` · ${P.missing} act${P.missing === 1 ? ' has' : 's have'} no length`;
    } else if (P.acts.length) t = 'Add lengths to see when each act starts.';
    total.textContent = t;
    if (focusAct) {
      const f = list.querySelector(`.ro-addsong[data-act="${focusAct}"] [name="${focusName}"]`);
      if (f) f.focus();
    }
    drawLive();
    makeSortable();
  }

  function drawLive() {
    const box = document.getElementById('roLive');
    const cur = P.current_id ? byId(P.current_id) : null;
    box.hidden = !P.started;
    box.classList.toggle('on', !!cur);
    if (P.started) {
      document.getElementById('roLiveTag').textContent = cur ? 'Live' : P.finished ? 'Finished' : 'Paused';
      const act = cur ? actOf(cur) : null;
      document.getElementById('roNow').textContent = cur ? cur.title : P.finished ? 'The running order has finished' : 'Nothing on stage';
      document.getElementById('roNowSub').textContent = act ? ` · ${act.title}` : '';
      const d = document.getElementById('roDrift');
      if (P.drift != null) {
        d.className = `ro-live-drift ${lateClass(P.drift)}`;
        d.textContent = (P.finished ? `Finished ${late(P.drift)}` : `Running ${late(P.drift)}`)
          + (P.expected_end && !P.finished ? ` · finish about ${clock(P.expected_end)} (planned ${clock(P.end)})` : '');
      } else if (P.other_day) {
        d.className = 'ro-live-drift';
        d.textContent = 'These times were recorded on another day (a run-through?)'
          + (CFG.canManage ? ', so they\u2019re not compared with the plan. Press Clear times before the show.' : '.');
      } else d.textContent = '';
    }
    tickClock();
    clearTimeout(tick);
    // Redraw just after each second ticks over, so the timer never skips or repeats a second
    if (cur) tick = setTimeout(function everySecond() {
      tickClock();
      tick = setTimeout(everySecond, SWClock.msToNextSecond() + 15);
    }, SWClock.msToNextSecond() + 15);

    const ctl = document.getElementById('roControls');
    if (ctl) {
      ctl.hidden = !P.acts.length;
      const nxt = P.next_id ? byId(P.next_id) : null, b = document.getElementById('roNext');
      b.disabled = !nxt;
      b.querySelector('span').textContent = !nxt ? 'Nothing left' : P.started ? `Next: ${nxt.title}` : `Start the show: ${nxt.title}`;
      document.getElementById('roStop').hidden = !P.live;
      document.getElementById('roReset').hidden = !P.started;
      let u = document.getElementById('roUndo');
      if (!u) {
        u = document.createElement('button');
        u.className = 'btn btn-ghost'; u.id = 'roUndo'; u.type = 'button';
        u.innerHTML = '<i class="fas fa-rotate-left"></i><span></span>';
        u.addEventListener('click', () => undoLive(P.undo_what));
        ctl.appendChild(u);
      }
      u.hidden = !P.undo_what;
      u.querySelector('span').textContent = P.undo_what ? `Undo ${P.undo_what}` : 'Undo';
      u.title = 'Take back the last Go, End or Clear times, from here or the show caller';
    }
    schedulePoll();
  }
  function tickClock() {
    const el = document.getElementById('roElapsed'), cur = P.current_id ? byId(P.current_id) : null;
    if (!cur) { el.textContent = ''; return; }
    const ms = serverNow() - parse(cur.started_at).getTime();
    const of = cur.length != null ? cur.length * 60000 : null;
    el.textContent = mmss(ms) + (of != null ? ` / ${mmss(of)}` : '');
    el.classList.toggle('over', of != null && ms > of);
  }

  /* ---------------------------------------------------------------- ordering */
  const orderFrom = (acts) => acts.map((a) => ({ id: a.id, songs: a.songs.map((s) => s.id) }));
  function domOrder() {
    return [...list.querySelectorAll(':scope > .ro-act')].map((a) => ({
      id: Number(a.dataset.id),
      songs: [...a.querySelectorAll('.ro-songs > .ro-song')].map((s) => Number(s.dataset.id)),
    }));
  }
  const saveOrder = (order) => mutate(async () => {
    await SW.api('POST', `/events/${CFG.eventId}/crew-run/reorder`, { tree: order });
  });
  function move(id, dir) {
    const order = orderFrom(P.acts);
    const ai = order.findIndex((a) => a.id === id);
    if (ai >= 0) {                                         // an act, with its songs
      const to = ai + dir;
      if (to < 0 || to >= order.length) return;
      [order[ai], order[to]] = [order[to], order[ai]];
      return saveOrder(order);
    }
    const a = order.find((x) => x.songs.includes(id));
    if (!a) return;
    const si = a.songs.indexOf(id), to = si + dir;
    a.songs.splice(si, 1);
    if (to >= 0 && to <= a.songs.length) a.songs.splice(to, 0, id);
    else {                                                 // off the end of the set: into the next / previous act
      const ni = order.indexOf(a) + dir;
      if (ni < 0 || ni >= order.length) return;
      if (dir < 0) order[ni].songs.push(id); else order[ni].songs.unshift(id);
    }
    return saveOrder(order);
  }
  function makeSortable() {
    sortables.forEach((s) => s.destroy());
    sortables = [];
    if (!CFG.canManage || !window.Sortable) return;
    const onEnd = () => saveOrder(domOrder());
    sortables.push(Sortable.create(list, { handle: '.ro-h-act', draggable: '.ro-act', animation: 150, onEnd }));
    list.querySelectorAll('.ro-songs').forEach((el) => sortables.push(Sortable.create(el, {
      group: 'ro-songs', handle: '.ro-h-song', draggable: '.ro-song', animation: 150, onEnd,
    })));
  }

  /* ---------------------------------------------------------------- adding */
  async function addAct(v) {
    return SW.api('POST', `/events/${CFG.eventId}/crew-run/add`, v);
  }
  async function addSong(actId, v) {
    return SW.api('POST', `/events/${CFG.eventId}/crew-run/add`, { ...v, parent_id: actId });
  }

  function quickAct(form) {
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const v = Object.fromEntries(new FormData(form).entries());
      let title = (v.title || '').trim();
      if (!title) return;
      const last = P.acts[P.acts.length - 1];
      const song = /^[-•*–]/.test(title) && last;
      title = title.replace(/^[-•*–]\s*/, '');
      mutate(async () => {
        if (song) await addSong(last.id, { title, duration: v.duration.trim() });
        else await addAct({ title, duration: v.duration.trim(), kind: v.kind.trim() });
        form.reset(); form.title.focus();
      }).then(() => { const r = list.lastElementChild; if (r) r.scrollIntoView({ block: 'nearest' }); });
    });
  }

  // A table copied from Word, Excel or Google Docs arrives as HTML on the clipboard: keep its
  // cells (line breaks inside a cell matter: "Concert Band:" then its songs) so the server can
  // read the columns by their headings. Anything else is sent as typed text.
  function tableFromHtml(html) {
    const doc = new DOMParser().parseFromString(html, 'text/html');
    const table = doc.querySelector('table');
    if (!table) return null;
    const cellText = (cell) => {
      const c = cell.cloneNode(true);
      c.querySelectorAll('br').forEach((b) => b.replaceWith('\n'));
      c.querySelectorAll('p, li, div, h1, h2, h3, h4, h5, h6').forEach((b) => b.append('\n'));
      return c.textContent.split('\n').map((l) => l.replace(/\s+/g, ' ').trim()).filter(Boolean).join('\n');
    };
    const rows = [...table.querySelectorAll('tr')].map((tr) => [...tr.children]
      .filter((c) => /^T[DH]$/.test(c.tagName)).map(cellText));
    return rows.filter((r) => r.some((c) => c)).length ? rows : null;
  }

  async function paste() {
    let table = null, pasted = null;
    const done = SW.form({
      title: 'Paste a running order', submitText: 'Add these', wide: true,
      fields: [{ type: 'info', text: 'Copy the running order table from Word, Excel or Google Docs and paste it here: '
                 + 'columns like Act, Name, Timing, Performers/Students and Equipment are picked up from the headings, '
                 + 'and songs listed under an act\u2019s name become its songs. Or type one act per line '
                 + '(Act | Length | Type | Notes) with its songs under it starting with \u201c-\u201d.' },
               { name: 'text', label: 'Running order', type: 'textarea', rows: 12, required: true,
                 placeholder: 'The Openers | 30 min | Band\n- First song | 3:45\n- Second song | 4:10\nChangeover | 15 min | Changeover\nHeadliner | 60 min | Band\n- Opener | 4:00' }],
      onSubmit: async (v) => {
        const useTable = table && v.text === pasted;
        const r = await SW.api('POST', `/events/${CFG.eventId}/running-order/import`,
          useTable ? { table } : { text: v.text });
        return r;
      },
    });
    const ta = [...document.querySelectorAll('.sw-dialog textarea[name="text"]')].pop();
    if (ta) {
      ta.addEventListener('paste', (e) => {
        const html = e.clipboardData && e.clipboardData.getData('text/html');
        const rows = html ? tableFromHtml(html) : null;
        if (!rows) { table = null; return; }
        e.preventDefault();
        table = rows;
        pasted = rows.map((r) => r.map((c) => c.replace(/\n/g, ' / ')).join(' | ')).join('\n');
        ta.value = pasted;
      });
    }
    const r = await done;
    if (r) {
      SW.toast(`Added ${r.acts} act${r.acts === 1 ? '' : 's'}` + (r.songs ? ` and ${r.songs} song${r.songs === 1 ? '' : 's'}` : ''));
      refresh();
    }
  }

  async function edit(id) {
    const row = byId(id);
    if (!row) return;
    if (await SW.runForm({ eventId: CFG.eventId, item: row })) { SW.toast('Saved'); refresh(); }
  }

  // Deletes straight away; the toast's Undo puts it back where it was (songs, people, times and all)
  function remove(id) {
    const row = byId(id);
    if (!row) return;
    const what = row.parent_id ? `the song “${row.title}”` : row.songs.length
      ? `“${row.title}” and its ${row.songs.length} song${row.songs.length === 1 ? '' : 's'}` : `“${row.title}”`;
    // A row that's on now, or has run, holds the night's recorded times: ask first
    const rows = [row, ...(row.songs || [])];
    const isLive = rows.some((x) => x.live), ran = rows.some((x) => x.started_at);
    return (async () => {
      if (isLive || ran) {
        const msg = isLive ? `${row.title} is on now. Delete it? Every screen following the show will move on, and its recorded times go with it.`
          : `${row.title} has already run. Delete it and its recorded times?`;
        if (!(await SW.confirm(msg, { danger: true, okText: 'Delete' }))) return;
      }
      return mutate(async () => {
        const r = await SW.api('DELETE', `/events/crew-run/${id}/delete`);
        SW.toast(`Deleted ${what}`, 'ok', { action: 'Undo', duration: ran ? LONG_UNDO : 10000, onAction: async () => {
          await whenIdle();
          mutate(async () => { const p = await SW.api('POST', `/events/${CFG.eventId}/crew-run/restore`, { item: r.undo }); SW.toast('Put back'); return p; });
        } });
      });
    })();
  }

  // Delete every act and song; the toast's Undo puts the whole running order back
  async function clearAll() {
    const acts = P.acts.length, songs = P.acts.reduce((n, a) => n + a.songs.length, 0);
    if (!acts) { SW.toast('The running order is already empty'); return; }
    const what = `all ${acts} act${acts === 1 ? '' : 's'}` + (songs ? ` and ${songs} song${songs === 1 ? '' : 's'}` : '');
    const warn = P.live ? '\n\nThe show is running: every screen following it will stop, and all the recorded times go too.'
      : P.started ? '\n\nThe times recorded on the night go too.' : '';
    if (!(await SW.confirm(`Delete ${what} from the running order?${warn}`, { danger: true, okText: 'Delete all' }))) return;
    return mutate(async () => {
      const r = await SW.api('DELETE', `/events/${CFG.eventId}/running-order`);
      SW.toast(`Deleted ${what}`, 'ok', { action: 'Undo', duration: LONG_UNDO, onAction: async () => {
        await whenIdle();
        mutate(async () => { const p = await SW.api('POST', `/events/${CFG.eventId}/running-order/restore-all`, { items: r.undo }); SW.toast('Put back'); return p; });
      } });
      return r;
    });
  }

  function duplicate(id) {
    return mutate(async () => {
      const r = await SW.api('POST', `/events/crew-run/${id}/duplicate`);
      setTimeout(() => {
        const el = list.querySelector(`.ro-act[data-id="${r.id}"]`);
        if (el) { el.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); el.classList.add('ro-flash'); }
      });
      const copy = (r.acts || []).find((a) => a.id === r.id);
      SW.toast(`Duplicated${r.next_id === r.id ? ': the copy is Next now' : ''}. Rename it by clicking its title`, 'ok', {
        action: 'Undo', duration: 15000, onAction: async () => {
          await whenIdle();
          mutate(async () => { await SW.api('DELETE', `/events/crew-run/${r.id}/delete`); SW.toast('Copy removed'); });
        } });
      void copy;
      return r;
    });
  }

  /* ---------------------------------------------------------------- click to edit */
  let editing = null;
  function inlineEdit(target) {
    const row = byId(target.dataset.id), field = target.dataset.edit;
    if (!row || editing) return;
    const input = document.createElement('input');
    input.type = 'text';
    input.className = `sw-input ro-inline ro-inline-${field}`;
    input.maxLength = field === 'title' ? 200 : 50;
    input.value = row[field] || '';
    input.setAttribute('aria-label', field === 'title' ? 'Title' : 'Length');
    if (field === 'duration') input.placeholder = 'e.g. 15 min';
    target.replaceWith(input);
    editing = input;
    input.focus(); input.select();
    let finished = false;
    const finish = (save) => {
      if (finished) return;
      finished = true;
      editing = null;
      const v = input.value.trim();
      if (!save || v === (row[field] || '') || (field === 'title' && !v)) { render(); return; }
      mutate(() => SW.api('PUT', `/events/crew-run/${row.id}/edit`, {
        title: row.title, duration: row.duration, kind: row.kind, description: row.description, notes: row.notes,
        performers: row.performers, equipment: row.equipment, [field]: v,
      }));
    };
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
    });
    input.addEventListener('blur', () => finish(true));
  }

  /* ---------------------------------------------------------------- the ⋯ menu (phones) */
  let menu = null;
  function closeMenu() { if (menu) { menu.remove(); menu = null; } }
  function openMenu(btn) {
    closeMenu();
    const row = byId(btn.dataset.id);
    if (!row) return;
    menu = document.createElement('div');
    menu.className = 'ro-menu';
    menu.setAttribute('role', 'menu');
    menu.innerHTML = TOOLS(!!row.parent_id).map(([k, icon, label]) =>
      `<button type="button" role="menuitem" class="${k === 'del' ? 'danger' : ''}" data-ro="${k}" data-id="${row.id}"><i class="fas ${icon}"></i>${label}</button>`).join('');
    menu.dataset.for = row.id;
    document.body.appendChild(menu);                       // fixed, so the act card's overflow can't clip it
    const b = btn.getBoundingClientRect(), h = menu.offsetHeight, w = menu.offsetWidth;
    const below = b.bottom + 4 + h <= window.innerHeight - 8;
    menu.style.top = `${below ? b.bottom + 4 : Math.max(8, b.top - 4 - h)}px`;
    menu.style.left = `${Math.max(8, Math.min(b.right - w, window.innerWidth - w - 8))}px`;
    menu.querySelector('button').focus({ preventScroll: true });
  }

  /* ---------------------------------------------------------------- copy as text */
  function asText() {
    const out = [];
    if (CFG.title) out.push(`Running order: ${CFG.title}`, '');
    P.acts.forEach((a) => {
      const at = P.timed && a.planned ? `, ${clock(a.planned)}` : '';
      const l = a.length != null ? ` (${len(a.length)})` : '';
      out.push(`${a.n}. ${a.title}${at}${l}`);
      if (a.performers) out.push(`   ${a.performers.split('\n').map((x) => x.trim()).filter(Boolean).join(', ')}`);
      a.songs.forEach((s) => out.push(`   - ${s.title}${s.duration ? ` (${s.duration})` : ''}`));
    });
    if (P.timed && P.end) out.push('', `Finishes about ${clock(P.end)}`);
    return out.join('\n');
  }
  async function copyText() {
    if (!P.acts.length) { SW.toast('The running order is empty', 'error'); return; }
    const text = asText();
    try { await navigator.clipboard.writeText(text); }
    catch (_) {                                              // older browsers / not https
      const ta = Object.assign(document.createElement('textarea'), { value: text });
      ta.style.cssText = 'position:fixed;opacity:0';
      document.body.appendChild(ta); ta.select();
      const ok = document.execCommand('copy'); ta.remove();
      if (!ok) { SW.toast('Couldn\u2019t copy: your browser blocked it', 'error'); return; }
    }
    SW.toast('Running order copied: paste it into an email or chat');
  }

  /* ---------------------------------------------------------------- live */
  // A row's Start is a Go to; Next sends the row this page showed, so a stale page can't restart an act
  const go = (id) => mutate(async () => {
    const nxt = P.next_id;
    const r = await SW.api('POST', `/events/${CFG.eventId}/running-order/go`,
      id ? { mode: 'goto', item_id: id } : { mode: 'next', item_id: nxt });
    load(r);
    liveUndoToast();
    return r;
  });

  RO.refresh = () => refresh();
  RO.init = function (cfg) {
    SWClock.start('/time');
    CFG = cfg;
    list = document.getElementById('runList');
    if (!list) return;
    load(cfg.data);

    list.addEventListener('click', (e) => {
      const t = e.target.closest('.ro-edit');
      if (t && CFG.canManage) { e.preventDefault(); inlineEdit(t); return; }
      const b = e.target.closest('[data-ro]');
      if (!b) return;
      e.preventDefault();
      if (b.dataset.ro === 'more') { if (menu && menu.dataset.for === b.dataset.id) closeMenu(); else openMenu(b); return; }
      act(b);
    });
    // The ⋯ menu lives on <body>: its items use the same data-ro actions as the row buttons
    document.addEventListener('click', (e) => {
      const b = e.target.closest('.ro-menu [data-ro]');
      if (b) { e.preventDefault(); act(b); return; }
      if (menu && !e.target.closest('.ro-menu, .ro-more')) closeMenu();
    });
    window.addEventListener('scroll', closeMenu, { passive: true });
    window.addEventListener('resize', closeMenu);
    function act(b) {
      closeMenu();
      const id = Number(b.dataset.id);
      ({ go: () => go(id), up: () => move(id, -1), down: () => move(id, 1), edit: () => edit(id),
         dup: () => duplicate(id), del: () => remove(id) })[b.dataset.ro]();
    }
    list.addEventListener('keydown', (e) => {
      const t = e.target.closest('.ro-edit');
      if (t && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); inlineEdit(t); }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && menu) {
        const b = list.querySelector(`.ro-more[data-id="${menu.dataset.for}"]`);
        closeMenu(); if (b) b.focus();
      }
    });
    list.addEventListener('submit', (e) => {
      const form = e.target.closest('.ro-addsong');
      if (!form) return;
      e.preventDefault();
      const title = form.title.value.trim();
      if (!title) return;
      const duration = form.duration.value.trim();
      form.title.value = ''; form.duration.value = '';
      form.title.focus();
      mutate(() => addSong(Number(form.dataset.act), { title, duration }));
    });
    const q = document.getElementById('runQuick');
    if (q) quickAct(q);

    const start = document.getElementById('runStart');
    if (start && cfg.canManage) start.addEventListener('change', () => mutate(async () => {
      await SW.api('PUT', `/events/${CFG.eventId}/run-start`, { time: start.value });
    }));

    RO.actions = {
      'ro-next': () => go(null),
      'ro-stop': async () => {
        const cur = P.current_id ? byId(P.current_id) : null;
        if (!(await SW.confirm(`End ${cur ? `\u201c${cur.title}\u201d` : 'what\u2019s on now'}? Nothing will be on stage until the next Go.`, { okText: 'End' }))) return;
        mutate(async () => { const r = await SW.api('POST', `/events/${CFG.eventId}/running-order/stop`, {}); load(r); liveUndoToast(); return r; });
      },
      'ro-reset': async () => {
        if (!(await SW.confirm('Clear the actual start times? The running order itself stays.', { okText: 'Clear times' }))) return;
        mutate(async () => { const r = await SW.api('POST', `/events/${CFG.eventId}/running-order/reset`, {}); load(r); liveUndoToast(); return r; });
      },
      'paste-run': paste,
      'copy-run': copyText,
      'clear-run': clearAll,
    };

    schedulePoll();
    document.addEventListener('visibilitychange', () => { if (!document.hidden) schedulePoll(true); });
  };

  // Other people's phones follow the show: every 3 s while it's running (between Go and the end),
  // every 20 s otherwise, and only while the tab is open and nobody is typing in the list.
  const FAST_POLL = 3000, SLOW_POLL = 20000;
  function schedulePoll(now) {
    if (!list) return;
    clearTimeout(poll);
    const fast = P && P.started && !P.finished;
    poll = setTimeout(async () => {
      const pane = list.closest('.ev-pane');
      const idle = !(document.hidden || (pane && pane.hidden) || busy || editing || menu
        || (document.activeElement && document.activeElement.closest('#runList, #runQuick')));
      if (idle) {
        try { load(await SW.api('GET', `/events/${CFG.eventId}/running-order`)); return; }   // load() schedules the next
        catch (e) { /* offline: try again later */ }
      }
      schedulePoll();
    }, now ? 50 : fast ? FAST_POLL : SLOW_POLL);
  }
})();
