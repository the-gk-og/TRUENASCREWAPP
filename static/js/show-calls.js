/* show-calls.js - backstage calls inside the show caller (/events/<id>/show).
 *
 * Everyone sees the call that's on the backstage display, in a strip under the top bar.
 * People who can give calls get a Calls button (or the C key) that opens a panel with the
 * standard calls, a custom message, Clear display, and the latest calls.
 *
 *   ShowCalls.init({ eventId, canCall, presets, state, open })
 *
 * Uses the backstage call endpoints (routes/backstage.py), so the backstage display, the call
 * log and this panel always agree. Everything typed goes in with textContent.
 */
(function () {
  'use strict';
  const SC = (window.ShowCalls = {});
  const POLL_MS = 3000;
  const $ = (id) => document.getElementById(id);
  let CFG, lastId = null, busy = false;

  function clock(iso) {
    if (!iso) return '';
    const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16);
    return `${h % 12 || 12}:${m} ${h < 12 ? 'am' : 'pm'}`;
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

  /* ---------------------------------------------------------------- drawing */
  function paint(s) {
    const strip = $('scCall'), c = s.call;
    strip.hidden = !c;
    if (c) {
      $('scCallText').textContent = c.message;
      $('scCallMeta').textContent = `${clock(c.sent_at)} · ${c.sent_by}`;
      if (lastId !== null && s.last_id !== lastId) {        // a new call: flash it so it's noticed
        strip.classList.remove('flash'); void strip.offsetWidth; strip.classList.add('flash');
      }
    }
    lastId = s.last_id;
    if (!CFG.canCall) return;
    $('scCallsOn').textContent = c ? c.message : 'Nothing (clear)';
    const ul = $('scCallsLog');
    ul.textContent = '';
    const log = (s.log || []).slice(0, 8);
    if (!log.length) {
      const li = document.createElement('li'); li.className = 'sc-calls-none'; li.textContent = 'No calls given yet';
      ul.appendChild(li);
    }
    log.forEach((x) => {
      const li = document.createElement('li');
      const t = document.createElement('span'); t.className = 'num'; t.textContent = clock(x.sent_at);
      const m = document.createElement('span'); m.textContent = x.kind === 'clear' ? '(display cleared)' : x.message;
      li.append(t, m);
      ul.appendChild(li);
    });
  }

  async function poll() {
    if (document.hidden || busy) return;
    try { paint(await call('GET', `/events/${CFG.eventId}/calls/state`)); } catch (e) { /* the show poll shows Reconnecting */ }
  }

  async function send(kind, message) {
    if (busy) return;
    busy = true;
    const btns = document.querySelectorAll('#scCalls button[data-call], #scCallsForm button');
    btns.forEach((b) => { b.disabled = true; });
    try {
      const r = await call('POST', `/events/${CFG.eventId}/calls`, { kind, message });
      paint(r.state);
      note(kind === 'clear' ? 'Display cleared' : 'Call sent', false);
      return true;
    } catch (e) { note(e.message, true); return false; }
    finally { busy = false; btns.forEach((b) => { b.disabled = false; }); }
  }

  let noteTimer = null;
  function note(text, bad) {
    const n = $('scCallsNote');
    n.textContent = text; n.className = `sc-calls-note${bad ? ' bad' : ''}`; n.hidden = false;
    clearTimeout(noteTimer); noteTimer = setTimeout(() => { n.hidden = true; }, bad ? 5000 : 2000);
  }

  /* ---------------------------------------------------------------- panel */
  const panel = () => $('scCalls');
  function open(show) {
    if (!CFG.canCall) return;
    const p = panel(), on = show === undefined ? p.hidden : show;
    p.hidden = !on;
    $('scCallsBtn').setAttribute('aria-expanded', String(on));
    $('scCallsBtn').classList.toggle('on', on);
    if (on) { poll(); const first = p.querySelector('button[data-call]'); if (first) first.focus(); }
    else $('scCallsBtn').focus();
  }

  SC.init = function (cfg) {
    CFG = cfg;
    paint(cfg.state);
    setInterval(poll, POLL_MS);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    if (!cfg.canCall) return;

    $('scCallsBtn').addEventListener('click', (e) => { e.stopPropagation(); open(); });
    $('scCallsClose').addEventListener('click', () => open(false));
    panel().querySelectorAll('button[data-call]').forEach((b) => b.addEventListener('click', () => send(b.dataset.call)));
    $('scCallsForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = e.target.message, text = input.value.trim();
      if (!text) { input.focus(); return; }
      if (await send('custom', text)) input.value = '';
    });

    // Runs before the show caller's own keys (capture on window): while the panel is open,
    // Space / Enter press the focused call button instead of firing Go, and E / U do nothing.
    window.addEventListener('keydown', (e) => {
      const t = e.target, typing = t && (t.isContentEditable || (t.closest && t.closest('input, textarea, select')));
      if (e.key === 'Escape' && !panel().hidden) { e.preventDefault(); e.stopPropagation(); open(false); return; }
      if (!typing && !e.ctrlKey && !e.metaKey && !e.altKey && e.key.toLowerCase() === 'c') {
        e.preventDefault(); e.stopPropagation(); if (!e.repeat) open(); return;
      }
      // A foot pedal or clicker (Page Down, →) still fires Go while the panel is open
      if (!panel().hidden && panel().contains(t) && (e.key === ' ' || e.key === 'Enter' || e.key.length === 1)) e.stopPropagation();
    }, true);

    if (cfg.open) open(true);
  };
})();
