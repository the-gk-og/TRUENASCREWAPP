"""services/event_times.py — labeled times on an event (Bump-in, Show 1, Show 2 ...).

An event's own ``event_date`` / ``event_end_date`` (Starts / Ends in the event form) are
its first, normal time and always keep working exactly as before.  Labeled times
(Bump-in, Show 1, Show 2 ...) are extra times added on top of that one.
"""

from models import EventTime


def times_for(event) -> list:
    """The event's labeled times, earliest first."""
    return sorted(event.times, key=lambda t: (t.start_time, t.end_time, t.id or 0))


def time_title(event, t) -> str:
    """'{event} - {label}', as shown in calendars and lists."""
    return f'{event.title} - {t.label}'


def _t(dt):
    return dt.strftime('%I:%M %p').lstrip('0')


def _d(dt):
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"


def range_text(t) -> str:
    """'Sat 4 Oct, 4:00 PM – 6:00 PM' for one labeled time."""
    if t.end_time.date() == t.start_time.date():
        return f'{_d(t.start_time)}, {_t(t.start_time)} – {_t(t.end_time)}'
    return f'{_d(t.start_time)}, {_t(t.start_time)} → {_d(t.end_time)}, {_t(t.end_time)}'


def times_json(event) -> list[dict]:
    return [{'id': t.id, 'label': t.label,
             'start': t.start_time.isoformat(timespec='minutes'),
             'end': t.end_time.isoformat(timespec='minutes')} for t in times_for(event)]


def upcoming_time_rows(events, now):
    """Expand events into display rows: the event's own time, then one per labeled time.

    Each row: {'event', 'time' (EventTime|None), 'title', 'start', 'end'}.
    Rows that have already ended are dropped; rows are sorted by start.
    """
    rows = []
    for e in events:
        end = e.event_end_date or e.event_date
        if e.event_date >= now or end >= now:
            rows.append({'event': e, 'time': None, 'title': e.title, 'start': e.event_date, 'end': end})
        for t in times_for(e):
            if t.end_time >= now:
                rows.append({'event': e, 'time': t, 'title': time_title(e, t),
                             'start': t.start_time, 'end': t.end_time})
    rows.sort(key=lambda r: r['start'])
    return rows


def when_text(event, sep: str = ' · ') -> str:
    """One display string for an event's date/time.

    Plain event  -> 'October 04, 2026 at 07:00 PM' (the format used everywhere before).
    With times   -> the event's own time first, then 'Label: when' for each labeled time.
    """
    main = event.event_date.strftime('%B %d, %Y at %I:%M %p')
    ts = times_for(event)
    if not ts:
        return main
    return sep.join([main] + [f'{t.label}: {range_text(t)}' for t in ts])


# ---------------------------------------------------------------------------
# Moving an event: everything that hangs off its date moves with it
# ---------------------------------------------------------------------------

def booked_people(event) -> list:
    """Shift assignments on ``event`` that someone is still on (not declined)."""
    from models import Shift, ShiftAssignment
    return (ShiftAssignment.query.join(Shift)
            .filter(Shift.event_id == event.id, ShiftAssignment.status != 'rejected').all())


def move_parts(event, delta, *, times: bool = True) -> list:
    """Move what hangs off ``event``'s date by ``delta``: labeled times (unless ``times`` is
    False, when the caller sets them), schedule items, shifts, task due dates and pick-list
    holds.  Running-order start times are stored as a time of day, so they follow the event
    on their own.  Nothing is committed.  Returns the moved assignments people are still on,
    for :func:`notify_moved_shifts`."""
    from models import EventSchedule, EventTask, PickListItem, Shift
    if not delta:
        return []
    if times:
        for t in event.times:
            t.start_time, t.end_time = t.start_time + delta, t.end_time + delta
    for s in EventSchedule.query.filter_by(event_id=event.id).all():
        s.scheduled_time = s.scheduled_time + delta
    moved = []
    for sh in Shift.query.filter_by(event_id=event.id).all():
        sh.shift_date, sh.shift_end_date = sh.shift_date + delta, sh.shift_end_date + delta
        for a in sh.assignments:
            a.reminder_sent_at = None             # the "your shift is tomorrow" reminder is due again
            if a.status != 'rejected':
                moved.append(a)
    for t in EventTask.query.filter_by(event_id=event.id).filter(EventTask.due_date.isnot(None)).all():
        t.due_date = t.due_date + delta
    for p in PickListItem.query.filter_by(event_id=event.id).all():
        if p.hold_from:
            p.hold_from = p.hold_from + delta
        if p.hold_until:
            p.hold_until = p.hold_until + delta
    return moved


def moved_clashes(assignments) -> list[dict]:
    """After a move: who now clashes with something else, for the organiser to sort out."""
    from services.availability_service import find_conflicts
    out = []
    for a in assignments:
        sh = a.shift
        c = find_conflicts(a.user_id, sh.shift_date, sh.shift_end_date, exclude_assignment_id=a.id)
        if c:
            out.append({'user_id': a.user_id, 'name': a.user.shown_name if a.user else '?',
                        'conflicts': [x['title'] for x in c]})
    return out


def _call_text(sh) -> str:
    s, e = sh.shift_date, sh.shift_end_date
    end = e.strftime('%I:%M %p').lstrip('0') if e.date() == s.date() else f'{_d(e)}, {_t(e)}'
    return f'{_d(s)}, {_t(s)} – {end}'


def notify_moved_shifts(event, assignments, actor_id=None) -> None:
    """Tell crew their call time changed: Web Push ("New shifts" setting) and email.
    Runs after the request (inline in tests).  Never raises."""
    from flask import current_app, request
    try:
        base = request.url_root.rstrip('/')
    except RuntimeError:
        base = ''
    jobs = []
    for a in assignments:
        if a.user_id == actor_id or not a.user:
            continue
        sh = a.shift
        jobs.append({'user_id': a.user_id, 'email': a.user.email, 'name': a.user.shown_name,
                     'event': event.title, 'role': sh.role or 'Crew', 'when': _call_text(sh),
                     'where': sh.location or event.location or '', 'url': f'/events/{event.id}'})
    if not jobs:
        return
    app = current_app._get_current_object()

    def run():
        from html import escape
        from services.push_service import send_to_user
        from services.email_service import send_html_email
        with app.app_context():
            for j in jobs:
                try:
                    send_to_user(j['user_id'], 'shift_assigned', f"Call time changed: {j['event']}",
                                 f"{j['role']} · {j['when']}", j['url'])
                    if not j['email']:
                        continue
                    rows = [('Event', j['event']), ('Role', j['role']), ('New time', j['when'])]
                    if j['where']:
                        rows.append(('Where', j['where']))
                    table = ''.join(f'<tr><td style="padding:6px 14px 6px 0;color:#6b7280">{escape(k)}</td>'
                                    f'<td style="padding:6px 0;font-weight:600">{escape(v)}</td></tr>'
                                    for k, v in rows)
                    html = (f'<div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;padding:24px">'
                            f'<h2 style="margin:0 0 12px">Your call time has changed</h2>'
                            f'<p>Hi {escape(j["name"])}, {escape(j["event"])} has moved. Your shift is now:</p>'
                            f'<table style="border-collapse:collapse">{table}</table>'
                            f'<p><a href="{escape(base + j["url"])}">Open the event</a></p></div>')
                    text = (f'Your call time has changed\n\n' + '\n'.join(f'{k}: {v}' for k, v in rows)
                            + f'\n\n{base}{j["url"]}')
                    send_html_email(f"Call time changed: {j['event']}", j['email'], html, text)
                except Exception as exc:                   # noqa: BLE001
                    print(f'⚠️  Call-time notice to user {j["user_id"]} failed: {exc}')
    if app.config.get('TESTING'):
        run()
    else:
        import threading
        threading.Thread(target=run, daemon=True, name='moved-shifts').start()
