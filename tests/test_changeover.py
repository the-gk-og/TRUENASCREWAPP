"""Changeovers: what goes on and comes off stage between acts, from each act's equipment list.
Run: pytest tests/test_changeover.py"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import changeover as co                       # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)
from tests.test_running_order import add, order              # noqa: E402


@pytest.mark.parametrize('text,key,qty', [
    ('Vocal mic x2', 'vocal mic', 2),
    ('2 vocal mics', 'vocal mic', 2),
    ('2x Vocal Mic', 'vocal mic', 2),
    ('2 x vocal microphones', 'vocal mic', 2),
    ('Vocal mics (2)', 'vocal mic', 2),
    ('Vocal mic × 3', 'vocal mic', 3),
    ('Mics: 3', 'mic', 3),
    ('Two guitar amps', 'guitar amp', 2),
    ('Drums', 'drums', 1),
    ('Drum kit', 'drums', 1),
    ('Bass amp', 'bass amp', 1),
    ('Guitar amp (their own)', 'guitar amp', 1),
    ('Riser 8x4', 'riser 8x4', 1),                 # a size, not a count
    ('Keyboards', 'keys', 1),
])
def test_parse_item(text, key, qty):
    it = co.parse_item(text)
    assert (it.key, it.qty) == (key, qty)


def test_parse_list_adds_repeats_and_splits_commas():
    items = co.parse('- Vocal mic\nvocal mics x2\nDI box, Guitar stand (with capo; spare)\n\n')
    assert {k: i.qty for k, i in items.items()} == {'vocal mic': 3, 'di box': 1, 'guitar stand': 1}
    assert co.parse(None) == {} and co.parse('   ') == {}


def texts(rows):
    return [r['text'] for r in rows]


def test_diff_add_remove_keep():
    d = co.diff('Vocal mic x2\nDrums\nBass amp', '3 vocal mics\nKeyboard\nBass amps')
    assert texts(d['add']) == ['Vocal mic', 'Keyboard']
    assert texts(d['remove']) == ['Drums']
    assert texts(d['keep']) == ['Vocal mic ×2', 'Bass amp']
    assert d['changes'] == 3


def test_diff_fewer_of_something():
    d = co.diff('Vocal mic x4', 'vocal mic')
    assert texts(d['remove']) == ['Vocal mic ×3'] and texts(d['keep']) == ['Vocal mic'] and not d['add']


def test_suggested_length():
    assert co.suggest_minutes(co.diff('Mic', 'mic')) == 0               # nothing moves
    assert co.suggest_minutes(co.diff('Mic', 'Mic\nMusic stand')) == 5  # small changes: 5 min minimum
    big = co.diff('Drums\nBass amp\nGuitar amp x2\nVocal mic x4', 'Piano\nVocal mic')
    assert 15 <= co.suggest_minutes(big) <= 30
    assert co.suggest_minutes(co.diff('', '\n'.join(f'Thing {i} x5' for i in range(20)))) == 20   # capped
    # 24 chairs and 24 stands is a few minutes' work for a crew, not half an hour
    assert co.suggest_minutes(co.diff('Vocal mic', 'Chairs x24\nMusic stands x24\nKick drum mic')) == 10


def act(i, title, equipment='', quiet=False):
    return {'id': i, 'title': title, 'equipment': equipment, 'quiet': quiet}


def test_annotate_skips_gaps_and_acts_without_a_list():
    acts = [act(1, 'Band A', 'Drums\nVocal mic x2'),
            act(2, 'Changeover', quiet=True),
            act(3, 'Band B', 'Vocal mic x2\nPiano'),
            act(4, 'Speech'),                                   # nothing listed: skipped
            act(5, 'Band C', 'Piano\nCello'),
            act(6, 'Band D', 'Piano\nCello')]
    co.annotate(acts)
    first = acts[1]['changeover']                               # shown under the changeover row
    assert (first['from_title'], first['to_title'], first['gap_id']) == ('Band A', 'Band B', 2)
    assert texts(first['add']) == ['Piano'] and texts(first['remove']) == ['Drums']
    assert acts[0]['changeover'] is None and acts[2]['changeover'] is None
    second = acts[3]['changeover']                              # under the speech, B -> C
    assert (second['from_id'], second['to_id'], second['gap_id']) == (3, 5, None)
    assert texts(second['add']) == ['Cello'] and texts(second['remove']) == ['Vocal mic ×2']
    third = acts[4]['changeover']                               # C -> D: nothing changes
    assert third['changes'] == 0 and third['minutes'] == 0 and third['next_to_prev']
    assert acts[5]['changeover'] is None


def test_running_order_json_and_pdf(app, admin):
    eid = mk(admin)
    a = add(admin, eid, 'The Openers', kind='Band', duration='20 min', equipment='Drums\nVocal mic x2\nBass amp')
    add(admin, eid, 'Song', parent_id=a, duration='3:00')
    add(admin, eid, 'Headliner', kind='Band', duration='40 min', equipment='Drum kit\n3 vocal mics\nKeyboard')
    p = order(admin, eid)
    c = p['acts'][0]['changeover']
    assert texts(c['add']) == ['Vocal mic', 'Keyboard'] and texts(c['remove']) == ['Bass amp']
    assert texts(c['keep']) == ['Drum kit', 'Vocal mic ×2'] and c['minutes'] == 5 and c['gap_id'] is None
    assert p['acts'][1]['changeover'] is None
    r = admin.get(f'/events/{eid}/export-pdf?parts=run')
    assert r.status_code == 200 and r.data[:4] == b'%PDF'
