"""Quality-of-life bits: "Your next shift" on the dashboard, pasting a list of names onto an
event's team, and the Undo on consumables −1 / +1.  Run: pytest tests/test_qol.py"""
import os, sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                                    # noqa: E402
from models import User, Event, Shift, ShiftAssignment, CrewAssignment       # noqa: E402
from routes.crew import countdown_text, next_shift_for                       # noqa: E402
from services.name_matching import match_names, split_names, norm           # noqa: E402
from tests.test_events import app, admin, alice, client_for, uid, mk         # noqa: E402,F401  (fixtures)


def add_shift(username, start, hours=3, status='accepted', title='Spring Musical', location='Main Hall',
              shift_location=None, role='Sound'):
    ev = Event(title=title, event_date=start, event_end_date=start + timedelta(hours=hours), location=location)
    db.session.add(ev)
    db.session.flush()
    sh = Shift(event_id=ev.id, title=role, role=role, shift_date=start, shift_end_date=start + timedelta(hours=hours),
               location=shift_location, is_open=False, created_by='boss')
    db.session.add(sh)
    db.session.flush()
    db.session.add(ShiftAssignment(shift_id=sh.id, user_id=uid(username), status=status))
    db.session.commit()
    return ev


# ── Your next shift ──────────────────────────────────────────────────────────

def test_countdown_text():
    now = datetime(2026, 12, 1, 12, 0)
    assert countdown_text(now + timedelta(minutes=45), now) == 'in 45 min'
    assert countdown_text(now + timedelta(minutes=44, seconds=10), now) == 'in 45 min'    # rounds up
    assert countdown_text(now + timedelta(hours=3), now) == 'in 3 h'
    assert countdown_text(now + timedelta(hours=3, minutes=20), now) == 'in 3 h 20 min'
    assert countdown_text(now + timedelta(days=2, hours=3), now) == 'in 2 days 3 h'
    assert countdown_text(now + timedelta(days=1), now) == 'in 1 day'
    assert countdown_text(now - timedelta(minutes=5), now) == 'On now'


def test_next_shift_picks_soonest_unfinished_and_skips_declined(app):
    now = datetime.now()
    add_shift('alice', now - timedelta(days=1), title='Last week')                  # over
    add_shift('alice', now + timedelta(hours=2), status='rejected', title='Declined')
    later = add_shift('alice', now + timedelta(days=3), title='Later')
    soon = add_shift('alice', now + timedelta(days=1), status='pending', title='Soon')
    add_shift('bob', now + timedelta(hours=1), title='Bobs')
    assert next_shift_for(uid('alice'), now).shift.event_id == soon.id
    # a shift already under way still counts until it ends
    on_now = add_shift('alice', now - timedelta(hours=1), hours=3, title='On now')
    assert next_shift_for(uid('alice'), now).shift.event_id == on_now.id
    assert later.id != on_now.id


def test_dashboard_card(app, alice):
    assert 'id="dashNextShift"' not in alice.get('/dashboard').get_data(as_text=True)   # hidden: no shift

    ev = add_shift('alice', datetime.now() + timedelta(days=2, hours=3, minutes=10), title='Winter Gala',
                   location='Town Hall, 1 High St', role='Lighting')
    html = alice.get('/dashboard').get_data(as_text=True)
    assert 'id="dashNextShift"' in html
    assert 'Winter Gala' in html and 'Lighting' in html and 'Town Hall, 1 High St' in html
    assert 'in 2 days 3 h' in html
    assert 'https://www.google.com/maps/search/?api=1&amp;query=Town%20Hall%2C%201%20High%20St' in html
    assert f'/events/{ev.id}' in html


def test_dashboard_card_prefers_shift_location_and_hides_directions_without_one(app, alice):
    add_shift('alice', datetime.now() + timedelta(hours=5), location='Town Hall', shift_location='Loading dock, 12 Smith St')
    html = alice.get('/dashboard').get_data(as_text=True)
    assert 'query=Loading%20dock%2C%2012%20Smith%20St' in html

    # A room name isn't an address: a map search for "Main Hall" finds somewhere random (QC #22)
    ShiftAssignment.query.delete()
    add_shift('alice', datetime.now() + timedelta(hours=5), location='Main Hall')
    html = alice.get('/dashboard').get_data(as_text=True)
    assert 'Main Hall' in html and 'Directions' not in html

    ShiftAssignment.query.delete()
    add_shift('alice', datetime.now() + timedelta(hours=5), location=None)
    html = alice.get('/dashboard').get_data(as_text=True)
    assert 'id="dashNextShift"' in html and 'Directions' not in html


# ── Paste a list of names ────────────────────────────────────────────────────

class P:
    def __init__(self, username, display=None):
        self.username, self.display_name = username, display

    @property
    def shown_name(self):
        return self.display_name or self.username


def test_split_names():
    assert split_names('Sam Jones, priya\n\n  - Alex  K \n1. Jo\n• sam   jones;Ana') == \
        ['Sam Jones', 'priya', 'Alex K', 'Jo', 'Ana']
    assert split_names('  \n , ') == []
    assert norm('  Émma   SMITH ') == 'emma smith' and norm('@alice') == 'alice'


def test_match_names_statuses():
    people = [P('sjones', 'Sam Jones'), P('ssmith', 'Sam Smith'), P('priya', 'Priya Patel'),
              P('alexk', 'Alex King'), P('jo1', 'Jo Lee'), P('jo2', 'Jo Lee'), P('zoe', 'Zoë Brown')]
    res = {r['input']: r for r in match_names(
        'sam  JONES\nPRIYA\nSam\nJo Lee\nalex k\nzoe brown\nNobody Here', people)}
    assert res['sam JONES']['status'] == 'matched' and res['sam JONES']['users'][0].username == 'sjones'
    assert res['PRIYA']['status'] == 'matched'                                 # username
    assert res['zoe brown']['status'] == 'matched'                             # accents don't matter
    assert res['Sam']['status'] == 'ambiguous' and len(res['Sam']['users']) == 2
    assert res['Jo Lee']['status'] == 'ambiguous' and len(res['Jo Lee']['users']) == 2   # two people share it
    assert res['alex k']['status'] == 'ambiguous'                               # partly fits: a person checks it
    assert [u.username for u in res['alex k']['users']] == ['alexk']
    assert res['Nobody Here']['status'] == 'not_found' and res['Nobody Here']['users'] == []


def test_match_names_endpoint(app, admin, alice):
    db.session.add_all([User(username='sjones', display_name='Sam Jones', user_role='crew'),
                        User(username='ssmith', display_name='Sam Smith', user_role='staff'),
                        User(username='kid', display_name='Kid Actor', user_role='crew', is_cast=True)])
    db.session.commit()
    eid = mk(admin)
    assert admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice')}).status_code == 200

    assert alice.post(f'/events/{eid}/team/match-names', json={'text': 'Sam'}).status_code == 403
    assert admin.post(f'/events/{eid}/team/match-names', json={'text': '  '}).status_code == 400

    r = admin.post(f'/events/{eid}/team/match-names', json={'text': 'ALICE,  sam jones\nSam\nKid Actor, Nobody'})
    assert r.status_code == 200
    e = {x['input']: x for x in r.get_json()['entries']}
    assert e['ALICE']['status'] == 'matched' and e['ALICE']['users'][0]['on_event'] is True
    assert e['sam jones']['status'] == 'matched' and e['sam jones']['users'][0]['id'] == uid('sjones')
    assert e['sam jones']['users'][0]['on_event'] is False
    assert e['Sam']['status'] == 'ambiguous' and {u['username'] for u in e['Sam']['users']} == {'sjones', 'ssmith'}
    assert e['Kid Actor']['status'] == 'not_found'                     # cast are added from the Cast page
    assert e['Nobody']['status'] == 'not_found'
    assert ShiftAssignment.query.count() == 1                          # matching saves nothing

    # the people picked then go through bulk-add, with its clash checks
    ids = [e['sam jones']['users'][0]['id'], uid('ssmith'), uid('alice')]
    r = admin.post(f'/events/{eid}/team/bulk-add', json={'user_ids': ids, 'role': 'Crew'})
    body = r.get_json()
    assert body['added'] == 2 and [s['name'] for s in body['skipped'] if s['clash']] == ['alice']
    assert CrewAssignment.query.filter_by(event_id=eid).count() == 3


def test_event_page_has_paste_names(app, admin):
    eid = mk(admin)
    assert 'data-act="paste-names"' in admin.get(f'/events/{eid}').get_data(as_text=True)


# ── Consumables Undo ─────────────────────────────────────────────────────────

def test_consumables_minus_one_then_undo(app, admin, alice):
    cid = admin.post('/consumables/add', json={'name': 'Gaffer', 'unit': 'rolls', 'quantity': 4,
                                                'low_threshold': 3}).get_json()['id']
    r = alice.post(f'/consumables/{cid}/use', json={'amount': 1}).get_json()
    assert r['item']['quantity'] == 3 and r['item']['is_low'] is True
    undone = alice.post(f"/consumables/movement/{r['movement']['id']}/undo").get_json()
    assert undone['item']['quantity'] == 4 and undone['item']['is_low'] is False   # what the row and Low pill show
    page = alice.get('/consumables').get_data(as_text=True)
    assert "action: { label: 'Undo'" in page and '/consumables/movement/' in page
    detail = alice.get(f'/consumables/{cid}').get_data(as_text=True)
    assert 'swConsUndo:' in detail


def test_match_names_surname_first_notes_and_initials():
    people = [P('jonah', 'Jonah Okafor'), P('ravi', 'Ravi Singh'), P('bea', 'Bea Nguyen'),
              P('callum', 'Callum Morris'), P('mina', 'Mina Park'), P('tessa1', 'Tessa Lee'),
              P('tessa2', 'Tessa Lim')]
    res = {r['input']: r for r in match_names('okafor, jonah\nravi singh (lx)\nBea N.\nCallum\nTessa\nMina, Ravi', people)}
    assert res['jonah okafor']['status'] == 'matched'                      # one person, not two
    assert res['ravi singh']['status'] == 'matched'                        # note in brackets dropped
    assert res['Bea N']['status'] == 'ambiguous' and [u.username for u in res['Bea N']['users']] == ['bea']
    assert res['Callum']['status'] == 'matched'                            # only one Callum
    assert res['Tessa']['status'] == 'ambiguous' and len(res['Tessa']['users']) == 2
    assert res['Mina']['status'] == 'matched'                              # an ordinary comma list still splits
