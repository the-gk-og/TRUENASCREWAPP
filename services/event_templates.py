"""
services/event_templates.py
===========================
Event templates ("School concert", "Battle of the Bands"): the reusable parts of an event,
kept as plain data so they can be laid onto any new date.

``snapshot(event, parts)`` reads an event into a dict; ``apply(data, event)`` adds it to another
event.  Every time is stored as whole minutes from the event's start (``event_date``), so applying
it to an event that starts on another day moves everything with it.  Duplicating an event uses
the same two functions (schedule + running order), so there is one copy path.

Parts
-----
details        description, location, cast notes, length, all-day (used to fill the new-event form)
schedule       schedule items and labeled times (Bump-in, Show 1 ...)
running_order  acts and songs: lengths, kinds, performers, equipment, notes (not the actual times)
shifts         the crew roles needed: role, times, required skills.  Without ``people`` each one
               becomes an open shift for the roster; with it the same people are asked again
               (as pending, no emails sent).
picklist       pick list lines with quantities and hold windows, plus allocated units and kits
tasks          event tasks with relative due dates (linked to their shift if shifts are kept)
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from extensions import db
from models import (Event, EventSchedule, EventTime, Shift, ShiftAssignment, CrewAssignment,
                    PickListItem, PickListUnit, EquipmentUnit, Equipment, EventTask, User, EventTemplate)
from services import running_order
from services.event_times import times_for

PARTS = ('details', 'schedule', 'running_order', 'shifts', 'picklist', 'tasks')
PART_LABELS = {
    'details': 'Description and location',
    'schedule': 'Schedule and labeled times',
    'running_order': 'Running order (acts and songs)',
    'shifts': 'Crew roles and shifts',
    'picklist': 'Pick list and kits',
    'tasks': 'Tasks',
}
UNUSABLE_UNIT = ('retired', 'lost', 'quarantined')


def _off(dt: datetime | None, anchor: datetime) -> int | None:
    return None if dt is None else int((dt - anchor).total_seconds() // 60)


def _at(minutes, anchor: datetime) -> datetime | None:
    return None if minutes is None else anchor + timedelta(minutes=int(minutes))


def clean_parts(parts) -> list[str]:
    return [p for p in PARTS if p in set(parts or ())]


# ---------------------------------------------------------------------------
# Reading an event
# ---------------------------------------------------------------------------

def snapshot(event: Event, parts, people: bool = False) -> dict:
    """The chosen parts of ``event`` as JSON-safe data, times relative to its start."""
    a = event.event_date
    parts = clean_parts(parts)
    out: dict = {'version': 1, 'parts': parts, 'title': event.title}
    end = event.event_end_date or (a + timedelta(hours=3))

    if 'details' in parts:
        out['details'] = {'description': event.description or '', 'location': event.location or '',
                          'cast_description': event.cast_description or '',
                          'all_day': bool(event.all_day), 'length': _off(end, a)}
    if 'schedule' in parts:
        out['schedule'] = [{'title': s.title, 'description': s.description, 'at': _off(s.scheduled_time, a)}
                           for s in EventSchedule.query.filter_by(event_id=event.id)
                           .order_by(EventSchedule.scheduled_time).all()]
        out['times'] = [{'label': t.label, 'start': _off(t.start_time, a), 'end': _off(t.end_time, a)}
                        for t in times_for(event)]
    if 'running_order' in parts:
        out['running_order'] = running_order.snapshot(event.id)

    shift_index: dict[int, int] = {}
    if 'shifts' in parts:
        shifts = []
        for s in Shift.query.filter_by(event_id=event.id).order_by(Shift.shift_date, Shift.id).all():
            shift_index[s.id] = len(shifts)
            row = {'title': s.title, 'role': s.role, 'description': s.description,
                   'location': None if (s.location or '') == (event.location or '') else s.location,
                   'positions': max(s.positions_needed or 1, len(s.assignments)),
                   'start': _off(s.shift_date, a), 'end': _off(s.shift_end_date, a),
                   'skills': [r.skill_id for r in getattr(s, 'skill_requirements', [])]}
            if people:
                row['people'] = [{'user_id': x.user_id, 'notes': x.notes or ''}
                                 for x in s.assignments if x.status != 'rejected']
            shifts.append(row)
        out['shifts'] = shifts
        out['people'] = bool(people)
    if 'picklist' in parts:
        out['picklist'] = [{'item_name': p.item_name, 'quantity': p.quantity or 1,
                            'equipment_id': p.equipment_id,
                            'hold_from': _off(p.hold_from, a), 'hold_until': _off(p.hold_until, a),
                            'units': [l.unit_id for l in p.unit_links]}
                           for p in PickListItem.query.filter_by(event_id=event.id).order_by(PickListItem.id).all()]
    if 'tasks' in parts:
        out['tasks'] = [{'title': t.title, 'description': t.description, 'priority': t.priority or 'medium',
                         'due': _off(t.due_date, a), 'shift': shift_index.get(t.shift_id),
                         'user_id': t.assigned_user_id if people else None}
                        for t in EventTask.query.filter_by(event_id=event.id).order_by(EventTask.id).all()]
    return out


# ---------------------------------------------------------------------------
# Laying it onto an event
# ---------------------------------------------------------------------------

def apply(data: dict, event: Event, by: str) -> dict:
    """Add a snapshot's parts to ``event`` (already flushed, so it has an id).  Times are laid
    from ``event.event_date``.  Nothing is committed.  Returns counts of what was added."""
    a = event.event_date
    added = {}

    if data.get('schedule') is not None:
        for s in data['schedule']:
            db.session.add(EventSchedule(event_id=event.id, title=s['title'], description=s.get('description'),
                                         scheduled_time=_at(s['at'], a)))
        added['schedule'] = len(data['schedule'])
    if data.get('times'):
        for t in data['times']:
            db.session.add(EventTime(event_id=event.id, label=t['label'],
                                     start_time=_at(t['start'], a), end_time=_at(t['end'], a)))
        added['times'] = len(data['times'])
    if data.get('running_order') is not None:
        running_order.restore(data['running_order'], event.id)
        added['running_order'] = len(data['running_order'])

    new_shifts: list[Shift] = []
    if data.get('shifts') is not None:
        from services.availability_service import find_conflicts
        from services.training_service import set_shift_requirements, required_skills, missing_skills
        users = {u.id: u for u in User.query.filter(User.id.in_(
            [p['user_id'] for s in data['shifts'] for p in s.get('people') or []] or [0])).all()}
        skipped = []
        for s in data['shifts']:
            start, end = _at(s['start'], a), _at(s['end'], a)
            people = [p for p in s.get('people') or [] if p['user_id'] in users]
            # The same people, but only with the checks a hand-made booking gets: anyone who now
            # clashes or isn't signed off for the role on the new date is left off (and reported),
            # and their place stays open.
            if people:
                needed = required_skills(s.get('role'), extra_ids=s.get('skills') or [])
                keep = []
                for p in people:
                    u = users[p['user_id']]
                    missing = missing_skills(u, needed, start) if needed else []
                    clash = find_conflicts(u.id, start, end)
                    if missing or clash:
                        reason = ('Not signed off: ' + ', '.join(m['name'] for m in missing)) if missing \
                            else 'Has a clash: ' + '; '.join(c['title'] for c in clash)
                        skipped.append({'user_id': u.id, 'name': u.shown_name, 'role': s.get('role') or '',
                                        'reason': reason, 'event_id': event.id})
                    else:
                        keep.append(p)
                open_places = len(people) - len(keep)
                people = keep
            else:
                open_places = max(1, min(int(s.get('positions') or 1), 50))
            # One shift for the people kept; one open shift per position nobody fills, ready to be
            # filled on the roster (an open shift closes once someone is put on it).
            plan = ([False] if people else []) + [True] * open_places
            made = []
            for is_open in plan:
                shift = Shift(event_id=event.id, title=s.get('title') or s.get('role') or 'Crew', role=s.get('role'),
                              description=s.get('description'), location=s.get('location') or event.location,
                              positions_needed=1, is_open=is_open,
                              shift_date=start, shift_end_date=end, created_by=by)
                db.session.add(shift)
                db.session.flush()
                if s.get('skills'):
                    set_shift_requirements(shift, s['skills'])
                made.append(shift)
            for p in people:
                u = users[p['user_id']]
                db.session.add(ShiftAssignment(shift_id=made[0].id, user_id=u.id, status='pending',
                                               assigned_by=by, notes=p.get('notes') or ''))
                db.session.flush()
                if not CrewAssignment.query.filter_by(event_id=event.id, crew_member=u.username).first():
                    db.session.add(CrewAssignment(event_id=event.id, crew_member=u.username,
                                                  role=s.get('role') or 'Crew Member', assigned_via='webapp'))
                    db.session.flush()
            new_shifts.append(made[0])
        added['shifts'] = len(new_shifts)
        if skipped:
            added['skipped'] = skipped

    if data.get('picklist') is not None:
        eq_ids = {p['equipment_id'] for p in data['picklist'] if p.get('equipment_id')}
        known = {e.id for e in Equipment.query.filter(Equipment.id.in_(eq_ids or [0])).all()}
        for p in data['picklist']:
            eq = p.get('equipment_id') if p.get('equipment_id') in known else None
            item = PickListItem(event_id=event.id, item_name=p['item_name'], quantity=p.get('quantity') or 1,
                                equipment_id=eq, added_by=by,
                                hold_from=_at(p.get('hold_from'), a), hold_until=_at(p.get('hold_until'), a))
            db.session.add(item)
            db.session.flush()
            for uid in p.get('units') or []:
                unit = db.session.get(EquipmentUnit, uid)
                if unit and eq and unit.equipment_id == eq and unit.status not in UNUSABLE_UNIT:
                    db.session.add(PickListUnit(pick_list_item_id=item.id, unit_id=unit.id, assigned_by=by))
        added['picklist'] = len(data['picklist'])

    if data.get('tasks') is not None:
        valid_users = {u.id for u in User.query.filter(User.id.in_(
            [t['user_id'] for t in data['tasks'] if t.get('user_id')] or [0])).all()}
        for t in data['tasks']:
            i = t.get('shift')
            shift = new_shifts[i] if isinstance(i, int) and 0 <= i < len(new_shifts) else None
            db.session.add(EventTask(event_id=event.id, shift_id=shift.id if shift else None,
                                     assigned_user_id=t.get('user_id') if t.get('user_id') in valid_users else None,
                                     title=t['title'], description=t.get('description'),
                                     priority=t.get('priority') or 'medium', due_date=_at(t.get('due'), a),
                                     created_by=by))
        added['tasks'] = len(data['tasks'])
    db.session.flush()
    return added


def copy_event_parts(src: Event, dst: Event, parts, by: str, people: bool = False) -> dict:
    """Copy parts of one event onto another (times move with ``dst``'s start)."""
    return apply(snapshot(src, parts, people=people), dst, by)


# ---------------------------------------------------------------------------
# Stored templates
# ---------------------------------------------------------------------------

def load(t: EventTemplate) -> dict:
    try:
        data = json.loads(t.data or '{}')
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def summary(t: EventTemplate) -> dict:
    """What the list page and the new-event form need to know about a template."""
    d = load(t)
    counts = {k: len(d[k]) for k in ('schedule', 'times', 'running_order', 'shifts', 'picklist', 'tasks')
              if isinstance(d.get(k), list)}
    return {'id': t.id, 'name': t.name, 'parts': d.get('parts', []),
            'part_labels': [PART_LABELS[p] for p in d.get('parts', []) if p in PART_LABELS],
            'people': bool(d.get('people')), 'counts': counts, 'title': d.get('title') or '',
            'details': d.get('details'), 'created_by': t.created_by or '',
            'updated_at': _venue(t.updated_at or t.created_at)}


def _venue(utc: datetime | None) -> str:
    """A stored UTC timestamp (datetime.utcnow) as venue wall-clock time, the way every other
    time in ShowWise is shown (the process runs on SHOWWISE_TIMEZONE, see venue_time.py)."""
    if not utc:
        return ''
    from datetime import timezone
    return utc.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None).isoformat(timespec='minutes')
