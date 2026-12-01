"""Backstage calls: call desk, display and polling state.  Run: pytest tests/test_backstage_calls.py"""
from datetime import datetime, timedelta

from tests.test_event_tasks import app, admin, alice, bob, make_event, client_for  # noqa: F401
from models import BackstageCall, Event, EventTime
from extensions import db


def future_event(admin):
    start = (datetime.now() + timedelta(hours=2)).replace(microsecond=0, second=0)
    return make_event(admin, event_date=start.strftime('%Y-%m-%dT%H:%M'),
                      event_end_date=(start + timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M'))


def test_manager_sends_calls_and_display_sees_them(app, admin, alice):
    eid = future_event(admin)
    r = admin.post(f'/events/{eid}/calls', json={'kind': 'half'})
    assert r.status_code == 200
    assert r.get_json()['call']['message'] == 'Half an hour, please'
    s = alice.get(f'/events/{eid}/calls/state').get_json()
    assert s['call']['message'] == 'Half an hour, please'
    assert [c['message'] for c in s['log']] == ['Half an hour, please']   # crew see the history too
    assert s['next']['label'] == 'Start'

    admin.post(f'/events/{eid}/calls', json={'kind': 'custom', 'message': 'Fire curtain in'})
    admin.post(f'/events/{eid}/calls', json={'kind': 'clear'})
    s = admin.get(f'/events/{eid}/calls/state').get_json()
    assert s['call'] is None
    assert [c['kind'] for c in s['log']] == ['clear', 'custom', 'half']
    assert BackstageCall.query.filter_by(event_id=eid).count() == 3


def test_permissions_and_validation(app, admin, alice):
    eid = future_event(admin)
    assert alice.post(f'/events/{eid}/calls', json={'kind': 'half'}).status_code == 403
    assert admin.post(f'/events/{eid}/calls', json={'kind': 'nope'}).status_code == 400
    assert admin.post(f'/events/{eid}/calls', json={'kind': 'custom', 'message': ' '}).status_code == 400
    assert admin.post(f'/events/{eid}/calls', json={'kind': 'custom', 'message': 'x' * 201}).status_code == 400
    # Crew: desk redirects to the display; display works.
    r = alice.get(f'/events/{eid}/calls')
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/events/{eid}/calls/display')
    assert alice.get(f'/events/{eid}/calls/display').status_code == 200
    # The call desk lives in the show caller now
    r = admin.get(f'/events/{eid}/calls')
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/events/{eid}/show?calls=1')
    # Logged out: no access.
    anon = app.test_client()
    assert anon.get(f'/events/{eid}/calls/state').status_code in (302, 401)


def test_next_time_uses_labeled_times(app, admin):
    eid = future_event(admin)
    ev = db.session.get(Event, eid)
    soon = datetime.now() + timedelta(minutes=30)
    db.session.add(EventTime(event_id=eid, label='Bump-in', start_time=soon, end_time=soon + timedelta(hours=1)))
    db.session.commit()
    s = admin.get(f'/events/{eid}/calls/state').get_json()
    assert s['next']['label'] == 'Bump-in'


def test_event_page_links(app, admin, alice):
    eid = future_event(admin)
    html = admin.get(f'/events/{eid}').get_data(as_text=True)
    assert f'/events/{eid}/show?calls=1' in html and f'/events/{eid}/calls/display' in html
    html = alice.get(f'/events/{eid}').get_data(as_text=True)
    assert f'/events/{eid}/calls/display' in html and 'Give calls' not in html


def test_show_caller_has_the_calls(app, admin, alice):
    eid = future_event(admin)
    admin.post(f'/events/{eid}/calls', json={'kind': 'five'})
    html = admin.get(f'/events/{eid}/show?calls=1').get_data(as_text=True)
    assert 'id="pane-calls"' in html and 'data-call="beginners"' in html and 'Five minutes, please' in html
    assert '"tab": "calls"' in html and 'id="scGo"' in html and 'id="pane-history"' in html
    # Crew see the call and the history, but get no Calls tab
    html = alice.get(f'/events/{eid}/show?calls=1').get_data(as_text=True)
    assert 'id="scCall"' in html and 'Five minutes, please' in html and 'id="pane-history"' in html
    assert 'id="pane-calls"' not in html and '"tab": "next"' in html


def test_display_is_the_show_screen_without_buttons(app, admin, alice):
    eid = future_event(admin)
    admin.post(f'/events/{eid}/calls', json={'kind': 'beginners'})
    for who in (admin, alice):
        html = who.get(f'/events/{eid}/calls/display').get_data(as_text=True)
        assert 'class="is-display"' in html and 'id="scNow"' in html and 'id="pane-next"' in html
        assert 'Beginners to the stage, please' in html and 'id="pane-history"' in html
        for button in ('id="scGo"', 'id="scEnd"', 'id="scUndo"', 'id="pane-calls"', 'id="scCallClear"'):
            assert button not in html


def test_calls_clear_themselves(app, admin):
    eid = future_event(admin)
    r = admin.post(f'/events/{eid}/calls', json={'kind': 'half', 'stay': 2}).get_json()
    sent, clear = (datetime.fromisoformat(r['call'][k]) for k in ('sent_at', 'clear_at'))
    assert clear - sent == timedelta(minutes=2)
    assert admin.get(f'/events/{eid}/calls/state').get_json()['call']['kind'] == 'half'
    # Two minutes later it's off the screens, but still in the history
    c = BackstageCall.query.filter_by(event_id=eid).one()
    c.sent_at -= timedelta(minutes=3); c.clear_at -= timedelta(minutes=3)
    db.session.commit()
    s = admin.get(f'/events/{eid}/calls/state').get_json()
    assert s['call'] is None and s['log'][0]['kind'] == 'half'
    # Until cleared: no time limit; the default is 5 minutes; anything else is refused
    r = admin.post(f'/events/{eid}/calls', json={'kind': 'quarter', 'stay': 0}).get_json()
    assert r['call']['clear_at'] is None and r['state']['call']['kind'] == 'quarter'
    r = admin.post(f'/events/{eid}/calls', json={'kind': 'five'}).get_json()
    assert datetime.fromisoformat(r['call']['clear_at']) - datetime.fromisoformat(r['call']['sent_at']) == timedelta(minutes=5)
    assert admin.post(f'/events/{eid}/calls', json={'kind': 'five', 'stay': 7}).status_code == 400


def test_shared_clock(app, admin):
    r = admin.get('/time')
    assert r.status_code == 200 and r.headers['Cache-Control'] == 'no-store'
    assert abs(datetime.fromisoformat(r.get_json()['now']) - datetime.now()) < timedelta(seconds=5)
    assert app.test_client().get('/time').status_code in (302, 401)
