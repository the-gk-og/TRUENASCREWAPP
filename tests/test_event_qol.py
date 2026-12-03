"""Small quality-of-life bits: search finds running order acts, previous / next event on the
event page, and the show caller's keyboard hint.
Run: pytest tests/test_event_qol.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                  # noqa: E402
from models import User                                    # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)
from tests.test_running_order import add                   # noqa: E402


def search(c, q):
    return {g['label']: g['hits'] for g in c.get('/api/search', query_string={'q': q}).get_json()['groups']}


def setup_show(admin):
    eid = mk(admin, title='Spring Concert', event_date='2026-03-12T18:00', event_end_date='2026-03-12T21:00')
    band = add(admin, eid, 'The Openers', kind='Band',
               performers='Alex Example\nSam Sample', equipment='Bass amp\n2 vocal mics')
    song = add(admin, eid, 'Opening Number', parent_id=band, performers='Jo Placeholder')
    other = add(admin, eid, 'Choir', performers='Year 7 choir', equipment='Choir mics')
    return eid, band, song, other


def test_search_finds_acts_by_performer(app, admin, alice):
    eid, band, song, _ = setup_show(admin)
    hits = search(alice, 'alex')['Running order']              # any crew member, not just managers
    assert len(hits) == 1
    h = hits[0]
    assert h['title'] == 'The Openers'
    assert 'Spring Concert' in h['meta'] and '12 Mar 2026' in h['meta'] and 'With Alex Example' in h['meta']
    assert 'Sam Sample' not in h['meta']                        # only the line that matched
    assert h['url'] == f'/events/{eid}?ro={band}#run'

    # A song is shown with the act it belongs to, and links to the song itself
    s = search(alice, 'jo placeholder')['Running order'][0]
    assert s['title'] == 'Opening Number · in The Openers' and s['url'].endswith(f'?ro={song}#run')


def test_search_finds_acts_by_equipment_and_title(app, admin):
    eid, band, _, other = setup_show(admin)
    hits = search(admin, 'bass amp')['Running order']           # every word must match
    assert [h['title'] for h in hits] == ['The Openers'] and 'Needs Bass amp' in hits[0]['meta']
    assert {h['title'] for h in search(admin, 'mics')['Running order']} == {'The Openers', 'Choir'}
    assert [h['title'] for h in search(admin, 'choir')['Running order']] == ['Choir']
    assert 'Running order' not in search(admin, 'bass choir')    # no single act has both
    assert 'Running order' not in search(admin, 'nobody here')


def test_search_lists_every_event_an_act_is_in(app, admin):
    a = mk(admin, title='Autumn Show', event_date='2026-10-01T18:00', event_end_date='2026-10-01T21:00')
    b = mk(admin, title='Winter Show', event_date='2026-12-01T18:00', event_end_date='2026-12-01T21:00')
    add(admin, a, 'Duet', performers='Alex Example')
    add(admin, b, 'Trio', performers='Alex Example\nSam Sample')
    hits = search(admin, 'alex example')['Running order']
    assert [h['title'] for h in hits] == ['Trio', 'Duet']        # newest event first, like the Events group
    assert 'Winter Show' in hits[0]['meta'] and 'Autumn Show' in hits[1]['meta']


def test_search_is_crew_only(app, admin):
    setup_show(admin)
    db.session.add(User(username='cassie', is_cast=True, user_role='cast', email='c@x.test'))
    db.session.commit()
    r = client_for(app, 'cassie').get('/api/search?q=alex')
    assert r.status_code == 302                                 # cast are sent to their own page, as before
    assert app.test_client().get('/api/search?q=alex').status_code in (302, 401)


def test_event_page_highlights_from_search(app, admin):
    eid, band, _, _ = setup_show(admin)
    html = admin.get(f'/events/{eid}?ro={band}').data.decode()
    assert 'event-nav.js' in html


def test_previous_and_next_event(app, admin, alice):
    first = mk(admin, title='First', event_date='2026-01-05T18:00', event_end_date='2026-01-05T20:00')
    third = mk(admin, title='Third', event_date='2026-03-05T18:00', event_end_date='2026-03-05T20:00')
    second = mk(admin, title='Second', event_date='2026-02-05T18:00', event_end_date='2026-02-05T20:00')
    twin = mk(admin, title='Second twin', event_date='2026-02-05T18:00', event_end_date='2026-02-05T20:00')

    def nav(eid):
        html = alice.get(f'/events/{eid}').data.decode()
        nav = html.split('class="ev-adjacent"', 1)[1].split('</nav>', 1)[0]
        prev = nxt = None
        for part in nav.split('<a ')[1:]:
            href = part.split('href="', 1)[1].split('"', 1)[0]
            target = int(href.rstrip('/').split('/')[-1])
            if 'data-adjacent="["' in part:
                prev = target
            if 'data-adjacent="]"' in part:
                nxt = target
        return prev, nxt, nav

    # Chronological, not by when they were added; same start time falls back to the id
    assert nav(first)[:2] == (None, second)
    assert nav(second)[:2] == (first, twin)
    assert nav(twin)[:2] == (second, third)
    assert nav(third)[:2] == (twin, None)

    # Hovering says which event and when, and the key to press
    tip = nav(second)[2]
    assert 'title="Previous event: First, Mon 05 Jan 2026 (press [)"' in tip
    assert 'title="Next event: Second twin, Thu 05 Feb 2026 (press ])"' in tip


def test_show_caller_keys_hint(app, admin, alice):
    eid = mk(admin)
    page = admin.get(f'/events/{eid}/show').data.decode()
    assert 'id="scKeys"' in page and 'id="scKeysBox"' in page
    assert '<kbd>U</kbd>' in page and '<kbd>Page Down</kbd>' in page and '<kbd>F</kbd>' in page
    view = alice.get(f'/events/{eid}/show').data.decode()      # view only: just full screen
    assert 'id="scKeys"' in view and '<kbd>F</kbd>' in view
    assert '<kbd>U</kbd>' not in view and 'Page Down' not in view


def test_search_lists_the_next_event_first(app, admin):
    """'band rehearsal' should show the next rehearsal first, not the one furthest in the future."""
    from datetime import datetime, timedelta
    for days in (300, 2, 60, -30):
        d = (datetime.now() + timedelta(days=days)).replace(second=0, microsecond=0)
        mk(admin, title=f'Band rehearsal {days}', event_date=d.strftime('%Y-%m-%dT%H:%M'),
           event_end_date=(d + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M'))
    titles = [h['title'] for h in search(admin, 'band rehearsal')['Events']]
    assert titles == ['Band rehearsal 2', 'Band rehearsal 60', 'Band rehearsal 300', 'Band rehearsal -30']
