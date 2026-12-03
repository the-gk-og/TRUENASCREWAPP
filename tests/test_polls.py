"""Availability polls: create, who's asked, answering, the grid, close / remind, and adding
the Yes people to an event (with the usual clash and skill sign-off checks).
Run: pytest tests/test_polls.py"""
import json, os, sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from extensions import db                                                    # noqa: E402
from models import (AvailabilityPoll, AvailabilityPollResponse, CrewAssignment,  # noqa: E402
                    PushSubscription, Shift, ShiftAssignment, User)
from services import push_service                                            # noqa: E402
from tests.test_events import app, admin, alice, client_for, uid, mk        # noqa: E402,F401  (fixtures)
from tests.test_training import make_skill, sign                             # noqa: E402

SLOTS = [{'label': 'Bump-in', 'start': '2030-03-06T08:00', 'end': '2030-03-06T14:00'},
         {'start': '2030-03-07', 'all_day': True}]


@pytest.fixture()
def bob(app): return client_for(app, 'bob')


@pytest.fixture()
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(push_service, '_webpush',
                        lambda info, data, key, claims: sent.append((info['endpoint'], json.loads(data))))
    monkeypatch.setattr(push_service, '_keys', None)
    return sent


def subscribe(name):
    db.session.add(PushSubscription(user_id=uid(name), endpoint=f'https://push.example.test/{name}',
                                    p256dh='BPk' * 20, auth='abc123'))
    db.session.commit()


def create(c, **kw):
    body = {'title': 'Who can do these dates?', 'slots': SLOTS}
    body.update(kw)
    r = c.post('/api/polls', json=body)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def slot_ids(pid):
    return [s.id for s in db.session.get(AvailabilityPoll, pid).slots]


def answer(c, pid, *pairs, note=None):
    items = [{'slot_id': sid, 'answer': a, **({'note': note} if note is not None else {})} for sid, a in pairs]
    return c.post(f'/api/polls/{pid}/answer', json={'answers': items})


# ---------------------------------------------------------------- create

def test_only_managers_create_and_validation(app, admin, alice):
    assert alice.post('/api/polls', json={'title': 'x', 'slots': SLOTS}).status_code == 403
    assert alice.get('/polls/new').status_code == 403
    assert admin.post('/api/polls', json={'title': '', 'slots': SLOTS}).status_code == 400
    assert admin.post('/api/polls', json={'title': 'x', 'slots': []}).status_code == 400
    bad = [{'start': '2030-03-06T10:00', 'end': '2030-03-06T09:00'}]
    assert admin.post('/api/polls', json={'title': 'x', 'slots': bad}).status_code == 400
    assert admin.post('/api/polls', json={'title': 'x', 'slots': SLOTS, 'audience': 'people'}).status_code == 400
    j = create(admin)
    assert j['asked'] == 3                                          # boss, alice, bob
    poll = db.session.get(AvailabilityPoll, j['id'])
    assert [s.label for s in poll.slots] == ['Bump-in', None]
    assert poll.slots[1].all_day and poll.slots[1].end is None
    assert admin.get('/polls/new').status_code == 200


def test_audience_people_and_skills(app, admin, alice):
    j = create(admin, audience='people', audience_ids=[uid('alice')])
    assert j['asked'] == 1
    sk = make_skill(admin, name='Rigging', roles=[])
    sign(admin, 'bob', sk['id'])
    j = create(admin, audience='skills', audience_ids=[sk['id']])
    poll = db.session.get(AvailabilityPoll, j['id'])
    assert [r.user_id for r in poll.recipients] == [uid('bob')]
    # Alice wasn't asked in that one: can't see or answer it
    assert alice.get(f"/polls/{j['id']}").status_code == 403
    assert answer(alice, j['id'], (slot_ids(j['id'])[0], 'yes')).status_code == 403


def test_cast_only_accounts_are_never_asked(app, admin):
    db.session.add(User(username='carol', is_cast=True, user_role='cast'))
    db.session.commit()
    j = create(admin)
    assert uid('carol') not in [r.user_id for r in db.session.get(AvailabilityPoll, j['id']).recipients]


def test_people_asked_get_a_push(app, admin, pushes):
    subscribe('alice')
    subscribe('boss')
    j = create(admin, answer_by='2030-03-01')
    assert [e for e, _ in pushes] == ['https://push.example.test/alice']      # not the manager who sent it
    payload = pushes[0][1]
    assert payload['url'] == f"/polls/{j['id']}" and 'Who can do these dates?' in payload['title']
    assert payload['tag'] == f"poll-{j['id']}"
    # Someone who turned poll pushes off doesn't get them
    pushes.clear()
    push_service.set_disabled_kinds(uid('alice'), ['availability_poll'])
    create(admin)
    assert pushes == []


# ---------------------------------------------------------------- answering

def test_answer_change_clear_and_note(app, admin, alice):
    pid = create(admin)['id']
    a, b = slot_ids(pid)
    r = answer(alice, pid, (a, 'yes'), note='Can only stay until 1')
    assert r.get_json() == {'success': True, 'answered': 1, 'slots': 2}
    assert answer(alice, pid, (b, 'perhaps')).status_code == 400
    assert answer(alice, pid, (999999, 'yes')).status_code == 400
    answer(alice, pid, (a, 'maybe'))                               # changing keeps the note unless sent
    row = AvailabilityPollResponse.query.filter_by(slot_id=a, user_id=uid('alice')).one()
    assert (row.answer, row.note) == ('maybe', 'Can only stay until 1')
    answer(alice, pid, (a, ''))                                    # clear
    assert AvailabilityPollResponse.query.count() == 0
    # The phone page and the dashboard both show it
    page = alice.get(f'/polls/{pid}').get_data(as_text=True)
    assert 'data-poll-answer' in page and 'Bump-in' in page
    dash = alice.get('/dashboard').get_data(as_text=True)
    assert 'Who can do these dates?' in dash and 'data-poll-answer' in dash


def test_dashboard_prompt_goes_once_everything_is_answered(app, admin, alice):
    pid = create(admin)['id']
    a, b = slot_ids(pid)
    answer(alice, pid, (a, 'yes'), (b, 'no'))
    assert 'data-poll-answer' not in alice.get('/dashboard').get_data(as_text=True)
    assert 'Answered' in alice.get('/polls').get_data(as_text=True)


def test_grid_totals_and_results_page(app, admin, alice, bob):
    pid = create(admin)['id']
    a, b = slot_ids(pid)
    answer(alice, pid, (a, 'yes'), (b, 'maybe'), note='late')
    answer(bob, pid, (a, 'no'))
    g = admin.get(f'/api/polls/{pid}').get_json()['grid']
    assert [(s['yes'], s['maybe'], s['no'], s['waiting']) for s in g['slots']] == [(1, 0, 1, 1), (0, 1, 0, 2)]
    alice_row = next(p for p in g['people'] if p['name'] == 'alice')
    assert alice_row['answers'][str(b)] == {'answer': 'maybe', 'note': 'late'}
    html = admin.get(f'/polls/{pid}').get_data(as_text=True)
    assert 'Totals' in html and 'late' in html and 'Still to answer' in html
    # Crew can't see the grid
    assert 'grid' not in alice.get(f'/api/polls/{pid}').get_json()
    assert 'Totals' not in alice.get(f'/polls/{pid}?view=results').get_data(as_text=True)


# ---------------------------------------------------------------- close / remind / delete

def test_close_reopen(app, admin, alice):
    pid = create(admin)['id']
    a, _ = slot_ids(pid)
    assert alice.post(f'/api/polls/{pid}/close').status_code == 403
    assert admin.post(f'/api/polls/{pid}/close').status_code == 200
    assert answer(alice, pid, (a, 'yes')).status_code == 409
    assert 'data-poll-answer' not in alice.get('/dashboard').get_data(as_text=True)
    assert admin.post(f'/api/polls/{pid}/remind').status_code == 409
    admin.post(f'/api/polls/{pid}/reopen')
    assert answer(alice, pid, (a, 'yes')).status_code == 200


def test_remind_only_people_who_havent_answered(app, admin, alice, pushes):
    subscribe('alice')
    subscribe('bob')
    pid = create(admin, notify=False)['id']
    assert pushes == []
    a, b = slot_ids(pid)
    answer(alice, pid, (a, 'yes'), (b, 'yes'))
    answer(client_for(app, 'bob'), pid, (a, 'no'))                 # bob still owes one
    r = admin.post(f'/api/polls/{pid}/remind').get_json()
    assert r['reminded'] == 1 and r['names'] == ['bob']            # the manager doesn't remind themself
    assert [e for e, _ in pushes] == ['https://push.example.test/bob']
    assert pushes[0][1]['title'].startswith('Reminder:')
    assert db.session.get(AvailabilityPoll, pid).reminded_at is not None


def test_delete_poll_and_people(app, admin, alice):
    pid = create(admin)['id']
    answer(alice, pid, (slot_ids(pid)[0], 'yes'))
    assert admin.delete(f'/api/polls/{pid}').status_code == 200
    assert AvailabilityPollResponse.query.count() == 0
    pid = create(admin)['id']
    answer(alice, pid, (slot_ids(pid)[0], 'yes'))
    db.session.delete(User.query.filter_by(username='alice').one())
    db.session.commit()                                            # cascades, no FK error
    assert AvailabilityPollResponse.query.count() == 0


# ---------------------------------------------------------------- add the Yes people to an event

def test_add_yes_people_uses_slot_times(app, admin, alice, bob):
    ev = mk(admin, title='Spring musical', event_date='2030-03-06T08:00', event_end_date='2030-03-07T23:00')
    pid = create(admin, event_id=ev)['id']
    a, b = slot_ids(pid)
    answer(alice, pid, (a, 'yes'), (b, 'yes'))
    answer(bob, pid, (a, 'maybe'))
    assert alice.post(f'/api/polls/{pid}/slots/{a}/assign', json={}).status_code == 403
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={'role': 'Crew'}).get_json()
    assert r['added'] == 1 and r['event_id'] == ev                 # only the Yes, not the Maybe
    s = ShiftAssignment.query.filter_by(user_id=uid('alice')).one().shift
    assert (s.shift_date.isoformat(), s.shift_end_date.isoformat(), s.role) == \
        ('2030-03-06T08:00:00', '2030-03-06T14:00:00', 'Crew')
    assert CrewAssignment.query.filter_by(event_id=ev, crew_member='alice').count() == 1
    # Maybe people only when asked for
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign',
                   json={'include_maybe': True, 'user_ids': [uid('bob')]}).get_json()
    assert r['added'] == 1
    # All-day slot: the event's own times
    r = admin.post(f'/api/polls/{pid}/slots/{b}/assign', json={'force': True}).get_json()
    assert r['added'] == 1
    s = max(ShiftAssignment.query.filter_by(user_id=uid('alice')).all(), key=lambda x: x.id).shift
    assert s.shift_date.isoformat() == '2030-03-06T08:00:00'


def test_add_yes_people_reports_clashes(app, admin, alice):
    ev = mk(admin, title='Show', event_date='2030-03-06T08:00', event_end_date='2030-03-06T23:00')
    other = mk(admin, title='Other', event_date='2030-03-06T09:00', event_end_date='2030-03-06T12:00')
    admin.post(f'/events/{other}/team/add', json={'user_id': uid('alice')})
    pid = create(admin)['id']
    a, _ = slot_ids(pid)
    answer(alice, pid, (a, 'yes'))
    assert admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={}).status_code == 400   # no event chosen
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={'event_id': ev}).get_json()
    assert r['added'] == 0 and r['skipped'][0]['clash'] is True
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={'event_id': ev, 'force': True}).get_json()
    assert r['added'] == 1


def test_add_yes_people_like_an_existing_shift_checks_skills(app, admin, alice, bob):
    ev = mk(admin, title='Show', event_date='2030-03-06T08:00', event_end_date='2030-03-06T23:00')
    sk = make_skill(admin, name='Fly system', roles=['Flys'])
    sign(admin, 'bob', sk['id'])
    shift = Shift(event_id=ev, title='Flys', role='Flys', shift_date=datetime(2030, 3, 6, 17),
                  shift_end_date=datetime(2030, 3, 6, 23), is_open=True, created_by='boss')
    db.session.add(shift)
    db.session.commit()
    pid = create(admin, event_id=ev)['id']
    a, _ = slot_ids(pid)
    answer(alice, pid, (a, 'yes'))
    answer(bob, pid, (a, 'yes'))
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={'shift_id': shift.id}).get_json()
    assert r['added'] == 1                                          # bob is signed off
    assert [s['name'] for s in r['skipped']] == ['alice'] and r['skipped'][0]['skill']
    got = ShiftAssignment.query.filter_by(user_id=uid('bob')).one().shift
    assert (got.role, got.shift_date.hour, got.shift_end_date.hour) == ('Flys', 17, 23)
    # An admin can override with a reason, as on the event page
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign',
                   json={'shift_id': shift.id, 'user_ids': [uid('alice')],
                         'skill_override_reason': 'Shadowing Bob'}).get_json()
    assert r['added'] == 1
    other = mk(admin, title='Elsewhere')
    assert admin.post(f'/api/polls/{pid}/slots/{a}/assign',
                      json={'event_id': other, 'shift_id': shift.id}).status_code == 400


def test_nobody_said_yes(app, admin):
    ev = mk(admin)
    pid = create(admin, event_id=ev)['id']
    assert admin.post(f'/api/polls/{pid}/slots/{slot_ids(pid)[0]}/assign', json={}).status_code == 400


def test_bulk_add_route_unchanged(app, admin, alice):
    """The event page's bulk add still answers the same way after the refactor."""
    ev = mk(admin)
    r = admin.post(f'/events/{ev}/team/bulk-add', json={'user_ids': [uid('alice')]}).get_json()
    assert r == {'success': True, 'added': 1, 'skipped': []}


def test_add_yes_people_twice_says_already_added_and_grid_shows_it(app, admin, alice):
    ev = mk(admin, title='Year 10 showcase', event_date='2030-03-06T08:00', event_end_date='2030-03-07T23:00')
    pid = create(admin, event_id=ev)['id']
    a, _ = slot_ids(pid)
    answer(alice, pid, (a, 'yes'))
    assert admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={}).get_json()['added'] == 1
    r = admin.post(f'/api/polls/{pid}/slots/{a}/assign', json={}).get_json()
    assert r['added'] == 0
    assert [(x['reason'], x['clash'], x['already']) for x in r['skipped']] == [('Already added to this event', False, True)]
    page = admin.get(f'/polls/{pid}').get_data(as_text=True)
    assert 'pg-added' in page and '1 added' in page and 'Add more people' in page
