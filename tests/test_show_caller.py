"""Show caller: the full-screen side-of-stage view of the running order, and Undo for the live clock.
Run: pytest tests/test_show_caller.py"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                  # noqa: E402
from models import CrewRunItem                             # noqa: E402
from routes.show_caller import undo_last                    # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)
from tests.test_running_order import add, bill, order       # noqa: E402


def test_page_for_managers_and_viewers(app, admin, alice):
    eid = mk(admin, title='Spring Concert')
    bill(admin, eid)
    page = admin.get(f'/events/{eid}/show')
    assert page.status_code == 200
    html = page.data.decode()
    assert 'Spring Concert' in html and 'show-caller.js' in html and 'The Openers' in html   # data rides along
    assert 'id="scGo"' in html and 'id="scUndo"' in html and 'id="scEnd"' in html
    for nav in ('id="scBack"', 'id="scSkip"', 'id="scGoto"', 'id="scGotoBox"'):   # back / skip / go to
        assert nav in html
    assert 'cue' not in html.lower()                         # no lighting / sound cues

    view = alice.get(f'/events/{eid}/show').data.decode()   # crew who can't run it: read-only
    assert 'The Openers' in view and 'id="scGo"' not in view and 'View only' in view
    assert 'id="scBack"' not in view and 'id="scGoto"' not in view
    display = admin.get(f'/events/{eid}/calls/display').data.decode()      # the backstage display: no buttons
    assert 'id="scBack"' not in display and 'id="scSkip"' not in display and 'id="scGotoBox"' not in display

    # The Running order tab links to it
    assert f'/events/{eid}/show' in admin.get(f'/events/{eid}').data.decode()


def test_page_needs_login_and_event(app):
    anon = app.test_client()
    assert anon.get('/events/1/show').status_code in (302, 401)
    assert client_for(app, 'boss').get('/events/999/show').status_code == 404


def test_js_escapes_nothing_into_html(app):
    """The view fills itself with textContent, so titles typed by people can't inject markup."""
    js = open(os.path.join(app.root_path, 'static', 'js', 'show-caller.js')).read()
    assert 'innerHTML' not in js and 'wakeLock' in js


def test_undo_go_and_end(app, admin, alice):
    eid = mk(admin)
    a, s1, s2, ch, b, s3 = bill(admin, eid)
    rows = lambda: {i.id: i for i in CrewRunItem.query.filter_by(event_id=eid).all()}   # noqa: E731

    # Nothing has run yet: nothing to undo
    r = admin.post(f'/events/{eid}/running-order/undo', json={})
    assert r.status_code == 400 and 'Nothing to undo' in r.get_json()['error']
    assert alice.post(f'/events/{eid}/running-order/undo', json={}).status_code == 403

    t1, t2, t3 = datetime(2026, 11, 10, 18, 0, 5), datetime(2026, 11, 10, 18, 4, 0), datetime(2026, 11, 10, 18, 9, 0)
    from services import running_order
    running_order.go(db.session.get(CrewRunItem, s1), at=t1)     # song 1 starts the act too
    running_order.go(db.session.get(CrewRunItem, s2), at=t2)
    db.session.commit()

    # Undo the second Go: song 2 never started, song 1 is back on
    p = admin.post(f'/events/{eid}/running-order/undo', json={}).get_json()
    assert p['current_id'] == s1 and p['next_id'] == s2
    r = rows()
    assert r[s2].started_at is None and r[s1].ended_at is None and r[a].started_at == t1

    # End, then undo the End: song 1 is running again
    running_order.stop(eid, at=t3)
    db.session.commit()
    assert order(admin, eid)['live'] is False
    p = admin.post(f'/events/{eid}/running-order/undo', json={}).get_json()
    assert p['live'] is True and p['current_id'] == s1

    # Undo the first Go: the song and its act both go back to not started
    p = admin.post(f'/events/{eid}/running-order/undo', json={}).get_json()
    assert p['started'] is False and p['next_id'] == a
    assert all(i.started_at is None and i.ended_at is None for i in rows().values())


def test_undo_after_go_via_endpoint(app, admin):
    eid = mk(admin)
    first = add(admin, eid, 'Opening', duration='10 min')
    add(admin, eid, 'Second', duration='5 min')
    p = admin.post(f'/events/{eid}/running-order/go', json={}).get_json()
    assert p['current_id'] == first
    p = admin.post(f'/events/{eid}/running-order/undo', json={}).get_json()
    assert p['started'] is False and p['current_id'] is None
    assert undo_last(eid) is False
