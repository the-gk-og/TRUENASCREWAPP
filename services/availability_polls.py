"""services/availability_polls.py — who a poll asks, the results grid, and notifying people.

A poll's recipients are fixed when it is sent (AvailabilityPollRecipient), so a reminder only
chases the people who were asked. Notifications go out as Web Push (kind 'availability_poll')
and, when email is set up, a short email. Never raises to callers.
"""
import json
import threading
from datetime import datetime

from sqlalchemy import or_

from extensions import db
from models import AvailabilityPoll, AvailabilityPollRecipient, AvailabilityPollResponse, User

ANSWERS = ('yes', 'maybe', 'no')
AUDIENCES = ('all', 'people', 'skills')


def crew_users():
    """Everyone who can be asked / put on a shift: crew and staff, not cast-only accounts."""
    return (User.query.filter(or_(User.user_role.in_(('crew', 'staff')), User.user_role.is_(None)))
            .filter(or_(User.is_cast.is_(False), User.is_cast.is_(None), User.is_admin.is_(True)))
            .all())


def audience_ids(poll) -> list:
    try:
        return [int(i) for i in json.loads(poll.audience_ids or '[]')]
    except (ValueError, TypeError):
        return []


def resolve_audience(audience: str, ids: list) -> list:
    """The people an audience choice means today."""
    people = crew_users()
    if audience == 'people':
        wanted = set(ids)
        return [u for u in people if u.id in wanted]
    if audience == 'skills':
        from services.training_service import signoff_state
        wanted = set(ids)
        return [u for u in people
                if any(signoff_state(u.id, sid) in ('valid', 'expiring') for sid in wanted)]
    return people


def slot_when(slot) -> str:
    """'Sat 6 Dec', 'Sat 6 Dec, 6:00 PM – 10:00 PM' or across days."""
    def d(dt): return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"
    def t(dt): return dt.strftime('%I:%M %p').lstrip('0')
    if slot.all_day or not slot.end:
        if slot.end and slot.end.date() != slot.start.date():
            return f'{d(slot.start)} – {d(slot.end)}'
        return d(slot.start) if slot.all_day else f'{d(slot.start)}, {t(slot.start)}'
    if slot.end.date() == slot.start.date():
        return f'{d(slot.start)}, {t(slot.start)} – {t(slot.end)}'
    return f'{d(slot.start)} {t(slot.start)} – {d(slot.end)} {t(slot.end)}'


def slot_title(slot) -> str:
    return slot.label or slot_when(slot)


def my_answers(poll, user_id) -> dict:
    """{slot_id: response} for one person."""
    ids = [s.id for s in poll.slots]
    if not ids:
        return {}
    rows = AvailabilityPollResponse.query.filter(AvailabilityPollResponse.slot_id.in_(ids),
                                                 AvailabilityPollResponse.user_id == user_id).all()
    return {r.slot_id: r for r in rows}


def is_recipient(poll, user_id) -> bool:
    return any(r.user_id == user_id for r in poll.recipients)


def waiting_on(poll) -> list:
    """Recipients who haven't answered every slot."""
    n = len(poll.slots)
    ids = [s.id for s in poll.slots]
    counts = dict(db.session.query(AvailabilityPollResponse.user_id, db.func.count())
                  .filter(AvailabilityPollResponse.slot_id.in_(ids or [-1]))
                  .group_by(AvailabilityPollResponse.user_id).all())
    return [r.user for r in poll.recipients if r.user and counts.get(r.user_id, 0) < n]


def polls_to_answer(user_id) -> list:
    """Open polls this person was asked in and hasn't fully answered, newest first."""
    polls = (AvailabilityPoll.query.join(AvailabilityPollRecipient)
             .filter(AvailabilityPollRecipient.user_id == user_id, AvailabilityPoll.closed_at.is_(None))
             .order_by(AvailabilityPoll.created_at.desc()).all())
    out = []
    for p in polls:
        mine = my_answers(p, user_id)
        if len(mine) < len(p.slots):
            out.append(p)
    return out


def on_event_ids(event, start, end) -> set:
    """People with a shift on ``event`` (not declined) that overlaps start-end."""
    from models import Shift, ShiftAssignment
    if not event:
        return set()
    rows = (db.session.query(ShiftAssignment.user_id).join(Shift)
            .filter(Shift.event_id == event.id, ShiftAssignment.status != 'rejected',
                    Shift.shift_date < end, Shift.shift_end_date > start).all())
    return {r[0] for r in rows}


def slot_window(slot, event=None):
    """The times a slot's people would be added for: the slot's own, or the event's for an all-day slot."""
    if not slot.all_day and slot.end:
        return slot.start, slot.end
    event = event or slot.event or (slot.poll.event if getattr(slot, 'poll', None) else None)
    if event:
        return event.event_date, event.event_end_date or event.event_date
    return slot.start, slot.end or slot.start


def added_ids(poll) -> dict:
    """{slot_id: user ids already on a shift for that slot's event at that time}, for slots
    linked to an event (directly or through the poll)."""
    out = {}
    for s in poll.slots:
        event = s.event or getattr(poll, 'event', None)
        out[s.id] = on_event_ids(event, *slot_window(s, event)) if event else set()
    return out


def grid(poll) -> dict:
    """People by slot. rows: [{user, cells: {slot_id: response|None}, answered, asked}]."""
    responses = (AvailabilityPollResponse.query
                 .filter(AvailabilityPollResponse.slot_id.in_([s.id for s in poll.slots] or [-1])).all())
    by_user = {}
    for r in responses:
        by_user.setdefault(r.user_id, {})[r.slot_id] = r
    asked = {r.user_id for r in poll.recipients}
    users = {r.user.id: r.user for r in poll.recipients if r.user}
    for r in responses:
        if r.user:
            users.setdefault(r.user_id, r.user)
    rows = []
    for u in sorted(users.values(), key=lambda u: u.shown_name.lower()):
        cells = by_user.get(u.id, {})
        rows.append({'user': u, 'cells': {s.id: cells.get(s.id) for s in poll.slots},
                     'answered': len(cells), 'asked': u.id in asked})
    totals = {}
    for s in poll.slots:
        t = {a: 0 for a in ANSWERS}
        for row in rows:
            r = row['cells'][s.id]
            if r:
                t[r.answer] = t.get(r.answer, 0) + 1
        t['waiting'] = sum(1 for row in rows if row['asked'] and row['cells'][s.id] is None)
        totals[s.id] = t
    added = added_ids(poll)
    for s in poll.slots:
        yes = {row['user'].id for row in rows if row['cells'][s.id] and row['cells'][s.id].answer == 'yes'}
        totals[s.id]['added'] = len(yes & added[s.id])
        totals[s.id]['all_added'] = bool(yes) and yes <= added[s.id]
    return {'rows': rows, 'totals': totals, 'added': added}


def grid_json(poll) -> dict:
    g = grid(poll)
    return {
        'slots': [{'id': s.id, 'title': slot_title(s), 'when': slot_when(s), **g['totals'][s.id]}
                  for s in poll.slots],
        'people': [{'user_id': row['user'].id, 'name': row['user'].shown_name, 'asked': row['asked'],
                    'answers': {str(sid): ({'answer': r.answer, 'note': r.note or ''} if r else None)
                                for sid, r in row['cells'].items()}}
                   for row in g['rows']],
    }


def yes_user_ids(slot, include_maybe=False) -> list:
    wanted = ('yes', 'maybe') if include_maybe else ('yes',)
    return [r.user_id for r in slot.responses if r.answer in wanted]


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

def notify(poll, users, url: str, reminder: bool = False) -> int:
    """Push (and email, if set up) each person a link to answer. Runs after the request
    (inline when TESTING). Returns how many people it was sent to."""
    from flask import current_app
    from services import push_service
    from services.email_service import send_email

    jobs = [{'user_id': u.id, 'email': u.email, 'name': u.shown_name} for u in users]
    if not jobs:
        return 0
    title = ('Reminder: ' if reminder else 'Availability: ') + poll.title
    dates = ', '.join(slot_title(s) for s in poll.slots[:3]) + (' …' if len(poll.slots) > 3 else '')
    by = f"\nPlease answer by {poll.answer_by.strftime('%a %d %b')}." if poll.answer_by else ''
    body = (f"{'Still waiting on your answer' if reminder else 'Which of these can you do?'}: {dates}")
    path = url.split('://', 1)[-1]
    path = '/' + path.split('/', 1)[1] if '/' in path else '/'
    app = current_app._get_current_object()
    mail_on = bool(app.config.get('MAIL_USERNAME'))

    def run():
        with app.app_context():
            for j in jobs:
                push_service.send_to_user(j['user_id'], 'availability_poll', title, body, path,
                                          tag=f'poll-{poll.id}')
                if mail_on and j['email']:
                    try:
                        send_email(title, j['email'],
                                   f"Hi {j['name']},\n\n{body}{by}\n\n"
                                   f"{poll.message + chr(10) + chr(10) if poll.message else ''}"
                                   f"Answer Yes, Maybe or No for each date here:\n{url}\n")
                    except Exception as exc:              # noqa: BLE001
                        print(f"❌ Poll email to {j['email']} failed: {exc}")

    if app.config.get('TESTING'):
        run()
    else:
        threading.Thread(target=run, daemon=True, name='poll-notify').start()
    return len(jobs)


def mark_reminded(poll):
    poll.reminded_at = datetime.now()          # venue wall-clock time, like the rest of ShowWise
    db.session.commit()

