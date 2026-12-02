"""routes/labels.py — print QR label sheets for gear, kits and road cases.

Admins pick what to label (ticked items, a whole category, a case and what is
packed in it, or everything that has never had a label printed), a sheet size and
what text to show, and get a print-ready PDF (services/label_service.py). The QR
codes hold the same links / codes the Scan gear page and scan station read.
"""
from datetime import datetime

from flask import Blueprint, render_template, request, jsonify, Response, current_app
from flask_login import login_required, current_user

from extensions import db
from models import Equipment, EquipmentUnit
from decorators import crew_required
from services import label_service as ls

labels_bp = Blueprint('labels', __name__)

GONE = ('retired', 'lost')
SOURCES = ('picked', 'category', 'case', 'unlabelled')


def _admin_only():
    if not current_user.is_admin:
        return jsonify({'error': 'Only admins can print labels'}), 403
    return None


def _org_name():
    try:
        from utils import get_organization
        org = get_organization() or {}
    except Exception:
        org = {}
    return current_app.config.get('ORG_NAME') or org.get('name') or ''


# ---------------------------------------------------------------------------
# What goes on the sheet
# ---------------------------------------------------------------------------

def unit_label(u):
    eq = u.equipment
    n = len(u.case_contents) if u.is_case else 0
    return ls.Label(code=u.asset_tag, link=f'/equipment/unit/{u.id}/view', name=eq.name if eq else '',
                    category=(eq.category or '') if eq else '', kind='case' if u.is_case else 'unit',
                    extra=(f'{n} item{"" if n == 1 else "s"}' if u.is_case else ''), ref=('unit', u.id))


def type_label(e):
    return ls.Label(code=e.barcode, link=f'/equipment/{e.id}/view', name=e.name, category=e.category or '',
                    kind='type', extra='group' if e.is_individual else '', ref=('type', e.id))


def _ids(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = value
    else:
        parts = str(value).replace(' ', ',').split(',')
    out = []
    for p in parts:
        try:
            out.append(int(p))
        except (TypeError, ValueError):
            pass
    return out


def _type_labels(types):
    """Labels for whole types: every item of individually tracked ones, one label for counted ones."""
    out = []
    for e in sorted(types, key=lambda e: e.name.lower()):
        if e.is_individual:
            out += [unit_label(u) for u in e.units if u.status not in GONE]
        else:
            out.append(type_label(e))
    return out


def collect_labels(params):
    """(labels, error) for a request's choice of what to label."""
    get = params.get
    source = get('source') or 'picked'
    if source not in SOURCES:
        return [], 'Unknown choice of items'

    if source == 'picked':
        type_ids, unit_ids = _ids(get('type_ids')), _ids(get('unit_ids'))
        types = Equipment.query.filter(Equipment.id.in_(type_ids)).all() if type_ids else []
        units = EquipmentUnit.query.filter(EquipmentUnit.id.in_(unit_ids)).all() if unit_ids else []
        labels = [type_label(e) for e in sorted(types, key=lambda e: e.name.lower())]
        labels += [unit_label(u) for u in sorted(units, key=lambda u: (u.equipment.name.lower(), u.asset_tag))]
        return labels, (None if labels else 'Tick at least one item')

    if source == 'category':
        cat = (get('category') or '').strip()
        q = Equipment.query
        q = q.filter(db.or_(Equipment.category.is_(None), Equipment.category == '')) if cat == '__none__' \
            else q.filter(Equipment.category == cat)
        labels = _type_labels(q.all())
        return labels, (None if labels else 'Nothing in that category')

    if source == 'case':
        ids = _ids(get('case_id'))
        case = db.session.get(EquipmentUnit, ids[0]) if ids else None
        if not case or not case.is_case:
            return [], 'Choose a case or kit'
        labels = [unit_label(case)]
        labels += [unit_label(ci.unit) for ci in case.case_contents if ci.unit is not None]
        return labels, None

    # unlabelled: every item (and counted type) that has never been on a printed sheet
    units = (EquipmentUnit.query.filter(EquipmentUnit.label_printed_at.is_(None),
                                        EquipmentUnit.status.notin_(GONE)).all())
    units.sort(key=lambda u: (u.equipment.name.lower(), u.asset_tag))
    bulk = [e for e in Equipment.query.filter(Equipment.label_printed_at.is_(None)).all() if not e.is_individual]
    labels = [type_label(e) for e in sorted(bulk, key=lambda e: e.name.lower())] + [unit_label(u) for u in units]
    return labels, (None if labels else 'Everything already has a label')


def _flag(params, key, default=False):
    # a form sends a hidden "0" before the checkbox, so the last value wins
    v = params.getlist(key)[-1] if hasattr(params, 'getlist') and params.getlist(key) else params.get(key)
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).lower() in ('1', 'true', 'on', 'yes')


def _num(params, key, lo, hi, default=0.0):
    try:
        return max(lo, min(hi, float(params.get(key) or default)))
    except (TypeError, ValueError):
        return default


def _base_url():
    from routes.unit_tracking import public_base_url
    return public_base_url()


def options_from(params):
    prop = (params.get('property_text') or '').strip()[:80] if _flag(params, 'show_property') else ''
    return ls.Options(
        show_name=_flag(params, 'show_name', True),
        show_category=_flag(params, 'show_category'),
        property_text=prop,
        qr_content='code' if params.get('qr_content') == 'code' else 'link',
        base_url=_base_url(),
        skip=int(_num(params, 'skip', 0, 200)),
        offset_x=_num(params, 'offset_x', -10, 10),
        offset_y=_num(params, 'offset_y', -10, 10),
        outline=_flag(params, 'outline'),
    )


def mark_printed(labels):
    now = datetime.now()
    unit_ids = [r[1] for r in (l.ref for l in labels) if r and r[0] == 'unit']
    type_ids = [r[1] for r in (l.ref for l in labels) if r and r[0] == 'type']
    if unit_ids:
        EquipmentUnit.query.filter(EquipmentUnit.id.in_(unit_ids)) \
            .update({'label_printed_at': now}, synchronize_session=False)
    if type_ids:
        Equipment.query.filter(Equipment.id.in_(type_ids)) \
            .update({'label_printed_at': now}, synchronize_session=False)
    db.session.commit()


def _pdf(data, filename):
    return Response(data, mimetype='application/pdf', headers={
        'Content-Disposition': f'inline; filename="{filename}"', 'Cache-Control': 'no-store'})


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@labels_bp.route('/equipment/labels')
@login_required
@crew_required
def labels_page():
    if not current_user.is_admin:
        from flask import flash, redirect, url_for
        flash('Only admins can print labels')
        return redirect(url_for('equipment.equipment_list'))
    types = Equipment.query.order_by(Equipment.name).all()
    rows, categories, cases = [], {}, []
    for e in types:
        units = [u for u in e.units if u.status not in GONE]
        rows.append({'id': e.id, 'name': e.name, 'code': e.barcode, 'category': e.category or '',
                     'individual': e.is_individual, 'is_case': bool(e.is_case),
                     'labelled': e.label_printed_at is not None,
                     'units': [{'id': u.id, 'code': u.asset_tag, 'labelled': u.label_printed_at is not None}
                               for u in units]})
        key = e.category or '__none__'
        categories[key] = categories.get(key, 0) + (len(units) if e.is_individual else 1)
        if e.is_case:
            cases += [{'id': u.id, 'code': u.asset_tag, 'name': e.name, 'count': len(u.case_contents)}
                      for u in units]
    unlabelled = sum(1 for r in rows for u in r['units'] if not u['labelled']) + \
        sum(1 for r in rows if not r['individual'] and not r['labelled'])
    from routes.unit_tracking import public_base_url, _host_of
    import ipaddress, os
    host = (_host_of(public_base_url()) or '').split(':')[0]
    try:
        internal = host in ('localhost',) or ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        internal = host.endswith(('.local', '.lan', '.internal', '.localhost'))
    return render_template(
        'crew/labels.html', items=rows, link_base=public_base_url(),
        internal_link=internal and not os.environ.get('SHOWWISE_PUBLIC_URL'), cases=cases, unlabelled=unlabelled,
        categories=sorted(categories.items(), key=lambda kv: (kv[0] == '__none__', kv[0].lower())),
        sheets=list(ls.SHEETS.values()), org_name=_org_name(),
        preselect={'type_ids': _ids(request.args.get('type')), 'unit_ids': _ids(request.args.get('unit')),
                   'case_id': request.args.get('case', type=int), 'category': request.args.get('category')})


@labels_bp.route('/equipment/labels/preview', methods=['POST'])
@login_required
@crew_required
def labels_preview():
    """How many labels and pages a choice makes, and the first few codes."""
    denied = _admin_only()
    if denied:
        return denied
    params = request.get_json(silent=True) or request.form
    labels, error = collect_labels(params)
    sheet = ls.SHEETS.get(params.get('sheet')) or ls.SHEETS[ls.DEFAULT_SHEET]
    skip = int(_num(params, 'skip', 0, sheet.per_page - 1))
    pages = (skip + len(labels) + sheet.per_page - 1) // sheet.per_page if labels else 0
    return jsonify({'count': len(labels), 'pages': pages, 'error': error,
                    'labels': [{'code': l.code, 'name': l.name, 'kind': l.kind} for l in labels[:60]]})


@labels_bp.route('/equipment/labels/pdf', methods=['POST'])
@login_required
@crew_required
def labels_pdf():
    denied = _admin_only()
    if denied:
        return denied
    params = request.get_json(silent=True) or request.form
    labels, error = collect_labels(params)
    if error:
        return jsonify({'error': error}), 400
    sheet_key = params.get('sheet') if params.get('sheet') in ls.SHEETS else ls.DEFAULT_SHEET
    opts = options_from(params)
    data = ls.render_pdf(labels, sheet_key, opts, title=f'ShowWise labels ({len(labels)})')
    if _flag(params, 'mark_printed', True) and not opts.outline:
        mark_printed(labels)
    if opts.qr_content == 'link':
        from routes.unit_tracking import remember_label_host
        remember_label_host(opts.base_url)        # these stickers scan as ours from any address
        db.session.commit()
    return _pdf(data, f'labels_{sheet_key}_{datetime.now():%Y%m%d_%H%M}.pdf')


@labels_bp.route('/equipment/labels/test.pdf')
@login_required
@crew_required
def labels_test_page():
    denied = _admin_only()
    if denied:
        return denied
    sheet_key = request.args.get('sheet') if request.args.get('sheet') in ls.SHEETS else ls.DEFAULT_SHEET
    data = ls.render_test_page(sheet_key, _num(request.args, 'offset_x', -10, 10),
                               _num(request.args, 'offset_y', -10, 10))
    return _pdf(data, f'label_alignment_{sheet_key}.pdf')
