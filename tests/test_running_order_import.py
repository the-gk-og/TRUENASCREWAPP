"""Pasting a running order from Word / Excel / Docs, or typed text, and the acts' performers and
equipment. Run: pytest tests/test_running_order_import.py"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                           # noqa: E402
from models import CrewRunItem                                      # noqa: E402
from services.running_order import parse_table, parse_text          # noqa: E402
from tests.test_events import app, admin, alice, client_for, mk     # noqa: E402,F401  (fixtures)

# Shaped like a school concert's Word table: a number column, songs inside the name cell,
# people and gear in their own columns, and a merged INTERVAL row.
WORD_TABLE = [
    ['Act', 'Group/name', 'Timing', 'Students', 'Equipment requirements'],
    ['1', 'Concert Band:\n1- Surprise Symphony - Haydn\n2- Morning\n3. Jingle Bells', '15mins',
     'Primary and Concert Band', 'Stands. Lots of chairs.\nBass amp'],
    ['2', 'Vocal Group\n1- A Million Dreams2- Scarborough Fair', '7mins', '', '5 dynamic mics'],
    ['3', 'Night and Day', '3mins', 'Student A', 'Acoustic guitar'],
    ['INTERVAL'],
    ['4', 'Dance Troupe- Let’s Get Loud', '2mins', 'Dance Troupe', 'Backing track'],
]


def test_parse_word_table():
    acts = parse_table(WORD_TABLE)
    assert [a['title'] for a in acts] == ['Concert Band', 'Vocal Group', 'Night and Day', 'INTERVAL',
                                          'Dance Troupe- Let’s Get Loud']
    band = acts[0]
    assert [s['title'] for s in band['songs']] == ['Surprise Symphony - Haydn', 'Morning', 'Jingle Bells']
    assert band['duration'] == '15mins'
    assert band['performers'] == 'Primary and Concert Band'
    assert band['equipment'] == 'Stands. Lots of chairs.\nBass amp'
    assert [s['title'] for s in acts[1]['songs']] == ['A Million Dreams', 'Scarborough Fair']   # run-together line split
    assert acts[3]['kind'] == 'Interval' and acts[3]['songs'] == []
    assert acts[2]['songs'] == []


def test_parse_table_without_header():
    acts = parse_table([['1', 'Openers', '30 min', 'Band', 'Own kit'], ['2', 'Headliner', '1h', 'Band', '']])
    assert [(a['title'], a['duration'], a['kind'], a['notes']) for a in acts] == [
        ('Openers', '30 min', 'Band', 'Own kit'), ('Headliner', '1h', 'Band', '')]


def test_parse_text_lines():
    acts = parse_text('The Openers | 30 min | Band\n- First | 3:45\n  Second\t4:10\n2. Changeover | 15 min\nHeadliner')
    assert [(a['title'], [s['title'] for s in a['songs']]) for a in acts] == [
        ('The Openers', ['First', 'Second']), ('Changeover', []), ('Headliner', [])]
    assert acts[0]['songs'][1]['duration'] == '4:10'
    assert acts[1]['kind'] == 'Changeover'
    # A typed header row names the columns
    acts = parse_text('Name | Length | Performers | Equipment\nBand A | 20 min | Sam, Jo | 2 mics')
    assert (acts[0]['title'], acts[0]['performers'], acts[0]['equipment']) == ('Band A', 'Sam, Jo', '2 mics')


def test_import_route_table_and_text(app, admin, alice):
    eid = mk(admin)
    r = admin.post(f'/events/{eid}/running-order/import', json={'table': WORD_TABLE})
    assert r.status_code == 200, r.get_json()
    assert (r.get_json()['acts'], r.get_json()['songs']) == (5, 5)
    p = admin.get(f'/events/{eid}/running-order').get_json()
    assert p['acts'][0]['performers'] == 'Primary and Concert Band'
    assert p['acts'][0]['equipment'].startswith('Stands')
    assert p['acts'][0]['minutes'] == 15
    assert p['acts'][3]['quiet'] is True                      # the interval
    # Text is added after what's there
    assert admin.post(f'/events/{eid}/running-order/import', json={'text': 'Encore | 5 min'}).status_code == 200
    assert admin.get(f'/events/{eid}/running-order').get_json()['acts'][-1]['title'] == 'Encore'
    # Only managers; nothing found is an error, not an empty success
    assert alice.post(f'/events/{eid}/running-order/import', json={'text': 'X'}).status_code == 403
    assert admin.post(f'/events/{eid}/running-order/import', json={'text': '  \n '}).status_code == 400
    assert admin.post(f'/events/{eid}/running-order/import', json={'table': 'nope'}).status_code == 400


def test_edit_keeps_performers_unless_sent(app, admin):
    eid = mk(admin)
    r = admin.post(f'/events/{eid}/crew-run/add', json={'title': 'Band', 'performers': 'Sam', 'equipment': 'Mic'})
    iid = r.get_json()['id']
    admin.put(f'/events/crew-run/{iid}/edit', json={'title': 'Band 2'})          # quick edit without them
    item = db.session.get(CrewRunItem, iid)
    assert (item.title, item.performers, item.equipment) == ('Band 2', 'Sam', 'Mic')
    admin.put(f'/events/crew-run/{iid}/edit', json={'title': 'Band 2', 'performers': '', 'equipment': 'Amp'})
    db.session.refresh(item)
    assert (item.performers, item.equipment) == ('', 'Amp')


def test_pdf_and_spreadsheet_carry_them(app, admin):
    eid = mk(admin)
    admin.post(f'/events/{eid}/running-order/import', json={'table': WORD_TABLE})
    assert admin.get(f'/events/{eid}/export-pdf?parts=run').data[:4] == b'%PDF'
    csv = admin.get(f'/events/{eid}/io/export/run.csv').data.decode('utf-8-sig')
    assert csv.splitlines()[0].endswith('Performers,Equipment')
    assert 'Primary and Concert Band' in csv
    # And back in from a spreadsheet with a "Students" column
    eid2 = mk(admin, title='Copy')
    text = 'Name,Length,Students,Equipment requirements\nBand,20 min,Sam,2 mics\n'
    r = admin.post(f'/events/{eid2}/io/import/run', data={'file': (io.BytesIO(text.encode()), 'ro.csv'), 'mode': 'append'},
                   content_type='multipart/form-data')
    assert r.status_code == 200, r.get_json()
    a = admin.get(f'/events/{eid2}/running-order').get_json()['acts'][0]
    assert (a['performers'], a['equipment']) == ('Sam', '2 mics')


def test_lengths_in_titles_totals_and_plain_columns():
    from services.running_order import parse_table, parse_text, split_title_length
    from services.report_service import duration_minutes
    assert duration_minutes('1h 15') == 75 and duration_minutes('1h') == 60
    assert split_title_length('The Openers (15 min)') == ('The Openers', '15 min')
    assert split_title_length('Changeover - 5 min') == ('Changeover', '5 min')
    assert split_title_length('Interval 20m') == ('Interval', '20m')
    for keep in ('Act 2', 'Year 9 Drama', 'Take 5', 'Dance Troupe - Hip hop'):
        assert split_title_length(keep) == (keep, '')
    acts = parse_text('Headliner\t30\tFull band\tDrum kit\nThe Openers (15 min) | | Band\n- First song (3:20)\nTotal | 45 min')
    assert [a['title'] for a in acts] == ['Headliner', 'The Openers']                 # no "Total" act
    assert acts[0]['duration'] == '30' and not acts[0].get('kind') and acts[0]['notes'] == 'Full band · Drum kit'
    assert acts[1]['duration'] == '15 min' and acts[1]['kind'] == 'Band'
    assert acts[1]['songs'][0] == {'title': 'First song', 'duration': '3:20', 'notes': ''}
    table = parse_table([['Act', 'Name', 'Timing'], ['1', 'Concert Band', '15mins'], ['', 'Total', '45 mins'],
                         ['', 'Interval (20 min)', '']])
    assert [(a['title'], a['duration'], a.get('kind')) for a in table] == [
        ('Concert Band', '15mins', ''), ('Interval', '20 min', 'Interval')]
