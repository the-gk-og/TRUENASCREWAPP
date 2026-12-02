"""Fixes from the security QC report (qc/fixed-security.md). Run: pytest tests/test_security_fixes.py"""
from datetime import datetime, timedelta

import pytest

from extensions import db
from models import CrewAssignment, CrewRunItem, ShiftNote, StationBadge, User
from services.security.rate_limiter import rate_limiter
from tests.test_events import app, admin, alice, client_for, uid, mk   # noqa: F401  (fixtures)


@pytest.fixture()
def bob(app): return client_for(app, 'bob')


# --- 1. /crew/assign and /crew/remove --------------------------------------------------------

def test_crew_cannot_assign_or_remove_people_on_someone_elses_event(app, admin, alice):
    eid = mk(admin)
    assert alice.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob', 'role': 'pwned'}).status_code == 403
    assert CrewAssignment.query.filter_by(event_id=eid).count() == 0

    r = admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob', 'role': 'Sound'})
    assert r.status_code == 200
    aid = r.get_json()['id']
    assert alice.delete(f'/crew/remove/{aid}').status_code == 403
    assert db.session.get(CrewAssignment, aid) is not None
    assert alice.post('/crew/resend-notification', json={'assignment_id': aid, 'event_id': eid}).status_code == 403


def test_crew_assign_validates_its_body(app, admin):
    eid = mk(admin)
    assert admin.post('/crew/assign', data='nope', content_type='application/json').status_code == 400
    assert admin.post('/crew/assign', json={'crew_member': 'bob'}).status_code == 400          # was a 500
    assert admin.post('/crew/assign', json={'event_id': 'x', 'crew_member': 'bob'}).status_code == 400
    assert admin.post('/crew/assign', json={'event_id': 999999, 'crew_member': 'bob'}).status_code == 404
    assert admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'nobody'}).status_code == 400
    assert admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob', 'role': 'x' * 101}).status_code == 400
    assert admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob'}).status_code == 200
    assert admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob'}).status_code == 400  # already on it


def test_people_can_remove_themselves_and_organisers_their_crew(app, admin, alice, bob):
    eid = mk(admin)
    aid = admin.post('/crew/assign', json={'event_id': eid, 'crew_member': 'bob'}).get_json()['id']
    assert bob.delete(f'/crew/remove/{aid}').status_code == 200

    mine = mk(alice)                                   # alice created this one, so she organises it
    aid = alice.post('/crew/assign', json={'event_id': mine, 'crew_member': 'bob'}).get_json()['id']
    assert alice.delete(f'/crew/remove/{aid}').status_code == 200


# --- 2. CSRF: Origin / Referer check ---------------------------------------------------------

def test_forged_form_post_from_another_site_is_rejected(app, alice):
    for headers in ({'Origin': 'https://evil.example'},
                    {'Origin': 'http://other-tenant.localhost'},           # a sibling subdomain
                    {'Origin': 'null'},
                    {'Referer': 'https://evil.example/page'},              # no Origin: Referer decides
                    {'Sec-Fetch-Site': 'same-site'}):                      # no Origin or Referer
        r = alice.post('/station/forget', data={'x': '1'}, headers=headers)
        assert r.status_code == 403, headers
        assert r.get_json()['error'] == 'Cross-site request blocked'


def test_the_apps_own_requests_are_accepted(app, admin):
    same = {'Origin': 'http://localhost'}
    assert admin.post('/events/add', json={'title': 'Show', 'event_date': '2026-11-10T18:00'},
                      headers=same).status_code == 200
    assert admin.post('/events/add', json={'title': 'Show', 'event_date': '2026-11-10T18:00'},
                      headers={'Referer': 'http://localhost/events'}).status_code == 200
    assert admin.post('/events/add', json={'title': 'Show', 'event_date': '2026-11-10T18:00'},
                      headers={'Sec-Fetch-Site': 'same-origin'}).status_code == 200
    # GETs are never blocked, whatever the origin (links from other sites, calendar apps)
    assert admin.get('/events', headers={'Origin': 'https://evil.example'}).status_code == 200


def test_support_login_is_not_blocked_by_the_origin_check(app):
    r = app.test_client().post('/support/login', data={'token': 'x'},
                               headers={'Origin': 'https://backend.showwise.app'})
    assert r.status_code != 403 or b'Cross-site' not in r.data          # 404 when support access is off


# --- 3. Rate limits -------------------------------------------------------------------------

def test_search_and_pdf_limits_kick_in_per_user(app, admin, alice, monkeypatch):
    from services.security import rate_limiter as rl
    monkeypatch.setitem(rl.LIMITS, 'unit_tracking.global_search', (3, 60))
    monkeypatch.setitem(rl.LIMITS, 'events.export_event_pdf', (2, 60))
    rate_limiter.reset()
    for _ in range(3):
        assert alice.get('/api/search?q=mic').status_code == 200
    r = alice.get('/api/search?q=mic')
    assert r.status_code == 429 and int(r.headers['Retry-After']) >= 1
    assert r.get_json()['code'] == 'rate_limited'
    assert admin.get('/api/search?q=mic').status_code == 200          # someone else isn't affected

    eid = mk(admin)
    assert alice.get(f'/events/{eid}/export-pdf').status_code == 200
    assert alice.get(f'/events/{eid}/export-pdf').status_code == 200
    assert alice.get(f'/events/{eid}/export-pdf').status_code == 429


def test_every_limited_endpoint_exists(app):
    from services.security.rate_limiter import LIMITS
    endpoints = {r.endpoint for r in app.url_map.iter_rules()}
    assert set(LIMITS) <= endpoints, set(LIMITS) - endpoints


# --- 4. Scan-station PIN lockout ------------------------------------------------------------

def test_pin_lockout_escalates_and_failures_are_logged(app, admin, alice, caplog):
    from routes import scan_station as ss
    from tests.test_scan_station import paired_device
    assert ss.pin_lock_for(4) is None
    assert ss.pin_lock_for(5) == timedelta(minutes=5)
    assert ss.pin_lock_for(10) == timedelta(minutes=10)
    assert ss.pin_lock_for(15) == timedelta(minutes=20)
    assert ss.pin_lock_for(500) == ss.PIN_LOCK_MAX

    dev, _ = paired_device(app, admin)
    assert alice.post('/settings/scan-badge/pin', json={'pin': '4827'}).status_code == 200
    a = uid('alice')
    b = StationBadge.query.filter_by(user_id=a).one()
    for round_ in (1, 2):
        for _ in range(ss.PIN_MAX_FAILS):
            assert dev.post('/station/api/identify', json={'user_id': a, 'pin': '0000'}).status_code == 401
        db.session.refresh(b)
        left = b.locked_until - datetime.utcnow()
        assert left > ss.PIN_LOCK * round_ - timedelta(seconds=30)       # 5 min, then 10 min
        assert dev.post('/station/api/identify', json={'user_id': a, 'pin': '4827'}).status_code == 423
        b.locked_until = datetime.utcnow() - timedelta(seconds=1)       # wait it out
        db.session.commit()
    assert b.pin_failures == 10                                          # the count did not reset
    assert 'Wrong PIN for alice' in caplog.text

    from tests.test_scan_station import badge_for
    badge = badge_for(alice)
    assert dev.post('/station/api/identify', json={'badge': badge}).status_code == 200
    db.session.refresh(b)
    assert b.pin_failures == 0 and b.locked_until is None                # a badge sign-in clears it


# --- 5. Shift notes and tasks ---------------------------------------------------------------

def _shift_for(admin, eid, who, notes=''):
    r = admin.post(f'/events/{eid}/team/add', json={'user_id': uid(who), 'role': 'Sound', 'notes': notes})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['shift']['shift_id']


def test_shift_notes_and_tasks_only_from_admins_or_people_on_the_shift(app, admin, alice, bob):
    eid = mk(admin)
    sid = _shift_for(admin, eid, 'bob')
    assert alice.post(f'/shifts/{sid}/notes', json={'content': 'hi'}).status_code == 403
    assert alice.get(f'/shifts/{sid}/notes').status_code == 403
    assert alice.post(f'/shifts/{sid}/tasks', json={'title': 'x'}).status_code == 403
    assert alice.get(f'/shifts/{sid}/tasks').status_code == 403
    assert ShiftNote.query.count() == 0

    assert bob.post(f'/shifts/{sid}/notes', json={'content': 'ok'}).status_code == 200
    assert bob.get(f'/shifts/{sid}/notes').status_code == 200
    assert admin.post(f'/shifts/{sid}/tasks', json={'title': 'Patch', 'assigned_to': 'bob'}).status_code == 200
    assert admin.post(f'/shifts/{sid}/tasks', json={'title': 'Patch', 'assigned_to': 'alice'}).status_code == 400
    assert bob.post(f'/shifts/{sid}/notes', json={'content': 'x' * 5001}).status_code == 400


def test_shift_assignment_notes_hidden_from_other_crew(app, admin, alice, bob):
    eid = mk(admin)
    _shift_for(admin, eid, 'bob', notes='Parent says anxiety - keep off fly rail')
    admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'role': 'Lights'})
    assert 'fly rail' not in alice.get(f'/events/{eid}').get_data(as_text=True)
    assert 'fly rail' in bob.get(f'/events/{eid}').get_data(as_text=True)
    assert 'fly rail' in admin.get(f'/events/{eid}').get_data(as_text=True)


# --- 6. Running-order restore ---------------------------------------------------------------

def test_restore_clips_text_and_ignores_forged_times(app, admin):
    eid = mk(admin)
    item = {'title': 'big', 'notes': 'A' * 100_000, 'performers': 'P' * 100_000, 'equipment': 'E' * 100_000,
            'description': 'D' * 100_000, 'started_at': '2020-01-01T00:00', 'ended_at': '2020-01-01T00:05',
            'songs': [{'title': f's{i}', 'started_at': '2099-01-01T00:00'} for i in range(500)]}
    r = admin.post(f'/events/{eid}/crew-run/restore', json={'item': item})
    assert r.status_code == 200, r.get_json()
    row = CrewRunItem.query.filter_by(event_id=eid, parent_id=None).one()
    assert len(row.notes) == len(row.performers) == len(row.equipment) == len(row.description) == 5000
    assert row.started_at is None and row.ended_at is None                # before the event existed
    songs = CrewRunItem.query.filter_by(parent_id=row.id).all()
    assert len(songs) == 100 and all(s.started_at is None for s in songs)  # in the future


def test_restore_keeps_real_recorded_times(app, admin):
    eid = mk(admin)
    start = datetime.now().replace(microsecond=0) - timedelta(minutes=10)
    item = {'title': 'Act', 'started_at': start.isoformat(), 'ended_at': (start + timedelta(minutes=4)).isoformat()}
    assert admin.post(f'/events/{eid}/crew-run/restore', json={'item': item}).status_code == 200
    row = CrewRunItem.query.filter_by(event_id=eid).one()
    assert row.started_at == start and row.ended_at == start + timedelta(minutes=4)
    # an end before the start is dropped, the start kept
    item = {'title': 'Act 2', 'started_at': start.isoformat(), 'ended_at': (start - timedelta(minutes=4)).isoformat()}
    admin.post(f'/events/{eid}/crew-run/restore', json={'item': item})
    row = CrewRunItem.query.filter_by(event_id=eid, title='Act 2').one()
    assert row.started_at == start and row.ended_at is None
