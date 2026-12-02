"""routes/picklist.py — Pick list item management."""

from datetime import datetime
from flask import Blueprint, render_template, request, jsonify
from flask_login import login_required, current_user
from extensions import db
from models import Event, PickListItem, PickListUnit, Equipment, EquipmentUnit, HiredEquipment, UnitCheckout
from decorators import crew_required
from services.gear_bookings import line_window

picklist_bp = Blueprint('picklist', __name__)


def _event_is_archived(event, now=None):
    """An event's pick list is archived once the event has finished.

    Uses the end date when there is one, otherwise the start date. All-day
    events stay current until the end of that day. Times in this app are
    naive local time, so datetime.now() is the right comparison.
    """
    now = now or datetime.now()
    ref = event.event_end_date or event.event_date
    if ref is None:
        return False
    if event.all_day:
        return ref.date() < now.date()
    return ref < now


def _split_events(now=None):
    """Return (current, archived). Current: soonest first. Archived: newest first."""
    now = now or datetime.now()
    events = Event.query.order_by(Event.event_date.asc()).all()
    current  = [e for e in events if not _event_is_archived(e, now)]
    archived = [e for e in events if _event_is_archived(e, now)]
    archived.sort(key=lambda e: e.event_date, reverse=True)
    return current, archived


def _event_summary(event, archived):
    return {
        'id':       event.id,
        'title':    event.title,
        'date':     event.event_date.strftime('%d %b %Y, %H:%M'),
        'date_short': event.event_date.strftime('%d %b %Y'),
        'location': event.location or '',
        'archived': archived,
    }


@picklist_bp.route('/picklist')
@login_required
@crew_required
def picklist():
    event_id = request.args.get('event_id', type=int)
    event    = Event.query.get(event_id) if event_id else None
    items    = PickListItem.query.filter_by(event_id=event_id).order_by(PickListItem.id).all() if event_id \
               else PickListItem.query.filter_by(event_id=None).order_by(PickListItem.id).all()

    current_events, archived_events = _split_events()

    # Add-item dropdowns only offer current events (plus the one being viewed, even if archived)
    events = list(current_events)
    if event and event not in events:
        events.append(event)

    all_equipment   = Equipment.query.all()
    hired_equipment = HiredEquipment.query.filter_by(is_returned=False).order_by(HiredEquipment.return_date).all()

    # Units that can be allocated, for each item type on this list that tracks units
    unit_options = {}
    for it in items:
        if it.equipment and it.equipment.is_individual and it.equipment_id not in unit_options:
            unit_options[it.equipment_id] = [u.to_dict() for u in it.equipment.units]

    archived = bool(event and _event_is_archived(event))
    from services.gear_bookings import event_gear_warnings
    gear = event_gear_warnings(event) if event and not archived else None

    return render_template(
        'crew/picklist.html',
        gear=gear,
        holds={it.id: {'from': it.hold_from.isoformat(timespec='minutes') if it.hold_from else '',
                       'until': it.hold_until.isoformat(timespec='minutes') if it.hold_until else ''}
               for it in items},
        items=items,
        events=events,
        current_events=current_events,
        archived_events=archived_events,
        current_event=event,
        current_event_archived=archived,
        all_equipment=all_equipment,
        all_equipment_json=[e.to_dict() for e in all_equipment],
        equipment_json=[e.to_dict() for e in all_equipment],
        hired_equipment=hired_equipment,
        hired_json=[{'id': h.id, 'name': h.name,
                     'label': f"{h.name} — {h.supplier or 'supplier unknown'}"
                              + (f" (back {h.return_date.strftime('%d %b')})" if h.return_date else '')}
                    for h in hired_equipment],
        events_json=[{'id': e.id, 'label': f"{e.title} · {e.event_date.strftime('%d %b')}"} for e in events],
        unit_options=unit_options,
        item_units={it.id: [_unit_chip(u, it.event_id) for u in it.units] for it in items},
    )


def _unit_chip(unit, event_id=None):
    """out: the unit has been scanned out to this line's event and not returned yet."""
    co = unit.open_checkout
    return {'id': unit.id, 'asset_tag': unit.asset_tag,
            'out': bool(co and event_id and co.event_id == event_id)}


@picklist_bp.route('/picklist/search')
@login_required
@crew_required
def search_picklists():
    """Search pick lists by event title, location, date or item name.

    Current events come first (soonest first), then archived ones (newest first).
    """
    q = (request.args.get('q') or '').strip().lower()
    current_events, archived_events = _split_events()
    if not q:
        return jsonify({'results': [_event_summary(e, False) for e in current_events] +
                                   [_event_summary(e, True)  for e in archived_events]})

    # event_id -> lower-cased item names, in one query
    names = {}
    for ev_id, name in db.session.query(PickListItem.event_id, PickListItem.item_name).all():
        names.setdefault(ev_id, []).append((name or '').lower())

    def matches(e):
        hay = ' '.join([
            (e.title or '').lower(),
            (e.location or '').lower(),
            e.event_date.strftime('%d %b %Y %B %Y %Y-%m-%d').lower(),
        ])
        if all(tok in hay for tok in q.split()):
            return True
        return any(q in n for n in names.get(e.id, []))

    results  = [_event_summary(e, False) for e in current_events  if matches(e)]
    results += [_event_summary(e, True)  for e in archived_events if matches(e)]
    return jsonify({'results': results})


@picklist_bp.route('/picklist/state')
@login_required
@crew_required
def picklist_state():
    """Lightweight snapshot of one list, polled by the page so everyone sees live changes."""
    event_id = request.args.get('event_id', type=int)
    rows = PickListItem.query.filter_by(event_id=event_id).with_entities(
        PickListItem.id, PickListItem.is_checked).all()
    units = {}
    out_ids = {u for (u,) in db.session.query(UnitCheckout.unit_id).filter(
        UnitCheckout.event_id == event_id, UnitCheckout.returned_at.is_(None))} if event_id else set()
    if rows:
        for item_id, unit_id, tag in db.session.query(
                PickListUnit.pick_list_item_id, EquipmentUnit.id, EquipmentUnit.asset_tag
        ).join(EquipmentUnit, EquipmentUnit.id == PickListUnit.unit_id).filter(
                PickListUnit.pick_list_item_id.in_([r[0] for r in rows])
        ).order_by(PickListUnit.id).all():
            units.setdefault(item_id, []).append({'id': unit_id, 'asset_tag': tag,
                                                  'out': unit_id in out_ids})
    resp = jsonify({'items': [{'id': i, 'checked': bool(c), 'units': units.get(i, [])}
                              for i, c in rows]})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


MAX_LINE_QTY = 10000


def clean_line_quantity(value):
    """A pick list quantity: a whole number from 1 to MAX_LINE_QTY, else ValueError."""
    if isinstance(value, bool):
        raise ValueError('Quantity must be a whole number')
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError('Quantity must be a whole number')
        value = int(value)
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError('Quantity must be a whole number')
    if not 1 <= n <= MAX_LINE_QTY:
        raise ValueError(f'Quantity must be between 1 and {MAX_LINE_QTY}')
    return n


@picklist_bp.route('/picklist/add', methods=['POST'])
@login_required
@crew_required
def add_picklist_item():
    data         = request.get_json(silent=True) or {}
    try:
        qty = clean_line_quantity(data.get('quantity', 1))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    event_id = data.get('event_id') or None
    if event_id is not None:
        try:
            event_id = int(event_id)
        except (TypeError, ValueError):
            return jsonify({'error': 'Unknown event'}), 400
        if db.session.get(Event, event_id) is None:
            return jsonify({'error': 'That event no longer exists'}), 404
    equipment_id = data.get('equipment_id')
    if equipment_id:
        eq = db.session.get(Equipment, int(equipment_id)) if str(equipment_id).isdigit() else None
        if not eq:
            return jsonify({'error': 'Equipment not found'}), 404
        item = PickListItem(item_name=eq.name, quantity=qty,
                            added_by=current_user.username, event_id=event_id,
                            equipment_id=eq.id)
    else:
        name = (data.get('item_name') or '').strip()[:200]
        if not name:
            return jsonify({'error': 'Say what the item is'}), 400
        item = PickListItem(item_name=name, quantity=qty,
                            added_by=current_user.username, event_id=event_id)
    db.session.add(item)
    db.session.commit()
    return jsonify({'success': True, 'id': item.id})


@picklist_bp.route('/picklist/toggle/<int:id>', methods=['POST'])
@login_required
@crew_required
def toggle_picklist_item(id):
    item = PickListItem.query.get_or_404(id)
    data = request.get_json(silent=True) or {}
    if 'checked' in data:
        # Explicit state: two people tapping at once can't undo each other
        item.is_checked = bool(data['checked'])
    else:
        item.is_checked = not item.is_checked
    db.session.commit()
    return jsonify({'success': True, 'is_checked': item.is_checked})


@picklist_bp.route('/picklist/delete/<int:id>', methods=['DELETE'])
@login_required
@crew_required
def delete_picklist_item(id):
    item = PickListItem.query.get_or_404(id)
    db.session.delete(item)
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Which physical units are allocated to a pick list line
# ---------------------------------------------------------------------------

@picklist_bp.route('/picklist/<int:item_id>/units', methods=['POST'])
@login_required
@crew_required
def assign_unit(item_id):
    """Allocate one unit to a pick list line. Body: {unit_id} or {asset_tag}
    (so a scanned/typed tag works), plus force=true to override a clash."""
    item = PickListItem.query.get_or_404(item_id)
    data = request.get_json(silent=True) or {}
    if not item.equipment_id:
        return jsonify({'error': 'This line is not linked to an equipment item'}), 400

    unit = None
    if data.get('unit_id'):
        unit = db.session.get(EquipmentUnit, int(data['unit_id']))
    elif data.get('asset_tag'):
        from routes.equipment import _unit_by_tag
        unit = _unit_by_tag(data['asset_tag'])
    if not unit:
        return jsonify({'error': 'Unit not found'}), 404
    if unit.equipment_id != item.equipment_id:
        return jsonify({'error': f'{unit.asset_tag} is a {unit.equipment.name}, '
                                 f'not a {item.equipment.name}'}), 400
    if any(l.unit_id == unit.id for l in item.unit_links):
        return jsonify({'error': f'{unit.asset_tag} is already on this line'}), 409
    from services.gear_bookings import line_qty
    if len(item.unit_links) >= line_qty(item):
        return jsonify({'error': f'This line is for {line_qty(item)}; '
                                 'remove a unit or raise the quantity first'}), 400

    force = bool(data.get('force'))
    if unit.status == 'quarantined':
        q = unit.open_quarantine
        why = f': {q.reason}' if q and q.reason else ''
        return jsonify({'error': f'{unit.asset_tag} is out of use{why}',
                        'conflict': 'quarantined', 'can_force': False}), 409
    if unit.status in ('retired', 'lost') or (unit.status == 'repair' and not force):
        return jsonify({'error': f'{unit.asset_tag} is marked {unit.status}',
                        'conflict': 'status', 'can_force': unit.status == 'repair'}), 409
    # Only events whose time overlaps this one clash: reserving a unit for next
    # month while it's on this week's show is fine.
    clashes = [a for a in unit.allocations() if a['pick_list_item_id'] != item.id]
    if item.event is not None:
        from services.gear_bookings import unit_reserved_elsewhere
        overlapping = {e.id for e in unit_reserved_elsewhere(unit, item.event, line_window(item))}
        clashes = [a for a in clashes if a['event_id'] is None or a['event_id'] in overlapping]
    if clashes and not force:
        where = ', '.join(a['event_title'] for a in clashes)
        return jsonify({'error': f'{unit.asset_tag} is already allocated to {where}',
                        'conflict': 'allocated', 'can_force': True,
                        'allocations': clashes}), 409

    db.session.add(PickListUnit(pick_list_item_id=item.id, unit_id=unit.id,
                                assigned_by=current_user.username))
    db.session.commit()
    return jsonify({'success': True, 'units': [_unit_chip(u, item.event_id) for u in item.units]})


@picklist_bp.route('/picklist/<int:item_id>/units/<int:unit_id>', methods=['DELETE'])
@login_required
@crew_required
def unassign_unit(item_id, unit_id):
    item = PickListItem.query.get_or_404(item_id)
    link = PickListUnit.query.filter_by(pick_list_item_id=item.id, unit_id=unit_id).first_or_404()
    db.session.delete(link)
    db.session.commit()
    return jsonify({'success': True, 'units': [_unit_chip(u, item.event_id) for u in item.units]})


# ---------------------------------------------------------------------------
# Reservation windows and double-booking warnings
# ---------------------------------------------------------------------------

def _parse_dt(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f'"{value}" is not a date and time')


@picklist_bp.route('/picklist/<int:item_id>/hold', methods=['POST'])
@login_required
@crew_required
def set_hold(item_id):
    """Hold this line's gear from/until other times than the event's own (blank = the event's)."""
    item = PickListItem.query.get_or_404(item_id)
    if item.event_id is None:
        return jsonify({'error': 'Only lines on an event can be held for dates'}), 400
    data = request.get_json(silent=True) or {}
    try:
        start, end = _parse_dt(data.get('hold_from')), _parse_dt(data.get('hold_until'))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if start and end and end < start:
        return jsonify({'error': 'The hold has to end after it starts'}), 400
    item.hold_from, item.hold_until = start, end
    db.session.commit()
    win = line_window(item)
    return jsonify({'success': True, 'hold_from': start.isoformat(timespec='minutes') if start else '',
                    'hold_until': end.isoformat(timespec='minutes') if end else '',
                    'window': [win[0].isoformat(timespec='minutes'), win[1].isoformat(timespec='minutes')]})


@picklist_bp.route('/picklist/warnings')
@login_required
@crew_required
def picklist_warnings():
    """Double-booking warnings for one event's pick list."""
    from services.gear_bookings import event_gear_warnings
    event = Event.query.get_or_404(request.args.get('event_id', type=int) or 0)
    report = event_gear_warnings(event)
    report['types'] = [{k: v for k, v in t.items()} for t in report['types']]
    report['by_line'] = {str(k): v for k, v in report['by_line'].items()}
    return jsonify(report)
