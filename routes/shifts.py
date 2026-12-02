"""
routes/shifts.py
================
Shifts are created through the event page (routes/events.py: "team" routes).
This module holds what is left around them:

* the old "Shift Management" URL (now redirects to the events list)
* a read-only JSON API
* a crew member accepting / declining their own shift
* per-shift notes and tasks (kept for existing data)
"""

from datetime import datetime

from flask import Blueprint, request, jsonify, redirect, url_for
from flask_login import login_required, current_user

from extensions import db
from models import Shift, ShiftAssignment, ShiftNote, ShiftTask
from services.user_names import name_for
from decorators import crew_required
from services.shift_notifications import notify_shift_declined

shifts_bp = Blueprint('shifts', __name__)


@shifts_bp.route('/shifts/management')
@login_required
def shift_management():
    """Shifts now live inside each event."""
    return redirect(url_for('events.events_list'))


@shifts_bp.route('/api/shifts', methods=['GET'])
@login_required
@crew_required
def get_shifts():
    """Shifts for an event.  Non-admins only see their own."""
    event_id = request.args.get('event_id', type=int)
    q = Shift.query
    if event_id:
        q = q.filter_by(event_id=event_id)
    result = []
    for shift in q.order_by(Shift.shift_date).all():
        rows = [a for a in shift.assignments
                if current_user.is_admin or a.user_id == current_user.id]
        if not current_user.is_admin and not rows:
            continue
        result.append({
            'id': shift.id, 'event_id': shift.event_id,
            'event_title': shift.event.title if shift.event else '',
            'title': shift.title, 'role': shift.role, 'location': shift.location,
            'shift_date': shift.shift_date.isoformat(),
            'shift_end_date': shift.shift_end_date.isoformat(),
            'assignments': [{
                'id': a.id, 'user_id': a.user_id,
                'username': a.user.username if a.user else '?',
                'name': a.user.shown_name if a.user else '?',
                'status': a.status, 'notes': a.notes,
            } for a in rows],
        })
    return jsonify(result)


@shifts_bp.route('/shifts/assignment/<int:assignment_id>/respond', methods=['POST'])
@login_required
def respond_to_shift(assignment_id):
    """Accept or decline a shift.  Admins may also set 'confirmed'/'pending'."""
    assignment = ShiftAssignment.query.get_or_404(assignment_id)
    if assignment.user_id != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Permission denied'}), 403
    data = request.get_json(silent=True) or {}
    status = str(data.get('status', '')).lower()
    allowed = {'accepted', 'rejected'}
    if current_user.is_admin:
        allowed |= {'confirmed', 'pending'}
    if status not in allowed:
        return jsonify({'error': 'Invalid status'}), 400
    was_rejected = assignment.status == 'rejected'
    try:
        assignment.status = status
        assignment.responded_at = datetime.utcnow()
        if 'notes' in data:
            assignment.notes = str(data.get('notes') or '').strip()[:5000]
        if status == 'rejected':
            assignment.decline_reason = str(data.get('reason') or '').strip()[:500] or None
        else:
            assignment.decline_reason = None
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        return jsonify({'error': str(exc)}), 400
    # Only tell the admins when the person themselves declines (not when an admin edits it)
    if status == 'rejected' and not was_rejected and assignment.user_id == current_user.id:
        notify_shift_declined(assignment)
    return jsonify({'success': True, 'status': status})


@shifts_bp.route('/shifts/<int:shift_id>/reject', methods=['POST'])
@login_required
@crew_required
def reject_shift(shift_id):
    assignment = ShiftAssignment.query.filter_by(shift_id=shift_id, user_id=current_user.id).first()
    if not assignment:
        return jsonify({'error': 'Assignment not found'}), 404
    was_rejected = assignment.status == 'rejected'
    assignment.status = 'rejected'
    assignment.responded_at = datetime.utcnow()
    assignment.decline_reason = str((request.get_json(silent=True) or {}).get('reason') or '').strip()[:500] or None
    db.session.commit()
    if not was_rejected:
        notify_shift_declined(assignment)
    return jsonify({'success': True})


# --- Notes -----------------------------------------------------------------
# Notes and tasks can hold welfare details, so only admins and the people on the shift may
# read or add them.

def _shift_for_member(shift_id):
    """The shift, if the current user is an admin or assigned to it; otherwise None (caller 403s)."""
    shift = Shift.query.get_or_404(shift_id)
    if current_user.is_admin or any(a.user_id == current_user.id for a in shift.assignments):
        return shift
    return None


_DENIED = ({'error': 'Only admins and the people on this shift can see its notes and tasks'}, 403)


@shifts_bp.route('/shifts/<int:shift_id>/notes', methods=['POST'])
@login_required
@crew_required
def add_shift_note(shift_id):
    if not _shift_for_member(shift_id):
        return jsonify(_DENIED[0]), _DENIED[1]
    data = request.get_json(silent=True)
    content = str((data if isinstance(data, dict) else {}).get('content') or '').strip()
    if not content:
        return jsonify({'error': 'Note is empty'}), 400
    if len(content) > 5000:
        return jsonify({'error': 'Note is too long (max 5000 characters)'}), 400
    note = ShiftNote(shift_id=shift_id, created_by=current_user.username, content=content)
    db.session.add(note)
    db.session.commit()
    return jsonify({'success': True, 'note_id': note.id})


@shifts_bp.route('/shifts/<int:shift_id>/notes', methods=['GET'])
@login_required
@crew_required
def get_shift_notes(shift_id):
    if not _shift_for_member(shift_id):
        return jsonify(_DENIED[0]), _DENIED[1]
    notes = ShiftNote.query.filter_by(shift_id=shift_id).order_by(ShiftNote.created_at.desc()).all()
    return jsonify({'success': True, 'notes': [
        {'id': n.id, 'content': n.content, 'created_by': n.created_by, 'created_by_name': name_for(n.created_by),
         'created_at': n.created_at.isoformat()} for n in notes]})


@shifts_bp.route('/shifts/notes/<int:note_id>', methods=['DELETE'])
@login_required
@crew_required
def delete_shift_note(note_id):
    note = ShiftNote.query.get_or_404(note_id)
    if note.created_by != current_user.username and not current_user.is_admin:
        return jsonify({'error': 'Permission denied'}), 403
    db.session.delete(note)
    db.session.commit()
    return jsonify({'success': True})


# --- Tasks -----------------------------------------------------------------

@shifts_bp.route('/shifts/<int:shift_id>/tasks', methods=['POST'])
@login_required
@crew_required
def add_shift_task(shift_id):
    shift = _shift_for_member(shift_id)
    if not shift:
        return jsonify(_DENIED[0]), _DENIED[1]
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    title = str(data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'Title is required'}), 400
    assigned_to = str(data.get('assigned_to') or '').strip() or None
    if assigned_to and not any(a.user and a.user.username == assigned_to for a in shift.assignments):
        return jsonify({'error': 'A task can only go to someone on this shift'}), 400
    task = ShiftTask(shift_id=shift_id, title=title[:200],
                     description=str(data.get('description') or '').strip()[:5000],
                     assigned_to=assigned_to, created_by=current_user.username)
    db.session.add(task)
    db.session.commit()
    return jsonify({'success': True, 'task_id': task.id})


@shifts_bp.route('/shifts/<int:shift_id>/tasks', methods=['GET'])
@login_required
@crew_required
def get_shift_tasks(shift_id):
    if not _shift_for_member(shift_id):
        return jsonify(_DENIED[0]), _DENIED[1]
    tasks = ShiftTask.query.filter_by(shift_id=shift_id).order_by(ShiftTask.created_at).all()
    return jsonify({'success': True, 'tasks': [
        {'id': t.id, 'title': t.title, 'description': t.description,
         'is_complete': t.is_complete, 'assigned_to': t.assigned_to, 'assigned_to_name': name_for(t.assigned_to),
         'created_by': t.created_by, 'created_by_name': name_for(t.created_by), 'created_at': t.created_at.isoformat()} for t in tasks]})


@shifts_bp.route('/shifts/tasks/<int:task_id>', methods=['PUT'])
@login_required
@crew_required
def update_shift_task(task_id):
    task = ShiftTask.query.get_or_404(task_id)
    data = request.get_json(silent=True) or {}
    # Creator or admin may edit anything; the assignee may only tick it off.
    if current_user.is_admin or task.created_by == current_user.username:
        allowed = ('is_complete', 'title', 'description')
    elif task.assigned_to and task.assigned_to == current_user.username:
        allowed = ('is_complete',)
    else:
        return jsonify({'error': 'Permission denied'}), 403
    if any(f in data for f in ('title', 'description')) and 'title' not in allowed:
        return jsonify({'error': 'Permission denied'}), 403
    for field in allowed:
        if field in data:
            value = data[field]
            if field == 'is_complete':
                value = bool(value)
            elif field == 'title':
                value = str(value or '').strip()[:200]
                if not value:
                    return jsonify({'error': 'Title is required'}), 400
            elif field == 'description':
                value = str(value or '').strip()[:5000]
            setattr(task, field, value)
    db.session.commit()
    return jsonify({'success': True})


@shifts_bp.route('/shifts/tasks/<int:task_id>', methods=['DELETE'])
@login_required
@crew_required
def delete_shift_task(task_id):
    task = ShiftTask.query.get_or_404(task_id)
    if task.created_by != current_user.username and not current_user.is_admin:
        return jsonify({'error': 'Permission denied'}), 403
    db.session.delete(task)
    db.session.commit()
    return jsonify({'success': True})


# --- Swaps -----------------------------------------------------------------
# Offer → claim → admin approves.  The rules live in services/shift_swaps.py.

from models import ShiftSwap                                      # noqa: E402
from services import shift_swaps as swaps                         # noqa: E402
from services.shift_notifications import (                        # noqa: E402
    notify_swap_offered, notify_swap_claimed, notify_swap_decided)


@shifts_bp.errorhandler(swaps.SwapError)
def _swap_error(err):
    return jsonify({'error': err.message, **err.extra}), err.status


def _swap_or_404(swap_id) -> ShiftSwap:
    swap = db.session.get(ShiftSwap, swap_id)
    if not swap:
        raise swaps.SwapError('Swap not found', 404)
    return swap


@shifts_bp.route('/api/shifts/swaps', methods=['GET'])
@login_required
@crew_required
def list_swaps():
    """Open offers I can take, my own offers/claims, and (admins) swaps to approve."""
    swaps.expire_started()
    mine = (ShiftSwap.query.filter(ShiftSwap.status.in_(swaps.ACTIVE),
                                   db.or_(ShiftSwap.offered_by_id == current_user.id,
                                          ShiftSwap.claimed_by_id == current_user.id)).all())
    return jsonify({
        'open': [swaps.serialize(s) for s in swaps.open_offers_for(current_user)],
        'mine': [swaps.serialize(s) for s in mine],
        'to_approve': [swaps.serialize(s) for s in swaps.awaiting_approval()]
                      if swaps.is_shift_admin(current_user) else [],
    })


@shifts_bp.route('/shifts/assignment/<int:assignment_id>/swap-candidates', methods=['GET'])
@login_required
@crew_required
def swap_candidates(assignment_id):
    a = ShiftAssignment.query.get_or_404(assignment_id)
    if a.user_id != current_user.id and not current_user.is_admin:
        return jsonify({'error': 'Permission denied'}), 403
    return jsonify({'people': swaps.eligible_people(a)})


@shifts_bp.route('/shifts/assignment/<int:assignment_id>/swap', methods=['POST'])
@login_required
@crew_required
def offer_swap(assignment_id):
    a = ShiftAssignment.query.get_or_404(assignment_id)
    data = request.get_json(silent=True) or {}
    to_ids = data.get('to_user_ids') or []
    if not isinstance(to_ids, list):
        raise swaps.SwapError('to_user_ids must be a list')
    swap = swaps.create_offer(a, current_user, to_ids, str(data.get('note') or ''))
    notify_swap_offered(swap)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})


@shifts_bp.route('/shifts/swaps/<int:swap_id>/claim', methods=['POST'])
@login_required
@crew_required
def claim_swap(swap_id):
    swap = swaps.claim(_swap_or_404(swap_id), current_user)
    notify_swap_claimed(swap)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})


@shifts_bp.route('/shifts/swaps/<int:swap_id>/withdraw', methods=['POST'])
@login_required
@crew_required
def withdraw_swap_claim(swap_id):
    swap = swaps.withdraw_claim(_swap_or_404(swap_id), current_user)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})


@shifts_bp.route('/shifts/swaps/<int:swap_id>/cancel', methods=['POST'])
@login_required
@crew_required
def cancel_swap(swap_id):
    swap = swaps.cancel(_swap_or_404(swap_id), current_user)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})


@shifts_bp.route('/shifts/swaps/<int:swap_id>/approve', methods=['POST'])
@login_required
@crew_required
def approve_swap(swap_id):
    force = bool((request.get_json(silent=True) or {}).get('force'))
    swap = swaps.approve(_swap_or_404(swap_id), current_user, force=force)
    notify_swap_decided(swap)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})


@shifts_bp.route('/shifts/swaps/<int:swap_id>/reject', methods=['POST'])
@login_required
@crew_required
def reject_swap(swap_id):
    swap = swaps.reject(_swap_or_404(swap_id), current_user)
    notify_swap_decided(swap)
    return jsonify({'success': True, 'swap': swaps.serialize(swap)})
