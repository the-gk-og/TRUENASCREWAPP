# Show night fixes (show caller, running order, calls)

Fixes for `qc/show-night.md` (round 2), the show caller items in `qc/a11y-visual.md`, and phone-crew #3 and #4.
Tests: `tests/test_show_night.py`, plus new cases in `test_changeover.py` and `test_input_list.py`.
Checked in the browser at 1180×820, 768×1024 and 375×812, with a second tab as a second device.

## Show night report

| # | Finding | What changed |
|---|---|---|
| 1 | Back then Undo leaves two acts live and loses times | Every Go, Back, Skip, Go to, End and Clear times first saves every row's times (`running_order.remember`). Undo puts them back exactly (`running_order.undo`). Back re-opens the previous row and **keeps its real start**; the row it replaces goes back to not started. The old heuristic is now only a fallback for times recorded before this change. Undo sends `expect` (what it shows it will undo), and the server refuses it if another device has acted since. |
| 2 | Go on a live or played act restarts it | Go sends `{mode, item_id}`. For `next`, `skip` and `back`, the server refuses (409) an id that isn't what's next, skipped to, or back now. It says why ("… is already on") and sends the fresh running order, which the screen loads. `goto` (and an `item_id` with no mode, as older pages send) refuses a row that's on now. |
| 3 | Skip on an act with songs starts it | `skip_id` passes over the whole next act, songs included. The server works it out and the button shows it. |
| 4 | Next replays played acts; Finished ignores skipped acts | Next is the first row **after the position** that hasn't run, so a Go to leaves the rows it passed behind and nothing replays. `plan()['skipped']` lists acts passed over. The show caller says "Skipped: … · Go to runs them" while live and "Finished, with acts not run" at the end. The PDF adds "Not run: …". The finish estimate counts the act on now plus the acts still to come, leaving out skipped ones. |
| 5 | A hung request locks every button | Every request has an AbortController timeout (6 s GET, 9 s POST), so busy always clears. "Reconnecting…" is now an amber pill. |
| 6 | An offline Go is lost after a toast | A Go, Back, Skip or End that doesn't get through puts up a red banner ("Go: X didn't get through") with **Try again** and **Dismiss**. It stays until you choose. If a poll shows the row went through after all, it clears itself. A retry goes through the same stale check. |
| 7 | One tap deletes the live act; Undo lasts 8 s | Deleting a row that's on now, or has run, asks first and says the times go with it. Its Undo toast lasts 30 s (10 s for other rows). Delete all's confirm says when the show is live or has recorded times, and its Undo lasts 30 s. |
| 8 | Event page: no Undo, one-tap End, 20 s polling | The event page polls every 3 s while the show runs (20 s otherwise) and polls straight away when the tab comes back. It has an **Undo <last action>** button, and every Go, End and Clear times shows a 30 s toast with Undo. End asks first. Next sends the row it showed (stale check), and a row's ▶ Start is a Go to. |
| 9 | Back/Skip beside Go; small tools | Back, Skip, Undo and End need a second tap within 3 s ("Tap again: back"). Keys need pressing twice too (←/Page Up, S, U, E), and a clicker's back button needs two presses. Back/Skip are 1–2.4 rem further from Go. Light, Full screen and Keys moved to the header at 44 px with 16 px text, next to a new Chime button. On a phone it's Go across the top, then Back · Skip · Go to · Undo · End in one row of 52 px buttons below a gap. |
| 10 | Changeover suggestions unrealistic | `suggest_minutes`: ¾ min per kind of thing moved, plus 0.1 min per extra one up to 2 min, plus 4 for heavy kit (a drum *mic* isn't heavy), rounded to 5, capped at 20. "Chairs x24, stands x24, kick mic" gives 10 min, not 30. The page chip reads "suggest ~N min" and the PDF reads "suggested: about N min, not in the plan". No suggestion when an interval sits between two acts is intended: the interval is the changeover, and On/Off is still listed under it. |
| 11 | Inputs suggestions wrong | "overhead mics" is no longer read as a head mic, so String Quartet gets Overhead 1–2. "Kick drum mic" gives Kick only. Choir/drum risers, stools and stands (and "mic stands") aren't inputs, so 3x choir mics gives Choir 1–3. "All mics live" patches the act to every channel. **Not mine:** the Inputs table scrolling sideways at 820 px is in the inputs template/CSS (accessibility/visual session). |
| 12 | An until-cleared call vanishes under a newer call; one-tap Clear | The state sends `up`, every call still up back to the last Clear, newest first. When a timed call clears itself, the standing call shows again. Clear (banner and Calls tab) needs a second tap. |
| 13 | Polish | PDF: no "INTERVAL INTERVAL" (the type tag is hidden when the title says it, on the show caller too). Actual times read "(44 min early)", also on the event page chip. Go to: a song's act is marked On now too, those rows can't be armed, and played and skipped rows say "Ran" / "Skipped". A duplicate has a 15 s Undo toast and says when the copy has become Next. Skip before the show starts still works, and like everything else it now needs a second tap. |

## Accessibility report (show caller)
- **#1** Space and Enter on any button, link, tab or summary (or anywhere in the header, footer, toast or banner) press that control, never Go. Arrows in the tab list don't fire Go. Page Down and → still work everywhere for clickers.
- **#2** `aria-live` is off `#scNow`, and the countdowns are `aria-hidden`. A hidden polite `#scAnnounce` is written only when the act changes ("On now: …"), on each change toast, and when Back, Skip or Undo is armed. Calls: the banner has no live role now, and a hidden `role=alert` node reads a new call once. "On now" is an `<h2>`.
- **#4** Go to sets `inert` on the page behind it while open. Rows have an `aria-label` and `aria-pressed` for the armed state, and arming is announced. Focus goes back to the button you used after a request (Go, Back…, and sending a call).
- **#8** The show caller's own toast (after every change) has a real Undo button that Tab reaches. It stays 12 s, longer while hovered or focused, and is announced. Errors use the `role=alert` message. (The shared `SW.toast` is the a11y session's.)
- **#14** `#scCorner:focus-within` keeps the display's corner buttons visible.
- Also: the toggle labels are now fixed text ("Light screen", "Chime") with `aria-pressed` for the chime.

## Phone crew report
- **#3** An "until cleared" call comes down by itself after 6 hours, and history and the banner show the day when it isn't today ("yesterday 1:39 am").
- **#4** On phones and in portrait the call banner is `position:sticky` at the top, so a new call can't arrive off-screen. Every show screen (crew view included) now has **Chime**, which chimes and vibrates on a new call and is remembered per browser.

## Left for other sessions
- The Inputs table's sideways scroll at 820 px (template/CSS).
- `SW.toast` pausing on hover and a live container (a11y #8, for every page but the show caller).
