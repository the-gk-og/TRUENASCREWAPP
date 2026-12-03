"""routes/unit_tracking.py — scanning units out to events and back, and per-unit
maintenance history (repairs, inspections, PAT tests) with due dates.

Check-outs are explicit records (UnitCheckout): who scanned the unit out, to
which event, when, and who scanned it back. A pick list allocation (PickListUnit)
is the plan; a check-out is what actually left the building.
"""

import re
from datetime import date, datetime, timedelta

import os

from flask import (Blueprint, render_template, request, jsonify, abort, send_from_directory, has_request_context,
                   redirect, url_for)
from flask_login import login_required, current_user

from extensions import db
from services.training_service import equipment_skill_warnings
from models import (Equipment, EquipmentUnit, Event, PickListItem, PickListUnit,
                    UnitCheckout, UnitMaintenance, UnitQuarantine, BulkCheckout,
                    FaultReport, FaultPhoto, FAULT_CATEGORIES, FAULT_SEVERITIES, User,
                    UNIT_STATUSES, UNIT_STATUS_LABELS, QUARANTINE_OUTCOMES,
                    MAINTENANCE_KINDS, MAINTENANCE_LABELS, MAINTENANCE_RESULTS,
                    latest_due_by_kind, due_state)
from decorators import crew_required

unit_tracking_bp = Blueprint('unit_tracking', __name__)

_UNIT_URL = re.compile(r'/equipment/unit/(\d+)')
_ITEM_URL = re.compile(r'/equipment/(\d+)(?:/view)?(?:[/?#]|$)')
_SHELF_URL = re.compile(r'/consumables/(\d+)(?:[/?#]|$)')
_URL_HOST = re.compile(r'^[a-z][a-z0-9+.\-]*://([^/?#]+)', re.I)
LABEL_HOSTS_KEY = 'labels.hosts'


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _host_of(url):
    m = _URL_HOST.match((url or '').strip())
    return m.group(1).lower() if m else None


def public_base_url():
    """The address printed into QR labels: SHOWWISE_PUBLIC_URL when it is set (so labels printed
    from an internal address still open on a phone), else the address this page was opened on."""
    return (os.environ.get('SHOWWISE_PUBLIC_URL') or request.url_root or '').strip().rstrip('/')


def known_label_hosts():
    """Hosts whose QR labels are ours: this one, the public address, and every host labels
    were printed from."""
    from services.settings_service import get_setting
    hosts = {request.host.lower()} if has_request_context() else set()
    pub = _host_of(os.environ.get('SHOWWISE_PUBLIC_URL'))
    if pub:
        hosts.add(pub)
    try:
        hosts |= {h.lower() for h in (get_setting(LABEL_HOSTS_KEY, []) or []) if isinstance(h, str)}
    except Exception:                        # noqa: BLE001 (a settings hiccup must not stop scanning)
        pass
    return hosts


def remember_label_host(base_url):
    """Labels were printed for base_url: scans of them are ours from now on."""
    from services.settings_service import get_setting, set_setting
    host = _host_of(base_url)
    if not host:
        return
    hosts = list(get_setting(LABEL_HOSTS_KEY, []) or [])
    if host not in hosts:
        set_setting(LABEL_HOSTS_KEY, (hosts + [host])[-20:], 'labels')


def resolve_code(code):
    """What a scanned or typed code points at: ('unit', EquipmentUnit), ('type', Equipment)
    for a group label, ('consumable', Consumable) for a shelf label, or (None, error message)."""
    from routes.equipment import _unit_by_tag
    code = (code or '').strip()
    if not code:
        return None, 'Nothing scanned'
    host = _host_of(code)
    if host and host not in known_label_hosts():
        # Another ShowWise site's sticker on a borrowed item: its ids mean nothing here
        return None, (f'That label is from another site ({host}), not this ShowWise. '
                      'Scan the item’s own label from here, or type its code')
    m = _SHELF_URL.search(code)
    if m:
        from models import Consumable
        c = db.session.get(Consumable, int(m.group(1)))
        return ('consumable', c) if c else (None, 'That shelf item no longer exists')
    m = _UNIT_URL.search(code)
    if m:
        unit = db.session.get(EquipmentUnit, int(m.group(1)))
        return ('unit', unit) if unit else (None, 'That item no longer exists')
    unit = _unit_by_tag(code)
    if unit:
        return 'unit', unit
    m = _ITEM_URL.search(code)
    item = (db.session.get(Equipment, int(m.group(1))) if m else
            Equipment.query.filter(db.func.lower(Equipment.barcode) == code.lower()).first())
    if item:
        return 'type', item
    return None, f'Nothing matches "{code}"'


def resolve_scan(code):
    """(unit, None) for an item label / asset tag, else (None, error message)."""
    kind, hit = resolve_code(code)
    if kind == 'unit':
        return hit, None
    if kind == 'type':
        return None, f'That is the group label for {hit.name}'
    if kind == 'consumable':
        return None, f'That is the shelf label for {hit.name}'
    return None, hit


def consumable_brief(c):
    from flask import url_for
    return {'id': c.id, 'name': c.name, 'unit': c.unit or 'each', 'quantity': c.quantity,
            'is_low': c.is_low, 'location': c.location or '',
            'url': url_for('consumables.consumable_detail', cid=c.id)}


def _unit_choice(unit, event=None):
    """A unit as offered in the "which one?" list after scanning a group label."""
    co = unit.open_checkout
    d = _unit_brief(unit)
    d['serial_number'] = unit.serial_number or ''
    d['out_event_id'] = co.event_id if co else None
    d['out_event_title'] = co.event.title if co and co.event else ''
    d['out_here'] = bool(co and event and co.event_id == event.id)
    d['allocated_here'] = bool(event and any(
        l.pick_list_item.event_id == event.id for l in unit.pick_links))
    return d


def quarantine_unit(unit, reason, event=None, photo=None):
    """Pull a unit out of use. Returns the new (or already open) UnitQuarantine."""
    existing = unit.open_quarantine
    if existing:
        return existing
    q = UnitQuarantine(unit_id=unit.id, reason=reason.strip(), photo=photo,
                       event_id=event.id if event else None,
                       quarantined_by=current_user.username, quarantined_at=_now())
    unit.quarantines.insert(0, q)
    unit.status = 'quarantined'
    return q


def open_quarantines(equipment_id=None):
    """Items waiting in quarantine, longest wait first."""
    q = UnitQuarantine.query.filter(UnitQuarantine.released_at.is_(None))
    if equipment_id:
        q = q.join(EquipmentUnit, EquipmentUnit.id == UnitQuarantine.unit_id) \
             .filter(EquipmentUnit.equipment_id == equipment_id)
    return [r.to_dict() for r in q.order_by(UnitQuarantine.quarantined_at.asc()).all()]


def _unit_brief(unit):
    return {
        'id':             unit.id,
        'asset_tag':      unit.asset_tag,
        'equipment_id':   unit.equipment_id,
        'equipment_name': unit.equipment.name if unit.equipment else '',
        'status':         unit.status or 'available',
        'status_label':   UNIT_STATUS_LABELS.get(unit.status or 'available', unit.status),
    }


def _event_brief(ev):
    from routes.picklist import _event_is_archived
    return {
        'id':       ev.id,
        'title':    ev.title,
        'date':     ev.event_date.strftime('%d %b %Y') if ev.event_date else '',
        'location': ev.location or '',
        'archived': _event_is_archived(ev),
    }


def _now():
    return datetime.now()       # naive local time, like the rest of the app


def utc_to_venue(dt):
    """A naive UTC time (the created_at columns) as naive venue-local time, like the rest."""
    from datetime import timezone
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def _close(co, note=None):
    co.returned_at = _now()
    co.returned_by = current_user.username
    if note:
        co.notes = f'{co.notes}\n{note}' if co.notes else note


def _picklist_check(unit, event):
    """Compare a unit against the event's pick list. Allocates the unit to a
    matching line with room. Returns (warnings, info, id of the line it was allocated to)."""
    from services.gear_bookings import line_qty
    lines = PickListItem.query.filter_by(event_id=event.id, equipment_id=unit.equipment_id) \
                              .order_by(PickListItem.id).all()
    if any(l.unit_id == unit.id for line in lines for l in line.unit_links):
        return [], None, None
    name = unit.equipment.name if unit.equipment else 'item'
    if not lines:
        return [{'code': 'not_on_picklist',
                 'message': f'{name} is not on the pick list for {event.title}'}], None, None
    for line in lines:
        if len(line.unit_links) < line_qty(line):
            db.session.add(PickListUnit(pick_list_item_id=line.id, unit_id=unit.id,
                                        assigned_by=current_user.username))
            return [], f'Added {unit.asset_tag} to the pick list', line.id
    need = sum(line_qty(l) for l in lines)
    return [{'code': 'not_allocated',
             'message': f'The pick list only needs {need} × {name}, and {unit.asset_tag} '
                        'is not one of the units allocated'}], None, None


def _drop_allocation(co):
    """Take back the pick list allocation a check-out made (its scan is being undone)."""
    if not co.allocated_line_id:
        return
    link = PickListUnit.query.filter_by(pick_list_item_id=co.allocated_line_id, unit_id=co.unit_id).first()
    if link:
        db.session.delete(link)


def _reopen_moved_from(co):
    """Undoing a forced move: the unit goes back to being out on the event it was moved off."""
    if not co.moved_from_id:
        return None
    prev = db.session.get(UnitCheckout, co.moved_from_id)
    if prev is None or prev.returned_at is None or prev.event_id is None:
        return None
    prev.returned_at = None
    prev.returned_by = None
    note = f'Moved to {co.title} by '
    prev.notes = '\n'.join(l for l in (prev.notes or '').split('\n') if not l.startswith(note)) or None
    return prev


# ---------------------------------------------------------------------------
# Check-out / return page
# ---------------------------------------------------------------------------

@unit_tracking_bp.route('/equipment/checkout')
@login_required
@crew_required
def checkout_page():
    from routes.picklist import _split_events
    current, archived = _split_events()
    event_id = request.args.get('event_id', type=int)
    event = db.session.get(Event, event_id) if event_id else None
    # Nobody should have to pick an event in the middle of a bump-in: open on today's
    # event, else the one already under way, else the next one coming up.
    auto_picked = False
    if event is None and not request.args.get('choose'):
        today = _now().date()
        on = lambda e: e.event_date.date() if e.event_date else None
        todays  = [e for e in current if on(e) == today] or [e for e in archived if on(e) == today]
        started = [e for e in current if on(e) and on(e) < today]
        open_ids = set(_open_counts())
        just_done = [e for e in archived if e.id in open_ids and on(e) and (today - on(e)).days <= 2]
        picks = todays or started[-1:] or just_done or current
        if picks:
            event, auto_picked = picks[0], True
    # Events that still have units out, even if they've finished
    counts = _open_counts()
    stale = [e for e in archived if counts.get(e.id)]
    return render_template(
        'crew/unit_checkout.html',
        event=_event_brief(event) if event else None,
        events=[_event_brief(e) for e in current],
        stale_events=[_event_brief(e) for e in stale],
        out_counts=counts,
        auto_picked=auto_picked,
    )


def _open_counts():
    """{event_id: how many things are out on it}: tagged items plus counted (bulk) ones."""
    counts = dict(db.session.query(UnitCheckout.event_id, db.func.count(UnitCheckout.id))
                  .filter(UnitCheckout.returned_at.is_(None)).group_by(UnitCheckout.event_id).all())
    for b in BulkCheckout.query.filter(BulkCheckout.returned_at.is_(None)).all():
        if b.event_id:
            counts[b.event_id] = counts.get(b.event_id, 0) + b.outstanding
    return counts


@unit_tracking_bp.route('/equipment/checkout/event/<int:event_id>')
@login_required
@crew_required
def checkout_event_state(event_id):
    """What's out for an event, what came back, and what's planned but not out yet."""
    from services.gear_bookings import line_qty
    ev = Event.query.get_or_404(event_id)
    rows = UnitCheckout.query.filter_by(event_id=ev.id).order_by(UnitCheckout.checked_out_at.desc()).all()
    out      = [c.to_dict() for c in rows if c.returned_at is None]
    returned = [c.to_dict() for c in rows if c.returned_at is not None]
    out_ids  = {c['unit_id'] for c in out}

    expected = []
    lines = PickListItem.query.filter_by(event_id=ev.id).order_by(PickListItem.id).all()
    for line in lines:
        for link in line.unit_links:
            if link.unit_id not in out_ids:
                d = _unit_brief(link.unit)
                co = link.unit.open_checkout
                d['out_elsewhere'] = co.to_dict() if co else None
                expected.append(d)
    # Item types on the pick list with units, but not every unit picked yet
    unallocated = []
    for line in lines:
        if line.equipment_id and line.equipment and line.equipment.units:
            missing = line_qty(line) - len(line.unit_links)
            if missing > 0:
                unallocated.append({'equipment_id': line.equipment_id,
                                    'equipment_name': line.equipment.name, 'missing': missing})
    bulk = BulkCheckout.query.filter_by(event_id=ev.id).order_by(BulkCheckout.checked_out_at.desc()).all()
    # Bulk types on the pick list that haven't gone out in full yet
    bulk_out_by_type = {}
    for b in bulk:
        # what actually went to the show: returned-short stock still counts as having gone out
        bulk_out_by_type[b.equipment_id] = bulk_out_by_type.get(b.equipment_id, 0) + (b.quantity or 0)
    bulk_expected = []
    for line in lines:
        if line.equipment_id and line.equipment and not line.equipment.is_individual:
            taken = bulk_out_by_type.get(line.equipment_id, 0)
            use = min(taken, line_qty(line))
            bulk_out_by_type[line.equipment_id] = taken - use
            if line_qty(line) - use > 0:
                bulk_expected.append({'equipment_id': line.equipment_id,
                                      'equipment_name': line.equipment.name,
                                      'missing': line_qty(line) - use})
    resp = jsonify({'event': _event_brief(ev), 'out': out, 'returned': returned,
                    'expected': expected, 'unallocated': unallocated,
                    'bulk_out': [b.to_dict() for b in bulk if b.returned_at is None],
                    'bulk_returned': [b.to_dict() for b in bulk if b.returned_at is not None],
                    'bulk_expected': bulk_expected})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@unit_tracking_bp.route('/equipment/checkout/scan', methods=['POST'])
@login_required
@crew_required
def checkout_scan():
    """Body: {event_id, code | unit_id, mode: auto|out|return, force, damaged?, reason?}.

    auto: a unit already out to this event is returned, anything else is checked out.
    Scanning a group label answers 409 with conflict=choose_unit (individual types:
    the items to pick from) or conflict=choose_quantity (bulk types: how many are free);
    resend with unit_id, or use /equipment/checkout/bulk.
    Quarantined items never go out. Other problems that need a person to decide
    (in repair/retired/lost, out on another event) answer 409 with needs_confirm;
    resend with force=true. Softer problems (not on the pick list) still check out,
    with warnings. A return with damaged=true quarantines the item (reason required).
    """
    data = request.get_json(silent=True) or {}
    mode = (data.get('mode') or 'auto').lower()
    if mode not in ('auto', 'out', 'return'):
        return jsonify({'error': 'Unknown mode'}), 400
    force = bool(data.get('force'))

    event = db.session.get(Event, int(data['event_id'])) if data.get('event_id') else None

    if data.get('unit_id'):
        unit = db.session.get(EquipmentUnit, int(data['unit_id']))
        err = None if unit else 'Item not found'
    else:
        kind, hit = resolve_code(data.get('code'))
        unit, err = (hit, None) if kind == 'unit' else (None, hit)
        if kind == 'type':
            return _group_label_answer(hit, event, mode)
        if kind == 'consumable':
            return jsonify({'error': f'That is the shelf label for {hit.name}', 'conflict': 'consumable',
                            'consumable': consumable_brief(hit)}), 409
    if not unit:
        return jsonify({'error': err, 'conflict': 'not_found'}), 404
    if unit.is_case:
        # A road case: it and everything packed in it go out / come back together
        from routes.cases import case_scan
        body, status = case_scan(unit, event, mode, force)
        return jsonify(body), status

    co = unit.open_checkout
    if event is None and mode != 'return':
        return jsonify({'error': 'Pick an event first'}), 400
    damaged = bool(data.get('damaged'))
    reason  = (data.get('reason') or '').strip()
    if damaged and not reason:
        return jsonify({'error': 'Say what is wrong with it'}), 400

    # ── Scanned twice in a row? A handheld scanner double-reads, people tap twice ──
    if mode == 'auto' and event is not None and not data.get('force'):
        just = _just_scanned(unit, co, event)
        if just:
            return jsonify(just), 409

    # ── Return ──────────────────────────────────────────────────────────────
    if mode == 'return' or (mode == 'auto' and co and event and co.event_id == event.id):
        if not co:
            return jsonify({'error': f'{unit.asset_tag} is not checked out', 'conflict': 'not_out',
                            'unit': _unit_brief(unit)}), 409
        warnings = []
        if event and co.event_id != event.id:
            warnings.append({'code': 'other_event',
                             'message': f'{unit.asset_tag} was out on {co.title}, not {event.title}'})
        _close(co)
        q = quarantine_unit(unit, reason, event=co.event) if damaged else None
        db.session.commit()
        return jsonify({'success': True, 'action': 'return', 'unit': _unit_brief(unit),
                        'checkout': co.to_dict(), 'warnings': warnings,
                        'quarantine': q.to_dict() if q else None,
                        'message': f'{unit.asset_tag} returned' + (' and taken out of use' if q else '')})

    # ── Check out ───────────────────────────────────────────────────────────
    if co and co.event_id == event.id:
        return jsonify({'error': f'{unit.asset_tag} is already checked out to {event.title}',
                        'conflict': 'already_out', 'unit': _unit_brief(unit)}), 409

    if unit.status == 'quarantined':
        q = unit.open_quarantine
        why = f': {q.reason}' if q and q.reason else ''
        return jsonify({'error': f'{unit.asset_tag} is out of use{why}. It can’t go out until an admin has checked it',
                        'conflict': 'quarantined', 'unit': _unit_brief(unit),
                        'quarantine': q.to_dict() if q else None}), 409

    blockers = []
    if unit.status and unit.status != 'available':
        blockers.append({'code': 'status', 'message': f'{unit.asset_tag} is marked '
                                                      f'{UNIT_STATUS_LABELS.get(unit.status, unit.status).lower()}'})
    if co:
        blockers.append({'code': 'out_elsewhere',
                         'message': f'{unit.asset_tag} is still out on {co.title} '
                                    f'(since {co.checked_out_at.strftime("%d %b %H:%M")}, '
                                    f'by {co.checked_out_by or "unknown"})'})
    if blockers and not force:
        return jsonify({'error': '; '.join(b['message'] for b in blockers),
                        'conflict': blockers[0]['code'], 'needs_confirm': True,
                        'blockers': blockers, 'unit': _unit_brief(unit)}), 409

    if co:
        _close(co, note=f'Moved to {event.title} by {current_user.username}')
    from services.gear_bookings import unit_reserved_elsewhere
    reserved = [{'code': 'reserved_elsewhere',
                 'message': f'{unit.asset_tag} is reserved for {other.title}, which overlaps {event.title}'}
                for other in unit_reserved_elsewhere(unit, event)]
    warnings, info, line_id = _picklist_check(unit, event)
    warnings = blockers + reserved + warnings + equipment_skill_warnings(current_user, unit.equipment)       # overridden blockers stay visible in the result
    if unit.case_link:
        warnings.append({'code': 'in_case', 'message': f'{unit.asset_tag} is packed in case '
                                                       f'{unit.case_link.case.asset_tag}. Scan the case to take it all'})
    new = UnitCheckout(unit_id=unit.id, event_id=event.id, event_title=event.title,
                       checked_out_by=current_user.username, checked_out_at=_now(),
                       moved_from_id=co.id if co else None, allocated_line_id=line_id,
                       notes=('Checked out despite: ' + '; '.join(b['message'] for b in blockers))
                             if blockers else None)
    db.session.add(new)
    db.session.commit()
    return jsonify({'success': True, 'action': 'out', 'unit': _unit_brief(unit),
                    'checkout': new.to_dict(), 'warnings': warnings, 'info': info,
                    'message': f'{unit.asset_tag} checked out to {event.title}'})


@unit_tracking_bp.route('/equipment/checkout/<int:cid>/return', methods=['POST'])
@login_required
@crew_required
def return_checkout(cid):
    """Body (optional): {damaged: true, reason} to quarantine the item as it comes back."""
    co = UnitCheckout.query.get_or_404(cid)
    if co.returned_at is not None:
        return jsonify({'error': 'Already returned'}), 409
    data = request.get_json(silent=True) or {}
    reason = (data.get('reason') or '').strip()
    if data.get('damaged') and not reason:
        return jsonify({'error': 'Say what is wrong with it'}), 400
    _close(co)
    q = quarantine_unit(co.unit, reason, event=co.event) if data.get('damaged') else None
    db.session.commit()
    return jsonify({'success': True, 'checkout': co.to_dict(),
                    'quarantine': q.to_dict() if q else None})


UNDO_WINDOW = timedelta(minutes=10)
DOUBLE_SCAN = timedelta(seconds=20)


def _just_scanned(unit, co, event):
    """A 409 body when this auto-mode scan is probably the same scan twice: the unit went out
    to this event (or came back from it) a few seconds ago. None when it looks deliberate."""
    now = _now()
    if co and co.event_id == event.id and co.checked_out_at and now - co.checked_out_at < DOUBLE_SCAN:
        return {'error': f'{unit.asset_tag} was checked out to {event.title} a moment ago. Scanned twice?',
                'conflict': 'just_out', 'needs_confirm': True, 'unit': _unit_brief(unit),
                'blockers': [{'code': 'just_out', 'message': f'{unit.asset_tag} went out a moment ago'}]}
    last = unit.checkouts[0] if unit.checkouts else None
    if (co is None and last and last.returned_at and last.event_id == event.id
            and now - last.returned_at < DOUBLE_SCAN):
        return {'error': f'{unit.asset_tag} came back from {event.title} a moment ago. Take it out again?',
                'conflict': 'just_back', 'needs_confirm': True, 'unit': _unit_brief(unit),
                'blockers': [{'code': 'just_back', 'message': f'{unit.asset_tag} came back a moment ago'}]}
    return None


@unit_tracking_bp.route('/equipment/checkout/<int:cid>/undo', methods=['POST'])
@login_required
@crew_required
def undo_scan(cid):
    """Take back your own scan, for the wrong item scanned in a hurry.
    Body: {action: 'out' | 'return'}. Only the person who scanned it, within 10 minutes."""
    co = UnitCheckout.query.get_or_404(cid)
    action = (request.get_json(silent=True) or {}).get('action')
    me, cutoff = current_user.username, _now() - UNDO_WINDOW
    tag = co.unit.asset_tag
    if action == 'out':
        if co.returned_at is not None:
            return jsonify({'error': f'{tag} has already come back'}), 409
        if co.checked_out_by != me or co.checked_out_at < cutoff:
            return jsonify({'error': 'Too late to undo that scan. Scan it back in instead'}), 409
        _drop_allocation(co)
        prev = _reopen_moved_from(co)
        db.session.delete(co)
        message = f'{tag} is out on {prev.title} again' if prev else f'{tag} is back in storage'
    elif action == 'return':
        if co.returned_at is None:
            return jsonify({'error': f'{tag} is still out'}), 409
        if co.returned_by != me or co.returned_at < cutoff:
            return jsonify({'error': 'Too late to undo that scan. Scan it out again instead'}), 409
        if co.unit.open_checkout:
            return jsonify({'error': f'{tag} has already gone out again'}), 409
        if co.unit.status == 'quarantined':
            return jsonify({'error': f'{tag} was taken out of use, so it stays returned'}), 409
        if co.event_id is None:
            return jsonify({'error': f'The event {tag} was out on has been deleted'}), 409
        co.returned_at = None
        co.returned_by = None
        message = f'{tag} is out on {co.title} again'
    else:
        return jsonify({'error': 'Unknown action'}), 400
    db.session.commit()
    return jsonify({'success': True, 'message': message})


def _group_label_answer(eq, event, mode='auto'):
    """A group label was scanned on the check-out page: ask which item, or how many.
    For counted gear already out on this event the answer offers to bring it back too
    (scanning a box label again means it is coming back, the same as an item label)."""
    base = {'equipment': {'id': eq.id, 'name': eq.name, 'tracking': eq.tracking_mode}}
    if eq.is_individual:
        units = [_unit_choice(u, event) for u in eq.units if u.status not in ('retired', 'lost')]
        if not units:
            return jsonify({**base, 'error': f'{eq.name} has no items to check out',
                            'conflict': 'not_found'}), 404
        return jsonify({**base, 'error': f'That is the group label for {eq.name}. Which one?',
                        'conflict': 'choose_unit', 'units': units}), 409
    out_total = sum(b.outstanding for b in eq.bulk_checkouts if b.returned_at is None)
    out_here  = sum(b.outstanding for b in eq.bulk_checkouts
                    if b.returned_at is None and event and b.event_id == event.id)
    # Bringing back with no event chosen: anything of this type that is out, anywhere
    out_any = out_here if event else out_total
    suggest = 'return' if (mode == 'return' or out_here) else 'out'
    return jsonify({**base, 'error': f'How many {eq.name}?', 'conflict': 'choose_quantity',
                    'owned': eq.owned, 'available': max(0, eq.owned - out_total),
                    'out_here': out_here, 'can_return': out_any, 'suggest': suggest}), 409


# ---------------------------------------------------------------------------
# Bulk (count-only) types: check out and return by number
# ---------------------------------------------------------------------------

def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@unit_tracking_bp.route('/equipment/checkout/bulk', methods=['POST'])
@login_required
@crew_required
def bulk_checkout():
    """Body: {event_id, equipment_id, quantity, force?}. Taking more than is in
    storage answers 409 with needs_confirm (stock counts drift); resend with force."""
    data  = request.get_json(silent=True) or {}
    eq    = db.session.get(Equipment, _int(data.get('equipment_id'), 0))
    event = db.session.get(Event, _int(data.get('event_id'), 0))
    if not eq:
        return jsonify({'error': 'Equipment not found'}), 404
    if not event:
        return jsonify({'error': 'Pick an event first'}), 400
    if eq.is_individual:
        return jsonify({'error': f'{eq.name} is tracked item by item. Scan an item label'}), 400
    qty = _int(data.get('quantity'))
    if not qty or qty < 1:
        return jsonify({'error': 'Enter how many'}), 400
    out_total = sum(b.outstanding for b in eq.bulk_checkouts if b.returned_at is None)
    free = max(0, eq.owned - out_total)
    if qty > free and not data.get('force'):
        return jsonify({'error': f'Only {free} of {eq.owned} {eq.name} should be in storage',
                        'conflict': 'not_enough', 'needs_confirm': True, 'available': free}), 409
    b = BulkCheckout(equipment_id=eq.id, event_id=event.id, event_title=event.title, quantity=qty,
                     checked_out_by=current_user.username, checked_out_at=_now())
    db.session.add(b)
    db.session.commit()
    return jsonify({'success': True, 'action': 'out', 'checkout': b.to_dict(),
                    'warnings': equipment_skill_warnings(current_user, eq),
                    'message': f'{qty} × {eq.name} checked out to {event.title}'})


@unit_tracking_bp.route('/equipment/checkout/bulk/<int:bid>/return', methods=['POST'])
@login_required
@crew_required
def bulk_return(bid):
    """Body: {quantity?} (default: everything still out). The record closes once all
    of it is back; send {close: true} to close it short (the rest was used up or lost)."""
    b = BulkCheckout.query.get_or_404(bid)
    if b.returned_at is not None:
        return jsonify({'error': 'Already returned'}), 409
    data = request.get_json(silent=True) or {}
    qty = _int(data.get('quantity'), b.outstanding)
    if qty < 0 or qty > b.outstanding:
        return jsonify({'error': f'Only {b.outstanding} still out'}), 400
    written_off = _bulk_take_back(b, qty, close=bool(data.get('close')))
    db.session.commit()
    msg = f'{qty} × {b.equipment.name} back in'
    if written_off:
        msg += (f'. {written_off} written off as used up or lost: '
                f'{b.equipment.name} now owned {b.equipment.quantity_owned}')
    return jsonify({'success': True, 'checkout': b.to_dict(), 'written_off': written_off, 'message': msg})


def _bulk_take_back(b, qty, close=False):
    """Record qty of a bulk check-out coming back. Closing it short means the rest is gone
    (used up or lost), so it comes off the owned count instead of reappearing on the shelf.
    Returns how many were written off."""
    b.quantity_returned = (b.quantity_returned or 0) + qty
    if b.quantity_returned < b.quantity and not close:
        return 0
    short = max(0, b.quantity - b.quantity_returned)
    b.returned_at = _now()
    b.returned_by = current_user.username
    if short:
        eq = b.equipment
        eq.quantity_owned = max(0, (eq.quantity_owned or 0) - short)
        note = f'{short} not returned: written off (owned is now {eq.quantity_owned})'
        b.notes = f'{b.notes}\n{note}' if b.notes else note
    return short


@unit_tracking_bp.route('/equipment/checkout/bulk/return', methods=['POST'])
@login_required
@crew_required
def bulk_return_by_type():
    """Body: {equipment_id, quantity, event_id?}. Counted gear coming back after its box label
    was scanned again: closes this event's open check-outs of that type, oldest first (with no
    event, any event's)."""
    data = request.get_json(silent=True) or {}
    eq = db.session.get(Equipment, _int(data.get('equipment_id'), 0))
    if not eq:
        return jsonify({'error': 'Equipment not found'}), 404
    event = db.session.get(Event, _int(data.get('event_id'), 0)) if data.get('event_id') else None
    qty = _int(data.get('quantity'))
    if not qty or qty < 1:
        return jsonify({'error': 'Enter how many came back'}), 400
    rows = [b for b in sorted(eq.bulk_checkouts, key=lambda b: b.checked_out_at or datetime.min)
            if b.returned_at is None and (event is None or b.event_id == event.id)]
    out = sum(b.outstanding for b in rows)
    if not out:
        where = f' on {event.title}' if event else ''
        return jsonify({'error': f'No {eq.name} is checked out{where}', 'conflict': 'not_out'}), 409
    if qty > out:
        return jsonify({'error': f'Only {out} {eq.name} {"is" if out == 1 else "are"} out', 'available': out}), 400
    left, done = qty, []
    for b in rows:
        take = min(left, b.outstanding)
        if take:
            _bulk_take_back(b, take)
            done.append(b)
            left -= take
        if not left:
            break
    db.session.commit()
    return jsonify({'success': True, 'action': 'return', 'checkouts': [b.to_dict() for b in done],
                    'message': f'{qty} × {eq.name} back in'})


@unit_tracking_bp.route('/equipment/checkout/bulk/<int:bid>/undo', methods=['POST'])
@login_required
@crew_required
def bulk_undo(bid):
    """Take back your own bulk check-out (typed 30 instead of 3), within 10 minutes and
    before any of it has come back."""
    b = BulkCheckout.query.get_or_404(bid)
    if b.checked_out_by != current_user.username or (b.checked_out_at or datetime.min) < _now() - UNDO_WINDOW:
        return jsonify({'error': 'Too late to undo that. Bring the extra back in instead'}), 409
    if b.returned_at is not None or (b.quantity_returned or 0):
        return jsonify({'error': 'Some of it has already come back, so it can’t be undone'}), 409
    name, qty = b.equipment.name, b.quantity
    db.session.delete(b)
    db.session.commit()
    return jsonify({'success': True, 'message': f'{qty} × {name} is back in storage'})


# ---------------------------------------------------------------------------
# Quarantine: pull a possibly damaged item out of use until an admin clears it
# ---------------------------------------------------------------------------

QUARANTINE_PICS_FOLDER = os.path.join('uploads', 'quarantine')


def _save_quarantine_photo(file, unit_id):
    """Validated upload -> path relative to uploads/. Raises ValueError with a message."""
    from services.file_service import save_image_upload
    root, folder = os.path.split(QUARANTINE_PICS_FOLDER)
    return save_image_upload(file, folder, f'quarantine_{unit_id}', uploads_root=root)


@unit_tracking_bp.route('/equipment/unit/<int:uid>/quarantine', methods=['POST'])
@login_required
@crew_required
def quarantine(uid):
    """Any crew member can quarantine an item. JSON {reason, event_id?} or a form with
    reason, an optional photo file and the event it came back damaged from."""
    u = EquipmentUnit.query.get_or_404(uid)
    data = request.form if request.form else (request.get_json(silent=True) or {})
    reason = (data.get('reason') or '').strip()
    if not reason:
        return jsonify({'error': 'Say what is wrong with it'}), 400
    if u.status == 'quarantined':
        return jsonify({'error': f'{u.asset_tag} is already out of use'}), 409
    if u.status in ('retired', 'lost'):
        return jsonify({'error': f'{u.asset_tag} is marked {u.status}'}), 409
    photo = None
    file = request.files.get('photo')
    if file and file.filename:
        try:
            photo = _save_quarantine_photo(file, u.id)
        except ValueError as e:
            return jsonify({'error': str(e)}), 400
    event = db.session.get(Event, _int(data.get('event_id'), 0)) if data.get('event_id') else None
    q = quarantine_unit(u, reason, event=event, photo=photo)
    db.session.commit()
    return jsonify({'success': True, 'quarantine': q.to_dict(), 'unit': _unit_brief(u)})


def release_quarantine(u, q, data):
    """Close a quarantine as an admin decided, and resolve the fault reports behind it.
    data: {outcome, note, kind?, next_due?, maintenance_id?}. Returns (record or None, None)
    or (None, (error, status)). Putting an item back in use needs a note and either logs
    a new inspection/repair or links one already logged (maintenance_id)."""
    outcome = (data.get('outcome') or 'available').strip().lower()
    if outcome not in QUARANTINE_OUTCOMES:
        return None, ('Unknown outcome', 400)
    note = (data.get('note') or '').strip()
    rec = None
    if data.get('maintenance_id'):
        rec = db.session.get(UnitMaintenance, _int(data.get('maintenance_id'), 0))
        if not rec or rec.unit_id != u.id:
            return None, ('That maintenance record is not for this item', 400)
    elif outcome == 'available':
        kind = (data.get('kind') or 'inspection').strip().lower()
        if kind not in MAINTENANCE_KINDS:
            return None, ('Unknown check type', 400)
        if not note:
            return None, ('Say what was checked or fixed', 400)
        try:
            next_due = _parse_date(data.get('next_due'), 'Next due date')
        except ValueError as e:
            return None, (str(e), 400)
        if next_due and next_due <= date.today():
            return None, ('Next due date must be in the future', 400)
        rec = UnitMaintenance(unit_id=u.id, kind=kind, performed_on=date.today(),
                              result='repaired' if kind == 'repair' else 'pass',
                              performed_by=current_user.username, recorded_by=current_user.username,
                              notes=f'Checked after a problem report ({q.reason}). {note}', next_due=next_due)
        db.session.add(rec)
        db.session.flush()
    now = _now()
    q.released_at  = now
    q.released_by  = current_user.username
    q.outcome      = outcome
    q.release_note = note or None
    u.status = outcome
    for f in q.fault_reports:
        if f.resolved_at is None:
            f.resolved_at, f.resolved_by = now, current_user.username
            f.resolution_note = note or QUARANTINE_OUTCOMES[outcome]
            f.maintenance_id = rec.id if rec else None
    return rec, None


@unit_tracking_bp.route('/equipment/unit/<int:uid>/release', methods=['POST'])
@login_required
@crew_required
def release(uid):
    """Admin closes a quarantine. Body: {outcome: available|repair|retired, note,
    kind?: inspection|repair|pat, next_due?, maintenance_id?}. Putting an item back in
    service logs the inspection or repair that cleared it, so a note is required."""
    if not current_user.is_admin:
        return jsonify({'error': 'Only admins can put an item back in use'}), 403
    u = EquipmentUnit.query.get_or_404(uid)
    q = u.open_quarantine
    if u.status != 'quarantined' or not q:
        return jsonify({'error': f'{u.asset_tag} is not out of use'}), 409
    rec, err = release_quarantine(u, q, request.get_json(silent=True) or {})
    if err:
        return jsonify({'error': err[0]}), err[1]
    db.session.commit()
    return jsonify({'success': True, 'quarantine': q.to_dict(), 'unit': _unit_brief(u),
                    'record': rec.to_dict() if rec else None})


# ---------------------------------------------------------------------------
# Fault reports: scan an item on a phone, say what's wrong, add photos
# ---------------------------------------------------------------------------

MAX_FAULT_PHOTOS = 6


def _wants_json():
    return request.is_json or 'application/json' in (request.headers.get('Accept') or '')


@unit_tracking_bp.route('/equipment/unit/<int:uid>/fault')
@login_required
@crew_required
def fault_form(uid, error=None, code=200):
    u = EquipmentUnit.query.get_or_404(uid)
    return render_template('crew/fault_report.html', unit=u, unit_dict=u.to_dict(),
                           categories=list(FAULT_CATEGORIES.items()),
                           severities=list(FAULT_SEVERITIES.items()),
                           event_id=request.args.get('event_id', type=int),
                           max_photos=MAX_FAULT_PHOTOS,
                           back_url=_unit_url(u), error=error), code


@unit_tracking_bp.route('/equipment/unit/<int:uid>/fault', methods=['POST'])
@login_required
@crew_required
def report_fault(uid):
    """Any crew member reports a fault. Form: summary, category?, severity, event_id?,
    photos (one or more image files). Tells the gear admins. A "not usable" or "unsafe"
    fault takes the item out of use (an already open quarantine is reused); a minor one
    is only logged, and the item stays in use until an admin decides."""
    u = EquipmentUnit.query.get_or_404(uid)
    data = request.form if request.form else (request.get_json(silent=True) or {})

    def fail(msg, code):
        if _wants_json():
            return jsonify({'error': msg}), code
        return fault_form(u.id, error=msg, code=code)

    summary = (data.get('summary') or data.get('reason') or '').strip()[:200]
    category = (data.get('category') or '').strip().lower() or None
    severity = (data.get('severity') or 'major').strip().lower()
    if category and category not in FAULT_CATEGORIES:
        return fail('Unknown category', 400)
    if severity not in FAULT_SEVERITIES:
        return fail('Unknown severity', 400)
    if not summary:
        if category and category != 'other':
            summary = FAULT_CATEGORIES[category]
        else:
            return fail('Say what is wrong with it', 400)
    if u.status in ('retired', 'lost'):
        return fail(f'{u.asset_tag} is marked {u.status}', 409)
    files = [f for f in request.files.getlist('photos') + request.files.getlist('photo') if f and f.filename]
    if len(files) > MAX_FAULT_PHOTOS:
        return fail(f'Up to {MAX_FAULT_PHOTOS} photos', 400)
    from services.file_service import save_image_upload
    saved = []
    try:
        for f in files:
            saved.append(save_image_upload(f, 'faults', f'fault_{u.id}'))
    except ValueError as e:
        for path in saved:
            try:
                os.remove(os.path.join('uploads', path))
            except OSError:
                pass
        return fail(str(e), 400)

    event = db.session.get(Event, _int(data.get('event_id'), 0)) if data.get('event_id') else None
    reason = f'{FAULT_CATEGORIES[category]}: {summary}' if category and summary != FAULT_CATEGORIES[category] else summary
    q = None
    if severity != 'minor' or u.status == 'quarantined':
        q = quarantine_unit(u, reason, event=event, photo=saved[0] if saved else None)
        db.session.flush()
    report = FaultReport(unit_id=u.id, quarantine_id=q.id if q else None, event_id=event.id if event else None,
                         summary=summary, category=category, severity=severity,
                         reported_by=current_user.username, reported_at=_now())
    for path in saved:
        report.photos.append(FaultPhoto(path=path))
    db.session.add(report)
    db.session.commit()

    d = report.to_dict()
    try:
        from services.notification_service import notify_fault_report
        admins = [a.email for a in User.query.filter_by(is_admin=True).all()
                  if a.email and a.username != current_user.username]
        notify_fault_report(d, admins, url_for('equipment.equipment_detail', id=u.equipment_id,
                                               unit=u.id, _external=True) + f'#unit-{u.id}')
    except Exception as exc:                 # noqa: BLE001
        print(f'❌ Fault notification failed: {exc}')

    if _wants_json():
        return jsonify({'success': True, 'report': d, 'quarantine': q.to_dict() if q else None,
                        'unit': _unit_brief(u)})
    return redirect(_unit_url(u))


@unit_tracking_bp.route('/equipment/fault/<int:fid>/resolve', methods=['POST'])
@login_required
@crew_required
def resolve_fault(fid):
    """Admin resolves a fault report: same body as /release. Releases the quarantine it
    put the item in, which resolves every report on that quarantine."""
    if not current_user.is_admin:
        return jsonify({'error': 'Only admins can resolve a fault'}), 403
    f = FaultReport.query.get_or_404(fid)
    if f.resolved_at is not None:
        return jsonify({'error': 'That fault is already resolved'}), 409
    u, q = f.unit, f.quarantine
    data = request.get_json(silent=True) or {}
    if q is not None and q.released_at is None:
        rec, err = release_quarantine(u, q, data)
        if err:
            return jsonify({'error': err[0]}), err[1]
    else:                                    # its quarantine was closed some other way
        rec = db.session.get(UnitMaintenance, _int(data.get('maintenance_id'), 0)) \
            if data.get('maintenance_id') else None
        if rec and rec.unit_id != u.id:
            return jsonify({'error': 'That maintenance record is not for this item'}), 400
        f.resolved_at, f.resolved_by = _now(), current_user.username
        f.resolution_note = (data.get('note') or '').strip() or None
        f.maintenance_id = rec.id if rec else None
    db.session.commit()
    return jsonify({'success': True, 'report': f.to_dict(), 'unit': _unit_brief(u),
                    'record': rec.to_dict() if rec else None})


@unit_tracking_bp.route('/equipment/fault/photo/<int:pid>')
@login_required
@crew_required
def fault_photo(pid):
    p = FaultPhoto.query.get_or_404(pid)
    folder, filename = os.path.split(p.path)
    return send_from_directory(os.path.join(os.path.abspath('uploads'), folder), filename)


@unit_tracking_bp.route('/equipment/quarantine/<int:qid>/photo')
@login_required
@crew_required
def quarantine_photo(qid):
    q = UnitQuarantine.query.get_or_404(qid)
    if not q.photo:
        abort(404)
    folder, filename = os.path.split(q.photo)
    return send_from_directory(os.path.join(os.path.abspath('uploads'), folder), filename)


@unit_tracking_bp.route('/equipment/unit/<int:uid>/history')
@login_required
@crew_required
def unit_history(uid):
    u = EquipmentUnit.query.get_or_404(uid)
    return jsonify({'unit': _unit_brief(u),
                    'checkouts': [c.to_dict() for c in u.checkouts],
                    'maintenance': [m.to_dict() for m in u.maintenance],
                    'quarantines': [q.to_dict() for q in u.quarantines],
                    'faults': [f.to_dict() for f in u.fault_reports],
                    'timeline': unit_timeline(u),
                    'maintenance_due': u.maintenance_due()})


def unit_timeline(u):
    """Everything that has happened to one item, newest first: check-outs, returns,
    tests and repairs, quarantines and releases."""
    rows = []

    def add(when, kind, title, detail='', by='', sort=None, **extra):
        rows.append((sort or when or datetime.min, len(rows),
                     {'kind': kind, 'title': title, 'detail': detail, 'by': by or '',
                      'when': when.strftime('%d %b %Y, %H:%M') if isinstance(when, datetime) and (when.hour or when.minute)
                              else (when.strftime('%d %b %Y') if when else ''), **extra}))

    for c in u.checkouts:
        add(c.checked_out_at, 'out', f'Checked out to {c.title}', by=c.checked_out_by)
        if c.returned_at:
            add(c.returned_at, 'return', f'Returned from {c.title}', detail=c.notes or '', by=c.returned_by)
    # A check logged when a fault is cleared is dated by day only: sort it at the moment it
    # cleared the fault, so the fix comes after the fault in the list, not before it.
    fixed_at = {f.maintenance_id: f.resolved_at for f in u.fault_reports if f.maintenance_id and f.resolved_at}
    for m in u.maintenance:
        when = datetime.combine(m.performed_on, datetime.min.time()) if m.performed_on else None
        sort = fixed_at.get(m.id)
        if sort is None and m.created_at and m.performed_on:
            made = utc_to_venue(m.created_at)
            if made.date() == m.performed_on:
                sort = made                  # logged the same day: use when it was logged
        add(when, 'maintenance', f'{MAINTENANCE_LABELS.get(m.kind, m.kind)}: {m.result}',
            detail=' · '.join(x for x in (m.notes, f'next due {m.next_due.strftime("%d %b %Y")}' if m.next_due else '') if x),
            by=m.performed_by, sort=sort, maintenance_id=m.id)
    for f in u.fault_reports:
        fd = f.to_dict()
        add(f.reported_at, 'fault', 'Fault reported'
            + (f': {fd["category_label"]}' if fd['category_label'] else '')
            + (', taken out of use' if f.quarantine_id else ', still in use'),
            detail=f.summary, by=f.reported_by, photos=fd['photo_urls'], event_title=fd['event_title'],
            severity=f.severity, fault_id=f.id, is_open=fd['is_open'])
        if f.resolved_at and not (f.quarantine and f.quarantine.released_at):
            add(f.resolved_at, 'release', 'Fault resolved', detail=f.resolution_note or '', by=f.resolved_by)
    for q in u.quarantines:
        d = q.to_dict()
        if q.fault_reports:                  # the fault row above says it
            if q.released_at:
                add(q.released_at, 'release', f'Checked: {QUARANTINE_OUTCOMES.get(q.outcome, q.outcome or "done").lower()}',
                    detail=q.release_note or '', by=q.released_by)
            continue
        add(q.quarantined_at, 'quarantine', 'Problem reported: taken out of use', detail=q.reason or '', by=q.quarantined_by,
            photo_url=d['photo_url'],
            event_title=d['event_title'])
        if q.released_at:
            add(q.released_at, 'release', f'Checked: {QUARANTINE_OUTCOMES.get(q.outcome, q.outcome or "done").lower()}',
                detail=q.release_note or '', by=q.released_by)
    if u.created_at:
        # created_at is stored in UTC and everything else in local time: always list it first
        add(datetime.combine(utc_to_venue(u.created_at).date(), datetime.min.time()), 'created', 'Added to inventory',
            sort=datetime.min)
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    return [r[2] for r in rows]


# ---------------------------------------------------------------------------
# Maintenance history
# ---------------------------------------------------------------------------

def _parse_date(value, label, required=False):
    value = (value or '').strip() if isinstance(value, str) else value
    if not value:
        if required:
            raise ValueError(f'{label} is required')
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise ValueError(f'{label} must be a date (YYYY-MM-DD)')


@unit_tracking_bp.route('/equipment/unit/<int:uid>/maintenance')
@login_required
@crew_required
def list_maintenance(uid):
    u = EquipmentUnit.query.get_or_404(uid)
    return jsonify({'records': [m.to_dict() for m in u.maintenance],
                    'maintenance_due': u.maintenance_due()})


@unit_tracking_bp.route('/equipment/unit/<int:uid>/maintenance', methods=['POST'])
@login_required
@crew_required
def add_maintenance(uid):
    """Body: {kind, result, performed_on?, performed_by?, notes?, next_due?, set_status?}.
    Any crew member can log a check and flag a unit for repair; putting a unit
    back into service (or retiring it) is for admins."""
    u = EquipmentUnit.query.get_or_404(uid)
    data = request.get_json(silent=True) or {}
    kind   = (data.get('kind') or '').strip().lower()
    result = (data.get('result') or '').strip().lower()
    if kind not in MAINTENANCE_KINDS:
        return jsonify({'error': 'Type must be one of: ' + ', '.join(MAINTENANCE_LABELS.values())}), 400
    if result not in MAINTENANCE_RESULTS:
        return jsonify({'error': 'Result must be one of: ' + ', '.join(MAINTENANCE_RESULTS)}), 400
    try:
        performed_on = _parse_date(data.get('performed_on'), 'Date') or date.today()
        next_due     = _parse_date(data.get('next_due'), 'Next due date')
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    if performed_on > date.today():
        return jsonify({'error': 'Date can’t be in the future'}), 400
    if next_due and next_due <= performed_on:
        return jsonify({'error': 'Next due date must be after the date of this check'}), 400

    set_status = (data.get('set_status') or '').strip().lower() or None
    if set_status:
        if set_status not in UNIT_STATUSES:
            return jsonify({'error': 'Unknown status'}), 400
        if set_status == 'quarantined':
            return jsonify({'error': 'Use “Report a problem” to take an item out of use'}), 400
        if u.status == 'quarantined' and set_status != 'quarantined':
            return jsonify({'error': f'{u.asset_tag} is out of use. Mark it as checked instead'}), 409
        if set_status != 'repair' and not current_user.is_admin:
            return jsonify({'error': 'Only admins can change a unit to ' + set_status}), 403

    rec = UnitMaintenance(unit_id=u.id, kind=kind, result=result, performed_on=performed_on,
                          performed_by=(data.get('performed_by') or '').strip()[:120]
                                       or current_user.username,
                          notes=(data.get('notes') or '').strip() or None,
                          next_due=next_due, recorded_by=current_user.username)
    db.session.add(rec)
    if set_status:
        u.status = set_status
    db.session.commit()
    return jsonify({'success': True, 'record': rec.to_dict(),
                    'unit': {**_unit_brief(u), 'maintenance_due': u.maintenance_due()}})


@unit_tracking_bp.route('/equipment/maintenance/<int:mid>', methods=['DELETE'])
@login_required
@crew_required
def delete_maintenance(mid):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    rec = UnitMaintenance.query.get_or_404(mid)
    db.session.delete(rec)
    db.session.commit()
    return jsonify({'success': True})


def maintenance_alerts(today=None, equipment_id=None, include_ok=False):
    """Units whose next test/inspection is overdue or due soon, most urgent first.
    Retired and lost units are left out."""
    q = UnitMaintenance.query.join(EquipmentUnit, EquipmentUnit.id == UnitMaintenance.unit_id) \
        .filter(EquipmentUnit.status.notin_(('retired', 'lost')))
    if equipment_id:
        q = q.filter(EquipmentUnit.equipment_id == equipment_id)
    by_unit = {}
    for rec in q.all():
        by_unit.setdefault(rec.unit_id, []).append(rec)
    out = []
    for unit_id, recs in by_unit.items():
        due = due_state(latest_due_by_kind(recs), today)
        if not due or (due['state'] == 'ok' and not include_ok):
            continue
        u = recs[0].unit
        out.append({**_unit_brief(u), 'due': due})
    out.sort(key=lambda a: a['due']['date'])
    return out


def stale_checkouts():
    """Open check-outs whose event has finished: gear that should be back by now."""
    from routes.picklist import _event_is_archived
    rows = UnitCheckout.query.filter(UnitCheckout.returned_at.is_(None)).all()
    return [c.to_dict() for c in rows if c.event and _event_is_archived(c.event)]


# ---------------------------------------------------------------------------
# Top bar: search everything, and "what did I just scan?"
# ---------------------------------------------------------------------------

def _unit_url(u):
    from flask import url_for
    if u.is_case:
        return url_for('cases.case_page', uid=u.id)
    return url_for('equipment.equipment_detail', id=u.equipment_id, unit=u.id) + f'#unit-{u.id}'


def running_order_hits(words, limit=8):
    """Acts and songs whose title, performers or equipment hold every word.

    A student's name finds the acts they are in; "bass amp" finds the acts that need one.
    The meta line says which event, and quotes the performer / kit line that matched.
    Same visibility as event results: any crew member can open any event.
    """
    from flask import url_for
    from models import CrewRunItem
    cols = (CrewRunItem.title, CrewRunItem.performers, CrewRunItem.equipment)
    rows = (CrewRunItem.query.join(Event, CrewRunItem.event_id == Event.id)
            .filter(db.or_(*[db.func.lower(c).contains(words[0]) for c in cols]))
            .order_by(Event.event_date.desc(), CrewRunItem.id).limit(300).all())
    hits = []
    for r in rows:
        hay = ' '.join(f or '' for f in (r.title, r.performers, r.equipment)).lower()
        if not all(w in hay for w in words):
            continue
        ev = r.event
        title = f'{r.title} · in {r.parent.title}' if r.parent else r.title
        meta = [ev.title]
        if ev.event_date:
            meta.append(ev.event_date.strftime('%d %b %Y'))
        # Quote the lines that matched, so you can see why it's here
        for label, text in (('With', r.performers), ('Needs', r.equipment)):
            found = [ln.strip() for ln in (text or '').splitlines()
                     if ln.strip() and any(w in ln.lower() for w in words)]
            if found:
                meta.append(f"{label} {', '.join(found[:3])}")
        hits.append({'title': title, 'meta': ' · '.join(meta),
                     'url': url_for('events.event_detail', id=ev.id, ro=r.id) + '#run'})
        if len(hits) >= limit:
            break
    return hits


def _consumable_hits(words, like_any, match, limit=6):
    """Tape, batteries, gels: stock counted by quantity."""
    from flask import url_for
    from models import Consumable
    rows = [c for c in Consumable.query.filter(like_any(
        Consumable.name, Consumable.category, Consumable.location)).limit(200)
            if match(c.name, c.category, c.location)]
    rows.sort(key=lambda c: (not (c.name or '').lower().startswith(words[0]), (c.name or '').lower()))
    return [{'title': c.name,
             'meta': ' · '.join(x for x in (f'{c.quantity} {c.unit or ""}'.strip() + ' in stock'
                                            + (' (low)' if c.is_low else ''), c.location) if x),
             'url': url_for('consumables.consumable_detail', cid=c.id)} for c in rows[:limit]]


def _people_hits(words, match, limit=6):
    """Crew by name or username. Opens their training page if you can see it, otherwise
    the next event they're on (its Team tab), so you can see what they're doing."""
    from flask import url_for
    from flask_login import current_user
    from models import User, Shift, ShiftAssignment, CrewAssignment
    from services import training_service as ts
    people = [u for u in User.query.filter(db.or_(
        db.func.lower(User.username).contains(words[0]),
        db.func.lower(db.func.coalesce(User.display_name, '')).contains(words[0]))).limit(100)
              if match(u.username, u.display_name) and (u.is_admin or not u.is_cast)]
    people.sort(key=lambda u: u.shown_name.lower())
    assessor = ts.is_assessor(current_user)
    now = datetime.now()
    hits = []
    for u in people:
        nxt = (Event.query.join(Shift, Shift.event_id == Event.id)
               .join(ShiftAssignment, ShiftAssignment.shift_id == Shift.id)
               .filter(ShiftAssignment.user_id == u.id, ShiftAssignment.status != 'rejected',
                       Shift.shift_end_date >= now)
               .order_by(Shift.shift_date).first())
        if not nxt:
            nxt = (Event.query.join(CrewAssignment, CrewAssignment.event_id == Event.id)
                   .filter(db.func.lower(CrewAssignment.crew_member) == u.username.lower(),
                           Event.event_date >= now)
                   .order_by(Event.event_date).first())
        you = u.id == current_user.id
        title = u.shown_name + (' (you)' if you else '')
        meta = [u.username] if u.shown_name != u.username else []
        if nxt:
            meta.append(f"Next on {nxt.title}, {nxt.event_date.strftime('%a %d %b')}")
        if you or assessor:
            url = url_for('training.person_training', user_id=u.id) if not you else url_for('crew.my_schedule')
        elif nxt:
            url = url_for('events.event_detail', id=nxt.id) + '#team'
        else:
            continue                 # nothing of theirs a crew member can open
        if not nxt and not you:
            meta.append('Not on any upcoming events')
        hits.append({'title': title, 'meta': ' · '.join(meta), 'url': url})
        if len(hits) >= limit:
            break
    return hits


def _help_hits(words, match, limit=4):
    """Help pages whose title, summary or keywords match ("swap", "offline", "gaffer")."""
    from flask import url_for
    from routes.help import TOPICS
    hits = [t for t in TOPICS if match(t.title, t.summary, t.keywords)]
    return [{'title': t.title, 'meta': t.summary, 'url': url_for('help.topic', slug=t.slug)}
            for t in hits[:limit]]


@unit_tracking_bp.route('/api/search')
@login_required
@crew_required
def global_search():
    """Equipment, items, events, acts, consumables, people and help pages matching ?q=
    (every word must match)."""
    from flask import url_for
    q = (request.args.get('q') or '').strip().lower()
    resp_empty = jsonify({'groups': []})
    if len(q) < 2:
        return resp_empty
    words = q.split()

    def match(*fields):
        hay = ' '.join(f or '' for f in fields).lower()
        return all(w in hay for w in words)

    def like_any(*cols):
        return db.or_(*[db.func.lower(c).contains(words[0]) for c in cols])

    groups = []
    types = [e for e in Equipment.query.filter(like_any(
        Equipment.name, Equipment.barcode, Equipment.category, Equipment.location)).limit(200)
             if match(e.name, e.barcode, e.category, e.location)]
    types.sort(key=lambda e: (not (e.name or '').lower().startswith(q), (e.name or '').lower()))
    if types:
        groups.append({'label': 'Equipment', 'hits': [
            {'title': e.name, 'meta': ' · '.join(x for x in (e.category, e.location) if x),
             'url': url_for('equipment.equipment_detail', id=e.id)} for e in types[:6]]})

    units = [u for u in EquipmentUnit.query.filter(like_any(
        EquipmentUnit.asset_tag, EquipmentUnit.serial_number)).limit(200)
             if match(u.asset_tag, u.serial_number)]
    units.sort(key=lambda u: u.asset_tag.lower())
    if units:
        groups.append({'label': 'Items', 'hits': [
            {'title': u.asset_tag,
             'meta': ' · '.join(x for x in (u.equipment.name if u.equipment else '',
                                            UNIT_STATUS_LABELS.get(u.status or 'available')
                                            if (u.status or 'available') != 'available' else '') if x),
             'url': _unit_url(u)} for u in units[:6]]})

    # Upcoming events soonest first (the next rehearsal, not the one in a year), then past ones
    # most recent first
    found = [e for e in Event.query.filter(like_any(Event.title, Event.location)).limit(500)
             if match(e.title, e.location)]
    _now = datetime.now()
    upcoming = sorted((e for e in found if (e.event_end_date or e.event_date) >= _now), key=lambda e: e.event_date)
    past = sorted((e for e in found if (e.event_end_date or e.event_date) < _now), key=lambda e: e.event_date, reverse=True)
    events = upcoming + past
    if events:
        groups.append({'label': 'Events', 'hits': [
            {'title': e.title,
             'meta': ' · '.join(x for x in (e.event_date.strftime('%d %b %Y') if e.event_date else '',
                                            e.location) if x),
             'url': url_for('events.event_detail', id=e.id)} for e in events[:6]]})

    acts = running_order_hits(words)
    if acts:
        groups.append({'label': 'Running order', 'hits': acts})

    for label, hits in (('Consumables', _consumable_hits(words, like_any, match)),
                        ('People', _people_hits(words, match)),
                        ('Help', _help_hits(words, match))):
        if hits:
            groups.append({'label': label, 'hits': hits})
    resp = jsonify({'groups': groups})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@unit_tracking_bp.route('/api/scan', methods=['POST'])
@login_required
@crew_required
def scan_lookup():
    """Body: {code}. Says what a scanned label is, with enough to show a result card."""
    from flask import url_for
    from routes.equipment import equipment_summaries
    kind, hit = resolve_code((request.get_json(silent=True) or {}).get('code'))
    if kind is None:
        return jsonify({'error': hit}), 404
    if kind == 'consumable':
        return jsonify({'kind': 'consumable', 'consumable': consumable_brief(hit), 'url': consumable_brief(hit)['url']})
    eq = hit.equipment if kind == 'unit' else hit
    d = {'kind': kind, 'equipment': {**eq.to_dict(), 'summary': equipment_summaries([eq])[eq.id]},
         'url': url_for('equipment.equipment_detail', id=eq.id)}
    if kind == 'unit':
        d['unit'] = hit.to_dict()
        d['url'] = _unit_url(hit)
        d['fault_url'] = url_for('unit_tracking.fault_form', uid=hit.id)
    return jsonify(d)
