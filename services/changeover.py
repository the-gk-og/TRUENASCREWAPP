"""
changeover.py
=============
What changes on stage between one act and the next, worked out from each act's equipment list
(``CrewRunItem.equipment``: one item per line, e.g. "Vocal mic x2", "Drums", "2 guitar amps").

* ``parse(text)``        -> {key: Item}: the items with their quantities, matched loosely
                             (case, plurals, "x2" / "2x" / "(2)" / "2 vocal mics").
* ``diff(before, after)`` -> what to add, take off and leave where it is.
* ``suggest_minutes(d)``  -> a suggested changeover length for that diff.
* ``annotate(acts)``      -> sets ``act['changeover']`` on the rows of ``running_order.plan()``.

Changeovers and intervals (``quiet`` rows) have no setup of their own: the stage stays as it was
through them. An act with no equipment listed is skipped too (we don't know what it needs), so
the next act is compared with the last act that did list some.

``act['changeover']`` sits on the row just before the act that needs the change (the act before
it, or the changeover / interval row already in between) and describes the change *into* the
next act, so the page and the PDF can show it under that row.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

WORD_NUMBERS = {'a': 1, 'an': 1, 'one': 1, 'single': 1, 'two': 2, 'pair': 2, 'three': 3, 'four': 4,
                'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'twelve': 12}
SYNONYMS = {'microphone': 'mic', 'microphones': 'mic', 'mike': 'mic', 'mikes': 'mic', 'mics': 'mic',
            'keyboard': 'keys', 'keyboards': 'keys', 'drumkit': 'drums', 'drum': 'drums', 'amplifier': 'amp',
            'amplifiers': 'amp'}
PHRASES = {'drums kit': 'drums', 'drums set': 'drums', 'drums': 'drums', 'di': 'di box'}
# Things that take a while to move (and so lengthen the suggested changeover)
HEAVY = ('drum', 'piano', 'riser', 'staging', 'organ', 'harp', 'timpani', 'marimba', 'xylophone',
         'vibraphone', 'backline', 'rostra', 'grand')
NOT_PLURAL = ('bass', 'glass', 'brass', 'press', 'chorus', 'bus', 'canvas', 'lens', 'keys', 'drums', 'mixed')

_QTY_FRONT = re.compile(r'^\s*(\d{1,3})\s*(?:x|×|\*|nos?\.?|pcs?\.?)?\s+(?=\S)', re.I)
_QTY_FRONT_X = re.compile(r'^\s*(?:x|×)\s*(\d{1,3})\s+', re.I)
_QTY_BACK = re.compile(r'\s*(?:(?<!\d)[x×*]\s*(\d{1,3})|\(\s*(?:x\s*)?(\d{1,3})\s*(?:x)?\s*\)|(?<!\d)-\s*(\d{1,3})|:\s*(\d{1,3}))\s*$', re.I)


@dataclass
class Item:
    key: str
    name: str
    qty: int = 1


def _singular(word: str) -> str:
    if word in NOT_PLURAL or len(word) <= 3:
        return word
    if word.endswith('ies') and len(word) > 4:
        return word[:-3] + 'y'
    if word.endswith(('ches', 'shes', 'xes', 'sses')):
        return word[:-2]
    if word.endswith('s') and not word.endswith(('ss', 'us', 'is')):
        return word[:-1]
    return word


def _key(name: str) -> str:
    """'Vocal Mics' and 'vocal microphone' -> 'vocal mic'. Notes in brackets don't count
    ('Guitar amp (their own)' matches 'Guitar amp')."""
    bare = re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', name)
    if not bare.strip():
        bare = name
    words = re.sub(r"[^a-z0-9+#/& ]+", ' ', bare.lower().replace("'", '')).split()
    words = [SYNONYMS.get(w, w) for w in words]
    words = [_singular(w) for w in ' '.join(words).split()]
    key = ' '.join(words)
    return PHRASES.get(key, key)


def _split(text: str) -> list[str]:
    """One item per line; commas and semicolons outside brackets also separate items."""
    out = []
    for line in (text or '').splitlines():
        line = re.sub(r'^\s*(?:[-•*–·]|\d+[.)])\s+', '', line).strip()
        depth, cur = 0, ''
        for ch in line:
            if ch in '([':
                depth += 1
            elif ch in ')]':
                depth = max(0, depth - 1)
            if ch in ',;' and depth == 0:
                out.append(cur)
                cur = ''
            else:
                cur += ch
        out.append(cur)
    return [s.strip() for s in out if s.strip()]


def parse_item(text: str) -> Item | None:
    """'Vocal mic x2' / '2 vocal mics' / '2x Vocal Mic' / 'Vocal mics (2)' -> Item('vocal mic', ..., 2)."""
    name, qty = text.strip(), None
    m = _QTY_FRONT_X.match(name) or _QTY_FRONT.match(name)
    if m:
        qty, name = int(m.group(1)), name[m.end():]
    else:
        m = _QTY_BACK.search(name)
        if m and m.start() > 0:
            qty, name = int(next(g for g in m.groups() if g)), name[:m.start()]
        else:
            first, _, rest = name.partition(' ')
            if rest and first.lower() in WORD_NUMBERS:
                qty, name = WORD_NUMBERS[first.lower()], rest
                if first.lower() == 'pair' and rest.lower().startswith('of '):
                    name = rest[3:]
    name = name.strip(' -:.,')
    key = _key(name)
    if not key:
        return None
    return Item(key=key, name=name, qty=max(qty if qty is not None else 1, 0))


def parse(text: str | None) -> dict[str, Item]:
    """An act's equipment list as {key: Item}, adding up repeats ('Mic' twice = 2 mics)."""
    items: dict[str, Item] = {}
    for part in _split(text or ''):
        it = parse_item(part)
        if not it or not it.qty:
            continue
        if it.key in items:
            items[it.key].qty += it.qty
        else:
            items[it.key] = it
    return items


def _display(name: str) -> str:
    """'vocal mics' -> 'Vocal mic' (the quantity is shown separately)."""
    note = ''
    if '(' in name and name.index('(') > 0:
        name, note = name[:name.index('(')].rstrip(), ' ' + name[name.index('('):]
    words = name.split(' ')
    last = words[-1]
    one = _singular(last.lower())
    if one != last.lower() and SYNONYMS.get(last.lower()) != 'keys':
        words[-1] = last[:len(one)] if last.lower().startswith(one) else one
    out = ' '.join(words) + note
    return out[:1].upper() + out[1:]


def _label(name: str, qty: int) -> dict:
    name = _display(name)
    return {'name': name, 'qty': qty, 'text': f'{name} ×{qty}' if qty > 1 else name}


def diff(before: dict[str, Item] | str | None, after: dict[str, Item] | str | None) -> dict:
    """{'add': [...], 'remove': [...], 'keep': [...]} where each entry is {name, qty, text}."""
    a = before if isinstance(before, dict) else parse(before)
    b = after if isinstance(after, dict) else parse(after)
    add, remove, keep = [], [], []
    for key, it in b.items():                                    # in the next act's order
        had = a[key].qty if key in a else 0
        if min(had, it.qty):
            keep.append(_label(it.name, min(had, it.qty)))
        if it.qty > had:
            add.append(_label(it.name, it.qty - had))
    for key, it in a.items():
        left = it.qty - (b[key].qty if key in b else 0)
        if left > 0:
            remove.append(_label(it.name, left))
    return {'add': add, 'remove': remove, 'keep': keep,
            'changes': sum(x['qty'] for x in add) + sum(x['qty'] for x in remove)}


# A school or venue crew moves several of the same thing at once (24 chairs take a few minutes,
# not 24 half-minutes), so each extra one adds only a little, up to a few minutes per kind.
PER_KIND = 0.75             # minutes for each kind of thing that moves
PER_EXTRA = 0.1             # each extra one of the same kind
EXTRA_CAP = 2               # at most this much extra per kind
PER_HEAVY = 4               # drums, piano, risers...
MAX_SUGGESTED = 20


def suggest_minutes(d: dict) -> int:
    """A changeover length for a diff: two minutes to reset, about three quarters of a minute per
    kind of thing that moves plus a little for each extra one of it (24 chairs is about 3 minutes),
    four more for each heavy thing (drums, piano, risers), rounded up to 5 minutes (5-20). Only a
    suggestion: the page and the run sheet say so, and the person confirms it before it's added."""
    moved = d['add'] + d['remove']
    if not moved:
        return 0
    n = sum(PER_KIND + min(EXTRA_CAP, PER_EXTRA * (x['qty'] - 1)) for x in moved)
    heavy = sum(1 for x in moved if any(h in x['name'].lower() for h in HEAVY)
                and not re.search(r'\bmic|microphone|\bdi\b|\bstool|\bstand', x['name'].lower()))   # a drum mic isn't heavy
    mins = 2 + n + PER_HEAVY * heavy
    return int(min(MAX_SUGGESTED, max(5, math.ceil(mins / 5) * 5)))


def annotate(acts: list[dict]) -> list[dict]:
    """Put ``changeover`` on each row of ``running_order.plan()['acts']`` (None where nothing to show)."""
    for a in acts:
        a['changeover'] = None
    prev = None                     # (index, act) of the last act that listed equipment
    for i, act in enumerate(acts):
        if act.get('quiet'):
            continue
        items = parse(act.get('equipment'))
        if not items:
            continue
        if prev is not None:
            pi, pact = prev
            d = diff(parse(pact.get('equipment')), items)
            between = acts[pi + 1:i]
            d.update({
                'from_id': pact['id'], 'from_title': pact['title'],
                'to_id': act['id'], 'to_title': act['title'],
                'minutes': suggest_minutes(d),
                # A changeover / interval row already sits between the two acts
                'gap_id': next((x['id'] for x in between if x.get('quiet')), None),
                'next_to_prev': i == pi + 1,
            })
            acts[i - 1]['changeover'] = d
        prev = (i, act)
    return acts
