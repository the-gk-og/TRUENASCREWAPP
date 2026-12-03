"""
running_order.py
================
An event's running order: the acts / segments on the bill (a band, a changeover, the interval),
each with an ordered set of songs, planned lengths, start times worked out from the order, and the
actual times taken from the live clock on the night.

Stored in ``CrewRunItem``: top-level rows are acts, rows with a ``parent_id`` are songs. Older run
lists are flat, so every row is simply an act with no songs.

Planned times
-------------
The running order starts at ``run_start_for(event)``. Each act lasts its own length if one is
typed, otherwise the sum of its songs' lengths. Songs start one after another from their act's
start. Rows with no length take no time (and are counted as "missing").

Live clock
----------
``go(item)`` starts a row now: anything else still running ends (except the act a song belongs
to, which is started too if it wasn't). ``stop`` ends everything; ``reset`` clears the actual
times. Drift ("running 4 min late") compares the actual start of the row that is on now (or the
last finish, once the show is over) with its planned time.

Where the show is
-----------------
The *position* is the row on now, else the row that started last. **Next** is the first row after
the position that hasn't run yet, so a jump forward (Go to) leaves the rows it passed over behind
instead of replaying acts that already ran. **Skip** passes over the whole next act, songs and
all. **Back** re-opens the row that ran before the one on now (keeping its real start time) and
forgets the start of the one on now.

Undo
----
Every Go, Back, Skip, End and Clear times first saves every row's times (``remember``), so Undo
puts back exactly what that action changed (``undo``).
"""
from __future__ import annotations

import re

from datetime import datetime, timedelta

from extensions import db
from models import CrewRunItem
from services import changeover
from services.report_service import duration_minutes, run_start_for

QUIET_KINDS = ('changeover', 'interval', 'break', 'intermission', 'doors', 'curfew')


def is_quiet(kind: str | None) -> bool:
    """Changeovers, intervals and other gaps between acts (drawn quieter than the acts)."""
    k = (kind or '').strip().lower()
    return any(q in k for q in QUIET_KINDS)


def now() -> datetime:
    """The venue's wall clock. Recorded times keep whole seconds (see _second)."""
    return datetime.now()


def _second(t: datetime) -> datetime:
    return t.replace(microsecond=0)


def items_for(event_id: int) -> list[CrewRunItem]:
    return (CrewRunItem.query.filter_by(event_id=event_id)
            .order_by(CrewRunItem.order_number, CrewRunItem.id).all())


def tree(event_id: int, items: list[CrewRunItem] | None = None) -> list[tuple[CrewRunItem, list[CrewRunItem]]]:
    """[(act, [songs])] in order. A song whose act is missing is shown as an act."""
    items = items_for(event_id) if items is None else items
    ids = {i.id for i in items}
    songs: dict[int, list[CrewRunItem]] = {}
    acts = []
    for i in items:
        if i.parent_id and i.parent_id in ids:
            songs.setdefault(i.parent_id, []).append(i)
        else:
            acts.append(i)
    return [(a, songs.get(a.id, [])) for a in acts]


def sequence(event_id: int) -> list[CrewRunItem]:
    """Every row in show order: act, its songs, next act..."""
    out = []
    for act, songs in tree(event_id):
        out.append(act)
        out.extend(songs)
    return out


def _mins(a: datetime | None, b: datetime | None) -> float | None:
    return None if a is None or b is None else (b - a).total_seconds() / 60


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec='seconds') if dt else None


# A start this far from the plan was a run-through on another day (a rehearsal, a test), not the
# show running late: no "164 h early", just a hint to clear the times before the show.
OTHER_DAY_MINUTES = 12 * 60


def _late(planned, started):
    if not started:
        return None
    m = _mins(planned, started)
    return None if abs(m) > OTHER_DAY_MINUTES else m


def plan(event) -> dict:
    """The running order with planned and actual times, ready for the page (JSON) or the PDF."""
    start = run_start_for(event)
    clock = start
    acts, missing, timed = [], 0, False

    def row(item, at, length, n):
        actual_len = _mins(item.started_at, item.ended_at)
        return {
            'id': item.id, 'n': n, 'parent_id': None,
            'title': item.title, 'duration': item.duration or '', 'kind': item.kind or '',
            'description': item.description or '', 'notes': item.notes or '',
            'performers': item.performers or '', 'equipment': item.equipment or '',
            'minutes': duration_minutes(item.duration), 'length': length,
            'planned': at, 'planned_end': at + timedelta(minutes=length) if length is not None else None,
            'started_at': item.started_at, 'ended_at': item.ended_at,
            'late': _late(at, item.started_at),
            'actual_length': actual_len,
            'live': bool(item.started_at and not item.ended_at),
            'quiet': is_quiet(item.kind),
        }

    for n, (act, songs) in enumerate(tree(event.id), start=1):
        own = duration_minutes(act.duration)
        song_lengths = [duration_minutes(s.duration) for s in songs]
        song_sum = sum(m for m in song_lengths if m is not None) if any(m is not None for m in song_lengths) else None
        length = own if own is not None else song_sum
        if length is None:
            missing += 1
        else:
            timed = True
        a = row(act, clock, length, n)
        a['songs_length'] = song_sum
        a['songs'] = []
        at = clock
        for sn, (s, m) in enumerate(zip(songs, song_lengths), start=1):
            r = row(s, at, m, sn)
            r['parent_id'] = act.id
            a['songs'].append(r)
            at += timedelta(minutes=m or 0)
        acts.append(a)
        clock += timedelta(minutes=length or 0)

    changeover.annotate(acts)                             # what changes on stage between acts
    flat = [x for a in acts for x in [a, *a['songs']]]
    live = [x for x in flat if x['live']]
    current = live[-1] if live else None                 # the song on now, else the act
    started = [x for x in flat if x['started_at']]
    drift = None
    if current:
        drift = current['late']
    elif started:
        last = max(started, key=lambda x: (x['ended_at'] or x['started_at']))
        if last['ended_at'] and last['planned_end'] and last['late'] is not None:
            drift = _mins(last['planned_end'], last['ended_at'])
        else:
            drift = last['late']
    nxt = next_item_id(flat)
    pos = _position(flat)
    # Acts passed over without running (a Go to jumped past them): before the show's position
    # while it runs, every act that never ran once it's finished.
    finished = bool(started) and not live and nxt is None
    skipped = [{'id': a['id'], 'title': a['title']} for i, a in enumerate(acts)
               if not a['quiet'] and not a['started_at'] and not any(s['started_at'] for s in a['songs'])
               and (finished or (pos is not None and flat.index(a) < pos))]
    last_action = undo_label(event.id)
    return {
        'start': start, 'end': clock, 'total': _mins(start, clock), 'timed': timed, 'missing': missing,
        'acts': acts, 'count': len(acts), 'songs': sum(len(a['songs']) for a in acts),
        'current_id': current['id'] if current else None,
        'next_id': nxt,
        'skip_id': skip_item_id(flat),
        'back_id': back_item_id(flat),
        'skipped': skipped,
        'undo_what': last_action,
        'drift': drift,
        'expected_end': _expected_end(acts, flat, drift, timed, clock) if drift is not None and timed else None,
        'started': bool(started), 'live': bool(live),
        'other_day': any(x['late'] is None for x in started),
        'finished': finished,
    }


def _expected_end(acts, flat, drift, timed, planned_end):
    """When the show will end: the act on now runs to its planned length (or till now, if it's
    over), then every act still to come at its planned length. Acts already run or passed over
    don't count. Before the show (or between acts) it's the plan moved by the drift."""
    pos = _position(flat)
    live = [x for x in flat if x['live']]
    if not live or pos is None:
        return planned_end + timedelta(minutes=drift)
    act = next((a for a in acts if a['id'] == (live[-1]['parent_id'] or live[-1]['id'])), None)
    if act is None or act['length'] is None:
        return planned_end + timedelta(minutes=drift)
    t = act['started_at'] + timedelta(minutes=act['length'])
    t = max(t, now().replace(microsecond=0))
    i = acts.index(act)
    for a in acts[i + 1:]:
        if not a['started_at'] and a['length']:
            t += timedelta(minutes=a['length'])
    return t


def _position(flat) -> int | None:
    """Index of the row on now (the song, if one is on), else of the row that started last."""
    live = [i for i, x in enumerate(flat) if x['live']]
    if live:
        return live[-1]
    best = None
    for i, x in enumerate(flat):
        if x['started_at'] and (best is None or (x['started_at'], i) >= (flat[best]['started_at'], best)):
            best = i
    return best


def _first_unplayed(flat, after: int) -> int | None:
    for i in range(after + 1, len(flat)):
        if not flat[i]['started_at']:
            return i
    return None


def _next_index(flat) -> int | None:
    if not flat:
        return None
    pos = _position(flat)
    return _first_unplayed(flat, -1 if pos is None else pos)


def next_item_id(flat: list[dict]) -> int | None:
    """What "Next" starts: the first row after the one on now (or the last one that ran) that
    hasn't run yet. Rows a Go to jumped past stay behind; nothing that ran is offered again."""
    i = _next_index(flat)
    return flat[i]['id'] if i is not None else None


def skip_item_id(flat: list[dict]) -> int | None:
    """What "Skip" starts: the row after Next, passing over a whole act (its songs too) when Next
    is an act."""
    i = _next_index(flat)
    if i is None:
        return None
    end = i
    if flat[i]['parent_id'] is None:
        while end + 1 < len(flat) and flat[end + 1]['parent_id'] == flat[i]['id']:
            end += 1
    j = _first_unplayed(flat, end)
    return flat[j]['id'] if j is not None else None


def back_item_id(flat: list[dict]) -> int | None:
    """What "Back" goes back to: the row that started most recently before the one on now (or,
    with nothing on, the last row that ran, which Back starts again)."""
    pos = _position(flat)
    if pos is None:
        return None
    live = [i for i, x in enumerate(flat) if x['live']]
    if not live:
        return flat[pos]['id']
    best = None
    for i, x in enumerate(flat):
        if i != pos and x['started_at'] and (best is None or (x['started_at'], i) > (flat[best]['started_at'], best)):
            best = i
    return flat[best]['id'] if best is not None else None


def to_json(p: dict) -> dict:
    """plan() with datetimes as ISO strings and minutes rounded, for the page."""
    def conv(v):
        if isinstance(v, datetime):
            return _iso(v)
        if isinstance(v, float):
            return round(v, 2)
        if isinstance(v, list):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        return v
    out = conv(p)
    # To the millisecond, so pages can keep their clock in step with the server's without a
    # whole second of rounding making the countdown jump back and forth.
    out['now'] = now().isoformat(timespec='milliseconds')
    return out


# ---------------------------------------------------------------- live clock

# ---------------------------------------------------------------- undo for the live clock

UNDO_DEPTH = 30


def _undo_key(event_id: int) -> str:
    return f'event.run_undo.{event_id}'


def _undo_stack(event_id: int) -> list:
    from services.settings_service import get_setting
    stack = get_setting(_undo_key(event_id), [])
    return stack if isinstance(stack, list) else []


def remember(event_id: int, what: str) -> None:
    """Save every row's times before a live action, so Undo can put them back exactly."""
    from services.settings_service import set_setting
    times = {str(i.id): [_iso(i.started_at), _iso(i.ended_at)]
             for i in CrewRunItem.query.filter_by(event_id=event_id).all()}
    stack = (_undo_stack(event_id) + [{'what': what[:200], 'times': times}])[-UNDO_DEPTH:]
    set_setting(_undo_key(event_id), stack)


def undo_label(event_id: int) -> str | None:
    """What Undo would take back ("Go: The Openers"), or None."""
    stack = _undo_stack(event_id)
    return stack[-1].get('what') if stack else None


def undo(event_id: int) -> str | None:
    """Take back the last live action: every row gets the times it had just before it. Rows
    deleted since are left alone; rows added since had no times then and get none. Returns what
    was undone, or None when there is nothing saved."""
    from services.settings_service import set_setting
    stack = _undo_stack(event_id)
    if not stack:
        return None
    last = stack.pop()
    times = last.get('times') or {}
    for i in CrewRunItem.query.filter_by(event_id=event_id).all():
        st, en = times.get(str(i.id), [None, None])
        i.started_at, i.ended_at = _dt(st), _dt(en)
    set_setting(_undo_key(event_id), stack)
    return last.get('what') or 'the last change'


def forget_undo(event_id: int) -> None:
    from services.settings_service import set_setting
    set_setting(_undo_key(event_id), [])


def go(item: CrewRunItem, at: datetime | None = None, what: str | None = None) -> None:
    """Start this row now: whatever else is running ends, and a song's act starts with it."""
    remember(item.event_id, what or f'Go: {item.title}')
    at = _second(at or now())
    keep = {item.id}
    if item.parent:
        keep.add(item.parent.id)
        if not item.parent.started_at or item.parent.ended_at:
            item.parent.started_at, item.parent.ended_at = item.parent.started_at or at, None
    for other in CrewRunItem.query.filter_by(event_id=item.event_id).filter(
            CrewRunItem.started_at.isnot(None), CrewRunItem.ended_at.is_(None)).all():
        if other.id not in keep:
            other.ended_at = at
    item.started_at, item.ended_at = at, None


def stop(event_id: int, at: datetime | None = None) -> None:
    at = _second(at or now())
    running = CrewRunItem.query.filter_by(event_id=event_id).filter(
        CrewRunItem.started_at.isnot(None), CrewRunItem.ended_at.is_(None)).all()
    if running:
        remember(event_id, 'End')
    for other in running:
        other.ended_at = at


def back(event_id: int) -> CrewRunItem | None:
    """Go back one: the row that ran before the one on now is on again with its real start time,
    and the row on now (and its act, if it came with it) goes back to not started. With nothing
    on, the last row that ran is simply on again. Returns that row, or None."""
    rows = sequence(event_id)
    flat = [{'id': r.id, 'parent_id': r.parent_id if r.parent_id in {x.id for x in rows} else None,
             'started_at': r.started_at, 'live': bool(r.started_at and not r.ended_at)} for r in rows]
    target_id = back_item_id(flat)
    if target_id is None:
        return None
    by_id = {r.id: r for r in rows}
    target = by_id[target_id]
    remember(event_id, f'Back: {target.title}')
    keep = {target.id, target.parent_id}
    for r in rows:
        if r.id not in keep and r.started_at and not r.ended_at:
            r.started_at = r.ended_at = None               # it hadn't really started
    target.ended_at = None
    if target.parent_id in by_id:
        parent = by_id[target.parent_id]
        parent.started_at, parent.ended_at = parent.started_at or target.started_at, None
    return target


def reset(event_id: int) -> None:
    rows = CrewRunItem.query.filter_by(event_id=event_id).all()
    if any(i.started_at or i.ended_at for i in rows):
        remember(event_id, 'Clear times')
    for i in rows:
        i.started_at = i.ended_at = None


# ---------------------------------------------------------------- ordering

def renumber(event_id: int) -> None:
    """1, 2, 3... for the acts, and again within each act's songs."""
    for n, (act, songs) in enumerate(tree(event_id), start=1):
        act.order_number = n
        for sn, s in enumerate(songs, start=1):
            s.order_number = sn


def next_number(event_id: int, parent_id: int | None) -> int:
    q = db.session.query(db.func.max(CrewRunItem.order_number)).filter_by(event_id=event_id)
    q = q.filter(CrewRunItem.parent_id.is_(None)) if parent_id is None else q.filter(CrewRunItem.parent_id == parent_id)
    return (q.scalar() or 0) + 1


def apply_tree(event_id: int, order: list) -> None:
    """Reorder from [{'id': act, 'songs': [ids]}, ...]. Unknown ids are ignored; rows left out keep
    their place after the ones given. Songs can move between acts; an act can't become a song."""
    items = {i.id: i for i in CrewRunItem.query.filter_by(event_id=event_id).all()}
    seen = set()
    n = 0
    for entry in order:
        aid = entry.get('id') if isinstance(entry, dict) else entry
        act = items.get(aid if isinstance(aid, int) else None)
        if not act or aid in seen:
            continue
        seen.add(aid)
        n += 1
        act.parent_id, act.order_number = None, n
        sn = 0
        for sid in (entry.get('songs') or [] if isinstance(entry, dict) else []):
            song = items.get(sid if isinstance(sid, int) else None)
            if not song or sid in seen or song.songs:
                continue                                  # an act with songs can't go inside another
            seen.add(sid)
            sn += 1
            song.parent_id, song.order_number = act.id, sn
    for act, songs in tree(event_id, sorted(items.values(), key=lambda i: (i.order_number, i.id))):
        if act.id not in seen:
            n += 1
            act.order_number = n
    db.session.flush()
    renumber(event_id)


_PLANNED = ('order_number', 'title', 'description', 'duration', 'kind', 'notes', 'performers', 'equipment')


def snapshot(event_id: int) -> list[dict]:
    """The planned parts of a running order as plain data: [{act fields..., 'songs': [...]}]."""
    return [{**{k: getattr(act, k) for k in _PLANNED},
             'songs': [{k: getattr(s, k) for k in _PLANNED} for s in songs]}
            for act, songs in tree(event_id)]


def restore(acts: list[dict], event_id: int) -> None:
    """Add a snapshot()'s acts and songs to an event's running order."""
    def row(d, parent_id=None):
        return CrewRunItem(event_id=event_id, parent_id=parent_id,
                           **{k: d.get(k) for k in _PLANNED if k != 'order_number'},
                           order_number=d.get('order_number') or 0)
    for a in acts or []:
        new = row(a)
        db.session.add(new)
        db.session.flush()
        for s in a.get('songs') or []:
            db.session.add(row(s, new.id))


def copy_to(src_event_id: int, dst_event_id: int) -> None:
    """Copy a running order to another event (planned parts only, not the actual times)."""
    restore(snapshot(src_event_id), dst_event_id)


# ---------------------------------------------------------------------------
# Undo a delete, duplicate an act
# ---------------------------------------------------------------------------

def _row_undo(item: CrewRunItem) -> dict:
    return {**{k: getattr(item, k) for k in _PLANNED},
            'started_at': _iso(item.started_at), 'ended_at': _iso(item.ended_at),
            'inputs': [{'channel_id': u.channel_id, 'label': u.label, 'performer': u.performer}
                       for u in getattr(item, 'inputs', [])]}


def undo_data(item: CrewRunItem) -> dict:
    """Everything needed to put a row back exactly as it was (its songs too, for an act): sent
    to the page with the delete, and back to put_back() if the delete is undone."""
    return {**_row_undo(item), 'parent_id': item.parent_id,
            'songs': [_row_undo(s) for s in sorted(item.songs, key=lambda s: (s.order_number, s.id))]}


def _make_space(event_id: int, parent_id: int | None, at: int) -> int:
    """Shift the rows at position ``at`` and after down one, so a row can go in at ``at``.
    Returns the position to use (the end, if ``at`` is past it)."""
    renumber(event_id)
    q = CrewRunItem.query.filter_by(event_id=event_id)
    q = q.filter(CrewRunItem.parent_id.is_(None)) if parent_id is None else q.filter(CrewRunItem.parent_id == parent_id)
    rows = q.all()
    at = max(1, min(int(at or 0) or len(rows) + 1, len(rows) + 1))
    for r in rows:
        if r.order_number >= at:
            r.order_number += 1
    return at


def _dt(v):
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v)).replace(tzinfo=None, microsecond=0)
    except ValueError:
        return None


def _clip(v, n=None):
    s = str(v).strip() if v is not None else ''
    return s[:n] if n else s


_LIMITS = {'title': 200, 'duration': 50, 'kind': 50}


def _row_from(d: dict, event_id: int, parent_id: int | None, order_number: int) -> CrewRunItem:
    vals = {k: _clip(d.get(k), _LIMITS.get(k)) or None for k in _PLANNED if k != 'order_number'}
    vals['title'] = vals['title'] or 'Untitled'
    return CrewRunItem(event_id=event_id, parent_id=parent_id, order_number=order_number,
                       started_at=_dt(d.get('started_at')), ended_at=_dt(d.get('ended_at')), **vals)


def _inputs_from(d: dict, act: CrewRunItem, channels: set[int]) -> None:
    from models import ActInput
    seen = set()
    for u in d.get('inputs') or []:
        cid = u.get('channel_id') if isinstance(u, dict) else None
        if isinstance(cid, int) and cid in channels and cid not in seen:
            seen.add(cid)
            db.session.add(ActInput(channel_id=cid, act_id=act.id,
                                    label=_clip(u.get('label'), 120) or None,
                                    performer=_clip(u.get('performer'), 120) or None))


# --- Restore guard (security QC #8): undo data comes from the browser, so clip it and only keep
# recorded times that fall inside the event, before put_back() turns it into rows.
_RESTORE_TEXT = {'title': 200, 'duration': 50, 'kind': 50, 'description': 5000, 'notes': 5000,
                 'performers': 5000, 'equipment': 5000}
_RESTORE_MAX_SONGS = 100
_RESTORE_MAX_INPUTS = 200


def _restore_window(event_id: int):
    from models import Event
    ev = db.session.get(Event, event_id)
    if not ev:
        return None, None
    # A row can't have run before its event existed (created_at is UTC, times are venue-local:
    # a day's slack covers any offset) or in the future. Rehearsal runs ahead of show day stay valid.
    first = min(t for t in (ev.created_at, ev.event_date) if t) if (ev.created_at or ev.event_date) else None
    if first is None:
        return None, None
    return first - timedelta(days=1), datetime.now() + timedelta(minutes=5)


def _restore_clean(d: dict, lo, hi) -> dict:
    """A copy of one undo row with text clipped and out-of-range or inconsistent times dropped."""
    out = {k: v for k, v in d.items() if k not in _RESTORE_TEXT and k not in ('started_at', 'ended_at')}
    for k, n in _RESTORE_TEXT.items():
        if d.get(k) is not None:
            out[k] = _clip(d.get(k), n)
    start, end = _dt(d.get('started_at')), _dt(d.get('ended_at'))
    ok = lambda t: t is not None and lo is not None and lo <= t <= hi
    if ok(start):
        out['started_at'] = start.isoformat()
        if ok(end) and end >= start:
            out['ended_at'] = end.isoformat()
    if isinstance(d.get('inputs'), list):
        out['inputs'] = d['inputs'][:_RESTORE_MAX_INPUTS]
    return out


def put_back(event_id: int, data: dict) -> CrewRunItem:
    """Undo a delete: re-create a row from undo_data() in its old place, with its songs, recorded
    times and input-list uses. A song whose act has gone since comes back as an act at the end.
    Raises ValueError for data that isn't a row."""
    from models import InputChannel
    if not isinstance(data, dict) or not _clip(data.get('title')):
        raise ValueError('Nothing to put back')
    lo, hi = _restore_window(event_id)
    data = _restore_clean(data, lo, hi)
    parent_id = data.get('parent_id')
    parent = db.session.get(CrewRunItem, parent_id) if isinstance(parent_id, int) else None
    if not parent or parent.event_id != event_id or parent.parent_id is not None:
        parent_id = None
    songs = data.get('songs') if parent_id is None else None
    at = data.get('order_number') if isinstance(data.get('order_number'), int) else 0
    if parent_id is None and data.get('parent_id') is not None:
        at = 0                                              # its act has gone: to the end
    pos = _make_space(event_id, parent_id, at)
    row = _row_from(data, event_id, parent_id, pos)
    db.session.add(row)
    db.session.flush()
    channels = {c.id for c in InputChannel.query.filter_by(event_id=event_id).all()}
    if parent_id is None:
        _inputs_from(data, row, channels)
    songs = songs if isinstance(songs, list) else []
    for n, s in enumerate([s for s in songs if isinstance(s, dict) and _clip(s.get('title'))][:_RESTORE_MAX_SONGS],
                          start=1):
        db.session.add(_row_from(_restore_clean(s, lo, hi), event_id, row.id, n))
    db.session.flush()
    renumber(event_id)
    return row


def duplicate(act: CrewRunItem) -> CrewRunItem:
    """Copy an act with its songs, performers, equipment and input-list uses (not the recorded
    times), straight after the original."""
    from models import ActInput
    pos = _make_space(act.event_id, None, act.order_number + 1)
    copy = CrewRunItem(event_id=act.event_id, parent_id=None, order_number=pos,
                       **{k: getattr(act, k) for k in _PLANNED if k != 'order_number'})
    copy.title = (f'{act.title} (copy)')[:200]
    db.session.add(copy)
    db.session.flush()
    for s in sorted(act.songs, key=lambda s: (s.order_number, s.id)):
        db.session.add(CrewRunItem(event_id=act.event_id, parent_id=copy.id,
                                   **{k: getattr(s, k) for k in _PLANNED}))
    for u in act.inputs:
        db.session.add(ActInput(channel_id=u.channel_id, act_id=copy.id, label=u.label, performer=u.performer))
    db.session.flush()
    renumber(act.event_id)
    return copy


# ---------------------------------------------------------------------------
# Importing a running order pasted from Word / Excel / Google Docs, or typed as text
# ---------------------------------------------------------------------------

MAX_IMPORT_ROWS = 300
SONG_MARK = re.compile(r'^\s*(?:[-•*–]|\d+\s*[-–.)])\s*')       # "- Song", "• Song", "1- Song", "2. Song", "3) Song"
_NUMBERED_SONGS = re.compile(r'(?<=[a-z\'’)!?])(?=\d+\s*[-–.)]\s*\S)')  # "Dreams2- Scarborough" -> two lines
_HEADERS = {
    'number':     ('#', 'no', 'no.', 'number', 'act', 'act #', 'act no', 'item', 'order', 'slot'),
    'title':      ('name', 'group', 'title', 'band', 'performance', 'piece', 'what', 'segment', 'act name'),
    'duration':   ('timing', 'time', 'length', 'duration', 'mins', 'minutes'),
    'performers': ('students', 'performers', 'who', 'cast', 'artist', 'artists', 'members', 'people'),
    'equipment':  ('equipment', 'requirements', 'needs', 'tech', 'gear', 'technical', 'production'),
    'kind':       ('type', 'kind', 'category'),
    'notes':      ('notes', 'comments', 'other'),
}

# What a third column with no heading can be. Anything else there is kept as a note, not a type.
_KINDS = {'band', 'act', 'headliner', 'support', 'changeover', 'interval', 'intermission', 'break', 'speech',
          'mc', 'choir', 'dance', 'drama', 'solo', 'duo', 'ensemble', 'video', 'awards', 'other'}
_TOTAL_ROW = re.compile(r'(?i)\s*(?:grand\s+)?totals?(?:\s+(?:time|length|running\s+time))?\s*:?\s*|\s*running\s+time\s*:?\s*')
# A length at the end of a title: "(15 min)", "- 5 min", "20m", "(3:45)". It needs a unit or a colon,
# so "Act 2" or "Year 9" stay as they are.
_TITLE_LENGTHS = (
    re.compile(r'\s*\(\s*([^()]*?)\s*\)\s*$'),
    re.compile(r'\s+[-–—:,]\s*(\d[\d.:]*\s*[a-z]*(?:\s*\d{1,2})?)\s*$', re.I),
    re.compile(r'\s+(\d+(?:\.\d+)?\s*(?:h|hrs?|hours?|m|mins?|minutes?)(?:\s*\d{1,2})?)\s*$', re.I),
)


def split_title_length(title: str) -> tuple[str, str]:
    """'The Openers (15 min)' -> ('The Openers', '15 min'); a title with no length comes back as is."""
    from services.report_service import duration_minutes
    for pat in _TITLE_LENGTHS:
        m = pat.search(title or '')
        if not m:
            continue
        cand = m.group(1).strip()
        if (re.search(r'[a-z]', cand, re.I) or ':' in cand) and duration_minutes(cand) is not None:
            rest = title[:m.start()].strip()
            if rest:
                return rest, cand
    return title, ''


def _plain_cells(cells: list[str]) -> dict:
    """A row with no heading row: Name, then a length, a type and anything else (kept as notes)."""
    from services.report_service import duration_minutes
    got = {'title': cells[0] if cells else ''}
    notes = []
    for c in cells[1:]:
        c = c.strip()
        if not c:
            continue
        if 'duration' not in got and duration_minutes(c) is not None:
            got['duration'] = c
        elif 'kind' not in got and c.lower() in _KINDS:
            got['kind'] = c
        else:
            notes.append(c)
    if notes:
        got['notes'] = ' · '.join(notes)
    return got


_TEXT_SONG = re.compile(r'^\s*[-•*–]\s*|^(?:\t|\s{2,})(?=\S)')    # a typed song line: "- Song" or indented
_PLAIN_COLS = {0: 'title', 1: 'duration', 2: 'kind', 3: 'notes'}   # no header: Name | Length | Type | Notes


def _header_field(cell: str) -> str | None:
    words = re.sub(r'[^a-z#./ ]+', ' ', cell.lower()).replace('/', ' ').split()
    text = ' '.join(words)
    for field, keys in _HEADERS.items():
        if field == 'number':
            if text in keys:
                return field
        elif any(k in words or k == text for k in keys):
            return field
    return None


def _header_map(row: list[str]) -> dict[int, str] | None:
    """{column: field} if this row looks like a table header, else None."""
    found = {i: f for i, c in enumerate(row) if c.strip() and (f := _header_field(c))}
    fields = set(found.values())
    if len(found) < 2 or len(found) < len([c for c in row if c.strip()]) - 1:
        return None
    if 'title' not in fields:                    # "Act | Timing | Students": the Act column is the name
        num = [i for i, f in found.items() if f == 'number']
        if not num:
            return None
        found[num[0]] = 'title'
    return found


def _lines(cell: str) -> list[str]:
    out = []
    for line in str(cell or '').replace('\r', '\n').split('\n'):
        out += [x.strip() for x in _NUMBERED_SONGS.sub('\n', line).split('\n')]
    return [x for x in out if x]


def _clean_title(text: str) -> str:
    return re.sub(r'\s*[:\-–]\s*$', '', text).strip()


def _join(cell: str) -> str:
    return '\n'.join(_lines(cell))


def parse_table(rows: list[list[str]], cols: dict[int, str] | None = None) -> list[dict]:
    """Rows of cells (a table copied from Word, Excel or Docs) -> [{act fields, 'songs': [...]}].

    A header row ("Act | Group/name | Timing | Students | Equipment") decides the columns; without
    one the columns are Name | Length | Type | Notes, after an optional leading number column.
    A name cell with several lines is an act and its songs ("Concert Band:" then "1- Haydn ...").
    A row with one cell (often a merged "INTERVAL" row) is a segment of its own.
    """
    rows = [[str(c or '') for c in r] for r in rows if any(str(c or '').strip() for c in r)][:MAX_IMPORT_ROWS]
    plain = cols == 'plain'                       # no heading row: work out each cell (see _plain_cells)
    if plain:
        cols = None
    for i, r in enumerate(rows[:3] if cols is None and not plain else []):
        if (m := _header_map(r)):
            cols, rows = m, rows[i + 1:]
            break
    off = 0
    if cols is None:
        plain = True
        numbered = sum(1 for r in rows if len(r) > 1 and re.fullmatch(r'\s*\d+[.)]?\s*', r[0]))
        off = 1 if rows and numbered >= max(1, len(rows) // 2) else 0

    acts = []
    for r in rows:
        filled = [c for c in r if c.strip()]
        if len(filled) == 1 and not re.fullmatch(r'\s*\d+[.)]?\s*', filled[0]):
            title_lines = _lines(filled[0])
            act = {'title': _clean_title(title_lines[0]), 'songs': []}
            for extra in title_lines[1:]:
                act['songs'].append({'title': SONG_MARK.sub('', extra)})
        else:
            got = _plain_cells(r[off:]) if plain else {f: r[i] for i, f in cols.items() if i < len(r)}
            title_lines = _lines(got.get('title', ''))
            if not title_lines:
                continue
            act = {'title': _clean_title(SONG_MARK.sub('', title_lines[0])) or title_lines[0],
                   'duration': (_lines(got.get('duration', '')) or [''])[0],
                   'kind': ' '.join(_lines(got.get('kind', ''))),
                   'performers': _join(got.get('performers', '')),
                   'equipment': _join(got.get('equipment', '')),
                   'notes': _join(got.get('notes', '')),
                   'songs': [{'title': SONG_MARK.sub('', x)} for x in title_lines[1:] if SONG_MARK.sub('', x)]}
        if _TOTAL_ROW.fullmatch(act['title']):
            continue                                     # a "Total" row isn't an act
        if not act.get('duration'):                      # "The Openers (15 min)": the length goes in Length
            act['title'], act['duration'] = split_title_length(act['title'])
        for song in act['songs']:
            if not song.get('duration'):
                song['title'], song['duration'] = split_title_length(song['title'])
        if not act.get('kind') and re.fullmatch(r'(?i)interval|intermission|break|changeover', act['title']):
            act['kind'] = act['title'].title()
        acts.append(act)
    return acts


def parse_text(text: str) -> list[dict]:
    """Typed text: one act per line ("Act | Length | Type | Notes", tabs work too), songs under
    their act starting with "-" or indented ("- Song | Length | Notes"). A header line is skipped."""
    acts: list[dict] = []
    lines = [l for l in str(text or '').replace('\r', '').split('\n') if l.strip()][:MAX_IMPORT_ROWS]
    table = []
    for raw in lines:
        is_song = bool(table) and bool(_TEXT_SONG.match(raw))
        cells = [c.strip() for c in re.split(r'\t|\s*\|\s*', _TEXT_SONG.sub('', raw).strip())]
        if is_song:
            table.append(('song', cells))
        else:
            table.append(('act', cells))
    head = None
    if table and table[0][0] == 'act' and (m := _header_map(table[0][1])):
        head, table = m, table[1:]
    for kind, cells in table:
        if kind == 'song' and acts:
            title, length = cells[0], cells[1] if len(cells) > 1 else ''
            if not length:
                title, length = split_title_length(title)
            acts[-1]['songs'].append({'title': title, 'duration': length, 'notes': ' '.join(cells[2:])})
            continue
        if not head:
            cells[0] = re.sub(r'^\s*\d+[.)]\s+', '', cells[0])
        acts += parse_table([cells], head or 'plain')
    return acts


def import_acts(event_id: int, acts: list[dict]) -> dict:
    """Add parsed acts (and their songs) to the end of the running order."""
    n_acts = n_songs = 0
    order = next_number(event_id, None)
    for a in acts:
        title = (a.get('title') or '').strip()[:200]
        if not title:
            continue
        act = CrewRunItem(event_id=event_id, order_number=order, title=title,
                          duration=(a.get('duration') or '').strip()[:50] or None,
                          kind=(a.get('kind') or '').strip()[:50] or None,
                          notes=(a.get('notes') or '').strip() or None,
                          performers=(a.get('performers') or '').strip() or None,
                          equipment=(a.get('equipment') or '').strip() or None)
        db.session.add(act)
        db.session.flush()
        order += 1
        n_acts += 1
        for sn, s in enumerate((x for x in a.get('songs', []) if (x.get('title') or '').strip()), start=1):
            db.session.add(CrewRunItem(event_id=event_id, parent_id=act.id, order_number=sn,
                                       title=s['title'].strip()[:200],
                                       duration=(s.get('duration') or '').strip()[:50] or None,
                                       notes=(s.get('notes') or '').strip() or None))
            n_songs += 1
    return {'acts': n_acts, 'songs': n_songs}
