/* show-calls.js - backstage calls on the show screen (templates/crew/show_caller.html).
 *
 *   - The call that's up shows in a banner on every screen, with when it was given, by whom, and
 *     a countdown to when it clears itself. People who give calls get a Clear button on it.
 *   - Tabs on the right: Up next, Calls (people who give calls) and History (everyone).
 *   - On the backstage display (no buttons) the History tab is the only other tab, a new call
 *     chimes if Chime is on, and the corner buttons fade away when the mouse is still.
 *
 *   ShowCalls.init({ eventId, canCall, display, state, tab, defaultStay })
 *
 * Talks to routes/backstage.py; the clock is SWClock (sw-clock.js), shared with the show caller.
 * Everything typed goes in with textContent.
 */
(function () {
  'use strict';
  const SC = (window.ShowCalls = {});
  const POLL_MS = 2500;
  const $ = (id) => document.getElementById(id);
  const parse = (iso) => (iso ? new Date(iso).getTime() : null);
  let CFG, S = null, lastId = null, busy = false, stay = 5, chime = false, audio = null;

  function clock(iso) {
    if (!iso) return '';
    const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16);
    return `${h % 12 || 12}:${m} ${h < 12 ? 'am' : 'pm'}`;
  }
  // The time, with the day when it wasn't today ("yesterday 1:39 am", "Mon 1 Dec 7:02 pm"), so
  // an old call never reads as one just given
  const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function when(iso) {
    if (!iso) return '';
    const day = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
    const now = new Date(SWClock.now()), then = new Date(iso.slice(0, 10) + 'T12:00:00');
    const yest = new Date(now); yest.setDate(now.getDate() - 1);
    if (day(then) === day(now)) return clock(iso);
    if (day(then) === day(yest)) return `yesterday ${clock(iso)}`;
    return `${DAYS[then.getDay()]} ${then.getDate()} ${MONTHS[then.getMonth()]} ${clock(iso)}`;
  }
  function mmss(ms) {
    const t = Math.max(0, Math.ceil(ms / 1000)), m = Math.floor(t / 60), s = t % 60;
    return `${m}:${String(s).padStart(2, '0')}`;
  }

  async function call(method, url, body) {
    const opts = { method, credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    let res;
    try { res = await fetch(url, opts); } catch (e) { throw new Error('No connection - the call wasn’t sent'); }
    if (!(res.headers.get('content-type') || '').includes('json')) {
      throw new Error(res.ok || res.redirected ? 'Your session has expired - log in again' : `Request failed (${res.status})`);
    }
    const out = await res.json();
    if (!res.ok || out.error) throw new Error(out.error || `Request failed (${res.status})`);
    return out;
  }

  /* ---------------------------------------------------------------- the call banner */
  function upNow() {                    // the newest call that's up, unless its time ran out since the last poll
    const list = (S && (S.up || (S.call ? [S.call] : []))) || [];
    return list.find((c) => !c.clear_at || parse(c.clear_at) > SWClock.now()) || null;
  }
  function drawBanner() {
    const c = upNow(), box = $('scCall');
    box.hidden = !c;
    document.documentElement.classList.toggle('has-call', !!c);
    if (!c) { drawOnDisplay(null); return; }
    $('scCallText').textContent = c.message;
    let meta = `${when(c.sent_at)} · ${c.sent_by}`;
    const bar = $('scCallBar');
    if (c.clear_at) {
      const left = parse(c.clear_at) - SWClock.now(), total = parse(c.clear_at) - parse(c.sent_at);
      meta += ` · clears in ${mmss(left)}`;
      bar.hidden = false;
      bar.style.width = `${Math.max(0, Math.min(100, (left / Math.max(total, 1)) * 100))}%`;
    } else {
      meta += ' · stays up until cleared';
      bar.hidden = true;
    }
    $('scCallMeta').textContent = meta;
    drawOnDisplay(c);
  }
  function drawOnDisplay(c) {
    const el = $('scOnDisplay');
    if (el) el.textContent = c ? c.message : 'nothing';
  }

  /* ---------------------------------------------------------------- history */
  function drawHistory() {
    const ul = $('scHistory'), log = (S && S.log) || [], up = upNow();
    $('scHistN').textContent = log.filter((x) => x.kind !== 'clear').length;
    ul.textContent = '';
    if (!log.length) {
      const li = document.createElement('li');
      const m = document.createElement('span'); m.className = 'msg'; m.style.gridColumn = '1 / -1';
      m.textContent = 'No calls given yet.';
      li.appendChild(m); ul.appendChild(li);
      return;
    }
    log.forEach((x) => {
      const li = document.createElement('li');
      if (x.kind === 'clear') li.className = 'cleared';
      if (up && x.id === up.id) li.className = 'up';
      const t = document.createElement('time'); t.className = 'num'; t.dateTime = x.sent_at; t.textContent = when(x.sent_at);
      const m = document.createElement('span'); m.className = 'msg';
      m.textContent = x.kind === 'clear' ? 'Screens cleared' : x.message;
      const w = document.createElement('span'); w.className = 'who'; w.textContent = x.sent_by;
      li.append(t, m, w);
      ul.appendChild(li);
    });
  }

  function apply(state, fresh) {
    S = state;
    if (fresh && lastId !== null && S.last_id !== lastId && S.call && S.call.id === S.last_id) {
      const box = $('scCall');                                  // a new call: make it noticed
      box.classList.remove('flash'); void box.offsetWidth; box.classList.add('flash');
      if (chime) { ding(); if (navigator.vibrate) navigator.vibrate([200, 100, 200]); }
      const a = $('scCallAnnounce');                            // read out once, not every second
      if (a) { a.textContent = ''; setTimeout(() => { a.textContent = `Backstage call: ${S.call.message}`; }, 60); }
    }
    lastId = S.last_id;
    drawBanner();
    drawHistory();
  }

  async function poll() {
    if (document.hidden || busy) return;
    try { apply(await call('GET', `/events/${CFG.eventId}/calls/state`), true); } catch (e) { /* the show poll shows Reconnecting */ }
  }

  /* ---------------------------------------------------------------- giving calls */
  async function send(kind, message) {
    if (busy) return false;
    busy = true;
    const btns = document.querySelectorAll('#pane-calls button, #scCallClear');
    const had = document.activeElement;
    btns.forEach((b) => { b.disabled = true; });
    try {
      const r = await call('POST', `/events/${CFG.eventId}/calls`, { kind, message, stay });
      lastId = r.state.last_id;                                 // our own call: no flash or chime here
      apply(r.state, false);
      note(kind === 'clear' ? 'Screens cleared' : `Sent: ${r.call.message}`, false);
      return true;
    } catch (e) { note(e.message, true); return false; }
    finally {
      busy = false;
      btns.forEach((b) => { b.disabled = false; });
      if (had && had.isConnected && document.activeElement === document.body) had.focus();   // keep the keyboard's place
    }
  }
  let noteTimer = null;
  function note(text, bad) {
    const n = $('scCallsNote');
    if (!n) return;
    n.textContent = text; n.className = `sc-calls-note${bad ? ' bad' : ''}`;
    clearTimeout(noteTimer); noteTimer = setTimeout(() => { n.textContent = ''; }, bad ? 6000 : 3000);
  }

  /* ---------------------------------------------------------------- tabs */
  function tabs() { return [...document.querySelectorAll('.sc-tab')]; }
  function showTab(name, focus) {
    const all = tabs();
    if (!all.some((t) => t.dataset.tab === name)) return;
    all.forEach((t) => {
      const on = t.dataset.tab === name;
      t.setAttribute('aria-selected', String(on));
      t.tabIndex = on ? 0 : -1;
      $(`pane-${t.dataset.tab}`).hidden = !on;
      if (on && focus) t.focus();
    });
    try { sessionStorage.setItem(`sw-show-tab-${CFG.eventId}`, name); } catch (e) { /* private mode */ }
  }

  /* ---------------------------------------------------------------- display extras */
  function ding() {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      [880, 660].forEach((f, i) => {
        const o = audio.createOscillator(), g = audio.createGain(), t0 = audio.currentTime + i * 0.35;
        o.frequency.value = f; o.connect(g); g.connect(audio.destination);
        g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(0.4, t0 + 0.02);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.8); o.start(t0); o.stop(t0 + 0.85);
      });
    } catch (e) { /* no audio */ }
  }
  // Chime (and a buzz on phones) when a new call goes up: on the backstage display and the show
  // screen alike, remembered per browser. A fixed label with aria-pressed saying whether it's on.
  function setupChime() {
    const btn = $('scChime');
    if (!btn) return;
    try { chime = localStorage.getItem('sw-backstage-chime') === '1'; } catch (e) { /* private mode */ }
    const show = () => { btn.textContent = 'Chime'; btn.setAttribute('aria-pressed', String(chime)); btn.title = chime ? 'Chime is on: tap to turn it off' : 'Chime is off: tap to chime (and buzz) on a new call'; };
    show();
    btn.addEventListener('click', () => {
      chime = !chime; show();
      try { localStorage.setItem('sw-backstage-chime', chime ? '1' : '0'); } catch (e) { /* private mode */ }
      if (chime) { ding(); if (navigator.vibrate) navigator.vibrate(150); }
    });
  }
  function setupDisplay() {
    // Nothing to press on a backstage TV: the corner buttons (and the pointer) fade when idle
    const corner = $('scCorner');
    let idle = null;
    const wake = () => {
      corner.classList.remove('idle'); document.documentElement.classList.remove('idle-cursor');
      clearTimeout(idle);
      idle = setTimeout(() => { corner.classList.add('idle'); document.documentElement.classList.add('idle-cursor'); }, 4000);
    };
    ['mousemove', 'touchstart', 'keydown'].forEach((ev) => document.addEventListener(ev, wake, { passive: true }));
    wake();
  }

  /* ---------------------------------------------------------------- start */
  SC.init = function (cfg) {
    CFG = cfg;
    stay = cfg.defaultStay;
    apply(cfg.state, false);

    tabs().forEach((t) => t.addEventListener('click', () => showTab(t.dataset.tab)));
    let start = cfg.tab;
    if (start === 'next') { try { start = sessionStorage.getItem(`sw-show-tab-${cfg.eventId}`) || 'next'; } catch (e) { /* private mode */ } }
    showTab(start);
    // Arrow keys move between tabs (the usual tablist behaviour)
    document.querySelector('.sc-tabs').addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      const all = tabs(), i = all.indexOf(document.activeElement);
      if (i < 0) return;
      e.preventDefault(); e.stopPropagation();                 // not Go
      showTab(all[(i + (e.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length].dataset.tab, true);
    });

    setupChime();
    if (cfg.display) setupDisplay();

    if (cfg.canCall) {
      // Clearing takes every call off every screen: tap twice
      const twice = (b, fn) => {
        if (b.classList.contains('arm')) { clearTimeout(b._t); b.classList.remove('arm'); b.textContent = b._label; fn(); return; }
        b._label = b.textContent; b.classList.add('arm'); b.textContent = 'Tap again to clear';
        b._t = setTimeout(() => { b.classList.remove('arm'); b.textContent = b._label; }, 3000);
      };
      document.querySelectorAll('#pane-calls button[data-call]').forEach((b) => b.addEventListener('click', () => {
        if (b.dataset.call === 'clear') twice(b, () => send('clear')); else send(b.dataset.call);
      }));
      $('scCallClear').addEventListener('click', () => twice($('scCallClear'), () => send('clear')));
      document.querySelectorAll('#pane-calls button[data-stay]').forEach((b) => b.addEventListener('click', () => {
        stay = Number(b.dataset.stay);
        document.querySelectorAll('#pane-calls button[data-stay]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
      }));
      $('scOwn').addEventListener('submit', async (e) => {
        e.preventDefault();
        const input = e.target.message, text = input.value.trim();
        if (!text) { input.focus(); return; }
        if (await send('custom', text)) input.value = '';
      });
    }

    // Runs before the show caller's own keys (capture on window).
    window.addEventListener('keydown', (e) => {
      const t = e.target, typing = t && (t.isContentEditable || (t.closest && t.closest('input, textarea, select')));
      if (!typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
        const go = { n: 'next', c: 'calls', h: 'history' }[e.key.toLowerCase()];
        if (go) { e.preventDefault(); e.stopPropagation(); if (!e.repeat) showTab(go); return; }
      }
      // On a call button or tab, Space / Enter press it instead of firing Go. A foot pedal or
      // clicker (Page Down, →) still fires Go.
      const inside = t && t.closest && t.closest('.sc-side, .sc-call');
      if (inside && (e.key === ' ' || e.key === 'Enter' || (e.key.length === 1 && !typing))) e.stopPropagation();
    }, true);

    // The banner's countdown runs on the shared clock; the poll fetches new calls
    (function everySecond() {
      const had = !$('scCall').hidden;
      drawBanner();
      if (had && $('scCall').hidden) drawHistory();         // its time ran out: drop the "On screen" tag
      setTimeout(everySecond, SWClock.msToNextSecond() + 15);
    })();
    setInterval(poll, POLL_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
  };
})();
