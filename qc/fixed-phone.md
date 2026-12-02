# Phone-crew QC fixes (qc/phone-crew.md, round 2)

Checked in the browser at 375×812 and 360×740 as a crew member (sam_rivera), with a throwaway DB.
Tests: `tests/test_phone_crew.py` (new, 11 tests); `tests/test_qol.py` updated for the Directions rule.
Full suite: 608 passed, 9 skipped.

## Fixed

- **#5 Search** (`/api/search` in `routes/unit_tracking.py`): also finds **Consumables** (stock and "low"),
  **People** (by name or username; you see "(you)") and **Help** pages (title, summary and keywords).
  A person opens their training page if you're an assessor or admin. Otherwise it opens the next event
  they're on (Team tab), so crew can see what they're doing. Cast-only accounts are left out.
  Every dropdown ends with "Search Help for …" and "Consumables" links, including when nothing matches.
- **#20 Search dropdown width** (`sw-shell.js`): spans the screen on phones (8px gutter) and is up to 520px
  wide on desktop. The detail line sits under the title instead of squeezed beside it. Placeholder now says
  "Search gear, events, people, help…".
- **#6 Untrained accept** (My schedule): a shift needing a skill you're not signed off on shows a
  "Needs training: Fly rail" chip (links to My training). Accept asks first ("Not trained for this shift"
  → Accept anyway / Cancel).
- **#8 Dashboard**: a new "Waiting for you" card lists shifts waiting for your reply, "N shifts up for grabs"
  and, for admins, swaps to approve. Each one links to My schedule.
- **#9 Shift names**: the shift's own name ("Fly operator") is used on the dashboard card, My schedule, swap
  cards, the swap push text, the in-app calendar and the ICS feed. The role shows as a chip when it differs.
  ICS: "Fly operator shift · Spring Showcase", with "Role: Fly" in the description.
- **#10 Accept on the same line**: status chips moved under the details. The button row is
  Accept · Can't make it · Offer swap.
- **#11 Events three times**: the dashboard shows one row per event, with its times on one line
  ("Sat Bump-in 2:30 PM · Show 6:30 PM"). In the in-app calendar and both ICS feeds, an event's own time is
  dropped when one of its labeled times starts at the same moment, so there's no duplicate "Spring Showcase"
  plus "Spring Showcase - Show".
- **#14 "Running order" tab cut off**: the phone tab grid (3 across, from showwise.css) is 111px per cell,
  and "Running order 6" is 117px. A page style in `event_detail.html` lets the label wrap
  ("Running / order 6"). The strip's scroll-into-view was also replaced with a scroll that doesn't cut the
  tab (for wider screens).
- **#16 Training "what now?"**: each skill you don't have, or that's expiring or expired, says who to ask
  (its assessors by name, else the admins). There's a "How sign-offs work" card with links to Help and
  the glossary.
- **#17 Notification settings**:
  - Blocked: steps for Android Chrome, iPhone (Home Screen first) and a computer, plus a link to
    `/help/notifications`.
  - The list is split. "Declined shifts" only shows to admins and to people chosen under Admin Console →
    Notifications, under "Shifts you look after".
  - New **Shift swaps** type (`push_service.KINDS['shift_swap']`): pushes when a shift is offered to you,
    when your offer is claimed, when there's a swap to approve, and when one is approved or turned down
    (`services/shift_notifications.py`).
  - Each switch confirms "Shift reminders: off. Saved."
  - The settings tabs wrap onto two rows on phones instead of scrolling off ("Two-Fa…").
- **#18 Calendar feed instructions**: separate steps for iPhone, Android/Google (do it once on a computer or
  with Desktop site turned on, then it shows in the phone app, plus the Sync setting), Outlook and Mac.
- **#19 Offline bar** (`sw-shell.js`): the bar now shows when wifi is up but ShowWise can't be reached.
  The page's own failed requests (or a proxy's 502–504) trigger a check, and there's a light re-check every
  60s while it's up and every 15s while it's down. It clears as soon as a request gets through. The text
  says which case it is ("Can't reach ShowWise. You have a connection, but…" vs "No connection").
- **Polish**:
  - #22: Directions only shows when the place looks like an address (has a comma or a number).
    A map search for "Main Hall" found somewhere random.
  - #23: "Can't make this shift?" names the shift and suggests Offer swap (My schedule).
  - #24: swaps say "Offered by you" and "claimed by you". The dashboard nudges you to add your name if you
    only have a username.
  - #27: My schedule's header buttons are 40px tall.

## Not done here (owned elsewhere), for the owning sessions

- **Accessibility / visual (sw-ui.js, showwise.css, base.html)**:
  - Move the search dropdown rules that `sw-shell.js` injects (`#swGsWide` style) into showwise.css.
  - Move the `.ev-tabs` phone wrap rule from `event_detail.html` into showwise.css too.
  - #21: toasts cover the bottom tab bar.
  - #27: "Change event", "← Calendar", "See the shopping list" tap targets; avatar and More buttons have no
    accessible name.
  - `SW.respondShift` (used on the event page and both calendars) still accepts with no training warning
    and its decline dialog doesn't name the shift. My schedule has its own versions (`SHIFT` in
    `my_schedule.html`) that could replace it.
- **Show session**: #7 (`/calls/display` is the show screen, so no back button was added here); #12; #26.
  The event page's "Your shifts" still doesn't show "Offered for swap" (#9 tail).
- **Gear session**: #1, #2, #13, #15, #25, #29.
- **Help wiki**: the glossary has no entry for FOH, DI or vox (#28). The training page links to the glossary.
- **Server side**: `/shifts/assignment/<id>/respond` still accepts an untrained shift. The warning is in the
  UI only, and Help → Training still says ShowWise "stops you being put on that shift" (it stops an admin
  assigning you, not you accepting a shift you already have).
- Backstage calls have no push type yet. It could be added to `push_service.KINDS` once the show session
  wants it.
