"""Fixes from the gear and stores QC report (qc/gear.md) and the phone-crew report (qc/phone-crew.md).
Run: pytest tests/test_gear_qc_fixes.py"""
import io, os, sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                                  # noqa: E402
from models import (BulkCheckout, CaseItem, Consumable, ConsumableMovement,  # noqa: E402
                    Equipment, EquipmentUnit, Event, FaultReport, PickListItem, PickListUnit,
                    UnitCheckout, UnitMaintenance)
from tests.test_events import app, admin, alice, client_for                # noqa: E402,F401  (fixtures)
from tests.test_quarantine_and_bulk import mk_event, tag, scan, mic, tape  # noqa: E402,F401


def line(c, eq_id, event_id, qty=1):
    r = c.post('/picklist/add', json={'equipment_id': eq_id, 'quantity': qty, 'event_id': event_id})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['id']


def age(model=UnitCheckout, minutes=1):
    """Move every check-out a minute into the past, so the next scan isn't a double read."""
    for c in model.query.all():
        c.checked_out_at -= timedelta(minutes=minutes)
        if c.returned_at:
            c.returned_at -= timedelta(minutes=minutes)
    db.session.commit()


def bulk_out(c, ev, eq, qty, force=False):
    return c.post('/equipment/checkout/bulk', json={'event_id': ev, 'equipment_id': eq, 'quantity': qty, 'force': force})


def summary(eq_id):
    from routes.equipment import equipment_summaries
    eq = db.session.get(Equipment, eq_id)
    return equipment_summaries([eq])[eq.id]


@pytest.fixture()
def kit(app, admin):
    admin.post('/equipment/add', json={'name': 'Road case', 'barcode': 'RC', 'quantity_owned': 1,
                                       'tracking': 'individual', 'is_case': True})
    admin.post('/equipment/add', json={'name': 'DI box', 'barcode': 'DI', 'quantity_owned': 2, 'tracking': 'individual'})
    for t in ('DI-01', 'DI-02'):
        assert admin.post(f'/equipment/case/{tag("RC-01").id}/items', json={'code': t}).status_code == 200
    return tag('RC-01').id


# ── #1 Deleting an event ─────────────────────────────────────────────────────

def test_event_with_gear_out_cant_be_deleted_and_history_survives(app, admin, alice, mic, tape):
    ev = mk_event('Tech Rehearsal')
    scan(alice, ev, 'MIC-01')
    assert bulk_out(alice, ev, tape, 4).status_code == 200
    r = admin.delete(f'/events/{ev}')
    assert r.status_code == 409 and r.get_json()['conflict'] == 'gear_out'
    assert 'MIC-01' in r.get_json()['error'] and '4 × Gaffer tape' in r.get_json()['error']
    assert db.session.get(Event, ev) is not None and summary(mic)['out'] == 1

    age()
    scan(alice, ev, 'MIC-01', mode='return')
    b = BulkCheckout.query.one()
    assert alice.post(f'/equipment/checkout/bulk/{b.id}/return', json={}).status_code == 200
    assert admin.delete(f'/events/{ev}').status_code == 200
    co, b = UnitCheckout.query.one(), BulkCheckout.query.one()
    assert co.event_id is None and co.to_dict()['event_title'] == 'Tech Rehearsal'
    assert b.event_id is None and b.to_dict()['event_title'] == 'Tech Rehearsal'
    hist = alice.get(f'/equipment/unit/{co.unit_id}/history').get_json()
    assert [c['event_title'] for c in hist['checkouts']] == ['Tech Rehearsal']


def test_deleting_an_event_never_cascades_in_the_orm(app, alice, mic):
    """Even a direct ORM delete (calendar, series delete) is refused while gear is out."""
    from models import GearStillOut
    ev = mk_event('Gig')
    scan(alice, ev, 'MIC-01')
    db.session.delete(db.session.get(Event, ev))
    with pytest.raises(GearStillOut):
        db.session.commit()
    db.session.rollback()
    assert UnitCheckout.query.count() == 1


# ── #2 / #9 Undo of a forced move, and of the allocation a scan made ─────────

def test_undo_forced_move_puts_it_back_on_the_first_event(app, alice, mic):
    musical, jazz = mk_event('Spring Musical'), mk_event('Jazz Night')
    first = scan(alice, musical, 'MIC-01').get_json()['checkout']['id']
    r = scan(alice, jazz, 'MIC-01')
    assert r.status_code == 409 and r.get_json()['conflict'] == 'out_elsewhere'
    moved = scan(alice, jazz, 'MIC-01', force=True, mode='out').get_json()['checkout']['id']
    assert db.session.get(UnitCheckout, first).returned_at is not None
    r = alice.post(f'/equipment/checkout/{moved}/undo', json={'action': 'out'})
    assert r.status_code == 200 and 'Spring Musical' in r.get_json()['message']
    co = tag('MIC-01').open_checkout
    assert co.id == first and co.event_id == musical and 'Moved to' not in (co.notes or '')


def test_undo_forced_case_move_puts_items_back(app, alice, kit):
    a, b = mk_event('Assembly'), mk_event('Jazz')
    assert scan(alice, a, 'DI-01', mode='out').status_code == 200
    r = scan(alice, b, 'RC-01', force=True, mode='out')
    assert r.status_code == 200 and tag('DI-01').open_checkout.event_id == b
    r = alice.post(f'/equipment/case/{kit}/undo', json={'action': 'out'})
    assert r.status_code == 200 and 'DI-01' in r.get_json()['message']
    assert tag('DI-01').open_checkout.event_id == a and tag('DI-02').open_checkout is None


def test_undo_check_out_takes_back_the_pick_list_allocation(app, alice, mic):
    ev = mk_event('Gig')
    line(alice, mic, ev, qty=1)
    r = scan(alice, ev, 'MIC-02')
    assert r.get_json()['info'] == 'Added MIC-02 to the pick list' and PickListUnit.query.count() == 1
    alice.post(f'/equipment/checkout/{r.get_json()["checkout"]["id"]}/undo', json={'action': 'out'})
    assert PickListUnit.query.count() == 0 and tag('MIC-02').state == 'available'
    # The right one now gets the place on the line
    assert scan(alice, ev, 'MIC-01').get_json()['info'] == 'Added MIC-01 to the pick list'


def test_undo_keeps_allocations_made_by_hand(app, alice, mic):
    ev = mk_event('Gig')
    lid = line(alice, mic, ev, qty=1)
    alice.post(f'/picklist/{lid}/units', json={'asset_tag': 'MIC-01'})
    cid = scan(alice, ev, 'MIC-01').get_json()['checkout']['id']
    alice.post(f'/equipment/checkout/{cid}/undo', json={'action': 'out'})
    assert PickListUnit.query.count() == 1


# ── #3 Ids are never reused, so old labels can't point at a new item ─────────

def test_deleted_unit_id_is_never_given_to_a_new_unit(app, admin, mic):
    last = max(u.id for u in EquipmentUnit.query.all())
    assert admin.delete(f'/equipment/unit/{last}').status_code == 200
    admin.post(f'/equipment/{mic}/units', json={'asset_tag': 'FX-HAZE-03'})
    new = tag('FX-HAZE-03')
    assert new.id > last
    from routes.unit_tracking import resolve_code
    with app.test_request_context():
        assert resolve_code(f'/equipment/unit/{last}/view') == (None, 'That item no longer exists')


def test_deleted_consumable_id_is_never_reused(app, admin):
    a = admin.post('/consumables/add', json={'name': 'Spike tape'}).get_json()['id']
    admin.delete(f'/consumables/{a}')
    b = admin.post('/consumables/add', json={'name': 'Glow tape'}).get_json()['id']
    assert b > a
    assert admin.post('/api/scan', json={'code': f'/consumables/{a}'}).status_code == 404


def test_deleted_type_id_is_never_reused(app, admin, tape):
    assert admin.delete(f'/equipment/delete/{tape}').status_code == 200
    new = admin.post('/equipment/add', json={'name': 'Fog juice', 'barcode': 'FOG'}).get_json()['id']
    assert new > tape


# ── #4 Labels from another site ──────────────────────────────────────────────

def test_other_sites_label_is_refused(app, alice, mic):
    ev = mk_event('Gig')
    r = scan(alice, ev, f'https://another-venue.example.org/equipment/unit/{tag("MIC-01").id}/view')
    assert r.status_code == 404 and 'another site' in r.get_json()['error']
    assert UnitCheckout.query.count() == 0
    # Our own host, and the public address, are fine
    assert scan(alice, ev, f'http://localhost/equipment/unit/{tag("MIC-01").id}/view').status_code == 200
    os.environ['SHOWWISE_PUBLIC_URL'] = 'https://crew.school.example'
    assert scan(alice, ev, f'https://crew.school.example/equipment/unit/{tag("MIC-02").id}/view').status_code == 200


# ── #5 Kiosk: a road case scan ───────────────────────────────────────────────

def test_kiosk_case_scan_undo_and_missing(app, admin, alice, kit):
    from tests.test_scan_station import paired_device, badge_for
    ev = mk_event('Year 9 Assembly')
    dev, _ = paired_device(app, admin)
    dev.post('/station/api/identify', json={'badge': badge_for(alice)})
    r = dev.post('/station/api/scan', json={'event_id': ev, 'code': 'RC-01', 'mode': 'auto'})
    j = r.get_json()
    assert r.status_code == 200 and j['is_case'] and j['case']['count'] == 2 and j['action'] == 'out'
    r = dev.post(f'/station/api/case/{kit}/missing', json={'unit_id': tag('DI-02').id, 'event_id': ev, 'action': 'out'})
    assert r.status_code == 200 and tag('DI-02').open_checkout is None
    r = dev.post(f'/station/api/case/{kit}/undo', json={'action': 'out'})
    assert r.status_code == 200 and tag('RC-01').open_checkout is None and tag('DI-01').open_checkout is None


def test_kiosk_page_handles_case_results():
    js = open(os.path.join(os.path.dirname(__file__), '..', 'static', 'js', 'station.js')).read()
    assert 'data.is_case' in js and '/station/api/case/' in js


# ── #6 Bulk closed short ─────────────────────────────────────────────────────

def test_bulk_closed_short_writes_the_rest_off(app, admin, alice):
    xlr = admin.post('/equipment/add', json={'name': 'XLR 10m', 'barcode': 'XLR10', 'quantity_owned': 40}).get_json()['id']
    musical, jazz = mk_event('Spring Musical'), mk_event('Jazz')
    bulk_out(alice, musical, xlr, 30)
    assert bulk_out(alice, jazz, xlr, 15).status_code == 409
    bid = bulk_out(alice, jazz, xlr, 15, force=True).get_json()['checkout']['id']
    r = alice.post(f'/equipment/checkout/bulk/{bid}/return', json={'quantity': 10, 'close': True})
    j = r.get_json()
    assert r.status_code == 200 and j['written_off'] == 5 and 'written off' in j['message']
    assert db.session.get(Equipment, xlr).owned == 35
    assert summary(xlr)['available'] == 5                  # what is really on the shelf
    assert '5 not returned' in db.session.get(BulkCheckout, bid).notes


# ── #7 Retired or lost while out ─────────────────────────────────────────────

def test_retire_while_out_is_refused_and_lost_closes_the_checkout(app, admin, alice, mic):
    ev = mk_event('Spring Musical')
    scan(alice, ev, 'MIC-03')
    r = admin.put(f'/equipment/unit/{tag("MIC-03").id}', json={'status': 'retired'})
    assert r.status_code == 409 and 'Spring Musical' in r.get_json()['error']
    assert summary(mic) == {'owned': 3, 'available': 2, 'out': 1, 'quarantined': 0, 'repair': 0, 'missing': 0}
    r = admin.put(f'/equipment/unit/{tag("MIC-03").id}', json={'status': 'lost'})
    assert r.status_code == 200 and tag('MIC-03').open_checkout is None
    assert 'marked lost' in UnitCheckout.query.one().notes
    assert summary(mic)['owned'] == 2


def test_old_data_retired_while_out_still_counts_as_out(app, alice, mic):
    ev = mk_event('Spring Musical')
    scan(alice, ev, 'MIC-03')
    tag('MIC-03').status = 'retired'                       # as an old install might have it
    db.session.commit()
    s = summary(mic)
    assert s['out'] == 1 and s['owned'] == 3 and s['available'] == 2


# ── #8 Pick list quantities ──────────────────────────────────────────────────

@pytest.mark.parametrize('qty', ['abc', -20, 0, 2.7, 10001, True])
def test_bad_pick_list_quantity_is_refused(app, alice, mic, qty):
    ev = mk_event('Gig')
    r = alice.post('/picklist/add', json={'equipment_id': mic, 'quantity': qty, 'event_id': ev})
    assert r.status_code == 400 and PickListItem.query.count() == 0


def test_pick_list_line_needs_a_real_event(app, alice, mic):
    r = alice.post('/picklist/add', json={'equipment_id': mic, 'quantity': 1, 'event_id': 9999})
    assert r.status_code == 404 and PickListItem.query.count() == 0
    assert alice.post('/picklist/add', json={'item_name': 'Ladder', 'quantity': '2'}).status_code == 200


def test_one_bad_old_line_doesnt_break_other_events(app, alice, mic):
    a, b = mk_event('A'), mk_event('B')
    line(alice, mic, a, 2)
    db.session.add(PickListItem(item_name='x', quantity='abc', event_id=b, equipment_id=mic))
    db.session.commit()
    for url in (f'/picklist?event_id={a}', f'/events/{a}', f'/equipment/{mic}', f'/picklist/warnings?event_id={a}',
                f'/equipment/checkout/event/{b}'):
        assert alice.get(url).status_code == 200, url


# ── #10 Venue time ───────────────────────────────────────────────────────────

def test_consumable_history_shows_venue_time(app, admin, monkeypatch):
    import time
    monkeypatch.setenv('TZ', 'Australia/Sydney')
    time.tzset()
    try:
        cid = admin.post('/consumables/add', json={'name': '9V battery', 'quantity': 8}).get_json()['id']
        m = ConsumableMovement.query.one()
        m.created_at = datetime(2026, 12, 2, 14, 40)          # 01:40 on 3 Dec in Sydney
        db.session.commit()
        page = admin.get(f'/consumables/{cid}').get_data(as_text=True)
        assert '03 Dec, 01:40' in page and '02 Dec, 14:40' not in page
        assert admin.get(f'/consumables/{cid}/json').get_json()['history'][0]['at'] == '03 Dec 2026, 01:40'
    finally:
        monkeypatch.setenv('TZ', 'UTC')
        time.tzset()


# ── #11 Unit and case deletes ────────────────────────────────────────────────

def test_unit_delete_checks(app, admin, alice, kit):
    ev = mk_event('Gig')
    scan(alice, ev, 'DI-01', mode='out')
    assert admin.delete(f'/equipment/unit/{tag("DI-01").id}').status_code == 409          # out
    assert admin.delete(f'/equipment/unit/{kit}').status_code == 409                       # packed case
    r = admin.delete(f'/equipment/unit/{tag("DI-02").id}')                                # packed item
    assert r.status_code == 409 and r.get_json()['needs_confirm'] and 'RC-01' in r.get_json()['error']
    assert admin.delete(f'/equipment/unit/{tag("DI-02").id}', json={'confirm': True}).status_code == 200
    # A brand-new unit with no history, no label and no case goes straight away
    admin.post(f'/equipment/{tag("DI-01").equipment_id}/units', json={'asset_tag': 'DI-09'})
    assert admin.delete(f'/equipment/unit/{tag("DI-09").id}').status_code == 200


def test_type_delete_checks(app, admin, alice, tape):
    ev = mk_event('Gig')
    bid = bulk_out(alice, ev, tape, 2).get_json()['checkout']['id']
    assert admin.delete(f'/equipment/delete/{tape}').status_code == 409
    alice.post(f'/equipment/checkout/bulk/{bid}/return', json={})
    r = admin.delete(f'/equipment/delete/{tape}')
    assert r.status_code == 409 and r.get_json()['needs_confirm']
    assert admin.delete(f'/equipment/delete/{tape}', json={'confirm': True}).status_code == 200


# ── #12 / #13 Scans twice, and cases in auto mode ────────────────────────────

def test_double_scan_doesnt_bring_it_straight_back(app, alice, mic):
    ev = mk_event('Gig')
    assert scan(alice, ev, 'MIC-01').get_json()['action'] == 'out'
    r = scan(alice, ev, 'MIC-01')
    assert r.status_code == 409 and r.get_json()['conflict'] == 'just_out'
    assert tag('MIC-01').open_checkout is not None
    # Meant it: comes back
    assert scan(alice, ev, 'MIC-01', mode='return').get_json()['action'] == 'return'
    # ...and a double read of the return doesn't take it straight out again
    r = scan(alice, ev, 'MIC-01')
    assert r.status_code == 409 and r.get_json()['conflict'] == 'just_back'
    assert scan(alice, ev, 'MIC-01', force=True, mode='out').get_json()['action'] == 'out'


def test_case_in_store_goes_out_even_if_an_item_in_it_is_out_here(app, alice, kit):
    ev = mk_event('Year 9 Assembly')
    scan(alice, ev, 'DI-01', mode='out')
    r = scan(alice, ev, 'RC-01')
    j = r.get_json()
    assert r.status_code == 200 and j['action'] == 'out'
    assert tag('RC-01').open_checkout.event_id == ev and tag('DI-02').open_checkout.event_id == ev


# ── #14 Missing from a case ──────────────────────────────────────────────────

def test_item_missing_from_case_is_not_available(app, alice, kit):
    ev = mk_event('Gig')
    alice.post(f'/equipment/case/{kit}/missing', json={'unit_id': tag('DI-02').id})
    eq = tag('DI-02').equipment_id
    s = summary(eq)
    assert s['missing'] == 1 and s['available'] == 1
    assert tag('DI-02').state == 'missing'
    from services.gear_bookings import type_status
    st = type_status(db.session.get(Equipment, eq), db.session.get(Event, ev), extra=2)
    assert st['usable'] == 1 and st['short'] == 1 and 'missing from its case' in st['message']


# ── #15 Bulk undo ────────────────────────────────────────────────────────────

def test_bulk_check_out_undo(app, admin, alice, tape):
    ev = mk_event('Gig')
    bid = bulk_out(alice, ev, tape, 3).get_json()['checkout']['id']
    assert admin.post(f'/equipment/checkout/bulk/{bid}/undo').status_code == 409        # not theirs
    r = alice.post(f'/equipment/checkout/bulk/{bid}/undo')
    assert r.status_code == 200 and BulkCheckout.query.count() == 0
    bid = bulk_out(alice, ev, tape, 3).get_json()['checkout']['id']
    alice.post(f'/equipment/checkout/bulk/{bid}/return', json={'quantity': 1})
    assert alice.post(f'/equipment/checkout/bulk/{bid}/undo').status_code == 409          # some came back


# ── #16 Owned can't go below what's out ──────────────────────────────────────

def test_owned_count_cant_go_below_what_is_out(app, admin, alice, tape):
    ev = mk_event('Gig')
    bulk_out(alice, ev, tape, 6)
    r = admin.put(f'/equipment/update/{tape}', json={'quantity_owned': 5})
    assert r.status_code == 409 and db.session.get(Equipment, tape).quantity_owned == 10
    assert admin.put(f'/equipment/update/{tape}', json={'quantity_owned': 6}).status_code == 200


# ── #17 / #21 Consumables undo and amounts ───────────────────────────────────

def test_admin_undo_of_old_change_leaves_a_record(app, admin, alice):
    cid = admin.post('/consumables/add', json={'name': 'AA', 'quantity': 10}).get_json()['id']
    mid = alice.post(f'/consumables/{cid}/use', json={'amount': 3}).get_json()['movement']['id']
    m = db.session.get(ConsumableMovement, mid)
    m.created_at -= timedelta(hours=2)
    db.session.commit()
    assert alice.post(f'/consumables/movement/{mid}/undo').status_code == 409             # too late for crew
    r = admin.post(f'/consumables/movement/{mid}/undo')
    assert r.status_code == 200 and r.get_json()['item']['quantity'] == 10
    kinds = [x.kind for x in ConsumableMovement.query.order_by(ConsumableMovement.id)]
    assert kinds == ['count', 'use', 'correction']
    assert 'Undid alice' in ConsumableMovement.query.filter_by(kind='correction').one().note
    # Your own fresh change still just disappears
    mid = alice.post(f'/consumables/{cid}/use', json={'amount': 1}).get_json()['movement']['id']
    assert alice.post(f'/consumables/movement/{mid}/undo').status_code == 200
    assert db.session.get(ConsumableMovement, mid) is None


@pytest.mark.parametrize('amount', [2.5, '2.5', 'two'])
def test_consumable_amount_must_be_whole(app, admin, amount):
    cid = admin.post('/consumables/add', json={'name': 'AA', 'quantity': 10}).get_json()['id']
    assert admin.post(f'/consumables/{cid}/use', json={'amount': amount}).status_code == 400
    assert db.session.get(Consumable, cid).quantity == 10
    assert admin.post(f'/consumables/{cid}/use', json={'amount': 2.0}).status_code == 200


# ── #18 Event pack PDF ───────────────────────────────────────────────────────

def test_event_pack_has_gear(app, alice, mic, tape):
    from services.report_service import _gear, PACK_PARTS
    ev = mk_event('Gig')
    line(alice, mic, ev, 2)
    scan(alice, ev, 'MIC-01')
    bulk_out(alice, ev, tape, 3)
    assert 'gear' in PACK_PARTS
    text = repr(_gear(db.session.get(Event, ev)))
    assert 'MIC-01' in text and '3 × Gaffer tape' in text and 'Still out' in text
    r = alice.get(f'/events/{ev}/export-pdf?parts=gear')
    assert r.status_code == 200 and r.data[:4] == b'%PDF'


# ── #19 Out counts include counted gear ──────────────────────────────────────

def test_event_out_counts_include_bulk(app, alice, mic, tape):
    from routes.unit_tracking import _open_counts
    ev = mk_event('Gig')
    scan(alice, ev, 'MIC-01')
    bulk_out(alice, ev, tape, 5)
    assert _open_counts()[ev] == 6


# ── #20 Fix after the fault in the timeline ──────────────────────────────────

def test_fault_fix_sorts_after_the_fault(app, admin, alice, mic):
    u = tag('MIC-01')
    alice.post(f'/equipment/unit/{u.id}/fault', json={'summary': 'crackles', 'severity': 'major'})
    f = FaultReport.query.one()
    assert admin.post(f'/equipment/fault/{f.id}/resolve', json={'outcome': 'available', 'note': 'resoldered'}).status_code == 200
    kinds = [t['kind'] for t in alice.get(f'/equipment/unit/{u.id}/history').get_json()['timeline']]
    assert kinds.index('maintenance') < kinds.index('fault')          # newest first: the fix is above the fault


# ── #22 One warning line per message on a case scan ──────────────────────────

def test_case_scan_merges_repeated_warnings(app, alice, kit):
    ev = mk_event('Gig')
    j = scan(alice, ev, 'RC-01').get_json()
    msgs = [w['message'] for w in j['warnings']]
    assert len(msgs) == len(set(msgs))
    assert any('DI box is not on the pick list' in m and '×2' in m for m in msgs)


# ── #23 – #26 CSV import and export ──────────────────────────────────────────

def upload(c, text, name='gear.csv'):
    data = text.encode('utf-8') if isinstance(text, str) else text
    return c.post('/equipment/import-csv', data={'file': (io.BytesIO(data), name)},
                  content_type='multipart/form-data')


def test_csv_from_excel_with_bom_and_semicolons(app, admin):
    j = upload(admin, '﻿barcode,name\nBOM1,Excel BOM row\n').get_json()
    assert j['imported'] == 1 and Equipment.query.filter_by(barcode='BOM1').one()
    j = upload(admin, 'barcode;name;quantity_owned\nEU1;Euro row;4\n').get_json()
    assert j['imported'] == 1 and Equipment.query.filter_by(barcode='EU1').one().quantity_owned == 4
    r = upload(admin, 'code,title\nX,Y\n')
    assert r.status_code == 400 and 'barcode' in r.get_json()['error']


def test_csv_bad_quantities_are_reported_not_changed(app, admin):
    j = upload(admin, 'barcode,name,quantity_owned,tracking\nA,Tape,6 rolls,\nB,B,-4,\nC,C,0,\nD,D,600,individual\n').get_json()
    by = {r['code']: r for r in j['rows']}
    assert by['A']['outcome'] == 'error' and 'whole number' in by['A']['message']
    assert by['B']['outcome'] == 'error'
    assert by['C']['outcome'] == 'added' and Equipment.query.filter_by(barcode='C').one().quantity_owned == 0
    assert by['D']['outcome'] == 'error' and '500' in by['D']['message']
    assert j['failed'] == 3 and len(j['errors']) == 3
    assert Equipment.query.filter(Equipment.barcode.in_(['A', 'B', 'D'])).count() == 0


def test_csv_updates_existing_rows_and_says_why_it_skipped(app, admin, mic, tape):
    j = upload(admin, 'barcode,name,quantity_owned\nTAPE,Gaffer tape,99\nMIC-02,Clash,1\n,No code,1\nTAPE,Twice,3\n').get_json()
    by = [(r['code'], r['outcome']) for r in j['rows']]
    assert ('TAPE', 'updated') in by and db.session.get(Equipment, tape).quantity_owned == 99
    assert ('MIC-02', 'error') in by and ('', 'skipped') in by and ('TAPE', 'skipped') in by


def test_csv_export_is_a_backup_that_reimports_with_the_same_tags(app, admin, alice, kit):
    tag('DI-02').serial_number = 'SN-2'
    tag('DI-01').status = 'repair'
    db.session.commit()
    r = admin.get('/equipment/export.csv')
    text = r.data.decode('utf-8-sig')
    assert r.status_code == 200 and 'asset_tag' in text.splitlines()[0]
    assert 'DI-02' in text and 'SN-2' in text and 'RC-01' in text
    # Wipe it all and bring it back from the file
    for e in Equipment.query.all():
        db.session.delete(e)
    db.session.commit()
    j = upload(admin, r.data).get_json()
    assert j['failed'] == 0, j['errors']
    assert tag('DI-02').serial_number == 'SN-2' and tag('DI-01').status == 'repair'
    assert tag('DI-02').case_link.case.asset_tag == 'RC-01' and tag('RC-01').is_case
    assert sorted(u.asset_tag for u in EquipmentUnit.query) == ['DI-01', 'DI-02', 'RC-01']


# ── #27 Shelf labels on the scanner ──────────────────────────────────────────

def test_scanner_recognises_shelf_labels(app, admin, alice):
    cid = admin.post('/consumables/add', json={'name': 'Spike tape', 'quantity': 5}).get_json()['id']
    ev = mk_event('Gig')
    r = scan(alice, ev, f'http://localhost/consumables/{cid}')
    assert r.status_code == 409 and r.get_json()['conflict'] == 'consumable'
    assert r.get_json()['consumable']['name'] == 'Spike tape'
    assert alice.post('/api/scan', json={'code': f'/consumables/{cid}'}).get_json()['kind'] == 'consumable'


def test_kiosk_can_use_a_shelf_item(app, admin, alice):
    from tests.test_scan_station import paired_device, badge_for
    cid = admin.post('/consumables/add', json={'name': 'Spike tape', 'quantity': 5}).get_json()['id']
    dev, _ = paired_device(app, admin)
    dev.post('/station/api/identify', json={'badge': badge_for(alice)})
    r = dev.post(f'/station/api/consumable/{cid}/use', json={'amount': 1})
    assert r.status_code == 200 and r.get_json()['item']['quantity'] == 4
    assert ConsumableMovement.query.filter_by(kind='use').one().by_username == 'alice'
    mid = r.get_json()['movement']['id']
    assert dev.post(f'/station/api/consumable/undo/{mid}').status_code == 200


# ── Phone crew #1 / #2 Counted gear scanned again comes back ─────────────────

def test_box_label_scanned_again_offers_to_bring_it_back(app, alice, tape):
    ev = mk_event('Gig')
    r = scan(alice, ev, 'TAPE')
    assert r.get_json()['conflict'] == 'choose_quantity' and r.get_json()['suggest'] == 'out'
    bulk_out(alice, ev, tape, 4)
    j = scan(alice, ev, 'TAPE').get_json()
    assert j['suggest'] == 'return' and j['can_return'] == 4 and j['out_here'] == 4
    r = alice.post('/equipment/checkout/bulk/return', json={'event_id': ev, 'equipment_id': tape, 'quantity': 3})
    assert r.status_code == 200 and BulkCheckout.query.one().outstanding == 1
    assert alice.post('/equipment/checkout/bulk/return',
                      json={'event_id': ev, 'equipment_id': tape, 'quantity': 5}).status_code == 400
    # With no event chosen ("bring gear back"), it comes back from wherever it went
    r = alice.post('/equipment/checkout/bulk/return', json={'equipment_id': tape, 'quantity': 1})
    assert r.status_code == 200 and BulkCheckout.query.one().returned_at is not None
    assert scan(alice, None, 'TAPE', mode='return').get_json()['can_return'] == 0


def test_offline_queue_answers_questions_instead_of_dropping_them(app, alice):
    page = open(os.path.join(os.path.dirname(__file__), '..', 'templates', 'crew', 'unit_checkout.html')).read()
    assert 'answerSaved' in page and "'choose_quantity'" in page


# ── Phone crew #13 A minor fault leaves the item in use ──────────────────────

def test_minor_fault_is_logged_without_taking_it_out_of_use(app, admin, alice, mic):
    ev = mk_event('Gig')
    scan(alice, ev, 'MIC-01')
    u = tag('MIC-01')
    r = alice.post(f'/equipment/unit/{u.id}/fault', json={'summary': 'scuffed grille', 'severity': 'minor'})
    j = r.get_json()
    assert r.status_code == 200 and j['quarantine'] is None
    u = tag('MIC-01')
    assert u.status == 'available' and u.open_checkout is not None
    assert FaultReport.query.one().is_open if hasattr(FaultReport, 'is_open') else FaultReport.query.one().resolved_at is None
    tl = alice.get(f'/equipment/unit/{u.id}/history').get_json()['timeline']
    assert any(t['kind'] == 'fault' and 'still in use' in t['title'] for t in tl)
    # An admin can still resolve it
    f = FaultReport.query.one()
    assert admin.post(f'/equipment/fault/{f.id}/resolve', json={'note': 'fine'}).status_code == 200
    # A "not usable" one does take it out of use
    r = alice.post(f'/equipment/unit/{tag("MIC-02").id}/fault', json={'summary': 'dead', 'severity': 'major'})
    assert r.get_json()['quarantine'] is not None and tag('MIC-02').status == 'quarantined'


# ── Phone crew #15 Consumables buttons say what they do ──────────────────────

def test_consumable_buttons_say_what_they_do(app, admin):
    admin.post('/consumables/add', json={'name': 'AA', 'quantity': 10, 'low_threshold': 4})
    page = admin.get('/consumables').get_data(as_text=True)
    assert 'Take 1' in page and 'Put 1 back' in page and '>Quick<' not in page and 'Alert at' not in page


# ── Migration ────────────────────────────────────────────────────────────────

def test_migration_makes_checkouts_outlive_events(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine, inspect, text
    import schema_migrations as sm
    path = tmp_path / 'crew.db'
    eng = create_engine(f'sqlite:///{path}')
    db.metadata.create_all(eng)
    with eng.begin() as c:
        # The old shape: event_id NOT NULL, no event_title
        c.execute(text('DROP TABLE unit_checkout'))
        c.execute(text('CREATE TABLE unit_checkout (id INTEGER PRIMARY KEY, unit_id INTEGER NOT NULL, '
                       'event_id INTEGER NOT NULL REFERENCES event(id) ON DELETE CASCADE, checked_out_by VARCHAR(80), '
                       'checked_out_at DATETIME NOT NULL, returned_by VARCHAR(80), returned_at DATETIME, notes TEXT)'))
        c.execute(text('CREATE INDEX ix_unit_checkout_unit_id ON unit_checkout (unit_id)'))
        c.execute(text("INSERT INTO event (id, title, event_date) VALUES (7, 'Spring Musical', '2026-03-01 19:00:00')"))
        c.execute(text("INSERT INTO unit_checkout (id, unit_id, event_id, checked_out_at) VALUES (1, 3, 7, '2026-03-01 18:00:00')"))
        c.execute(text("INSERT INTO pick_list_item (id, item_name, quantity, event_id) VALUES (1, 'x', 'abc', 7), (2, 'y', -3, 7), (3, 'z', 4, 7)"))
    sm.upgrade(eng, db.metadata, backup=False)
    cols = {c['name']: c for c in inspect(eng).get_columns('unit_checkout')}
    assert cols['event_id']['nullable'] and 'event_title' in cols and 'moved_from_id' in cols
    with eng.connect() as c:
        assert c.execute(text('SELECT event_title FROM unit_checkout')).scalar() == 'Spring Musical'
        assert [r[0] for r in c.execute(text('SELECT quantity FROM pick_list_item ORDER BY id'))] == [1, 1, 4]
    sm.upgrade(eng, db.metadata, backup=False)                 # a second run changes nothing
    con = sqlite3.connect(path)
    assert con.execute('SELECT COUNT(*) FROM unit_checkout').fetchone()[0] == 1
