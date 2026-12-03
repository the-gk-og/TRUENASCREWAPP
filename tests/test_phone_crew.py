"""Phone-crew QC fixes (qc/phone-crew.md): search finds consumables, people and help; the
dashboard shows shifts waiting for you and swaps up for grabs; shifts go by their own name;
an event isn't listed three times; the untrained-shift warning; notification settings split
for crew and admins; swap pushes; and the Training page's "what now?".
Run: pytest tests/test_phone_crew.py"""
from datetime import datetime, timedelta

from extensions import db
from models import Consumable, Event, EventTime, Shift, ShiftAssignment, User
from models_training import Skill, SkillAssessor, RoleSkillRequirement
from routes.crew import event_rows, looks_like_address, shift_name
from tests.test_events import app, admin, alice, client_for, uid, mk, ics_path   # noqa: F401  (fixtures)
from tests.test_web_push import pushes, subscribe                                # noqa: F401

SOON = datetime.now().replace(second=0, microsecond=0) + timedelta(days=3)


def iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M')


def shift_for(username, title='Bump-in crew', role='Stage hand', start=SOON, status='pending', event_title='Spring Showcase'):
    ev = Event(title=event_title, event_date=start, event_end_date=start + timedelta(hours=4), location='Main Hall')
    db.session.add(ev)
    db.session.flush()
    sh = Shift(event_id=ev.id, title=title, role=role, shift_date=start, shift_end_date=start + timedelta(hours=4),
               is_open=False, created_by='boss')
    db.session.add(sh)
    db.session.flush()
    a = ShiftAssignment(shift_id=sh.id, user_id=uid(username), status=status)
    db.session.add(a)
    db.session.commit()
    return ev, sh, a


def search(c, q):
    r = c.get('/api/search', query_string={'q': q})
    assert r.status_code == 200
    return {g['label']: g['hits'] for g in r.get_json()['groups']}


# ── #5 search ────────────────────────────────────────────────────────────────

def test_search_finds_consumables_people_and_help(app, alice):
    db.session.add(Consumable(name='Gaffer tape', category='Tape', unit='rolls', quantity=3, low_threshold=4))
    bob = User.query.filter_by(username='bob').first()
    bob.display_name = 'Jo Park'
    db.session.commit()
    shift_for('bob', event_title='Winter Gala')

    g = search(alice, 'gaffer tape')
    assert [h['title'] for h in g['Consumables']] == ['Gaffer tape']
    assert '3 rolls in stock (low)' in g['Consumables'][0]['meta']

    # A crew member finds a person by name or username, and goes to the event they're on next
    for q in ('jo park', 'bob'):
        hit = search(alice, q)['People'][0]
        assert hit['title'] == 'Jo Park' and 'Winter Gala' in hit['meta'] and hit['url'].endswith('#team')

    # Help pages match on their keywords too
    assert any(h['title'] == 'Swapping shifts' for h in search(alice, 'swap')['Help'])


def test_search_people_skips_cast_and_people_crew_cant_open(app, alice):
    db.session.add(User(username='castkid', is_cast=True, user_role='cast'))
    db.session.add(User(username='idle_ian', user_role='crew'))      # on nothing: crew have nowhere to go
    db.session.commit()
    assert 'People' not in search(alice, 'castkid')
    assert 'People' not in search(alice, 'idle_ian')
    assert search(alice, 'alice')['People'][0]['title'] == 'alice (you)'


# ── #8, #9 dashboard ─────────────────────────────────────────────────────────

def test_dashboard_shows_pending_shifts_and_swaps_by_shift_name(app, admin, alice):
    _, _, a = shift_for('alice', title='Fly operator', role='Stage hand')
    html = alice.get('/dashboard').get_data(as_text=True)
    assert 'Waiting for you' in html and 'Fly operator · Spring Showcase' in html
    assert f'/crew/my-schedule#a{a.id}' in html

    # bob offers his shift to anyone: alice sees it's up for grabs
    # (two days later, so it doesn't clash with alice's own shift: clashing offers are hidden)
    _, _, b = shift_for('bob', title='Bump-in crew', status='accepted', event_title='Winter Gala',
                        start=SOON + timedelta(days=2))
    bob = client_for(app, 'bob')
    assert bob.post(f'/shifts/assignment/{b.id}/swap', json={}).status_code == 200
    html = alice.get('/dashboard').get_data(as_text=True)
    assert '1 shift up for grabs' in html and 'Bump-in crew · Winter Gala' in html


def test_shift_name_falls_back_to_role():
    assert shift_name(Shift(title='Bump-in crew', role='Stage hand')) == 'Bump-in crew'
    assert shift_name(Shift(title='', role='Sound')) == 'Sound'
    assert shift_name(Shift(title=' ', role=None)) == 'Shift'


def test_my_schedule_uses_names_warns_untrained_and_says_you(app, admin, alice):
    skill = Skill(name='Fly rail', is_active=True)
    db.session.add(skill)
    db.session.flush()
    db.session.add(RoleSkillRequirement(skill_id=skill.id, role='Stage hand'))
    db.session.commit()
    _, _, a = shift_for('alice', title='Fly operator', role='Stage hand')
    html = alice.get('/crew/my-schedule').get_data(as_text=True)
    assert 'Fly operator' in html and 'Needs training: Fly rail' in html
    assert f'data-accept="{a.id}" data-missing="Fly rail"' in html
    # Accept comes first on the button row
    assert html.index(f'data-accept="{a.id}"') < html.index(f'data-decline="{a.id}"')

    # A swap alice offered says "Offered by you", not her username
    _, _, mine = shift_for('alice', title='Sound', role='Sound', status='accepted', event_title='Gala')
    alice.post(f'/shifts/assignment/{mine.id}/swap', json={})
    bob = client_for(app, 'bob')
    sw = bob.get('/crew/my-schedule').get_data(as_text=True)
    assert 'Offered by alice' in sw
    assert bob.post(f'/shifts/swaps/{mine.swaps[0].id}/claim').status_code == 200
    html = bob.get('/crew/my-schedule').get_data(as_text=True)
    assert 'claimed by you' in html


# ── #11 an event once, not three times ───────────────────────────────────────

def test_event_rows_merge_labeled_times():
    start = SOON.replace(hour=18, minute=30)
    e = Event(title='Spring Showcase', event_date=start, event_end_date=start + timedelta(hours=3))
    e.times = [EventTime(label='Bump-in', start_time=start - timedelta(hours=4), end_time=start - timedelta(hours=1)),
               EventTime(label='Show', start_time=start, end_time=start + timedelta(hours=3))]
    rows = event_rows([e], datetime.now())
    assert len(rows) == 1
    assert [t['label'] for t in rows[0]['times']] == ['Bump-in', 'Show']
    assert rows[0]['start'] == start - timedelta(hours=4)


def test_dashboard_and_feeds_list_an_event_once(app, admin, alice):
    start = SOON.replace(hour=18, minute=30)
    eid = mk(admin, title='Spring Showcase', event_date=iso(start), event_end_date=iso(start + timedelta(hours=3)),
             times=[{'label': 'Bump-in', 'start': iso(start - timedelta(hours=4)), 'end': iso(start - timedelta(hours=1))},
                    {'label': 'Show', 'start': iso(start), 'end': iso(start + timedelta(hours=3))}])
    html = alice.get('/dashboard').get_data(as_text=True)
    events = html[html.index('Upcoming events'):]
    assert events.count(f'/events/{eid}"') == 1 and 'Spring Showcase - Show' not in events
    assert 'Bump-in' in events and 'Show 6:30 PM' in events

    r = alice.get('/api/calendar/feed', query_string={
        'start': iso(start - timedelta(days=1)), 'end': iso(start + timedelta(days=1)), 'shifts': 'none'})
    assert sorted(i['title'] for i in r.get_json()) == ['Spring Showcase - Bump-in', 'Spring Showcase - Show']

    admin.post(f'/events/{eid}/team/add', json={'user_id': uid('alice'), 'role': 'Sound',
                                                'start': iso(start - timedelta(hours=4)), 'end': iso(start + timedelta(hours=3))})
    sh = Shift.query.filter_by(event_id=eid).first()
    sh.title = 'Sound op'
    db.session.commit()
    body = app.test_client().get(ics_path(alice)).data.decode().replace('\r\n ', '')
    assert body.count('BEGIN:VEVENT') == 3                     # Bump-in, Show, and her shift
    assert 'SUMMARY:Spring Showcase\r\n' not in body
    assert 'SUMMARY:Sound op shift · Spring Showcase' in body and 'Role: Sound' in body


def test_directions_only_for_addresses():
    assert looks_like_address('12 Smith St') and looks_like_address('Town Hall, Newtown')
    assert not looks_like_address('Main Hall') and not looks_like_address('')


# ── #17 notification settings, swap pushes ───────────────────────────────────

def test_push_kinds_split_for_crew_and_admins(app, admin, alice):
    crew = {k['key']: k for k in alice.get('/push/preferences').get_json()['kinds']}
    assert 'shift_declined' not in crew and crew['shift_swap']['group'] == 'mine'
    boss = {k['key']: k for k in admin.get('/push/preferences').get_json()['kinds']}
    assert boss['shift_declined']['group'] == 'look_after'
    # someone chosen to hear about shift cover sees it too
    assert admin.put('/admin/api/notifications', json={'user_ids': [uid('alice')]}).status_code == 200
    assert 'shift_declined' in {k['key'] for k in alice.get('/push/preferences').get_json()['kinds']}


def test_swap_offer_and_approval_are_pushed(app, admin, alice, pushes):
    subscribe(alice, 'https://push.example.test/alice-phone')
    bob = client_for(app, 'bob')
    subscribe(bob, 'https://push.example.test/bob-phone')
    _, _, b = shift_for('bob', title='Bump-in crew', status='accepted')
    assert bob.post(f'/shifts/assignment/{b.id}/swap', json={'to_user_ids': [uid('alice')]}).status_code == 200
    assert [(ep, p['title']) for ep, p in pushes] == [('https://push.example.test/alice-phone', 'bob is offering you a shift')]
    assert 'Bump-in crew · Spring Showcase' in pushes[0][1]['body']
    pushes.clear()
    swap_id = b.swaps[0].id
    assert alice.post(f'/shifts/swaps/{swap_id}/claim').status_code == 200
    assert ('https://push.example.test/bob-phone', 'alice has claimed your shift') in [(ep, p['title']) for ep, p in pushes]
    pushes.clear()
    assert admin.post(f'/shifts/swaps/{swap_id}/approve', json={}).status_code == 200
    assert sorted(ep for ep, p in pushes if p['title'] == 'Shift swap approved') == [
        'https://push.example.test/alice-phone', 'https://push.example.test/bob-phone']
    # turned off: nothing more
    pushes.clear()
    alice.put('/push/preferences', json={'kinds': {'shift_swap': False}})
    _, _, b2 = shift_for('bob', title='Strike', status='accepted')
    bob.post(f'/shifts/assignment/{b2.id}/swap', json={'to_user_ids': [uid('alice')]})
    assert pushes == []


# ── #16 training "what now?" ─────────────────────────────────────────────────

def test_training_page_says_who_can_sign_you_off(app, admin, alice):
    skill = Skill(name='Fly rail', is_active=True)
    db.session.add(skill)
    db.session.flush()
    db.session.add(SkillAssessor(skill_id=skill.id, user_id=uid('bob')))
    db.session.commit()
    html = alice.get('/training').get_data(as_text=True)
    assert 'Want to do this? Ask bob, or an admin to show you' in html
    assert 'How sign-offs work' in html and '/help/glossary' in html
