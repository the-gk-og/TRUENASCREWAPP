"""
routes/polls.py
===============
Crew availability polls: "Who can do these dates?"

* A manager (admin) creates a poll with one or more slots (dates, times, or an event's times)
  and picks who is asked: everyone, chosen people, or people signed off on chosen skills.
* People asked answer Yes / Maybe / No per slot, with an optional note, from the dashboard
  or /polls/<id> (built for phones).
* The manager sees a people-by-slot grid with totals, can remind people who haven't answered,
  close / reopen the poll, and add a slot's Yes people to an event in one step. That last
  part reuses routes.events.bulk_add_people, so the skill sign-off and clash checks apply.
"""
import json
from datetime import datetime

from flask import Blueprint, abort, jsonify, render_template, request, url_for
from flask_login import current_user, login_required

from decorators import crew_required
from extensions import db
from models import (AvailabilityPoll, AvailabilityPollRecipient, AvailabilityPollResponse,
                    AvailabilityPollSlot, Event, Shift)
from routes.events import (ApiError, body, bulk_add_people, clean_text, event_end, is_manager,
                           manager_required, parse_dt)
from services import availability_polls as ap

polls_bp = Blueprint('polls', __name__)

MAX_SLOTS = 60


def _poll(poll_id) -> AvailabilityPoll:
    poll = db.session.get(AvailabilityPoll, poll_id)
    if not poll:
        raise ApiError('Poll not found', 404)
    return poll


def _answer_url(poll) -> str:
    return url_for('polls.poll_page', poll_id=poll.id, _external=True)


def _event_options():
    """Upcoming events (and the last month) for the event pickers, with their labelled times."""
    from datetime import timedelta
    since = datetime.now() - timedelta(days=31)
    events = Event.query.filter(Event.event_date >= since).order_by(Event.event_date).limit(200).all()
    out = []
    for e in events:
        times = [{'label': t.label, 'start': t.start_time.isoformat(timespec='minutes'),
                  'end': t.end_time.isoformat(timespec='minutes')} for t in getattr(e, 'times', [])]
        out.append({'id': e.id, 'title': e.title, 'all_day': bool(e.all_day),
                    'start': e.event_date.isoformat(timespec='minutes'),
                    'end': event_end(e).isoformat(timespec='minutes'), 'times': times,
                    'shifts': [{'id': s.id, 'title': s.title, 'role': s.role or '',
                                'start': s.shift_date.isoformat(timespec='minutes'),
                                'end': s.shift_end_date.isoformat(timespec='minutes'),
                                'open': bool(s.is_open and not s.assignments)}
                               for s in sorted(e.shifts, key=lambda s: s.shift_date)]})
    return out


def poll_summary(poll, user_id=None) -> dict:
    out = {'id': poll.id, 'title': poll.title, 'open': poll.is_open,
           'slots': len(poll.slots), 'asked': len(poll.recipients),
           'waiting': len(ap.waiting_on(poll)),
           'answer_by': poll.answer_by.isoformat(timespec='minutes') if poll.answer_by else None,
           'created_at': poll.created_at.isoformat(timespec='minutes') if poll.created_at else None}
    if user_id is not None:
        out['answered'] = len(ap.my_answers(poll, user_id))
    return out


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@polls_bp.route('/polls')
@login_required
@crew_required
def polls_list():
    manager = is_manager()
    mine = (AvailabilityPoll.query.join(AvailabilityPollRecipient)
            .filter(AvailabilityPollRecipient.user_id == current_user.id)
            .order_by(AvailabilityPoll.created_at.desc()).all())
    all_polls = AvailabilityPoll.query.order_by(AvailabilityPoll.created_at.desc()).all() if manager else []
    return render_template('crew/polls.html', manager=manager, mine=mine, all_polls=all_polls,
                           ap=ap, summary=poll_summary)


@polls_bp.route('/polls/new')
@login_required
@crew_required
def new_poll():
    if not is_manager():
        abort(403)
    from models_training import Skill
    people = sorted(ap.crew_users(), key=lambda u: u.shown_name.lower())
    skills = Skill.query.filter(Skill.is_active.is_(True)).order_by(Skill.name).all()
    return render_template('crew/poll_new.html',
                           people=[{'id': u.id, 'name': u.shown_name} for u in people],
                           skills=[{'id': s.id, 'name': s.name} for s in skills],
                           events=_event_options(),
                           preset_event=request.args.get('event_id', type=int))


@polls_bp.route('/polls/<int:poll_id>')
@login_required
@crew_required
def poll_page(poll_id):
    poll = db.session.get(AvailabilityPoll, poll_id)
    if not poll:
        abort(404)
    manager = is_manager()
    asked = ap.is_recipient(poll, current_user.id)
    if not manager and not asked:
        abort(403)
    view = request.args.get('view') or ('results' if manager else 'answer')
    if view == 'answer' and not asked:
        view = 'results'
    if view == 'results' and not manager:
        view = 'answer'
    ctx = dict(poll=poll, ap=ap, manager=manager, asked=asked, view=view,
               mine=ap.my_answers(poll, current_user.id))
    if view == 'results':
        ctx.update(grid=ap.grid(poll), waiting=ap.waiting_on(poll), events=_event_options())
    return render_template('crew/poll.html', **ctx)


# ---------------------------------------------------------------------------
# API: create / answer / manage
# ---------------------------------------------------------------------------

def _read_slots(raw) -> list:
    if not isinstance(raw, list) or not raw:
        raise ApiError('Add at least one date')
    if len(raw) > MAX_SLOTS:
        raise ApiError(f'A poll can have at most {MAX_SLOTS} dates')
    slots = []
    for i, s in enumerate(raw):
        if not isinstance(s, dict):
            raise ApiError('Invalid date')
        all_day = bool(s.get('all_day'))
        start = parse_dt(s.get('start'), f'Date {i + 1}')
        end = parse_dt(s['end'], f'Date {i + 1} end') if s.get('end') else None
        if all_day:
            start = start.replace(hour=0, minute=0, second=0, microsecond=0)
            end = end.replace(hour=0, minute=0, second=0, microsecond=0) if end else None
            if end and end < start:
                raise ApiError(f'Date {i + 1}: the last day is before the first')
            if end == start:
                end = None
        elif end and end <= start:
            raise ApiError(f'Date {i + 1}: the end must be after the start')
        event_id = s.get('event_id')
        if event_id and not db.session.get(Event, event_id):
            raise ApiError(f'Date {i + 1}: event not found')
        slots.append(AvailabilityPollSlot(label=clean_text(s.get('label'), 'Label', 150) or None,
                                          start=start, end=end, all_day=all_day,
                                          event_id=event_id or None, position=i))
    return slots


@polls_bp.route('/api/polls', methods=['POST'])
@login_required
@crew_required
@manager_required
def create_poll():
    data = body()
    title = clean_text(data.get('title'), 'Question', 200, required=True)
    message = clean_text(data.get('message'), 'Message', 2000)
    audience = data.get('audience') or 'all'
    if audience not in ap.AUDIENCES:
        raise ApiError('Choose who to ask')
    try:
        ids = [int(i) for i in (data.get('audience_ids') or [])]
    except (TypeError, ValueError):
        raise ApiError('Invalid people or skills')
    if audience != 'all' and not ids:
        raise ApiError('Choose at least one person' if audience == 'people' else 'Choose at least one skill')
    event_id = data.get('event_id') or None
    if event_id and not db.session.get(Event, event_id):
        raise ApiError('Event not found')
    answer_by = parse_dt(data['answer_by'], 'Answer by') if data.get('answer_by') else None
    slots = _read_slots(data.get('slots'))
    users = ap.resolve_audience(audience, ids)
    if not users:
        raise ApiError('Nobody matches who you chose to ask')

    poll = AvailabilityPoll(title=title, message=message or None, event_id=event_id,
                            audience=audience, audience_ids=json.dumps(ids), answer_by=answer_by,
                            created_by=current_user.username)
    poll.slots = slots
    poll.recipients = [AvailabilityPollRecipient(user_id=u.id) for u in users]
    db.session.add(poll)
    db.session.commit()
    others = [u for u in users if u.id != current_user.id]
    sent = ap.notify(poll, others, _answer_url(poll)) if data.get('notify', True) else 0
    return jsonify({'success': True, 'id': poll.id, 'asked': len(users), 'notified': sent,
                    'url': url_for('polls.poll_page', poll_id=poll.id)})


@polls_bp.route('/api/polls/<int:poll_id>')
@login_required
@crew_required
def poll_json(poll_id):
    poll = _poll(poll_id)
    manager = is_manager()
    if not manager and not ap.is_recipient(poll, current_user.id):
        raise ApiError('You were not asked in this poll', 403)
    mine = ap.my_answers(poll, current_user.id)
    out = {**poll_summary(poll, current_user.id), 'message': poll.message or '',
           'slots_detail': [{'id': s.id, 'title': ap.slot_title(s), 'when': ap.slot_when(s),
                             'mine': ({'answer': mine[s.id].answer, 'note': mine[s.id].note or ''}
                                      if s.id in mine else None)} for s in poll.slots]}
    if manager:
        out['grid'] = ap.grid_json(poll)
    return jsonify(out)


@polls_bp.route('/api/polls/<int:poll_id>/answer', methods=['POST'])
@login_required
@crew_required
def answer_poll(poll_id):
    """Body: {answers: [{slot_id, answer: yes|maybe|no|'' (clear), note?}]} — only the slots sent change."""
    poll = _poll(poll_id)
    if not ap.is_recipient(poll, current_user.id):
        raise ApiError('You were not asked in this poll', 403)
    if not poll.is_open:
        raise ApiError('This poll is closed', 409)
    items = body().get('answers')
    if not isinstance(items, list) or not items:
        raise ApiError('Nothing to save')
    slots = {s.id: s for s in poll.slots}
    mine = ap.my_answers(poll, current_user.id)
    for it in items:
        if not isinstance(it, dict):
            raise ApiError('Invalid answer')
        try:
            sid = int(it.get('slot_id'))
        except (TypeError, ValueError):
            raise ApiError('Invalid date')
        if sid not in slots:
            raise ApiError('That date is not in this poll')
        answer = str(it.get('answer') or '').lower()
        note = clean_text(it.get('note'), 'Note', 300)
        row = mine.get(sid)
        if not answer:
            if row:
                db.session.delete(row)
            continue
        if answer not in ap.ANSWERS:
            raise ApiError('Answer Yes, Maybe or No')
        if row is None:
            row = AvailabilityPollResponse(slot_id=sid, user_id=current_user.id, answer=answer)
            db.session.add(row)
            mine[sid] = row
        row.answer = answer
        if 'note' in it:
            row.note = note or None
        row.updated_at = datetime.utcnow()
    db.session.commit()
    done = len(ap.my_answers(poll, current_user.id))
    return jsonify({'success': True, 'answered': done, 'slots': len(poll.slots)})


@polls_bp.route('/api/polls/<int:poll_id>/close', methods=['POST'])
@login_required
@crew_required
@manager_required
def close_poll(poll_id):
    poll = _poll(poll_id)
    if poll.is_open:
        poll.closed_at, poll.closed_by = datetime.now(), current_user.username
        db.session.commit()
    return jsonify({'success': True, 'open': False})


@polls_bp.route('/api/polls/<int:poll_id>/reopen', methods=['POST'])
@login_required
@crew_required
@manager_required
def reopen_poll(poll_id):
    poll = _poll(poll_id)
    poll.closed_at = poll.closed_by = None
    db.session.commit()
    return jsonify({'success': True, 'open': True})


@polls_bp.route('/api/polls/<int:poll_id>/remind', methods=['POST'])
@login_required
@crew_required
@manager_required
def remind_poll(poll_id):
    """Nudge everyone asked who hasn't answered every date."""
    poll = _poll(poll_id)
    if not poll.is_open:
        raise ApiError('This poll is closed', 409)
    people = [u for u in ap.waiting_on(poll) if u.id != current_user.id]
    if not people:
        return jsonify({'success': True, 'reminded': 0, 'names': []})
    ap.notify(poll, people, _answer_url(poll), reminder=True)
    ap.mark_reminded(poll)
    return jsonify({'success': True, 'reminded': len(people), 'names': [u.shown_name for u in people]})


@polls_bp.route('/api/polls/<int:poll_id>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_poll(poll_id):
    db.session.delete(_poll(poll_id))
    db.session.commit()
    return jsonify({'success': True})


@polls_bp.route('/api/polls/<int:poll_id>/slots/<int:slot_id>/assign', methods=['POST'])
@login_required
@crew_required
@manager_required
def assign_slot(poll_id, slot_id):
    """Add a slot's Yes people (optionally Maybe too, or just ``user_ids``) to an event.

    Body: {event_id, shift_id?, role?, start?, end?, status?, notes?, include_maybe?, user_ids?,
           force?, skill_override_reason?}
    With ``shift_id`` each person gets a shift like that one (its times, role and required
    skills). Otherwise the slot's times are used (the event's times for an all-day slot)
    unless ``start``/``end`` are given. Clashes and missing sign-offs are skipped and
    reported back, exactly as with "Bulk add shifts" on the event page.
    """
    poll = _poll(poll_id)
    slot = db.session.get(AvailabilityPollSlot, slot_id)
    if not slot or slot.poll_id != poll.id:
        raise ApiError('That date is not in this poll', 404)
    data = body()
    event = db.session.get(Event, data.get('event_id') or slot.event_id or poll.event_id or 0)
    if not event:
        raise ApiError('Choose an event to add them to')

    yes = ap.yes_user_ids(slot, include_maybe=bool(data.get('include_maybe')))
    if data.get('user_ids'):
        try:
            picked = {int(i) for i in data['user_ids']}
        except (TypeError, ValueError):
            raise ApiError('Invalid people selected')
        ids = [i for i in yes if i in picked]
    else:
        ids = yes
    if not ids:
        raise ApiError('Nobody has said Yes to this date yet')

    params = {k: data[k] for k in ('role', 'status', 'notes', 'force', 'skill_override_reason',
                                   'required_skill_ids') if k in data}
    if data.get('shift_id'):
        shift = db.session.get(Shift, data['shift_id'])
        if not shift or shift.event_id != event.id:
            raise ApiError('That shift is not on this event')
        params.update(start=shift.shift_date.isoformat(), end=shift.shift_end_date.isoformat())
        params.setdefault('role', shift.role or shift.title)
        params.setdefault('required_skill_ids',
                          [r.skill_id for r in getattr(shift, 'skill_requirements', []) or []])
    elif data.get('start'):
        params.update(start=data['start'], end=data.get('end'))
    elif not slot.all_day and slot.end:
        params.update(start=slot.start.isoformat(), end=slot.end.isoformat())
    # Pressing it again must not report everyone as "has a clash" with the shift they were just
    # given: people already on this event at these times are listed as already added.
    from routes.events import _shift_window
    from models import User
    start, end = _shift_window(params, event)
    already = set() if params.get('force') else ap.on_event_ids(event, start, end)
    names = {u.id: u.shown_name for u in User.query.filter(User.id.in_(list(already) or [0]))}
    skipped = [{'user_id': i, 'name': names.get(i, '?'), 'clash': False, 'already': True,
                'reason': 'Already added to this event'} for i in ids if i in already]
    ids = [i for i in ids if i not in already]
    result = bulk_add_people(event, ids, params) if ids else {'added': 0, 'skipped': []}
    result['skipped'] = skipped + result['skipped']
    return jsonify({'success': True, 'event_id': event.id, **result})


# ---------------------------------------------------------------------------
# Dashboard / nav helpers
# ---------------------------------------------------------------------------

@polls_bp.app_context_processor
def _poll_helpers():
    def polls_to_answer():
        if not current_user.is_authenticated:
            return []
        try:
            return ap.polls_to_answer(current_user.id)
        except Exception:                      # never break a page over polls
            db.session.rollback()
            return []
    return {'polls_to_answer': polls_to_answer, 'poll_ap': ap}
