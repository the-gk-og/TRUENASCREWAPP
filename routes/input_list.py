"""
routes/input_list.py
====================
An event's input list and mic plan, built on its running order.

* The input list: one row per mixer channel - number, source, mic / DI type, stand, notes,
  optionally the gear item it uses. Radio mics are flagged.
* Per act: which channels the act uses, what for, and who is on them.
* Radio plan: who has each radio mic in each act, and the hand-overs between acts.
* "Suggest from running order" reads each act's performers and equipment lines
  (services/input_list.py) - a starting point that is then edited by hand.
* CSV and PDF export.

Any crew member can read it; admins edit it. Inputs and mics only - no cues.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from xml.sax.saxutils import escape

from flask import Blueprint, jsonify, send_file
from flask_login import login_required
from sqlalchemy import or_

from decorators import crew_required
from extensions import db
from models import ActInput, CrewRunItem, Equipment, Event, InputChannel
from routes.events import ApiError, body, clean_text, is_manager, manager_required
from services import input_list as parser

input_list_bp = Blueprint('input_list', __name__)

GEAR_WORDS = ('mic', 'microphone', 'radio', 'wireless', 'headset', 'lapel', 'di', 'd.i', 'sm5', 'beta', 'shure',
              'sennheiser', 'audio-technica', 'rode', 'akg', 'condenser', 'dynamic', 'receiver')


# ── reading ─────────────────────────────────────────────────────────────────

def _channels(event_id: int) -> list[InputChannel]:
    rows = InputChannel.query.filter_by(event_id=event_id).all()
    return sorted(rows, key=lambda c: (c.channel is None, c.channel or 0, c.id))


def _acts(event_id: int) -> list[CrewRunItem]:
    return (CrewRunItem.query.filter_by(event_id=event_id, parent_id=None)
            .order_by(CrewRunItem.order_number, CrewRunItem.id).all())


def _ch(c: InputChannel) -> str:
    return str(c.channel) if c.channel is not None else '–'


def _use_text(u: ActInput) -> str:
    c = u.channel_row
    text = f'ch {_ch(c)} {u.label or c.source}'
    if u.performer:
        text += f' ({u.performer})'
    if c.kind and not c.radio:
        text += f' · {c.kind}'
    return text


def state(event: Event) -> dict:
    channels = _channels(event.id)
    pos = {c.id: i for i, c in enumerate(channels)}
    acts = _acts(event.id)
    who: dict[tuple, str] = {}
    out_acts = []
    for n, act in enumerate(acts, 1):
        uses = sorted(act.inputs, key=lambda u: pos.get(u.channel_id, 0))
        for u in uses:
            who[(u.channel_id, act.id)] = u.performer or ''
        out_acts.append({
            'id': act.id, 'n': n, 'title': act.title, 'kind': act.kind or '',
            'performers': act.performers or '', 'equipment': act.equipment or '',
            'unknown': parser.parse_equipment(act.equipment)[1],
            'summary': ', '.join(_use_text(u) for u in uses),
            'inputs': [{'id': u.id, 'channel_id': u.channel_id, 'channel': u.channel_row.channel,
                        'source': u.channel_row.source, 'kind': u.channel_row.kind or '',
                        'radio': bool(u.channel_row.radio), 'label': u.label or '',
                        'performer': u.performer or ''} for u in uses],
        })
    radios = [c for c in channels if c.radio]
    with_inputs = [(a.id, f'{i}. {a.title}') for i, a in enumerate(acts, 1) if a.inputs]
    swaps = parser.radio_swaps([(c.id, f'ch {_ch(c)} {c.source}') for c in radios], with_inputs,
                               lambda ch, act: who.get((ch, act), ''))
    gear = []
    if is_manager():
        like = [Equipment.name.ilike(f'%{w}%') for w in GEAR_WORDS] + \
               [Equipment.category.ilike(f'%{w}%') for w in GEAR_WORDS]
        gear = [{'id': g.id, 'name': g.name + (f' ({g.barcode})' if g.barcode else '')}
                for g in Equipment.query.filter(or_(*like)).order_by(Equipment.name).limit(400)]
    return {
        'channels': [{
            'id': c.id, 'channel': c.channel, 'source': c.source, 'kind': c.kind or '',
            'stand': c.stand or '', 'notes': c.notes or '', 'radio': bool(c.radio),
            'equipment_id': c.equipment_id if c.equipment else None,
            'equipment': c.equipment.name if c.equipment else '',
            'acts': [a['n'] for a in out_acts if any(i['channel_id'] == c.id for i in a['inputs'])],
        } for c in channels],
        'acts': out_acts,
        'radio': {'channels': [{'id': c.id, 'channel': c.channel, 'source': c.source} for c in radios],
                  'plan': {f'{ch}:{act}': name for (ch, act), name in who.items()
                           if ch in {r.id for r in radios}},
                  'swaps': swaps},
        'gear': gear,
        'has_equipment': any(a.equipment or a.performers for a in acts),
        'can_manage': is_manager(),
    }


@input_list_bp.route('/events/<int:event_id>/inputs')
@login_required
@crew_required
def get_inputs(event_id):
    return jsonify(state(Event.query.get_or_404(event_id)))


# ── suggest ─────────────────────────────────────────────────────────────────

@input_list_bp.route('/events/<int:event_id>/inputs/suggest', methods=['POST'])
@login_required
@crew_required
@manager_required
def suggest_inputs(event_id):
    """{"mode": "replace"} clears the list first; "add" (default) puts the suggestion after it."""
    event = Event.query.get_or_404(event_id)
    mode = (body().get('mode') or 'add')
    acts = _acts(event.id)
    s = parser.suggest(acts)
    if not s.channels:
        raise ApiError('Nothing to suggest yet. Add performers and equipment to the acts in the running order '
                       '(e.g. "Vocal mic x2", "Guitar/mic", "Backing track").')
    if mode == 'replace':
        for c in InputChannel.query.filter_by(event_id=event.id).all():
            db.session.delete(c)
        db.session.flush()
        offset = 0
    else:
        offset = max((c.channel or 0 for c in InputChannel.query.filter_by(event_id=event.id)), default=0)
    made: dict[int, InputChannel] = {}
    for ch in s.channels:
        row = InputChannel(event_id=event.id, channel=ch.number + offset, source=ch.source, kind=ch.kind,
                           stand=ch.stand, notes=ch.notes, radio=ch.radio)
        db.session.add(row)
        made[ch.number] = row
    db.session.flush()
    for act in acts:
        for p in s.acts.get(act.id, []):
            db.session.add(ActInput(channel_id=made[p.channel].id, act_id=act.id,
                                    label=p.label, performer=p.performer))
    db.session.commit()
    return jsonify({'success': True, 'suggested': len(s.channels), **state(event)})


# ── channels ────────────────────────────────────────────────────────────────

def _channel_fields(data: dict, row: InputChannel) -> None:
    if 'channel' in data:
        v = data['channel']
        if v in (None, ''):
            row.channel = None
        else:
            try:
                row.channel = int(v)
            except (TypeError, ValueError):
                raise ApiError('Channel must be a number')
            if not 0 < row.channel < 1000:
                raise ApiError('Channel must be between 1 and 999')
    if 'source' in data:
        row.source = clean_text(data['source'], 'Source', 120, required=True)
    for key, label, size in (('kind', 'Mic / DI', 120), ('stand', 'Stand', 80), ('notes', 'Notes', 2000)):
        if key in data:
            setattr(row, key, clean_text(data[key], label, size))
    if 'radio' in data:
        row.radio = bool(data['radio'])
    if 'equipment_id' in data:
        gid = data['equipment_id']
        if gid in (None, '', 0):
            row.equipment_id = None
        else:
            gear = db.session.get(Equipment, int(gid)) if str(gid).isdigit() else None
            if not gear:
                raise ApiError('That gear item no longer exists')
            row.equipment_id = gear.id


def _own_channel(cid: int) -> InputChannel:
    return InputChannel.query.get_or_404(cid)


@input_list_bp.route('/events/<int:event_id>/inputs/channels', methods=['POST'])
@login_required
@crew_required
@manager_required
def add_channel(event_id):
    event = Event.query.get_or_404(event_id)
    data = body()
    nxt = max((c.channel or 0 for c in InputChannel.query.filter_by(event_id=event.id)), default=0) + 1
    row = InputChannel(event_id=event.id, channel=nxt, source='')
    _channel_fields({'source': data.get('source') or f'Input {nxt}', **data}, row)
    db.session.add(row)
    db.session.commit()
    return jsonify({'success': True, 'id': row.id, **state(event)})


@input_list_bp.route('/events/inputs/channels/<int:cid>', methods=['PUT'])
@login_required
@crew_required
@manager_required
def edit_channel(cid):
    row = _own_channel(cid)
    _channel_fields(body(), row)
    db.session.commit()
    return jsonify({'success': True, **state(row.event)})


@input_list_bp.route('/events/inputs/channels/<int:cid>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_channel(cid):
    row = _own_channel(cid)
    event = row.event
    db.session.delete(row)
    db.session.commit()
    return jsonify({'success': True, **state(event)})


@input_list_bp.route('/events/<int:event_id>/inputs/renumber', methods=['POST'])
@login_required
@crew_required
@manager_required
def renumber(event_id):
    """Number the channels 1, 2, 3... in their current order (closes gaps and duplicates)."""
    event = Event.query.get_or_404(event_id)
    for i, c in enumerate(_channels(event.id), 1):
        c.channel = i
    db.session.commit()
    return jsonify({'success': True, **state(event)})


@input_list_bp.route('/events/<int:event_id>/inputs', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def clear_inputs(event_id):
    event = Event.query.get_or_404(event_id)
    for c in InputChannel.query.filter_by(event_id=event.id).all():
        db.session.delete(c)
    db.session.commit()
    return jsonify({'success': True, **state(event)})


# ── which act uses which channel ────────────────────────────────────────────

@input_list_bp.route('/events/<int:event_id>/inputs/use', methods=['PUT'])
@login_required
@crew_required
@manager_required
def set_use(event_id):
    """Upsert one act's use of a channel: {channel_id, act_id, label?, performer?}.
    {"remove": true} takes the channel off the act."""
    event = Event.query.get_or_404(event_id)
    data = body()
    try:
        channel = db.session.get(InputChannel, int(data.get('channel_id')))
        act = db.session.get(CrewRunItem, int(data.get('act_id')))
    except (TypeError, ValueError):
        raise ApiError('channel_id and act_id are required')
    if not channel or channel.event_id != event.id or not act or act.event_id != event.id or act.parent_id:
        raise ApiError('That channel or act is not part of this event', 404)
    use = ActInput.query.filter_by(channel_id=channel.id, act_id=act.id).first()
    if data.get('remove'):
        if use:
            db.session.delete(use)
    else:
        if not use:
            use = ActInput(channel_id=channel.id, act_id=act.id, label=channel_label(channel))
            db.session.add(use)
        if 'label' in data:
            use.label = clean_text(data['label'], 'Label', 120)
        if 'performer' in data:
            use.performer = clean_text(data['performer'], 'Performer', 120)
    db.session.commit()
    return jsonify({'success': True, **state(event)})


def channel_label(channel: InputChannel) -> str:
    return re.sub(r'\s+\d+$', '', channel.source or '')


# ── export ──────────────────────────────────────────────────────────────────

def _slug(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9]+', '_', text or '').strip('_')[:40] or 'event'


def _csv_safe(v) -> str:
    s = '' if v is None else str(v)
    return "'" + s if s[:1] in ('=', '+', '-', '@') else s


@input_list_bp.route('/events/<int:event_id>/inputs.csv')
@login_required
@crew_required
def export_csv(event_id):
    """The input list, one channel per row; then the per-act plan, one act-channel per row."""
    event = Event.query.get_or_404(event_id)
    s = state(event)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['Channel', 'Source', 'Mic / DI', 'Stand', 'Radio', 'Gear', 'Acts', 'Notes'])
    for c in s['channels']:
        w.writerow([_csv_safe(x) for x in (c['channel'], c['source'], c['kind'], c['stand'],
                                           'yes' if c['radio'] else '', c['equipment'],
                                           ' '.join(str(n) for n in c['acts']), c['notes'])])
    w.writerow([])
    w.writerow(['Act', 'Act title', 'Channel', 'Source', 'Used for', 'Performer', 'Mic / DI'])
    for a in s['acts']:
        for i in a['inputs']:
            w.writerow([_csv_safe(x) for x in (a['n'], a['title'], i['channel'], i['source'], i['label'],
                                               i['performer'], i['kind'])])
    data = io.BytesIO(('﻿' + out.getvalue()).encode('utf-8'))
    return send_file(data, mimetype='text/csv', as_attachment=True,
                     download_name=f"{_slug(event.title)}_input_list_{event.event_date:%Y%m%d}.csv")


@input_list_bp.route('/events/<int:event_id>/inputs.pdf')
@login_required
@crew_required
def export_pdf(event_id):
    event = Event.query.get_or_404(event_id)
    buf = input_list_pdf(event, state(event))
    return send_file(buf, mimetype='application/pdf', as_attachment=True,
                     download_name=f"{_slug(event.title)}_input_list_{event.event_date:%Y%m%d}.pdf")


def input_list_pdf(event: Event, s: dict) -> io.BytesIO:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer
    from services.report_service import FONT, FONT_BOLD, INK, MARGIN, MUTED, RULE, S, WIDTH, _table, _when

    def p(text, style='body'):
        return Paragraph(escape(str(text or '')).replace('\n', '<br/>'), S[style])

    printed = datetime.now().strftime('%d %b %Y, %I:%M %p').lstrip('0')

    def frame(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT_BOLD, 9)
        canvas.setFillColor(INK)
        canvas.drawString(MARGIN, A4[1] - 11 * mm, event.title[:70])
        canvas.setFont(FONT, 9)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(A4[0] - MARGIN, A4[1] - 11 * mm, 'Input list')
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, A4[1] - 13 * mm, A4[0] - MARGIN, A4[1] - 13 * mm)
        canvas.setFont(FONT, 8)
        canvas.drawString(MARGIN, 10 * mm, f'ShowWise · printed {printed}')
        canvas.drawRightString(A4[0] - MARGIN, 10 * mm, f'Page {canvas.getPageNumber()}')
        canvas.restoreState()

    story = [Paragraph('INPUT LIST', S['eyebrow']), Paragraph(escape(event.title), S['title']),
             Paragraph(escape(_when(event.event_date, event.event_end_date, event.all_day)
                              + (f' · {event.location}' if event.location else '')), S['sub'])]

    story.append(Paragraph('Channels', S['h2']))
    if s['channels']:
        rows = [[Paragraph(escape(str(c['channel'] if c['channel'] is not None else '–')), S['num']),
                 Paragraph(escape(c['source']) + (' <font size="7.5" color="#5b6472">RADIO</font>' if c['radio'] else ''),
                           S['bold']),
                 p(c['kind']), p(c['stand']), p(c['equipment'], 'small'),
                 p(', '.join(str(n) for n in c['acts']), 'small'), p(c['notes'], 'small')]
                for c in s['channels']]
        w = [12 * mm, 34 * mm, 34 * mm, 25 * mm, 24 * mm, 14 * mm]
        story.append(_table(['Ch', 'Source', 'Mic / DI', 'Stand', 'Gear', 'Acts', 'Notes'], rows,
                            w + [WIDTH - sum(w)]))
    else:
        story.append(p('No channels yet.', 'small'))

    acts = [a for a in s['acts'] if a['inputs']]
    if acts:
        story.append(Paragraph('Per act', S['h2']))
        for a in acts:
            rows = [[Paragraph(escape(str(i['channel'] if i['channel'] is not None else '–')), S['num']),
                     p(i['label'] or i['source']), p(i['performer']), p(i['source'], 'small'), p(i['kind'], 'small')]
                    for i in a['inputs']]
            w = [12 * mm, 44 * mm, 44 * mm, 34 * mm]
            story.append(KeepTogether([Paragraph(escape(f"{a['n']}. {a['title']}"), S['big']), Spacer(1, 3),
                                       _table(['Ch', 'Used for', 'Performer', 'Channel', 'Mic / DI'], rows,
                                              w + [WIDTH - sum(w)]), Spacer(1, 8)]))

    radio = s['radio']
    if radio['channels']:
        story.append(Paragraph('Radio mics', S['h2']))
        plan_acts = [a for a in s['acts'] if a['inputs']]
        head = ['Act'] + [f"{r['channel'] or '–'} {r['source']}" for r in radio['channels']]
        rows = [[p(f"{a['n']}. {a['title']}", 'bold')]
                + [p(radio['plan'].get(f"{r['id']}:{a['id']}", '')) for r in radio['channels']]
                for a in plan_acts]
        first = 44 * mm
        rest = (WIDTH - first) / max(1, len(radio['channels']))
        if rows:
            story.append(_table(head, rows, [first] + [rest] * len(radio['channels'])))
        if radio['swaps']:
            story.append(Spacer(1, 8))
            story.append(Paragraph('Hand-overs', S['bold']))
            for sw in radio['swaps']:
                story.append(p('- ' + swap_text(sw)))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=19 * mm, bottomMargin=17 * mm,
                            leftMargin=MARGIN, rightMargin=MARGIN, title=f'{event.title} - Input list',
                            author='ShowWise')
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    buf.seek(0)
    return buf


def swap_text(sw: dict) -> str:
    if not sw['after']:
        return f"{sw['channel']}: to {sw['to']} for {sw['before']}"
    if not sw['to']:
        return f"{sw['channel']}: back from {sw['from']} after {sw['after']}"
    if not sw['from']:
        return f"{sw['channel']}: to {sw['to']} before {sw['before']}"
    return f"{sw['channel']}: {sw['from']} hands to {sw['to']} before {sw['before']}"
