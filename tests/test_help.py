"""Help wiki: every topic renders, links resolve, nav links in, access rules.  Run: pytest tests/test_help.py"""
import os
import re

from tests.test_event_tasks import app, admin, alice, client_for  # noqa: F401
from extensions import db
from models import User
from routes.help import SECTIONS, TOPICS

TOPIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'templates', 'help', 'topics')


def test_every_topic_has_a_page_and_every_page_a_topic():
    files = {f[:-5] for f in os.listdir(TOPIC_DIR) if f.endswith('.html')}
    slugs = [t.slug for t in TOPICS]
    assert len(slugs) == len(set(slugs))
    assert files == set(slugs)


def test_index_lists_every_topic(app, alice):
    r = alice.get('/help')
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for t in TOPICS:
        assert f'href="/help/{t.slug}"' in html
        assert t.title.replace("'", '&#39;') in html
    for name, _ in SECTIONS:
        assert name in html


def test_every_topic_renders_with_working_links(app, alice):
    for t in TOPICS:
        r = alice.get(f'/help/{t.slug}')
        assert r.status_code == 200, t.slug
        html = r.get_data(as_text=True)
        assert 'hw-body' in html
        # Links between help pages point at real topics.
        for target in re.findall(r'href="/help/([a-z0-9-]+)"', html):
            assert alice.get(f'/help/{target}').status_code == 200, (t.slug, target)


def test_covers_the_main_features(app, alice):
    text = ' '.join(alice.get(f'/help/{t.slug}').get_data(as_text=True) for t in TOPICS)
    for phrase in ('Import spreadsheet', 'Word', 'Offer swap', 'Take this shift', 'Give calls',
                   'Backstage display', 'Start the show', 'Equipment needed', 'Performers',
                   'Held for the event', 'Print contents label', 'Report a fault', 'shopping list',
                   'Scan badge', 'pairing code', 'Send a test', 'Add to Apple / Outlook', 'Call sheet',
                   'signed off', 'Changeovers', 'My unavailability', 'Words we use', 'Common questions',
                   'Show caller', 'Save as template', 'Suggest from running order', 'New poll',
                   'Sticker sheets'):
        assert phrase in text, phrase


def test_unknown_topic_is_404(app, alice):
    assert alice.get('/help/nope').status_code == 404


def test_nav_has_help_link(app, alice, admin):
    for c in (alice, admin):
        html = c.get('/help').get_data(as_text=True)
        assert html.count('href="/help"') >= 2          # sidebar + user menu
        assert 'aria-current="page"' in html


def test_needs_login_and_crew(app):
    r = app.test_client().get('/help/events')
    assert r.status_code in (302, 401)
    db.session.add(User(username='cassie', is_cast=True, user_role='cast'))
    db.session.commit()
    r = client_for(app, 'cassie').get('/help')
    assert r.status_code == 302 and '/help' not in r.headers['Location']


def test_dashboard_has_help(app, alice):
    from routes.help import FEATURED
    r = alice.get('/dashboard')
    if r.status_code in (301, 302):
        r = alice.get(r.headers['Location'])
    html = r.get_data(as_text=True)
    assert 'Help &amp; how-to' in html and 'action="/help"' in html
    for slug in FEATURED:
        assert f'href="/help/{slug}"' in html


def test_search_prefill(app, alice):
    html = alice.get('/help?q=swap').get_data(as_text=True)
    assert 'value="swap"' in html
    html = alice.get('/help?q="><script>').get_data(as_text=True)
    assert '"><script>' not in html
