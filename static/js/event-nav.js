/* event-nav.js - small extras on the event page.
 *
 *   [ and ]   go to the previous / next event (the header's arrows), unless you're typing
 *   ?ro=<id>  (from the top bar search) scrolls to that act or song in the running order and flashes it
 */
(function () {
  'use strict';
  const typing = (t) => t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName));

  document.addEventListener('keydown', (e) => {
    if ((e.key !== '[' && e.key !== ']') || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (typing(e.target) || document.querySelector('dialog[open], .sw-overlay [role=dialog]')) return;
    const a = document.querySelector(`.ev-adjacent [data-adjacent="${e.key}"]`);
    if (!a) return;
    e.preventDefault();
    location.href = a.href;
  });

  const id = new URLSearchParams(location.search).get('ro');
  if (!id || !/^\d+$/.test(id)) return;
  const list = document.getElementById('runList');
  if (!list) return;
  // running-order.js draws the list (and may redraw it), so wait for the row to appear
  let done = false;
  const find = () => {
    if (done) return;
    const box = list.querySelector(`[data-id="${id}"]`);
    if (!box) return;
    const row = box.classList.contains('ro-act') ? box.querySelector('.ro-act-row') || box : box;
    done = true;
    obs.disconnect();
    row.scrollIntoView({ block: 'center', behavior: 'smooth' });
    row.classList.add('ro-found');
    setTimeout(() => row.classList.remove('ro-found'), 2600);
    // Drop ?ro= so a reload or a shared link doesn't flash it again
    const u = new URL(location.href);
    u.searchParams.delete('ro');
    history.replaceState(null, '', u.pathname + u.search + u.hash);
  };
  const obs = new MutationObserver(find);
  obs.observe(list, { childList: true, subtree: true });
  setTimeout(() => obs.disconnect(), 10000);
  find();
})();
