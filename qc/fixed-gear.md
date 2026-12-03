# Fixed: gear and stores QC (qc/gear.md) plus phone-crew #1, #2, #13, #15

Branch from main (a737103). Every server fix has a test in `tests/test_gear_qc_fixes.py` (50 tests); older
gear tests were updated where the behaviour changed on purpose. Checked in the browser on a throwaway
database: Scan gear and the kiosk (road case, missing, undo, counted gear, shelf label), the offline queue,
CSV import, and the equipment, consumable and manage pages at 375 px.

## Blocker

1. **Deleting an event with gear out.** `DELETE /events/<id>` answers 409 and names what is still out
   (series deletes too). A `before_flush` guard in models.py refuses any other ORM delete of such an event.
   Once everything is back, the event can go and its check-outs stay: `UnitCheckout.event_id` and
   `BulkCheckout.event_id` are now nullable with ON DELETE SET NULL, and both keep `event_title`.
   Migration 3 in `schema_migrations.py` rebuilds the two tables on SQLite (alters them on Postgres) and fills
   `event_title`.

## Bugs

2. **Undo of a forced move** reopens the check-out it closed (`UnitCheckout.moved_from_id`), so the item
   goes back to being out on the first event. The same applies to road cases (`/equipment/case/<id>/undo`)
   and to "Missing" right after a case scan.
3. **Ids are never reused.** On SQLite, new Equipment, EquipmentUnit and Consumable rows always get an id
   above any deleted one (a high-water mark in AppSetting `id_floor:<table>`). An old sticker now says
   "That item no longer exists" and can't move a new item. Postgres sequences already behave this way.
4. **Labels from another host** are refused ("That label is from another site (host)…"). Accepted hosts are
   this one, `SHOWWISE_PUBLIC_URL` if set, and every host labels were printed for. Labels now print with
   `SHOWWISE_PUBLIC_URL` when it is set, and the label page warns when the QR would point at a private or
   local address.
5. **Kiosk road case scan** shows a case result: what's inside, a Missing button for each item, warnings,
   and Undo. New station endpoints for case undo and missing, as the signed-in person.
6. **Bulk closed short** writes the shortfall off: owned drops by that number, the note says so, and the
   return message tells you.
7. **Retired or lost while out.** Retiring an item that is out is refused ("scan it back in first, or mark it
   lost"). Marking it lost closes the check-out with a note. Summaries count a retired or lost item that is
   still checked out as owned and out (for older data).
8. **Pick list quantity** must be a whole number from 1 to 10,000, and the event must exist. Reading a
   quantity goes through `line_qty()`, so an old bad row can't break other events' pages. Migration 3 sets bad
   stored quantities to 1.
9. **Undo removes the allocation the scan made** (`UnitCheckout.allocated_line_id`). Allocations made by
   hand stay.
10. **Venue time.** Consumable history, the consumable JSON, the per-event usage page, "Added" on the type
    page and the item timeline convert the UTC `created_at` to venue time (`|venue` filter,
    `utc_to_venue`).
11. **Unit and case deletes.** An item that is out can't be deleted. A case with things packed in it must
    be unpacked first. Deleting an item with history, one packed in a case, or one with a printed label asks
    first and suggests Retired or Lost (`needs_confirm`, then resend with `confirm: true`). Deleting a whole
    type is refused while any of it is out and asks first if there is history. The type page handles the
    question.
23. **CSV from Excel**: a UTF-8 byte-order mark is dropped, and comma, semicolon and tab files are all read.
    A file without `barcode` and `name` headings is refused, with the headings it found listed.
24. **CSV quantities**: text, negative numbers and more than 500 tagged items are reported per row and not
    imported. 0 is allowed for counted gear.

## Annoyances

12. **Scanned twice**: within 20 seconds, a second auto-mode scan of something that just went out (or just
    came back) asks "Scanned twice?" instead of reversing it. This works on Scan gear and the kiosk.
13. **Case auto mode**: the case itself decides. A case in the store goes out, even if something in it is
    already out on this event.
14. **Missing from a case** counts as missing, not available: in summaries ("Missing from a case"), in unit
    state, and in double-booking checks ("1 missing from its case").
15. **Bulk Undo**: your own bulk check-out, within 10 minutes, before any of it comes back. Available on Scan
    gear and the kiosk.
16. **Owned below what's out** is refused with the reason.
17. **Admin consumable undo**: your own change in the last 10 minutes still just disappears. An admin undoing
    an older change, or someone else's, adds a "correction" movement ("Undid alice's used of 3 (…)").
18. **Event pack PDF** has a Gear part: the pick list with the items allocated, and what went out, who took
    it and what came back. `?parts=gear` prints it on its own.
19. **Event "out" counts** include counted gear (`_open_counts`).
20. **Fault fix sorts after the fault**: a check logged when a fault is cleared sorts at the moment it
    cleared it.
25. **CSV import updates** rows whose barcode exists (name, category, location, notes, and quantity for
    counted gear), and says what happened to every row, with the reason. The Manage page shows the list.
26. **CSV export is a backup** (`/equipment/export.csv`): one row per counted type and one per tagged item,
    with asset tag, serial, status and case. Importing it recreates the same tags, so stickers keep working,
    and re-packs the cases.
27. **Shelf labels on the scanner**: Scan gear and the kiosk recognise `/consumables/<id>` and offer Take 1
    (with Undo), and on Scan gear "Open its page". Look-up mode shows the item too.
28. **Phone width**: the "Booked on" table becomes one card per event, with reserved tags wrapping. The Manage
    table hides Tracked and Open below 640 px. Consumable history uses a fixed layout. All checked at 375 px
    with no sideways scroll.

## Polish

21. Consumable amounts must be whole numbers (2.5 is refused, 2.0 is fine).
22. Repeated case warnings are merged ("DI box is not on the pick list for … (×2)").

## Phone crew

1. **Offline bulk scan**: a saved scan that needs an answer (how many? which one? scanned twice?) is asked
   as soon as the phone is back online instead of being dropped. Others wait in "needs you" with an
   "Answer it" button.
2. **Box label scanned again**: if some of it is out on this event, the card asks "How many came back?",
   with Back in as the main button (and Take out still there). With no event chosen (or "Bring gear back" on
   the kiosk) it brings counted gear back from any event. New endpoint `/equipment/checkout/bulk/return`.
13. **Minor fault** is logged and the admins are told, but the item stays in use (and isn't returned first).
    "Not usable" and "Unsafe" still take it out of use. The dialog and the fault form say which will happen.
15. **Consumables buttons** read "Take 1" and "Put 1 back" under "Take / put back". "Alert at 12" now reads
    "Low when 12 or fewer left". Quick use from the list is counted against today's event (or one starting
    in the next two days, or yesterday's). "No event" is now "Not for an event".

## Outside my files (for the owners)

- `routes/events.py` `delete_event`: a five-line check that answers 409 when gear is out. The event page's
  confirm text ("…pick list and stage plans are removed too") could add "gear history is kept". I didn't
  change `templates/crew/event_detail.html`.
- `services/report_service.py`: new `gear` part (`_gear`, `PDF_PARTS`, `_BUILD`). The event page's part
  picker may want a "Gear" option.
- `static/js/sw-shell.js` `Gear.quarantine` (the Report a problem dialog): minor faults say "Report it"
  and skip "return it first".
- `services/gear_bookings.py`: `line_qty()`, and "missing from its case" in the shortage maths.
- Migration number 3 is taken here. If another branch also adds a migration 3, the second to merge needs
  to renumber.
