"""Event templates: save an event as a template, start a new event from it, list / rename / delete."""
import json
from datetime import datetime

from extensions import db
from models import (Event, EventSchedule, EventTime, EventTemplate, Shift, ShiftAssignment, CrewRunItem,
                    PickListItem, PickListUnit, EventTask, Equipment, EquipmentUnit)
from services import running_order
from tests.test_events import app, admin, alice, client_for, uid, mk   # noqa: F401  (fixtures)

ALL = ['details', 'schedule', 'running_order', 'shifts', 'picklist', 'tasks']


def _concert(admin):
    """A school concert on 10 Nov 18:00-22:00 with every part filled in."""
    eid = mk(admin, title='Spring concert', location='Main hall', description='Bring **music stands**',
             times=[{'label': 'Bump-in', 'start': '2026-11-10T14:00', 'end': '2026-11-10T17:00'}])
    admin.post(f'/events/{eid}/schedule/add', json={'title': 'Doors', 'scheduled_time': '2026-11-10T17:30'})
    act = admin.post(f'/events/{eid}/crew-run/add', json={'title': 'Year 7 choir', 'duration': '10',
                                                          'performers': '7A, 7B', 'equipment': '4 vocal mics'})
    act_id = act.get_json().get('id') or CrewRunItem.query.filter_by(event_id=eid).first().id
    db.session.add(CrewRunItem(event_id=eid, parent_id=act_id, order_number=1, title='Shine', duration='4'))
    run = db.session.get(CrewRunItem, act_id)
    run.started_at = datetime(2026, 11, 10, 18, 5)       # actual times are never copied
    r = admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'role': 'Sound',
                                                    'start': '2026-11-10T16:00', 'end': '2026-11-10T22:30'})
    assert r.status_code == 200, r.get_json()
    eq = Equipment(name='Speaker case', category='Audio', barcode='SPK-CASE', tracking='individual')
    db.session.add(eq)
    db.session.flush()
    unit = EquipmentUnit(equipment_id=eq.id, asset_tag='CASE-1')
    db.session.add(unit)
    db.session.flush()
    item = PickListItem(event_id=eid, item_name='Speaker case', quantity=1, equipment_id=eq.id,
                        hold_from=datetime(2026, 11, 9, 9, 0))
    db.session.add(item)
    db.session.flush()
    db.session.add(PickListUnit(pick_list_item_id=item.id, unit_id=unit.id))
    shift = Shift.query.filter_by(event_id=eid).first()
    db.session.add(EventTask(event_id=eid, shift_id=shift.id, title='Ring test mics', created_by='boss',
                             due_date=datetime(2026, 11, 10, 17, 0), assigned_user_id=uid('alice')))
    db.session.commit()
    return eid, unit.id


def _save(admin, eid, **kw):
    body = {'name': 'School concert', 'parts': ALL}
    body.update(kw)
    r = admin.post(f'/events/{eid}/save-template', json=body)
    assert r.status_code == 200, r.get_json()
    return r.get_json()['template']['id']


def test_save_and_create_from_template(app, admin):
    eid, unit_id = _concert(admin)
    tid = _save(admin, eid)
    data = json.loads(db.session.get(EventTemplate, tid).data)
    assert data['schedule'][0]['at'] == -30                      # minutes from the start
    assert 'people' not in data['shifts'][0]                     # no named people unless asked

    r = admin.post('/events/add', json={'title': 'Winter concert', 'event_date': '2026-12-15T19:00',
                                        'event_end_date': '2026-12-15T23:00', 'template_id': tid})
    assert r.status_code == 200, r.get_json()
    new = db.session.get(Event, r.get_json()['id'])
    assert new.location == 'Main hall' and new.description == 'Bring **music stands**'
    assert EventSchedule.query.filter_by(event_id=new.id).one().scheduled_time == datetime(2026, 12, 15, 18, 30)
    t = EventTime.query.filter_by(event_id=new.id).one()
    assert (t.label, t.start_time) == ('Bump-in', datetime(2026, 12, 15, 15, 0))

    acts = running_order.tree(new.id)
    assert len(acts) == 1
    act, songs = acts[0]
    assert (act.title, act.duration, act.performers, act.equipment) == ('Year 7 choir', '10', '7A, 7B', '4 vocal mics')
    assert act.started_at is None and [s.title for s in songs] == ['Shine']

    shift = Shift.query.filter_by(event_id=new.id).one()
    assert shift.is_open and not shift.assignments and shift.role == 'Sound'
    assert (shift.shift_date, shift.shift_end_date) == (datetime(2026, 12, 15, 17, 0), datetime(2026, 12, 15, 23, 30))

    item = PickListItem.query.filter_by(event_id=new.id).one()
    assert item.hold_from == datetime(2026, 12, 14, 10, 0) and [u.id for u in item.units] == [unit_id]

    task = EventTask.query.filter_by(event_id=new.id).one()
    assert task.shift_id == shift.id and task.assigned_user_id is None
    assert task.due_date == datetime(2026, 12, 15, 18, 0) and not task.is_completed

    # the original is untouched and the event page shows the role still to fill
    assert len(ShiftAssignment.query.join(Shift).filter(Shift.event_id == eid).all()) == 1
    page = admin.get(f'/events/{new.id}').get_data(as_text=True)
    assert 'Roles still to fill (1)' in page


def test_keep_people_and_some_parts(app, admin):
    eid, _ = _concert(admin)
    tid = _save(admin, eid, parts=['shifts', 'tasks'], people=True)
    new_id = admin.post('/events/add', json={'title': 'Again', 'event_date': '2026-12-01T18:00',
                                             'template_id': tid}).get_json()['id']
    a = ShiftAssignment.query.join(Shift).filter(Shift.event_id == new_id).one()
    assert a.user_id == uid('alice') and a.status == 'pending'
    assert EventTask.query.filter_by(event_id=new_id).one().assigned_user_id == uid('alice')
    assert not EventSchedule.query.filter_by(event_id=new_id).all()
    assert not CrewRunItem.query.filter_by(event_id=new_id).all()
    assert not PickListItem.query.filter_by(event_id=new_id).all()
    assert db.session.get(Event, new_id).location in ('', None)


def test_form_values_win_over_template(app, admin):
    eid, _ = _concert(admin)
    tid = _save(admin, eid, parts=['details', 'schedule'])
    new_id = admin.post('/events/add', json={
        'title': 'X', 'event_date': '2026-12-01T18:00', 'location': 'Gym', 'template_id': tid,
        'times': [{'label': 'Show', 'start': '2026-12-01T19:00', 'end': '2026-12-01T21:00'}]}).get_json()['id']
    assert db.session.get(Event, new_id).location == 'Gym'
    assert [t.label for t in EventTime.query.filter_by(event_id=new_id)] == ['Show']


def test_list_rename_replace_delete(app, admin):
    eid, _ = _concert(admin)
    tid = _save(admin, eid)
    listed = admin.get('/api/event-templates').get_json()['templates']
    assert [t['name'] for t in listed] == ['School concert'] and listed[0]['counts']['shifts'] == 1
    assert admin.put(f'/api/event-templates/{tid}', json={'name': ''}).status_code == 400
    assert admin.put(f'/api/event-templates/{tid}', json={'name': 'Concert'}).status_code == 200
    assert _save(admin, eid, name='Concert v2', parts=['schedule'], replace_id=tid) == tid
    assert EventTemplate.query.count() == 1
    page = admin.get('/event-templates').get_data(as_text=True)
    assert 'Concert v2' in page
    assert admin.delete(f'/api/event-templates/{tid}').status_code == 200
    assert EventTemplate.query.count() == 0
    r = admin.post('/events/add', json={'title': 'Y', 'event_date': '2026-12-01T18:00', 'template_id': tid})
    assert r.status_code == 404


def test_admin_only(app, admin, alice):
    eid, _ = _concert(admin)
    assert alice.post(f'/events/{eid}/save-template', json={'name': 'x', 'parts': ALL}).status_code == 403
    tid = _save(admin, eid)
    assert alice.get('/api/event-templates').status_code == 403
    assert alice.get('/event-templates').status_code == 403
    assert alice.delete(f'/api/event-templates/{tid}').status_code == 403
    r = alice.post('/events/add', json={'title': 'Z', 'event_date': '2026-12-01T18:00', 'template_id': tid})
    assert r.status_code == 403
    assert admin.post(f'/events/{eid}/save-template', json={'name': 'x', 'parts': []}).status_code == 400


def test_template_survives_deleted_gear_and_people(app, admin):
    eid, unit_id = _concert(admin)
    tid = _save(admin, eid, people=True)
    db.session.delete(db.session.get(EquipmentUnit, unit_id))
    db.session.commit()
    new_id = admin.post('/events/add', json={'title': 'Later', 'event_date': '2027-01-10T18:00',
                                             'template_id': tid}).get_json()['id']
    item = PickListItem.query.filter_by(event_id=new_id).one()
    assert item.units == []


def test_duplicate_still_copies_schedule_times_and_running_order(app, admin):
    eid, _ = _concert(admin)
    new = admin.post(f'/events/{eid}/duplicate', json={'event_date': '2026-11-17T18:00'}).get_json()['id']
    assert EventTime.query.filter_by(event_id=new).one().start_time == datetime(2026, 11, 17, 14, 0)
    assert [a.title for a, _ in running_order.tree(new)] == ['Year 7 choir']
    assert all(s.is_open and not s.assignments for s in Shift.query.filter_by(event_id=new))   # roles, no people
