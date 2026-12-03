"""
services/name_matching.py
=========================
Turn a pasted list of names ("one per line or comma separated", straight out of an email
or a spreadsheet) into people, for adding many people to an event's team at once.

Matching is loose about letter case, extra spaces, accents, list bullets and a leading "@",
and strict about who it picks: a name only counts as *matched* when it is exactly one
person's name or username. Anything else is *ambiguous* (several people fit, or only part
of the name fits, so the manager picks) or *not found*.
"""

import re
import unicodedata

MAX_NAMES = 300

_SPLIT = re.compile(r'[\n\r,;]+')
_BULLET = re.compile(r'^\s*(?:[-*•·–]+|\d{1,3}[.)])\s*')
_SPACES = re.compile(r'\s+')


def norm(text: str) -> str:
    """'  Émma   SMITH ' -> 'emma smith'."""
    text = unicodedata.normalize('NFKD', str(text or ''))
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    return _SPACES.sub(' ', text).strip().lstrip('@').strip().casefold()


_NOTE = re.compile(r'\s*[(\[][^)\]]*[)\]]\s*')      # "Ravi Singh (LX)" -> "Ravi Singh"


def _clean(part: str) -> str:
    part = _NOTE.sub(' ', _BULLET.sub('', part))
    return _SPACES.sub(' ', part).strip().strip('.').strip()


def split_names(text: str, known=None) -> list:
    """The names in a pasted list, in order, without blanks, bullets, notes in brackets or repeats.

    Lines are split on commas too, except a "Surname, First" line: when ``known`` (a set of
    normalised names) has "first surname", the line is one person, not two."""
    out, seen = [], set()
    for line in re.split(r'[\n\r;]+', str(text or '')):
        bits = line.split(',')
        if len(bits) == 2 and known:
            last, first = _clean(bits[0]), _clean(bits[1])
            flipped = norm(f'{first} {last}')
            if ' ' not in last and first and flipped in known:
                bits = [f'{first} {last}']
        for part in bits:
            name = _clean(part)
            key = norm(name)
            if key and key not in seen:
                seen.add(key)
                out.append(name)
    return out


def _query(name: str) -> str:
    """A typed name for matching: 'Bea N.' -> 'bea n'."""
    return norm(re.sub(r'[.]', ' ', name))


def _partial(query: str, user) -> bool:
    """'sam' or 'sam j' fits 'Sam Jones': every typed word starts a word of the name, in order."""
    words = norm(user.shown_name).split()
    want = query.split()
    i = 0
    for w in words:
        if i < len(want) and w.startswith(want[i]):
            i += 1
    if i == len(want):
        return True
    return norm(user.username).startswith(query)


def _sure(query: str, user) -> bool:
    """Only one person fits and every typed word is a whole word of their name ("Callum" when
    there is one Callum), so there is nothing for the manager to choose. An initial ("Bea N.")
    still gets a check."""
    words = norm(user.shown_name).split()
    return all(w in words for w in query.split())


def match_names(text: str, users) -> list:
    """For each pasted name: {'input', 'status': matched|ambiguous|not_found, 'users': [User]}.

    ``users`` is everyone who could be added. Exact name or username -> matched (or
    ambiguous when two people share it). Only part of a name fits -> ambiguous, so a person
    checks it, unless just one person fits on whole words ("Callum" when there is one Callum).
    Nothing fits -> not_found.
    """
    users = list(users)
    keyed = [(u, norm(u.shown_name), norm(u.username)) for u in users]
    known = {n for _, n, _ in keyed}
    results = []
    for name in split_names(text, known)[:MAX_NAMES]:
        q = _query(name)
        exact = [u for u, n, un in keyed if q in (n, un)]
        if len(exact) == 1:
            results.append({'input': name, 'status': 'matched', 'users': exact})
            continue
        if exact:
            results.append({'input': name, 'status': 'ambiguous', 'users': exact})
            continue
        close = [u for u in users if _partial(q, u)]
        if len(close) == 1 and _sure(q, close[0]):
            results.append({'input': name, 'status': 'matched', 'users': close})
            continue
        results.append({'input': name, 'status': 'ambiguous' if close else 'not_found',
                        'users': sorted(close, key=lambda u: u.shown_name.lower())[:8]})
    return results
