"""Running order and schedule: undo a delete, duplicate an act.
Run: pytest tests/test_running_order_undo.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                  # noqa: E402
from models import ActInput, CrewRunItem, EventSchedule    # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)
from tests.test_running_order import add, bill, order, shape      # noqa: E402


def full(p):
    """Everything a row shows, in order, without ids."""
    keys = ('title', 'duration', 'kind', 'description', 'notes', 'performers', 'equipment', 'started_at', 'ended_at', 'n')
    return [({k: a[k] for k in keys}, [{k: s[k] for k in keys} for s in a['songs']]) for a in order_p(p)]


def order_p(p):
    return p['acts']


def channel(c, eid, source):
    r = c.post(f'/events/{eid}/inputs/channels', json={'source': source})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['channel']['id'] if 'channel' in r.get_json() else r.get_json()['id']


def test_undo_delete_act_puts_everything_back(app, admin, alice):
    eid = mk(admin)
    a, s1, s2, ch, b, s3 = bill(admin, eid)
    admin.put(f'/events/crew-run/{a}/edit', json={'title': 'The Openers', 'kind': 'Band', 'performers': 'Ann\nBo',
                                                  'equipment': 'Vocal mic x2', 'notes': 'Bring a capo', 'description': 'Opening'})
    cid = channel(admin, eid, 'Vocal 1')
    assert admin.put(f'/events/{eid}/inputs/use', json={'channel_id': cid, 'act_id': a, 'performer': 'Ann'}).status_code == 200
    admin.post(f'/events/{eid}/running-order/go', json={'item_id': s1})
    admin.post(f'/events/{eid}/running-order/go', json={'item_id': s2})
    admin.post(f'/events/{eid}/running-order/stop', json={})
    before = full(order(admin, eid))
    assert before[0][0]['started_at'] and before[0][1][0]['ended_at']

    r = admin.delete(f'/events/crew-run/{a}/delete')
    undo = r.get_json()['undo']
    assert shape(order(admin, eid)) == [('Changeover', []), ('Headliner', ['Hit'])]
    assert ActInput.query.count() == 0
    assert [s['title'] for s in undo['songs']] == ['Song A', 'Song B']

    # Crew who can't manage the event can't put it back
    assert alice.post(f'/events/{eid}/crew-run/restore', json={'item': undo}).status_code == 403
    r = admin.post(f'/events/{eid}/crew-run/restore', json={'item': undo})
    assert r.status_code == 200, r.get_json()
    assert full(r.get_json()) == before                    # same place, songs, people, gear and times
    new = CrewRunItem.query.filter_by(event_id=eid, title='The Openers').one()
    assert [(u.channel_id, u.performer) for u in new.inputs] == [(cid, 'Ann')]


def test_undo_delete_song_and_middle_act(app, admin):
    eid = mk(admin)
    a, s1, s2, ch, b, s3 = bill(admin, eid)
    before = full(order(admin, eid))
    undo = admin.delete(f'/events/crew-run/{s1}/delete').get_json()['undo']
    assert undo['parent_id'] == a and undo['order_number'] == 1
    assert shape(order(admin, eid))[0] == ('The Openers', ['Song B'])
    assert full(admin.post(f'/events/{eid}/crew-run/restore', json={'item': undo}).get_json()) == before

    undo = admin.delete(f'/events/crew-run/{ch}/delete').get_json()['undo']
    p = admin.post(f'/events/{eid}/crew-run/restore', json={'item': undo}).get_json()
    assert full(p) == before and [x['n'] for x in p['acts']] == [1, 2, 3]


def test_undo_song_after_its_act_went(app, admin):
    eid = mk(admin)
    a, s1, s2, ch, b, s3 = bill(admin, eid)
    song = admin.delete(f'/events/crew-run/{s3}/delete').get_json()['undo']
    admin.delete(f'/events/crew-run/{b}/delete')
    p = admin.post(f'/events/{eid}/crew-run/restore', json={'item': song}).get_json()
    assert shape(p) == [('The Openers', ['Song A', 'Song B']), ('Changeover', []), ('Hit', [])]


def test_restore_rejects_junk_and_other_events(app, admin):
    eid, other = mk(admin), mk(admin, title='Other')
    a = add(admin, other, 'Their act')
    cid = channel(admin, other, 'Their mic')
    assert admin.post(f'/events/{eid}/crew-run/restore', json={'item': 'x'}).status_code == 400
    assert admin.post(f'/events/{eid}/crew-run/restore', json={'item': {'title': ''}}).status_code == 400
    # A parent or channel from another event is ignored, not linked; long text is cut to fit
    r = admin.post(f'/events/{eid}/crew-run/restore', json={'item': {
        'title': 'T' * 500, 'parent_id': a, 'inputs': [{'channel_id': cid}], 'started_at': 'nonsense', 'id': a}})
    assert r.status_code == 200
    row = db.session.get(CrewRunItem, r.get_json()['id'])
    assert row.event_id == eid and row.parent_id is None and len(row.title) == 200 and row.started_at is None
    assert row.id != a and not row.inputs
    assert db.session.get(CrewRunItem, a).title == 'Their act'


def test_duplicate_act(app, admin, alice):
    eid = mk(admin)
    a, s1, s2, ch, b, s3 = bill(admin, eid)
    admin.put(f'/events/crew-run/{a}/edit', json={'title': 'The Openers', 'kind': 'Band', 'performers': 'Ann',
                                                  'equipment': 'Drums'})
    cid = channel(admin, eid, 'Kick')
    admin.put(f'/events/{eid}/inputs/use', json={'channel_id': cid, 'act_id': a, 'label': 'Kick'})
    admin.post(f'/events/{eid}/running-order/go', json={'item_id': s1})
    assert alice.post(f'/events/crew-run/{a}/duplicate').status_code == 403
    assert admin.post(f'/events/crew-run/{s1}/duplicate').status_code == 400
    r = admin.post(f'/events/crew-run/{a}/duplicate')
    assert r.status_code == 200, r.get_json()
    p = r.get_json()
    assert shape(p) == [('The Openers', ['Song A', 'Song B']), ('The Openers (copy)', ['Song A', 'Song B']),
                        ('Changeover', []), ('Headliner', ['Hit'])]
    copy = p['acts'][1]
    assert copy['id'] == r.get_json()['id'] and copy['performers'] == 'Ann' and copy['equipment'] == 'Drums'
    assert copy['kind'] == 'Band' and copy['songs'][0]['duration'] == '4:00'
    assert copy['started_at'] is None and all(s['started_at'] is None for s in copy['songs'])
    assert p['acts'][0]['songs'][0]['started_at']           # the original keeps its times
    assert [u.label for u in db.session.get(CrewRunItem, copy['id']).inputs] == ['Kick']


def test_undo_delete_schedule_item(app, admin):
    eid = mk(admin)
    r = admin.post(f'/events/{eid}/schedule/add', json={'title': 'Doors', 'scheduled_time': '2026-11-10T19:15',
                                                        'description': 'Front of house'})
    sid = r.get_json()['id']
    undo = admin.delete(f'/events/schedule/{sid}/delete').get_json()['undo']
    assert EventSchedule.query.count() == 0
    assert admin.post(f'/events/{eid}/schedule/add', json=undo).status_code == 200
    s = EventSchedule.query.one()
    assert (s.title, s.scheduled_time.strftime('%H:%M'), s.description) == ('Doors', '19:15', 'Front of house')
