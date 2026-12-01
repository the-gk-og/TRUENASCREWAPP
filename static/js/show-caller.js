/* show-caller.js - the full-screen show caller (/events/<id>/show): what's on now against its
 * planned length, what's next and after that, and how early or late the show is running.
 *
 *   ShowCaller.init({ eventId, canManage, data })   // data = running_order.to_json(plan)
 *
 * Uses the running order's own endpoints (GET /running-order, POST /running-order/{go,stop}) plus
 * POST /running-order/undo, and polls so every tablet and phone follows the show. Stand-alone: no
 * sw-ui.js, so the page stays light. Everything user-typed goes in with textContent, never as HTML.
 * No lighting or sound cues, on purpose.
 */
(function () {
  'use strict';
  const SC = (window.ShowCaller = {});
  const POLL_MS = 2000;
  let CFG, P, busy = false, lastGo = 0, armTimer = null, wake = null, pollFails = 0;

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
    try { res = await fetch(url, opts); } catch (e) { throw new Error('No connection - try again'); }
    if (!(res.headers.get('content-type') || '').includes('json')) {
      throw new Error(res.ok || res.redirected ? 'Your session has expired - log in again' : `Request failed (${res.status})`);
    }
    const out = await res.json();
    if (!res.ok || out.error) throw new Error(out.error || `Request failed (${res.status})`);
    return out;
  }
  const base = () => `/events/${CFG.eventId}/running-order`;

  async function poll() {
    if (busy || document.hidden) return;
    try {
      const data = await call('GET', base()), sentAt = call.sentAt;
      if (busy) return;                     // a tap landed while we were waiting: its answer wins
      pollFails = 0;
      $('scStale').hidden = true;
      load(data, sentAt);
    } catch (e) {
      if (++pollFails >= 2) $('scStale').hidden = false;
    }
  }

  async function act(path, body) {
    if (busy) return;
    busy = true;
    setButtons();
    try { const data = await call('POST', base() + path, body); load(data, call.sentAt); $('scStale').hidden = true; pollFails = 0; }
    catch (e) { say(e.message); }
    finally { busy = false; setButtons(); }
  }

  let msgTimer = null;
  function say(text) {
    const m = $('scMsg');
    m.textContent = text;
    m.hidden = false;
    clearTimeout(msgTimer);
    msgTimer = setTimeout(() => { m.hidden = true; }, 4000);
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
    if (!row.kind) return null;
    const k = document.createElement('span');
    k.className = 'sc-kind';
    k.textContent = row.kind;
    return k;
  }

  function render() {
    const cur = byId(P.current_id);
    const nxt = byId(P.next_id);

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
      if (top.kind) $('scNowTitle').append(' ', kindChip(top));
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
      $('scNowTitle').textContent = 'The show has finished';
    } else if (P.started) {
      label.textContent = 'Paused';
      $('scNowTitle').textContent = 'Nothing on stage';
    } else {
      label.textContent = 'Not started';
      $('scNowTitle').textContent = nxt ? `Up first: ${(actOf(nxt) || nxt).title}` : '';
    }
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
    const t = !nxt ? (P.acts.length ? 'Nothing left' : 'No running order') : P.started ? `Go: ${nxt.title}` : `Start the show: ${nxt.title}`;
    go.firstElementChild.textContent = t;
    $('scEnd').disabled = busy || !P.live;
    $('scUndo').disabled = busy || !P.started;
    const back = backTarget(), skip = skipTarget();
    $('scBack').disabled = busy || !back;
    $('scBack').title = back ? `Back: start ${back.title} again (\u2190 or Page Up)` : 'Nothing to go back to';
    $('scSkip').disabled = busy || !skip;
    $('scSkip').title = skip ? `Skip ${byId(P.next_id).title} and start ${skip.title} (S)` : 'Nothing to skip to';
    $('scGoto').disabled = busy || !P.acts.length;
    if (!P.live) disarm();
  }

  /* ---------------------------------------------------------------- back / skip / go to */
  // Back and Skip step through the same order as Go: each act, then its songs.
  function where() {                    // the row on now, else the last one that ran
    const f = flat();
    let i = f.findIndex((x) => x.id === P.current_id);
    if (i < 0) f.forEach((x, n) => { if (x.started_at) i = n; });
    return { f, i };
  }
  function backTarget() {
    const { f, i } = where();
    return i > 0 ? f[i - 1] : null;
  }
  function skipTarget() {
    const f = flat(), n = f.findIndex((x) => x.id === P.next_id);
    return n >= 0 && n + 1 < f.length ? f[n + 1] : null;
  }
  function jump(row) {                  // start this row now (the same double-tap guard as Go)
    const now = Date.now();
    if (!row || busy || now - lastGo < 1200) return;
    lastGo = now;
    act('/go', { item_id: row.id });
  }

  // Go to: every act and song; tap one, then tap again to start it
  let armedRow = null;
  function gotoBox() { return $('scGotoBox'); }
  function openGoto() {
    const box = gotoBox(), ul = $('scGotoList');
    ul.textContent = '';
    armedRow = null;
    const f = flat(), cur = P.current_id;
    f.forEach((row) => {
      const li = document.createElement('li');
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `sc-goto-row${row.parent_id ? ' song' : ''}${row.id === cur ? ' on' : ''}${row.started_at && !row.live ? ' done' : ''}`;
      b.dataset.id = row.id;
      const n = document.createElement('span'); n.className = 'n num'; n.textContent = row.parent_id ? `${row.n}.` : row.n;
      const t = document.createElement('span'); t.className = 't'; t.textContent = row.title;
      const m = document.createElement('span'); m.className = 'm';
      m.textContent = row.id === cur ? 'On now' : row.id === P.next_id ? 'Next' : (P.timed && row.planned ? clock(row.planned) : '');
      b.append(n, t, m);
      b.addEventListener('click', () => {
        if (armedRow !== row.id) {                           // first tap: ask to confirm on the row itself
          ul.querySelectorAll('.armed').forEach((x) => { x.classList.remove('armed'); x.querySelector('.m').textContent = x.dataset.m; });
          armedRow = row.id;
          b.dataset.m = m.textContent;
          b.classList.add('armed');
          m.textContent = 'Tap again to start';
          return;
        }
        closeGoto();
        lastGo = 0;                                          // a deliberate jump: not a double tap
        jump(row);
      });
      li.appendChild(b);
      ul.appendChild(li);
    });
    box.hidden = false;
    const focus = ul.querySelector('.on') || ul.querySelector(`[data-id="${P.next_id}"]`) || ul.querySelector('button');
    if (focus) { focus.scrollIntoView({ block: 'center' }); focus.focus(); }
  }
  function closeGoto() {
    const box = gotoBox();
    if (!box || box.hidden) return;
    box.hidden = true;
    armedRow = null;
    $('scGoto').focus();
  }
  function goNext() {
    const now = Date.now();
    if (!P.next_id || now - lastGo < 1200) return;           // one tap, one Go: ignore a quick double tap
    lastGo = now;
    act('/go', { item_id: P.next_id });                      // the item we showed, not whatever is next by now
  }
  function disarm() {
    clearTimeout(armTimer);
    const b = $('scEnd');
    if (b) { b.classList.remove('arm'); b.textContent = 'End'; }
  }
  function end() {
    const b = $('scEnd');
    if (!b.classList.contains('arm')) {                      // two taps, so a stray touch can't stop the show
      b.classList.add('arm');
      b.textContent = 'Tap to end';
      armTimer = setTimeout(disarm, 3000);
      return;
    }
    disarm();
    act('/stop', {});
  }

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
    $('scTheme').textContent = t === 'dark' ? 'Light' : 'Dark';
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
    ArrowLeft: { manage: true, fn: () => jump(backTarget()) },       // a clicker's back button
    PageUp: { manage: true, fn: () => jump(backTarget()) },
    s: { manage: true, fn: () => jump(skipTarget()) },
    g: { manage: true, fn: () => { if (gotoBox().hidden) openGoto(); else closeGoto(); } },
    u: { manage: true, fn: () => { if (P.started && !busy) act('/undo', {}); } },
    e: { manage: true, fn: () => { if (P.live && !busy) end(); } },      // press twice, same as tapping End twice
    f: { manage: false, fn: toggleFullscreen },
    '?': { manage: false, fn: () => { keysBox().hidden = !keysBox().hidden; } },
    Escape: { manage: false, fn: () => { keysBox().hidden = true; closeGoto(); } },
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
      $('scUndo').addEventListener('click', () => act('/undo', {}));
      $('scBack').addEventListener('click', () => jump(backTarget()));
      $('scSkip').addEventListener('click', () => jump(skipTarget()));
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
      // While Go to is open, keys work the list (Space / Enter press the row): only Esc and G close it
      if (gotoBox() && !gotoBox().hidden && k !== 'Escape' && k !== 'g') return;
      const run = KEYS[k];
      if (!run || (run.manage && !cfg.canManage)) return;
      e.preventDefault();
      if (!e.repeat) run.fn();
    });
    $('scKeys').addEventListener('click', (e) => { e.stopPropagation(); keysBox().hidden = !keysBox().hidden; });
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
