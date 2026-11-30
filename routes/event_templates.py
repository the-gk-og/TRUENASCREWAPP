"""
routes/event_templates.py
=========================
Event templates: save an event as a template, list / rename / delete templates.
Starting a new event from one happens in ``/events/add`` (``template_id``); the copying is in
services/event_templates.py.  Admins only.
"""
import json

from flask import Blueprint, render_template, jsonify, abort
from flask_login import login_required, current_user

from extensions import db
from models import Event, EventTemplate
from decorators import crew_required
from routes.events import ApiError, manager_required, body, clean_text, is_manager
from services import event_templates as tpl

event_templates_bp = Blueprint('event_templates', __name__)


def _all():
    return EventTemplate.query.order_by(db.func.lower(EventTemplate.name)).all()


@event_templates_bp.route('/event-templates')
@login_required
@crew_required
def templates_page():
    if not is_manager():
        abort(403)
    return render_template('/crew/event_templates.html',
                           templates=[tpl.summary(t) for t in _all()], part_labels=tpl.PART_LABELS)


@event_templates_bp.route('/api/event-templates')
@login_required
@crew_required
@manager_required
def list_templates():
    return jsonify({'templates': [tpl.summary(t) for t in _all()],
                    'parts': [{'key': k, 'label': v} for k, v in tpl.PART_LABELS.items()]})


@event_templates_bp.route('/events/<int:event_id>/save-template', methods=['POST'])
@login_required
@crew_required
@manager_required
def save_as_template(event_id):
    """Body: {name, parts: [...], people: bool, replace_id?: id of a template to overwrite}."""
    event = Event.query.get_or_404(event_id)
    data = body()
    name = clean_text(data.get('name'), 'Template name', 120, required=True)
    parts = tpl.clean_parts(data.get('parts'))
    if not parts:
        raise ApiError('Choose at least one part to keep')
    snap = tpl.snapshot(event, parts, people=bool(data.get('people')) and 'shifts' in parts)
    t = None
    if data.get('replace_id'):
        t = db.session.get(EventTemplate, int(data['replace_id']))
        if not t:
            raise ApiError('That template no longer exists', 404)
    if t is None:
        t = EventTemplate(created_by=current_user.username)
        db.session.add(t)
    t.name, t.data, t.source_event_id = name, json.dumps(snap), event.id
    db.session.commit()
    return jsonify({'success': True, 'template': tpl.summary(t)})


@event_templates_bp.route('/api/event-templates/<int:template_id>', methods=['PUT'])
@login_required
@crew_required
@manager_required
def rename_template(template_id):
    t = EventTemplate.query.get_or_404(template_id)
    t.name = clean_text(body().get('name'), 'Template name', 120, required=True)
    db.session.commit()
    return jsonify({'success': True, 'template': tpl.summary(t)})


@event_templates_bp.route('/api/event-templates/<int:template_id>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_template(template_id):
    db.session.delete(EventTemplate.query.get_or_404(template_id))
    db.session.commit()
    return jsonify({'success': True})
