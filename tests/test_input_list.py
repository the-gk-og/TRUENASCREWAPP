"""Input list and mic plan: parsing an act's performers/equipment lines, and the event's input list.
Run: pytest tests/test_input_list.py   (all names below are made up)"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.input_list import (parse_act, parse_equipment, parse_performers, radio_swaps,  # noqa: E402
                                 suggest)
from tests.test_events import app, admin, alice, client_for, mk   # noqa: E402,F401  (fixtures)


def names(needs):
    return [n.name for n in needs]


# ── parser ──────────────────────────────────────────────────────────────────

def test_counts_and_vocal_mics():
    needs, unknown = parse_equipment('Vocal mic x2\n2x SM58\nthree mics\na pair of mics\nVocals')
    assert names(needs) == ['Vocal 1', 'Vocal 2'] * 2 + ['Vocal 1', 'Vocal 2', 'Vocal 3'] + ['Vocal 1', 'Vocal 2', 'Vocal']
    assert all(n.kind.startswith('Dynamic') and n.stand == 'Tall boom' for n in needs)
    assert unknown == []


def test_split_lines_and_things_that_are_not_inputs():
    needs, unknown = parse_equipment('Guitar/mic\nBass and wah pedal\nKeyboard and stand\nAmp\nMusic stand')
    assert names(needs) == ['Guitar', 'Vocal', 'Bass', 'Keys']
    assert [n.kind for n in needs][2:] == ['DI', 'DI (stereo)']
    assert unknown == []
    # the mic in "Guitar/mic" belongs with the guitar
    assert needs[1].with_role == 'guitar'


def test_drums_backing_track_and_instruments():
    needs, _ = parse_equipment('Drums\nBacking track\nAcoustic guitar\nViolin\nTrumpet\nCajon\nGrand piano')
    assert names(needs) == ['Kick', 'Snare', 'OH L', 'OH R', 'Backing track', 'Acoustic guitar',
                            'Violin', 'Trumpet', 'Cajon', 'Piano 1', 'Piano 2']
    assert needs[4].kind.startswith('DI') and needs[5].kind == 'DI'


def test_choir_front_mics_and_overheads():
    needs, unknown = parse_equipment('5 Dynamic mics at the front and 4 condenser overheads')
    assert names(needs) == [f'Front mic {i}' for i in range(1, 6)] + [f'Overhead {i}' for i in range(1, 5)]
    assert {n.kind for n in needs[:5]} == {'Dynamic'} and {n.kind for n in needs[5:]} == {'Condenser'}
    assert needs[0].note == 'at the front'
    assert unknown == []


def test_radio_mics():
    needs, _ = parse_equipment('3 radio mics\n2 headset mics\nLapel mic')
    assert names(needs) == ['Radio mic 1', 'Radio mic 2', 'Radio mic 3', 'Headset 1', 'Headset 2', 'Lapel']
    assert [n.kind for n in needs][2:4] == ['Radio handheld', 'Radio headset']


def test_unknown_phrases_are_reported_not_dropped():
    needs, unknown = parse_equipment('Vocal mic\nSmoke machine')
    assert names(needs) == ['Vocal'] and unknown == ['Smoke machine']


def test_performers():
    people = parse_performers('- Alex Example - vocals\nSam Sample (guitar, backing vocals)\nJo Demo: bass\n'
                              'Riley Test\nCasey One, Morgan Two and Pat Three')
    assert [(p.name, p.roles) for p in people] == [
        ('Alex Example', ['vocal']), ('Sam Sample', ['vocal', 'guitar']), ('Jo Demo', ['bass']),
        ('Riley Test', []), ('Casey One', []), ('Morgan Two', []), ('Pat Three', [])]


def test_band_gets_performers_on_inputs():
    act = parse_act('Alex Example - vocals\nSam Sample (guitar, vocals)\nJo Demo: bass\nRiley Test: drums',
                    'Vocal mic\nGuitar/mic\nBass and wah pedal\nDrums')
    got = {(n.name, n.performer) for n in act.needs}
    assert ('Guitar', 'Sam Sample') in got and ('Bass', 'Jo Demo') in got
    assert ('Kick', 'Riley Test') in got and ('OH R', 'Riley Test') in got
    vocals = sorted(n.performer for n in act.needs if n.role == 'vocal')
    assert vocals == ['Alex Example', 'Sam Sample']          # the guitarist's mic, and the singer's


def test_solo_singer_with_backing_track():
    act = parse_act('Performer A', 'Vocal mic\nBacking track')
    assert [(n.name, n.performer) for n in act.needs] == [('Vocal', 'Performer A'), ('Backing track', '')]


def test_suggest_shares_channels_between_acts():
    acts = [
        {'id': 1, 'performers': 'Alex Example - vocals\nRiley Test: drums', 'equipment': 'Vocal mic x2\nDrums'},
        {'id': 2, 'performers': 'Performer A', 'equipment': 'Vocal mic\nBacking track'},
        {'id': 3, 'performers': 'Casey One\nPat Three', 'equipment': 'Radio mic x2'},
        {'id': 4, 'performers': 'Pat Three\nMorgan Two', 'equipment': 'Radio mic x2'},
        {'id': 5, 'performers': '', 'equipment': ''},             # an interval: no inputs
    ]
    s = suggest(acts)
    assert [c.source for c in s.channels] == ['Kick', 'Snare', 'OH L', 'OH R', 'Vocal 1', 'Vocal 2',
                                              'Radio mic 1', 'Radio mic 2', 'Backing track']
    assert [c.number for c in s.channels] == list(range(1, 10))
    assert [c.radio for c in s.channels].count(True) == 2
    # Act 2's one vocal mic is the same channel as act 1's first
    assert [(p.channel, p.label, p.performer) for p in s.acts[2]] == [(5, 'Vocal', 'Performer A'),
                                                                       (9, 'Backing track', '')]
    assert [(p.channel, p.performer) for p in s.acts[4]] == [(7, 'Pat Three'), (8, 'Morgan Two')]
    assert s.acts[5] == []


def test_radio_swaps():
    plan = {('RF1', 'a'): 'Casey One', ('RF1', 'b'): 'Pat Three', ('RF2', 'a'): 'Pat Three', ('RF2', 'c'): 'Pat Three'}
    swaps = radio_swaps([('RF1', 'RF 1'), ('RF2', 'RF 2')], [('a', 'Act 1'), ('b', 'Act 2'), ('c', 'Act 3')],
                        lambda ch, act: plan.get((ch, act), ''))
    assert swaps == [
        {'channel': 'RF 1', 'after': '', 'before': 'Act 1', 'from': '', 'to': 'Casey One'},
        {'channel': 'RF 1', 'after': 'Act 1', 'before': 'Act 2', 'from': 'Casey One', 'to': 'Pat Three'},
        {'channel': 'RF 1', 'after': 'Act 2', 'before': 'Act 3', 'from': 'Pat Three', 'to': ''},
        {'channel': 'RF 2', 'after': '', 'before': 'Act 1', 'from': '', 'to': 'Pat Three'},
        {'channel': 'RF 2', 'after': 'Act 1', 'before': 'Act 2', 'from': 'Pat Three', 'to': ''},
        {'channel': 'RF 2', 'after': 'Act 2', 'before': 'Act 3', 'from': '', 'to': 'Pat Three'},
    ]


# ── the event's input list ──────────────────────────────────────────────────

def add_act(c, eid, title, **kw):
    r = c.post(f'/events/{eid}/crew-run/add', json={'title': title, **kw})
    assert r.status_code == 200, r.get_json()
    return r.get_json()['id']


def test_suggest_edit_and_export(app, admin, alice):
    eid = mk(admin)
    a1 = add_act(admin, eid, 'The Example Band', kind='Band',
                 performers='Alex Example - vocals\nSam Sample (guitar, vocals)', equipment='Vocal mic\nGuitar/mic')
    add_act(admin, eid, 'Interval', kind='Interval')
    a3 = add_act(admin, eid, 'Solo', performers='Performer A', equipment='Radio mic\nBacking track')

    assert admin.get(f'/events/{eid}/inputs').get_json()['channels'] == []
    # crew can read but not change it
    assert alice.post(f'/events/{eid}/inputs/suggest', json={}).status_code == 403
    r = admin.post(f'/events/{eid}/inputs/suggest', json={'mode': 'replace'})
    assert r.status_code == 200, r.get_json()
    s = alice.get(f'/events/{eid}/inputs').get_json()
    assert [c['source'] for c in s['channels']] == ['Guitar', 'Vocal 1', 'Vocal 2', 'Radio mic', 'Backing track']
    acts = {a['id']: a for a in s['acts']}
    assert acts[a3]['n'] == 3
    assert acts[a3]['summary'] == 'ch 4 Radio mic (Performer A), ch 5 Backing track · DI (stereo)'
    assert {i['performer'] for i in acts[a1]['inputs']} == {'Alex Example', 'Sam Sample'}
    radio = s['radio']
    assert len(radio['channels']) == 1 and radio['swaps'][0]['to'] == 'Performer A'

    # Edit a channel, then renumber
    vocal2 = next(c for c in s['channels'] if c['source'] == 'Vocal 2')
    r = admin.put(f"/events/inputs/channels/{vocal2['id']}",
                  json={'channel': 12, 'source': 'Vox 2', 'kind': 'Beta 58', 'stand': 'Short boom', 'notes': 'Low'})
    assert r.status_code == 200
    s = r.get_json()
    assert s['channels'][-1]['source'] == 'Vox 2' and s['channels'][-1]['channel'] == 12
    assert admin.put(f"/events/inputs/channels/{vocal2['id']}", json={'channel': 'x'}).status_code == 400
    assert admin.put(f"/events/inputs/channels/{vocal2['id']}", json={'source': ''}).status_code == 400
    s = admin.post(f'/events/{eid}/inputs/renumber', json={}).get_json()
    assert [c['channel'] for c in s['channels']] == [1, 2, 3, 4, 5]

    # Put the radio mic on the band too, with a different performer: a hand-over appears
    rf = next(c for c in s['channels'] if c['radio'])
    r = admin.put(f'/events/{eid}/inputs/use', json={'channel_id': rf['id'], 'act_id': a1, 'performer': 'Sam Sample'})
    assert r.status_code == 200
    swaps = r.get_json()['radio']['swaps']
    assert any(sw['from'] == 'Sam Sample' and sw['to'] == 'Performer A' for sw in swaps)
    r = admin.put(f'/events/{eid}/inputs/use', json={'channel_id': rf['id'], 'act_id': a1, 'remove': True})
    assert all(i['channel_id'] != rf['id'] for i in r.get_json()['acts'][0]['inputs'])

    # A channel added by hand, then deleted
    r = admin.post(f'/events/{eid}/inputs/channels', json={'source': 'Spare SM58'})
    new = r.get_json()
    assert new['channels'][-1]['channel'] == 6
    admin.delete(f"/events/inputs/channels/{new['id']}")

    # Exports (crew can download)
    r = alice.get(f'/events/{eid}/inputs.csv')
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    text = r.data.decode('utf-8-sig')
    assert text.splitlines()[0].startswith('Channel,Source,Mic / DI')
    assert 'Performer A' in text and 'Vox 2' in text
    r = alice.get(f'/events/{eid}/inputs.pdf')
    assert r.status_code == 200 and r.data[:4] == b'%PDF'

    # Adding the suggestion again puts it after the existing channels
    s = admin.post(f'/events/{eid}/inputs/suggest', json={'mode': 'add'}).get_json()
    assert [c['channel'] for c in s['channels']][5:] == [6, 7, 8, 9, 10]

    # Deleting an act takes its patches with it; clearing empties the list
    assert admin.delete(f'/events/crew-run/{a3}/delete').status_code == 200
    s = admin.get(f'/events/{eid}/inputs').get_json()
    assert all(a['id'] != a3 for a in s['acts'])
    assert admin.delete(f'/events/{eid}/inputs').get_json()['channels'] == []


def test_suggest_with_nothing_to_go_on(app, admin):
    eid = mk(admin)
    add_act(admin, eid, 'Just a title')
    r = admin.post(f'/events/{eid}/inputs/suggest', json={})
    assert r.status_code == 400 and 'equipment' in r.get_json()['error']


def test_use_must_belong_to_the_event(app, admin):
    e1, e2 = mk(admin), mk(admin, title='Other')
    act = add_act(admin, e2, 'Elsewhere', equipment='Vocal mic')
    ch = admin.post(f'/events/{e1}/inputs/channels', json={'source': 'Vocal'}).get_json()['id']
    r = admin.put(f'/events/{e1}/inputs/use', json={'channel_id': ch, 'act_id': act})
    assert r.status_code == 404


def test_show_night_suggestions():
    """QC: overhead mics aren't headsets, a kick mic isn't a kit, choir risers aren't mics, and
    "All mics live" uses every channel."""
    from services import input_list as il

    def names(text):
        return [n.name for n in il.parse_equipment(text)[0]]
    assert names('2 overhead mics') == ['Overhead 1', 'Overhead 2']
    assert names('Kick drum mic') == ['Kick']
    assert names('3x choir mics\nChoir risers') == ['Choir 1', 'Choir 2', 'Choir 3']
    assert names('Drums\nDrum riser\nMic stands x3') == ['Kick', 'Snare', 'OH L', 'OH R']
    assert names('Headset mic') == ['Headset']
    s = il.suggest([{'id': 1, 'performers': '', 'equipment': 'Vocal mic x2\nBacking track'},
                    {'id': 2, 'performers': '', 'equipment': 'All mics live'}])
    assert len(s.channels) == 3 and [p.channel for p in s.acts[2]] == [1, 2, 3] and 2 not in s.unknown
