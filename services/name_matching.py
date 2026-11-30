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


def split_names(text: str) -> list:
    """The names in a pasted list, in order, without blanks, bullets or repeats."""
    out, seen = [], set()
    for part in _SPLIT.split(str(text or '')):
        name = _SPACES.sub(' ', _BULLET.sub('', part)).strip()
        key = norm(name)
        if key and key not in seen:
            seen.add(key)
            out.append(name)
    return out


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


def match_names(text: str, users) -> list:
    """For each pasted name: {'input', 'status': matched|ambiguous|not_found, 'users': [User]}.

    ``users`` is everyone who could be added. Exact name or username -> matched (or
    ambiguous when two people share it); only part of a name fits -> ambiguous, so a
    person checks it; nothing fits -> not_found.
    """
    users = list(users)
    keyed = [(u, norm(u.shown_name), norm(u.username)) for u in users]
    results = []
    for name in split_names(text)[:MAX_NAMES]:
        q = norm(name)
        exact = [u for u, n, un in keyed if q in (n, un)]
        if len(exact) == 1:
            results.append({'input': name, 'status': 'matched', 'users': exact})
            continue
        if exact:
            results.append({'input': name, 'status': 'ambiguous', 'users': exact})
            continue
        close = [u for u in users if _partial(q, u)]
        results.append({'input': name, 'status': 'ambiguous' if close else 'not_found',
                        'users': sorted(close, key=lambda u: u.shown_name.lower())[:8]})
    return results
