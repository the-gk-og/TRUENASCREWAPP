"""Show night QC fixes: Undo reverses Back / Skip / Go to exactly, a stale Go is refused, Skip
passes over a whole act, Next never replays an act, Finished lists skipped acts.
Run: pytest tests/test_show_night.py"""
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models import CrewRunItem                             # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)
from tests.test_running_order import add, order             # noqa: E402


@pytest.fixture
def clock(monkeypatch):
    """The venue clock, moved on a minute each time a test calls tick()."""
    from services import running_order
    at = {'now': datetime(2026, 11, 10, 18, 0)}
    monkeypatch.setattr(running_order, 'now', lambda: at['now'])

    def tick(minutes=1):
        at['now'] += timedelta(minutes=minutes)
    return tick


def concert(c, eid):
    """Welcome; Junior Band (2 songs); Senior Choir (1 song); Hip Hop Crew; Finale."""
    ids = {'welcome': add(c, eid, 'Welcome', duration='5 min')}
    ids['band'] = add(c, eid, 'Junior Band')
    ids['fanfare'] = add(c, eid, 'Fanfare', duration='4 min', parent_id=ids['band'])
    ids['march'] = add(c, eid, 'Galaxy March', duration='4 min', parent_id=ids['band'])
    ids['choir'] = add(c, eid, 'Senior Choir')
    ids['sing'] = add(c, eid, 'Sing Out Bright', duration='5 min', parent_id=ids['choir'])
    ids['hiphop'] = add(c, eid, 'Hip Hop Crew', duration='6 min')
    ids['finale'] = add(c, eid, 'Finale', duration='8 min')
    return ids


def go(c, eid, mode, item_id=None):
    return c.post(f'/events/{eid}/running-order/go', json={'mode': mode, **({'item_id': item_id} if item_id else {})})


def times(eid):
    return {i.id: (i.started_at, i.ended_at) for i in CrewRunItem.query.filter_by(event_id=eid).all()}


def live(eid):
    return sorted(i.id for i in CrewRunItem.query.filter_by(event_id=eid).all() if i.started_at and not i.ended_at)


def test_back_then_undo_restores_exactly(app, admin, clock):
    eid = mk(admin)
    r = concert(admin, eid)
    for _ in range(7):                                      # Welcome .. Sing Out Bright, then Hip Hop
        p = order(admin, eid)
        assert go(admin, eid, 'next', p['next_id']).status_code == 200
        clock()
    p = order(admin, eid)
    assert p['current_id'] == r['hiphop'] and p['back_id'] == r['sing']
    before = times(eid)

    # Back: Sing Out Bright is on again with its real start; Hip Hop Crew hadn't really started
    p = go(admin, eid, 'back', r['sing']).get_json()
    assert p['current_id'] == r['sing'] and live(eid) == sorted([r['choir'], r['sing']])
    t = times(eid)
    assert t[r['sing']][0] == before[r['sing']][0] and t[r['hiphop']] == (None, None)
    assert p['undo_what'] == 'Back: Sing Out Bright'

    # Undo puts every time back exactly: one live act, nothing lost
    u = admin.post(f'/events/{eid}/running-order/undo', json={'expect': 'Back: Sing Out Bright'}).get_json()
    assert u['undone'] == 'Back: Sing Out Bright'
    assert times(eid) == before and live(eid) == [r['hiphop']]


def test_undo_skip_and_goto_exactly(app, admin, clock):
    eid = mk(admin)
    r = concert(admin, eid)
    go(admin, eid, 'next', r['welcome'])
    clock()
    snap = times(eid)
    p = order(admin, eid)
    assert p['next_id'] == r['band'] and p['skip_id'] == r['choir']     # Skip passes the whole act
    p = go(admin, eid, 'skip', r['choir']).get_json()
    assert p['current_id'] == r['choir'] and not any(a['started_at'] for a in p['acts'][1:2])
    assert [s['title'] for s in p['skipped']] == ['Junior Band']
    admin.post(f'/events/{eid}/running-order/undo', json={})
    assert times(eid) == snap

    clock()
    p = go(admin, eid, 'goto', r['hiphop']).get_json()
    assert p['current_id'] == r['hiphop']
    admin.post(f'/events/{eid}/running-order/undo', json={})
    assert times(eid) == snap


def test_stale_or_repeat_go_is_refused(app, admin, clock):
    eid = mk(admin)
    r = concert(admin, eid)
    assert go(admin, eid, 'next', r['welcome']).status_code == 200
    clock()
    started = times(eid)[r['welcome']][0]
    # A second device (or a repeat tap) still showing Welcome as next
    res = go(admin, eid, 'next', r['welcome'])
    assert res.status_code == 409
    out = res.get_json()
    assert out['stale'] and 'already on' in out['error'] and out['current_id'] == r['welcome']
    assert times(eid)[r['welcome']][0] == started
    # A Go to on the row that's on now is refused too; on an older page, a plain item_id is a Go to
    assert go(admin, eid, 'goto', r['welcome']).status_code == 409
    assert admin.post(f'/events/{eid}/running-order/go', json={'item_id': r['welcome']}).status_code == 409
    # A stale Skip / Back is refused
    assert go(admin, eid, 'skip', r['finale']).status_code == 409
    assert go(admin, eid, 'back', r['band']).status_code == 400          # nothing ran before Welcome
    # Undo that expects another device's action is refused
    res = admin.post(f'/events/{eid}/running-order/undo', json={'expect': 'Go: Something else'})
    assert res.status_code == 409 and live(eid) == [r['welcome']]


def test_next_never_replays_and_finished_lists_skipped(app, admin, clock):
    eid = mk(admin)
    r = concert(admin, eid)
    go(admin, eid, 'next', r['welcome']); clock()
    go(admin, eid, 'next', r['band']); clock()
    go(admin, eid, 'next', r['fanfare']); clock()
    p = go(admin, eid, 'goto', r['hiphop']).get_json()       # jumps past Galaxy March and Senior Choir
    clock()
    assert p['next_id'] == r['finale']
    assert [s['title'] for s in p['skipped']] == ['Senior Choir']
    # Go back for the choir: after its song, Next is the Finale, not Hip Hop Crew again
    go(admin, eid, 'goto', r['choir']); clock()
    p = go(admin, eid, 'next', r['sing']).get_json(); clock()
    assert p['next_id'] == r['finale']
    p = go(admin, eid, 'next', r['finale']).get_json(); clock()
    assert p['next_id'] is None
    p = admin.post(f'/events/{eid}/running-order/stop', json={}).get_json()
    assert p['finished'] and p['skipped'] == []              # Junior Band ran (Fanfare), the choir ran later


def test_finish_estimate_leaves_out_skipped_acts(app, admin, clock):
    eid = mk(admin)                                          # 18:00; plan: 5+8+5+6+8 = 32 min
    r = concert(admin, eid)
    p = go(admin, eid, 'next', r['welcome']).get_json()
    assert p['expected_end'][11:16] == '18:32'
    clock(2)
    p = go(admin, eid, 'goto', r['hiphop']).get_json()       # 18:02, Hip Hop then the Finale: 14 min
    assert p['expected_end'][11:16] == '18:16'


def test_undo_end_and_clear_times(app, admin, clock):
    eid = mk(admin)
    r = concert(admin, eid)
    go(admin, eid, 'next', r['welcome']); clock()
    snap = times(eid)
    admin.post(f'/events/{eid}/running-order/stop', json={})
    assert admin.post(f'/events/{eid}/running-order/undo', json={}).get_json()['undone'] == 'End'
    assert times(eid) == snap
    admin.post(f'/events/{eid}/running-order/reset', json={})
    assert order(admin, eid)['undo_what'] == 'Clear times'
    admin.post(f'/events/{eid}/running-order/undo', json={})
    assert times(eid) == snap


def test_crew_cannot_drive_the_show(app, admin, alice):
    eid = mk(admin)
    r = concert(admin, eid)
    assert go(alice, eid, 'next', r['welcome']).status_code == 403
    assert go(admin, eid, 'sideways', r['welcome']).status_code == 400


def test_standing_call_comes_back_after_a_timed_one(app, admin):
    from extensions import db
    from models import BackstageCall
    eid = mk(admin)
    admin.post(f'/events/{eid}/calls', json={'kind': 'beginners', 'stay': 0})
    s = admin.post(f'/events/{eid}/calls', json={'kind': 'custom', 'message': 'Fire curtain in', 'stay': 2}).get_json()['state']
    assert [c['message'] for c in s['up']] == ['Fire curtain in', 'Beginners to the stage, please']
    timed = BackstageCall.query.filter_by(event_id=eid, kind='custom').one()
    timed.clear_at = datetime.now() - timedelta(seconds=1)
    db.session.commit()
    s = admin.get(f'/events/{eid}/calls/state').get_json()
    assert s['call']['kind'] == 'beginners'                  # Beginners is back on the screens
    # A Clear takes everything down
    s = admin.post(f'/events/{eid}/calls', json={'kind': 'clear'}).get_json()['state']
    assert s['call'] is None and s['up'] == []


def test_until_cleared_call_from_yesterday_is_not_up(app, admin):
    from extensions import db
    from models import BackstageCall
    eid = mk(admin)
    admin.post(f'/events/{eid}/calls', json={'kind': 'half', 'stay': 0})
    c = BackstageCall.query.filter_by(event_id=eid).one()
    c.sent_at -= timedelta(hours=24)
    db.session.commit()
    s = admin.get(f'/events/{eid}/calls/state').get_json()
    assert s['call'] is None and s['log'][0]['kind'] == 'half'
