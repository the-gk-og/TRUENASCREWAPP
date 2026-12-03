# Accessibility and visual QC: what was fixed

Source report: `qc/a11y-visual.md` on `claude/pensive-cannon-0a99ca`.
Skipped on purpose (owned by the show caller session): #1, #2, #4, #14, the show caller's own toasts in #8, and the show caller parts of #12 and #17.

## Fixed

- **#3 Dialogs (`SW.dialog`, `sw-ui.js`):** `aria-labelledby` points at the `<h2>`. Everything else on the page is `inert` while a dialog is open (toasts and live regions stay usable). Tab and Shift+Tab wrap inside the dialog. Focus goes to the first field if the caller doesn't place it, and returns to the opener on close. Esc closes the top dialog, unless something inside has already handled that Esc.
- **#5 Muted text:** `--text-muted` is now `#5f6773`, which gives 5.7:1 on white, 5.5:1 on the sidebar and 4.9:1 on `#eceef1` chips. In dark mode it is `#9aa3b1` (4.4:1 or better on every dark surface). `--warning` is now `#9a5d00` (5.3:1), which fixes `.pl-badge.todo`.
- **#6 Dark primary:** a new `--on-primary` token. In dark mode `--primary` is `#7aa2ff`: 6.0:1 as text on cards, and 7.4:1 under dark text on fills. The colour-vision modes keep white text. All `background: var(--primary); color: #fff` pairs now use `var(--on-primary)`, FullCalendar included. The `/admin` tab dot is `#c54646` in dark mode. Dark `.btn-success` is `#23805a` (4.9:1, was 4.0).
- **#7 Tabs:** `SW.tabs(list, panelFor)` adds `role=tab`/`tabpanel`, `aria-controls`/`aria-labelledby`, a roving tabindex and Left/Right/Home/End. It is used on the event page and on `/admin` (whose tabs now set `aria-selected`). Event tab counts carry hidden words ("Team 3 people", "Tasks 2/5 done"). `/events` and `/crew/my-schedule` Upcoming/Past use `aria-pressed`.
- **#8 Toasts:** `base.html` has empty polite and assertive live regions, and `SW.announce()` writes to them. Errors are announced with `role=alert`. Undo toasts last 15 s, pause while hovered or focused, and **Ctrl/Cmd+Z** runs the newest Undo when focus isn't in a field. The announcement says so.
- **#9 Icon buttons:** the running order's Start/Move/Edit/Duplicate/Delete buttons are named with the act ("Delete The Openers"). Icons are `aria-hidden`. Targets are 44px on `(pointer: coarse)`.
- **#10 Overflow:** `/admin` cards use `minmax(min(340px,100%),1fr)`. `/polls/new` fields get `min-width:0` and a one-column slot below 480px. `code` wraps (`/admin/stations`). There is no page overflow on 27 pages at 320/375/768/1366.
- **#11 Print:** a global `@media print` rule hides the sidebar, top bar, tab bars, action bars, toasts and `.no-print`, and forces black on white in dark mode.
- **#12 Headings:** card headings below the page H1 are now H2 on the event page (including the input-list partial), `/admin`, `/admin/stations`, `/dashboard`, `/settings`, `/settings/scan-badge` and `/stageplans`. `.sw-card-head :is(h2,h3)` keeps the look.
- **#13 Labels:** `/settings` password labels use `for=`, and the strength and match text are `aria-describedby`. `/cast` `#eventFilter` has `aria-label="Filter by production"`.
- **#15 Skip link:** "Skip to content" is the first Tab stop on every signed-in page. It moves focus to `<main>` without changing `#hash`, so the event and admin tabs stay put.
- **#16 Theme:** the theme follows `prefers-color-scheme`, and follows it live, until someone picks one in the menu.
- **#17:** page titles use ` - ShowWise` (outside the gear pages, see below). The input focus ring is a solid 2px `--border-focus`. On phones, event tab labels wrap instead of clipping ("Running order 3" at 375).

## How it was checked

- Dev server on port 5116 with a throwaway DB.
- An injected audit on 27 pages, run in same-origin iframes at 320, 375, 768 and 1366 px, in light and dark. It checked WCAG contrast on every visible text node, page overflow and unnamed controls. **Result: zero failures.**
- Keyboard checks: the dialog trap, Esc with focus return, `inert`; event and admin tabs with arrows, Home/End and Tab into the panel; the skip link; Ctrl+Z Undo; live-region text.
- `TZ=UTC pytest -q`: 597 passed, 9 skipped.
- Not done: a real screen reader, a real print preview (the print rules were checked to parse, not printed), and 200% zoom.
- Gotcha: the app's service worker serves cached CSS across dev restarts. Unregister it and clear caches before visual checks.

## Edits outside my files (single lines, for the merge)

- `static/js/running-order.js` (show session): only the two button templates in `buttons()`, which got `aria-label` and `aria-hidden`.
- `--on-primary` swaps (`#fff` → `var(--on-primary)` on primary fills) in `crew/dashboard.html`, `crew/todos.html`, `crew/stageplans.html`, `crew/calendar_mobile.html`, `help/_style.html`, `forced_2fa_setup.html`, `static/css/station.css` and `static/css/roster.css`. Without them, dark mode would have shown white on light blue.
- Headings in `crew/dashboard.html`, `crew/settings.html`, `crew/scan_badge.html` and `crew/stageplans.html`. Labels in `crew/settings.html` and `cast/cast.html`. Overflow CSS in `crew/poll_new.html`. `aria-pressed` in `crew/events_list.html` and `crew/my_schedule.html`.

## Left for other sessions

- **Gear:** the page titles of the equipment, consumables, labels, checkout, picklist, case and fault pages still mix ` — ShowWise` (left alone to avoid gear conflicts). `/consumables/labels` has no `<h1>`/`<main>`. `/hired-equipment` jumps from H2 to H4 ("CSV Format:").
- **Phone or calendar:** the FullCalendar prev/next buttons are named only by `title`.
- **Show caller:** #1, #2, #4, #14, the toggle labels in #17, and the call-preset descriptions in #13.
- **Not a11y (from the report):** "Import spreadsheet" with a `#` column takes the number as the act title (planning/import).
- `templates/crew/_poll_style.html` `.pl-badge.todo` is fixed by the `--warning` token, so no file change was needed.
