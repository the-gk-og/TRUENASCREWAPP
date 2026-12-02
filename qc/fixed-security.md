# Security QC: what was fixed

Report: `git show refs/heads/claude/quirky-bartik-27c411:qc/security.md`, plus organiser report #5 (shift notes).
Tests: `tests/test_security_fixes.py` (13 tests). Whole suite: `TZ=UTC pytest -q` gives 610 passed, 9 skipped.
Browser check on a throwaway dev server (port 5112): admin sign-in, event page, running order, show caller Go
(advances the act), a backstage call, the running-order `.csv` import, the PDF export, search, pairing a
scan station through its HTML form, and a kiosk API post all work. As crew1, `/crew/assign` returns 403 and
joining an event still works.

## 1. HIGH: `/crew/assign` and `/crew/remove`, fixed (`routes/crew.py`)
- **assign** needs an admin or the event's organiser (its creator, the same rule as `can_edit_event`).
  The body is checked: JSON object, integer `event_id` (404 if unknown), a real user, role up to 100
  characters, and no duplicate assignment. A bad body now returns 400, not a 500.
- **remove** is allowed for an admin, the event's organiser, or the person on the assignment.
- `/crew/resend-notification` had the same hole (any crew member could email any person a reminder),
  so it gets the same rule. It also checks that the assignment belongs to that event.
- No page in the app calls these three routes now (the event page uses `/events/<id>/team/*`), so nothing in the UI changes.

## 2. MEDIUM: CSRF, fixed with a strict Origin/Referer check (`services/security/__init__.py`)
**Choice: Origin/Referer check, not Flask-WTF CSRFProtect.** Reasons:
- Every browser the app supports sends `Origin` on POST, PUT, PATCH and DELETE, from `fetch()` and from
  `<form>` posts alike. So one check in `before_request` covers every JSON helper (`SW.api`, `sw-ui.js`,
  `show-caller.js`, `show-calls.js`, `event-io.js`, `station.js`, inline template scripts) and every HTML
  form, with no change to any JS or template. A token scheme would need a token in about 30 fetch call
  sites and every `<form>`. Any one we missed would break that feature in production, and the other five
  fix sessions are editing those same files right now.
- Flask-WTF isn't installed. A token would also have to survive the scan station's long-lived kiosk
  page and the show screen, which stay open for hours.
- An app check was already in place, but it let through any request that had no `Origin`. It now also:
  - falls back to `Referer` when there's no Origin;
  - then falls back to `Sec-Fetch-Site`, and blocks `same-site`, so a sibling `*.showwise.app` tenant
    can't forge a post;
  - blocks `Origin: null`;
  - compares the request host after ProxyFix, so another tenant's subdomain counts as cross-origin.

  A request with none of those headers isn't from a browser, so it carries no cookies to abuse and is
  let through. That covers curl, the test client and server-to-server callers.
- **Exempt:** `support_access.login` only. Its one-time signed token is the credential, and the backend
  may post it from its own origin.
- **Unaffected:**
  - calendar feeds (GET only);
  - the scan station (same-origin form and fetch; checked in the browser);
  - every GET, so links from other sites still work;
  - the tests (the test client sends no Origin).
- Tests: forged form posts with an evil Origin, a sibling subdomain, `null`, an evil Referer, or
  `Sec-Fetch-Site: same-site` all get 403. Same-origin Origin, Referer and Sec-Fetch-Site are accepted.
- Known limit: `Origin` is compared by host only, not by scheme. A proxy that doesn't forward
  `X-Forwarded-Proto` would otherwise block every request. `GET /support/logout` and `GET /logout`
  still change state on a GET, which this check doesn't cover and wasn't in the report.

## 3. MEDIUM: rate limiting, wired up (`services/security/rate_limiter.py`, registered in `init_security`)
- The old module imported `flask_limiter`, which isn't installed, so it couldn't even be imported. I
  rewrote it as a small in-memory sliding-window limiter with no new dependency, in the same style as
  `throttle.py`.
- Limits are keyed by **user id** (by IP when signed out), and set per endpoint in one table, `LIMITS`.
  No route files change.
  - PDFs, 30/min: `export-pdf`, `inputs.pdf`, label PDFs and previews.
  - xlsx/csv exports, 30/min: `io/export`, `inputs.csv`, admin events CSV.
  - Search, 120/min: `/api/search`, `/picklist/search`, `/help`. The search boxes fire as you type,
    debounced at 180 ms.
  - Imports, 20/min: `io/import`, running-order import, equipment and hired CSV.
- An over-limit request gets 429 with `Retry-After`: JSON (`code: rate_limited`) for the fetch
  helpers, plain text for a page GET.
- Counts are per process, so with gunicorn's 2 workers the real ceiling is up to twice these numbers.
  That's enough to stop a loop; switch to Redis-backed counts if you ever need exact ones.
- `RATELIMIT_ENABLED=False` in config turns it off.
- A test checks that every endpoint in `LIMITS` exists, so renaming a route can't silently drop its limit.

## 4. LOW: scan-station PIN lockout, escalating and logged (`routes/scan_station.py`)
- The wrong-PIN count no longer resets when a lock starts. Each block of 5 wrong PINs locks PIN sign-in
  for twice as long as the last one: 5 min, 10, 20, 40 and so on, up to 24 h.
- The count resets only on a correct PIN, a badge scan, or a new PIN. Guessing a 4-digit PIN at a kiosk
  now takes years instead of about 3.5 days.
- A badge scan always works and clears the lock. So someone who locks a named person out on purpose only
  stops their PIN; the badge still works.
- Every wrong PIN goes to `app.logger.warning` and `log_security_event('SCAN_STATION_PIN_FAILED', …)`,
  with the person, the station and the count.
- A lock of 90 minutes or more shows in hours.

## 5. LOW: shift notes and tasks, restricted (`routes/shifts.py`, plus 2 small lines outside my files)
- `POST` and `GET` on `/shifts/<id>/notes` and `/shifts/<id>/tasks` need an admin or someone assigned to
  that shift (403 otherwise).
- Note content is required and capped at 5000 characters. A task title is required (200 max) and its
  description is capped at 5000. A task can only be assigned to someone on the shift.
- **Organiser report #5** (shift-assignment notes visible to every crew member): the notes are blanked
  in `serialize_assignment` (the event page JSON) unless the viewer is an admin or the person on the shift.
  Outside a request (background jobs) they're kept. The team list in `templates/crew/event_detail.html`
  shows them only to managers and to the person themselves.
  - **Outside my files:** `routes/events.py` (`_may_read_shift_notes`, plus `has_request_context` added
    to the import) and one `{% if %}` in `event_detail.html`, about line 182.
  - Already fine: the roster is manager-only, and the calendar feed and iCal show only your own notes,
    or everyone's to managers.
  - The UI side is not done: the field label "Notes for this shift" could say "Only you and admins see
    this". That belongs to the a11y/visual or planning session.

## 6. Docx regex: left to the planning/import session, as agreed

## 8. LOW: running-order restore (`services/running_order.py`, the block above `put_back` only)
- `_restore_clean()` runs on the act and on each song before `_row_from`:
  - it clips title 200, duration 50, kind 50, and description, notes, performers and equipment at 5000;
  - it keeps at most 100 songs and 200 input links.
- **Recorded times** are kept only when they fall between one day before the event was created (or
  its date, whichever is earlier) and now + 5 min, and when the end isn't before the start.
  - A forged `2020-01-01` start, or any future time, is dropped.
  - A genuine undo keeps its times, including a rehearsal run before show day. The existing undo test
    covers that: Go is pressed on a date after the event.
- **Outside my files, noted:** the add/edit routes (`_run_payload` in `routes/events.py`) don't clip
  `notes`, `description`, `performers` or `equipment` either; only the 16 MB request cap applies. Worth
  the same 5000 cap there; that belongs to the show-caller/running-order owner.

## "By design?" items: answered, not changed
- **Crew can read every event (#7):** yes, keep it. Crew are staff of one venue or school, and picking up
  a show you're not on yet (cover, "Join event", the calendar) needs the event and its running order.
  What should stay private is personal data, and #5 above now hides the one such field (shift notes).
  Cast are already redirected.
- **Crew can create events (Round 2 side note):** keep it. Teachers and student leads create their own
  rehearsals. With #1 fixed, a crew organiser can add people only to their **own** events, so they can't
  touch anyone else's show. They can still notify people by adding them to an event they made, which is
  the point of organising. If that's ever abused, the fix is a "crew can create events" admin setting,
  not a code change here.
- **Public `/equipment/<id>/view`:** yes, keep it. It's what the QR label on a piece of kit opens, so
  someone who finds a lost item (or a hire company) can see whose it is without an account. It shows
  only the item's own details. Don't put anything sensitive in equipment notes.

## Not changed / for other sessions
- #9 (`.env` loaded by QC runs): launcher hygiene. The launcher already sets `PYTHON_DOTENV_DISABLED=1`.
- `services/security/security_utils.py: rate_limit_check` still does a lazy `import flask_limiter`.
  Nothing calls it, so it's dead code, left alone.
- The browser pane refuses to register the service worker ("unknown error fetching the script"), but
  `/sw.js` serves fine and the request never reaches the server. That's the pane, not the app.
