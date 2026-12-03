"""routes/crew.py — Crew assignments, dashboard, schedule, availability."""

from datetime import datetime, timedelta

from flask import (
    Blueprint, render_template, request, jsonify,
)
from flask_login import login_required, current_user
from sqlalchemy import or_

from extensions import db
from models import (
    Event, EventTime, CrewAssignment, User, TodoItem,
    Shift, ShiftAssignment, UserUnavailability, RecurringUnavailability,
)
from decorators import crew_required
from services.user_names import find_user_by_username
from services.event_times import upcoming_time_rows, when_text
from services import push_service
from services.email_service import (
    send_crew_assignment_email, send_event_reminder_email,
)

crew_bp = Blueprint('crew', __name__)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def next_shift_for(user_id, now):
    """The person's next shift that hasn't finished (one on now counts), skipping declined ones."""
    return (ShiftAssignment.query.join(Shift, ShiftAssignment.shift_id == Shift.id)
            .filter(ShiftAssignment.user_id == user_id, ShiftAssignment.status != 'rejected',
                    Shift.shift_end_date >= now)
            .order_by(Shift.shift_date, Shift.id).first())


def countdown_text(start, now):
    """"in 2 days 3 h", "in 45 min", "On now": the dashboard updates it live, this is the first paint."""
    mins = -(-int((start - now).total_seconds()) // 60)      # round up, like the page does
    if mins <= 0:
        return 'On now'
    if mins < 60:
        return f'in {mins} min'
    if mins < 1440:
        h, m = divmod(mins, 60)
        return f'in {h} h' + (f' {m} min' if m else '')
    d, rest = divmod(mins, 1440)
    h = rest // 60
    return f'in {d} day{"" if d == 1 else "s"}' + (f' {h} h' if h else '')


def shift_name(shift) -> str:
    """What a shift is called on cards and in calendars: its own name ("Bump-in crew"),
    falling back to the role, then "Shift"."""
    return (shift.title or '').strip() or (shift.role or '').strip() or 'Shift'


def looks_like_address(place: str) -> bool:
    """"12 Smith St, Newtown" can go to a map; "Main Hall" (a room) would find somewhere random."""
    return bool(place) and (',' in place or any(ch.isdigit() for ch in place))


def event_rows(events, now):
    """One dashboard row per event (not one per labeled time): its next start, and its
    labeled times ("Bump-in 2:00 PM · Show 6:30 PM") as a line underneath."""
    out = []
    for row in upcoming_time_rows(events, now):
        e = row['event']
        mine = next((r for r in out if r['event'] is e), None)
        label = row['time'].label if row['time'] else None
        if mine is None:
            mine = {'event': e, 'start': row['start'], 'end': row['end'],
                    'timed': row['time'] is not None, 'times': []}
            out.append(mine)
        if label:
            mine['times'].append({'label': label, 'start': row['start'], 'end': row['end']})
    for r in out:
        # The event's own time is usually the same as one of its labeled times: show it once
        r['start'] = min([r['start']] + [t['start'] for t in r['times']])
    out.sort(key=lambda r: r['start'])
    return out


@crew_bp.route('/dashboard')
@login_required
@crew_required
def dashboard():
    now             = datetime.now()
    # Events still to come (an event with labeled times stays until its last time ends)
    still_running = db.session.query(EventTime.event_id).filter(EventTime.end_time >= now)
    upcoming_events = Event.query.filter(
        or_(Event.event_date >= now, Event.id.in_(still_running))).order_by(Event.event_date).limit(10).all()
    upcoming_rows = event_rows(upcoming_events, now)[:10]

    my_upcoming_events = []
    for event in upcoming_events:
        for a in CrewAssignment.query.filter_by(event_id=event.id).all():
            if a.crew_member.lower() == current_user.username.lower():
                my_upcoming_events.append(event)
                break

    pending_tasks       = TodoItem.query.filter_by(user_id=current_user.id, is_completed=False).order_by(TodoItem.due_date).all()
    week_end            = now + timedelta(days=7)
    events_this_week    = Event.query.filter(Event.event_date >= now, Event.event_date <= week_end).count()
    my_events_this_week = 0

    for event in Event.query.filter(Event.event_date >= now, Event.event_date <= week_end).all():
        for a in CrewAssignment.query.filter_by(event_id=event.id).all():
            if a.crew_member.lower() == current_user.username.lower():
                my_events_this_week += 1
                break

    from routes.unit_tracking import maintenance_alerts, stale_checkouts

    # An event on today: the dashboard leads with it and the three things people do at one
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    todays = Event.query.filter(Event.event_date >= day_start,
                                Event.event_date < day_start + timedelta(days=1)).order_by(Event.event_date).all()
    mine_today = [e for e in todays if any(a.crew_member.lower() == current_user.username.lower()
                                           for a in CrewAssignment.query.filter_by(event_id=e.id).all())]
    today_event = (mine_today or todays or [None])[0]
    maint_alerts = maintenance_alerts()
    gear_out_late = stale_checkouts()
    next_shift = next_shift_for(current_user.id, now)
    next_shift_location = ((next_shift.shift.location or next_shift.shift.event.location or '').strip()
                           if next_shift else '')

    # Things waiting on you: shifts to reply to, and other people's shifts you could take
    from services import shift_swaps
    pending_shifts = (ShiftAssignment.query.join(Shift, ShiftAssignment.shift_id == Shift.id)
                      .filter(ShiftAssignment.user_id == current_user.id,
                              ShiftAssignment.status == 'pending', Shift.shift_end_date >= now)
                      .order_by(Shift.shift_date).all())
    shift_swaps.expire_started(now)
    swap_offers = shift_swaps.open_offers_for(current_user, now)
    swaps_to_approve = shift_swaps.awaiting_approval() if shift_swaps.is_shift_admin(current_user) else []

    return render_template(
        '/crew/dashboard.html',
        maint_alerts=maint_alerts,
        maint_overdue=sum(1 for a in maint_alerts if a['due']['state'] == 'overdue'),
        gear_out_late=gear_out_late,
        today_event=today_event,
        on_today=bool(today_event and today_event in mine_today),
        upcoming_events=upcoming_events,
        upcoming_rows=upcoming_rows,
        my_upcoming_events=my_upcoming_events,
        pending_tasks_count=len(pending_tasks),
        pending_tasks=pending_tasks,
        my_events_this_week=my_events_this_week,
        events_this_week=events_this_week,
        next_shift=next_shift,
        next_shift_location=next_shift_location,
        next_shift_directions=looks_like_address(next_shift_location),
        pending_shifts=pending_shifts,
        swap_offers=swap_offers,
        swaps_to_approve=swaps_to_approve,
        shift_name=shift_name,
        next_shift_countdown=countdown_text(next_shift.shift.shift_date, now) if next_shift else '',
        now=now,
    )


# ---------------------------------------------------------------------------
# Crew assignment
# ---------------------------------------------------------------------------

def _can_manage_crew(event) -> bool:
    """Admins, and the person who created the event (the same rule as can_edit_event)."""
    return bool(current_user.is_admin or (event.created_by and event.created_by == current_user.username))


@crew_bp.route('/crew/assign', methods=['POST'])
@login_required
@crew_required
def assign_crew():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Expected a JSON body'}), 400
    try:
        event_id = int(data.get('event_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'event_id is required'}), 400
    event = db.session.get(Event, event_id)
    if not event:
        return jsonify({'error': 'Event not found'}), 404
    if not _can_manage_crew(event):
        return jsonify({'error': 'Only an admin or the event\'s organiser can add crew'}), 403
    user = find_user_by_username(str(data.get('crew_member') or '').strip()[:80])
    if not user:
        return jsonify({'error': 'No such person'}), 400
    role = str(data.get('role') or '').strip()
    if len(role) > 100:
        return jsonify({'error': 'Role is too long (max 100 characters)'}), 400
    if CrewAssignment.query.filter_by(event_id=event.id, crew_member=user.username).first():
        return jsonify({'error': f'{user.shown_name} is already on this event'}), 400
    assignment = CrewAssignment(
        event_id=event.id,
        crew_member=user.username,
        role=role,
        assigned_via='webapp',
    )
    db.session.add(assignment)
    db.session.commit()

    push_service.send_async([dict(user_id=user.id, kind='event_assigned', title=f'Added to {event.title}',
                                  body=when_text(event), url=f'/events/{event.id}')])
    if user.email:
        send_crew_assignment_email(
            recipient_email=user.email, username=user.shown_name,
            event_title=event.title,
            event_date=when_text(event),
            event_location=event.location or 'TBD',
            role=role or 'Crew Member',
            event_description=event.description or '',
        )
    return jsonify({'success': True, 'id': assignment.id})


@crew_bp.route('/crew/remove/<int:id>', methods=['DELETE'])
@login_required
@crew_required
def remove_crew(id):
    assignment = CrewAssignment.query.get_or_404(id)
    event = db.session.get(Event, assignment.event_id)
    if assignment.crew_member != current_user.username and not (event and _can_manage_crew(event)) \
            and not current_user.is_admin:
        return jsonify({'error': 'Permission denied'}), 403
    db.session.delete(assignment)
    db.session.commit()
    return jsonify({'success': True})


@crew_bp.route('/crew/assign-all', methods=['POST'])
@login_required
@crew_required
def assign_all_crew():
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    data     = request.json
    event_id = data.get('event_id')
    event    = Event.query.get_or_404(event_id)
    added    = 0
    pushes   = []
    for user in User.query.filter(User.user_role.in_(['crew', 'crew_admin'])).all():
        if not CrewAssignment.query.filter_by(event_id=event_id, crew_member=user.username).first():
            db.session.add(CrewAssignment(event_id=event_id, crew_member=user.username,
                                          role='Crew Member', assigned_via='webapp'))
            added += 1
            pushes.append(dict(user_id=user.id, kind='event_assigned', title=f'Added to {event.title}',
                               body=when_text(event), url=f'/events/{event.id}'))
            if user.email:
                send_crew_assignment_email(
                    recipient_email=user.email, username=user.shown_name,
                    event_title=event.title,
                    event_date=when_text(event),
                    event_location=event.location or 'TBD',
                    role='Crew Member',
                )
    db.session.commit()
    push_service.send_async(pushes)
    return jsonify({'success': True, 'added': added})


@crew_bp.route('/crew/resend-notification', methods=['POST'])
@login_required
@crew_required
def resend_notification():
    data       = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Expected a JSON body'}), 400
    assignment = CrewAssignment.query.get(data.get('assignment_id'))
    event      = Event.query.get(data.get('event_id'))
    if not assignment or not event or assignment.event_id != event.id:
        return jsonify({'error': 'Not found'}), 404
    if not _can_manage_crew(event):
        return jsonify({'error': 'Permission denied'}), 403
    user = find_user_by_username(assignment.crew_member)
    if user and user.email:
        send_event_reminder_email(
            recipient_email=user.email, username=user.shown_name,
            event_title=event.title,
            event_date=when_text(event),
            event_location=event.location or 'TBD',
            role=assignment.role or 'Crew Member',
            reminder_type='tomorrow',
        )
        return jsonify({'success': True})
    return jsonify({'error': 'User has no email'}), 400


# ---------------------------------------------------------------------------
# Join / leave event
# ---------------------------------------------------------------------------

@crew_bp.route('/crew/join-event', methods=['POST'])
@login_required
@crew_required
def join_event_from_calendar():
    data     = request.json
    event_id = data.get('event_id')
    if not event_id:
        return jsonify({'error': 'Event ID required'}), 400
    event = Event.query.get_or_404(event_id)
    if CrewAssignment.query.filter_by(event_id=event_id, crew_member=current_user.username).first():
        return jsonify({'error': 'You are already assigned to this event'}), 400
    try:
        db.session.add(CrewAssignment(
            event_id=event_id, crew_member=current_user.username,
            role='Crew Member', assigned_via='self',
        ))
        db.session.commit()
        return jsonify({'success': True, 'message': 'Successfully joined event'})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 500


@crew_bp.route('/crew/leave-event', methods=['POST'])
@login_required
@crew_required
def leave_event():
    data          = request.json
    assignment_id = data.get('assignment_id')
    if not assignment_id:
        return jsonify({'error': 'Assignment ID required'}), 400
    assignment = CrewAssignment.query.get_or_404(assignment_id)
    if assignment.crew_member != current_user.username and not current_user.is_admin:
        return jsonify({'error': 'Unauthorized'}), 403
    try:
        event = Event.query.get(assignment.event_id)
        db.session.delete(assignment)
        db.session.commit()
        return jsonify({'success': True, 'message': f'You left {event.title}' if event else 'Assignment removed'})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 500


# ---------------------------------------------------------------------------
# My schedule
# ---------------------------------------------------------------------------

@crew_bp.route('/crew/my-schedule')
@login_required
@crew_required
def my_schedule():
    """Everything the current user is rostered on, soonest first."""
    from models import Shift, ShiftAssignment, CrewAssignment, Event
    from datetime import datetime
    from routes.events import event_end, fmt_range

    now = datetime.now()
    rows = (db.session.query(ShiftAssignment, Shift, Event)
            .join(Shift, ShiftAssignment.shift_id == Shift.id)
            .join(Event, Shift.event_id == Event.id)
            .filter(ShiftAssignment.user_id == current_user.id)
            .order_by(Shift.shift_date).all())

    items = []
    events_with_shift = set()
    for a, shift, event in rows:
        events_with_shift.add(event.id)
        items.append({
            'kind': 'shift', 'assignment': a, 'shift': shift, 'event': event,
            'start': shift.shift_date, 'end': shift.shift_end_date,
            'name': shift_name(shift),
            'role': shift.role if (shift.role or '') != shift_name(shift) else '', 'status': a.status,
            'when': fmt_range(shift.shift_date, shift.shift_end_date),
            'location': shift.location or event.location or '',
        })

    # On the crew for an event but no shift times yet (self-joined, Discord, older data)
    for ca in CrewAssignment.query.filter_by(crew_member=current_user.username).all():
        event = db.session.get(Event, ca.event_id)
        if not event or event.id in events_with_shift:
            continue
        items.append({
            'kind': 'crew', 'assignment': None, 'shift': None, 'event': event,
            'start': event.event_date, 'end': event_end(event), 'name': '',
            'role': ca.role or '', 'status': 'crew',
            'when': fmt_range(event.event_date, event_end(event), bool(event.all_day)),
            'location': event.location or '',
        })

    items.sort(key=lambda i: i['start'])
    upcoming = [i for i in items if i['end'] >= now]
    past = [i for i in items if i['end'] < now][::-1][:50]
    pending = [i for i in upcoming if i['status'] == 'pending']

    # Shift swaps: my active offer per shift, offers I can take, my claims, and (admins) ones to approve
    from services import shift_swaps
    from models import ShiftSwap
    shift_swaps.expire_started(now)
    for i in upcoming:
        i['swap'] = shift_swaps.active_swap_for(i['assignment']) if i['assignment'] else None
        # Training this shift needs that you aren't signed off on: warned before you accept
        i['missing'] = ([m['name'] for m in shift_swaps.missing_skills_for(current_user, i['shift'])]
                        if i['kind'] == 'shift' and i['status'] != 'rejected' else [])
    me = current_user.id
    swap_view = lambda s: {**shift_swaps.serialize(s),
                           'name': shift_name(s.assignment.shift),
                           'offered_by': 'you' if s.offered_by_id == me else shift_swaps.serialize(s)['offered_by'],
                           'claimed_by': ('you' if s.claimed_by_id == me else s.claimed_by.shown_name)
                           if s.claimed_by else None,
                           'when': fmt_range(s.assignment.shift.shift_date, s.assignment.shift.shift_end_date)}
    my_claims = ShiftSwap.query.filter_by(status='claimed', claimed_by_id=current_user.id).all()
    return render_template('/crew/my_schedule.html', upcoming=upcoming, past=past,
                           pending=pending, now=now,
                           swap_offers=[swap_view(s) for s in shift_swaps.open_offers_for(current_user, now)],
                           swap_claims=[swap_view(s) for s in my_claims],
                           swap_approvals=[swap_view(s) for s in shift_swaps.awaiting_approval()]
                           if shift_swaps.is_shift_admin(current_user) else [])

# ---------------------------------------------------------------------------
# Unavailability
# ---------------------------------------------------------------------------

@crew_bp.route('/unavailability/add', methods=['POST'])
@login_required
def add_unavailability():
    data = request.json
    try:
        unavail = UserUnavailability(
            user_id=current_user.id,
            title=data.get('title', 'Unavailable'),
            description=data.get('description', ''),
            start_date=datetime.fromisoformat(data['start_date']),
            end_date=datetime.fromisoformat(data['end_date']),
            is_all_day=data.get('is_all_day', False),
            recurrence_pattern=data.get('recurrence_pattern'),
            recurrence_interval=data.get('recurrence_interval', 1),
            recurrence_end_date=(datetime.fromisoformat(data['recurrence_end_date'])
                                  if data.get('recurrence_end_date') else None),
            recurrence_count=data.get('recurrence_count'),
        )
        db.session.add(unavail)
        db.session.commit()
        return jsonify({'success': True, 'id': unavail.id})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@crew_bp.route('/unavailability/delete/<int:id>', methods=['DELETE'])
@login_required
def delete_unavailability(id):
    unavail = UserUnavailability.query.get_or_404(id)
    if unavail.user_id != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Unauthorized'}), 403
    try:
        db.session.delete(unavail)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@crew_bp.route('/unavailability/list', methods=['GET'])
@login_required
def list_unavailabilities():
    user_id = request.args.get('user_id', current_user.id)
    if int(user_id) != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Unauthorized'}), 403
    result = [
        {
            'id': u.id, 'title': u.title, 'description': u.description,
            'start_date': u.start_date.isoformat(), 'end_date': u.end_date.isoformat(),
            'is_all_day': u.is_all_day, 'recurrence_pattern': u.recurrence_pattern,
            'recurrence_interval': u.recurrence_interval,
            'recurrence_end_date': u.recurrence_end_date.isoformat() if u.recurrence_end_date else None,
            'recurrence_count': u.recurrence_count,
        }
        for u in UserUnavailability.query.filter_by(user_id=user_id).all()
    ]
    return jsonify({'success': True, 'unavailabilities': result})


def _normalise_days(value):
    """Accept '1,3', [1, 3] or '["1","3"]' and store '1,3' (Sunday=0 … Saturday=6)."""
    import re
    if value is None or value == '':
        return None
    digits = re.findall(r'[0-6]', ','.join(map(str, value)) if isinstance(value, (list, tuple)) else str(value))
    return ','.join(sorted(set(digits))) or None


@crew_bp.route('/recurring-unavailability/list', methods=['GET'])
@login_required
def list_recurring_unavailabilities():
    rows = RecurringUnavailability.query.filter_by(user_id=current_user.id, is_active=True) \
        .order_by(RecurringUnavailability.start_date).all()
    return jsonify({'success': True, 'patterns': [{
        'id': r.id, 'title': r.title, 'description': r.description,
        'start_time': r.start_time, 'end_time': r.end_time, 'pattern_type': r.pattern_type,
        'days_of_week': r.days_of_week, 'day_of_month': r.day_of_month,
        'start_date': r.start_date.isoformat(),
        'end_date': r.end_date.isoformat() if r.end_date else None,
    } for r in rows]})


@crew_bp.route('/recurring-unavailability/add', methods=['POST'])
@login_required
def add_recurring_unavailability():
    data = request.json
    try:
        r = RecurringUnavailability(
            user_id=current_user.id,
            title=data.get('title', 'Recurring Unavailability'),
            description=data.get('description', ''),
            start_time=data['start_time'], end_time=data['end_time'],
            pattern_type=data['pattern_type'],
            days_of_week=_normalise_days(data.get('days_of_week')),
            day_of_month=data.get('day_of_month'),
            start_date=datetime.fromisoformat(data['start_date']),
            end_date=datetime.fromisoformat(data['end_date']) if data.get('end_date') else None,
            is_active=data.get('is_active', True),
        )
        db.session.add(r)
        db.session.commit()
        return jsonify({'success': True, 'id': r.id})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@crew_bp.route('/recurring-unavailability/delete/<int:id>', methods=['DELETE'])
@login_required
def delete_recurring_unavailability(id):
    r = RecurringUnavailability.query.get_or_404(id)
    if r.user_id != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Unauthorized'}), 403
    try:
        db.session.delete(r)
        db.session.commit()
        return jsonify({'success': True})
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400


@crew_bp.route('/api/unavailabilities-week', methods=['GET'])
@login_required
def api_unavailabilities_week():
    """Kept for compatibility: everyone's unavailability between start and end."""
    from services.availability_service import expand_unavailability
    try:
        start_date = datetime.fromisoformat(request.args['start'].replace('Z', '')[:19])
        end_date   = datetime.fromisoformat(request.args['end'].replace('Z', '')[:19])
    except (KeyError, ValueError) as exc:
        return jsonify({'error': f'start and end dates required: {exc}'}), 400
    users = {u.id: u.username for u in User.query.filter_by(user_role='crew').all()}
    out = [{
        'id': w['id'], 'username': users.get(w['user_id'], ''), 'title': w['title'],
        'start': w['start'].isoformat(), 'end': w['end'].isoformat(),
        'is_all_day': w['all_day'],
        'type': 'recurring_unavailability' if w['recurring'] else 'unavailability',
    } for w in expand_unavailability(list(users), start_date, end_date)]
    return jsonify({'success': True, 'unavailabilities': out})
