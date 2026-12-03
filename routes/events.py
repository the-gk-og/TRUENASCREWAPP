"""
routes/events.py
================
The events system.

* Events        - create / edit / delete / duplicate, recurring series, Markdown
* Team & shifts - a shift is made *through the event*: add a person, give them
                  start/end times.  One person can have several shifts per event.
* Schedule      - timed running order for the event (Markdown descriptions)
* Notes         - Markdown notes
* Running order - acts / segments, each with its songs, planned and actual times
* PDF export

Permissions
-----------
* Any crew member can create events, add notes, join an event and respond to
  their own shifts.
* The creator of an event (and admins) can edit it.
* Admins manage the team, shifts, schedule and running order, and delete events.
"""

import calendar as _cal
import re
from datetime import datetime, timedelta
from functools import wraps

from flask import Blueprint, render_template, request, jsonify, send_file, has_request_context
from flask_login import login_required, current_user
from sqlalchemy import or_

from extensions import db
from models import (
    Event, CrewAssignment, EventSchedule, EventNote, EventTime, CrewRunItem, CastRunItem,
    Shift, ShiftAssignment, User, HiredEquipment, EventTemplate,
)
from decorators import crew_required
from services.markdown_service import render_markdown
from services.availability_service import find_conflicts
from services.email_service import send_shift_assignment_emails_async
from services.user_names import name_for
from services.event_times import (times_json, times_for, booked_people, move_parts, moved_clashes,
                                  notify_moved_shifts)
from services.report_service import run_start_for
from services import running_order
from services.event_templates import copy_event_parts, apply as apply_template, load as load_template
from services.notification_service import (
    send_discord_event_announcement, schedule_event_notifications,
)

events_bp = Blueprint('events', __name__)

RECURRENCE_PATTERNS = ('daily', 'weekly', 'biweekly', 'monthly', 'yearly')
MAX_INSTANCES = 400
DEFAULT_DURATION = timedelta(hours=3)
_TZ_SUFFIX = re.compile(r'(?<=\d)([+-]\d{2}:?\d{2})$')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.message, self.status, self.extra = message, status, extra


@events_bp.app_errorhandler(ApiError)
def _handle_api_error(err):
    return jsonify({'error': err.message, **err.extra}), err.status


from services.training_service import (skill_gate, record_override, parse_skill_ids,  # noqa: E402
                                       set_shift_requirements, required_skills, missing_skills)


def is_manager(user=None) -> bool:
    user = user or current_user
    return bool(user.is_authenticated and user.is_admin)


def manager_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not is_manager():
            raise ApiError('Admin access required', 403)
        return f(*args, **kwargs)
    return wrapper


def body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError('Expected a JSON body')
    return data


def parse_dt(value, field='date') -> datetime:
    """
    Parse a wall-clock datetime: 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM[:SS]'.
    Any timezone suffix is ignored on purpose - every time in ShowWise is the
    venue's local wall-clock time.
    """
    if not value or not isinstance(value, str):
        raise ApiError(f'{field} is required')
    v = value.strip().replace('Z', '')
    if 'T' in v:
        v = _TZ_SUFFIX.sub('', v)
    try:
        return datetime.fromisoformat(v).replace(tzinfo=None)
    except ValueError:
        raise ApiError(f'Invalid {field}: {value!r}')


def clean_text(value, field, max_len, required=False) -> str:
    value = '' if value is None else str(value).strip()
    if required and not value:
        raise ApiError(f'{field} is required')
    if len(value) > max_len:
        raise ApiError(f'{field} is too long (max {max_len} characters)')
    return value


def event_end(e: Event) -> datetime:
    return e.event_end_date or (e.event_date + DEFAULT_DURATION)


def _t(dt: datetime) -> str:
    return dt.strftime('%I:%M %p').lstrip('0')


def _d(dt: datetime) -> str:
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"


def now_str() -> str:
    return datetime.now().strftime('%Y-%m-%d')


def fmt_range(start: datetime, end: datetime | None, all_day: bool = False) -> str:
    if all_day:
        if end and end.date() != start.date():
            return f'{_d(start)} → {_d(end)} (all day)'
        return f'{_d(start)} (all day)'
    if not end:
        return f'{_d(start)}, {_t(start)}'
    if end.date() == start.date():
        return f'{_d(start)}, {_t(start)} – {_t(end)}'
    return f'{_d(start)}, {_t(start)} → {_d(end)}, {_t(end)}'


def series_root_id(e: Event) -> int:
    return e.recurring_event_id or e.id


def is_series(e: Event) -> bool:
    return bool(e.recurrence_pattern or e.recurring_event_id)


def series_members(e: Event, scope: str) -> list[Event]:
    if scope == 'this' or not is_series(e):
        return [e]
    root = series_root_id(e)
    members = Event.query.filter(
        or_(Event.id == root, Event.recurring_event_id == root)
    ).order_by(Event.event_date).all()
    if scope == 'future':
        members = [m for m in members if m.event_date >= e.event_date]
    return members


def can_edit_event(e: Event) -> bool:
    return is_manager() or bool(e.created_by and e.created_by == current_user.username)


def serialize_event(e: Event) -> dict:
    return {
        'id': e.id,
        'title': e.title,
        'description': e.description or '',
        'location': e.location or '',
        'all_day': bool(e.all_day),
        'event_date': e.event_date.isoformat(timespec='minutes'),
        'event_end_date': event_end(e).isoformat(timespec='minutes'),
        'is_recurring': is_series(e),
        'times': times_json(e),
        'created_by': e.created_by, 'created_by_name': name_for(e.created_by),
    }


def _read_times(data: dict):
    """Validate the labeled times sent with the event form.  None = not sent (leave as is)."""
    if 'times' not in data:
        return None
    raw = data.get('times') or []
    if not isinstance(raw, list) or len(raw) > 30:
        raise ApiError('Too many times (max 30)')
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise ApiError('Invalid time entry')
        start = parse_dt(item.get('start'), 'Time start')
        end = parse_dt(item.get('end'), 'Time end')
        if end <= start:
            raise ApiError('Each time must end after it starts')
        out.append((clean_text(item.get('label'), 'Time label', 100, required=True), start, end))
    return out


def _apply_times(event: Event, times, shift: timedelta = timedelta(0)):
    """Replace an event's labeled times (shifted by ``shift`` for other events in a series)."""
    for t in list(event.times):
        db.session.delete(t)
    db.session.flush()
    db.session.refresh(event)
    for label, start, end in times:
        event.times.append(EventTime(label=label, start_time=start + shift, end_time=end + shift))
    db.session.flush()


# ---- recurrence ----------------------------------------------------------

def _add_months(dt: datetime, months: int) -> datetime:
    m = dt.month - 1 + months
    y, m = dt.year + m // 12, m % 12 + 1
    return dt.replace(year=y, month=m, day=min(dt.day, _cal.monthrange(y, m)[1]))


def occurrence(start: datetime, pattern: str, interval: int, n: int) -> datetime:
    """The n-th occurrence (n=0 is the start), computed from the start so
    month-end clamping never drifts (31 Jan -> 28 Feb -> 31 Mar)."""
    if pattern == 'daily':
        return start + timedelta(days=interval * n)
    if pattern == 'weekly':
        return start + timedelta(weeks=interval * n)
    if pattern == 'biweekly':
        return start + timedelta(weeks=2 * interval * n)
    if pattern == 'monthly':
        return _add_months(start, interval * n)
    if pattern == 'yearly':
        return _add_months(start, 12 * interval * n)
    raise ApiError(f'Unknown recurrence pattern: {pattern}')


_SKIP_DATE_FORMATS = ('%Y-%m-%d', '%d/%m/%Y', '%d/%m/%y', '%d-%m-%Y', '%d.%m.%Y', '%d %b %Y', '%d %B %Y')


def _skip_date(text: str):
    text = text.strip().rstrip(',')
    for fmt in _SKIP_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ApiError(f'Couldn\'t read "{text}" as a date to skip (use day/month/year, e.g. 12/04/2027)')


def parse_skip_ranges(raw) -> list:
    """Dates a repeating event skips, e.g. school holidays: one per line, each a date or a range
    ("12/04/2027 - 26/04/2027" or "12/04/2027 to 26/04/2027").  A list of [from, to] pairs is
    accepted too.  Returns [(date, date)]."""
    if not raw:
        return []
    lines = raw if isinstance(raw, list) else re.split(r'[\n;]+', str(raw))
    out = []
    for item in lines[:60]:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            a, b = _skip_date(str(item[0])), _skip_date(str(item[1]))
        else:
            item = str(item).strip()
            if not item:
                continue
            parts = re.split(r'\s+(?:-|–|—|to|until)\s+', item, maxsplit=1)
            a = _skip_date(parts[0])
            b = _skip_date(parts[1]) if len(parts) > 1 else a
        if b < a:
            a, b = b, a
        out.append((a, b))
    return out


def build_series(parent: Event, skip=()) -> int:
    """Create the follow-on instances for a recurring parent event, leaving out any that start
    in a ``skip`` range (a repeat count counts the events made, not the ones skipped)."""
    pattern = parent.recurrence_pattern
    if not pattern:
        return 0
    interval = max(1, parent.recurrence_interval or 1)
    end_limit = parent.recurrence_end_date
    count = parent.recurrence_count
    if not end_limit and not count:
        end_limit = parent.event_date + timedelta(days=365)
    duration = event_end(parent) - parent.event_date

    created, n = 0, 1
    while n < MAX_INSTANCES * 2:
        if (count and created + 1 >= count) or created + 1 >= MAX_INSTANCES:
            break
        start = occurrence(parent.event_date, pattern, interval, n)
        if end_limit and start.date() > end_limit.date():
            break
        if any(a <= start.date() <= b for a, b in skip):
            n += 1
            continue
        inst = Event(
            title=parent.title, description=parent.description,
            event_date=start, event_end_date=start + duration,
            all_day=parent.all_day, location=parent.location,
            created_by=parent.created_by, cast_description=parent.cast_description,
            is_recurring_instance=True, recurring_event_id=parent.id,
        )
        for t in times_for(parent):
            inst.times.append(EventTime(label=t.label, start_time=t.start_time + (start - parent.event_date),
                                        end_time=t.end_time + (start - parent.event_date)))
        db.session.add(inst)
        created += 1
        n += 1
    return created


def _read_event_fields(data: dict, existing: Event | None = None) -> dict:
    """Validate the fields shared by create and edit."""
    all_day = bool(data.get('all_day', existing.all_day if existing else False))
    out = {
        'title': clean_text(data.get('title', existing.title if existing else ''),
                            'Title', 200, required=True),
        'description': str(data.get('description', existing.description if existing else '') or '').strip(),
        'location': clean_text(data.get('location', existing.location if existing else ''),
                               'Location', 200),
        'all_day': all_day,
    }
    start_raw = data.get('event_date') or (existing.event_date.isoformat() if existing else None)
    start = parse_dt(start_raw, 'Start')
    end_raw = data.get('event_end_date')
    if end_raw:
        end = parse_dt(end_raw, 'End')
    elif existing and 'event_date' not in data:
        end = event_end(existing)
    elif all_day:
        end = start
    else:
        end = start + DEFAULT_DURATION
    if all_day:
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = end.replace(hour=23, minute=59, second=0, microsecond=0)
    if end <= start:
        raise ApiError('End must be after the start')
    out['event_date'], out['event_end_date'] = start, end
    return out


def _notify_new_event(event: Event):
    for fn in (send_discord_event_announcement, schedule_event_notifications):
        try:
            fn(event)
        except Exception as exc:            # never fail a save because Discord is down
            print(f'⚠️  Event notification failed ({fn.__name__}): {exc}')


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@events_bp.route('/events')
@login_required
@crew_required
def events_list():
    now = datetime.now()
    ended = Event.query.filter(
        or_(Event.event_end_date < now,
            (Event.event_end_date.is_(None)) & (Event.event_date < now - DEFAULT_DURATION)),
        ~Event.id.in_(db.session.query(EventTime.event_id).filter(EventTime.end_time >= now)))
    upcoming = Event.query.filter(~Event.id.in_(ended.with_entities(Event.id))) \
        .order_by(Event.event_date).all()
    past = ended.order_by(Event.event_date.desc()).limit(50).all()
    mine = {a.event_id for a in CrewAssignment.query.filter_by(crew_member=current_user.username).all()}
    # A repeating series shows its next date only, with the rest folded under it, so a term of
    # weekly rehearsals doesn't bury the shows.
    series_left = {}
    for e in upcoming:
        if is_series(e):
            series_left[series_root_id(e)] = series_left.get(series_root_id(e), 0) + 1
    return render_template('/crew/events_list.html', upcoming=upcoming, past=past,
                           mine=mine, now=now, can_manage=is_manager(),
                           event_end=event_end, fmt_range=fmt_range,
                           series_left=series_left, series_root=lambda e: series_root_id(e) if is_series(e) else None)


def _gear_warnings(event):
    """Double-booked gear for this event (nothing once it has finished)."""
    from routes.picklist import _event_is_archived
    from services.gear_bookings import event_gear_warnings
    return None if _event_is_archived(event) else event_gear_warnings(event)


def adjacent_events(event):
    """The events just before and after this one by start time (ties broken by id).

    Every crew member can open every event, so no filtering beyond that.
    """
    if event.event_date is None:
        return None, None
    d, i = event.event_date, event.id
    prev = (Event.query.filter(or_(Event.event_date < d, (Event.event_date == d) & (Event.id < i)))
            .order_by(Event.event_date.desc(), Event.id.desc()).first())
    nxt = (Event.query.filter(or_(Event.event_date > d, (Event.event_date == d) & (Event.id > i)))
           .order_by(Event.event_date, Event.id).first())
    return prev, nxt


@events_bp.route('/events/<int:id>', methods=['GET'])
@login_required
@crew_required
def event_detail(id):
    event = Event.query.get_or_404(id)

    # Team: one row per person, each with their shifts for this event.
    shift_rows = (db.session.query(ShiftAssignment, Shift)
                  .join(Shift, ShiftAssignment.shift_id == Shift.id)
                  .filter(Shift.event_id == id)
                  .order_by(Shift.shift_date).all())
    people: dict[int, dict] = {}

    def person(user: User):
        return people.setdefault(user.id, {'user': user, 'crew': None, 'shifts': []})

    for ca in event.crew_assignments:
        user = User.query.filter_by(username=ca.crew_member).first()
        if user:
            person(user)['crew'] = ca
    for assignment, shift in shift_rows:
        if assignment.user:
            person(assignment.user)['shifts'].append({'a': assignment, 's': shift})
    team = sorted(people.values(), key=lambda p: p['user'].shown_name.lower())

    schedules = EventSchedule.query.filter_by(event_id=id).order_by(EventSchedule.scheduled_time).all()
    notes = EventNote.query.filter_by(event_id=id).order_by(EventNote.created_at.desc()).all()
    run_order = running_order.plan(event)
    mine = next((p for p in team if p['user'].id == current_user.id), None)
    manager = is_manager()
    assignable = []
    if manager:
        assignable = (User.query.filter(User.user_role.in_(['crew', 'staff']))
                      .filter(or_(User.is_cast.is_(False), User.is_cast.is_(None)))
                      .order_by(User.username).all())
        assignable.sort(key=lambda u: u.shown_name.lower())

    from routes.event_io import attachments_for_event     # imported here: event_io imports this module
    from routes.event_tasks import tasks_for_event, shift_label   # imported here: event_tasks imports this module
    all_assignments = [x['a'] for p in team for x in p['shifts']]
    attachments = attachments_for_event(id)
    tasks = tasks_for_event(event)
    task_shifts = {}                       # shift_id -> [done, total], for the chip on each shift
    for t in tasks:
        if t['shift_id']:
            c = task_shifts.setdefault(t['shift_id'], [0, 0])
            c[1] += 1
            c[0] += 1 if t['done'] else 0
    page_data = {
        'me': current_user.id,
        'event': {**serialize_event(event), 'series_count': len(series_members(event, 'all'))},
        'users': [{'id': u.id, 'name': u.shown_name, 'role': u.user_role,
                   'on_event': u.id in people} for u in assignable],
        'assignments': {a.id: serialize_assignment(a) for a in all_assignments},
        'times': {t.id: {'id': t.id, 'label': t.label,
                         'start': t.start_time.isoformat(timespec='minutes'),
                         'end': t.end_time.isoformat(timespec='minutes')}
                  for t in times_for(event)},
        'schedules': {s.id: {'id': s.id, 'title': s.title, 'time': s.scheduled_time.isoformat(timespec='minutes'),
                             'description': s.description or ''}
                      for s in schedules},
        'running_order': running_order.to_json(run_order),
        'notes': {n.id: {'id': n.id, 'content': n.content} for n in notes},
        'attachments': attachments,
        'can_manage': manager,
        'run_start': run_start_for(event).strftime('%H:%M'),
        'tasks': {t['id']: t for t in tasks},
        'task_users': [{'id': p['user'].id, 'name': p['user'].shown_name} for p in team],
        'task_shifts': [{'id': s.id, 'label': shift_label(s)}
                        for s in sorted({x['s'] for p in team for x in p['shifts']},
                                        key=lambda s: (s.shift_date, s.id))],
        'can_tasks': can_edit_event(event),
    }

    return render_template(
        '/crew/event_detail.html',
        event=event, now=datetime.now(), team=team,
        my_shifts=mine['shifts'] if mine else [], on_team=mine is not None,
        times=times_for(event), schedules=schedules, notes=notes, run_order=run_order, page_data=page_data,
        attachments=attachments, tasks=tasks, task_shifts=task_shifts, today=now_str(),
        can_tasks=can_edit_event(event),
        hired=HiredEquipment.query.filter_by(event_id=id).all(),
        gear=_gear_warnings(event),
        open_shifts=[s for s in sorted(event.shifts, key=lambda s: (s.shift_date, s.id))
                     if s.is_open and not s.assignments],
        assignable=assignable, can_manage=manager, can_edit=can_edit_event(event),
        series_count=len(series_members(event, 'all')),
        is_series=is_series(event), end=event_end(event), fmt_range=fmt_range,
        adjacent=adjacent_events(event),
    )


# ---------------------------------------------------------------------------
# Markdown preview (used by every editor)
# ---------------------------------------------------------------------------

@events_bp.route('/api/markdown/preview', methods=['POST'])
@login_required
def markdown_preview():
    data = request.get_json(silent=True) or {}
    return jsonify({'html': str(render_markdown(str(data.get('text', ''))[:20000]))})


# ---------------------------------------------------------------------------
# Event CRUD
# ---------------------------------------------------------------------------

@events_bp.route('/api/events/<int:id>')
@login_required
@crew_required
def event_json(id):
    """Raw event fields for the edit form (the calendar and list use this)."""
    event = Event.query.get_or_404(id)
    return jsonify({**serialize_event(event), 'can_edit': can_edit_event(event),
                    'can_delete': is_manager(), 'series_count': len(series_members(event, 'all'))})


@events_bp.route('/events/add', methods=['POST'])
@login_required
@crew_required
def add_event():
    data = body()
    fields = _read_event_fields(data)
    times = _read_times(data)
    template = None
    if data.get('template_id'):
        if not is_manager():
            raise ApiError('Only admins can start an event from a template', 403)
        tpl = db.session.get(EventTemplate, data['template_id']) if str(data['template_id']).isdigit() else None
        if not tpl:
            raise ApiError('That template no longer exists', 404)
        template = load_template(tpl)
        details = template.get('details') or {}
        fields['description'] = fields['description'] or details.get('description') or ''
        fields['location'] = fields['location'] or details.get('location') or ''
        fields['cast_description'] = details.get('cast_description') or None
        if times:                     # labeled times typed in the form win over the template's
            template.pop('times', None)
    rec = data.get('recurrence') or {}
    pattern = rec.get('pattern') or data.get('recurrence_pattern')   # legacy key
    skip = []
    if pattern:
        if not is_manager():
            raise ApiError('Only admins can create recurring events', 403)
        if pattern not in RECURRENCE_PATTERNS:
            raise ApiError('Unknown recurrence pattern')

    event = Event(created_by=current_user.username, **fields)
    if pattern:
        event.recurrence_pattern = pattern
        try:
            event.recurrence_interval = max(1, int(rec.get('interval') or data.get('recurrence_interval') or 1))
            cnt = rec.get('count') or data.get('recurrence_count')
            event.recurrence_count = int(cnt) if cnt else None
        except (TypeError, ValueError):
            raise ApiError('Repeat interval and count must be numbers')
        end_raw = rec.get('end_date') or data.get('recurrence_end_date')
        event.recurrence_end_date = parse_dt(end_raw, 'Repeat until') if end_raw else None
        if event.recurrence_count is not None and not (2 <= event.recurrence_count <= MAX_INSTANCES):
            raise ApiError(f'Repeat count must be between 2 and {MAX_INSTANCES}')
        skip = parse_skip_ranges(rec.get('skip'))

    try:
        db.session.add(event)
        db.session.flush()
        if times:
            _apply_times(event, times)
        created = build_series(event, skip) if pattern else 0
        skipped = []
        if template:
            for m in series_members(event, 'all'):
                skipped += apply_template(template, m, current_user.username).get('skipped', [])
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not save event: {exc}', 500)

    _notify_new_event(event)
    return jsonify({'success': True, 'id': event.id, 'instances': created + 1, 'skipped': skipped})


def _move_choice(data: dict, members: list, delta: timedelta) -> str:
    """How to move an event whose start changed: 'all' (its times, schedule and shifts move
    with it) or 'event' (only the event).  With people already on shifts, the page must ask
    first: without ``move`` in the body this raises a 409 the page turns into that question."""
    choice = data.get('move')
    if choice not in (None, 'all', 'event'):
        raise ApiError('Invalid move choice')
    if not delta or choice:
        return choice or 'all'
    people = len({a.user_id for m in members for a in booked_people(m)})
    if not people:
        return 'all'
    raise ApiError(f'{people} {"person is" if people == 1 else "people are"} already on shifts for this event',
                   409, move_choice=True, people=people)


def _after_move(event: Event, moved: list) -> dict:
    """Response extras after a move: who was told, and anyone who now clashes."""
    notify_moved_shifts(event, moved, actor_id=current_user.id)
    return {'moved_shifts': len(moved), 'clashes': moved_clashes(moved)}


@events_bp.route('/events/<int:id>/edit', methods=['PUT'])
@login_required
@crew_required
def edit_event(id):
    event = Event.query.get_or_404(id)
    if not can_edit_event(event):
        raise ApiError('You can only edit events you created', 403)
    data = body()
    scope = data.get('scope', 'this')
    if scope not in ('this', 'future', 'all'):
        raise ApiError('Invalid scope')

    old_start = event.event_date
    fields = _read_event_fields(data, existing=event)
    times = _read_times(data)
    d_start = fields['event_date'] - old_start
    new_duration = fields['event_end_date'] - fields['event_date']
    members = series_members(event, scope)
    choice = _move_choice(data, members, d_start)
    if times is not None and d_start and choice == 'all':
        # The form sends the labeled times back as they were: those move with the event.
        # A time the organiser changed in the same save keeps what they typed.
        old = {(t.label, t.start_time, t.end_time) for t in event.times}
        times = [(label, s + d_start, e + d_start) if (label, s, e) in old else (label, s, e)
                 for label, s, e in times]

    moved = []
    try:
        for m in members:
            m.title = fields['title']
            m.description = fields['description']
            m.location = fields['location']
            m.all_day = fields['all_day']
            if m.id == event.id:
                m.event_date, m.event_end_date = fields['event_date'], fields['event_end_date']
            else:
                m.event_date = m.event_date + d_start
                m.event_end_date = m.event_date + new_duration
            if choice == 'all':
                moved += move_parts(m, d_start, times=times is None)
        if times is not None:
            # same labeled times on every event edited, moved to that event's own date
            for m in members:
                _apply_times(m, times, shift=m.event_date - fields['event_date'])
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not save event: {exc}', 500)
    return jsonify({'success': True, 'event': serialize_event(event), **_after_move(event, moved)})


@events_bp.route('/events/<int:id>/move', methods=['PUT'])
@login_required
@crew_required
@manager_required
def move_event(id):
    """Calendar drag/resize of this event.  A drag moves its times, schedule and shifts with it
    (asking first when people are on shifts, see _move_choice); a resize only changes the end."""
    event = Event.query.get_or_404(id)
    data = body()
    all_day = bool(data.get('all_day'))
    start = parse_dt(data.get('event_date'), 'Start')
    end = parse_dt(data['event_end_date'], 'End') if data.get('event_end_date') else None
    if all_day:
        # FullCalendar's all-day end is exclusive (the next midnight).
        start = start.replace(hour=0, minute=0)
        end = (end - timedelta(days=1)) if end and end.date() > start.date() else start
        end = end.replace(hour=23, minute=59)
    elif end is None:
        end = start + (event_end(event) - event.event_date)
    if end <= start:
        raise ApiError('End must be after the start')
    delta = start - event.event_date
    choice = _move_choice(data, [event], delta)
    event.event_date, event.event_end_date, event.all_day = start, end, all_day
    moved = move_parts(event, delta) if choice == 'all' else []
    db.session.commit()
    return jsonify({'success': True, **_after_move(event, moved)})


@events_bp.route('/events/<int:id>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_event(id):
    event = Event.query.get_or_404(id)
    scope = request.args.get('scope', 'this')
    if scope not in ('this', 'future', 'all'):
        raise ApiError('Invalid scope')
    from models import gear_out_message
    members = series_members(event, scope)
    gear_out = next((msg for msg in map(gear_out_message, members) if msg), None)
    if gear_out:                     # gear history is kept, but gear that is out must come back first
        return jsonify({'error': gear_out, 'conflict': 'gear_out'}), 409
    try:
        for m in members:
            db.session.delete(m)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not delete: {exc}', 500)
    return jsonify({'success': True, 'deleted': len(members)})


@events_bp.route('/events/<int:id>/duplicate', methods=['POST'])
@login_required
@crew_required
@manager_required
def duplicate_event(id):
    """Copy an event: its times, schedule, running order and crew roles (as open shifts, so
    nobody is booked onto the copy)."""
    src = Event.query.get_or_404(id)
    data = request.get_json(silent=True) or {}
    new_start = parse_dt(data['event_date'], 'New date') if data.get('event_date') \
        else src.event_date + timedelta(days=7)
    delta = new_start - src.event_date
    copy = Event(
        title=src.title, description=src.description, location=src.location,
        all_day=src.all_day, event_date=new_start, event_end_date=event_end(src) + delta,
        created_by=current_user.username, cast_description=src.cast_description,
    )
    db.session.add(copy)
    db.session.flush()
    copy_event_parts(src, copy, ('schedule', 'running_order', 'shifts'), current_user.username)
    db.session.commit()
    return jsonify({'success': True, 'id': copy.id})


# ---------------------------------------------------------------------------
# Team & shifts
# ---------------------------------------------------------------------------

def _shift_window(data: dict, event: Event):
    start = parse_dt(data['start'], 'Shift start') if data.get('start') else event.event_date
    end = parse_dt(data['end'], 'Shift end') if data.get('end') else event_end(event)
    if end <= start:
        raise ApiError('Shift end must be after the start')
    if (end - start) > timedelta(days=7):
        raise ApiError('A shift cannot be longer than 7 days')
    return start, end


def _may_read_shift_notes(a: ShiftAssignment) -> bool:
    """Admins and the person on the shift (outside a request, e.g. a background job: yes)."""
    if not has_request_context() or current_user is None:
        return True
    return is_manager() or (current_user.is_authenticated and a.user_id == current_user.id)


def serialize_assignment(a: ShiftAssignment) -> dict:
    s = a.shift
    return {
        'assignment_id': a.id, 'shift_id': s.id, 'user_id': a.user_id,
        'username': a.user.username if a.user else '?',
        'name': a.user.shown_name if a.user else '?', 'role': s.role or '',
        'start': s.shift_date.isoformat(timespec='minutes'),
        'end': s.shift_end_date.isoformat(timespec='minutes'),
        'status': a.status,
        # Shift notes can hold welfare details: only admins and the person themselves see them
        'notes': (a.notes or '') if _may_read_shift_notes(a) else '',
    }


def _drop_shift_if_orphaned(shift: Shift):
    db.session.flush()
    db.session.refresh(shift)
    if not shift.assignments and not shift.is_open:
        db.session.delete(shift)


def _split_shared_shift(a: ShiftAssignment, start, end, role) -> Shift:
    """Legacy shifts could hold several people.  Give this person their own
    copy so editing their times never alters anyone else's."""
    old = a.shift
    clone = Shift(event_id=old.event_id, title=role or old.title, description=old.description,
                  location=old.location, positions_needed=1, is_open=False,
                  created_by=current_user.username, shift_date=start,
                  shift_end_date=end, role=role)
    db.session.add(clone)
    db.session.flush()
    a.shift_id = clone.id
    return clone


def _shift_email_job(user: User, event: Event, shift: Shift, notes: str = '') -> dict:
    """Plain-string arguments for send_shift_assignment_email (it runs after the request ends)."""
    return dict(
        user_id=user.id, recipient_email=user.email, username=user.shown_name,
        event_title=event.title, shift_title=shift.title,
        shift_date=shift.shift_date.strftime('%a %d %b %Y, %I:%M %p'),
        shift_end_time=shift.shift_end_date.strftime('%I:%M %p'),
        role=shift.role or 'Crew', location=shift.location or event.location or 'TBD',
        positions_needed=1, description=notes,
        shifts_url=request.url_root.rstrip('/') + '/crew/my-schedule',
    )


@events_bp.route('/events/<int:event_id>/team/add', methods=['POST'])
@login_required
@crew_required
@manager_required
def add_team_shift(event_id):
    """Add a person to the event with a shift (call again for more shifts)."""
    event = Event.query.get_or_404(event_id)
    data = body()
    if data.get('user_id'):
        user = db.session.get(User, data['user_id'])
    else:
        user = User.query.filter_by(username=str(data.get('username', ''))).first()
    if not user:
        raise ApiError('Choose a person to add')
    if user.is_cast and not user.is_admin:
        raise ApiError('Cast members are managed from the Cast page')

    start, end = _shift_window(data, event)
    role = clean_text(data.get('role'), 'Role', 100)
    notes = str(data.get('notes') or '').strip()
    status = data.get('status') or 'pending'
    if status not in ('pending', 'accepted', 'confirmed'):
        raise ApiError('Invalid status')

    req_ids = parse_skill_ids(data.get('required_skill_ids'))
    override = skill_gate(user, data, role=role, extra_ids=req_ids, on=start)
    conflicts = find_conflicts(user.id, start, end)
    if conflicts and not data.get('force'):
        raise ApiError(f'{user.shown_name} has a clash', 409, conflicts=conflicts)

    try:
        ca = CrewAssignment.query.filter_by(event_id=event.id, crew_member=user.username).first()
        if not ca:
            db.session.add(CrewAssignment(event_id=event.id, crew_member=user.username,
                                          role=role or 'Crew Member', assigned_via='webapp'))
        elif role:
            ca.role = role
        shift = Shift(event_id=event.id, title=role or 'Crew', role=role,
                      shift_date=start, shift_end_date=end, location=event.location,
                      positions_needed=1, is_open=False, created_by=current_user.username)
        db.session.add(shift)
        db.session.flush()
        if req_ids:
            set_shift_requirements(shift, req_ids)
        assignment = ShiftAssignment(shift_id=shift.id, user_id=user.id, status=status,
                                     assigned_by=current_user.username, notes=notes)
        db.session.add(assignment)
        db.session.flush()
        record_override(override, assignment, event.id)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not add shift: {exc}', 500)

    if user.id != current_user.id:          # no email for assigning yourself
        send_shift_assignment_emails_async([_shift_email_job(user, event, shift, notes)])
    return jsonify({'success': True, 'shift': serialize_assignment(assignment),
                    'warnings': conflicts})


@events_bp.route('/events/<int:event_id>/team/add-all', methods=['POST'])
@login_required
@crew_required
@manager_required
def add_all_crew(event_id):
    """Add every crew member (not staff) who isn't on the event yet, using the event's times."""
    event = Event.query.get_or_404(event_id)
    return jsonify({'success': True, **add_everyone(event)})


def add_everyone(event: Event) -> dict:
    """Give every crew member who isn't on ``event`` a 'Crew Member' shift for the event's times.
    Staff and admins are never added in bulk (pick them with Bulk add). Goes through
    bulk_add_people, so the same skill and clash checks apply as adding people one by one: anyone
    skipped is reported back with the reason. Also used by POST /crew/assign-all."""
    on_team = {c.crew_member for c in event.crew_assignments}
    on_team |= {a.user.username for s in event.shifts for a in s.assignments if a.user}
    users = (User.query.filter(User.user_role == 'crew')
             .filter(or_(User.is_admin.is_(False), User.is_admin.is_(None)))
             .filter(or_(User.is_cast.is_(False), User.is_cast.is_(None)))
             .order_by(User.id).all())
    ids = [u.id for u in users if u.username not in on_team]
    if not ids:
        return {'added': 0, 'skipped': []}
    return bulk_add_people(event, ids, {'role': 'Crew Member', 'start': event.event_date.isoformat(),
                                        'end': event_end(event).isoformat()})


@events_bp.route('/events/<int:event_id>/team/bulk-add', methods=['POST'])
@login_required
@crew_required
@manager_required
def bulk_add_team_shifts(event_id):
    """Give the same shift to many people at once (picked in the bulk-add window).

    People with a clash are skipped and reported back unless ``force`` is set,
    so the page can ask "add them anyway?" and call again for just those people.
    """
    event = Event.query.get_or_404(event_id)
    data = body()
    raw_ids = data.get('user_ids')
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ApiError('Choose at least one person')
    try:
        ids = list(dict.fromkeys(int(i) for i in raw_ids))
    except (TypeError, ValueError):
        raise ApiError('Invalid people selected')
    if len(ids) > 300:
        raise ApiError('Too many people selected at once')
    return jsonify({'success': True, **bulk_add_people(event, ids, data)})


@events_bp.route('/events/<int:event_id>/team/match-names', methods=['POST'])
@login_required
@crew_required
@manager_required
def match_team_names(event_id):
    """Match a pasted list of names to people, before adding them (nothing is saved here).

    The page shows who matched, who needs picking and who wasn't found; the people chosen
    then go through bulk-add, so its skill and clash checks apply."""
    from services.name_matching import match_names
    event = Event.query.get_or_404(event_id)
    text = str(body().get('text') or '')
    if not text.strip():
        raise ApiError('Paste some names first')
    if len(text) > 20000:
        raise ApiError('That list is too long')
    users = (User.query.filter(User.user_role.in_(['crew', 'staff']))
             .filter(or_(User.is_cast.is_(False), User.is_cast.is_(None))).all())
    on_event = {u.id for u in users if u.username in {c.crew_member for c in event.crew_assignments}}
    on_event |= {a.user_id for s in event.shifts for a in s.assignments}

    def person(u):
        return {'id': u.id, 'name': u.shown_name, 'username': u.username, 'on_event': u.id in on_event}

    entries = [{'input': r['input'], 'status': r['status'], 'users': [person(u) for u in r['users']]}
               for r in match_names(text, users)]
    return jsonify({'success': True, 'entries': entries})


def bulk_add_people(event: Event, ids: list, data: dict) -> dict:
    """Give each person in ``ids`` their own shift on ``event`` (times, role, status, notes,
    required skills, force and skill_override_reason come from ``data``, as in bulk-add).
    Skill and clash checks skip people and report them back. Commits, then emails/pushes the
    people added. Also used by availability polls (routes/polls.py). Returns {added, skipped}."""
    start, end = _shift_window(data, event)
    role = clean_text(data.get('role'), 'Role', 100)
    notes = str(data.get('notes') or '').strip()
    status = data.get('status') or 'pending'
    if status not in ('pending', 'accepted', 'confirmed'):
        raise ApiError('Invalid status')
    force = bool(data.get('force'))
    req_ids = parse_skill_ids(data.get('required_skill_ids'))
    needed = required_skills(role, extra_ids=req_ids)
    override_reason = str(data.get('skill_override_reason') or '').strip()[:500]

    users = {u.id: u for u in User.query.filter(User.id.in_(ids)).all()}
    added, skipped, emails = 0, [], []
    try:
        for uid in ids:
            user = users.get(uid)
            if not user or user.user_role not in ('crew', 'staff') or (user.is_cast and not user.is_admin):
                skipped.append({'user_id': uid, 'name': user.shown_name if user else '?',
                                'reason': 'Cannot be added to events', 'clash': False})
                continue
            missing = missing_skills(user, needed, start) if needed else []
            if missing and not override_reason:
                skipped.append({'user_id': user.id, 'name': user.shown_name, 'clash': False,
                                'skill': True, 'missing': missing,
                                'reason': 'Not signed off: ' + ', '.join(m['name'] for m in missing)})
                continue
            conflicts = find_conflicts(user.id, start, end)
            if conflicts and not force:
                skipped.append({'user_id': user.id, 'name': user.shown_name, 'clash': True,
                                'reason': 'Has a clash',
                                'conflicts': [c.get('title') if isinstance(c, dict) else str(c)
                                              for c in conflicts]})
                continue
            ca = CrewAssignment.query.filter_by(event_id=event.id, crew_member=user.username).first()
            if not ca:
                db.session.add(CrewAssignment(event_id=event.id, crew_member=user.username,
                                              role=role or 'Crew Member', assigned_via='webapp'))
            elif role:
                ca.role = role
            shift = Shift(event_id=event.id, title=role or 'Crew', role=role,
                          shift_date=start, shift_end_date=end, location=event.location,
                          positions_needed=1, is_open=False, created_by=current_user.username)
            db.session.add(shift)
            db.session.flush()
            if req_ids:
                set_shift_requirements(shift, req_ids)
            new_a = ShiftAssignment(shift_id=shift.id, user_id=user.id, status=status,
                                    assigned_by=current_user.username, notes=notes)
            db.session.add(new_a)
            if missing:
                db.session.flush()
                record_override({'user_id': user.id, 'reason': override_reason,
                                 'skill_names': ', '.join(m['name'] for m in missing)}, new_a, event.id)
            added += 1
            if user.id != current_user.id:
                emails.append(_shift_email_job(user, event, shift, notes))
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not add shifts: {exc}', 500)

    send_shift_assignment_emails_async(emails)
    return {'added': added, 'skipped': skipped}


@events_bp.route('/events/shift-assignments/<int:aid>', methods=['PUT'])
@login_required
@crew_required
@manager_required
def edit_team_shift(aid):
    a = ShiftAssignment.query.get_or_404(aid)
    shift, event = a.shift, a.shift.event
    data = body()
    start, end = _shift_window(
        {'start': data.get('start') or shift.shift_date.isoformat(),
         'end': data.get('end') or shift.shift_end_date.isoformat()}, event)
    role = clean_text(data.get('role', shift.role), 'Role', 100)
    status = data.get('status', a.status)
    if status not in ('pending', 'accepted', 'confirmed', 'rejected'):
        raise ApiError('Invalid status')

    override = None
    if status != 'rejected' and (role or '').lower() != (shift.role or '').lower():
        override = skill_gate(a.user, data, role=role, shift=None, on=start)
    conflicts = [] if status == 'rejected' else \
        find_conflicts(a.user_id, start, end, exclude_assignment_id=a.id)
    if conflicts and not data.get('force'):
        raise ApiError(f'{a.user.shown_name} has a clash', 409, conflicts=conflicts)

    try:
        if len(shift.assignments) > 1:
            shift = _split_shared_shift(a, start, end, role)
        else:
            shift.shift_date, shift.shift_end_date, shift.role = start, end, role
            shift.title = role or shift.title or 'Crew'
        if status != a.status:
            a.status = status
            a.responded_at = datetime.utcnow()
            if status != 'rejected':
                a.decline_reason = None
        if 'notes' in data:
            a.notes = str(data.get('notes') or '').strip()
        ca = CrewAssignment.query.filter_by(event_id=event.id, crew_member=a.user.username).first()
        if ca and role:
            ca.role = role
        record_override(override, a, event.id)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not save shift: {exc}', 500)
    return jsonify({'success': True, 'shift': serialize_assignment(a), 'warnings': conflicts})


@events_bp.route('/events/shift-assignments/<int:aid>/move', methods=['PUT'])
@login_required
@crew_required
@manager_required
def move_team_shift(aid):
    """Calendar drag/resize of a shift."""
    a = ShiftAssignment.query.get_or_404(aid)
    data = body()
    start = parse_dt(data.get('start'), 'Start')
    end = parse_dt(data.get('end'), 'End')
    if end <= start:
        raise ApiError('End must be after the start')
    conflicts = find_conflicts(a.user_id, start, end, exclude_assignment_id=a.id)
    if conflicts and not data.get('force'):
        raise ApiError(f'{a.user.shown_name} has a clash', 409, conflicts=conflicts)
    if len(a.shift.assignments) > 1:
        _split_shared_shift(a, start, end, a.shift.role)
    else:
        a.shift.shift_date, a.shift.shift_end_date = start, end
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/shift-assignments/<int:aid>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_team_shift(aid):
    a = ShiftAssignment.query.get_or_404(aid)
    shift = a.shift
    try:
        db.session.delete(a)
        _drop_shift_if_orphaned(shift)
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not delete shift: {exc}', 500)
    return jsonify({'success': True})


@events_bp.route('/events/<int:event_id>/team/<int:user_id>', methods=['DELETE'])
@login_required
@crew_required
def remove_team_member(event_id, user_id):
    """Remove a person and all their shifts from the event.  Admins can remove
    anyone; crew can remove themselves."""
    if not is_manager() and user_id != current_user.id:
        raise ApiError('Permission denied', 403)
    event = Event.query.get_or_404(event_id)
    user = User.query.get_or_404(user_id)
    try:
        rows = (ShiftAssignment.query.join(Shift)
                .filter(Shift.event_id == event.id, ShiftAssignment.user_id == user.id).all())
        for a in rows:
            shift = a.shift
            db.session.delete(a)
            _drop_shift_if_orphaned(shift)
        CrewAssignment.query.filter_by(event_id=event.id, crew_member=user.username).delete()
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        raise ApiError(f'Could not remove: {exc}', 500)
    return jsonify({'success': True})


@events_bp.route('/events/<int:event_id>/join', methods=['POST'])
@login_required
@crew_required
def join_event(event_id):
    event = Event.query.get_or_404(event_id)
    if CrewAssignment.query.filter_by(event_id=event.id, crew_member=current_user.username).first():
        raise ApiError('You are already on this event')
    db.session.add(CrewAssignment(event_id=event.id, crew_member=current_user.username,
                                  role='Crew Member', assigned_via='self'))
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Labeled times (Bump-in, Show 1, Show 2 ...)
# ---------------------------------------------------------------------------

@events_bp.route('/events/times/<int:time_id>/move', methods=['PUT'])
@login_required
@crew_required
@manager_required
def move_event_time(time_id):
    """Calendar drag/resize of one labeled time."""
    item = EventTime.query.get_or_404(time_id)
    data = body()
    start = parse_dt(data.get('event_date'), 'Start')
    end = parse_dt(data['event_end_date'], 'End') if data.get('event_end_date') \
        else start + (item.end_time - item.start_time)
    if end <= start:
        raise ApiError('End must be after the start')
    item.start_time, item.end_time = start, end
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Schedule (timed running order)
# ---------------------------------------------------------------------------

def _schedule_payload(data: dict) -> dict:
    return {
        'title': clean_text(data.get('title'), 'Title', 100, required=True),
        'scheduled_time': parse_dt(data.get('scheduled_time'), 'Time'),
        'description': str(data.get('description') or '').strip(),
    }


@events_bp.route('/events/<int:event_id>/schedule/add', methods=['POST'])
@login_required
@crew_required
@manager_required
def add_event_schedule(event_id):
    Event.query.get_or_404(event_id)
    item = EventSchedule(event_id=event_id, **_schedule_payload(body()))
    db.session.add(item)
    db.session.commit()
    return jsonify({'success': True, 'id': item.id})


@events_bp.route('/events/schedule/<int:schedule_id>/edit', methods=['PUT'])
@login_required
@crew_required
@manager_required
def edit_event_schedule(schedule_id):
    item = EventSchedule.query.get_or_404(schedule_id)
    for k, v in _schedule_payload(body()).items():
        setattr(item, k, v)
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/schedule/<int:schedule_id>/delete', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_event_schedule(schedule_id):
    item = EventSchedule.query.get_or_404(schedule_id)
    undo = {'title': item.title, 'scheduled_time': item.scheduled_time.isoformat(timespec='minutes'),
            'description': item.description or ''}          # Undo sends this back to schedule/add
    db.session.delete(item)
    db.session.commit()
    return jsonify({'success': True, 'undo': undo})


# ---------------------------------------------------------------------------
# Notes (Markdown)
# ---------------------------------------------------------------------------

def _note_json(n: EventNote) -> dict:
    return {'id': n.id, 'content': n.content, 'html': str(render_markdown(n.content)),
            'created_by': n.created_by, 'created_by_name': name_for(n.created_by),
            'created_at': n.created_at.strftime('%d %b %Y, %I:%M %p')}


def _note_for_edit(note_id: int) -> EventNote:
    note = EventNote.query.get_or_404(note_id)
    if note.created_by != current_user.username and not is_manager():
        raise ApiError('You can only change your own notes', 403)
    return note


@events_bp.route('/events/<int:event_id>/notes/add', methods=['POST'])
@login_required
@crew_required
def add_event_note(event_id):
    Event.query.get_or_404(event_id)
    content = clean_text(body().get('content'), 'Note', 20000, required=True)
    note = EventNote(event_id=event_id, content=content, created_by=current_user.username)
    db.session.add(note)
    db.session.commit()
    return jsonify({'success': True, 'id': note.id, 'note': _note_json(note)})


@events_bp.route('/events/notes/<int:note_id>/edit', methods=['PUT'])
@login_required
@crew_required
def edit_event_note(note_id):
    note = _note_for_edit(note_id)
    note.content = clean_text(body().get('content'), 'Note', 20000, required=True)
    note.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({'success': True, 'note': _note_json(note)})


@events_bp.route('/events/notes/<int:note_id>/delete', methods=['DELETE'])
@login_required
@crew_required
def delete_event_note(note_id):
    db.session.delete(_note_for_edit(note_id))
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Running order (stored as CrewRunItem: acts, each with songs; see services/running_order.py)
# ---------------------------------------------------------------------------

def _run_payload(data: dict) -> dict:
    kind = data.get('kind', data.get('cue_type'))          # "cue_type" is the old name, still accepted
    return {
        'title': clean_text(data.get('title'), 'Title', 200, required=True),
        'description': str(data.get('description') or '').strip(),
        'duration': clean_text(data.get('duration'), 'Length', 50),
        'kind': clean_text(kind, 'Type', 50),
        'notes': str(data.get('notes') or '').strip(),
        # Only touched when sent, so an older form (or the quick-add row) never wipes them
        **{k: str(data.get(k) or '').strip() for k in ('performers', 'equipment') if k in data},
    }


def _renumber(model, event_id: int):
    if model is CrewRunItem:
        return running_order.renumber(event_id)
    for i, item in enumerate(model.query.filter_by(event_id=event_id)
                             .order_by(model.order_number, model.id).all(), start=1):
        item.order_number = i


def _act_for(event_id: int, parent_id) -> int | None:
    """The act a new song goes into (must be a top-level row of the same event)."""
    if parent_id in (None, ''):
        return None
    try:
        parent = db.session.get(CrewRunItem, int(parent_id))
    except (TypeError, ValueError):
        parent = None
    if not parent or parent.event_id != event_id:
        raise ApiError('That act is not in this running order', 404)
    return parent.parent_id or parent.id                    # adding "into" a song puts it in that song's act


def _order_json(event: Event) -> dict:
    return running_order.to_json(running_order.plan(event))


@events_bp.route('/events/<int:event_id>/running-order')
@login_required
@crew_required
def get_running_order(event_id):
    return jsonify(_order_json(Event.query.get_or_404(event_id)))


@events_bp.route('/events/<int:event_id>/crew-run/add', methods=['POST'])
@login_required
@crew_required
@manager_required
def add_crew_run_item(event_id):
    Event.query.get_or_404(event_id)
    data = body()
    parent_id = _act_for(event_id, data.get('parent_id'))
    item = CrewRunItem(event_id=event_id, parent_id=parent_id,
                       order_number=running_order.next_number(event_id, parent_id), **_run_payload(data))
    db.session.add(item)
    db.session.commit()
    return jsonify({'success': True, 'id': item.id, 'order_number': item.order_number, 'parent_id': parent_id})


@events_bp.route('/events/<int:event_id>/running-order/import', methods=['POST'])
@login_required
@crew_required
@manager_required
def import_running_order(event_id):
    """Add a pasted running order to the end: {"table": [[cells], ...]} (a table copied from Word,
    Excel or Docs) or {"text": "..."} (typed lines). See running_order.parse_table / parse_text."""
    Event.query.get_or_404(event_id)
    data = body()
    table = data.get('table')
    if table is not None:
        if not isinstance(table, list) or not all(isinstance(r, list) for r in table):
            raise ApiError('Expected a table: a list of rows')
        acts = running_order.parse_table([[str(c) if c is not None else '' for c in r] for r in table])
    else:
        acts = running_order.parse_text(str(data.get('text') or ''))
    if not acts:
        raise ApiError('Nothing to add: no acts found in what was pasted')
    added = running_order.import_acts(event_id, acts)
    db.session.commit()
    return jsonify({'success': True, **added})


@events_bp.route('/events/crew-run/<int:item_id>/edit', methods=['PUT'])
@login_required
@crew_required
@manager_required
def edit_crew_run_item(item_id):
    item = CrewRunItem.query.get_or_404(item_id)
    for k, v in _run_payload(body()).items():
        setattr(item, k, v)
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/crew-run/<int:item_id>/delete', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_crew_run_item(item_id):
    item = CrewRunItem.query.get_or_404(item_id)
    event_id = item.event_id
    undo = running_order.undo_data(item)                    # the page offers Undo for a few seconds
    db.session.delete(item)                                 # an act takes its songs with it
    db.session.flush()
    _renumber(CrewRunItem, event_id)
    db.session.commit()
    return jsonify({'success': True, 'undo': undo})


@events_bp.route('/events/<int:event_id>/crew-run/restore', methods=['POST'])
@login_required
@crew_required
@manager_required
def restore_crew_run_item(event_id):
    """Undo a delete: {"item": <the "undo" a delete returned>}. Puts the row back in its old place
    with its songs, recorded times and input-list uses."""
    event = Event.query.get_or_404(event_id)
    try:
        row = running_order.put_back(event_id, body().get('item'))
    except ValueError as e:
        raise ApiError(str(e))
    db.session.commit()
    return jsonify({'success': True, 'id': row.id, **_order_json(event)})


@events_bp.route('/events/<int:event_id>/running-order', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_running_order(event_id):
    """Delete every act and song. Returns "undo" (each act as undo_data, in order) so the page
    can offer to put the whole running order back."""
    event = Event.query.get_or_404(event_id)
    acts = [a for a, _ in running_order.tree(event_id)]
    undo = [running_order.undo_data(a) for a in acts]
    for a in acts:
        db.session.delete(a)                                # takes its songs with it
    db.session.flush()
    for left in CrewRunItem.query.filter_by(event_id=event_id).all():
        db.session.delete(left)                             # anything not reachable as an act
    db.session.commit()
    return jsonify({'success': True, 'deleted': len(acts), 'undo': undo, **_order_json(event)})


@events_bp.route('/events/<int:event_id>/running-order/restore-all', methods=['POST'])
@login_required
@crew_required
@manager_required
def restore_running_order(event_id):
    """Undo Delete all: {"items": [<each act's undo data>, ...]}, put back in order."""
    event = Event.query.get_or_404(event_id)
    items = body().get('items')
    if not isinstance(items, list) or not items or len(items) > 500:
        raise ApiError('Nothing to put back')
    try:
        for item in items:
            running_order.put_back(event_id, item)
    except ValueError as e:
        db.session.rollback()
        raise ApiError(str(e))
    db.session.commit()
    return jsonify({'success': True, **_order_json(event)})


@events_bp.route('/events/crew-run/<int:item_id>/duplicate', methods=['POST'])
@login_required
@crew_required
@manager_required
def duplicate_crew_run_item(item_id):
    """Copy an act with its songs, performers and equipment, straight after it."""
    item = CrewRunItem.query.get_or_404(item_id)
    if item.parent_id is not None:
        raise ApiError('Only an act can be duplicated')
    copy = running_order.duplicate(item)
    db.session.commit()
    return jsonify({'success': True, 'id': copy.id, **_order_json(item.event)})


@events_bp.route('/events/<int:event_id>/run-start', methods=['PUT'])
@login_required
@crew_required
@manager_required
def set_run_start(event_id):
    """When the running order starts ('HH:MM'), for the planned times. Empty = the event's start."""
    from services.settings_service import set_setting
    event = Event.query.get_or_404(event_id)
    hhmm = str(body().get('time') or '').strip()
    if hhmm and not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', hhmm):
        raise ApiError('Enter the time like 19:30')
    set_setting(f'event.run_start.{event.id}', hhmm, current_user.username)
    db.session.commit()
    return jsonify({'success': True, 'time': run_start_for(event).strftime('%H:%M')})


@events_bp.route('/events/<int:event_id>/crew-run/reorder', methods=['POST'])
@login_required
@crew_required
@manager_required
def reorder_crew_run_items(event_id):
    """{"tree": [{"id": act, "songs": [ids]}, ...]} - or the older flat {"item_ids": [acts]}."""
    data = body()
    order = data.get('tree')
    if order is None:
        order = [{'id': i, 'songs': None} for i in data.get('item_ids', [])]
        keep = {a.id: [s.id for s in songs] for a, songs in running_order.tree(event_id)}
        for entry in order:
            entry['songs'] = keep.get(entry['id'], [])
    if not isinstance(order, list):
        raise ApiError('Expected a list')
    running_order.apply_tree(event_id, order)
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/<int:event_id>/running-order/go', methods=['POST'])
@login_required
@crew_required
@manager_required
def running_order_go(event_id):
    """Start a row now.

    {"mode": "next" | "skip" | "back" | "goto", "item_id": n}. For next, skip and back the
    item_id is what the screen showed: if the show has moved on since (another device, a repeat
    tap, a screen that missed an update) it's refused with 409 and the fresh running order, so a
    stale screen never restarts an act. "goto" (and an item_id with no mode, as older pages send)
    starts any row that isn't on now. No item_id and no mode: the next row."""
    event = Event.query.get_or_404(event_id)
    data = body()
    mode = str(data.get('mode') or ('goto' if data.get('item_id') not in (None, '') else 'next')).lower()
    if mode not in ('next', 'skip', 'back', 'goto'):
        raise ApiError('Unknown action')
    item_id = data.get('item_id')
    p = running_order.plan(event)

    def stale(message):
        raise ApiError(message, 409, stale=True, **running_order.to_json(p))

    expected = {'next': p['next_id'], 'skip': p['skip_id'], 'back': p['back_id']}.get(mode)
    if mode != 'goto':
        if expected is None:
            raise ApiError({'next': 'Nothing left in the running order', 'skip': 'Nothing to skip to',
                            'back': 'Nothing to go back to'}[mode])
        if item_id in (None, ''):
            item_id = expected
        elif item_id != expected:
            row = db.session.get(CrewRunItem, item_id) if isinstance(item_id, int) else None
            title = row.title if row and row.event_id == event_id else 'that'
            state = 'is already on' if row and row.started_at and not row.ended_at else \
                'has already run' if row and row.started_at else 'isn\u2019t next any more'
            stale(f'Not started: \u201c{title}\u201d {state}. The screen has been brought up to date: check it and press again.')
    item = db.session.get(CrewRunItem, item_id) if isinstance(item_id, int) else None
    if not item or item.event_id != event_id:
        raise ApiError('That item is not in this running order', 404)
    if mode == 'back':
        running_order.back(event_id)
    else:
        if item.started_at and not item.ended_at:
            stale(f'\u201c{item.title}\u201d is already on.')
        what = {'next': 'Go', 'skip': 'Skip to', 'goto': 'Go to'}[mode]
        running_order.go(item, what=f'{what}: {item.title}')
    db.session.commit()
    return jsonify({'success': True, **_order_json(event)})


@events_bp.route('/events/<int:event_id>/running-order/stop', methods=['POST'])
@login_required
@crew_required
@manager_required
def running_order_stop(event_id):
    event = Event.query.get_or_404(event_id)
    running_order.stop(event_id)
    db.session.commit()
    return jsonify({'success': True, **_order_json(event)})


@events_bp.route('/events/<int:event_id>/running-order/reset', methods=['POST'])
@login_required
@crew_required
@manager_required
def running_order_reset(event_id):
    event = Event.query.get_or_404(event_id)
    running_order.reset(event_id)
    db.session.commit()
    return jsonify({'success': True, **_order_json(event)})


# ---------------------------------------------------------------------------
# Cast run list (used by the cast pages; behaviour unchanged)
# ---------------------------------------------------------------------------

@events_bp.route('/events/<int:event_id>/cast-run/add', methods=['POST'])
@login_required
def add_cast_run_item(event_id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    Event.query.get_or_404(event_id)
    data = request.json
    max_order = db.session.query(db.func.max(CastRunItem.order_number)).filter_by(event_id=event_id).scalar() or 0
    item = CastRunItem(
        event_id=event_id, order_number=max_order + 1,
        title=data['title'], description=data.get('description', ''),
        duration=data.get('duration', ''), item_type=data.get('item_type', ''),
        cast_involved=data.get('cast_involved', ''), notes=data.get('notes', ''),
    )
    db.session.add(item)
    db.session.commit()
    return jsonify({'success': True, 'id': item.id, 'order_number': item.order_number})


@events_bp.route('/events/cast-run/<int:item_id>/edit', methods=['PUT'])
@login_required
def edit_cast_run_item(item_id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    item = CastRunItem.query.get_or_404(item_id)
    data = request.json
    for f in ('title', 'description', 'duration', 'item_type', 'cast_involved', 'notes'):
        setattr(item, f, data.get(f, getattr(item, f)))
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/cast-run/<int:item_id>/delete', methods=['DELETE'])
@login_required
def delete_cast_run_item(item_id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    item = CastRunItem.query.get_or_404(item_id)
    event_id = item.event_id
    db.session.delete(item)
    db.session.flush()
    _renumber(CastRunItem, event_id)
    db.session.commit()
    return jsonify({'success': True})


@events_bp.route('/events/<int:event_id>/cast-run/reorder', methods=['POST'])
@login_required
def reorder_cast_run_items(event_id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    for idx, item_id in enumerate(request.json.get('item_ids', []), start=1):
        item = db.session.get(CastRunItem, item_id)
        if item and item.event_id == event_id:
            item.order_number = idx
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Legacy URL (kept so older clients keep working)
# ---------------------------------------------------------------------------

@events_bp.route('/events/create-recurring', methods=['POST'])
@login_required
@crew_required
@manager_required
def create_recurring_event():
    return add_event()


# ---------------------------------------------------------------------------
# PDF export
# ---------------------------------------------------------------------------

@events_bp.route('/events/<int:event_id>/export-pdf')
@login_required
@crew_required
def export_event_pdf(event_id):
    """The whole event pack, or only some parts: ?parts=run or ?parts=schedule,run
    (overview, team, schedule, run, tasks, notes)."""
    from services.report_service import generate_event_pdf, PDF_PARTS
    asked = [p.strip() for p in (request.args.get('parts') or '').split(',') if p.strip()]
    unknown = [p for p in asked if p not in PDF_PARTS]
    if unknown:
        return jsonify({'error': f'Unknown part: {unknown[0]}'}), 400
    Event.query.get_or_404(event_id)
    try:
        pdf_buffer, filename = generate_event_pdf(event_id, asked)
        return send_file(pdf_buffer, mimetype='application/pdf',
                         as_attachment=not request.args.get('view'), download_name=filename)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(exc)}), 500
