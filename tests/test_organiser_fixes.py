"""Fixes from the organiser QC pass (qc/organiser.md): moving events, add-all, templates, imports."""
from datetime import datetime

from extensions import db
from models import (Event, EventSchedule, EventTime, Shift, ShiftAssignment, EventTask, User)
from tests.test_events import app, admin, alice, client_for, uid, mk   # noqa: F401  (fixtures)


def _show(admin, people=True):
    """A show on 10 Nov 18:00-22:00 with Bump-in, a schedule item, a task and (optionally) Alice on a shift."""
    eid = mk(admin, title='Spring musical',
             times=[{'label': 'Bump-in', 'start': '2026-11-10T14:00', 'end': '2026-11-10T17:00'}])
    admin.post(f'/events/{eid}/schedule/add', json={'title': 'Doors', 'scheduled_time': '2026-11-10T17:30'})
    if people:
        r = admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'role': 'Sound',
                                                        'start': '2026-11-10T16:00', 'end': '2026-11-10T22:30'})
        assert r.status_code == 200, r.get_json()
    db.session.add(EventTask(event_id=eid, title='Ring mics', created_by='boss', due_date=datetime(2026, 11, 10, 17)))
    db.session.commit()
    return eid


def _edit_body(eid, start, end, **kw):
    ev = db.session.get(Event, eid)
    body = {'title': ev.title, 'event_date': start, 'event_end_date': end,
            'times': [{'label': t.label, 'start': t.start_time.isoformat(timespec='minutes'),
                       'end': t.end_time.isoformat(timespec='minutes')} for t in ev.times]}
    body.update(kw)
    return body


def test_edit_move_asks_first_when_people_are_on_shifts(app, admin, monkeypatch):
    from services import push_service
    pushed = []
    monkeypatch.setattr(push_service, 'send_to_user', lambda *a, **k: pushed.append(a) or 1)
    eid = _show(admin)
    r = admin.put(f'/events/{eid}/edit', json=_edit_body(eid, '2026-11-17T18:00', '2026-11-17T22:00'))
    assert r.status_code == 409 and r.get_json()['move_choice'] and r.get_json()['people'] == 1
    assert db.session.get(Event, eid).event_date == datetime(2026, 11, 10, 18)     # nothing changed yet

    r = admin.put(f'/events/{eid}/edit', json=_edit_body(eid, '2026-11-17T18:00', '2026-11-17T22:00', move='all'))
    assert r.status_code == 200, r.get_json()
    db.session.expire_all()
    assert EventTime.query.filter_by(event_id=eid).one().start_time == datetime(2026, 11, 17, 14)
    assert EventSchedule.query.filter_by(event_id=eid).one().scheduled_time == datetime(2026, 11, 17, 17, 30)
    s = Shift.query.filter_by(event_id=eid).one()
    assert (s.shift_date, s.shift_end_date) == (datetime(2026, 11, 17, 16), datetime(2026, 11, 17, 22, 30))
    assert EventTask.query.filter_by(event_id=eid).one().due_date == datetime(2026, 11, 17, 17)
    assert r.get_json()['moved_shifts'] == 1
    assert pushed[-1][0] == uid('alice') and 'Call time changed' in pushed[-1][2]


def test_edit_move_just_the_event(app, admin):
    eid = _show(admin)
    r = admin.put(f'/events/{eid}/edit', json=_edit_body(eid, '2026-11-17T18:00', '2026-11-17T22:00', move='event'))
    assert r.status_code == 200
    db.session.expire_all()
    assert db.session.get(Event, eid).event_date == datetime(2026, 11, 17, 18)
    assert Shift.query.filter_by(event_id=eid).one().shift_date == datetime(2026, 11, 10, 16)
    assert EventTime.query.filter_by(event_id=eid).one().start_time == datetime(2026, 11, 10, 14)


def test_edit_move_without_people_moves_everything_and_keeps_a_changed_time(app, admin):
    eid = _show(admin, people=False)
    body = _edit_body(eid, '2026-11-12T18:00', '2026-11-12T22:00')
    body['times'].append({'label': 'Show 2', 'start': '2026-11-13T19:00', 'end': '2026-11-13T21:00'})
    r = admin.put(f'/events/{eid}/edit', json=body)
    assert r.status_code == 200, r.get_json()
    db.session.expire_all()
    got = {t.label: t.start_time for t in EventTime.query.filter_by(event_id=eid)}
    assert got == {'Bump-in': datetime(2026, 11, 12, 14), 'Show 2': datetime(2026, 11, 13, 19)}
    assert EventSchedule.query.filter_by(event_id=eid).one().scheduled_time == datetime(2026, 11, 12, 17, 30)


def test_edit_without_date_change_never_asks(app, admin):
    eid = _show(admin)
    r = admin.put(f'/events/{eid}/edit', json={'title': 'Renamed', 'location': 'Hall'})
    assert r.status_code == 200


def test_calendar_drag_moves_shifts_and_reports_clashes(app, admin):
    eid = _show(admin)
    other = mk(admin, title='Assembly', event_date='2026-11-11T17:00', event_end_date='2026-11-11T19:00')
    admin.post(f'/events/{other}/team/add', json={'user_id': uid('alice')})
    r = admin.put(f'/events/{eid}/move', json={'event_date': '2026-11-11T18:00', 'event_end_date': '2026-11-11T22:00'})
    assert r.status_code == 409 and r.get_json()['move_choice']
    r = admin.put(f'/events/{eid}/move', json={'event_date': '2026-11-11T18:00',
                                               'event_end_date': '2026-11-11T22:00', 'move': 'all'})
    assert r.status_code == 200
    j = r.get_json()
    assert j['moved_shifts'] == 1 and j['clashes'][0]['user_id'] == uid('alice')
    db.session.expire_all()
    assert Shift.query.filter_by(event_id=eid).one().shift_date == datetime(2026, 11, 11, 16)
    # resizing (same start) never asks
    r = admin.put(f'/events/{eid}/move', json={'event_date': '2026-11-11T18:00', 'event_end_date': '2026-11-11T23:00'})
    assert r.status_code == 200


def test_series_edit_moves_each_members_schedule(app, admin):
    r = admin.post('/events/add', json={'title': 'Rehearsal', 'event_date': '2026-11-02T16:00',
                                        'event_end_date': '2026-11-02T18:00',
                                        'recurrence': {'pattern': 'weekly', 'count': 3}})
    ids = [e.id for e in Event.query.order_by(Event.event_date)]
    for i in ids:
        ev = db.session.get(Event, i)
        admin.post(f'/events/{i}/schedule/add', json={'title': 'Warm-up',
                                                      'scheduled_time': ev.event_date.isoformat(timespec='minutes')})
    r = admin.put(f'/events/{ids[0]}/edit', json={'title': 'Rehearsal', 'event_date': '2026-11-02T17:00',
                                                  'event_end_date': '2026-11-02T19:00', 'scope': 'all'})
    assert r.status_code == 200, r.get_json()
    db.session.expire_all()
    assert [s.scheduled_time.hour for s in EventSchedule.query.order_by(EventSchedule.scheduled_time)] == [17, 17, 17]


def test_duplicate_copies_roles_as_open_shifts(app, admin):
    eid = _show(admin)
    r = admin.post(f'/events/{eid}/duplicate', json={'event_date': '2026-11-24T18:00'})
    new = r.get_json()['id']
    s = Shift.query.filter_by(event_id=new).one()
    assert s.is_open and s.role == 'Sound' and not s.assignments
    assert s.shift_date == datetime(2026, 11, 24, 16)


# --- Add all crew / templates with people: same checks as adding by hand -------------------------

def _fly_skill(signed_until=None):
    from datetime import date
    from models_training import Skill, SkillSignoff, RoleSkillRequirement
    sk = Skill(name='Fly system', validity_months=12)
    db.session.add(sk)
    db.session.flush()
    db.session.add(RoleSkillRequirement(role='Fly Op', skill_id=sk.id))
    if signed_until:
        db.session.add(SkillSignoff(user_id=uid('alice'), skill_id=sk.id, signed_by='boss',
                                    signed_at=date(2026, 1, 1), expires_at=signed_until))
    db.session.commit()
    return sk


def test_add_all_skips_clashes_and_admins_and_lists_them(app, admin):
    db.session.add(User(username='carol', user_role='crew', email='c@x.test'))
    db.session.commit()
    show = mk(admin, title='Musical', event_date='2026-11-10T17:00', event_end_date='2026-11-10T22:30')
    admin.post(f'/events/{show}/team/add', json={'user_id': uid('alice')})
    check = mk(admin, title='Sound check', event_date='2026-11-10T18:00', event_end_date='2026-11-10T20:00')
    r = admin.post(f'/events/{check}/team/add-all')
    j = r.get_json()
    assert r.status_code == 200 and j['added'] == 2                    # bob, carol
    assert [(x['name'], x['clash']) for x in j['skipped']] == [('alice', True)]
    people = {a.user.username for s in db.session.get(Event, check).shifts for a in s.assignments}
    assert people == {'bob', 'carol'}                                  # no admin, no double booking
    assert admin.post(f'/events/{check}/team/add-all').get_json()['added'] == 0   # second press: nobody new


def test_crew_assign_all_uses_the_same_checks(app, admin):
    show = mk(admin, title='Musical', event_date='2026-11-10T17:00', event_end_date='2026-11-10T22:30')
    admin.post(f'/events/{show}/team/add', json={'user_id': uid('alice')})
    check = mk(admin, title='Sound check', event_date='2026-11-10T18:00', event_end_date='2026-11-10T20:00')
    j = admin.post('/crew/assign-all', json={'event_id': check}).get_json()
    assert j['added'] == 1 and j['skipped'][0]['name'] == 'alice'


def test_template_with_people_skips_clashes_and_expired_signoffs(app, admin):
    from datetime import date
    _fly_skill(signed_until=date(2027, 12, 1))
    eid = mk(admin, title='Musical', event_date='2027-03-26T18:00', event_end_date='2027-03-26T22:00')
    r = admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'role': 'Fly Op'})
    assert r.status_code == 200, r.get_json()
    admin.post(f'/events/{eid}/team/add', json={'user_id': uid('bob'), 'role': 'Sound'})
    tid = admin.post(f'/events/{eid}/save-template', json={'name': 'Musical', 'parts': ['shifts'],
                                                           'people': True}).get_json()['template']['id']
    # Same night: both clash
    r = admin.post('/events/add', json={'title': 'Encore', 'event_date': '2027-03-26T19:00', 'template_id': tid})
    j = r.get_json()
    assert sorted(x['name'] for x in j['skipped']) == ['alice', 'bob']
    shifts = Shift.query.filter_by(event_id=j['id']).all()
    assert len(shifts) == 2 and all(s.is_open and not s.assignments for s in shifts)
    # A year later: Alice's Fly sign-off has expired, Bob is fine
    j = admin.post('/events/add', json={'title': '2028 encore', 'event_date': '2028-03-10T18:00',
                                        'template_id': tid}).get_json()
    assert [(x['name'], x['reason']) for x in j['skipped']] == [('alice', 'Not signed off: Fly system')]
    got = {s.role: [a.user.username for a in s.assignments] for s in Shift.query.filter_by(event_id=j['id'])}
    assert got == {'Fly Op': [], 'Sound': ['bob']}


# --- PDFs ----------------------------------------------------------------------------------------

def test_call_sheet_reply_column_is_readable(app, admin):
    from reportlab.lib.units import mm
    from services.report_service import _callsheet
    eid = mk(admin, title='Two nights', event_date='2027-03-26T18:00', event_end_date='2027-03-27T22:00')
    admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'start': '2027-03-26T09:00',
                                                'end': '2027-03-26T12:00'})
    admin.post(f'/events/{eid}/team/add', json={'user_id': uid('bob'), 'start': '2027-03-27T10:30',
                                                'end': '2027-03-27T22:00'})
    table = _callsheet(db.session.get(Event, eid))[0]
    widths = table._colWidths
    assert widths[0] >= 56 * mm and widths[-1] >= 28 * mm
    assert abs(sum(widths) - (210 - 36) * mm) < 1
    assert admin.get(f'/events/{eid}/export-pdf?parts=callsheet').status_code == 200


def test_event_pack_uses_one_time_style(app, admin):
    from services.report_service import _overview
    eid = _show(admin)
    ev = db.session.get(Event, eid)
    text = ' '.join(str(c[1].text) for c in _overview(ev, ev.event_end_date)[0]._cellvalues)
    assert '2:00 pm' in text and 'PM' not in text


def test_weekly_series_skips_holidays(app, admin):
    r = admin.post('/events/add', json={
        'title': 'Band rehearsal', 'event_date': '2027-03-01T16:00', 'event_end_date': '2027-03-01T17:30',
        'recurrence': {'pattern': 'weekly', 'end_date': '2027-05-03',
                       'skip': '12/04/2027 - 25/04/2027\n2027-03-15'}})
    assert r.status_code == 200, r.get_json()
    days = [e.event_date.date().isoformat() for e in Event.query.order_by(Event.event_date)]
    assert '2027-03-15' not in days and '2027-04-12' not in days and '2027-04-19' not in days
    assert days[0] == '2027-03-01' and days[-1] == '2027-05-03' and len(days) == 7
    # a count counts the events made
    admin.post('/events/add', json={'title': 'Choir', 'event_date': '2027-03-02T16:00',
                                    'recurrence': {'pattern': 'weekly', 'count': 4, 'skip': '09/03/2027'}})
    choir = [e.event_date.day for e in Event.query.filter_by(title='Choir').order_by(Event.event_date)]
    assert choir == [2, 16, 23, 30]
    bad = admin.post('/events/add', json={'title': 'x', 'event_date': '2027-03-02T16:00',
                                          'recurrence': {'pattern': 'weekly', 'count': 4, 'skip': 'Easter'}})
    assert bad.status_code == 400 and 'Easter' in bad.get_json()['error']


def test_template_updated_at_is_venue_time(app, admin, monkeypatch):
    import time
    from services.event_templates import _venue
    monkeypatch.setenv('TZ', 'Australia/Sydney')
    time.tzset()
    try:
        assert _venue(datetime(2026, 12, 2, 14, 40)) == '2026-12-03T01:40'
    finally:
        monkeypatch.undo()
        time.tzset()
