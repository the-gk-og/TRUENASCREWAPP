/* sw-clock.js - one clock for every screen in the room.
 *
 * Each device's own clock can be seconds out, and a time sent inside a page or a poll is late by
 * however long it took to arrive. So, like NTP: ask the server for its time several times, measure
 * each round trip, and trust the fastest answer (its error is at most half that round trip, usually
 * a few milliseconds on venue wifi). Re-checked every 30 seconds, keeping the best recent answers.
 * Screens that redraw on SWClock's second boundary then change at the same moment.
 *
 *   SWClock.start(url)        // url returns {"now": "<server wall-clock ISO, to the millisecond>"}
 *   SWClock.now()             // server wall-clock time, as ms in the same frame as new Date(naiveIso)
 *   SWClock.msToNextSecond()  // how long until the server's clock ticks over to the next second
 *   SWClock.hint(naiveIso)    // a rough time from a page or a poll, used until the first sync lands
 */
(function () {
  'use strict';
  const C = (window.SWClock = {});
  const KEEP = 8;                       // best-of-recent samples
  let samples = [];                     // { offset, rtt, at }
  let offset = null, url = null, timer = null;

  C.now = () => Date.now() - (offset || 0);
  C.msToNextSecond = () => 1000 - (((C.now() % 1000) + 1000) % 1000);
  C.synced = () => samples.length > 0;

  C.hint = function (naiveIso) {
    if (samples.length || !naiveIso) return;        // a measured sync always beats a hint
    const est = Date.now() - new Date(naiveIso).getTime();
    if (offset == null || Math.abs(est - offset) > 2000) offset = est;
  };

  async function sample() {
    const t0 = performance.now(), wall0 = Date.now();
    let res;
    try { res = await fetch(url, { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } }); }
    catch (e) { return; }
    if (!res.ok) return;
    let body;
    try { body = await res.json(); } catch (e) { return; }
    const rtt = performance.now() - t0;
    if (!body || !body.now || rtt > 5000) return;
    // The server read its clock somewhere in the round trip: assume the middle
    const est = wall0 + rtt / 2 - new Date(body.now).getTime();
    samples.push({ offset: est, rtt, at: Date.now() });
    // Old samples go stale as device clocks drift: keep the recent ones, then the fastest of those
    samples = samples.filter((s) => Date.now() - s.at < 5 * 60 * 1000).slice(-KEEP);
    const best = samples.reduce((a, b) => (b.rtt < a.rtt ? b : a));
    offset = best.offset;
  }

  async function burst(n) {
    for (let i = 0; i < n; i++) {
      await sample();
      await new Promise((r) => setTimeout(r, 120));
    }
  }

  C.start = function (u) {
    if (url) return;
    url = u;
    burst(5);
    timer = setInterval(() => { if (!document.hidden) sample(); }, 30000);
    // Phones sleep: when the screen comes back, measure again straight away
    document.addEventListener('visibilitychange', () => { if (!document.hidden) burst(3); });
  };
})();
