/* show-caller.js - the full-screen show caller (/events/<id>/show): what's on now against its
 * planned length, what's next and after that, and how early or late the show is running.
 *
 *   ShowCaller.init({ eventId, canManage, data })   // data = running_order.to_json(plan)
 *
 * Uses the running order's own endpoints (GET /running-order, POST /running-order/{go,stop}) plus
 * POST /running-order/undo, and polls so every tablet and phone follows the show. Stand-alone: no
 * sw-ui.js, so the page stays light. Everything user-typed goes in with textContent, never as HTML.
 * No lighting or sound cues, on purpose.
 *
 * Show night safety:
 *   - Go, Back and Skip send what the screen showed ({mode, item_id}); the server refuses one that's
 *     out of date (409) and sends the fresh running order, which replaces the screen.
 *   - Back, Skip, Undo and End need a second tap (or key press) within 3 s.
 *   - Every request gives up after a few seconds (AbortController), so a hung request never locks
 *     the buttons; a Go that didn't get through stays on screen with "Try again" until it's sent
 *     or dismissed.
 *   - Each change shows a toast with Undo, which takes back exactly that change.
 */
(function () {
  'use strict';
  const SC = (window.ShowCaller = {});
  const POLL_MS = 2000;
  const GET_TIMEOUT = 6000, POST_TIMEOUT = 9000;
  let CFG, P, busy = false, lastGo = 0, wake = null, pollFails = 0, pending = null, lastOn = undefined;

  const $ = (id) => document.getElementById(id);
  const parse = (iso) => (iso ? new Date(iso) : null);          // naive ISO = the venue's wall clock
  // The room's shared clock (sw-clock.js): every show caller and backstage display agree to the
  // fraction of a second, whatever each device's own clock says.
  const serverNow = () => SWClock.now();
  const sync = (nowIso) => SWClock.hint(nowIso);

  /* ---------------------------------------------------------------- formatting */
  function clock(iso) {
    if (!iso) return '';
    const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16);
    return `${h % 12 || 12}:${m} ${h < 12 ? 'am' : 'pm'}`;
  }
  function mmss(ms) {
    const t = Math.max(0, Math.floor(ms / 1000)), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    return h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}` : `${m}:${String(s).padStart(2, '0')}`;
  }
  function len(mins) {
    if (mins == null) return '';
    const s = Math.round(mins);
    return s >= 60 ? `${Math.floor(s / 60)} h ${String(s % 60).padStart(2, '0')} min` : `${s} min`;
  }
  function late(mins) {
    const m = Math.round(mins);
    return m ? `${len(Math.abs(m))} ${m > 0 ? 'late' : 'early'}` : 'on time';
  }
  const lateClass = (mins) => (Math.abs(mins) <= 2 ? 'ok' : mins > 10 ? 'bad' : 'warn');
  const lines = (s) => (s || '').split('\n').map((x) => x.trim()).filter(Boolean).join(', ');

  /* ---------------------------------------------------------------- data */
  const flat = () => P.acts.flatMap((a) => [a, ...a.songs]);
  const byId = (id) => (id == null ? null : flat().find((x) => x.id === id) || null);
  const actOf = (row) => (row && row.parent_id ? P.acts.find((a) => a.id === row.parent_id) : null);
  function after(row) {                       // the row after this one in show order
    const f = flat(), i = f.findIndex((x) => x.id === row.id);
    return i >= 0 && i + 1 < f.length ? f[i + 1] : null;
  }
  function nextActAfter(row) {                // the next top-level act after this row's act
    const act = actOf(row) || row, i = P.acts.findIndex((a) => a.id === act.id);
    return i >= 0 && i + 1 < P.acts.length ? P.acts[i + 1] : null;
  }

  function load(data, sentAt) {
    P = data;
    sync(P.now, sentAt);
    render();
  }

  /* ---------------------------------------------------------------- server */
  async function call(method, url, body) {
    const opts = { method, credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    let res;
    call.sentAt = Date.now();
    // Give up after a few seconds: weak venue wifi can leave a request hanging for minutes
    const ctl = 'AbortController' in window ? new AbortController() : null;
    if (ctl) opts.signal = ctl.signal;
    const timer = setTimeout(() => { if (ctl) ctl.abort(); }, method === 'GET' ? GET_TIMEOUT : POST_TIMEOUT);
    try { res = await fetch(url, opts); }
    catch (e) { throw Object.assign(new Error('No connection'), { offline: true }); }
    finally { clearTimeout(timer); }
    if (!(res.headers.get('content-type') || '').includes('json')) {
      throw new Error(res.ok || res.redirected ? 'Your session has expired - log in again' : `Request failed (${res.status})`);
    }
    let out;
    try { out = await res.json(); } catch (e) { throw Object.assign(new Error('No connection'), { offline: true }); }
    if (!res.ok || out.error) throw Object.assign(new Error(out.error || `Request failed (${res.status})`), { data: out, status: res.status });
    return out;
  }
  const base = () => `/events/${CFG.eventId}/running-order`;

  function online(ok) {
    if (ok) { pollFails = 0; $('scStale').hidden = true; return; }
    if (++pollFails >= 2) $('scStale').hidden = false;
  }

  async function poll() {
    if (busy || document.hidden) return;
    try {
      const data = await call('GET', base()), sentAt = call.sentAt;
      if (busy) return;                     // a tap landed while we were waiting: its answer wins
      online(true);
      load(data, sentAt);
      checkPending();
    } catch (e) {
      online(false);
    }
  }

  // label: what the action was ("Go: Overture"), for the "didn't get through" banner
  async function act(path, body, label) {
    if (busy) return;
    busy = true;
    const had = document.activeElement;
    setButtons();
    try {
      const data = await call('POST', base() + path, body);
      online(true);
      clearPending();
      load(data, call.sentAt);
      if (path === '/undo') toast(`Undone: ${data.undone}`, false);
      else if (P.undo_what) toast(P.undo_what, true);
    } catch (e) {
      if (e.data && e.data.acts) load(e.data);           // out of date: show what's true now
      if (e.offline) {
        $('scStale').hidden = false;
        if (label && path !== '/undo') setPending(path, body, label);
        else say(`${label || 'That'} didn\u2019t get through: no connection. Check the screen and try again.`, true);
      } else say(e.message, !!e.data && !!e.data.stale);
    } finally {
      busy = false;
      setButtons();
      // Buttons are disabled while busy, which drops keyboard focus to the page: put it back
      if (had && had !== document.body && had.isConnected && !had.disabled && document.activeElement === document.body) had.focus();
    }
  }

  /* A Go (or Back / Skip / End) that didn't get through stays on screen until it's sent or dismissed */
  function setPending(path, body, label) {
    pending = { path, body, label, at: Date.now() };
    $('scPendingText').textContent = `\u201c${label}\u201d didn\u2019t get through: no connection.`;
    $('scPending').hidden = false;
    announce(`${label} did not get through. No connection.`);
  }
  function clearPending() {
    pending = null;
    const b = $('scPending');
    if (b) b.hidden = true;
  }
  function checkPending() {                  // it went through after all, or someone else did it
    if (!pending || !pending.body || pending.body.item_id == null) return;
    const row = byId(pending.body.item_id);
    if (row && row.started_at && (row.live || pending.path !== '/go')) { clearPending(); say('The show has moved on: check the screen.'); }
  }
  function retryPending() {
    if (!pending || busy) return;
    const p = pending;
    act(p.path, p.body, p.label);
  }

  let msgTimer = null;
  function say(text, long) {
    const m = $('scMsg');
    m.textContent = text;
    m.hidden = false;
    clearTimeout(msgTimer);
    msgTimer = setTimeout(() => { m.hidden = true; }, long ? 9000 : 5000);
  }

  // A polite live region, written only when something changes (not every second)
  function announce(text) {
    const a = $('scAnnounce');
    if (!a) return;
    a.textContent = '';
    setTimeout(() => { a.textContent = text; }, 60);
  }

  /* The toast after each change: what happened, with Undo. Stays 12 s, longer while hovered or
     focused; Undo is a real button (Tab reaches it) and U does the same. */
  let toastTimer = null;
  function toast(text, withUndo) {
    const t = $('scToast');
    if (!t) return;
    $('scToastText').textContent = text;
    const u = $('scToastUndo');
    u.hidden = !withUndo || !CFG.canManage;
    u.dataset.expect = withUndo ? (P.undo_what || '') : '';
    t.hidden = false;
    announce(text);
    restartToast();
  }
  function restartToast() {
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      const t = $('scToast');
      if (t.matches(':hover') || t.contains(document.activeElement)) { restartToast(); return; }
      t.hidden = true;
    }, 12000);
  }

  /* ---------------------------------------------------------------- drawing */
  function setText(id, text) {
    const el = $(id);
    el.textContent = text || '';
    el.hidden = !text;
  }
  function labelled(id, label, text) {
    const el = $(id);
    el.textContent = '';
    el.hidden = !text;
    if (!text) return;
    const b = document.createElement('b');
    b.textContent = label;
    el.append(b, text);
  }
  function kindChip(row) {
    // No "Interval  INTERVAL": the type only when the title doesn't already say it
    if (!row.kind || row.title.toLowerCase().includes(row.kind.trim().toLowerCase())) return null;
    const k = document.createElement('span');
    k.className = 'sc-kind';
    k.textContent = row.kind;
    return k;
  }

  function render() {
    const cur = byId(P.current_id);
    const nxt = byId(P.next_id);
    if (lastOn !== undefined && lastOn !== P.current_id) {
      const top = cur ? actOf(cur) : null;
      announce(cur ? `On now: ${cur.title}${top ? `, ${top.title}` : ''}` : P.finished ? 'The show has finished' : 'Nothing on stage');
    }
    lastOn = P.current_id;

    // Top bar: how early / late, and the finish
    const d = $('scDrift');
    d.hidden = P.drift == null;
    if (P.drift != null) {
      d.className = `sc-drift ${lateClass(P.drift)}`;
      d.textContent = P.finished ? `Finished ${late(P.drift)}` : Math.round(P.drift) ? `Running ${late(P.drift)}` : 'On time';
    }
    let fin = '';
    if (P.timed && !P.finished) {
      fin = P.expected_end && Math.round(P.drift || 0) ? `Finish ~${clock(P.expected_end)} (planned ${clock(P.end)})` : `Finish ${clock(P.end)}`;
    }
    $('scFinish').textContent = fin;

    drawNow(cur, nxt);
    drawSkipped();
    drawUpcoming(cur, nxt);
    setButtons();
    tick();
  }

  function drawNow(cur, nxt) {
    const panel = $('scNow'), label = $('scNowLabel');
    panel.classList.toggle('live', !!cur);
    label.textContent = '';
    if (cur) {
      const dot = document.createElement('span');
      dot.className = 'dot';
      label.append(dot, 'On now');
      const act = actOf(cur);
      const top = act || cur;
      $('scNowTitle').textContent = top.title;
      const chip = kindChip(top);
      if (chip) $('scNowTitle').append(' ', chip);
      const song = $('scNowSong');
      if (act) {
        song.textContent = '';
        const n = document.createElement('small');
        n.textContent = `Song ${cur.n} of ${act.songs.length}`;
        song.append(n, cur.title);
        song.hidden = false;
      } else song.hidden = true;
      labelled('scNowWho', 'With', lines(cur.performers) || lines(top.performers));
      labelled('scNowNeeds', 'Kit', lines(cur.equipment) || lines(top.equipment));
      return;
    }
    $('scNowSong').hidden = true;
    $('scNowWho').hidden = true;
    $('scNowNeeds').hidden = true;
    if (!P.acts.length) {
      label.textContent = 'Running order';
      $('scNowTitle').textContent = 'No running order yet';
    } else if (P.finished) {
      label.textContent = 'Finished';
      $('scNowTitle').textContent = (P.skipped || []).length ? 'Finished, with acts not run' : 'The show has finished';
    } else if (P.started) {
      label.textContent = 'Paused';
      $('scNowTitle').textContent = 'Nothing on stage';
    } else {
      label.textContent = 'Not started';
      $('scNowTitle').textContent = nxt ? `Up first: ${(actOf(nxt) || nxt).title}` : '';
    }
  }

  // Acts a Go to jumped past: they won't come up as Next, so say so (Go to runs them)
  function drawSkipped() {
    const el = $('scSkipped');
    const list = P.skipped || [];
    el.hidden = !list.length;
    if (!list.length) return;
    const names = list.map((a) => a.title);
    el.textContent = `${P.finished ? 'Never ran' : 'Skipped'}: ${names.slice(0, 3).join(', ')}${names.length > 3 ? ` and ${names.length - 3} more` : ''}`
      + (CFG.canManage ? ' \u00b7 Go to runs them' : '');
  }

  function upCard(el, heading, row, empty) {
    el.textContent = '';
    const h = document.createElement('div');
    h.className = 'sc-label';
    h.textContent = heading;
    el.append(h);
    if (!row) {
      const e = document.createElement('div');
      e.className = 'sc-empty';
      e.textContent = empty;
      el.append(e);
      return;
    }
    const act = actOf(row);
    const t = document.createElement('div');
    t.className = 'sc-up-title';
    t.textContent = row.title;
    const chip = kindChip(row);
    if (chip) t.append(' ', chip);
    el.append(t);
    const sub = [];
    if (act) sub.push(`Song ${row.n} of ${act.songs.length} · ${act.title}`);
    if (P.timed && row.planned) sub.push(`planned ${clock(row.planned)}`);
    const length = row.duration || (row.length != null ? len(row.length) : '');
    if (length) sub.push(length);
    if (!act && row.songs && row.songs.length) sub.push(`${row.songs.length} song${row.songs.length === 1 ? '' : 's'}`);
    if (sub.length) {
      const s = document.createElement('div');
      s.className = 'sc-up-sub';
      s.textContent = sub.join(' · ');
      el.append(s);
    }
    for (const [cls, label, text] of [['sc-who', 'With', lines(row.performers)], ['sc-needs', 'Kit', lines(row.equipment)]]) {
      if (!text) continue;
      const x = document.createElement('div');
      x.className = cls;
      const b = document.createElement('b');
      b.textContent = label;
      x.append(b, text);
      el.append(x);
    }
  }

  function drawUpcoming(cur, nxt) {
    upCard($('scNext'), 'Next', nxt, P.acts.length ? 'Nothing left: this is the last one' : '');
    // When the next thing is another song in the same act, the crew want the next act to get ready for
    let second = null, heading = 'After that';
    if (nxt) {
      const nextAct = nxt.parent_id ? nextActAfter(nxt) : null;
      if (nextAct && actOf(nxt) && cur && (actOf(cur) || cur).id === actOf(nxt).id) {
        second = nextAct; heading = 'Next act';
      } else second = after(nxt);
    }
    upCard($('scAfter'), heading, second, nxt ? 'Then the end of the show' : '');
  }

  function tick() {
    const now = new Date(serverNow());
    $('scClock').textContent = clock(isoLocal(now));
    const cur = byId(P.current_id);
    const left = $('scLeft'), el = $('scElapsed'), bar = $('scBar'), panel = $('scNow');
    el.textContent = '';
    if (!cur) {
      panel.classList.remove('over');
      bar.hidden = true;
      left.className = 'sc-left num';
      left.textContent = '';
      if (!P.started && P.acts.length && P.start) {
        const ms = parse(P.start).getTime() - serverNow();
        left.textContent = ms > 0 ? mmss(ms) : mmss(-ms);
        const s = document.createElement('small');
        s.textContent = ms > 0 ? `until the planned start, ${clock(P.start)}` : `past the planned start, ${clock(P.start)}`;
        left.append(s);
        if (ms <= 0) left.classList.add('warn');
      }
      return;
    }
    const ms = serverNow() - parse(cur.started_at).getTime();
    const of = cur.length != null ? cur.length * 60000 : null;
    if (of != null) {
      const rem = of - ms;
      left.className = `sc-left num ${rem < 0 ? 'bad' : rem <= 60000 ? 'warn' : ''}`;
      left.textContent = (rem < 0 ? '+' : '') + mmss(Math.abs(rem));
      const s = document.createElement('small');
      s.textContent = rem < 0 ? 'over its planned length' : 'left';
      left.append(s);
      bar.hidden = false;
      bar.className = `sc-bar ${rem < 0 ? 'bad' : rem <= 60000 ? 'warn' : ''}`;
      bar.firstElementChild.style.width = `${Math.min(100, (ms / Math.max(of, 1)) * 100)}%`;
      panel.classList.toggle('over', rem < 0);
    } else {
      left.className = 'sc-left num';
      left.textContent = mmss(ms);
      const s = document.createElement('small');
      s.textContent = 'elapsed · no planned length';
      left.append(s);
      bar.hidden = true;
      panel.classList.remove('over');
    }
    if (of != null) addLine(el, 'Elapsed ', mmss(ms) + ' / ' + mmss(of));
    const act = actOf(cur);
    if (act && act.started_at) {
      const ams = serverNow() - parse(act.started_at).getTime();
      addLine(el, 'Act ', mmss(ams) + (act.length != null ? ' / ' + mmss(act.length * 60000) : ''));
    }
    if (cur.late != null && Math.round(cur.late)) addLine(el, 'Started ', `${clock(cur.started_at)} (${late(cur.late)})`);
  }
  function addLine(el, label, value) {
    const d = document.createElement('div');
    const v = document.createElement('span');
    v.textContent = value;
    d.append(label, v);
    el.append(d);
  }
  function isoLocal(d) {                     // a Date as the naive ISO the server sends
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  /* ---------------------------------------------------------------- controls */
  function setButtons() {
    if (!CFG.canManage) return;
    const go = $('scGo'), nxt = byId(P.next_id);
    go.disabled = busy || !nxt;
    const t = !nxt ? (P.acts.length ? (P.finished ? 'Finished' : 'Nothing left') : 'No running order') : P.started ? `Go: ${nxt.title}` : `Start the show: ${nxt.title}`;
    go.firstElementChild.textContent = t;
    $('scEnd').disabled = busy || !P.live;
    $('scUndo').disabled = busy || !P.undo_what;
    $('scUndo').title = P.undo_what ? `Undo ${P.undo_what} (U, twice)` : 'Nothing to undo';
    const back = byId(P.back_id), skip = byId(P.skip_id);
    $('scBack').disabled = busy || !back;
    $('scBack').title = back ? `Back: ${back.title} is on again, keeping its start time (\u2190 or Page Up, twice)` : 'Nothing to go back to';
    $('scSkip').disabled = busy || !skip;
    $('scSkip').title = skip ? `Skip ${nxt ? nxt.title : ''} and start ${skip.title} (S, twice)` : 'Nothing to skip to';
    $('scGoto').disabled = busy || !P.acts.length;
    // A button that's armed for its second tap goes back to normal if what it would do has changed
    Object.keys(armed).forEach((id) => { if (armed[id].key !== armKey(id)) disarm(id); });
  }

  /* ---------------------------------------------------------------- tap twice */
  // Back, Skip, Undo and End need a second tap within 3 s, so a thumb sliding off Go can't fire them
  const armed = {};
  const ARM_TEXT = { scBack: 'Tap again: back', scSkip: 'Tap again: skip', scUndo: 'Tap again: undo', scEnd: 'Tap again: end' };
  function armKey(id) {
    return { scBack: P.back_id, scSkip: P.skip_id, scUndo: P.undo_what, scEnd: P.current_id }[id];
  }
  function twice(id, fn) {
    const b = $(id);
    if (!b || b.disabled || busy) return;
    if (armed[id]) { disarm(id); fn(); return; }
    Object.keys(armed).forEach(disarm);
    armed[id] = { key: armKey(id), label: [...b.childNodes].map((n) => n.cloneNode(true)), timer: setTimeout(() => disarm(id), 3000) };
    b.classList.add('arm');
    b.textContent = ARM_TEXT[id];
    const what = { scBack: byId(P.back_id), scSkip: byId(P.skip_id) }[id];
    announce(`${ARM_TEXT[id]}${what ? ` to ${what.title}` : id === 'scUndo' ? `: ${P.undo_what}` : ''}`);
  }
  function disarm(id) {
    const a = armed[id];
    if (!a) return;
    clearTimeout(a.timer);
    delete armed[id];
    const b = $(id);
    if (b) { b.classList.remove('arm'); b.replaceChildren(...a.label); }
  }

  /* ---------------------------------------------------------------- back / skip / go to */
  function send(mode, row, label) {          // start this row now (the same double-tap guard as Go)
    const now = Date.now();
    if (!row || busy || now - lastGo < 1200) return;
    lastGo = now;
    act('/go', { mode, item_id: row.id }, label);
  }
  const back = () => twice('scBack', () => { const r = byId(P.back_id); send('back', r, r && `Back: ${r.title}`); });
  const skip = () => twice('scSkip', () => { const r = byId(P.skip_id); send('skip', r, r && `Skip to: ${r.title}`); });
  const undo = () => twice('scUndo', () => { if (P.undo_what && !busy) act('/undo', { expect: P.undo_what }, 'Undo'); });

  // Go to: every act and song; tap one, then tap again to start it
  let armedRow = null;
  function gotoBox() { return $('scGotoBox'); }
  const BEHIND = ['.sc-top', '.sc-call', '.sc-main', '.sc-bottom', '.sc-pending', '.sc-toast'];
  function inertBehind(on) {                 // aria-modal promises the page behind can't be reached
    BEHIND.forEach((sel) => document.querySelectorAll(sel).forEach((el) => { el.inert = on; }));
  }
  function openGoto() {
    const box = gotoBox(), ul = $('scGotoList');
    ul.textContent = '';
    armedRow = null;
    const f = flat(), cur = byId(P.current_id), curAct = cur ? (actOf(cur) || cur) : null;
    f.forEach((row) => {
      const li = document.createElement('li');
      const b = document.createElement('button');
      b.type = 'button';
      const on = row.live;                                    // the song on now, and its act
      b.className = `sc-goto-row${row.parent_id ? ' song' : ''}${on ? ' on' : ''}${row.started_at && !row.live ? ' done' : ''}`;
      b.dataset.id = row.id;
      const n = document.createElement('span'); n.className = 'n num'; n.textContent = row.parent_id ? `${row.n}.` : row.n;
      const t = document.createElement('span'); t.className = 't'; t.textContent = row.title;
      const m = document.createElement('span'); m.className = 'm';
      const skipped = (P.skipped || []).some((x) => x.id === row.id);
      m.textContent = on ? 'On now' : row.id === P.next_id ? 'Next' : skipped ? 'Skipped' : row.started_at ? 'Ran' : (P.timed && row.planned ? clock(row.planned) : '');
      b.dataset.m = m.textContent;
      const name = `${row.title}${row.parent_id ? `, song ${row.n} of ${(actOf(row) || {}).title || ''}` : ''}, ${m.textContent}`;
      b.setAttribute('aria-label', name);
      if (on) b.setAttribute('aria-disabled', 'true');
      b.append(n, t, m);
      b.addEventListener('click', () => {
        if (on) { m.textContent = 'Already on'; return; }
        if (armedRow !== row.id) {                           // first tap: ask to confirm on the row itself
          ul.querySelectorAll('.armed').forEach((x) => {
            x.classList.remove('armed'); x.querySelector('.m').textContent = x.dataset.m; x.setAttribute('aria-pressed', 'false');
          });
          armedRow = row.id;
          b.classList.add('armed');
          b.setAttribute('aria-pressed', 'true');
          m.textContent = 'Tap again to start';
          announce(`Tap again to start ${row.title}`);
          return;
        }
        closeGoto();
        lastGo = 0;                                          // a deliberate jump: not a double tap
        send('goto', row, `Go to: ${row.title}`);
      });
      li.appendChild(b);
      ul.appendChild(li);
    });
    box.hidden = false;
    inertBehind(true);
    const focus = ul.querySelector(`[data-id="${P.next_id}"]`) || ul.querySelector('.on') || ul.querySelector('button');
    if (focus) { focus.scrollIntoView({ block: 'center' }); focus.focus(); }
    void curAct;
  }
  function closeGoto() {
    const box = gotoBox();
    if (!box || box.hidden) return;
    box.hidden = true;
    inertBehind(false);
    armedRow = null;
    $('scGoto').focus();
  }
  function goNext() {
    const now = Date.now();
    if (!P.next_id || busy || now - lastGo < 1200) return;   // one tap, one Go: ignore a quick double tap
    lastGo = now;
    const row = byId(P.next_id);
    // The item we showed, not whatever is next by now: the server refuses it if the show moved on
    act('/go', { mode: 'next', item_id: P.next_id }, `Go: ${row ? row.title : ''}`);
  }
  const end = () => twice('scEnd', () => act('/stop', {}, 'End'));

  /* ---------------------------------------------------------------- screen */
  async function keepAwake() {
    if (!('wakeLock' in navigator) || document.hidden || wake) return;
    try {
      wake = await navigator.wakeLock.request('screen');
      wake.addEventListener('release', () => { wake = null; });
    } catch (e) { wake = null; }                           // not allowed (battery saver, insecure origin): carry on
  }
  function theme(t) {
    document.documentElement.dataset.theme = t;
    $('scTheme').textContent = t === 'dark' ? 'Light screen' : 'Dark screen';   // what it switches to
    try { localStorage.setItem('sw-show-theme', t); } catch (e) { /* private mode */ }
  }

  function toggleFullscreen() {
    if (!document.documentElement.requestFullscreen) return;
    if (document.fullscreenElement) document.exitFullscreen();
    else document.documentElement.requestFullscreen().catch(() => {});
  }
  const keysBox = () => $('scKeysBox');
  // key -> what it does; manage = only for people who can call the show
  const KEYS = {
    ' ': { manage: true, fn: () => goNext() },
    Enter: { manage: true, fn: () => goNext() },
    ArrowRight: { manage: true, fn: () => goNext() },
    PageDown: { manage: true, fn: () => goNext() },
    ArrowLeft: { manage: true, fn: back },                 // a clicker's back button: press twice
    PageUp: { manage: true, fn: back },
    s: { manage: true, fn: skip },
    g: { manage: true, fn: () => { if (gotoBox().hidden) openGoto(); else closeGoto(); } },
    u: { manage: true, fn: undo },                         // press twice, like the buttons
    e: { manage: true, fn: () => { if (P.live && !busy) end(); } },
    f: { manage: false, fn: toggleFullscreen },
    '?': { manage: false, fn: () => { keysBox().hidden = !keysBox().hidden; } },
    Escape: { manage: false, fn: () => { keysBox().hidden = true; closeGoto(); Object.keys(armed).forEach(disarm); } },
  };

  SC.init = function (cfg) {
    CFG = cfg;
    SWClock.start('/time');
    let saved = null;
    try { saved = localStorage.getItem('sw-show-theme'); } catch (e) { /* private mode */ }
    theme(saved === 'light' ? 'light' : 'dark');
    load(cfg.data);

    if (cfg.canManage) {
      $('scGo').addEventListener('click', goNext);
      $('scEnd').addEventListener('click', end);
      $('scUndo').addEventListener('click', undo);
      $('scBack').addEventListener('click', back);
      $('scSkip').addEventListener('click', skip);
      $('scToastUndo').addEventListener('click', () => {
        const expect = $('scToastUndo').dataset.expect;
        $('scToast').hidden = true;
        if (expect && !busy) act('/undo', { expect }, 'Undo');
      });
      $('scPendingRetry').addEventListener('click', retryPending);
      $('scPendingClose').addEventListener('click', () => { clearPending(); say('Not sent. Check the screen before you press Go again.'); });
      $('scGoto').addEventListener('click', (e) => { e.stopPropagation(); openGoto(); });
      $('scGotoClose').addEventListener('click', closeGoto);
      gotoBox().addEventListener('click', (e) => { if (e.target === gotoBox()) closeGoto(); });   // the backdrop
    }
    // Keys (and USB foot pedals / presenter clickers, which send Page Down or the right arrow).
    // Held keys don't repeat, and nothing fires while typing in a field.
    document.addEventListener('keydown', (e) => {
      const t = e.target;
      if (t && (t.isContentEditable || (t.closest && t.closest('input, textarea, select')))) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'z') {
        if (!cfg.canManage) return;
        e.preventDefault();
        if (!e.repeat) KEYS.u.fn();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
      // Space / Enter on a focused button, link or tab press that control, never Go. Page Down and
      // the arrows (what clickers and foot pedals send) still work anywhere, except arrows in a tab list.
      if ((k === ' ' || k === 'Enter') && t && t.closest && t.closest('button, a[href], [role=tab], summary, .sc-bottom, .sc-top, .sc-keys, .sc-toast, .sc-pending')) return;
      if ((k === 'ArrowLeft' || k === 'ArrowRight') && t && t.closest && t.closest('[role=tablist]')) return;
      // While Go to is open, keys work the list (Space / Enter press the row): only Esc and G close it
      if (gotoBox() && !gotoBox().hidden && k !== 'Escape' && k !== 'g') return;
      const run = KEYS[k];
      if (!run || (run.manage && !cfg.canManage)) return;
      e.preventDefault();
      if (!e.repeat) run.fn();
    });
    $('scKeys').addEventListener('click', (e) => { e.stopPropagation(); keysBox().hidden = !keysBox().hidden; });
    const toastBox = $('scToast');
    if (toastBox) ['mouseleave', 'focusout'].forEach((ev) => toastBox.addEventListener(ev, restartToast));
    document.addEventListener('click', (e) => { if (!keysBox().contains(e.target)) keysBox().hidden = true; });
    $('scTheme').addEventListener('click', () => theme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));
    const fs = $('scFs');
    if (!document.documentElement.requestFullscreen) fs.hidden = true;
    fs.addEventListener('click', toggleFullscreen);
    document.addEventListener('fullscreenchange', () => {
      fs.textContent = document.fullscreenElement ? 'Exit full screen' : 'Full screen';
    });

    keepAwake();
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) { keepAwake(); poll(); }      // the lock drops when the tab is hidden
    });
    document.addEventListener('click', keepAwake);          // some browsers want a tap first

    // Redraw just after each second ticks over on the server's clock, so the countdown steps
    // one second at a time instead of now and then skipping or repeating one.
    (function everySecond() {
      tick();
      setTimeout(everySecond, SWClock.msToNextSecond() + 15);
    })();
    setInterval(poll, POLL_MS);
  };
})();
