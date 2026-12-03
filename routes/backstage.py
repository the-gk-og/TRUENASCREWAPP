"""
routes/backstage.py
===================
Backstage calls for an event: the stage manager's call desk and a full-screen display
for a backstage TV or tablet.

* Call desk  (/events/<id>/calls)          - now part of the show caller: opens /events/<id>/show
                                             with its Calls panel (standard calls, custom text,
                                             the call log).  Only people who can manage the event
                                             (admins, the event's creator).
* Display    (/events/<id>/calls/display)  - the show screen without buttons (see routes/show_caller.py): the call, large, with a clock and a
                                             countdown to the event's next time.  Any logged-in
                                             crew account, so a kiosk login works.
* State      (/events/<id>/calls/state)    - JSON the display polls every couple of seconds.

The app runs on a couple of synchronous gunicorn workers, so the display polls a small JSON
endpoint instead of holding a server-sent-events connection open per screen.
"""

from datetime import datetime, timedelta

from flask import Blueprint, jsonify, redirect, url_for
from flask_login import current_user, login_required

from decorators import crew_required
from extensions import db
from models import BackstageCall, Event
from routes.events import ApiError, body, can_edit_event, clean_text
from services.event_times import times_for
from services.user_names import name_for

backstage_bp = Blueprint('backstage', __name__)

# key -> (button label, text shown on the display)
STANDARD_CALLS = {
    'half':         ('Half',                 'Half an hour, please'),
    'quarter':      ('Quarter',              'Quarter of an hour, please'),
    'five':         ('Five minutes',         'Five minutes, please'),
    'beginners':    ('Beginners',            'Beginners to the stage, please'),
    'interval_5':   ('Interval – 5 minutes', 'Five minutes until the end of the interval'),
    'act2_beginners': ('Act 2 beginners',    'Act 2 beginners to the stage, please'),
}
MAX_MESSAGE = 200
LOG_LIMIT = 50
# How long a call stays on the screens before it clears itself (minutes; 0 = until cleared)
STAY_CHOICES = (2, 5, 10, 0)
DEFAULT_STAY = 5


def next_time(event: Event, now: datetime) -> dict | None:
    """The event's next scheduled start after ``now``: its own start or one of its labeled times."""
    starts = [('Start', event.event_date)] + [(t.label, t.start_time) for t in times_for(event)]
    upcoming = sorted((s for s in starts if s[1] > now), key=lambda s: s[1])
    if not upcoming:
        return None
    label, start = upcoming[0]
    return {'label': label, 'start': start.isoformat(timespec='seconds')}


def serialize_call(c: BackstageCall) -> dict:
    return {'id': c.id, 'kind': c.kind, 'message': c.message,
            'sent_by': name_for(c.sent_by), 'sent_at': c.sent_at.isoformat(timespec='seconds'),
            'clear_at': c.clear_at.isoformat(timespec='seconds') if c.clear_at else None}


def current_call(event: Event) -> BackstageCall | None:
    return (BackstageCall.query.filter_by(event_id=event.id)
            .order_by(BackstageCall.id.desc()).first())


# A call that stays up "until cleared" still comes down by itself after this long, so a call given
# at yesterday's show (or a run-through) never looks like it was just given.
UNTIL_CLEARED_MAX = timedelta(hours=6)


def on_screen(call: BackstageCall | None, now: datetime) -> bool:
    """Is this call still up? Not a Clear, not past the time it clears itself, and an "until
    cleared" call no older than UNTIL_CLEARED_MAX."""
    if not call or call.kind == 'clear':
        return False
    if call.clear_at is not None:
        return call.clear_at > now
    return call.sent_at > now - UNTIL_CLEARED_MAX


def calls_up(event: Event, now: datetime) -> list[BackstageCall]:
    """Every call still on the screens, newest first: back to the last Clear. A timed call goes on
    top of an "until cleared" one, and when it clears itself the standing call shows again."""
    up = []
    for c in (BackstageCall.query.filter_by(event_id=event.id)
              .filter(BackstageCall.sent_at > now - UNTIL_CLEARED_MAX - timedelta(hours=1))
              .order_by(BackstageCall.id.desc()).limit(LOG_LIMIT).all()):
        if c.kind == 'clear':
            break
        if on_screen(c, now):
            up.append(c)
    return up


def state_for(event: Event, with_log: bool = True) -> dict:
    """What the show caller and the backstage display show: the call that's up (if any) and the
    call history, which every crew member can see."""
    now = datetime.now()
    latest = current_call(event)
    up = calls_up(event, now)
    state = {
        'event': {'id': event.id, 'title': event.title},
        'now': now.isoformat(timespec='milliseconds'),
        'next': next_time(event, now),
        'last_id': latest.id if latest else 0,
        # The call on top, and the ones under it: the screens show the first one whose time hasn't
        # run out, so a standing call comes back when a timed one on top of it clears itself.
        'call': serialize_call(up[0]) if up else None,
        'up': [serialize_call(c) for c in up],
    }
    if with_log:
        rows = (BackstageCall.query.filter_by(event_id=event.id)
                .order_by(BackstageCall.id.desc()).limit(LOG_LIMIT).all())
        state['log'] = [serialize_call(c) for c in rows]
    return state


def _no_store(resp):
    resp.headers['Cache-Control'] = 'no-store'
    return resp


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@backstage_bp.route('/events/<int:event_id>/calls')
@login_required
@crew_required
def call_desk(event_id):
    event = Event.query.get_or_404(event_id)
    if not can_edit_event(event):
        # Not allowed to give calls: show them what the backstage display shows.
        return redirect(url_for('backstage.display', event_id=event.id))
    # Calls are given from the show caller now, next to the running order
    return redirect(url_for('show_caller.show', event_id=event.id, calls=1))


@backstage_bp.route('/events/<int:event_id>/calls/display')
@login_required
@crew_required
def display(event_id):
    """The backstage display: the show caller's screen without any buttons, for a TV or tablet."""
    from routes.show_caller import render_screen
    return render_screen(Event.query.get_or_404(event_id), display=True)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

@backstage_bp.route('/events/<int:event_id>/calls/state')
@login_required
@crew_required
def call_state(event_id):
    event = Event.query.get_or_404(event_id)
    return _no_store(jsonify(state_for(event)))


@backstage_bp.route('/events/<int:event_id>/calls', methods=['POST'])
@login_required
@crew_required
def send_call(event_id):
    event = Event.query.get_or_404(event_id)
    if not can_edit_event(event):
        raise ApiError('Only admins and the event creator can give backstage calls', 403)
    data = body()
    kind = str(data.get('kind') or 'custom').strip().lower()
    if kind == 'clear':
        message = ''
    elif kind == 'custom':
        message = clean_text(data.get('message'), 'Call', MAX_MESSAGE, required=True)
    elif kind in STANDARD_CALLS:
        message = STANDARD_CALLS[kind][1]
    else:
        raise ApiError('Unknown call')
    try:
        stay = int(data.get('stay', DEFAULT_STAY))
    except (TypeError, ValueError):
        stay = -1
    if stay not in STAY_CHOICES:
        raise ApiError('Choose how long the call stays up: 2, 5 or 10 minutes, or until cleared')
    now = datetime.now()
    call = BackstageCall(event_id=event.id, kind=kind, message=message,
                         sent_by=current_user.username, sent_at=now,
                         clear_at=now + timedelta(minutes=stay) if stay and kind != 'clear' else None)
    db.session.add(call)
    db.session.commit()
    return _no_store(jsonify({'success': True, 'call': serialize_call(call),
                              'state': state_for(event)}))
