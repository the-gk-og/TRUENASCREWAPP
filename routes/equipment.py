"""routes/equipment.py — Equipment CRUD, barcodes, CSV import, pictures."""

import io, csv, os
from datetime import datetime

from flask import (
    Blueprint, render_template, request, redirect,
    url_for, flash, jsonify, send_file, send_from_directory,
)
from flask_login import login_required, current_user

from extensions import db
from models import (Equipment, EquipmentUnit, PickListItem, UnitCheckout, BulkCheckout,
                    UNIT_STATUSES, UNIT_STATUS_LABELS, TRACKING_MODES)
from decorators import crew_required

from routes import _is_mobile

equipment_bp = Blueprint('equipment', __name__)

UPLOAD_FOLDER         = 'uploads'
EQUIPMENT_PICS_FOLDER = os.path.join(UPLOAD_FOLDER, 'equipment')
ALLOWED_IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}


def _allowed_image(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_IMAGE_EXTENSIONS


def _remove_file(relative_path: str):
    try:
        full = os.path.join(UPLOAD_FOLDER, relative_path)
        if os.path.exists(full):
            os.remove(full)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------

def _equipment_page_data():
    """Everything the equipment list and manage pages show."""
    from routes.unit_tracking import maintenance_alerts, stale_checkouts, open_quarantines
    equipment      = Equipment.query.all()
    equipment_json = [e.to_dict() for e in equipment]
    alerts = maintenance_alerts()
    per_item = {}
    for a in alerts:
        c = per_item.setdefault(a['equipment_id'], {'overdue': 0, 'due_soon': 0})
        c[a['due']['state']] += 1
    summaries = equipment_summaries(equipment)
    for d in equipment_json:
        d['maint'] = per_item.get(d['id'])
        d['summary'] = summaries[d['id']]
    return dict(equipment=equipment, equipment_json=equipment_json,
                maint_alerts=alerts, stale_checkouts=stale_checkouts(),
                quarantined=open_quarantines(),
                units_out=sum(s['out'] for s in summaries.values()))


@equipment_bp.route('/equipment')
@login_required
@crew_required
def equipment_list():
    """Find an item, see if one is free and where it lives."""
    return render_template('crew/equipment.html', **_equipment_page_data())


@equipment_bp.route('/equipment/manage')
@login_required
@crew_required
def equipment_manage():
    """Admin tools: add equipment, print labels, CSV import/export, release quarantine."""
    if not current_user.is_admin:
        flash('Only admins can manage equipment')
        return redirect(url_for('equipment.equipment_list'))
    return render_template('crew/equipment_manage.html', attention_open=True, **_equipment_page_data())


def equipment_summaries(equipment):
    """{equipment_id: {owned, available, out, quarantined, repair, missing}} for the given types,
    in a fixed number of queries. 'available' means in storage and fit to use. A retired or
    lost item that is still checked out counts as owned and out until it comes back: it is
    physically at the show."""
    out_units = {u for (u,) in db.session.query(UnitCheckout.unit_id)
                 .filter(UnitCheckout.returned_at.is_(None))}
    bulk_out = {}
    for b in BulkCheckout.query.filter(BulkCheckout.returned_at.is_(None)).all():
        bulk_out[b.equipment_id] = bulk_out.get(b.equipment_id, 0) + b.outstanding
    result = {}
    for eq in equipment:
        if eq.is_individual:
            s = {'owned': 0, 'available': 0, 'out': 0, 'quarantined': 0, 'repair': 0, 'missing': 0}
            for u in eq.units:
                st = u.status or 'available'
                is_out = u.id in out_units
                if st in ('retired', 'lost') and not is_out:
                    continue
                s['owned'] += 1
                if is_out:
                    s['out'] += 1
                if st in ('quarantined', 'repair'):
                    s[st] += 1
                elif is_out or st != 'available':
                    pass
                elif u.case_link is not None and u.case_link.missing_at is not None:
                    s['missing'] += 1        # flagged missing from its case: not on the shelf
                else:
                    s['available'] += 1
        else:
            owned = eq.owned
            out = min(owned, bulk_out.get(eq.id, 0))
            s = {'owned': owned, 'available': owned - out, 'out': out, 'quarantined': 0, 'repair': 0,
                 'missing': 0}
        result[eq.id] = s
    return result


# ---------------------------------------------------------------------------
# Detail page  ← NEW
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>')
@login_required
@crew_required
def equipment_detail(id):
    eq = Equipment.query.get_or_404(id)
    from flask import current_app
    from utils import get_organization
    org = get_organization() or {}
    org_name = current_app.config.get('ORG_NAME') or org.get('name', 'ShowWise')
    from models import MAINTENANCE_KINDS, MAINTENANCE_LABELS, MAINTENANCE_RESULTS, QUARANTINE_OUTCOMES
    from routes.unit_tracking import maintenance_alerts
    from services.gear_bookings import equipment_bookings
    units = [u.to_dict() for u in eq.units]
    return render_template('crew/equipment_detail.html', item=eq, organisation_name=org_name,
                           units=units,
                           summary=equipment_summaries([eq])[eq.id],
                           untagged=max(0, (eq.quantity_owned or 0) - len(units)) if eq.is_individual else 0,
                           bulk_out=[b.to_dict() for b in eq.bulk_checkouts if b.returned_at is None],
                           unit_statuses=[(s, UNIT_STATUS_LABELS[s]) for s in UNIT_STATUSES if s != 'quarantined'],
                           quarantine_outcomes=list(QUARANTINE_OUTCOMES.items()),
                           maintenance_kinds=[(k, MAINTENANCE_LABELS[k]) for k in MAINTENANCE_KINDS],
                           maintenance_results=MAINTENANCE_RESULTS,
                           maint_alerts=maintenance_alerts(equipment_id=eq.id),
                           bookings=equipment_bookings(eq),
                           today=datetime.now().date().isoformat(),
                           highlight_unit=request.args.get('unit', type=int))


# ---------------------------------------------------------------------------
# Public equipment view (for QR scan from outside app; no login, no sidebar)
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>/view')
def equipment_view_public(id):
    if current_user.is_authenticated:
        return redirect(url_for('equipment.equipment_detail', id=id))
    eq = Equipment.query.get_or_404(id)
    from flask import current_app
    from utils import get_organization
    org = get_organization() or {}
    org_name = current_app.config.get('ORG_NAME') or org.get('name', 'ShowWise')
    login_url = url_for('auth.login', next=request.url)
    return render_template(
        'crew/equipment_detail_public.html',
        item=eq,
        organisation_name=org_name,
        login_url=login_url,
    )


# ---------------------------------------------------------------------------
# Equipment by ID (JSON) for in-app scanner when QR contains equipment URL
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>/json')
@login_required
@crew_required
def equipment_by_id_json(id):
    eq = Equipment.query.get_or_404(id)
    return jsonify(eq.to_dict())


# ---------------------------------------------------------------------------
# Barcode lookup
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/barcode/<barcode>')
@login_required
@crew_required
def equipment_by_barcode(barcode):
    eq = Equipment.query.filter_by(barcode=barcode).first()
    if eq:
        return jsonify(eq.to_dict())
    # A unit's asset tag resolves to its item, with the unit attached
    unit = _unit_by_tag(barcode)
    if unit:
        return jsonify(_unit_payload(unit))
    return jsonify({'error': 'Equipment not found'}), 404


# ---------------------------------------------------------------------------
# Individual units (one row + one QR per physical piece of an item)
# ---------------------------------------------------------------------------

def _unit_by_tag(tag):
    tag = (tag or '').strip()
    if not tag:
        return None
    return (EquipmentUnit.query.filter_by(asset_tag=tag).first()
            or EquipmentUnit.query.filter(db.func.lower(EquipmentUnit.asset_tag) == tag.lower()).first())


def _tag_taken(tag, exclude_unit_id=None):
    """Asset tags share one namespace with item barcodes so a scan is never ambiguous."""
    q = EquipmentUnit.query.filter(db.func.lower(EquipmentUnit.asset_tag) == tag.lower())
    if exclude_unit_id:
        q = q.filter(EquipmentUnit.id != exclude_unit_id)
    if q.first():
        return True
    return Equipment.query.filter(db.func.lower(Equipment.barcode) == tag.lower()).first() is not None


def _create_units(eq, count):
    """Add `count` units to `eq`, tagged <barcode>-01, -02, … skipping tags in use."""
    base = (eq.barcode or f'EQ{eq.id}').strip()
    made, n = [], 1
    while len(made) < count:
        tag = f'{base}-{n:02d}'
        n += 1
        if _tag_taken(tag) or any(u.asset_tag == tag for u in made):
            continue
        u = EquipmentUnit(asset_tag=tag, status='available')
        eq.units.append(u)                    # cascades the add; keeps eq.units in step
        made.append(u)
    return made


def _unit_payload(unit):
    """Item dict (as the scanner already expects) with the scanned unit attached."""
    d = unit.equipment.to_dict()
    d['unit'] = unit.to_dict()
    return d


def _clean_status(value, default='available'):
    value = (value or default).strip().lower()
    return value if value in UNIT_STATUSES else None


@equipment_bp.route('/equipment/<int:id>/units')
@login_required
@crew_required
def list_units(id):
    eq = Equipment.query.get_or_404(id)
    return jsonify({'units': [u.to_dict() for u in eq.units]})


@equipment_bp.route('/equipment/<int:id>/units', methods=['POST'])
@login_required
@crew_required
def add_units(id):
    """Body {asset_tag, serial_number?, notes?, status?} adds one unit;
    {count: n} adds n units with generated tags."""
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq   = Equipment.query.get_or_404(id)
    data = request.get_json(silent=True) or {}

    if data.get('count') is not None:
        try:
            count = int(data['count'])
        except (TypeError, ValueError):
            return jsonify({'error': 'count must be a number'}), 400
        if not 1 <= count <= 500:
            return jsonify({'error': 'count must be between 1 and 500'}), 400
        made = _create_units(eq, count)
        eq.tracking = 'individual'
        _sync_quantity(eq)
        db.session.commit()
        return jsonify({'success': True, 'units': [u.to_dict(False) for u in made]})

    tag = (data.get('asset_tag') or '').strip()
    if not tag:
        return jsonify({'error': 'Asset tag is required'}), 400
    if len(tag) > 100:
        return jsonify({'error': 'Asset tag is too long'}), 400
    if _tag_taken(tag):
        return jsonify({'error': f'Asset tag "{tag}" is already used by another unit or item'}), 409
    status = _clean_status(data.get('status'))
    if status is None:
        return jsonify({'error': 'Unknown status'}), 400
    u = EquipmentUnit(asset_tag=tag, status=status,
                      serial_number=(data.get('serial_number') or '').strip() or None,
                      notes=(data.get('notes') or '').strip() or None)
    eq.units.append(u)
    eq.tracking = 'individual'
    _sync_quantity(eq)
    db.session.commit()
    return jsonify({'success': True, 'unit': u.to_dict(False)})


@equipment_bp.route('/equipment/<int:id>/units/sync-count', methods=['POST'])
@login_required
@crew_required
def sync_unit_count(id):
    """Accept the listed items as the whole stock (drops a stale, larger typed count)."""
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)
    eq.quantity_owned = len(eq.units)
    db.session.commit()
    return jsonify({'success': True, 'quantity_owned': eq.quantity_owned})


def _sync_quantity(eq):
    """Once an item tracks units, it owns at least that many."""
    if len(eq.units) > (eq.quantity_owned or 0):
        eq.quantity_owned = len(eq.units)


@equipment_bp.route('/equipment/unit/<int:uid>', methods=['PUT'])
@login_required
@crew_required
def update_unit(uid):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    u    = EquipmentUnit.query.get_or_404(uid)
    data = request.get_json(silent=True) or {}
    if 'asset_tag' in data:
        tag = (data.get('asset_tag') or '').strip()
        if not tag:
            return jsonify({'error': 'Asset tag is required'}), 400
        if _tag_taken(tag, exclude_unit_id=u.id):
            return jsonify({'error': f'Asset tag "{tag}" is already used by another unit or item'}), 409
        u.asset_tag = tag
    if 'status' in data:
        status = _clean_status(data.get('status'))
        if status is None:
            return jsonify({'error': 'Unknown status'}), 400
        if status != (u.status or 'available'):
            # Quarantine has its own record (who, why, what was decided), so it can't be
            # switched on or off by editing the status field.
            if status == 'quarantined':
                return jsonify({'error': 'Use “Report a problem” to take an item out of use'}), 400
            if u.status == 'quarantined':
                return jsonify({'error': f'{u.asset_tag} is out of use. Mark it as checked first'}), 409
            co = u.open_checkout
            if co and status == 'retired':
                return jsonify({'error': f'{u.asset_tag} is still out on {co.title}. '
                                         'Scan it back in before retiring it, or mark it lost'}), 409
            if co and status == 'lost':
                # It never came back: close the check-out so it stops showing as out
                co.returned_at, co.returned_by = datetime.now(), current_user.username
                note = 'Never came back: marked lost'
                co.notes = f'{co.notes}\n{note}' if co.notes else note
        u.status = status
    if 'serial_number' in data:
        u.serial_number = (data.get('serial_number') or '').strip() or None
    if 'notes' in data:
        u.notes = (data.get('notes') or '').strip() or None
    db.session.commit()
    return jsonify({'success': True, 'unit': u.to_dict()})


@equipment_bp.route('/equipment/unit/<int:uid>', methods=['DELETE'])
@login_required
@crew_required
def delete_unit(uid):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    u = EquipmentUnit.query.get_or_404(uid)
    eq = u.equipment
    data = request.get_json(silent=True) or {}
    co = u.open_checkout
    if co:
        return jsonify({'error': f'{u.asset_tag} is checked out to {co.title}. Scan it back in first, '
                                 'or mark it lost', 'conflict': 'out'}), 409
    if u.is_case and u.case_contents:
        n = len(u.case_contents)
        return jsonify({'error': f'{u.asset_tag} has {n} item{"" if n == 1 else "s"} packed in it. '
                                 'Unpack the case first', 'conflict': 'case_not_empty'}), 409
    if not data.get('confirm'):
        lose = []
        n = len(u.checkouts)
        if n:
            lose.append(f'{n} check-out{"" if n == 1 else "s"}')
        n = len(u.maintenance) + len(u.fault_reports) + len(u.quarantines)
        if n:
            lose.append(f'{n} repair, test or fault record{"" if n == 1 else "s"}')
        why = []
        if lose:
            why.append(f'Its history ({" and ".join(lose)}) will be erased. To keep it, set the '
                       'status to Retired or Lost instead')
        if u.case_link:
            why.append(f'It is packed in case {u.case_link.case.asset_tag}, which will list one item fewer')
        if u.label_printed_at:
            why.append('Its printed label will stop working')
        if why:
            return jsonify({'error': f'Delete {u.asset_tag}? ' + '. '.join(why) + '.',
                            'conflict': 'confirm_delete', 'needs_confirm': True,
                            'can_retire': bool(lose)}), 409
    for q in u.quarantines:
        if q.photo:
            _remove_file(q.photo)
    eq.units.remove(u)                       # delete-orphan removes the row
    # Keep the stored count in step, so the type doesn't report an item as untagged
    eq.quantity_owned = max(len(eq.units), (eq.quantity_owned or 1) - 1)
    db.session.commit()
    return jsonify({'success': True})


@equipment_bp.route('/equipment/unit/<int:uid>/json')
@login_required
@crew_required
def unit_json(uid):
    return jsonify(_unit_payload(EquipmentUnit.query.get_or_404(uid)))


@equipment_bp.route('/equipment/unit/tag/<path:tag>')
@login_required
@crew_required
def unit_by_tag(tag):
    u = _unit_by_tag(tag)
    if not u:
        return jsonify({'error': 'Unit not found'}), 404
    return jsonify(_unit_payload(u))


@equipment_bp.route('/equipment/unit/<int:uid>/view')
def unit_view_public(uid):
    """Target of a unit QR code. Crew land on the item page with the unit highlighted."""
    u = EquipmentUnit.query.get_or_404(uid)
    if current_user.is_authenticated and request.args.get('report'):
        return redirect(url_for('unit_tracking.fault_form', uid=u.id))
    if current_user.is_authenticated and u.is_case:
        return redirect(url_for('cases.case_page', uid=u.id))
    if current_user.is_authenticated:
        return redirect(url_for('equipment.equipment_detail', id=u.equipment_id, unit=u.id)
                        + f'#unit-{u.id}')
    from flask import current_app
    from utils import get_organization
    org = get_organization() or {}
    org_name = current_app.config.get('ORG_NAME') or org.get('name', 'ShowWise')
    return render_template(
        'crew/equipment_detail_public.html',
        item=u.equipment, unit=u,
        organisation_name=org_name,
        login_url=url_for('auth.login', next=request.url),
        fault_url=url_for('auth.login', next=url_for('unit_tracking.fault_form', uid=u.id)),
    )


# ---------------------------------------------------------------------------
# Add / Update / Delete
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/add', methods=['POST'])
@login_required
@crew_required
def add_equipment():
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    data    = request.get_json(silent=True) or {}
    barcode = (data.get('barcode') or '').strip()
    name    = (data.get('name') or '').strip()
    if not barcode or not name:
        return jsonify({'error': 'Name and barcode are required'}), 400
    if _tag_taken(barcode):
        return jsonify({'error': f'Barcode "{barcode}" is already used by another item'}), 409
    tracking = (data.get('tracking') or 'bulk').strip().lower()
    if data.get('is_case'):
        tracking = 'individual'               # every case has its own label
    if tracking not in TRACKING_MODES:
        return jsonify({'error': 'Tracking must be individual or bulk'}), 400
    qty = _clean_quantity(data.get('quantity_owned'), 1)
    if tracking == 'individual' and qty > 500:
        return jsonify({'error': 'Add at most 500 individual items at a time'}), 400
    eq = Equipment(
        barcode=barcode, name=name,
        category=data.get('category', ''), location=data.get('location', ''),
        notes=data.get('notes', ''), quantity_owned=qty, tracking=tracking,
        is_case=bool(data.get('is_case')),
    )
    db.session.add(eq)
    db.session.flush()
    if tracking == 'individual':
        _create_units(eq, qty)
    db.session.commit()
    return jsonify({'success': True, 'id': eq.id, 'item': eq.to_dict()})


def _clean_quantity(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


@equipment_bp.route('/equipment/update/<int:id>', methods=['PUT'])
@login_required
@crew_required
def update_equipment(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq   = Equipment.query.get_or_404(id)
    data = request.get_json(silent=True) or {}
    eq.name           = data.get('name',           eq.name)
    eq.category       = data.get('category',       eq.category)
    eq.location       = data.get('location',       eq.location)
    eq.notes          = data.get('notes',          eq.notes)
    if 'is_case' in data:
        want_case = bool(data.get('is_case'))
        if not want_case and eq.is_case and any(u.case_contents for u in eq.units):
            return jsonify({'error': 'Some of these cases still have items packed in them. Unpack them first'}), 409
        if want_case and not eq.is_individual and (eq.tracking or 'bulk') == 'bulk' \
                and (data.get('tracking') or 'bulk') != 'individual':
            return jsonify({'error': 'Cases are tracked one by one. Switch to individual items first'}), 409
        eq.is_case = want_case

    tracking = (data.get('tracking') or eq.tracking_mode).strip().lower()
    if tracking not in TRACKING_MODES:
        return jsonify({'error': 'Tracking must be individual or bulk'}), 400
    if tracking != eq.tracking_mode:
        if tracking == 'bulk':
            if eq.units:
                n = len(eq.units)
                return jsonify({'error': f'This type has {n} tagged item{"" if n == 1 else "s"}. '
                                         'Remove them before switching to counting only'}), 409
        else:
            if BulkCheckout.query.filter_by(equipment_id=eq.id, returned_at=None).first():
                return jsonify({'error': 'Some of this type is checked out by count. '
                                         'Return it before switching to individual items'}), 409
            want = _clean_quantity(data.get('quantity_owned'), eq.quantity_owned or 1) or 1
            if want > 500:
                return jsonify({'error': 'Add at most 500 individual items at a time'}), 400
            eq.quantity_owned = want
            _create_units(eq, want)
        eq.tracking = tracking
    if tracking == 'bulk' and 'quantity_owned' in data:
        # For individual types the count is the items themselves, not a number you type
        want = _clean_quantity(data.get('quantity_owned'), eq.quantity_owned)
        out = sum(b.outstanding for b in eq.bulk_checkouts if b.returned_at is None)
        if want < out:
            db.session.rollback()
            return jsonify({'error': f'{out} {eq.name} {"is" if out == 1 else "are"} checked out right now, '
                                     f'so you own at least {out}. Bring them back in (or close the check-out '
                                     'short, which writes off what was lost) before lowering the count'}), 409
        eq.quantity_owned = want
    db.session.commit()
    return jsonify({'success': True, 'item': eq.to_dict()})


@equipment_bp.route('/equipment/delete/<int:id>', methods=['DELETE'])
@login_required
@crew_required
def delete_equipment(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)
    out = sum(1 for u in eq.units if u.open_checkout) + \
        sum(b.outstanding for b in eq.bulk_checkouts if b.returned_at is None)
    if out:
        return jsonify({'error': f'{out} {eq.name} {"is" if out == 1 else "are"} checked out. '
                                 'Bring everything back in before deleting this type'}), 409
    if eq.is_case and any(u.case_contents for u in eq.units):
        return jsonify({'error': 'Some of these cases still have items packed in them. Unpack them first'}), 409
    history = sum(len(u.checkouts) for u in eq.units) + len(eq.bulk_checkouts)
    if history and not (request.get_json(silent=True) or {}).get('confirm'):
        return jsonify({'error': f'Delete {eq.name}? Its {history} check-out record{"" if history == 1 else "s"} '
                                 'and every item’s repair and test history will be erased, and its printed '
                                 'labels will stop working.', 'conflict': 'confirm_delete', 'needs_confirm': True}), 409
    if eq.picture:
        _remove_file(eq.picture)
    if eq.location_picture:
        _remove_file(eq.location_picture)
    for u in eq.units:
        for q in u.quarantines:
            if q.photo:
                _remove_file(q.photo)
    db.session.delete(eq)
    db.session.commit()
    return jsonify({'success': True})


# ---------------------------------------------------------------------------
# Equipment picture (photo of the item)
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>/picture', methods=['POST'])
@login_required
@crew_required
def upload_equipment_picture(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)

    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    if not _allowed_image(file.filename):
        return jsonify({'error': 'Invalid file type. Allowed: png, jpg, jpeg, gif, webp'}), 400
    from services.upload_security import is_real_image
    if not is_real_image(file):
        return jsonify({'error': 'That file is not a valid image'}), 400

    os.makedirs(EQUIPMENT_PICS_FOLDER, exist_ok=True)

    if eq.picture:
        _remove_file(eq.picture)

    ext      = file.filename.rsplit('.', 1)[1].lower()
    filename = f"equipment_{id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
    file.save(os.path.join(EQUIPMENT_PICS_FOLDER, filename))

    eq.picture = f"equipment/{filename}"
    db.session.commit()
    return jsonify({'success': True, 'picture_url': url_for('equipment.serve_equipment_picture', id=id)})


@equipment_bp.route('/equipment/<int:id>/picture', methods=['DELETE'])
@login_required
@crew_required
def delete_equipment_picture(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)
    if eq.picture:
        _remove_file(eq.picture)
        eq.picture = None
        db.session.commit()
    return jsonify({'success': True})


@equipment_bp.route('/equipment/<int:id>/picture/view')
def serve_equipment_picture(id):
    eq = Equipment.query.get_or_404(id)
    if not eq.picture:
        return '', 404
    try:
        return send_from_directory(UPLOAD_FOLDER, eq.picture)
    except Exception:
        return '', 404


# ---------------------------------------------------------------------------
# Location picture (photo of the storage location)  ← NEW
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>/location-picture', methods=['POST'])
@login_required
@crew_required
def upload_equipment_location_picture(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)

    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    if not _allowed_image(file.filename):
        return jsonify({'error': 'Invalid file type. Allowed: png, jpg, jpeg, gif, webp'}), 400
    from services.upload_security import is_real_image
    if not is_real_image(file):
        return jsonify({'error': 'That file is not a valid image'}), 400

    os.makedirs(EQUIPMENT_PICS_FOLDER, exist_ok=True)

    if eq.location_picture:
        _remove_file(eq.location_picture)

    ext      = file.filename.rsplit('.', 1)[1].lower()
    filename = f"equipment_loc_{id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
    file.save(os.path.join(EQUIPMENT_PICS_FOLDER, filename))

    eq.location_picture = f"equipment/{filename}"
    db.session.commit()
    return jsonify({'success': True,
                    'location_picture_url': url_for('equipment.serve_equipment_location_picture', id=id)})


@equipment_bp.route('/equipment/<int:id>/location-picture', methods=['DELETE'])
@login_required
@crew_required
def delete_equipment_location_picture(id):
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    eq = Equipment.query.get_or_404(id)
    if eq.location_picture:
        _remove_file(eq.location_picture)
        eq.location_picture = None
        db.session.commit()
    return jsonify({'success': True})


@equipment_bp.route('/equipment/<int:id>/location-picture/view')
def serve_equipment_location_picture(id):
    eq = Equipment.query.get_or_404(id)
    if not eq.location_picture:
        return '', 404
    try:
        return send_from_directory(UPLOAD_FOLDER, eq.location_picture)
    except Exception:
        return '', 404


# ---------------------------------------------------------------------------
# CSV import and export
# ---------------------------------------------------------------------------
# The export is a full backup a spreadsheet can open: one row per counted type, and one row per
# tagged item (asset tag, serial, status, the case it is packed in) for individually tracked
# types. Importing it back re-creates the same tags, so printed stickers keep working. Rows whose
# barcode already exists update that type instead of being skipped.

CSV_COLUMNS = ('barcode', 'name', 'category', 'location', 'notes', 'quantity_owned', 'tracking',
               'is_case', 'asset_tag', 'serial_number', 'unit_status', 'in_case')
_CSV_ALIASES = {'quantity': 'quantity_owned', 'qty': 'quantity_owned', 'owned': 'quantity_owned',
                'track': 'tracking', 'tag': 'asset_tag', 'serial': 'serial_number',
                'status': 'unit_status', 'case': 'in_case'}
MAX_CSV_UNITS = 500


def _csv_text(raw):
    """Bytes from an upload as text. Excel's "CSV UTF-8" starts with a byte-order mark, which
    utf-8-sig drops (otherwise the first heading reads "﻿barcode" and matches nothing)."""
    for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('latin-1', errors='replace')


def _csv_rows(text):
    """(headings, rows as dicts with normalised keys). Comma, semicolon (European Excel) or tab."""
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample.splitlines()[0] if sample else ',', delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text, newline=None), dialect)
    rows = list(reader)
    if not rows:
        return [], []
    heads = []
    for h in rows[0]:
        k = (h or '').strip().lower().replace(' ', '_').replace('-', '_')
        heads.append(_CSV_ALIASES.get(k, k))
    out = []
    for i, r in enumerate(rows[1:], start=2):
        if not any((c or '').strip() for c in r):
            continue
        d = {heads[j]: (r[j] or '').strip() for j in range(min(len(heads), len(r))) if heads[j]}
        d['_row'] = i
        out.append(d)
    return heads, out


def _csv_count(value, label):
    """A whole number from a cell, or ValueError saying what is wrong with it."""
    v = (value or '').strip()
    if not v:
        return None
    if not v.isdigit():
        raise ValueError(f'{label} “{v}” is not a whole number')
    return int(v)


def _truthy(v):
    return (v or '').strip().lower() in ('1', 'true', 'yes', 'y', 'case')


@equipment_bp.route('/equipment/import-csv', methods=['POST'])
@login_required
@crew_required
def import_csv():
    """Add and update equipment from a CSV (see CSV_COLUMNS). Answers what happened to every
    row: {imported, updated, skipped, errors: ["Row 4: …"], rows: [{row, code, outcome, message}]}."""
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    heads, rows = _csv_rows(_csv_text(request.files['file'].stream.read()))
    if 'barcode' not in heads or 'name' not in heads:
        found = ', '.join(h for h in heads if h) or 'none'
        return jsonify({'error': f'The first row needs “barcode” and “name” headings. Found: {found}. '
                                 'Download the template to see the layout.'}), 400

    report = []

    def note(row, code, outcome, message=''):
        report.append({'row': row['_row'], 'code': code, 'outcome': outcome, 'message': message})

    def find_type(code):
        return Equipment.query.filter(db.func.lower(Equipment.barcode) == code.lower()).first()

    unit_barcodes = {r.get('barcode', '').lower() for r in rows if r.get('asset_tag')}
    seen_types, touched, case_links = set(), {}, []
    try:
        for row in rows:
            code, name = row.get('barcode', ''), row.get('name', '')
            if not code:
                note(row, '', 'skipped', 'No barcode')
                continue
            tag = row.get('asset_tag', '')
            try:
                qty = _csv_count(row.get('quantity_owned'), 'Quantity')
            except ValueError as e:
                note(row, code, 'error', str(e))
                continue
            tracking_cell = row.get('tracking', '').lower()
            individual = tracking_cell.startswith('indiv') or bool(tag) or _truthy(row.get('is_case'))

            eq = touched.get(code.lower()) or find_type(code)
            if tag:
                # ── one tagged item ──────────────────────────────────────────
                if eq is None:
                    if not name:
                        note(row, tag, 'error', 'No name for its type')
                        continue
                    if _tag_taken(code):
                        note(row, code, 'error', f'Barcode {code} is already an item’s asset tag')
                        continue
                    eq = Equipment(barcode=code, name=name, category=row.get('category', ''),
                                   location=row.get('location', ''), notes=row.get('notes', ''),
                                   quantity_owned=0, tracking='individual',
                                   is_case=_truthy(row.get('is_case')))
                    db.session.add(eq)
                    db.session.flush()
                    note(row, code, 'added', f'New type {name}')
                touched[code.lower()] = eq
                status = (row.get('unit_status') or 'available').strip().lower()
                status = {'out_of_use': 'quarantined', 'in_repair': 'repair'}.get(status.replace(' ', '_'), status)
                if status not in UNIT_STATUSES or status == 'quarantined':
                    status = 'repair' if status == 'quarantined' else None
                if status is None:
                    note(row, tag, 'error', f'Unknown status “{row.get("unit_status")}”')
                    continue
                unit = _unit_by_tag(tag)
                if unit is not None:
                    if unit.equipment_id != eq.id:
                        note(row, tag, 'error', f'{tag} is already a {unit.equipment.name}')
                        continue
                    if row.get('serial_number'):
                        unit.serial_number = row['serial_number']
                    if row.get('unit_status') and unit.status != 'quarantined' and not unit.open_checkout:
                        unit.status = status
                    note(row, tag, 'updated')
                else:
                    if _tag_taken(tag):
                        note(row, tag, 'error', f'{tag} is already the barcode of a type')
                        continue
                    eq.units.append(EquipmentUnit(asset_tag=tag, status=status,
                                                  serial_number=row.get('serial_number') or None))
                    eq.tracking = 'individual'
                    note(row, tag, 'added')
                if row.get('in_case'):
                    case_links.append((row, tag, row['in_case']))
                continue

            # ── a type (one row per type) ────────────────────────────────────
            if code.lower() in seen_types:
                note(row, code, 'skipped', 'This barcode is in the file twice')
                continue
            seen_types.add(code.lower())
            if eq is None:
                if not name:
                    note(row, code, 'skipped', 'No name')
                    continue
                if _tag_taken(code):
                    note(row, code, 'error', f'{code} is already an item’s asset tag')
                    continue
                make = 0
                if individual and code.lower() not in unit_barcodes:
                    make = 1 if qty is None else qty
                    if make > MAX_CSV_UNITS:
                        note(row, code, 'error', f'{make} tagged items is more than {MAX_CSV_UNITS}. '
                                                 'Import it as counted (bulk), or add the items in batches')
                        continue
                eq = Equipment(barcode=code, name=name, category=row.get('category', ''),
                               location=row.get('location', ''), notes=row.get('notes', ''),
                               quantity_owned=(qty if qty is not None else 1) if not individual else make,
                               tracking='individual' if individual else 'bulk',
                               is_case=_truthy(row.get('is_case')))
                db.session.add(eq)
                db.session.flush()
                if make:
                    _create_units(eq, make)
                touched[code.lower()] = eq
                note(row, code, 'added')
                continue

            # an existing type: update what the row fills in
            touched[code.lower()] = eq
            changed, notes_ = [], []
            for key in ('name', 'category', 'location', 'notes'):
                if row.get(key) and row[key] != (getattr(eq, key) or ''):
                    setattr(eq, key, row[key])
                    changed.append(key)
            if qty is not None:
                if eq.is_individual:
                    if qty != len(eq.units) and code.lower() not in unit_barcodes:
                        notes_.append(f'quantity left at {eq.owned}: tagged items are added on its page')
                else:
                    out = sum(b.outstanding for b in eq.bulk_checkouts if b.returned_at is None)
                    if qty < out:
                        notes_.append(f'quantity left at {eq.quantity_owned}: {out} are checked out')
                    elif qty != eq.quantity_owned:
                        changed.append(f'quantity {eq.quantity_owned} → {qty}')
                        eq.quantity_owned = qty
            if tracking_cell and ('individual' if tracking_cell.startswith('indiv') else 'bulk') != eq.tracking_mode:
                notes_.append(f'tracking left as {eq.tracking_mode} (change it on its page)')
            if changed:
                note(row, code, 'updated', ', '.join(changed) + ('; ' + '; '.join(notes_) if notes_ else ''))
            else:
                note(row, code, 'skipped', '; '.join(notes_) or 'Already up to date')

        db.session.flush()
        from routes.cases import add_to_case
        for row, tag, case_tag in case_links:
            unit, case = _unit_by_tag(tag), _unit_by_tag(case_tag)
            if not case or not case.is_case:
                note(row, tag, 'error', f'Case {case_tag} not found, so {tag} was not packed')
                continue
            if unit.case_link and unit.case_link.case_id == case.id:
                continue
            _, err = add_to_case(case, unit, move=True)
            if err:
                note(row, tag, 'error', err[0])
        for eq in touched.values():
            if eq.is_individual:
                eq.quantity_owned = len(eq.units)
        db.session.commit()
    except Exception as exc:                 # noqa: BLE001
        db.session.rollback()
        return jsonify({'error': f'Import failed, nothing was changed: {exc}'}), 400

    report.sort(key=lambda r: r['row'])
    count = lambda o: sum(1 for r in report if r['outcome'] == o)
    return jsonify({'success': True, 'imported': count('added'), 'updated': count('updated'),
                    'skipped': count('skipped'), 'failed': count('error'),
                    'errors': [f"Row {r['row']} ({r['code']}): {r['message']}" for r in report if r['outcome'] == 'error'],
                    'rows': report})


@equipment_bp.route('/equipment/export.csv')
@login_required
@crew_required
def export_csv():
    """Everything needed to rebuild the equipment list: types, tagged items, cases."""
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for eq in sorted(Equipment.query.all(), key=lambda e: (e.name or '').lower()):
        base = [eq.barcode, eq.name, eq.category or '', eq.location or '', eq.notes or '']
        case = 'yes' if eq.is_case else ''
        if not eq.is_individual or not eq.units:
            w.writerow(base + [eq.owned, eq.tracking_mode, case, '', '', '', ''])
            continue
        for u in eq.units:
            w.writerow(base + [eq.owned, 'individual', case, u.asset_tag, u.serial_number or '',
                               u.status or 'available', u.case_link.case.asset_tag if u.case_link else ''])
    data = '﻿' + buf.getvalue()          # Excel opens it as UTF-8
    return send_file(io.BytesIO(data.encode('utf-8')), mimetype='text/csv', as_attachment=True,
                     download_name=f'equipment_{datetime.now():%Y-%m-%d}.csv')


# ---------------------------------------------------------------------------
# Barcodes
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/barcodes')
@login_required
@crew_required
def barcode_page():
    """The separate QR generator page is gone: labels are printed from the equipment list."""
    return redirect(url_for('equipment.equipment_manage', labels=1))


@equipment_bp.route('/equipment/generate-barcodes', methods=['POST'])
@equipment_bp.route('/equipment/generate-qrcodes', methods=['POST'])
@login_required
@crew_required
def generate_barcodes():
    """Generate PDF of QR equipment tags (portrait or landscape) in custom mm sizes."""
    if not current_user.is_admin:
        return jsonify({'error': 'Admin access required'}), 403
    try:
        import tempfile
        import qrcode
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas as rl_canvas
        from reportlab.lib.units import mm
        from reportlab.lib import colors

        data          = request.json
        equipment_ids = data.get('equipment_ids', [])
        layout        = data.get('layout', 'portrait')
        card_w_mm     = float(data.get('card_width_mm',  60 if layout == 'portrait' else 90))
        card_h_mm     = float(data.get('card_height_mm', 80 if layout == 'portrait' else 55))
        from routes.unit_tracking import public_base_url, remember_label_host
        base_url      = (data.get('base_url') or public_base_url()).rstrip('/')

        # 'item' (alias 'group'): one group label per type, for the case or shelf.
        # 'unit': one label per individual item.  'both': group label, then its items.
        mode          = data.get('mode', 'item')
        if mode == 'group':
            mode = 'item'
        if mode not in ('item', 'unit', 'both'):
            return jsonify({'error': 'Unknown label type'}), 400
        unit_ids      = data.get('unit_ids', [])
        if not equipment_ids and not unit_ids:
            return jsonify({'error': 'No equipment selected'}), 400

        def _group_tag(e):
            n = e.owned if e.is_individual else 0
            label = f"GROUP · {e.barcode or f'ID-{e.id}'}" + (f' · {n} items' if n > 1 else '')
            return (f'item {e.id}', e.name, label, f'{base_url}/equipment/{e.id}/view')

        def _unit_tag(u):
            return (f'unit {u.id}', u.equipment.name, f'# {u.asset_tag}',
                    f'{base_url}/equipment/unit/{u.id}/view')

        items = (Equipment.query.filter(Equipment.id.in_(equipment_ids)).all() if equipment_ids else [])
        items.sort(key=lambda e: e.name.lower())
        picked = (EquipmentUnit.query.filter(EquipmentUnit.id.in_(unit_ids)).all() if unit_ids else [])

        # Each tag: (log id, name, asset label, QR url)
        tags = []
        if mode == 'item':
            if not items:                      # asked for group labels of specific items
                items = sorted({u.equipment for u in picked}, key=lambda e: e.name.lower())
            tags = [_group_tag(e) for e in items]
            if not tags:
                return jsonify({'error': 'No equipment found'}), 404
        else:
            by_type = {}
            for u in picked:
                by_type.setdefault(u.equipment_id, []).append(u)
            types = {e.id: e for e in items}
            for u in picked:
                types.setdefault(u.equipment_id, u.equipment)
            for e in sorted(types.values(), key=lambda e: e.name.lower()):
                units = by_type.get(e.id) if e.id in by_type else list(e.units)
                units = sorted(units, key=lambda u: u.asset_tag)
                if mode == 'both':
                    tags.append(_group_tag(e))
                tags.extend(_unit_tag(u) for u in units)
            if not tags:
                return jsonify({'error': 'The selected types have no individual items yet. '
                                         'Add items on the type page, or print group labels.'}), 404

        # Org name
        from flask import current_app
        try:
            from utils import get_organization
            org = get_organization() or {}
        except Exception:
            org = {}
        org_name = current_app.config.get('ORG_NAME') or org.get('name', 'ShowWise')

        card_w = card_w_mm * mm
        card_h = card_h_mm * mm
        gap    = 4 * mm
        margin = 8 * mm
        pw, ph = A4

        cols = max(1, int((pw - 2 * margin + gap) / (card_w + gap)))
        rows = max(1, int((ph - 2 * margin + gap) / (card_h + gap)))

        pdf_buffer = io.BytesIO()
        c = rl_canvas.Canvas(pdf_buffer, pagesize=A4)

        BLACK    = colors.black
        WHITE    = colors.white
        MID_GREY = colors.HexColor('#666666')

        LEADING = 1.15  # line height as a multiple of font size

        def _wrap(text, font, size, width):
            """Greedy word-wrap measured in real glyph widths. Words wider than
            the column are broken mid-word so nothing ever overflows."""
            sw = lambda s: c.stringWidth(s, font, size)
            lines, cur = [], ''
            for word in text.split():
                cand = f'{cur} {word}' if cur else word
                if sw(cand) <= width:
                    cur = cand
                    continue
                if cur:
                    lines.append(cur)
                    cur = ''
                while sw(word) > width and len(word) > 1:
                    cut = len(word) - 1
                    while cut > 1 and sw(word[:cut]) > width:
                        cut -= 1
                    lines.append(word[:cut])
                    word = word[cut:]
                cur = word
            if cur:
                lines.append(cur)
            return lines or ['']

        def _ellipsize(text, font, size, width):
            if c.stringWidth(text, font, size) <= width:
                return text
            while text and c.stringWidth(text + '…', font, size) > width:
                text = text[:-1]
            return text.rstrip() + '…'

        def _fit_text(text, font, max_size, min_size, width, max_lines,
                      max_height=None):
            """Pick the largest font size (max_size → min_size) at which `text`
            wraps into ≤ max_lines lines within `width` (and `max_height`).
            If it still doesn't fit at min_size, the last line is ellipsized."""
            text  = (text or '').strip()
            width = max(width, 1)
            size  = max_size
            while True:
                lines = _wrap(text, font, size, width)
                n_ok  = len(lines) <= max_lines
                h_ok  = max_height is None or len(lines) * size * LEADING <= max_height
                if (n_ok and h_ok) or size <= min_size:
                    break
                size = max(min_size, size - 0.5)
            if max_height is not None:
                max_lines = max(1, min(max_lines, int(max_height // (size * LEADING))))
            if len(lines) > max_lines:
                rest  = ' '.join(lines[max_lines - 1:])
                lines = lines[:max_lines - 1] + [_ellipsize(rest, font, size, width)]
            return size, lines

        def _centred_string(text, font, size, cx, y, width):
            c.setFont(font, size)
            tw = c.stringWidth(text, font, size)
            c.drawString(cx + (width - tw) / 2, y, text)

        def _centred_lines(lines, font, size, cx, top_y, width):
            """Draw centred lines; top_y is the top of the text block."""
            for i, line in enumerate(lines):
                baseline = top_y - size * 0.8 - i * size * LEADING
                _centred_string(line, font, size, cx, baseline, width)

        # ── PORTRAIT ────────────────────────────────────────────────────────
        #
        #  ┌──────────────────────┐
        #  │                      │
        #  │     Item Name        │  ← bold, centred, top
        #  │                      │
        #  │  ┌────────────────┐  │
        #  │  │                │  │
        #  │  │    QR CODE     │  │  ← large, centred, rounded bg
        #  │  │                │  │
        #  │  └────────────────┘  │
        #  │                      │
        #  │      # ASSET-001     │  ← centred asset number
        #  │                      │
        #  ├──────────────────────┤  ← thin divider
        #  │     Organisation     │  ← small grey footer
        #  └──────────────────────┘
        #
        def _draw_portrait(cx, cy, name, asset_label, qr_path):
            pad      = 3   * mm
            footer_h = 6.5 * mm
            asset_h  = 6   * mm
            border_r = 4   * mm
            text_w   = card_w - 2 * pad - 2 * mm   # keep clear of rounded corners

            # Card outline — thick enough to feel like a tag
            c.setStrokeColor(BLACK)
            c.setLineWidth(1.2)
            c.roundRect(cx, cy, card_w, card_h, border_r, stroke=1, fill=0)

            # ── Item name (top, bold, centred, wrapped up to 3 lines) ──
            # Name may use at most ~35% of the card height; the QR shrinks to fit.
            name_max  = max(8, min(13, int(card_w / 5.5)))
            name_size, name_lines = _fit_text(
                name, 'Helvetica-Bold', name_max, 6, text_w, 3,
                max_height=card_h * 0.35)
            name_h = len(name_lines) * name_size * LEADING + 3 * mm
            c.setFillColor(BLACK)
            _centred_lines(name_lines, 'Helvetica-Bold', name_size,
                           cx + (card_w - text_w) / 2,
                           cy + card_h - pad - 1.5 * mm, text_w)

            # ── QR code (centred, with rounded light-grey background) ──
            body_h   = card_h - name_h - footer_h - asset_h - 2 * pad
            qr_size  = max(8 * mm, min(card_w - 6 * pad, body_h - 2 * pad))
            qr_x     = cx + (card_w - qr_size) / 2
            qr_y     = cy + footer_h + asset_h + (body_h - qr_size) / 2 + pad * 0.5

            # Rounded grey background behind QR
            bg_pad = 2 * mm
            c.setFillColor(colors.HexColor('#eeeeee'))
            c.roundRect(qr_x - bg_pad, qr_y - bg_pad,
                        qr_size + 2 * bg_pad, qr_size + 2 * bg_pad,
                        3 * mm, stroke=0, fill=1)

            c.drawImage(qr_path, qr_x, qr_y,
                        width=qr_size, height=qr_size,
                        preserveAspectRatio=True, mask='auto')

            # ── Asset number (centred, under QR) ──
            asset_size, asset_lines = _fit_text(asset_label, 'Helvetica', 7, 5, text_w, 1)
            asset_y     = cy + footer_h + pad * 0.8
            c.setFillColor(MID_GREY)
            _centred_string(asset_lines[0], 'Helvetica', asset_size,
                            cx, asset_y, card_w)

            # ── Divider above footer ──
            c.setStrokeColor(colors.HexColor('#cccccc'))
            c.setLineWidth(0.5)
            c.line(cx + pad, cy + footer_h - 0.8 * mm,
                   cx + card_w - pad, cy + footer_h - 0.8 * mm)

            # ── Organisation footer (centred, grey) ──
            c.setFillColor(MID_GREY)
            org_size, org_lines = _fit_text(org_name, 'Helvetica', 6.5, 5, text_w, 1)
            _centred_string(org_lines[0], 'Helvetica', org_size,
                            cx, cy + 2 * mm, card_w)

        # ── LANDSCAPE ───────────────────────────────────────────────────────
        #
        #  ┌──────────────────────────────────────┐
        #  │        │   Item Name (bold)           │
        #  │   QR   │                              │
        #  │        │   # ASSET-001 (centred-ish)  │
        #  ├────────┴─────────────────────────────┤
        #  │              Organisation             │
        #  └──────────────────────────────────────┘
        #
        def _draw_landscape(cx, cy, name, asset_label, qr_path):
            pad      = 2.5 * mm
            footer_h = 5.5 * mm
            border_r = 4   * mm

            body_h = card_h - footer_h

            # Card outline
            c.setStrokeColor(BLACK)
            c.setLineWidth(1.2)
            c.roundRect(cx, cy, card_w, card_h, border_r, stroke=1, fill=0)

            # ── QR with rounded grey background (left) ──
            # Never let the QR eat more than ~half the width, so text has room.
            qr_size = min(body_h - 2 * pad, card_w * 0.5)
            qr_x    = cx + pad
            qr_y    = cy + footer_h + (body_h - qr_size) / 2

            bg_pad = 1.5 * mm
            c.setFillColor(colors.HexColor('#eeeeee'))
            c.roundRect(qr_x - bg_pad, qr_y - bg_pad,
                        qr_size + 2 * bg_pad, qr_size + 2 * bg_pad,
                        2.5 * mm, stroke=0, fill=1)

            c.drawImage(qr_path, qr_x, qr_y,
                        width=qr_size, height=qr_size,
                        preserveAspectRatio=True, mask='auto')

            # ── Text block (right of QR) ──
            text_x  = cx + qr_size + 3 * pad
            text_w  = max(10 * mm, card_w - (qr_size + 4 * pad))
            mid_y   = cy + footer_h + body_h / 2
            text_max_h = body_h - 2 * pad
            line_gap   = 2 * mm

            # Asset number — one line, shrunk/ellipsized to the column width
            asset_size, asset_lines = _fit_text(asset_label, 'Helvetica', 7, 5, text_w, 1)
            asset_block = asset_size * LEADING

            # Item name — bold, wrapped (up to 4 lines) in the space left over
            name_max  = max(8, min(12, int(text_w / 6)))
            name_size, name_lines = _fit_text(
                name, 'Helvetica-Bold', name_max, 6, text_w, 4,
                max_height=text_max_h - asset_block - line_gap)
            name_block = len(name_lines) * name_size * LEADING

            # Centre the name + asset block vertically beside the QR
            top_y = mid_y + (name_block + line_gap + asset_block) / 2
            c.setFillColor(BLACK)
            _centred_lines(name_lines, 'Helvetica-Bold', name_size,
                           text_x, top_y, text_w)
            c.setFillColor(MID_GREY)
            _centred_lines(asset_lines, 'Helvetica', asset_size,
                           text_x, top_y - name_block - line_gap, text_w)

            # ── Divider above footer ──
            c.setStrokeColor(colors.HexColor('#cccccc'))
            c.setLineWidth(0.5)
            c.line(cx + pad, cy + footer_h - 0.5 * mm,
                   cx + card_w - pad, cy + footer_h - 0.5 * mm)

            # ── Organisation footer ──
            c.setFillColor(MID_GREY)
            org_size, org_lines = _fit_text(org_name, 'Helvetica', 6.5, 5,
                                            card_w - 2 * pad - 2 * mm, 1)
            _centred_string(org_lines[0], 'Helvetica', org_size,
                            cx, cy + 1.5 * mm, card_w)

        # ── Paginate and render ───────────────────────────────────────────────
        col_idx = 0
        row_idx = 0

        for tag_key, name, asset_label, url in tags:
            try:
                qr  = qrcode.QRCode(version=1, box_size=10, border=2,
                                    error_correction=qrcode.constants.ERROR_CORRECT_M)
                qr.add_data(url)
                qr.make(fit=True)
                img = qr.make_image(fill_color='black', back_color='white')
                with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as tmp:
                    img.save(tmp.name)
                    qr_path = tmp.name

                cx = margin + col_idx * (card_w + gap)
                cy = ph - margin - card_h - row_idx * (card_h + gap)

                if layout == 'landscape':
                    _draw_landscape(cx, cy, name, asset_label, qr_path)
                else:
                    _draw_portrait(cx, cy, name, asset_label, qr_path)

                try:
                    os.remove(qr_path)
                except Exception:
                    pass

            except Exception as exc:
                print(f"QR tag error for {tag_key}: {exc}")

            col_idx += 1
            if col_idx >= cols:
                col_idx = 0
                row_idx += 1
                if row_idx >= rows:
                    c.showPage()
                    row_idx = 0

        c.save()
        pdf_buffer.seek(0)
        remember_label_host(base_url)
        db.session.commit()
        filename = f"equipment_{'unit_' if mode == 'unit' else ''}tags_{layout}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        return send_file(pdf_buffer, mimetype='application/pdf',
                         as_attachment=True, download_name=filename)

    except Exception as exc:
        import traceback; traceback.print_exc()
        return jsonify({'error': str(exc)}), 500

def _event_window(event):
    """(start, end) an event holds its equipment for (see services/gear_bookings.py)."""
    from services.gear_bookings import event_window
    return event_window(event)


@equipment_bp.route('/equipment/<int:id>/quantity-check', methods=['POST'])
@login_required
@crew_required
def check_equipment_quantity(id):
    """How many of an item are free for a given event.

    Counts every pick-list line for this item (packed or not: packed gear is
    still in use) on events whose time overlaps the target event. With no
    event, counts lines on all events that haven't finished, plus lines not
    tied to any event. Items tracked by unit count only usable units as owned.
    """
    from models import Event
    from routes.picklist import _event_is_archived

    eq   = Equipment.query.get_or_404(id)
    data = request.get_json(silent=True) or {}
    try:
        requested_qty = max(1, int(data.get('quantity') or 1))
    except (TypeError, ValueError):
        requested_qty = 1
    target = None
    if data.get('event_id'):
        try:
            target = db.session.get(Event, int(data['event_id']))
        except (TypeError, ValueError):
            target = None

    lines = PickListItem.query.filter(PickListItem.equipment_id == id).all()
    if target is not None:
        t_start, t_end = _event_window(target)

    def _counts(line):
        ev = db.session.get(Event, line.event_id) if line.event_id else None
        if target is None:
            return ev is None or not _event_is_archived(ev)
        if ev is None:
            return False
        if ev.id == target.id:
            return True
        start, end = _event_window(ev)
        return start <= t_end and t_start <= end

    from services.gear_bookings import line_qty
    allocated = sum(line_qty(line) for line in lines if _counts(line))

    if eq.is_individual:
        owned = sum(1 for u in eq.units if u.status == 'available')
    else:
        owned = eq.owned
    available = max(0, owned - allocated)
    return jsonify({
        'owned': owned, 'allocated': allocated,
        'available': available, 'requested': requested_qty,
        'event_id': target.id if target else None,
        'warning': requested_qty > available,
    })

# ---------------------------------------------------------------------------
# "Booked on": upcoming commitments for a type or one unit
# ---------------------------------------------------------------------------

@equipment_bp.route('/equipment/<int:id>/bookings')
@login_required
@crew_required
def equipment_bookings_json(id):
    from services.gear_bookings import equipment_bookings
    eq = Equipment.query.get_or_404(id)
    rows = equipment_bookings(eq)
    for r in rows:
        r['start'], r['end'] = r['start'].isoformat(timespec='minutes'), r['end'].isoformat(timespec='minutes')
    return jsonify({'equipment_id': eq.id, 'name': eq.name, 'bookings': rows})


@equipment_bp.route('/equipment/unit/<int:uid>/bookings')
@login_required
@crew_required
def unit_bookings_json(uid):
    from services.gear_bookings import unit_bookings
    unit = EquipmentUnit.query.get_or_404(uid)
    return jsonify({'unit_id': unit.id, 'asset_tag': unit.asset_tag, 'bookings': unit_bookings(unit)})
