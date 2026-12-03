/*
 * sw-ui.js - shared UI helpers for the events system.
 *
 *   SW.api(method, url, data)      fetch JSON, throws Error(.status, .payload)
 *   SW.toast(msg, type, opts)      small notification (opts.action + onAction: a button, e.g. Undo)
 *   SW.undoToast(msg, onUndo)      a toast with an Undo button (15 s, waits on hover/focus, Ctrl+Z)
 *   SW.confirm(msg, opts)          -> Promise<boolean>
 *   SW.choice(msg, options, opts)  -> Promise<value|null>
 *   SW.form({...})                 declarative modal form (see below)
 *   SW.mdEditor(textarea)          Markdown toolbar + live preview
 *   SW.eventForm({...})            create / edit an event
 *   SW.shiftForm({...})            add / edit a person's shift
 *   SW.bulkShiftForm({...})        pick many people and give them all the same shift
 *   SW.scheduleForm / SW.runForm   schedule items + running-order acts / songs
 *   SW.taskForm({...})             add / edit an event task, shift task or assigned task
 *   SW.tabs(tablist, panelFor)     completes the ARIA tab pattern (roles, ids, arrow keys)
 *   SW.announce(msg, assertive)    say something to screen readers
 *
 * Everything user-supplied is escaped with SW.esc before touching innerHTML.
 * Markdown HTML comes from the server, already sanitised.
 */
(function () {
  'use strict';
  const SW = (window.SW = window.SW || {});
  SW.CANCEL = { cancelled: true };

  const pad = (n) => String(n).padStart(2, '0');

  SW.esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  /** Date | ISO string -> 'YYYY-MM-DDTHH:MM' (or 'YYYY-MM-DD'), wall-clock, no timezone maths. */
  SW.toInput = (v, dateOnly) => {
    if (!v) return '';
    if (typeof v === 'string') return dateOnly ? v.slice(0, 10) : v.slice(0, 16);
    const d = `${v.getFullYear()}-${pad(v.getMonth() + 1)}-${pad(v.getDate())}`;
    return dateOnly ? d : `${d}T${pad(v.getHours())}:${pad(v.getMinutes())}`;
  };

  SW.addHours = (input, h) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(input || '');
    if (!m) return '';
    const d = new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0));
    d.setHours(d.getHours() + h);
    return SW.toInput(d);
  };

  function el(tag, cls, html) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }

  // ------------------------------------------------------------------ API
  SW.api = async function (method, url, data) {
    const opts = { method, headers: { Accept: 'application/json' }, credentials: 'same-origin' };
    if (data !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(data);
    }
    let res;
    try {
      res = await fetch(url, opts);
    } catch (e) {
      const err = new Error('Network error - check your connection and try again');
      err.status = 0;
      throw err;
    }
    if (!(res.headers.get('content-type') || '').includes('json')) {
      const err = new Error(res.ok ? 'Your session has expired - please log in again'
        : `Request failed (${res.status})`);
      err.status = res.ok ? 401 : res.status;
      err.payload = {};
      throw err;
    }
    const payload = await res.json();
    if (!res.ok || (payload && payload.error)) {
      const err = new Error((payload && payload.error) || `Request failed (${res.status})`);
      err.status = res.status;
      err.payload = payload || {};
      throw err;
    }
    return payload;
  };

  SW.reloadSoon = () => setTimeout(() => location.reload(), 300);

  // ---------------------------------------------------------------- toasts
  // opts (optional) adds a button (e.g. Undo); clicking it runs the callback once and closes the toast.
  // Either { action: 'Undo', onAction: fn, duration: ms } or { action: { label, onClick } }.
  // The text is also written to an empty live region (base.html), which screen readers announce
  // reliably; errors go to the assertive one. A toast waits while the pointer or focus is on it.
  // The newest toast with an action can be run from the keyboard with Ctrl+Z / Cmd+Z.
  const liveNode = (assertive) => {
    const id = assertive ? 'swAlert' : 'swLive';
    let n = document.getElementById(id);
    if (!n) {
      n = el('div', 'sr-only sw-live'); n.id = id;
      n.setAttribute('role', assertive ? 'alert' : 'status');
      n.setAttribute('aria-live', assertive ? 'assertive' : 'polite');
      document.body.appendChild(n);
    }
    return n;
  };
  SW.announce = function (msg, assertive) {
    const n = liveNode(assertive);
    n.textContent = '';
    // a fresh node per message so the same words twice are still read
    setTimeout(() => { const p = el('p'); p.textContent = msg; n.replaceChildren(p); }, 60);
  };
  const actionToasts = [];
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || '');
  SW.toast = function (msg, type, opts) {
    opts = opts || {};
    if (opts.action && typeof opts.action === 'object') {
      opts = { ...opts, onAction: opts.action.onClick, action: opts.action.label || 'Undo' };
    }
    let box = document.querySelector('.sw-toasts');
    if (!box) { box = el('div', 'sw-toasts'); document.body.appendChild(box); }
    const t = el('div', `sw-toast ${type === 'error' ? 'error' : 'ok'}`);
    let timer = null, left = opts.duration || (opts.action ? 15000 : type === 'error' ? 7000 : 4000), since = 0;
    const close = () => {
      clearTimeout(timer);
      const i = actionToasts.indexOf(api); if (i >= 0) actionToasts.splice(i, 1);
      if (t.isConnected && !t.classList.contains('out')) { t.classList.add('out'); setTimeout(() => t.remove(), 250); }
    };
    const run = () => { if (!t.isConnected || t.classList.contains('out')) return; close(); if (opts.onAction) opts.onAction(); };
    const api = { close, run };
    let spoken = msg;
    if (opts.action) {
      t.classList.add('has-action');
      const m = el('span'); m.textContent = msg;
      const b = el('button', 'sw-toast-btn'); b.type = 'button'; b.textContent = opts.action;
      b.setAttribute('aria-keyshortcuts', isMac ? 'Meta+Z' : 'Control+Z');
      b.addEventListener('click', run, { once: true });
      t.append(m, b);
      actionToasts.push(api);
      spoken = `${msg}. ${opts.action}: press ${isMac ? 'Command' : 'Control'} Z.`;
    } else t.textContent = msg;
    box.appendChild(t);
    SW.announce(spoken, type === 'error');
    const start = () => { clearTimeout(timer); since = Date.now(); timer = setTimeout(close, left); };
    const pause = () => { if (!timer) return; clearTimeout(timer); timer = null; left = Math.max(left - (Date.now() - since), 2000); };
    const resume = () => { if (!timer && !t.matches(':hover') && !t.contains(document.activeElement)) start(); };
    t.addEventListener('mouseenter', pause);
    t.addEventListener('mouseleave', resume);
    t.addEventListener('focusin', pause);
    t.addEventListener('focusout', () => setTimeout(resume, 0));
    start();
    return api;
  };
  /** A toast with an Undo button for about 15 seconds: SW.undoToast('Deleted “Band”', () => putBack()). */
  SW.undoToast = (msg, onUndo) => SW.toast(msg, 'ok', { action: 'Undo', onAction: onUndo });
  document.addEventListener('keydown', (e) => {
    if (e.defaultPrevented || !actionToasts.length || e.key.toLowerCase() !== 'z' || e.shiftKey || e.altKey || !(e.ctrlKey || e.metaKey)) return;
    const t = e.target;
    if (t && (t.isContentEditable || (t.matches && t.matches('input, textarea, select')))) return; // the field's own undo
    e.preventDefault();
    actionToasts[actionToasts.length - 1].run();
  });

  // --------------------------------------------------------------- dialogs
  const stack = [];
  let dlgSeq = 0;
  const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), '
    + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"]), [contenteditable="true"], summary';
  const focusables = (root) => [...root.querySelectorAll(FOCUSABLE)].filter((n) => n.offsetParent !== null || n === document.activeElement);
  // While a dialog is open, everything else on the page is inert: no Tab, no screen-reader browsing.
  // Toasts and the live regions stay reachable (Undo must keep working).
  function syncInert() {
    const top = stack[stack.length - 1];
    [...document.body.children].forEach((n) => {
      const keep = !top || n === top.overlay || n.matches('.sw-toasts, .sw-live, script, style');
      if (!keep && !n.inert) { n.inert = true; n.dataset.swInert = '1'; }
      else if (keep && n.dataset.swInert) { n.inert = false; delete n.dataset.swInert; }
    });
  }
  document.addEventListener('keydown', (e) => {
    if (!stack.length) return;
    const top = stack[stack.length - 1];
    if (e.key === 'Escape') {
      // let an open <select>, the markdown preview or an autocomplete list take the first Esc
      if (e.defaultPrevented) return;
      e.preventDefault();
      top.requestClose();
    } else if (e.key === 'Tab') {
      // keep Tab inside the dialog, wrapping at either end
      const f = focusables(top.el);
      if (!f.length) { e.preventDefault(); top.el.focus(); return; }
      const first = f[0], last = f[f.length - 1], a = document.activeElement;
      if (e.shiftKey && (a === first || !top.el.contains(a))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (a === last || !top.el.contains(a))) { e.preventDefault(); first.focus(); }
    }
  });
  // Leaving the page while a dialog holds unsaved typing asks the browser to warn.
  window.addEventListener('beforeunload', (e) => {
    if (stack.some((d) => d.isDirty())) { e.preventDefault(); e.returnValue = ''; }
  });

  // Typing into a field counts as a change; search boxes and [data-sw-nodirty] don't.
  const countsAsChange = (t) => t && t.matches && t.matches('input, textarea, select')
    && t.type !== 'search' && !t.closest('[data-sw-nodirty]');

  /**
   * SW.dialog({title, wide, onClose, isDirty}) -> {el, body, setTitle, close, requestClose, isDirty, markClean}
   * close() always closes. requestClose() (Esc, the ×, a click outside) first asks
   * "Discard your changes?" when the person has typed into it. Pass isDirty() to
   * decide that yourself; by default any typing in the dialog counts.
   */
  function openDialog({ title, wide, onClose, isDirty }) {
    const overlay = el('div', 'sw-overlay');
    const dlg = el('div', `sw-dialog${wide ? ' wide' : ''}`);
    dlg.setAttribute('role', 'dialog');
    dlg.setAttribute('aria-modal', 'true');
    dlg.tabIndex = -1;
    const head = el('div', 'sw-dialog-head');
    const h = el('h2'); h.textContent = title || '';
    h.id = `swDlgTitle${++dlgSeq}`;
    dlg.setAttribute('aria-labelledby', h.id);
    const opener = document.activeElement;
    const x = el('button', 'sw-x', '&times;'); x.type = 'button'; x.setAttribute('aria-label', 'Close');
    head.append(h, x);
    const bodyEl = el('div', 'sw-dialog-body');
    dlg.append(head, bodyEl);
    overlay.appendChild(dlg);
    document.body.appendChild(overlay);
    document.body.classList.add('sw-noscroll');
    const api = {
      el: dlg, body: bodyEl, overlay, setTitle: (t) => { h.textContent = t; },
      close() {
        const i = stack.indexOf(api);
        if (i < 0) return;
        stack.splice(i, 1);
        overlay.remove();
        if (!stack.length) document.body.classList.remove('sw-noscroll');
        syncInert();
        // focus goes back where it was, unless the closing action already moved it somewhere sensible
        const a = document.activeElement;
        if (opener && opener.isConnected && opener.focus && (!a || a === document.body || !a.isConnected)) {
          try { opener.focus({ preventScroll: true }); } catch (e) { /* ignore */ }
        }
        if (onClose) onClose();
      },
      isDirty: () => (isDirty ? !!isDirty(touched) : touched),
      markClean() { touched = false; },
      async requestClose() {
        if (asking || stack[stack.length - 1] !== api) return;
        if (api.isDirty()) {
          asking = true;
          const ok = await SW.confirm('What you typed here will be lost.', {
            title: 'Discard your changes?', okText: 'Discard', cancelText: 'Keep editing', danger: true });
          asking = false;
          if (!ok) return;
        }
        api.close();
      },
    };
    let touched = false, asking = false;
    const touch = (e) => { if (e.isTrusted && countsAsChange(e.target)) touched = true; };
    dlg.addEventListener('input', touch);
    dlg.addEventListener('change', touch);
    x.addEventListener('click', () => api.requestClose());
    // a click outside the dialog closes it (only when the press also started outside,
    // so drag-selecting text out of a field doesn't)
    let downOutside = false;
    overlay.addEventListener('mousedown', (e) => { downOutside = e.target === overlay; });
    overlay.addEventListener('click', (e) => { if (downOutside && e.target === overlay) api.requestClose(); downOutside = false; });
    stack.push(api);
    syncInert();
    // Callers usually focus a field themselves; if they don't, put focus in the dialog
    setTimeout(() => {
      if (!dlg.isConnected || dlg.contains(document.activeElement)) return;
      const f = focusables(bodyEl).find((n) => !n.matches('.sw-x'));
      (f || dlg).focus();
    }, 0);
    return api;
  }
  SW.dialog = openDialog;

  SW.confirm = function (message, opts) {
    opts = opts || {};
    return new Promise((resolve) => {
      let answer = false;
      const d = openDialog({ title: opts.title || 'Are you sure?', onClose: () => resolve(answer) });
      const p = el('p', 'sw-confirm-text'); p.textContent = message;
      if (opts.html) p.innerHTML = opts.html;
      const foot = el('div', 'sw-actions');
      const no = el('button', 'btn btn-secondary'); no.type = 'button';
      no.textContent = opts.cancelText || 'Cancel';
      const yes = el('button', `btn ${opts.danger ? 'btn-danger' : 'btn-primary'}`); yes.type = 'button';
      yes.textContent = opts.okText || 'Confirm';
      no.onclick = () => d.close();
      yes.onclick = () => { answer = true; d.close(); };
      foot.append(no, yes);
      d.body.append(p, foot);
      yes.focus();
    });
  };

  SW.choice = function (message, options, opts) {
    opts = opts || {};
    return new Promise((resolve) => {
      let answer = null;
      const d = openDialog({ title: opts.title || 'Choose', onClose: () => resolve(answer) });
      const p = el('p', 'sw-confirm-text'); p.textContent = message;
      const list = el('div', 'sw-choices');
      options.forEach((o) => {
        const b = el('button', `btn ${o.danger ? 'btn-danger' : 'btn-secondary'} sw-choice`);
        b.type = 'button'; b.textContent = o.label;
        b.onclick = () => { answer = o.value; d.close(); };
        list.appendChild(b);
      });
      d.body.append(p, list);
    });
  };

  // ------------------------------------------------------------------ tabs
  /**
   * SW.tabs(tablist, panelFor) completes the ARIA tab pattern on existing markup:
   * role=tab / tabpanel, aria-controls + aria-labelledby, one Tab stop (roving tabindex)
   * and Left/Right/Home/End to move between tabs (which also selects, by clicking it).
   * The page keeps its own click handler and marks the chosen tab with aria-selected
   * (or the class "on"); this keeps the rest in step.  panelFor(tab) -> panel element.
   */
  SW.tabs = function (list, panelFor) {
    if (!list) return;
    list.setAttribute('role', 'tablist');
    const tabs = () => [...list.querySelectorAll('button, [role=tab]')].filter((t) => !t.hidden);
    const isOn = (t) => t.getAttribute('aria-selected') === 'true' || t.classList.contains('on');
    let syncing = false;
    const sync = () => {
      if (syncing) return;
      syncing = true;
      const all = tabs();
      const on = all.find(isOn) || all[0];
      all.forEach((t, i) => {
        t.setAttribute('role', 'tab');
        if (!t.id) t.id = `${list.id || 'swTabs'}-tab-${i}`;
        const sel = t === on;
        if (t.getAttribute('aria-selected') !== String(sel)) t.setAttribute('aria-selected', String(sel));
        t.tabIndex = sel ? 0 : -1;
        const p = panelFor(t);
        if (p) {
          if (!p.id) p.id = `${t.id}-panel`;
          t.setAttribute('aria-controls', p.id);
          p.setAttribute('role', 'tabpanel');
          p.setAttribute('aria-labelledby', t.id);
          if (!p.hasAttribute('tabindex')) p.tabIndex = 0;   // so a panel with no controls is still reachable
        }
      });
      syncing = false;
    };
    new MutationObserver(sync).observe(list, { subtree: true, attributes: true, attributeFilter: ['aria-selected', 'class', 'hidden'] });
    list.addEventListener('keydown', (e) => {
      const all = tabs(), i = all.indexOf(document.activeElement);
      if (i < 0) return;
      let n = null;
      if (e.key === 'ArrowRight' || e.key === 'ArrowDown') n = (i + 1) % all.length;
      else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') n = (i - 1 + all.length) % all.length;
      else if (e.key === 'Home') n = 0;
      else if (e.key === 'End') n = all.length - 1;
      if (n === null) return;
      e.preventDefault();
      all[n].focus();
      all[n].click();
    });
    sync();
    return { sync };
  };

  // -------------------------------------------------------------- markdown
  SW.mdEditor = function (ta) {
    const wrap = el('div', 'sw-md');
    ta.parentNode.insertBefore(wrap, ta);
    const bar = el('div', 'sw-md-bar');
    const tabs = el('div', 'sw-md-tabs');
    const tWrite = el('button', 'on', 'Write'); tWrite.type = 'button';
    const tPrev = el('button', '', 'Preview'); tPrev.type = 'button';
    tabs.append(tWrite, tPrev);
    const tools = el('div', 'sw-md-tools');
    const preview = el('div', 'sw-md-preview md-content'); preview.hidden = true;

    const wrapSel = (pre, post, ph) => {
      const s = ta.selectionStart, e = ta.selectionEnd;
      const sel = ta.value.slice(s, e) || ph;
      ta.setRangeText(pre + sel + post, s, e, 'end');
      ta.focus();
      ta.setSelectionRange(s + pre.length, s + pre.length + sel.length);
    };
    const linePre = (pre) => {
      const s = ta.selectionStart, e = ta.selectionEnd;
      const from = ta.value.lastIndexOf('\n', s - 1) + 1;
      const block = ta.value.slice(from, e).split('\n').map((l, i) => (typeof pre === 'function' ? pre(i) : pre) + l).join('\n');
      ta.setRangeText(block, from, e, 'end');
      ta.focus();
    };
    const link = () => {
      const s = ta.selectionStart, e = ta.selectionEnd;
      const sel = ta.value.slice(s, e) || 'link text';
      ta.setRangeText(`[${sel}](https://)`, s, e, 'end');
      ta.focus();
      const end = s + sel.length + 3;
      ta.setSelectionRange(end, end + 8);
    };
    const buttons = [
      ['<b>B</b>', 'Bold (Ctrl+B)', () => wrapSel('**', '**', 'bold')],
      ['<i>I</i>', 'Italic (Ctrl+I)', () => wrapSel('*', '*', 'italic')],
      ['H', 'Heading', () => linePre('## ')],
      ['&bull;', 'Bullet list', () => linePre('- ')],
      ['1.', 'Numbered list', () => linePre((i) => `${i + 1}. `)],
      ['&ldquo;', 'Quote', () => linePre('> ')],
      ['&lt;/&gt;', 'Code', () => wrapSel('`', '`', 'code')],
      ['<i class="fas fa-link"></i>', 'Link (Ctrl+K)', link],
    ];
    buttons.forEach(([label, title, fn]) => {
      const b = el('button', '', label); b.type = 'button'; b.title = title;
      b.setAttribute('aria-label', title);
      b.addEventListener('mousedown', (ev) => ev.preventDefault());
      b.onclick = fn;
      tools.appendChild(b);
    });
    bar.append(tabs, tools);

    ta.addEventListener('keydown', (e) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      const k = e.key.toLowerCase();
      if (k === 'b') { e.preventDefault(); wrapSel('**', '**', 'bold'); }
      else if (k === 'i') { e.preventDefault(); wrapSel('*', '*', 'italic'); }
      else if (k === 'k') { e.preventDefault(); link(); }
    });

    const show = (mode) => {
      const prev = mode === 'preview';
      tWrite.classList.toggle('on', !prev); tPrev.classList.toggle('on', prev);
      ta.hidden = prev; preview.hidden = !prev; tools.style.visibility = prev ? 'hidden' : '';
    };
    tWrite.onclick = () => show('write');
    tPrev.onclick = async () => {
      show('preview');
      if (!ta.value.trim()) { preview.innerHTML = '<p class="sw-muted">Nothing to preview yet.</p>'; return; }
      preview.innerHTML = '<p class="sw-muted">Rendering…</p>';
      try {
        const r = await SW.api('POST', '/api/markdown/preview', { text: ta.value });
        preview.innerHTML = r.html || '<p class="sw-muted">Nothing to preview yet.</p>';
      } catch (err) {
        preview.innerHTML = `<p class="sw-error">${SW.esc(err.message)}</p>`;
      }
    };
    wrap.append(bar, ta, preview);
    const hint = el('div', 'sw-hint', 'Markdown supported: **bold**, *italic*, lists, links, tables.');
    wrap.appendChild(hint);
    return wrap;
  };

  // ------------------------------------------------------------------ forms
  /**
   * SW.form({
   *   title, fields: [{name,label,type,required,options,placeholder,hint,half,show,rows,
   *                    suggestions, allDayToggle, min, max, value,
   *                    onChange(value, setValue)}],   // setValue(name, value) fills another field
   *   values, submitText, danger, wide,
   *   onSubmit: async (values) => result    // throw Error to show it in the dialog
   * }) -> Promise<result | null>
   * Types: text number textarea markdown datetime date select checkbox days times info
   */
  SW.form = function (cfg) {
    return new Promise((resolve) => {
      let result = null, snapshot = null, saving = false;
      // changed = the person typed something and the values differ from what it opened with.
      // While saving it isn't: onSubmit may navigate away (e.g. to the new item's page).
      const formDirty = (touched) => !saving && touched && snapshot !== null && snap() !== snapshot;
      const d = openDialog({ title: cfg.title, wide: cfg.wide, onClose: () => resolve(result), isDirty: formDirty });
      const form = el('form', 'sw-form');
      const values = cfg.values || {};
      const nodes = {};
      const uid = 'f' + Math.random().toString(36).slice(2, 7);
      let row = null;

      cfg.fields.forEach((f) => {
        const wrap = el('div', 'sw-field' + (f.half ? ' half' : ''));
        const id = `${uid}-${f.name}`;
        const init = values[f.name] != null ? values[f.name] : (f.value != null ? f.value : '');
        let input;
        if (f.type === 'info') {
          wrap.className = 'sw-info';
          wrap.textContent = f.text || init;
          form.appendChild(wrap);
          row = null;
          return;
        }
        if (f.type !== 'checkbox' && f.label) {
          const lab = el('label'); lab.htmlFor = id;
          lab.innerHTML = SW.esc(f.label) + (f.required ? ' <span class="req">*</span>' : '');
          wrap.appendChild(lab);
        }
        switch (f.type) {
          case 'textarea':
          case 'markdown':
            input = el('textarea'); input.rows = f.rows || (f.type === 'markdown' ? 6 : 3);
            input.value = init; break;
          case 'select':
            input = el('select');
            (f.options || []).forEach((o) => {
              const op = el('option'); op.value = o.value; op.textContent = o.label;
              input.appendChild(op);
            });
            input.value = init !== '' ? init : (f.options && f.options[0] ? f.options[0].value : '');
            break;
          case 'checkbox': {
            input = el('input'); input.type = 'checkbox'; input.checked = !!init;
            const lab = el('label', 'sw-check'); lab.htmlFor = id;
            lab.append(input, document.createTextNode(' ' + (f.label || '')));
            wrap.appendChild(lab);
            break;
          }
          case 'times': {
            // Repeatable labeled times: [{label, start, end}] - e.g. Bump-in, Show 1, Show 2
            input = el('div', 'sw-times');
            const dl = el('datalist'); dl.id = id + '-dl';
            TIME_LABELS.forEach((t) => { const o = el('option'); o.value = t; dl.appendChild(o); });
            input.appendChild(dl);
            const list = el('div'); list.style.cssText = 'display:flex;flex-direction:column;gap:.6rem';
            const addRow = (t) => {
              const r = el('div', 'sw-time-row');
              r.style.cssText = 'display:grid;grid-template-columns:1fr 1fr auto;gap:.4rem;align-items:end;padding:.5rem;border:1px solid var(--border,#3a3a3a);border-radius:8px';
              const mk = (cls, type, val, ph, lab) => {
                const w = el('div'); w.style.cssText = 'display:flex;flex-direction:column;gap:.15rem;min-width:0';
                const l = el('label', null, lab); l.style.fontSize = '.75rem';
                const i = el('input', cls); i.type = type; i.value = val || ''; i.required = true;
                if (ph) i.placeholder = ph;
                w.append(l, i); return [w, i];
              };
              const [wl, il] = mk('t-label', 'text', t.label, 'e.g. Show 1', 'Label'); il.maxLength = 100; il.setAttribute('list', dl.id);
              wl.style.gridColumn = '1 / 3';
              const [ws, is] = mk('t-start', 'datetime-local', SW.toInput(t.start), '', 'Starts');
              const [we, ie] = mk('t-end', 'datetime-local', SW.toInput(t.end), '', 'Ends');
              const del = el('button', 'btn btn-ghost btn-icon', '<i class="fas fa-trash"></i>');
              del.type = 'button'; del.title = 'Remove this time'; del.setAttribute('aria-label', 'Remove this time');
              del.style.gridRow = '1'; del.style.gridColumn = '3';
              del.onclick = () => r.remove();
              // picking a start fills a 2-hour end if the end is empty or before it
              is.addEventListener('change', () => { if (is.value && (!ie.value || ie.value <= is.value)) ie.value = SW.addHours(is.value, 2); });
              r.append(wl, del, ws, we);
              list.appendChild(r);
              return r;
            };
            (Array.isArray(init) ? init : []).forEach(addRow);
            const add = el('button', 'btn btn-sm btn-secondary', '<i class="fas fa-plus"></i> Add time');
            add.type = 'button'; add.style.marginTop = '.5rem';
            add.onclick = () => {
              const rows = list.querySelectorAll('.sw-time-row');
              const last = rows[rows.length - 1];
              const base = last ? last.querySelector('.t-end').value : (f.defaultStart || '');
              const r = addRow({ label: '', start: base, end: base ? SW.addHours(base, 2) : '' });
              r.querySelector('.t-label').focus();
            };
            input.append(list, add);
            input.readTimes = () => [...list.querySelectorAll('.sw-time-row')].map((r) => ({
              label: r.querySelector('.t-label').value.trim(),
              start: r.querySelector('.t-start').value, end: r.querySelector('.t-end').value }));
            break;
          }
          case 'days': {
            input = el('div', 'sw-days');
            const chosen = String(init || '').match(/[0-6]/g) || [];
            ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'].forEach((n, i) => {
              const l = el('label'); const c = el('input'); c.type = 'checkbox'; c.value = i;
              c.checked = chosen.includes(String(i)); l.append(c, document.createTextNode(n));
              input.appendChild(l);
            });
            break;
          }
          case 'datetime':
          case 'date':
          case 'number':
          default:
            input = el('input');
            input.type = f.type === 'datetime' ? 'datetime-local' : (f.type || 'text');
            if (f.type === 'number') { input.min = f.min ?? ''; input.max = f.max ?? ''; }
            input.value = init;
            if (f.type === 'datetime' && f.allDayToggle && values[f.allDayToggle]) {
              input.type = 'date'; input.value = SW.toInput(init, true);
            }
        }
        input.id = id; input.name = f.name;
        if (f.required && f.type !== 'checkbox') input.required = true;
        if (f.placeholder) input.placeholder = f.placeholder;
        if (f.maxLength) input.maxLength = f.maxLength;
        if (f.accept) input.accept = f.accept;
        if (f.suggestions) {
          const dl = el('datalist'); dl.id = id + '-dl';
          f.suggestions.forEach((s) => { const o = el('option'); o.value = s; dl.appendChild(o); });
          wrap.appendChild(dl); input.setAttribute('list', dl.id);
        }
        if (f.type !== 'checkbox') wrap.appendChild(input);
        if (f.hint) wrap.appendChild(el('div', 'sw-hint', SW.esc(f.hint)));
        nodes[f.name] = { f, wrap, input };
        if (f.onChange) input.addEventListener('change', () => f.onChange(input.value, setValue));

        if (f.half) {
          if (!row || row.children.length >= 2) { row = el('div', 'sw-row'); form.appendChild(row); }
          row.appendChild(wrap);
        } else { row = null; form.appendChild(wrap); }
        if (f.type === 'markdown') SW.mdEditor(input);
      });

      // lets a field's onChange fill in other fields: setValue(name, value)
      const setValue = (name, value) => {
        const n = nodes[name];
        if (!n) return;
        if (n.f.type === 'checkbox') n.input.checked = !!value;
        else n.input.value = value == null ? '' : value;
        n.input.dispatchEvent(new Event('change', { bubbles: true }));
      };

      const read = () => {
        const out = {};
        Object.values(nodes).forEach(({ f, wrap, input }) => {
          if (wrap.hidden) return;
          if (f.type === 'checkbox') out[f.name] = input.checked;
          else if (f.type === 'number') out[f.name] = input.value === '' ? null : Number(input.value);
          else if (f.type === 'file') out[f.name] = input.files[0] || null;
          else if (f.type === 'times') out[f.name] = input.readTimes();
          else if (f.type === 'days') out[f.name] = [...input.querySelectorAll('input:checked')].map((c) => c.value).join(',');
          else out[f.name] = input.value;
        });
        return out;
      };

      const refresh = () => {
        const vals = read();
        // all-day toggles switch datetime inputs between date and datetime-local
        Object.values(nodes).forEach(({ f, input }) => {
          if (f.type === 'datetime' && f.allDayToggle && nodes[f.allDayToggle]) {
            const wantDate = nodes[f.allDayToggle].input.checked;
            if (wantDate && input.type !== 'date') {
              const v = input.value; input.type = 'date'; input.value = v.slice(0, 10);
            } else if (!wantDate && input.type !== 'datetime-local') {
              const v = input.value; input.type = 'datetime-local';
              input.value = v ? `${v.slice(0, 10)}T${f.defaultTime || '09:00'}` : '';
            }
          }
        });
        Object.values(nodes).forEach(({ f, wrap, input }) => {
          if (!f.show) return;
          const vis = !!f.show(read());
          wrap.hidden = !vis;
          if (input.tagName && 'disabled' in input) input.disabled = !vis;
        });
        void vals;
      };
      form.addEventListener('input', refresh);
      form.addEventListener('change', refresh);

      const err = el('div', 'sw-error'); err.hidden = true; err.setAttribute('role', 'alert');
      const foot = el('div', 'sw-actions');
      (cfg.extraButtons || []).forEach((b) => {
        const btn = el('button', `btn ${b.danger ? 'btn-danger' : 'btn-secondary'} sw-left`);
        btn.type = 'button'; btn.innerHTML = b.label;
        btn.onclick = async () => { const r = await b.onClick(); if (r) { result = r; d.close(); } };
        foot.appendChild(btn);
      });
      const cancel = el('button', 'btn btn-secondary', 'Cancel'); cancel.type = 'button';
      cancel.onclick = () => d.close();
      const submit = el('button', `btn ${cfg.danger ? 'btn-danger' : 'btn-primary'}`);
      submit.type = 'submit'; submit.textContent = cfg.submitText || 'Save';
      foot.append(cancel, submit);
      form.append(err, foot);
      d.body.appendChild(form);
      refresh();
      const snap = () => JSON.stringify(read(), (k, v) => (v instanceof File ? `${v.name}:${v.size}` : v));
      snapshot = snap();
      const first = form.querySelector('input:not([type=checkbox]),select,textarea');
      if (first) setTimeout(() => first.focus(), 30);

      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!form.reportValidity()) return;
        err.hidden = true;
        submit.disabled = true;
        const label = submit.textContent;
        submit.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Saving…';
        saving = true;
        try {
          const r = await cfg.onSubmit(read());
          result = r === undefined ? true : r;
          d.close();
        } catch (ex) {
          if (ex !== SW.CANCEL) { err.textContent = ex.message || 'Something went wrong'; err.hidden = false; }
        } finally {
          saving = false;
          submit.disabled = false; submit.textContent = label;
        }
      });
    });
  };

  // ----------------------------------------------------- domain-level forms
  const REC_OPTIONS = [
    { value: '', label: 'Does not repeat' }, { value: 'daily', label: 'Daily' },
    { value: 'weekly', label: 'Weekly' }, { value: 'biweekly', label: 'Every 2 weeks' },
    { value: 'monthly', label: 'Monthly' }, { value: 'yearly', label: 'Yearly' },
  ];

  /**
   * Save an event whose date may change (edit form or calendar drag). `send(extra)` makes the
   * request. When people are already on its shifts the server answers 409 `move_choice`: ask
   * whether the schedule and shifts move too, then resend with { move }. Afterwards, list
   * anyone the move gave a clash. Throws SW.CANCEL if the organiser backs out.
   */
  SW.moveEvent = async function (send) {
    let r;
    try { r = await send({}); } catch (err) {
      if (!(err.status === 409 && err.payload && err.payload.move_choice)) throw err;
      const move = await SW.choice(`${err.message}. Move their shifts, the schedule and the labeled times with the event? They will be told their new call time.`, [
        { value: 'all', label: 'Move everything' },
        { value: 'event', label: 'Just the event (keep shifts and schedule where they are)' },
      ], { title: 'Moving the event' });
      if (!move) throw SW.CANCEL;
      r = await send({ move });
    }
    if (r && r.clashes && r.clashes.length) {
      const list = r.clashes.map((c) => `• ${c.name}: ${c.conflicts.join('; ')}`).join('\n');
      await SW.confirm(`After the move, these people now clash with something else:\n\n${list}\n\nCheck the Team tab.`,
        { title: 'Clashes after the move', okText: 'OK', cancelText: 'Close' });
    }
    return r;
  };

  /** Create (no `event`) or edit an event.  Resolves with the API response or null. */
  SW.eventForm = async function ({ event, defaults, canRecur, templateId }) {
    const edit = !!event;
    const d = Object.assign({ all_day: false }, defaults || {}, event || {});
    if (!d.event_date) {
      // The next quarter hour, but never a time in the middle of the night: late in the
      // evening or before 7 am the form starts at the next 9:00 am instead.
      const next = new Date(Date.now() - (Date.now() % 900000) + 900000);
      if (next.getHours() >= 22 || next.getHours() < 7) {
        if (next.getHours() >= 22) next.setDate(next.getDate() + 1);
        next.setHours(9, 0, 0, 0);
      }
      d.event_date = SW.toInput(next);
    }
    if (!d.event_end_date) d.event_end_date = d.all_day ? d.event_date : SW.addHours(d.event_date, 3);
    // Admins creating an event can start from a saved template (see /event-templates).
    let templates = [];
    if (!edit && canRecur) {
      try { templates = (await SW.api('GET', '/api/event-templates')).templates || []; } catch (e) { templates = []; }
    }
    const fields = [];
    if (templates.length) {
      const byId = {};
      templates.forEach((t) => { byId[t.id] = t; });
      const describe = (t) => t ? 'Adds: ' + t.part_labels.join(', ') + '. Times move to the new start.' : '';
      const fillFrom = (id, set) => {
        const t = byId[id];
        const hint = form && form.querySelector('[name="template_id"]').closest('.sw-field').querySelector('.sw-hint');
        if (hint) hint.textContent = describe(t) || 'Pick a saved template to copy its parts into this event.';
        if (!t) return;
        const box = (name) => form && form.querySelector(`[name="${name}"]`);
        const title = box('title');
        if (title && !title.value) set('title', t.title || t.name);
        const det = t.details;
        if (!det) return;
        if (box('location') && !box('location').value) set('location', det.location);
        if (box('description') && !box('description').value) set('description', det.description);
        set('all_day', det.all_day);
        const start = box('event_date') && box('event_date').value;
        if (start && det.length && !det.all_day) {
          const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(start);
          if (m) set('event_end_date', SW.toInput(new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5] + det.length)));
        }
      };
      let form = null;
      const topForm = () => [...document.querySelectorAll('.sw-overlay .sw-form')].pop();
      fields.push({
        name: 'template_id', label: 'Start from a template', type: 'select',
        options: [{ value: '', label: 'Blank event' }].concat(templates.map((t) => ({ value: String(t.id), label: t.name }))),
        hint: 'Pick a saved template to copy its parts into this event.',
        onChange: (v, set) => { form = topForm(); fillFrom(v, set); },
      });
      if (templateId) {
        d.template_id = String(templateId);
        setTimeout(() => {
          const f = topForm();
          const sel = f && f.querySelector('[name="template_id"]');
          if (sel) sel.dispatchEvent(new Event('change', { bubbles: true }));
        }, 0);
      }
    }
    // Changing Starts moves Ends with it, keeping the length (a template's length too).
    const asDate = (v) => { const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(v || ''); return m ? new Date(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0)) : null; };
    let lastStart = d.event_date;
    const keepLength = (v, set) => {
      const f = [...document.querySelectorAll('.sw-overlay .sw-form')].pop();
      const endBox = f && f.querySelector('[name="event_end_date"]');
      const was = asDate(lastStart), now = asDate(v), end = endBox && asDate(endBox.value);
      lastStart = v;
      if (!was || !now || !end || end <= was) return;
      const moved = new Date(now.getTime() + (end - was));
      set('event_end_date', SW.toInput(moved, endBox.type === 'date'));
    };
    fields.push(
      { name: 'title', label: 'Title', required: true, maxLength: 200, placeholder: 'e.g. Opening Night' },
      { name: 'all_day', label: 'All-day event', type: 'checkbox' },
      { name: 'event_date', label: 'Starts', type: 'datetime', allDayToggle: 'all_day', required: true, half: true, defaultTime: '09:00', onChange: keepLength },
      { name: 'event_end_date', label: 'Ends', type: 'datetime', allDayToggle: 'all_day', required: true, half: true, defaultTime: '12:00' },
      { name: 'location', label: 'Location', maxLength: 200, placeholder: 'Venue / room' },
      { name: 'times', label: 'More times', type: 'times', defaultStart: d.event_end_date || d.event_date,
        hint: 'Optional. Starts / Ends above is the event’s first time. Add more labeled times here, like Bump-in, Show 1, Show 2. Each shows up as “Event - Label”.' },
    );
    if (edit && d.is_recurring) {
      fields.push({
        name: 'scope', label: 'Apply changes to', type: 'select', options: [
          { value: 'this', label: 'This event only' },
          { value: 'future', label: 'This and following events' },
          { value: 'all', label: `All events in the series${d.series_count ? ` (${d.series_count})` : ''}` },
        ],
      });
    }
    if (!edit && canRecur) {
      fields.push(
        { name: 'rec_pattern', label: 'Repeat', type: 'select', options: REC_OPTIONS },
        { name: 'rec_interval', label: 'Every', type: 'number', min: 1, max: 52, half: true, value: 1, show: (v) => v.rec_pattern },
        { name: 'rec_end', label: 'Ends', type: 'select', half: true, show: (v) => v.rec_pattern, options: [
          { value: 'count', label: 'After a number of events' }, { value: 'date', label: 'On a date' }] },
        { name: 'rec_count', label: 'Number of events', type: 'number', min: 2, max: 400, value: 10, show: (v) => v.rec_pattern && v.rec_end === 'count' },
        { name: 'rec_until', label: 'Repeat until', type: 'date', show: (v) => v.rec_pattern && v.rec_end === 'date' },
        { name: 'rec_skip', label: 'Skip these dates', type: 'textarea', rows: 2, show: (v) => v.rec_pattern,
          placeholder: '12/04/2027 - 25/04/2027',
          hint: 'Optional, e.g. school holidays. One per line: a date, or a range like 12/04/2027 - 25/04/2027.' },
      );
    }
    // Last, so on a laptop screen Repeat and the button aren't pushed below a tall editor.
    fields.push({ name: 'description', label: 'Description', type: 'markdown', rows: edit ? 7 : 4 });
    return SW.form({
      title: edit ? 'Edit event' : 'New event', wide: true, values: d, fields,
      submitText: edit ? 'Save changes' : 'Create event',
      onSubmit: async (v) => {
        if (v.event_end_date && v.event_date && v.event_end_date <= v.event_date && !v.all_day) {
          throw new Error('The end must be after the start');
        }
        const payload = {
          title: v.title, all_day: v.all_day, event_date: v.event_date,
          event_end_date: v.event_end_date, location: v.location, description: v.description,
          times: v.times || [],
        };
        if (v.template_id) payload.template_id = Number(v.template_id);
        if (edit) {
          payload.scope = v.scope || 'this';
          return SW.moveEvent((extra) => SW.api('PUT', `/events/${event.id}/edit`, { ...payload, ...extra }));
        }
        if (v.rec_pattern) {
          payload.recurrence = { pattern: v.rec_pattern, interval: v.rec_interval || 1 };
          if (v.rec_skip && v.rec_skip.trim()) payload.recurrence.skip = v.rec_skip;
          if (v.rec_end === 'date') {
            if (!v.rec_until) throw new Error('Choose a date to repeat until');
            payload.recurrence.end_date = v.rec_until;
          } else payload.recurrence.count = v.rec_count || 10;
        }
        const r = await SW.api('POST', '/events/add', payload);
        if (r && r.skipped && r.skipped.length) {
          const list = r.skipped.map((x) => `• ${x.name}${x.role ? ' (' + x.role + ')' : ''}: ${x.reason}`).join('\n');
          await SW.confirm(`Some of the template's people were not added, and their places are left open:\n\n${list}`,
            { title: 'People left off', okText: 'OK', cancelText: 'Close' });
        }
        return r;
      },
    });
  };

  const ROLE_SUGGESTIONS = ['Sound', 'Lighting', 'Stage Manager', 'Video', 'Backstage', 'FOH', 'Crew Member', 'Rigger', 'Runner'];
  const STATUS = [
    { value: 'pending', label: 'Pending (waiting for them to accept)' },
    { value: 'accepted', label: 'Accepted' }, { value: 'confirmed', label: 'Confirmed' },
    { value: 'rejected', label: 'Declined' },
  ];

  /**
   * Run `send(extra)` for a shift save; on a 409 clash ask "save anyway?", on a 409 skill block
   * (person not signed off) ask an admin for an override reason, then resend. `extra` collects
   * { force, skill_override_reason } across the retries.
   */
  SW.shiftChecks = async function (send) {
    const extra = { force: false };
    for (let i = 0; i < 3; i++) {
      try { return await send(extra); } catch (err) {
        const p = err && err.payload;
        if (err.status === 409 && p && p.conflicts && !extra.force) {
          const list = p.conflicts.map((c) => '• ' + c.title).join('\n');
          const ok = await SW.confirm(`${err.message}:\n\n${list}\n\nSave anyway?`,
            { title: 'Scheduling clash', okText: 'Save anyway', danger: true });
          if (!ok) throw SW.CANCEL;
          extra.force = true; continue;
        }
        if (err.status === 409 && p && p.skill_block && !extra.skill_override_reason) {
          if (!p.can_override) throw err;
          const reason = await SW.skillOverrideReason(err.message);
          if (!reason) throw SW.CANCEL;
          extra.skill_override_reason = reason; continue;
        }
        throw err;
      }
    }
    return send(extra);
  };

  /** Ask an admin why they are assigning someone who isn't signed off. Resolves with the reason or null. */
  SW.skillOverrideReason = async function (message) {
    let reason = null;
    await SW.form({
      title: 'Not signed off', submitText: 'Assign anyway',
      fields: [
        { type: 'info', text: message },
        { name: 'reason', label: 'Reason for overriding (kept on record)', type: 'textarea', rows: 2, required: true },
      ],
      onSubmit: (v) => { reason = String(v.reason || '').trim(); if (!reason) throw new Error('Give a reason'); },
    });
    return reason;
  };

  /**
   * Add a person's shift to an event, or edit an existing one.
   * add:  { event:{id,start,end}, users:[{id,name}], user_id? }
   * edit: { shift:{assignment_id,username,role,start,end,status,notes}, event:{id,start,end} }
   */
  SW.shiftForm = function ({ event, users, shift, user_id }) {
    const edit = !!shift;
    const fields = [];
    if (edit) fields.push({ type: 'info', text: `Shift for ${shift.name || shift.username}` });
    else fields.push({
      name: 'user_id', label: 'Person', type: 'select', required: true,
      options: [{ value: '', label: 'Choose a person…' }].concat(users.map((u) => ({ value: u.id, label: u.name }))),
    });
    fields.push(
      { name: 'role', label: 'Role', suggestions: ROLE_SUGGESTIONS, placeholder: 'e.g. Sound', maxLength: 100 },
      { name: 'start', label: 'Shift starts', type: 'datetime', required: true, half: true },
      { name: 'end', label: 'Shift ends', type: 'datetime', required: true, half: true },
      { name: 'status', label: 'Status', type: 'select', options: edit ? STATUS : STATUS.slice(0, 3) },
      { name: 'notes', label: 'Notes for this shift', type: 'textarea', rows: 2 },
    );
    const values = edit
      ? { role: shift.role, start: SW.toInput(shift.start), end: SW.toInput(shift.end), status: shift.status, notes: shift.notes }
      : { role: '', start: SW.toInput(event.start), end: SW.toInput(event.end), status: 'pending', user_id: user_id || '' };

    const send = async (v, extra) => {
      const body = Object.assign({ role: v.role, start: v.start, end: v.end, status: v.status, notes: v.notes }, extra);
      if (!edit) body.user_id = Number(v.user_id);
      return edit
        ? SW.api('PUT', `/events/shift-assignments/${shift.assignment_id}`, body)
        : SW.api('POST', `/events/${event.id}/team/add`, body);
    };
    return SW.form({
      title: edit ? 'Edit shift' : 'Add person to event', values, fields,
      submitText: edit ? 'Save shift' : 'Add shift',
      onSubmit: async (v) => {
        if (v.end <= v.start) throw new Error('The shift must end after it starts');
        return SW.shiftChecks((extra) => send(v, extra));
      },
    });
  };

  /** Window with everyone listed: tick people, set one shift, add it to all of them. */
  SW.bulkShiftForm = function ({ event, users, paste }) {
    return new Promise((resolve) => {
      let result = null;
      const d = openDialog({ title: paste ? 'Add people from a list' : 'Bulk add shifts', wide: true, onClose: () => resolve(result) });
      const uid = 'b' + Math.random().toString(36).slice(2, 7);
      const form = el('form', 'sw-form');

      const picker = el('div', 'sw-field');
      picker.innerHTML =
        `<label for="${uid}-q">People <span class="req">*</span></label>
         <div class="sw-bulk-tools">
           <input type="search" id="${uid}-q" placeholder="Search people…" autocomplete="off">
           <button type="button" class="btn btn-sm btn-ghost" data-bulk="all">Select all</button>
           <button type="button" class="btn btn-sm btn-ghost" data-bulk="crew">Crew only</button>
           <button type="button" class="btn btn-sm btn-ghost" data-bulk="none">Clear</button>
           <button type="button" class="btn btn-sm btn-ghost" data-bulk="paste" aria-expanded="false"><i class="fas fa-paste"></i> Paste names</button>
         </div>
         <div class="sw-paste" hidden>
           <label for="${uid}-paste">Paste names, one per line or separated by commas</label>
           <textarea id="${uid}-paste" rows="4" placeholder="e.g. Sam Jones, Priya, alex.k"></textarea>
           <div class="sw-paste-go"><button type="button" class="btn btn-sm btn-secondary" data-bulk="match"><i class="fas fa-user-check"></i> Find these people</button>
             <span class="sw-hint">Names or usernames. Capitals and extra spaces don't matter.</span></div>
           <div class="sw-paste-results" aria-live="polite"></div>
         </div>
         <div class="sw-bulk-list" role="group" aria-label="People"></div>
         <div class="sw-hint sw-bulk-count"></div>`;
      const list = picker.querySelector('.sw-bulk-list');
      const count = picker.querySelector('.sw-bulk-count');
      const search = picker.querySelector('input[type=search]');

      users.forEach((u) => {
        const row = el('label', 'sw-bulk-row');
        row.dataset.name = String(u.name).toLowerCase();
        row.dataset.role = u.role || '';
        const cb = el('input'); cb.type = 'checkbox'; cb.value = u.id;
        const nm = el('span', 'sw-bulk-name'); nm.textContent = u.name;
        row.append(cb, nm);
        if (u.role === 'staff') row.appendChild(el('span', 'sw-chip plain', 'Staff'));
        if (u.on_event) row.appendChild(el('span', 'sw-chip ok', 'On event'));
        list.appendChild(row);
      });
      if (!users.length) list.appendChild(el('div', 'sw-empty', 'There is nobody to add.'));

      const boxes = () => [...list.querySelectorAll('input[type=checkbox]')];
      const visibleRows = () => [...list.querySelectorAll('.sw-bulk-row')].filter((r) => !r.hidden);
      const chosen = () => boxes().filter((b) => b.checked).map((b) => Number(b.value));
      const refreshCount = () => {
        const n = chosen().length;
        count.textContent = `${n} selected`;
        submit.disabled = n === 0;
        submit.textContent = n ? `Add shift for ${n} ${n === 1 ? 'person' : 'people'}` : 'Add shifts';
      };
      search.addEventListener('input', () => {
        const q = search.value.trim().toLowerCase();
        list.querySelectorAll('.sw-bulk-row').forEach((r) => { r.hidden = !!q && !r.dataset.name.includes(q); });
      });
      // ---- paste a list of names: match them on the server, then tick the people found
      const pastePanel = picker.querySelector('.sw-paste');
      const pasteBox = pastePanel.querySelector('textarea');
      const pasteOut = pastePanel.querySelector('.sw-paste-results');
      const pasteBtn = picker.querySelector('[data-bulk="paste"]');
      const boxFor = (id) => list.querySelector(`input[type=checkbox][value="${id}"]`);
      const tick = (id, on) => { const c = boxFor(id); if (c) c.checked = on; };
      const showPaste = (on) => {
        pastePanel.hidden = !on; pasteBtn.setAttribute('aria-expanded', String(on));
        if (on) setTimeout(() => pasteBox.focus(), 30);
      };
      const who = (u) => SW.esc(u.name) + (u.name.toLowerCase() !== u.username.toLowerCase() ? ` <span class="sw-muted">(${SW.esc(u.username)})</span>` : '')
        + (u.on_event ? ' <span class="sw-chip ok">On event</span>' : '');
      const matchNames = async (btn) => {
        if (!pasteBox.value.trim()) { pasteBox.focus(); return; }
        btn.disabled = true;
        try {
          const r = await SW.api('POST', `/events/${event.id}/team/match-names`, { text: pasteBox.value });
          const by = (st) => r.entries.filter((x) => x.status === st);
          const matched = by('matched'), unsure = by('ambiguous'), missing = by('not_found');
          search.value = ''; list.querySelectorAll('.sw-bulk-row').forEach((row) => { row.hidden = false; });
          matched.forEach((x) => tick(x.users[0].id, true));
          let html = '';
          if (matched.length) html += `<div class="sw-paste-group ok"><strong><i class="fas fa-check"></i> Found (${matched.length})</strong><ul>${
            matched.map((x) => `<li>${who(x.users[0])}${norm(x.input) !== norm(x.users[0].name) ? ` <span class="sw-muted">from “${SW.esc(x.input)}”</span>` : ''}</li>`).join('')}</ul></div>`;
          if (unsure.length) html += `<div class="sw-paste-group warn"><strong><i class="fas fa-circle-question"></i> Pick who you meant (${unsure.length})</strong><ul>${
            unsure.map((x, i) => `<li><label for="${uid}-amb${i}">“${SW.esc(x.input)}”</label>
              <select id="${uid}-amb${i}" data-amb="${i}"><option value="">Skip</option>${
                x.users.map((u) => `<option value="${u.id}">${SW.esc(u.name)}${u.name.toLowerCase() !== u.username.toLowerCase() ? ` (${SW.esc(u.username)})` : ''}${u.on_event ? ' · on event' : ''}</option>`).join('')}</select></li>`).join('')}</ul></div>`;
          if (missing.length) html += `<div class="sw-paste-group bad"><strong><i class="fas fa-user-slash"></i> Not found (${missing.length})</strong><ul>${
            missing.map((x) => `<li>“${SW.esc(x.input)}”</li>`).join('')}</ul>
            <div class="sw-hint">Check the spelling, or they may not have an account yet. Cast members are added from the Cast page.</div></div>`;
          pasteOut.innerHTML = html;
          pasteOut.querySelectorAll('[data-amb]').forEach((sel) => {
            const x = unsure[Number(sel.dataset.amb)];
            let was = '';
            if (x.users.length === 1) { sel.value = String(x.users[0].id); }   // only part of one name fit: suggest it
            const apply = () => { if (was) tick(was, false); if (sel.value) tick(sel.value, true); was = sel.value; refreshCount(); };
            sel.addEventListener('change', apply);
            apply();
          });
          refreshCount();
        } catch (ex) {
          pasteOut.innerHTML = `<div class="sw-error">${SW.esc(ex.message || 'Could not match those names')}</div>`;
        } finally { btn.disabled = false; }
      };
      const norm = (t) => String(t || '').trim().replace(/\s+/g, ' ').toLowerCase();
      if (paste) showPaste(true);

      picker.addEventListener('click', (e) => {
        const b = e.target.closest('[data-bulk]');
        if (!b) return;
        if (b.dataset.bulk === 'paste') { showPaste(pastePanel.hidden); return; }
        if (b.dataset.bulk === 'match') { matchNames(b); return; }
        if (b.dataset.bulk === 'none') boxes().forEach((c) => { c.checked = false; });
        else visibleRows().forEach((r) => {
          if (b.dataset.bulk === 'all' || r.dataset.role === 'crew') r.querySelector('input').checked = true;
        });
        refreshCount();
      });
      list.addEventListener('change', refreshCount);

      const fields = el('div');
      fields.innerHTML =
        `<div class="sw-field"><label for="${uid}-role">Role</label>
           <input id="${uid}-role" name="role" list="${uid}-dl" maxlength="100" placeholder="e.g. Sound">
           <datalist id="${uid}-dl">${ROLE_SUGGESTIONS.map((r) => `<option value="${SW.esc(r)}">`).join('')}</datalist></div>
         <div class="sw-row">
           <div class="sw-field half"><label for="${uid}-start">Shift starts <span class="req">*</span></label>
             <input id="${uid}-start" name="start" type="datetime-local" required value="${SW.esc(SW.toInput(event.start))}"></div>
           <div class="sw-field half"><label for="${uid}-end">Shift ends <span class="req">*</span></label>
             <input id="${uid}-end" name="end" type="datetime-local" required value="${SW.esc(SW.toInput(event.end))}"></div>
         </div>
         <div class="sw-field"><label for="${uid}-status">Status</label>
           <select id="${uid}-status" name="status">${STATUS.slice(0, 3).map((o) =>
             `<option value="${o.value}">${SW.esc(o.label)}</option>`).join('')}</select></div>
         <div class="sw-field"><label for="${uid}-notes">Notes for this shift</label>
           <textarea id="${uid}-notes" name="notes" rows="2"></textarea></div>`;

      const err = el('div', 'sw-error'); err.hidden = true; err.setAttribute('role', 'alert');
      const foot = el('div', 'sw-actions');
      const cancel = el('button', 'btn btn-secondary', 'Cancel'); cancel.type = 'button';
      cancel.onclick = () => d.close();
      const submit = el('button', 'btn btn-primary', 'Add shifts'); submit.type = 'submit';
      foot.append(cancel, submit);
      form.append(picker, fields, err, foot);
      d.body.appendChild(form);
      refreshCount();
      if (!paste) setTimeout(() => search.focus(), 30);

      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        if (!form.reportValidity()) return;
        const val = (n) => form.querySelector(`[name=${n}]`).value;
        const ids = chosen();
        if (!ids.length) { err.textContent = 'Choose at least one person'; err.hidden = false; return; }
        if (val('end') <= val('start')) { err.textContent = 'The shift must end after it starts'; err.hidden = false; return; }
        err.hidden = true; submit.disabled = true;
        const label = submit.textContent;
        submit.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Adding…';
        const send = (who, force, reason) => SW.api('POST', `/events/${event.id}/team/bulk-add`, {
          user_ids: who, role: val('role'), start: val('start'), end: val('end'),
          status: val('status'), notes: val('notes'), force, skill_override_reason: reason || '',
        });
        try {
          const first = await send(ids, false);
          let added = first.added;
          let skipped = first.skipped || [];
          const clashes = skipped.filter((s) => s.clash);
          if (clashes.length) {
            const names = clashes.map((c) => '• ' + c.name).join('\n');
            const ok = await SW.confirm(
              `${clashes.length} ${clashes.length === 1 ? 'person has' : 'people have'} a clash and ${clashes.length === 1 ? 'was' : 'were'} not added:\n\n${names}\n\nAdd ${clashes.length === 1 ? 'them' : 'them'} anyway?`,
              { title: 'Scheduling clash', okText: 'Add anyway', danger: true });
            if (ok) {
              const again = await send(clashes.map((c) => c.user_id), true);
              added += again.added;
              skipped = skipped.filter((s) => !s.clash).concat(again.skipped || []);
            }
          }
          const untrained = skipped.filter((s) => s.skill);
          if (untrained.length) {
            const names = untrained.map((s) => `• ${s.name}: ${s.reason}`).join('\n');
            const reason = await SW.skillOverrideReason(
              `${untrained.length} ${untrained.length === 1 ? 'person isn’t' : 'people aren’t'} signed off for this shift and ${untrained.length === 1 ? 'was' : 'were'} not added:\n${names}`);
            if (reason) {
              const again = await send(untrained.map((s) => s.user_id), true, reason);
              added += again.added;
              skipped = skipped.filter((s) => !s.skill).concat(again.skipped || []);
            }
          }
          result = { added, skipped };
          d.close();
        } catch (ex) {
          err.textContent = ex.message || 'Something went wrong'; err.hidden = false;
          submit.disabled = false; submit.textContent = label;
        }
      });
    });
  };

  const TIME_LABELS = ['Bump-in', 'Rehearsal', 'Doors', 'Show', 'Show 1', 'Show 2', 'Matinee', 'Bump-out'];

  SW.scheduleForm = function ({ eventId, item, defaultTime }) {
    const edit = !!item;
    return SW.form({
      title: edit ? 'Edit schedule item' : 'Add schedule item',
      values: edit ? { title: item.title, scheduled_time: SW.toInput(item.time), description: item.description }
        : { scheduled_time: SW.toInput(defaultTime) },
      fields: [
        { name: 'title', label: 'What happens', required: true, maxLength: 100, placeholder: 'e.g. Bump in' },
        { name: 'scheduled_time', label: 'Time', type: 'datetime', required: true },
        { name: 'description', label: 'Details', type: 'markdown', rows: 4 },
      ],
      submitText: edit ? 'Save' : 'Add item',
      onSubmit: (v) => edit ? SW.api('PUT', `/events/schedule/${item.id}/edit`, v)
        : SW.api('POST', `/events/${eventId}/schedule/add`, v),
    });
  };

  const ACT_TYPES = ['Band', 'Act', 'Headliner', 'Support', 'Changeover', 'Interval', 'Speech', 'Other'];
  /** Add / edit one act (or, with parent_id, a song) in an event's running order. */
  SW.runForm = function ({ eventId, item, parent_id }) {
    const edit = !!item, song = !!(parent_id || (item && item.parent_id));
    return SW.form({
      title: (edit ? 'Edit ' : 'Add ') + (song ? 'song' : 'act'),
      values: item || {},
      fields: [
        { name: 'title', label: song ? 'Song' : 'Act or segment', required: true, maxLength: 200 },
        { name: 'duration', label: 'Length', half: true, placeholder: song ? 'e.g. 3:45' : 'e.g. 40 min', maxLength: 50 },
        ...(song ? [] : [{ name: 'kind', label: 'Type', half: true, suggestions: ACT_TYPES, maxLength: 50 }]),
        ...(song ? [] : [{ name: 'performers', label: 'Performers', type: 'textarea', rows: 2, half: true,
                           placeholder: 'Who is in it, one per line' },
                         { name: 'equipment', label: 'Equipment needed', type: 'textarea', rows: 2, half: true,
                           placeholder: 'e.g. 2 vocal mics, backing track' }]),
        { name: 'description', label: 'Description', type: 'markdown', rows: 4 },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ],
      submitText: edit ? 'Save' : 'Add',
      onSubmit: (v) => edit ? SW.api('PUT', `/events/crew-run/${item.id}/edit`, v)
        : SW.api('POST', `/events/${eventId}/crew-run/add`, parent_id ? { ...v, parent_id } : v),
    });
  };

  SW.noteForm = function ({ eventId, note }) {
    const edit = !!note;
    return SW.form({
      title: edit ? 'Edit note' : 'Add note', values: note ? { content: note.content } : {},
      fields: [{ name: 'content', label: '', type: 'markdown', required: true, rows: 8 }],
      submitText: edit ? 'Save note' : 'Post note',
      onSubmit: (v) => edit ? SW.api('PUT', `/events/notes/${note.id}/edit`, v)
        : SW.api('POST', `/events/${eventId}/notes/add`, v),
    });
  };

  /**
   * Add or edit a task.
   * Event / shift task:  { eventId, users:[{id,name}], shifts:[{id,label,user_id}], task?, shift_id?, user_id? }
   *   users = people on the event; blank person = "anyone on the event".
   * Assigned task (no event):  { users:[{id,name}], task? }  - a person is required.
   * Resolves with the API response or null.
   */
  SW.taskForm = function ({ eventId, users, shifts, task, shift_id, user_id }) {
    const edit = !!task;
    const forEvent = !!eventId || (edit && !!task.event_id);
    const people = (users || []).map((u) => ({ value: u.id, label: u.name }));
    const fields = [
      { name: 'title', label: 'Task', required: true, maxLength: 200, placeholder: 'e.g. Tape out the stage' },
      { name: 'description', label: 'Details', type: 'textarea', rows: 3 },
      {
        name: 'assigned_user_id', label: forEvent ? 'Assigned to' : 'Person', type: 'select', required: !forEvent,
        options: [{ value: '', label: forEvent ? 'Anyone on the event' : 'Choose a person…' }].concat(people),
        hint: forEvent ? 'Only people on the event can be given a task.' : '',
      },
    ];
    if (forEvent) {
      fields.push({
        name: 'shift_id', label: 'Attach to a shift', type: 'select',
        options: [{ value: '', label: 'The whole event' }].concat((shifts || []).map((x) => ({ value: x.id, label: x.label }))),
      });
    }
    fields.push(
      { name: 'priority', label: 'Priority', type: 'select', half: true,
        options: [{ value: 'low', label: 'Low' }, { value: 'medium', label: 'Medium' }, { value: 'high', label: 'High' }] },
      { name: 'due_date', label: 'Due', type: 'date', half: true },
    );
    const values = edit
      ? { title: task.title, description: task.description, assigned_user_id: task.assignee_id || '',
          shift_id: task.shift_id || '', priority: task.priority, due_date: task.due }
      : { priority: 'medium', shift_id: shift_id || '', assigned_user_id: user_id || '' };

    return SW.form({
      title: edit ? 'Edit task' : (forEvent ? 'Add task' : 'Assign a task'), values, fields,
      submitText: edit ? 'Save task' : (forEvent ? 'Add task' : 'Assign task'),
      onSubmit: (v) => {
        const body = {
          title: v.title, description: v.description, priority: v.priority, due_date: v.due_date || null,
          assigned_user_id: v.assigned_user_id ? Number(v.assigned_user_id) : null,
        };
        if (forEvent) body.shift_id = v.shift_id ? Number(v.shift_id) : null;
        if (edit) return SW.api('PUT', `/event-tasks/${task.id}`, body);
        return forEvent ? SW.api('POST', `/events/${eventId}/tasks/add`, body)
          : SW.api('POST', '/tasks/assign', body);
      },
    });
  };

  /** Ask which part of a series an action applies to.  Resolves 'this'|'future'|'all'|null. */
  SW.seriesScope = function (verb, count) {
    return SW.choice(`This event repeats (${count} in the series). ${verb} which events?`, [
      { value: 'this', label: 'Only this event' },
      { value: 'future', label: 'This and following events', danger: verb === 'Delete' },
      { value: 'all', label: 'All events in the series', danger: verb === 'Delete' },
    ], { title: `${verb} recurring event` });
  };

  /** Accept / decline a shift (the person it belongs to, or an admin).
   *  Declining asks for an optional reason, which is included in the email to the admins. */
  SW.respondShift = async function (assignmentId, status) {
    const send = async (extra) => {
      await SW.api('POST', `/shifts/assignment/${assignmentId}/respond`, Object.assign({ status }, extra));
      SW.toast(status === 'rejected' ? 'Shift declined' : 'Shift accepted');
      SW.reloadSoon();
    };
    if (status !== 'rejected') { try { await send({}); } catch (e) { SW.toast(e.message, 'error'); } return; }
    await SW.form({
      title: "Can't make this shift?",
      fields: [{ type: 'info', text: 'The admins will be emailed so they can find cover.' },
        { name: 'reason', label: 'Reason (optional)', type: 'textarea', rows: 2, maxLength: 500, placeholder: 'e.g. exam that day' }],
      submitText: 'Decline shift', danger: true,
      onSubmit: (v) => send({ reason: v.reason }),
    });
  };

  /** Run an async action with an error toast. */
  SW.run = async function (fn, okMsg) {
    try { const r = await fn(); if (okMsg) SW.toast(okMsg); return r; } catch (e) {
      if (e !== SW.CANCEL) SW.toast(e.message || 'Something went wrong', 'error');
      return null;
    }
  };
})();
