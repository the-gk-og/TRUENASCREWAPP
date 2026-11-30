/* Availability polls: Yes / Maybe / No buttons (dashboard and /polls/<id>). Each tap saves at once;
   a note saves when you leave the box. Tapping the chosen answer again clears it. */
(function () {
  'use strict';
  if (window.__pollsBound) return;
  window.__pollsBound = true;

  function save(list, slot, payload) {
    return window.SW.api('POST', `/api/polls/${list.dataset.pollAnswer}/answer`,
      { answers: [Object.assign({ slot_id: Number(slot.dataset.slot) }, payload)] })
      .then((r) => {
        document.querySelectorAll(`[data-poll-progress="${list.dataset.pollAnswer}"]`).forEach((el) => {
          el.textContent = `${r.answered} of ${r.slots} answered`;
        });
        return r;
      });
  }

  function current(slot) {
    const on = slot.querySelector('.pl-choice[aria-pressed="true"]');
    return on ? on.dataset.answer : '';
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('.pl-choice');
    if (btn) {
      const list = btn.closest('[data-poll-answer]');
      const slot = btn.closest('[data-slot]');
      if (!list || list.dataset.open !== '1') return;
      const was = current(slot);
      const answer = was === btn.dataset.answer ? '' : btn.dataset.answer;
      const note = slot.querySelector('.pl-note');
      slot.querySelectorAll('.pl-choice').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.answer === answer)));
      save(list, slot, answer ? { answer, note: note ? note.value : '' } : { answer: '' })
        .then(() => window.SW.toast(answer ? `Saved: ${btn.textContent.trim()}` : 'Answer cleared'))
        .catch((err) => {
          slot.querySelectorAll('.pl-choice').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.answer === was)));
          window.SW.toast(err.message || 'Could not save', 'error');
        });
      return;
    }
    const toggle = e.target.closest('[data-note-toggle]');
    if (toggle) {
      const note = toggle.closest('[data-slot]').querySelector('.pl-note');
      toggle.hidden = true;
      note.hidden = false;
      note.focus();
    }
  });

  document.addEventListener('change', (e) => {
    const note = e.target.closest('.pl-note');
    if (!note) return;
    const list = note.closest('[data-poll-answer]');
    const slot = note.closest('[data-slot]');
    if (!list || list.dataset.open !== '1') return;
    const answer = current(slot);
    if (!answer) {
      window.SW.toast('Now pick Yes, Maybe or No: the note is saved with it');
      return;
    }
    save(list, slot, { answer, note: note.value })
      .then(() => window.SW.toast('Note saved'))
      .catch((err) => window.SW.toast(err.message || 'Could not save', 'error'));
  });
})();
