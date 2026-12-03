"""
services/input_list.py
======================
Suggest an input list (mixer channels) and mic plan from a running order.

Each act has free-text ``performers`` and ``equipment`` lines, one per line, usually pasted from a
teacher's Word table::

    equipment:  Vocal mic x2 / Guitar/mic / Bass and wah pedal / Drums / Backing track /
                5 Dynamic mics at the front and 4 condenser overheads
    performers: Alex Example - vocals / Sam Sample (guitar, vocals) / Jo Demo: drums

The parser turns those into *needs*: one :class:`Need` per input an act wants (``Vocal`` ×2, a
``Bass`` DI, ``Kick``/``Snare``/``OH L``/``OH R`` for a drum kit...), each with a *slot* key.
:func:`suggest` then merges every act's needs into one shared channel list - an act that needs
two vocal mics and another that needs three share ``Vocal 1``-``Vocal 3`` - and says which act uses
which channel, and who is on it where the performers make that clear.

It is only a starting point: everything it returns is edited by hand afterwards. Nothing here
touches the database, so it is easy to test. Inputs and mics only - no cues.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ── what each kind of input is, by default ──────────────────────────────────

# slot -> (channel name, mic / DI type, stand, sort order)
SLOTS: dict[str, tuple[str, str, str, int]] = {
    'kick':      ('Kick', 'Kick mic (dynamic)', 'Short boom', 10),
    'snare':     ('Snare', 'Dynamic (SM57)', 'Short boom', 11),
    'hihat':     ('Hi-hat', 'Small condenser', 'Short boom', 12),
    'tom':       ('Tom', 'Dynamic', 'Clip', 13),
    'oh':        ('OH', 'Condenser', 'Tall boom', 14),
    'cajon':     ('Cajon', 'Dynamic', 'Short boom', 16),
    'perc':      ('Percussion', 'Condenser', 'Tall boom', 17),
    'bass':      ('Bass', 'DI', '', 20),
    'egtr':      ('Electric guitar', 'Dynamic (SM57) on amp', 'Short boom', 30),
    'agtr':      ('Acoustic guitar', 'DI', '', 31),
    'keys':      ('Keys', 'DI (stereo)', '', 40),
    'piano':     ('Piano', 'Condenser', 'Tall boom', 41),
    'inst':      ('', 'Condenser', 'Tall boom', 50),       # violin, flute... named from the line
    'brass':     ('', 'Dynamic', 'Tall boom', 51),
    'front':     ('Front mic', 'Dynamic', 'Short boom', 60),
    'choir':     ('Choir', 'Condenser', 'Tall boom', 61),
    'vocal':     ('Vocal', 'Dynamic (SM58)', 'Tall boom', 70),
    'radio':     ('Radio mic', 'Radio handheld', '', 80),
    'headset':   ('Headset', 'Radio headset', '', 81),
    'lapel':     ('Lapel', 'Radio lapel', '', 82),
    'playback':  ('Backing track', 'DI (stereo)', '', 90),
    'di':        ('DI', 'DI', '', 95),
    'mic':       ('Mic', 'Dynamic', 'Tall boom', 96),
}
RADIO_SLOTS = {'radio', 'headset', 'lapel'}

# Performer roles -> the slots a performer with that role plays into.
ROLE_SLOTS = {
    'vocal': {'vocal', 'radio', 'headset', 'lapel'},
    'guitar': {'egtr', 'agtr'},
    'bass': {'bass'},
    'drums': {'kick', 'snare', 'hihat', 'tom', 'oh'},
    'perc': {'cajon', 'perc'},
    'keys': {'keys', 'piano'},
}
_ROLE_WORDS = [
    (r'vocal|vox|sing|voice|\brap', 'vocal'),
    (r'guitar|gtr|ukulele|uke', 'guitar'),
    (r'bass', 'bass'),
    (r'drum', 'drums'),
    (r'percussion|cajon|bongo|conga', 'perc'),
    (r'key|piano|synth|organ', 'keys'),
]

NUMBER_WORDS = {
    'a': 1, 'an': 1, 'one': 1, 'single': 1, 'two': 2, 'pair': 2, 'couple': 2, 'three': 3, 'four': 4,
    'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12,
}
_NUM = r'(\d{1,2}|' + '|'.join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r')'

# Things that come up in equipment lists but are not mixer inputs.
_NOT_INPUTS = re.compile(
    r'\b(pedals?|stands?|music stands?|chairs?|stools?|tables?|cables?|leads?|monitors?|wedges?|'
    r'lights?|lighting|projectors?|screens?|rugs?|risers?|rostra|staging|stage|power|extension|batter(y|ies)|tuner|capo|'
    r'sticks|strap|plectrum|picks?)\b', re.I)


@dataclass
class Need:
    """One input an act needs, before it is given a channel."""
    slot: str                   # key into SLOTS (``inst``/``brass`` are qualified: ``inst:violin``)
    name: str                   # channel name, e.g. 'Vocal', 'OH L', 'Violin'
    kind: str                   # mic / DI type
    stand: str
    note: str = ''
    performer: str = ''
    role: str = ''              # performer role this input belongs to ('vocal', 'guitar'...)
    with_role: str = ''         # 'Guitar/mic': this vocal mic is for whoever plays the guitar

    @property
    def base(self) -> str:
        return self.slot.split(':', 1)[0]


@dataclass
class Performer:
    name: str
    roles: list[str] = field(default_factory=list)


@dataclass
class ActNeeds:
    needs: list[Need]
    performers: list[Performer]
    unknown: list[str]          # equipment lines (or parts) we couldn't place
    everything: bool = False    # "All mics live": the act uses every channel


# "All mics live", "All mics on", "Everything up", "All inputs": a finale that uses every channel
_ALL_INPUTS = re.compile(r'\ball\s+(?:the\s+)?(?:mics?|microphones?|inputs?|channels?)\b|\beverything\s+(?:up|on|live)\b', re.I)


# ── performers ──────────────────────────────────────────────────────────────

def _lines(text: str | None) -> list[str]:
    out = []
    for raw in re.split(r'[\r\n]+', text or ''):
        line = re.sub(r'^\s*(?:[-*•·]|\d+[.)])\s*', '', raw).strip(' \t;,')
        if line:
            out.append(line)
    return out


def _roles(text: str) -> list[str]:
    t = text.lower()
    found = []
    for pattern, role in _ROLE_WORDS:
        if re.search(pattern, t) and role not in found:
            found.append(role)
    return found


def parse_performers(text: str | None) -> list[Performer]:
    """'Alex Example - vocals', 'Sam (guitar, vocals)', 'Jo: drums', 'Riley'. A line listing
    several people without roles ('Alex, Sam and Jo') gives one performer each."""
    people: list[Performer] = []
    for line in _lines(text):
        m = (re.match(r'^(.+?)\s*\((.+)\)\s*$', line)
             or re.match(r'^(.+?)\s*(?:\s[-–—]\s|:)\s*(.+)$', line))
        if m:
            name, roles = m.group(1).strip(), _roles(m.group(2))
            if roles or not re.search(r',|\band\b|&', m.group(2)):
                people.append(Performer(name, roles))
                continue
        parts = [p.strip() for p in re.split(r',|\s+and\s+|\s*&\s*', line) if p.strip()]
        if len(parts) > 1 and all(len(p.split()) <= 3 for p in parts):
            people += [Performer(p, []) for p in parts]
        else:
            people.append(Performer(line, []))
    return people


# ── equipment ───────────────────────────────────────────────────────────────

def _count(text: str) -> tuple[int, str]:
    """Pull a quantity out of a phrase: 'x2', '2x', '2 ', 'two', 'a pair of'. -> (n, rest)."""
    t = text.strip()
    m = re.search(r'(?:^|\s)[x×]\s*(\d{1,2})\b|\b(\d{1,2})\s*[x×](?=\s|$)', t, re.I)
    if m:
        return int(m.group(1) or m.group(2)), (t[:m.start()] + ' ' + t[m.end():]).strip()
    m = re.match(r'^' + _NUM + r'\b(?:\s+of)?\s*', t, re.I)
    if m:
        word, rest = m.group(1).lower(), t[m.end():].strip()
        if word in ('a', 'an'):                        # 'a pair of mics', 'an SM58'
            n, rest2 = _count(rest)
            return (n, rest2) if n > 1 else (1, rest)
        n = int(word) if word.isdigit() else NUMBER_WORDS[word]
        return max(1, min(n, 32)), rest
    m = re.search(r'\(\s*(\d{1,2})\s*\)', t)
    if m:
        return int(m.group(1)), (t[:m.start()] + t[m.end():]).strip()
    return 1, t


def _split(line: str) -> list[str]:
    """'Guitar/mic' -> ['Guitar', 'mic']; 'Bass and wah pedal' -> ['Bass', 'wah pedal'];
    '5 Dynamic mics at the front and 4 condenser overheads' -> two parts.
    'Bass DI and amp' stays as one: a part that is only 'amp'/'DI' is folded into the one before."""
    parts = [p.strip() for p in re.split(r'\s*(?:/|\+|&|,|;|\band\b|\bwith\b|\bplus\b)\s*', line, flags=re.I)
             if p.strip()]
    merged: list[str] = []
    for p in parts:
        if merged and re.fullmatch(r'(?:an?\s+)?(amp|amplifier|di|di box|lead|cable)s?', p, re.I):
            merged[-1] += ' ' + p
        else:
            merged.append(p)
    return merged


_INSTRUMENTS = [
    (r'violin|fiddle', 'Violin', 'inst'), (r'viola', 'Viola', 'inst'), (r'cello', 'Cello', 'inst'),
    (r'double bass|upright bass', 'Double bass', 'inst'), (r'flute', 'Flute', 'inst'),
    (r'clarinet', 'Clarinet', 'inst'), (r'oboe', 'Oboe', 'inst'), (r'harp', 'Harp', 'inst'),
    (r'recorder', 'Recorder', 'inst'), (r'glock|xylophone|marimba|vibraphone', 'Tuned percussion', 'inst'),
    (r'sax', 'Sax', 'brass'), (r'trumpet|cornet|flugel', 'Trumpet', 'brass'),
    (r'trombone', 'Trombone', 'brass'), (r'tuba|euphonium|horn', 'Horn', 'brass'),
]


def _needs_for_part(part: str) -> list[Need] | None:
    """One phrase -> its inputs. [] means 'understood, not an input'; None means 'no idea'."""
    n, rest = _count(part)
    t = rest.lower()
    note = ''
    m = re.search(r'\b(at|on|for|by|in)\s+(the\s+)?(front|back|side|left|right|choir|stage|floor|piano)\b.*', t)
    if m:
        note = rest[m.start():].strip()

    def make(slot, count=n, name=None, kind=None, stand=None, role='', extra_note=''):
        base = slot.split(':', 1)[0]
        dname, dkind, dstand, _ = SLOTS[base]
        name = name or dname
        out = []
        for i in range(count):
            nm = f'{name} {i + 1}' if count > 1 else name
            out.append(Need(slot, nm, kind or dkind, dstand if stand is None else stand,
                            (extra_note or note).strip(), role=role))
        return out

    # Furniture and staging that mention an instrument or the choir ("Choir risers", "Drum riser",
    # "Keyboard stand", "Piano stool") are not inputs; "Mic stands" aren't either.
    if re.search(r'\bmic(rophone)?s?\s+stands?\b', t) or (
            _NOT_INPUTS.search(t) and not re.search(r'\bmics?\b|microphones?|\bdi\b', t)):
        return []

    radio = re.search(r'radio|wireless|cordless|rf\b', t)
    if re.search(r'\bheadsets?\b|\bhead ?mics?\b|countryman|madonna', t):   # not "overhead mics"
        return make('headset', role='vocal')
    if re.search(r'lapel|lav(alier)?|tie ?clip', t):
        return make('lapel', role='vocal')
    if radio:
        return make('radio', role='vocal')

    # One drum's mic ("Kick drum mic", "Snare mic") before the whole kit
    if re.search(r'\bkick|bass drum', t):
        return make('kick', role='drums')
    if re.search(r'snare', t):
        return make('snare', role='drums')
    if re.search(r'hi-?hat|hats\b', t):
        return make('hihat', role='drums')
    if re.search(r'\btoms?\b', t):
        return make('tom', role='drums')
    if re.search(r'drum ?kit|\bdrums?\b|\bkit\b', t) and not re.search(r'electric|e-?kit|electronic|pad', t):
        return (make('kick', 1, role='drums') + make('snare', 1, role='drums')
                + make('oh', 1, name='OH L', role='drums') + make('oh', 1, name='OH R', role='drums'))
    if re.search(r'electronic drums|e-?kit|electric drums|drum pad|sample pad', t):
        return make('keys', 1, name='E-drums', role='drums')
    if re.search(r'cajon', t):
        return make('cajon', role='perc')
    if re.search(r'percussion|bongo|conga|djembe|tambourine|shaker', t):
        return make('perc', role='perc')

    if re.search(r'backing track|\btracks?\b|playback|laptop|phone|ipad|tablet|\bmp3\b|spotify|usb|aux|music file|backing music', t):
        return make('playback', 1, extra_note=f'{n} tracks' if n > 1 else '')
    if re.search(r'grand piano|upright piano|acoustic piano', t) or (
            'piano' in t and re.search(r'\bmics?\b|microphone|condenser', t)):
        return make('piano', 2 if n == 1 else n, role='keys')
    if re.search(r'keyboard|\bkeys\b|piano|synth|organ|stage piano|nord', t):
        return make('keys', role='keys')
    if re.search(r'double bass|upright bass', t):
        return make('inst:double bass', name='Double bass', role='bass')
    if re.search(r'\bbass\b', t):
        return make('bass', role='bass')
    if re.search(r'acoustic|electro|ukulele|\buke\b|semi', t) and re.search(r'guitar|uke|ukulele', t):
        return make('agtr', name='Ukulele' if 'uk' in t else 'Acoustic guitar', role='guitar')
    if re.search(r'guitar|gtr', t):
        return make('egtr', name='Guitar', role='guitar')

    for pattern, name, slot in _INSTRUMENTS:
        if re.search(pattern, t):
            return make(f'{slot}:{name.lower()}', name=name, role='')

    if re.search(r'\bchoir\b', t) and not re.search(r'\bmics?\b|microphone', t):
        return make('choir', 2 if n == 1 else n)
    if re.search(r'overhead|\boh\b|hanging|hung', t):
        kind = 'Condenser' if 'condenser' in t or 'dynamic' not in t else 'Dynamic'
        return make('choir', name='Overhead', kind=kind, stand='Tall boom')
    if re.search(r'\bmics?\b|microphones?|\bsm ?5[78]\b|\bvocals?\b|\bvox\b|\bsing', t):
        kind = None
        if 'condenser' in t:
            kind = 'Condenser'
        elif 'dynamic' in t:
            kind = 'Dynamic'
        if re.search(r'\bsm ?57\b', t):
            kind = 'Dynamic (SM57)'
        if re.search(r'\bfront\b|\bfloor\b|\bdownstage\b|\bfoot\b', t):
            return make('front', kind=kind)
        if re.search(r'\bchoir\b', t):
            return make('choir', kind=kind)
        if re.search(r'instrument|\bamp\b', t):
            return make('mic', kind=kind, extra_note=rest)
        return make('vocal', kind=kind, role='vocal')
    if re.search(r'\bdi\b|direct', t):
        return make('di', extra_note=rest)
    if re.search(r'\bamps?\b|amplifier', t):
        return []                     # an amp on its own: the instrument in front of it is the input
    if _NOT_INPUTS.search(t):
        return []
    return None


def parse_equipment(text: str | None) -> tuple[list[Need], list[str]]:
    """Equipment lines -> (needs, phrases that weren't understood)."""
    needs: list[Need] = []
    unknown: list[str] = []
    for line in _lines(text):
        if _ALL_INPUTS.search(line):
            continue                                    # see wants_everything()
        in_line: list[Need] = []
        for part in _split(line):
            got = _needs_for_part(part)
            if got is None:
                unknown.append(part)
            else:
                in_line += got
        players = {n.role for n in in_line if n.role and n.role != 'vocal'}
        if len(players) == 1:                           # 'Guitar/mic', 'Keys and vocal mic'
            for n in in_line:
                if n.role == 'vocal':
                    n.with_role = next(iter(players))
        needs += in_line
    return needs, unknown


# ── putting people on inputs ────────────────────────────────────────────────

def _assign_performers(needs: list[Need], performers: list[Performer]) -> None:
    """Give each input a performer where the roles make it clear. Drum mics share the drummer.
    Vocal mics go to the people who sing; with nobody marked as a singer, to people with no role."""
    # one name per drum kit / keyboard rig: every kick/snare/OH gets the drummer
    for role in ('drums', 'bass', 'keys', 'perc'):
        players = [p for p in performers if role in p.roles]
        if len(players) == 1:
            for need in needs:
                if need.role == role:
                    need.performer = players[0].name

    def fill(role: str, candidates: list[Performer]):
        taken = {n.performer for n in needs if n.role == role and n.performer}
        queue = [n for n in needs if n.role == role and not n.performer]
        for need, person in zip(queue, [p for p in candidates if p.name not in taken]):
            need.performer = person.name

    fill('guitar', [p for p in performers if 'guitar' in p.roles])
    on_vocal: set[str] = set()
    for need in needs:                      # the mic in 'Guitar/mic' goes to the guitarist
        if need.with_role and not need.performer:
            players = [n.performer for n in needs if n.role == need.with_role and n.performer]
            free = [p for p in players if p not in on_vocal]
            if free:
                need.performer = free[0]
                on_vocal.add(free[0])
    singers = [p for p in performers if 'vocal' in p.roles]
    if not singers:
        singers = [p for p in performers if not p.roles]
    fill('vocal', singers)
    # One performer and their single unnamed input (a solo singer with a backing track)
    if len(performers) == 1:
        for need in needs:
            if need.role and not need.performer:
                need.performer = performers[0].name


def wants_everything(equipment: str | None) -> bool:
    """Does the equipment say the act uses every input ("All mics live")?"""
    return any(_ALL_INPUTS.search(line) for line in _lines(equipment))


def parse_act(performers: str | None, equipment: str | None) -> ActNeeds:
    people = parse_performers(performers)
    needs, unknown = parse_equipment(equipment)
    _assign_performers(needs, people)
    return ActNeeds(needs, people, unknown, wants_everything(equipment))


# ── merging acts into one channel list ──────────────────────────────────────

@dataclass
class Channel:
    number: int
    source: str
    kind: str
    stand: str
    radio: bool
    notes: str = ''
    slot: str = ''


@dataclass
class Patch:
    channel: int                # channel number in the suggested list
    label: str
    performer: str = ''


@dataclass
class Suggestion:
    channels: list[Channel]
    acts: dict                  # act id -> list[Patch]
    unknown: dict               # act id -> [phrases]


def _base_name(name: str) -> str:
    return re.sub(r'\s+\d+$', '', name)


def _slot_key(need: Need) -> tuple[str, str]:
    """Which shared channel 'family' a need belongs to: its slot and name without the number, so
    'Vocal 1'/'Vocal 2' share, and a kit's 'OH L'/'OH R' always land on the same two channels."""
    return (need.slot, _base_name(need.name).lower())


def suggest(acts) -> Suggestion:
    """``acts``: iterable of objects (or dicts) with ``id``, ``performers`` and ``equipment``.

    Each family of input (vocal, radio, kick...) gets as many channels as the act that needs the
    most of them; acts then share those channels in order. Channels are numbered in the usual
    desk order: drums, bass, guitars, keys, other instruments, choir, vocals, radios, playback."""
    per_act: list[tuple[object, ActNeeds]] = []
    sizes: dict[tuple, int] = {}
    first: dict[tuple, Need] = {}
    order: dict[tuple, int] = {}
    seen = 0
    for act in acts:
        get = (lambda k: act.get(k)) if isinstance(act, dict) else (lambda k: getattr(act, k, None))
        parsed = parse_act(get('performers'), get('equipment'))
        per_act.append((get('id'), parsed))
        counts: dict[tuple, int] = {}
        for need in parsed.needs:
            key = _slot_key(need)
            counts[key] = counts.get(key, 0) + 1
            first.setdefault(key, need)
            if key not in order:
                order[key] = seen
                seen += 1
        for key, c in counts.items():
            sizes[key] = max(sizes.get(key, 0), c)

    families = sorted(sizes, key=lambda k: (SLOTS[first[k].base][3], order[k]))
    channels: list[Channel] = []
    start: dict[tuple, int] = {}
    for key in families:
        need, count = first[key], sizes[key]
        start[key] = len(channels) + 1
        base_name = _base_name(need.name)
        for i in range(count):
            name = f'{base_name} {i + 1}' if count > 1 else base_name
            channels.append(Channel(len(channels) + 1, name, need.kind, need.stand,
                                    need.base in RADIO_SLOTS, need.note, need.slot))

    patches: dict = {}
    unknown: dict = {}
    for act_id, parsed in per_act:
        used: dict[tuple, int] = {}
        rows = []
        for need in parsed.needs:
            key = _slot_key(need)
            i = used.get(key, 0)
            used[key] = i + 1
            rows.append(Patch(start[key] + i, _base_name(need.name), need.performer))
        if parsed.everything:                           # "All mics live": every channel, once each
            have = {r.channel for r in rows}
            rows += [Patch(ch.number, _base_name(ch.source)) for ch in channels if ch.number not in have]
            rows.sort(key=lambda r: r.channel)
        patches[act_id] = rows
        if parsed.unknown:
            unknown[act_id] = parsed.unknown
    return Suggestion(channels, patches, unknown)


# ── radio mic swaps ─────────────────────────────────────────────────────────

def radio_swaps(radio_channels, acts, who):
    """Where a radio mic changes hands between consecutive acts.

    ``radio_channels``: list of (channel_key, channel name); ``acts``: list of (act_key, act title)
    in running order; ``who(channel_key, act_key)`` -> performer name or ''.
    Returns dicts {channel, after, before, from, to}: 'after' is empty for the first person to have
    it; 'from' empty means it is picked up, 'to' empty means it is handed back.
    """
    out = []
    for ch_key, ch_name in radio_channels:
        prev_name, prev_act = '', ''
        for act_key, act_title in acts:
            name = (who(ch_key, act_key) or '').strip()
            if name.lower() != prev_name.lower():
                out.append({'channel': ch_name, 'after': prev_act, 'before': act_title,
                            'from': prev_name, 'to': name})
            prev_name, prev_act = name, act_title
    return out
