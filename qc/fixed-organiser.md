# Fixed: organiser QC findings (qc/organiser.md) + security #6

Branch `claude/brave-brahmagupta-b5f2ec`, from main `a737103`. Tests: `tests/test_organiser_fixes.py` (new),
plus new cases in `test_event_io.py`, `test_polls.py`, `test_qol.py`. Full suite: `TZ=UTC ../../../.venv/bin/python -m pytest -q`.
Browser-checked at 1366×768 and 1920×1080 on a throwaway DB.

## Blockers

**#1 Moving an event.** Edit (`PUT /events/<id>/edit`) and calendar drag (`PUT /events/<id>/move`) now move the
labelled times, schedule items, shifts, task due dates and pick-list holds by the same amount
(`services/event_times.move_parts`). Running-order start is a time of day, so it follows on its own.
- If anyone is on a shift, the server answers 409 `move_choice` and the page asks: **Move everything** /
  **Just the event** (`SW.moveEvent` in `sw-ui.js`, used by the edit form and the calendar).
- Edit form: labelled times sent back unchanged move with the event; a time changed in the same save keeps what was typed.
- Series edits (this/future/all) move each member's parts too.
- Crew on moved shifts get "Call time changed" (Web Push under "New shifts", plus email); their
  shift-reminder flag is reset. Anyone the move gives a clash is listed after saving.
- A resize (same start) never asks or moves anything.

**#2 Merged date cells.** Excel merged ranges (read from the sheet XML, as read-only workbooks don't load
them) and Word `w:vMerge` now fill every row they cover. Word `w:gridSpan` pads the row so later cells
stay in their column. Rows with no date that fell back to the first day are returned as `no_date` when the
event runs over several days or other rows have dates, and the page lists them after the import.

## Bugs

**#3 Add all crew** (`/events/<id>/team/add-all`, and the older `/crew/assign-all`, which now uses the same
code) goes through `bulk_add_people`, so clash and sign-off checks apply. The response lists who was skipped and why,
and the page shows it. Admins and people already on a shift are no longer added.

**#4 Templates "with the same people"** check each person's clashes and sign-offs (role + shift skills, on the
new date). Anyone who fails is left off, their place stays an open shift, and `/events/add` returns `skipped`,
which the New event form shows.

**#5** is handled by the security session (not touched here).

**#6 Call sheet PDF:** fixed column widths. "Fri 26 Mar, 10:30 am" fits on one line, Until and Reply have
headings, and "Not confirmed" fits on one line (checked with pdftotext).

**#7 Decimal lengths:** one digit after the point is a decimal minute (1.5 → 1:30, 0.5 → 0:30). Two digits
still mean min.sec (3.23 → 3:23). This changes the old `3.3 → 3:30` test case to 3:18.

## Annoyances

- **#8** Repeating events take "Skip these dates" (one per line, a date or a range, e.g. school holidays).
  A repeat count counts the events made.
- **#9** Duplicate copies the crew roles as open shifts (nobody booked onto the copy).
- **#10** Paste names: "okafor, jonah" is one person, notes in brackets are dropped, "Bea N." is found
  (one choice to confirm), and a single first name that fits exactly one person ("Callum") is matched.
- **#12** Imports with bad rows (TBC times, a merged section row) offer "Import the other N rows". The rows
  left out are listed afterwards. Without that choice, the import still changes nothing.
- **#14 / L5** Polls: "Add Yes people" pressed again reports "already added", not "has a clash". The grid marks
  people already on a shift for that slot's event, the totals show "N added", and the button changes to "Add more people".

## Polish

- **#16** The event pack uses one time style ("7:00 pm") throughout, including labelled times, notes and the footer.
- **#17** Template `updated_at` is shown in venue time.
- **#18** The template instructions now mention .docx.
- **#19** Changing Starts moves Ends with it, keeping the length (so a template's length is kept).

## Layout

- **L1** Roster at 1366: the whole week fits with no sideways scroll (150px name column, 112px+ days). On
  768px-tall screens the grid shows about 10 people instead of 5.
- **L2** New event: Repeat now comes before the description (Repeat is on screen at 768px tall), the editor
  is shorter for a new event, and the form's Cancel/Create row is sticky at the bottom of long dialogs (`events.css`).
  The default start is never at night: late evening or before 7 am it uses the next 9:00 am.
- **L3** Month view: titles end in "…", and a day shows 4 events then "+N more".
- **L4** Events list: month headings, a series shows its next date with "Repeats · N more" and a
  "Show the other N dates" toggle, a "Hide repeating events" filter (remembered per browser), and a 1100px cap at wide sizes.

## Security #6 (Word import regex)

`word/document.xml` is parsed with `xml.etree.ElementTree` (linear time) instead of regexes. A DOCTYPE or
ENTITY is refused before parsing, and `document.xml` over 10 MB is refused (`MAX_DOCX_XML`). A test feeds
the many-unclosed-`<w:tbl>` case.

## Not fixed here (outside this session's files)

- **#11 Pasted running order** (lengths left in titles, "Total" row, tab-separated columns): this is
  `services/running_order.py` parsing, owned by the show session.
- **#13 Swap offers shown to people who can't claim them**: `services/shift_swaps.open_offers_for` should
  drop offers that clash with the viewer's shifts or need a sign-off they lack (phone crew / security session).
- **#15 Search**: `routes/unit_tracking.global_search` sorts events by date descending. It should list
  upcoming events soonest first, then past ones most recent first, and add a People group (gear session's file).
- **#17 Admin > Users "created" date** is UTC (`User.created_at` from `utcnow()`). Admin pages belong to the security session.
  `services/event_templates._venue()` shows the conversion to use.

## Shared files touched (small, for merging)

- `static/js/sw-ui.js`: `SW.moveEvent`, event form field order, skip dates, default start, Ends follows Starts, skipped-people notice.
- `static/css/events.css`: one sticky `.sw-form > .sw-actions` rule.
- `routes/crew.py`: only `assign_all_crew`.
- `services/availability_polls.py`, `templates/crew/poll.html`, `services/name_matching.py`, `static/css/roster.css`.
