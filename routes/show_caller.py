"""
routes/show_caller.py
=====================
The show caller: a full-screen view of an event's running order for a tablet or laptop at the
side of the stage. It shows what's on now against its planned length, what's next and after that
(with performers and equipment so crew can get ready), and how early or late the show is running.

* Page  (/events/<id>/show)                     - any crew account can watch it; people who can
                                                  run the running order get Go / Next, End and Undo.
                                                  Backstage calls are here too: everyone sees the call
                                                  on the display; people who can give calls get a
                                                  Calls panel (?calls=1 opens it).
* Undo  (/events/<id>/running-order/undo, POST) - take back the last Go or End.

Go, End and the polled state are the running order's own endpoints in routes/events.py, so the
show caller and the Running order tab always agree. No lighting or sound cues here, on purpose.
"""
from flask import Blueprint, jsonify, render_template, request
from flask_login import login_required

from decorators import crew_required
from extensions import db
from models import CrewRunItem, Event
from routes.events import ApiError, can_edit_event, is_manager, manager_required
from services import running_order

show_caller_bp = Blueprint('show_caller', __name__)


def undo_last(event_id: int) -> bool:
    """Take back the most recent Go or End. Both stamp one moment on every row they touch (rows
    starting and rows ending), so undoing means: rows that started then haven't started, and rows
    that ended then are running again. False when the clock has nothing to undo."""
    rows = CrewRunItem.query.filter_by(event_id=event_id).filter(CrewRunItem.started_at.isnot(None)).all()
    stamps = [t for r in rows for t in (r.started_at, r.ended_at) if t is not None]
    if not stamps:
        return False
    last = max(stamps)
    for r in rows:
        if r.started_at == last:
            r.started_at = r.ended_at = None
        elif r.ended_at == last:
            r.ended_at = None
    return True


@show_caller_bp.route('/events/<int:event_id>/show')
@login_required
@crew_required
def show(event_id):
    event = Event.query.get_or_404(event_id)
    from routes.backstage import STANDARD_CALLS, state_for
    data = running_order.to_json(running_order.plan(event))
    can_call = can_edit_event(event)
    calls = {
        'state': state_for(event, with_log=can_call),
        'presets': [{'key': k, 'label': v[0], 'text': v[1]} for k, v in STANDARD_CALLS.items()],
        'open': can_call and request.args.get('calls') == '1',
    }
    return render_template('crew/show_caller.html', event=event, data=data, can_manage=is_manager(),
                           can_call=can_call, calls=calls)


@show_caller_bp.route('/events/<int:event_id>/running-order/undo', methods=['POST'])
@login_required
@crew_required
@manager_required
def undo(event_id):
    event = Event.query.get_or_404(event_id)
    if not undo_last(event_id):
        raise ApiError('Nothing to undo')
    db.session.commit()
    return jsonify({'success': True, **running_order.to_json(running_order.plan(event))})
