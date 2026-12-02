"""
models.py
=========
All SQLAlchemy database models for ShowWise.
Equipment gains two optional picture fields:
  picture          – photo of the item itself
  location_picture – photo of the storage location
"""

from datetime import datetime
from extensions import db
from flask_login import UserMixin


class User(UserMixin, db.Model):
    id                    = db.Column(db.Integer, primary_key=True)
    username              = db.Column(db.String(80), unique=True, nullable=False)
    email                 = db.Column(db.String(120), unique=True, nullable=True)
    discord_id            = db.Column(db.String(50), unique=True, nullable=True)
    discord_username      = db.Column(db.String(100), nullable=True)
    password_hash         = db.Column(db.String(200))
    is_admin              = db.Column(db.Boolean, default=False)
    created_at            = db.Column(db.DateTime, default=datetime.utcnow)
    is_cast               = db.Column(db.Boolean, default=False)
    user_role             = db.Column(db.String(20), default='crew')
    force_2fa_setup       = db.Column(db.Boolean, default=False)
    skip_2fa_for_oauth    = db.Column(db.Boolean, default=False)
    profile_picture       = db.Column(db.String(300), nullable=True)
    password_reset_token  = db.Column(db.String(100), nullable=True)
    password_reset_expiry = db.Column(db.DateTime, nullable=True)
    # Secret slug for this user's private calendar-sync (.ics) URL; see routes/calendar.py
    calendar_token        = db.Column(db.String(64), unique=True, nullable=True, index=True)
    # "Name": what other people see (shifts, events, notes). username is for logging in only.
    display_name          = db.Column(db.String(100), nullable=True)


    @property
    def shown_name(self) -> str:
        """The name other people see: their Name if they set one, otherwise their username."""
        return (self.display_name or '').strip() or self.username


class TwoFactorAuth(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    secret       = db.Column(db.String(32), nullable=False)
    enabled      = db.Column(db.Boolean, default=False)
    backup_codes = db.Column(db.Text)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship('User', backref='two_factor_auth')


class OAuthConnection(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    user_id          = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    provider         = db.Column(db.String(50), nullable=False)
    provider_user_id = db.Column(db.String(200), nullable=False)
    email            = db.Column(db.String(200))
    access_token     = db.Column(db.String(500))
    refresh_token    = db.Column(db.String(500))
    token_expiry     = db.Column(db.DateTime)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    last_login       = db.Column(db.DateTime)
    user = db.relationship('User', backref='oauth_connections')
    __table_args__ = (
        db.UniqueConstraint('provider', 'provider_user_id', name='unique_provider_user'),
    )


invite_code_uses = db.Table(
    'invite_code_uses',
    db.Column('invite_code_id', db.Integer, db.ForeignKey('invite_code.id'), primary_key=True),
    db.Column('user_id',        db.Integer, db.ForeignKey('user.id'),        primary_key=True),
)


class InviteCode(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    code       = db.Column(db.String(32), unique=True, nullable=False)
    role       = db.Column(db.String(20), default='crew')
    created_by = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    max_uses   = db.Column(db.Integer, default=1)
    use_count  = db.Column(db.Integer, default=0)
    is_active  = db.Column(db.Boolean, default=True)
    note       = db.Column(db.String(200))
    used_by_users = db.relationship('User', secondary=invite_code_uses, backref='invite_code')


# ---------------------------------------------------------------------------
# Equipment  ← two new picture columns
# ---------------------------------------------------------------------------

class Equipment(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    barcode          = db.Column(db.String(100), unique=True, nullable=False)
    name             = db.Column(db.String(200), nullable=False)
    category         = db.Column(db.String(100))
    location         = db.Column(db.String(200))
    notes            = db.Column(db.Text)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    quantity_owned   = db.Column(db.Integer, default=1)
    # 'individual': every physical item has its own row (EquipmentUnit) and label.
    # 'bulk': only counted (quantity_owned); one group label for the lot.
    tracking         = db.Column(db.String(20), default='bulk')
    # Photo of the item itself
    picture          = db.Column(db.String(300), nullable=True)
    # Photo of where it lives in storage
    location_picture = db.Column(db.String(300), nullable=True)
    # A road case / kit type: each of its items can hold other items (see CaseItem)
    is_case          = db.Column(db.Boolean, default=False)
    # When a QR label sheet last included this type's group label (routes/labels.py)
    label_printed_at = db.Column(db.DateTime)
    # Individual physical units (opt-in: empty for items tracked only by quantity)
    units            = db.relationship('EquipmentUnit', backref='equipment',
                                       cascade='all, delete-orphan',
                                       order_by='EquipmentUnit.asset_tag')

    def to_dict(self):
        from flask import url_for
        return {
            'id':             self.id,
            'barcode':        self.barcode,
            'name':           self.name,
            'category':       self.category or '',
            'location':       self.location or '',
            'notes':          self.notes or '',
            'quantity_owned': self.owned,
            'tracking':       self.tracking_mode,
            'unit_count':     len(self.units),
            'is_case':        bool(self.is_case),
            'picture_url': (
                url_for('equipment.serve_equipment_picture', id=self.id)
                if self.picture else None
            ),
            'location_picture_url': (
                url_for('equipment.serve_equipment_location_picture', id=self.id)
                if self.location_picture else None
            ),
        }


    @property
    def is_individual(self):
        # A type that has tagged items is individual whatever the column says
        return self.tracking == 'individual' or bool(self.units)

    @property
    def tracking_mode(self):
        return 'individual' if self.is_individual else 'bulk'

    @property
    def owned(self):
        """How many of this type the organisation has. For individually tracked
        types that is the items on the books (retired and lost ones are gone)."""
        if self.is_individual:
            return sum(1 for u in self.units if u.status not in ('retired', 'lost'))
        return self.quantity_owned if self.quantity_owned is not None else 1


TRACKING_MODES = ('individual', 'bulk')
UNIT_STATUSES = ('available', 'quarantined', 'repair', 'retired', 'lost')
UNIT_STATUS_LABELS = {'available': 'Available', 'quarantined': 'Out of use', 'repair': 'In repair',
                      'retired': 'Retired', 'lost': 'Lost'}


class EquipmentUnit(db.Model):
    """One physical, individually tagged unit of an Equipment item type.

    Whether a unit is *out* is not stored: it is derived from its allocations
    to pick lists of events that have not finished yet (see `allocations`).
    `status` records the unit's own condition (in repair, retired, lost).
    """
    __tablename__ = 'equipment_unit'
    id            = db.Column(db.Integer, primary_key=True)
    equipment_id  = db.Column(db.Integer, db.ForeignKey('equipment.id', ondelete='CASCADE'),
                              nullable=False, index=True)
    asset_tag     = db.Column(db.String(100), unique=True, nullable=False)
    serial_number = db.Column(db.String(100))
    status        = db.Column(db.String(20), nullable=False, default='available')
    notes         = db.Column(db.Text)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    label_printed_at = db.Column(db.DateTime)    # last put on a QR label sheet (routes/labels.py)

    def allocations(self, current_only=True):
        """Pick list lines this unit is allocated to, newest event first.
        current_only skips events that have already finished."""
        from routes.picklist import _event_is_archived
        rows = []
        for link in self.pick_links:
            pli = link.pick_list_item
            ev  = db.session.get(Event, pli.event_id) if pli.event_id else None
            if current_only and ev is not None and _event_is_archived(ev):
                continue
            rows.append((ev.event_date if ev else datetime.max, {
                'pick_list_item_id': pli.id,
                'event_id':          ev.id if ev else None,
                'event_title':       ev.title if ev else 'General list',
                'event_date':        ev.event_date.strftime('%d %b %Y') if ev and ev.event_date else '',
                'is_checked':        bool(pli.is_checked),
            }))
        rows.sort(key=lambda r: r[0], reverse=True)
        return [r for _, r in rows]

    def to_dict(self, with_allocations=True):
        d = {
            'id':             self.id,
            'equipment_id':   self.equipment_id,
            'equipment_name': self.equipment.name if self.equipment else '',
            'asset_tag':      self.asset_tag,
            'serial_number':  self.serial_number or '',
            'status':         self.status or 'available',
            'notes':          self.notes or '',
        }
        if with_allocations:
            co = self.open_checkout
            d['allocations'] = self.allocations()
            d['checkout']    = co.to_dict() if co else None
            d['is_out']      = bool(d['allocations']) or co is not None
            d['maintenance_due'] = self.maintenance_due()
            q = self.open_quarantine
            d['quarantine']  = q.to_dict() if q else None
            d['state']       = self.state
            d['state_label'] = UNIT_STATE_LABELS[d['state']]
            d['is_case']     = self.is_case
            d['in_case']     = self.case_link.to_dict() if self.case_link else None
            d['contents_count'] = len(self.case_contents) if self.is_case else 0
        return d

    @property
    def is_case(self):
        return bool(self.equipment and self.equipment.is_case)

    @property
    def open_quarantine(self):
        """The UnitQuarantine this item is currently held under, or None."""
        return next((q for q in self.quarantines if q.released_at is None), None)

    @property
    def state(self):
        """One word for where this item stands right now: its own condition first,
        then whether it is physically out, then whether it is promised to an event."""
        if (self.status or 'available') != 'available':
            return self.status
        if self.open_checkout:
            return 'out'
        if self.case_link is not None and self.case_link.missing_at is not None:
            return 'missing'                 # flagged missing from its case: not on the shelf
        if self.allocations():
            return 'booked'
        return 'available'

    @property
    def open_checkout(self):
        """The UnitCheckout this unit is physically out on, or None."""
        return next((c for c in self.checkouts if c.returned_at is None), None)

    def maintenance_due(self, today=None):
        """Earliest 'next due' date across maintenance kinds, taking only the latest
        record of each kind (a newer PAT test replaces the older one's due date).
        Returns {'date', 'kind', 'state': overdue|due_soon|ok} or None."""
        return due_state(latest_due_by_kind(self.maintenance), today)


UNIT_STATE_LABELS = {**UNIT_STATUS_LABELS, 'out': 'Checked out', 'booked': 'Booked',
                     'missing': 'Missing from its case'}

MAINTENANCE_KINDS   = ('pat', 'inspection', 'repair')
MAINTENANCE_LABELS  = {'pat': 'PAT test', 'inspection': 'Inspection', 'repair': 'Repair'}
MAINTENANCE_RESULTS = ('pass', 'fail', 'repaired', 'note')
DUE_SOON_DAYS = 30


def latest_due_by_kind(records):
    """{kind: next_due} from the newest record of each kind that sets a due date."""
    newest = {}
    for r in records:
        if r.kind not in newest or (r.performed_on, r.id) > (newest[r.kind].performed_on, newest[r.kind].id):
            newest[r.kind] = r
    return {k: r.next_due for k, r in newest.items() if r.next_due}


def due_state(due_by_kind, today=None):
    if not due_by_kind:
        return None
    from datetime import date, timedelta
    today = today or date.today()
    kind, when = min(due_by_kind.items(), key=lambda kv: kv[1])
    if when < today:
        state = 'overdue'
    elif when <= today + timedelta(days=DUE_SOON_DAYS):
        state = 'due_soon'
    else:
        state = 'ok'
    return {'date': when.isoformat(), 'date_text': when.strftime('%d %b %Y'),
            'kind': kind, 'kind_label': MAINTENANCE_LABELS.get(kind, kind),
            'state': state, 'days': (when - today).days}


class UnitCheckout(db.Model):
    """A unit physically leaving storage for an event, and (once back) its return.
    Open while returned_at is NULL; a unit has at most one open checkout."""
    __tablename__ = 'unit_checkout'
    id             = db.Column(db.Integer, primary_key=True)
    unit_id        = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                               nullable=False, index=True)
    # NULL once the event is deleted: the history stays, with the title kept in event_title
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'),
                               nullable=True, index=True)
    event_title    = db.Column(db.String(200))
    checked_out_by = db.Column(db.String(80))
    checked_out_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    returned_by    = db.Column(db.String(80))
    returned_at    = db.Column(db.DateTime, index=True)
    notes          = db.Column(db.Text)
    # A forced scan that moved the unit off another event closed this check-out (Undo reopens it)
    moved_from_id  = db.Column(db.Integer)
    # The pick list line this scan allocated the unit to (Undo takes the allocation back)
    allocated_line_id = db.Column(db.Integer)
    unit  = db.relationship('EquipmentUnit', backref=db.backref(
        'checkouts', cascade='all, delete-orphan', order_by='UnitCheckout.checked_out_at.desc()'))
    # No delete cascade: deleting an event keeps its gear history (see _keep_gear_history)
    event = db.relationship('Event', backref=db.backref('unit_checkouts'))

    @property
    def title(self):
        return self.event.title if self.event else (self.event_title or 'a deleted event')

    def to_dict(self):
        ev, u = self.event, self.unit
        return {
            'id':             self.id,
            'unit_id':        self.unit_id,
            'asset_tag':      u.asset_tag if u else '',
            'equipment_id':   u.equipment_id if u else None,
            'equipment_name': u.equipment.name if u and u.equipment else '',
            'event_id':       self.event_id,
            'event_title':    self.title,
            'event_date':     ev.event_date.strftime('%d %b %Y') if ev and ev.event_date else '',
            'checked_out_by': self.checked_out_by or '',
            'checked_out_at': self.checked_out_at.strftime('%d %b %Y, %H:%M') if self.checked_out_at else '',
            'returned_by':    self.returned_by or '',
            'returned_at':    self.returned_at.strftime('%d %b %Y, %H:%M') if self.returned_at else '',
            'is_open':        self.returned_at is None,
            'notes':          self.notes or '',
        }


class UnitMaintenance(db.Model):
    """One repair, inspection or electrical safety (PAT) test of a unit."""
    __tablename__ = 'unit_maintenance'
    id           = db.Column(db.Integer, primary_key=True)
    unit_id      = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                             nullable=False, index=True)
    kind         = db.Column(db.String(20), nullable=False)          # MAINTENANCE_KINDS
    performed_on = db.Column(db.Date, nullable=False)
    result       = db.Column(db.String(20), nullable=False)          # MAINTENANCE_RESULTS
    performed_by = db.Column(db.String(120))                         # who did it (may be an outside tester)
    notes        = db.Column(db.Text)
    next_due     = db.Column(db.Date, index=True)
    recorded_by  = db.Column(db.String(80))
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    unit = db.relationship('EquipmentUnit', backref=db.backref(
        'maintenance', cascade='all, delete-orphan',
        order_by='(UnitMaintenance.performed_on.desc(), UnitMaintenance.id.desc())'))

    def to_dict(self):
        return {
            'id':           self.id,
            'unit_id':      self.unit_id,
            'kind':         self.kind,
            'kind_label':   MAINTENANCE_LABELS.get(self.kind, self.kind),
            'performed_on': self.performed_on.isoformat() if self.performed_on else '',
            'performed_on_text': self.performed_on.strftime('%d %b %Y') if self.performed_on else '',
            'result':       self.result,
            'performed_by': self.performed_by or '',
            'notes':        self.notes or '',
            'next_due':     self.next_due.isoformat() if self.next_due else '',
            'next_due_text': self.next_due.strftime('%d %b %Y') if self.next_due else '',
            'recorded_by':  self.recorded_by or '',
        }


class UnitQuarantine(db.Model):
    """An item pulled out of use because it may be damaged, until an admin releases it.
    Open while released_at is NULL; an item has at most one open quarantine."""
    __tablename__ = 'unit_quarantine'
    id             = db.Column(db.Integer, primary_key=True)
    unit_id        = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                               nullable=False, index=True)
    reason         = db.Column(db.Text, nullable=False)
    photo          = db.Column(db.String(300))                    # path under uploads/
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'))  # came back damaged from
    quarantined_by = db.Column(db.String(80))
    quarantined_at = db.Column(db.DateTime, default=datetime.now, nullable=False)
    released_by    = db.Column(db.String(80))
    released_at    = db.Column(db.DateTime, index=True)
    outcome        = db.Column(db.String(20))                     # QUARANTINE_OUTCOMES
    release_note   = db.Column(db.Text)
    unit  = db.relationship('EquipmentUnit', backref=db.backref(
        'quarantines', cascade='all, delete-orphan', order_by='UnitQuarantine.quarantined_at.desc()'))
    event = db.relationship('Event')

    def to_dict(self):
        from flask import url_for
        u = self.unit
        return {
            'id':             self.id,
            'unit_id':        self.unit_id,
            'asset_tag':      u.asset_tag if u else '',
            'equipment_id':   u.equipment_id if u else None,
            'equipment_name': u.equipment.name if u and u.equipment else '',
            'reason':         self.reason or '',
            'photo_url':      url_for('unit_tracking.quarantine_photo', qid=self.id) if self.photo else None,
            'event_id':       self.event_id,
            'event_title':    self.event.title if self.event else '',
            'quarantined_by': self.quarantined_by or '',
            'quarantined_at': self.quarantined_at.strftime('%d %b %Y, %H:%M') if self.quarantined_at else '',
            'released_by':    self.released_by or '',
            'released_at':    self.released_at.strftime('%d %b %Y, %H:%M') if self.released_at else '',
            'outcome':        self.outcome or '',
            'outcome_label':  QUARANTINE_OUTCOMES.get(self.outcome, ''),
            'release_note':   self.release_note or '',
            'is_open':        self.released_at is None,
            'faults':         [{'id': f.id, 'severity': f.severity,
                                'severity_label': FAULT_SEVERITIES.get(f.severity, f.severity),
                                'photo_count': len(f.photos)} for f in self.fault_reports],
        }


# What an admin decided when closing a quarantine -> the status the item gets
QUARANTINE_OUTCOMES = {'available': 'Back in use', 'repair': 'Sent for repair', 'retired': 'Retired'}

FAULT_CATEGORIES = {'damaged': 'Broken or damaged', 'missing_parts': 'Parts missing',
                    'no_power': 'Won’t turn on', 'electrical': 'Electrical fault', 'other': 'Something else'}
FAULT_SEVERITIES = {'minor': 'Minor', 'major': 'Not usable', 'unsafe': 'Unsafe'}


class FaultReport(db.Model):
    """A fault reported from a phone after scanning an item. Puts the item in quarantine;
    resolved when an admin releases that quarantine (linking the maintenance record)."""
    __tablename__ = 'fault_report'
    id              = db.Column(db.Integer, primary_key=True)
    unit_id         = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                                nullable=False, index=True)
    quarantine_id   = db.Column(db.Integer, db.ForeignKey('unit_quarantine.id', ondelete='SET NULL'), index=True)
    event_id        = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'))
    summary         = db.Column(db.String(200), nullable=False)
    category        = db.Column(db.String(30))                     # FAULT_CATEGORIES
    severity        = db.Column(db.String(10), nullable=False, default='major')  # FAULT_SEVERITIES
    reported_by     = db.Column(db.String(80))
    reported_at     = db.Column(db.DateTime, default=datetime.now, nullable=False)
    resolved_by     = db.Column(db.String(80))
    resolved_at     = db.Column(db.DateTime, index=True)
    resolution_note = db.Column(db.Text)
    maintenance_id  = db.Column(db.Integer, db.ForeignKey('unit_maintenance.id', ondelete='SET NULL'))
    unit        = db.relationship('EquipmentUnit', backref=db.backref(
        'fault_reports', cascade='all, delete-orphan', order_by='FaultReport.reported_at.desc()'))
    quarantine  = db.relationship('UnitQuarantine', backref=db.backref(
        'fault_reports', order_by='FaultReport.reported_at'))
    maintenance = db.relationship('UnitMaintenance')
    event       = db.relationship('Event')

    def to_dict(self):
        from flask import url_for
        u = self.unit
        fmt = lambda d: d.strftime('%d %b %Y, %H:%M') if d else ''
        return {
            'id':             self.id,
            'unit_id':        self.unit_id,
            'asset_tag':      u.asset_tag if u else '',
            'equipment_id':   u.equipment_id if u else None,
            'equipment_name': u.equipment.name if u and u.equipment else '',
            'quarantine_id':  self.quarantine_id,
            'summary':        self.summary,
            'category':       self.category or '',
            'category_label': FAULT_CATEGORIES.get(self.category, ''),
            'severity':       self.severity,
            'severity_label': FAULT_SEVERITIES.get(self.severity, self.severity),
            'event_title':    self.event.title if self.event else '',
            'reported_by':    self.reported_by or '',
            'reported_at':    fmt(self.reported_at),
            'photo_urls':     [url_for('unit_tracking.fault_photo', pid=p.id) for p in self.photos],
            'photo_count':    len(self.photos),
            'is_open':        self.resolved_at is None,
            'resolved_by':    self.resolved_by or '',
            'resolved_at':    fmt(self.resolved_at),
            'resolution_note': self.resolution_note or '',
            'maintenance_id': self.maintenance_id,
        }


class FaultPhoto(db.Model):
    __tablename__ = 'fault_photo'
    id         = db.Column(db.Integer, primary_key=True)
    report_id  = db.Column(db.Integer, db.ForeignKey('fault_report.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    path       = db.Column(db.String(300), nullable=False)          # path under uploads/
    created_at = db.Column(db.DateTime, default=datetime.now)
    report = db.relationship('FaultReport', backref=db.backref(
        'photos', cascade='all, delete-orphan', order_by='FaultPhoto.id'))


class BulkCheckout(db.Model):
    """Some of a bulk (count-only) item type leaving storage for an event.
    Open while returned_at is NULL; quantity_returned counts partial returns."""
    __tablename__ = 'bulk_checkout'
    id                = db.Column(db.Integer, primary_key=True)
    equipment_id      = db.Column(db.Integer, db.ForeignKey('equipment.id', ondelete='CASCADE'),
                                  nullable=False, index=True)
    event_id          = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'),
                                  nullable=True, index=True)
    event_title       = db.Column(db.String(200))          # kept when the event is deleted
    quantity          = db.Column(db.Integer, nullable=False, default=1)
    quantity_returned = db.Column(db.Integer, nullable=False, default=0)
    checked_out_by    = db.Column(db.String(80))
    checked_out_at    = db.Column(db.DateTime, default=datetime.now, nullable=False)
    returned_by       = db.Column(db.String(80))
    returned_at       = db.Column(db.DateTime, index=True)
    notes             = db.Column(db.Text)
    equipment = db.relationship('Equipment', backref=db.backref(
        'bulk_checkouts', cascade='all, delete-orphan', order_by='BulkCheckout.checked_out_at.desc()'))
    event     = db.relationship('Event', backref=db.backref('bulk_checkouts'))

    @property
    def title(self):
        return self.event.title if self.event else (self.event_title or 'a deleted event')

    @property
    def outstanding(self):
        return 0 if self.returned_at else max(0, (self.quantity or 0) - (self.quantity_returned or 0))

    def to_dict(self):
        ev, eq = self.event, self.equipment
        return {
            'id':                self.id,
            'equipment_id':      self.equipment_id,
            'equipment_name':    eq.name if eq else '',
            'event_id':          self.event_id,
            'event_title':       self.title,
            'event_date':        ev.event_date.strftime('%d %b %Y') if ev and ev.event_date else '',
            'quantity':          self.quantity or 0,
            'quantity_returned': self.quantity_returned or 0,
            'outstanding':       self.outstanding,
            'checked_out_by':    self.checked_out_by or '',
            'checked_out_at':    self.checked_out_at.strftime('%d %b %Y, %H:%M') if self.checked_out_at else '',
            'returned_by':       self.returned_by or '',
            'returned_at':       self.returned_at.strftime('%d %b %Y, %H:%M') if self.returned_at else '',
            'is_open':           self.returned_at is None,
            'notes':             self.notes or '',
        }


class HiredEquipment(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(200), nullable=False)
    supplier    = db.Column(db.String(200))
    hire_date   = db.Column(db.DateTime, nullable=False)
    return_date = db.Column(db.DateTime, nullable=False)
    cost        = db.Column(db.String(50))
    quantity    = db.Column(db.Integer, default=1)
    notes       = db.Column(db.Text)
    is_returned = db.Column(db.Boolean, default=False)
    returned_at = db.Column(db.DateTime, nullable=True)
    event_id    = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=True)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    checklist_items = db.relationship(
        'HiredEquipmentCheckItem', backref='hired_equipment', cascade='all, delete-orphan'
    )
    event = db.relationship('Event', backref='hired_equipment')


class HiredEquipmentCheckItem(db.Model):
    id                 = db.Column(db.Integer, primary_key=True)
    hired_equipment_id = db.Column(db.Integer, db.ForeignKey('hired_equipment.id'), nullable=False)
    item_name          = db.Column(db.String(200), nullable=False)
    is_checked         = db.Column(db.Boolean, default=False)
    notes              = db.Column(db.Text)


class Event(db.Model):
    id                    = db.Column(db.Integer, primary_key=True)
    title                 = db.Column(db.String(200), nullable=False)
    description           = db.Column(db.Text)
    event_date            = db.Column(db.DateTime, nullable=False)
    event_end_date        = db.Column(db.DateTime, nullable=True)
    all_day               = db.Column(db.Boolean, default=False)
    location              = db.Column(db.String(200))
    created_by            = db.Column(db.String(80))
    created_at            = db.Column(db.DateTime, default=datetime.utcnow)
    discord_message_id    = db.Column(db.String(50), nullable=True)
    cast_description      = db.Column(db.Text)
    recurrence_pattern    = db.Column(db.String(50), nullable=True)
    recurrence_interval   = db.Column(db.Integer, default=1)
    recurrence_end_date   = db.Column(db.DateTime, nullable=True)
    recurrence_count      = db.Column(db.Integer, nullable=True)
    is_recurring_instance = db.Column(db.Boolean, default=False)
    recurring_event_id    = db.Column(db.Integer, nullable=True)
    crew_assignments = db.relationship('CrewAssignment', backref='event', lazy=True, cascade='all, delete-orphan')
    pick_list_items  = db.relationship('PickListItem',   backref='event', lazy=True, cascade='all, delete-orphan')
    stage_plans      = db.relationship('StagePlan',      backref='event', lazy=True, cascade='all, delete-orphan')


class CrewAssignment(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    crew_member  = db.Column(db.String(80), nullable=False)
    role         = db.Column(db.String(100))
    assigned_at  = db.Column(db.DateTime, default=datetime.utcnow)
    assigned_via = db.Column(db.String(20), default='webapp')


class EventSchedule(db.Model):
    id             = db.Column(db.Integer, primary_key=True)
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    title          = db.Column(db.String(100), nullable=False)
    scheduled_time = db.Column(db.DateTime, nullable=False)
    description    = db.Column(db.Text)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref('schedules', cascade='all, delete-orphan'))


class EventTime(db.Model):
    """A labeled start/end time on an event (e.g. Bump-in, Show 1, Show 2).

    One event page can have many of these.  Everywhere the event is listed
    (calendar, dashboard, Discord, cast pages, emails) each time shows up as
    "{event title} - {label}".  Event.event_date / event_end_date always cover
    the earliest start to the latest end of these times (see services/event_times.py).
    """
    id         = db.Column(db.Integer, primary_key=True)
    event_id   = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False, index=True)
    label      = db.Column(db.String(100), nullable=False)
    start_time = db.Column(db.DateTime, nullable=False)
    end_time   = db.Column(db.DateTime, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref(
        'times', cascade='all, delete-orphan', order_by='EventTime.start_time'))


class EventNote(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    event_id   = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    content    = db.Column(db.Text, nullable=False)
    created_by = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref('notes', cascade='all, delete-orphan'))


class EventAttachment(db.Model):
    """A PDF or photo attached to an event's schedule or run list (shown as a gallery)."""
    id            = db.Column(db.Integer, primary_key=True)
    event_id      = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False, index=True)
    target        = db.Column(db.String(20), nullable=False, default='schedule')   # 'schedule' | 'run'
    kind          = db.Column(db.String(10), nullable=False)                       # 'image' | 'pdf'
    stored_name   = db.Column(db.String(80), nullable=False)    # random name inside uploads/event_files/
    thumb_name    = db.Column(db.String(80))                    # images only
    original_name = db.Column(db.String(200))
    mimetype      = db.Column(db.String(50))
    size_bytes    = db.Column(db.Integer, default=0)
    uploaded_by   = db.Column(db.String(80))
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref(
        'attachments', cascade='all, delete-orphan', order_by='EventAttachment.id'))


class PickListItem(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    item_name    = db.Column(db.String(200), nullable=False)
    quantity     = db.Column(db.Integer, default=1)
    is_checked   = db.Column(db.Boolean, default=False)
    added_by     = db.Column(db.String(80))
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id'))
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id'), nullable=True)
    # Optional reservation window, when the gear is needed outside the event's own times
    # (e.g. collected a day early for prep). NULL = the event's window (services/gear_bookings.py).
    hold_from    = db.Column(db.DateTime, nullable=True)
    hold_until   = db.Column(db.DateTime, nullable=True)
    equipment    = db.relationship('Equipment', backref='pick_list_items')
    # Specific physical units allocated to this line (only for items that track units)
    unit_links   = db.relationship('PickListUnit', backref='pick_list_item',
                                   cascade='all, delete-orphan', order_by='PickListUnit.id')

    @property
    def units(self):
        return [l.unit for l in self.unit_links]


class PickListUnit(db.Model):
    """One physical EquipmentUnit allocated to a pick list line."""
    __tablename__ = 'pick_list_unit'
    __table_args__ = (db.UniqueConstraint('pick_list_item_id', 'unit_id', name='uq_pick_list_unit'),)
    id                = db.Column(db.Integer, primary_key=True)
    pick_list_item_id = db.Column(db.Integer, db.ForeignKey('pick_list_item.id', ondelete='CASCADE'),
                                  nullable=False, index=True)
    unit_id           = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                                  nullable=False, index=True)
    assigned_by       = db.Column(db.String(80))
    assigned_at       = db.Column(db.DateTime, default=datetime.utcnow)
    unit              = db.relationship('EquipmentUnit', backref=db.backref(
        'pick_links', cascade='all, delete-orphan'))


class StagePlan(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    title       = db.Column(db.String(200), nullable=False)
    filename    = db.Column(db.String(300), nullable=False)
    uploaded_by = db.Column(db.String(80))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    event_id    = db.Column(db.Integer, db.ForeignKey('event.id'))


class Shift(db.Model):
    id               = db.Column(db.Integer, primary_key=True)
    event_id         = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    title            = db.Column(db.String(200), nullable=False)
    description      = db.Column(db.Text)
    shift_date       = db.Column(db.DateTime, nullable=False)
    shift_end_date   = db.Column(db.DateTime, nullable=False)
    location         = db.Column(db.String(200))
    positions_needed = db.Column(db.Integer, default=1)
    role             = db.Column(db.String(100))
    is_open          = db.Column(db.Boolean, default=True)
    created_by       = db.Column(db.String(80), nullable=False)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at       = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    event       = db.relationship('Event', backref=db.backref('shifts', cascade='all, delete-orphan'))
    assignments = db.relationship('ShiftAssignment', backref='shift', lazy=True, cascade='all, delete-orphan')


class ShiftAssignment(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    shift_id     = db.Column(db.Integer, db.ForeignKey('shift.id'), nullable=False)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    assigned_by  = db.Column(db.String(80))
    status       = db.Column(db.String(20), default='pending')
    notes        = db.Column(db.Text)
    assigned_at  = db.Column(db.DateTime, default=datetime.utcnow)
    responded_at = db.Column(db.DateTime, nullable=True)
    decline_reason = db.Column(db.String(500), nullable=True)
    reminder_sent_at = db.Column(db.DateTime, nullable=True)    # when the "your shift is tomorrow" email went out
    updated_at   = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = db.relationship('User', backref='shift_assignments')


class ShiftSwap(db.Model):
    """Someone on a shift offers it up; another crew member claims it; an admin approves
    (the assignment then moves to the claimer).  See services/shift_swaps.py."""
    id            = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey('shift_assignment.id'), nullable=False, index=True)
    offered_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    offered_to    = db.Column(db.Text, nullable=True)       # "3,7": only these user ids; empty = anyone eligible
    note          = db.Column(db.String(500), nullable=True)
    status        = db.Column(db.String(20), default='open', index=True)   # open/claimed/approved/rejected/cancelled/expired
    claimed_by_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    claimed_at    = db.Column(db.DateTime, nullable=True)
    decided_by    = db.Column(db.String(80), nullable=True)
    decided_at    = db.Column(db.DateTime, nullable=True)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    assignment = db.relationship('ShiftAssignment', backref=db.backref('swaps', cascade='all, delete-orphan'))
    offered_by = db.relationship('User', foreign_keys=[offered_by_id])
    claimed_by = db.relationship('User', foreign_keys=[claimed_by_id])


class ShiftNote(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    shift_id   = db.Column(db.Integer, db.ForeignKey('shift.id'), nullable=False)
    created_by = db.Column(db.String(80), nullable=False)
    content    = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    shift = db.relationship('Shift', backref='notes')


class ShiftTask(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    shift_id    = db.Column(db.Integer, db.ForeignKey('shift.id'), nullable=False)
    title       = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    is_complete = db.Column(db.Boolean, default=False)
    assigned_to = db.Column(db.String(80))
    created_by  = db.Column(db.String(80), nullable=False)
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    shift = db.relationship('Shift', backref='tasks')


class CastMember(db.Model):
    id             = db.Column(db.Integer, primary_key=True)
    actor_name     = db.Column(db.String(200), nullable=False)
    character_name = db.Column(db.String(200), nullable=False)
    role_type      = db.Column(db.String(50), default='lead')
    contact_email  = db.Column(db.String(120), nullable=True)
    contact_phone  = db.Column(db.String(50), nullable=True)
    notes          = db.Column(db.Text)
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=True)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    user_id        = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    event = db.relationship('Event', backref='cast_members')
    user  = db.relationship('User',  backref='cast_roles')


class CastSchedule(db.Model):
    id             = db.Column(db.Integer, primary_key=True)
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    title          = db.Column(db.String(100), nullable=False)
    scheduled_time = db.Column(db.DateTime, nullable=False)
    description    = db.Column(db.Text)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref('cast_schedules', cascade='all, delete-orphan'))


class CastNote(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    event_id   = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    content    = db.Column(db.Text, nullable=False)
    created_by = db.Column(db.String(80), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref('cast_notes', cascade='all, delete-orphan'))


class CrewRunItem(db.Model):
    """One line of an event's running order.

    Top-level rows (parent_id NULL) are acts / segments: a band, a changeover, the interval.
    Rows with a parent_id are the songs (or items) in that act's set, ordered within it.
    order_number counts within the row's own level. started_at / ended_at are the actual
    times, set from the live clock on the night (venue wall-clock time).
    """
    id           = db.Column(db.Integer, primary_key=True)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    parent_id    = db.Column(db.Integer, db.ForeignKey('crew_run_item.id'), nullable=True)
    order_number = db.Column(db.Integer, nullable=False)
    title        = db.Column(db.String(200), nullable=False)
    description  = db.Column(db.Text)
    duration     = db.Column(db.String(50))
    kind         = db.Column('cue_type', db.String(50))     # Band, Changeover, Interval... (was "cue type")
    notes        = db.Column(db.Text)
    performers   = db.Column(db.Text)                       # who is in it (an act's band members, a class...)
    equipment    = db.Column(db.Text)                       # what it needs: mics, amps, backing track...
    started_at   = db.Column(db.DateTime)
    ended_at     = db.Column(db.DateTime)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    cue_type     = db.synonym('kind')
    event = db.relationship(
        'Event',
        backref=db.backref('crew_run_items', cascade='all, delete-orphan', order_by='CrewRunItem.order_number'),
    )
    songs = db.relationship(
        'CrewRunItem', cascade='all, delete-orphan', order_by='CrewRunItem.order_number',
        backref=db.backref('parent', remote_side=[id]),
    )


class InputChannel(db.Model):
    """One line of an event's input list: a mixer channel and what is plugged into it.

    Built by hand or suggested from the running order's equipment lines (services/input_list.py).
    ``radio`` marks a radio mic, so the radio plan can show who has it in each act.
    """
    id           = db.Column(db.Integer, primary_key=True)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False, index=True)
    channel      = db.Column(db.Integer)                    # desk channel number
    source       = db.Column(db.String(120), nullable=False)  # 'Vocal 1', 'Kick', 'Backing track'
    kind         = db.Column(db.String(120))                # mic or DI type: 'SM58', 'DI', 'Radio headset'
    stand        = db.Column(db.String(80))
    notes        = db.Column(db.Text)
    radio        = db.Column(db.Boolean, default=False)
    equipment_id = db.Column(db.Integer, db.ForeignKey('equipment.id', ondelete='SET NULL'), nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship('Event', backref=db.backref('input_channels', cascade='all, delete-orphan'))
    equipment = db.relationship('Equipment')
    uses = db.relationship('ActInput', backref='channel_row', cascade='all, delete-orphan')


class ActInput(db.Model):
    """An act using a channel: what it is for in that act and who is on it (radio mic plan)."""
    __table_args__ = (db.UniqueConstraint('channel_id', 'act_id', name='uq_act_input'),)
    id         = db.Column(db.Integer, primary_key=True)
    channel_id = db.Column(db.Integer, db.ForeignKey('input_channel.id'), nullable=False, index=True)
    act_id     = db.Column(db.Integer, db.ForeignKey('crew_run_item.id'), nullable=False, index=True)
    label      = db.Column(db.String(120))                  # 'Lead vocal', 'Backing track'
    performer  = db.Column(db.String(120))
    act = db.relationship('CrewRunItem', backref=db.backref('inputs', cascade='all, delete-orphan'))


class CastRunItem(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    event_id      = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False)
    order_number  = db.Column(db.Integer, nullable=False)
    title         = db.Column(db.String(200), nullable=False)
    description   = db.Column(db.Text)
    duration      = db.Column(db.String(50))
    item_type     = db.Column(db.String(50))
    cast_involved = db.Column(db.Text)
    notes         = db.Column(db.Text)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    event = db.relationship(
        'Event',
        backref=db.backref('cast_run_items', cascade='all, delete-orphan', order_by='CastRunItem.order_number'),
    )


class StagePlanTemplate(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    name        = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    design_data = db.Column(db.Text, nullable=False)
    thumbnail   = db.Column(db.String(300))
    created_by  = db.Column(db.String(80))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    is_public   = db.Column(db.Boolean, default=False)


class StagePlanDesign(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    event_id    = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=True)
    template_id = db.Column(db.Integer, db.ForeignKey('stage_plan_template.id'), nullable=True)
    name        = db.Column(db.String(200), nullable=False)
    design_data = db.Column(db.Text, nullable=False)
    thumbnail   = db.Column(db.Text)
    created_by  = db.Column(db.String(80))
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    event    = db.relationship('Event', backref='stage_designs')
    template = db.relationship('StagePlanTemplate', backref='designs')


class StagePlanObject(db.Model):
    id             = db.Column(db.Integer, primary_key=True)
    name           = db.Column(db.String(200), nullable=False)
    category       = db.Column(db.String(100))
    image_data     = db.Column(db.Text, nullable=False)
    default_width  = db.Column(db.Integer, default=100)
    default_height = db.Column(db.Integer, default=100)
    created_by     = db.Column(db.String(80))
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    is_public      = db.Column(db.Boolean, default=True)


class TodoItem(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    user_id      = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title        = db.Column(db.String(200), nullable=False)
    description  = db.Column(db.Text)
    priority     = db.Column(db.String(20), default='medium')
    is_completed = db.Column(db.Boolean, default=False)
    due_date     = db.Column(db.DateTime, nullable=True)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)
    user  = db.relationship('User',  backref='todos')
    event = db.relationship('Event', backref='todos')


class EventTask(db.Model):
    """A task that belongs to an event, to one shift of an event, or to nobody's event at all.

    * ``event_id`` set            -> shown on the event page and, for people linked to the event,
                                     on the Tasks page.  Anyone linked to the event can tick it off.
    * ``shift_id`` also set       -> the task is attached to that shift (event_id is the shift's event).
    * ``event_id`` empty          -> a standalone task an admin assigned to ``assigned_user_id``.
    * ``assigned_user_id`` set    -> given to one person; empty means "anyone on the event".
    """
    id               = db.Column(db.Integer, primary_key=True)
    event_id         = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=True, index=True)
    shift_id         = db.Column(db.Integer, db.ForeignKey('shift.id'), nullable=True, index=True)
    assigned_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True, index=True)
    title            = db.Column(db.String(200), nullable=False)
    description      = db.Column(db.Text)
    priority         = db.Column(db.String(20), default='medium')
    due_date         = db.Column(db.DateTime, nullable=True)
    is_completed     = db.Column(db.Boolean, default=False)
    completed_at     = db.Column(db.DateTime, nullable=True)
    completed_by     = db.Column(db.String(80), nullable=True)
    created_by       = db.Column(db.String(80), nullable=False)
    created_at       = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at       = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Deleting an event deletes its tasks; deleting only a shift keeps the task on the event.
    event    = db.relationship('Event', backref=db.backref('event_tasks', cascade='all, delete-orphan'))
    shift    = db.relationship('Shift', backref=db.backref('event_tasks'))
    assignee = db.relationship('User', foreign_keys=[assigned_user_id], backref='assigned_event_tasks')


class EventTemplate(db.Model):
    """A reusable starting point for an event ("School concert", "Battle of the Bands").

    ``data`` is a JSON snapshot made by services/event_templates.py: the parts that were kept
    (details, schedule, running order, shifts, pick list, tasks), with every time stored as
    minutes from the event's start so it can be laid onto any new date.
    """
    __tablename__ = 'event_template'
    id              = db.Column(db.Integer, primary_key=True)
    name            = db.Column(db.String(120), nullable=False)
    data            = db.Column(db.Text, nullable=False, default='{}')
    source_event_id = db.Column(db.Integer, nullable=True)      # where it was saved from (may be gone)
    created_by      = db.Column(db.String(80))
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class BackstageCall(db.Model):
    """One call given from the stage manager's call desk ("Half", "Beginners", custom text...).

    The newest row for an event is what the backstage display shows; a row with
    ``kind == 'clear'`` blanks the display.  Rows are the event's call log.
    ``sent_at`` is the venue's local wall-clock time, like every event time.
    """
    id       = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('event.id'), nullable=False, index=True)
    kind     = db.Column(db.String(30), nullable=False, default='custom')
    message  = db.Column(db.String(200), nullable=False, default='')
    sent_by  = db.Column(db.String(80), nullable=False)
    sent_at  = db.Column(db.DateTime, nullable=False, default=datetime.now)
    # When the call comes off the screens by itself (None: stays up until cleared or replaced)
    clear_at = db.Column(db.DateTime)
    event = db.relationship('Event', backref=db.backref(
        'backstage_calls', cascade='all, delete-orphan', order_by='BackstageCall.id'))


class UserUnavailability(db.Model):
    id                  = db.Column(db.Integer, primary_key=True)
    user_id             = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title               = db.Column(db.String(200), nullable=False)
    description         = db.Column(db.Text)
    start_date          = db.Column(db.DateTime, nullable=False)
    end_date            = db.Column(db.DateTime, nullable=False)
    is_all_day          = db.Column(db.Boolean, default=False)
    created_at          = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at          = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    recurrence_pattern  = db.Column(db.String(50), nullable=True)
    recurrence_interval = db.Column(db.Integer, default=1)
    recurrence_end_date = db.Column(db.DateTime, nullable=True)
    recurrence_count    = db.Column(db.Integer, nullable=True)
    user = db.relationship('User', backref='unavailabilities')


class RecurringUnavailability(db.Model):
    id              = db.Column(db.Integer, primary_key=True)
    user_id         = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    title           = db.Column(db.String(200), nullable=False)
    description     = db.Column(db.Text)
    start_time      = db.Column(db.String(5), nullable=False)
    end_time        = db.Column(db.String(5), nullable=False)
    pattern_type    = db.Column(db.String(20), nullable=False)
    days_of_week    = db.Column(db.String(50), nullable=True)
    day_of_month    = db.Column(db.Integer, nullable=True)
    start_date      = db.Column(db.DateTime, nullable=False)
    end_date        = db.Column(db.DateTime, nullable=True)
    is_active       = db.Column(db.Boolean, default=True)
    created_at      = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at      = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = db.relationship('User', backref='recurring_unavailabilities')

class EmailOTP(db.Model):
    """Stores active email-based OTP codes for 2FA.
    
    A user may have either TOTP *or* Email OTP enabled — not both simultaneously.
    The 'enabled' flag marks whether email OTP is the user's chosen 2FA method.
    """
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), unique=True, nullable=False)
    enabled    = db.Column(db.Boolean, default=False)
    # Transient OTP fields — reset after each use
    otp_code   = db.Column(db.String(8), nullable=True)
    otp_expiry = db.Column(db.DateTime, nullable=True)
    otp_used   = db.Column(db.Boolean, default=True)   # True = no active code
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = db.relationship('User', backref='email_otp')


class AppSetting(db.Model):
    """Simple key/value store for admin-configurable settings (JSON-encoded values)."""
    key        = db.Column(db.String(100), primary_key=True)
    value      = db.Column(db.Text, nullable=False, default='null')
    updated_by = db.Column(db.String(80))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ---------------------------------------------------------------------------
# Consumables: stock counted by quantity (tape, batteries, gels, lamps…). See routes/consumables.py
# ---------------------------------------------------------------------------

class Consumable(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    name          = db.Column(db.String(200), nullable=False)
    category      = db.Column(db.String(100))
    unit          = db.Column(db.String(40), default='each')      # rolls, packs, each, sheets…
    quantity      = db.Column(db.Integer, nullable=False, default=0)
    low_threshold = db.Column(db.Integer, nullable=False, default=0)  # low when quantity <= this (0 = never)
    reorder_qty   = db.Column(db.Integer, nullable=True)            # how many to buy, for the shopping list
    location      = db.Column(db.String(200))
    supplier      = db.Column(db.String(200))
    supplier_url  = db.Column(db.String(500))
    notes         = db.Column(db.Text)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    movements     = db.relationship('ConsumableMovement', backref='consumable', lazy='dynamic',
                                    cascade='all, delete-orphan', order_by='ConsumableMovement.id.desc()')

    @property
    def is_low(self) -> bool:
        return (self.low_threshold or 0) > 0 and (self.quantity or 0) <= self.low_threshold


class ConsumableMovement(db.Model):
    """One change to a consumable's stock: use (negative), restock (positive) or a stock count."""
    id             = db.Column(db.Integer, primary_key=True)
    consumable_id  = db.Column(db.Integer, db.ForeignKey('consumable.id', ondelete='CASCADE'),
                               nullable=False, index=True)
    kind           = db.Column(db.String(20), nullable=False)       # use | restock | count
    change         = db.Column(db.Integer, nullable=False)          # signed
    quantity_after = db.Column(db.Integer, nullable=False)
    event_id       = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'),
                               nullable=True, index=True)
    event_title    = db.Column(db.String(200))                      # kept if the event is deleted
    note           = db.Column(db.String(300))
    by_username    = db.Column(db.String(80))
    created_at     = db.Column(db.DateTime, default=datetime.utcnow, index=True)



class PushSubscription(db.Model):
    """One browser/device that opted in to Web Push (see services/push_service.py)."""
    __tablename__ = 'push_subscription'
    id         = db.Column(db.Integer, primary_key=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    endpoint   = db.Column(db.String(700), unique=True, nullable=False)
    p256dh     = db.Column(db.String(200), nullable=False)
    auth       = db.Column(db.String(100), nullable=False)
    user_agent = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class PushPreference(db.Model):
    """Kinds of push a user turned off (JSON list); anything not listed is on."""
    __tablename__ = 'push_preference'
    user_id        = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    disabled_kinds = db.Column(db.Text, nullable=False, default='[]')


# ---------------------------------------------------------------------------
# Remove an attachment's files from disk once the row is really gone
# ---------------------------------------------------------------------------
# Rows can disappear by deleting one attachment or by deleting a whole event
# (cascade).  The files are only removed after the transaction commits, so a
# rolled-back delete never leaves a row pointing at a missing file.

import os as _os
from flask import current_app as _current_app
from sqlalchemy import event as _sa_event
from sqlalchemy.orm import Session as _Session


def event_files_dir() -> str:
    return _os.path.abspath(_os.path.join(_current_app.config['UPLOAD_FOLDER'], 'event_files'))


@_sa_event.listens_for(EventAttachment, 'after_delete')
def _queue_attachment_files(mapper, connection, target):
    session = _Session.object_session(target)
    if session is None:
        return
    pending = session.info.setdefault('pending_file_deletes', [])
    for name in (target.stored_name, target.thumb_name):
        if name:
            pending.append(_os.path.join(event_files_dir(), name))


@_sa_event.listens_for(_Session, 'after_commit')
def _remove_deleted_files(session):
    for path in session.info.pop('pending_file_deletes', []):
        try:
            _os.remove(path)
        except OSError:
            pass


@_sa_event.listens_for(_Session, 'after_rollback')
def _forget_pending_deletes(session):
    session.info.pop('pending_file_deletes', None)


class CaseItem(db.Model):
    """A unit packed in a road case / kit (itself a unit of an `is_case` type).
    unit_id is unique: an item is in at most one case at a time. missing_at is set
    when someone flags it as not in the case during a scan, cleared when it is found."""
    __tablename__ = 'case_item'
    id               = db.Column(db.Integer, primary_key=True)
    case_id          = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                                 nullable=False, index=True)
    unit_id          = db.Column(db.Integer, db.ForeignKey('equipment_unit.id', ondelete='CASCADE'),
                                 nullable=False, unique=True)
    added_by         = db.Column(db.String(80))
    added_at         = db.Column(db.DateTime, default=datetime.now)
    missing_at       = db.Column(db.DateTime)
    missing_by       = db.Column(db.String(80))
    missing_event_id = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'))
    case = db.relationship('EquipmentUnit', foreign_keys=[case_id], backref=db.backref(
        'case_contents', cascade='all, delete-orphan', order_by='CaseItem.id'))
    unit = db.relationship('EquipmentUnit', foreign_keys=[unit_id], backref=db.backref(
        'case_link', uselist=False, cascade='all, delete-orphan'))
    missing_event = db.relationship('Event')

    def to_dict(self):
        c = self.case
        return {
            'id':             self.id,
            'case_id':        self.case_id,
            'case_tag':       c.asset_tag if c else '',
            'case_name':      c.equipment.name if c and c.equipment else '',
            'unit_id':        self.unit_id,
            'missing':        self.missing_at is not None,
            'missing_at':     self.missing_at.strftime('%d %b %Y, %H:%M') if self.missing_at else '',
            'missing_by':     self.missing_by or '',
            'missing_event':  self.missing_event.title if self.missing_event else '',
        }


# ---------------------------------------------------------------------------
# Gear history and labels
# ---------------------------------------------------------------------------

class GearStillOut(Exception):
    """Raised when something tries to delete an event that still has gear checked out to it."""


def gear_out_on_event(event):
    """What is still checked out to an event: (unit check-outs, bulk check-outs)."""
    units = [c for c in (event.unit_checkouts or []) if c.returned_at is None]
    bulk = [b for b in (event.bulk_checkouts or []) if b.returned_at is None]
    return units, bulk


def gear_out_message(event):
    units, bulk = gear_out_on_event(event)
    if not units and not bulk:
        return None
    parts = [c.unit.asset_tag for c in units[:5] if c.unit]
    parts += [f'{b.outstanding} × {b.equipment.name}' for b in bulk[:5] if b.equipment]
    n = len(units) + sum(b.outstanding for b in bulk)
    more = ' and more' if len(units) > 5 or len(bulk) > 5 else ''
    return (f'{event.title} still has {n} item{"" if n == 1 else "s"} of gear checked out '
            f'({", ".join(parts)}{more}). Scan it back in, or mark it lost, before deleting the event.')


@_sa_event.listens_for(_Session, 'before_flush')
def _keep_gear_history(session, flush_context, instances):
    """Deleting an event never deletes its check-out history: the rows keep the event's title
    and lose the link. An event with gear still out can't be deleted at all."""
    for obj in list(session.deleted):
        if not isinstance(obj, Event):
            continue
        msg = gear_out_message(obj)
        if msg:
            raise GearStillOut(msg)
        for c in list(obj.unit_checkouts or []) + list(obj.bulk_checkouts or []):
            if not c.event_title:
                c.event_title = obj.title
            c.event_id = None


# A printed QR label holds a row id (/equipment/unit/98/view). SQLite reuses the highest id
# after that row is deleted, so an old sticker would silently point at the next new item.
# Never hand out an id at or below one that has been deleted.
_ID_FLOOR_KEY = 'id_floor:{}'


def _id_floor(connection, table):
    st = AppSetting.__table__
    row = connection.execute(st.select().where(st.c.key == _ID_FLOOR_KEY.format(table))).first()
    try:
        return int(row.value) if row else 0
    except (TypeError, ValueError):
        return 0


def _never_reuse_ids(model):
    table = model.__table__

    @_sa_event.listens_for(model, 'before_insert')
    def _next_id(mapper, connection, target):
        if target.id is not None or connection.dialect.name != 'sqlite':
            return                           # other databases use sequences, which never go back
        top = connection.execute(db.select(db.func.max(table.c.id))).scalar() or 0
        last = connection.info.get(('last_id', table.name), 0)
        target.id = max(top, _id_floor(connection, table.name), last) + 1
        connection.info[('last_id', table.name)] = target.id

    @_sa_event.listens_for(model, 'after_delete')
    def _raise_floor(mapper, connection, target):
        key = _ID_FLOOR_KEY.format(table.name)
        if target.id is None or target.id <= _id_floor(connection, table.name):
            return
        st = AppSetting.__table__
        if connection.execute(st.select().where(st.c.key == key)).first():
            connection.execute(st.update().where(st.c.key == key).values(value=str(target.id)))
        else:
            connection.execute(st.insert().values(key=key, value=str(target.id), updated_by='system'))


for _m in (Equipment, EquipmentUnit, Consumable):
    _never_reuse_ids(_m)


# Training sign-off tables (kept in their own module; see models_training.py)
from models_training import *  # noqa: E402,F401,F403


# ---------------------------------------------------------------------------
# Scan stations (kiosk mode at the store-room door); see routes/scan_station.py
# ---------------------------------------------------------------------------

class ScanStation(db.Model):
    """A shared tablet/PC that can only scan gear in and out. It holds a device token
    (only its hash is stored) and is paired with a one-time code an admin hands out."""
    __tablename__ = 'scan_station'
    id                 = db.Column(db.Integer, primary_key=True)
    name               = db.Column(db.String(100), nullable=False)
    token_hash         = db.Column(db.String(64), unique=True, nullable=True, index=True)
    pairing_hash       = db.Column(db.String(64), nullable=True, index=True)
    pairing_expires_at = db.Column(db.DateTime, nullable=True)
    idle_seconds       = db.Column(db.Integer, default=90)
    created_by         = db.Column(db.String(80))
    created_at         = db.Column(db.DateTime, default=datetime.utcnow)
    paired_at          = db.Column(db.DateTime, nullable=True)
    last_seen_at       = db.Column(db.DateTime, nullable=True)
    revoked_at         = db.Column(db.DateTime, nullable=True)


class StationBadge(db.Model):
    """How a person identifies at a scan station: their badge QR and/or a short PIN."""
    __tablename__ = 'station_badge'
    id            = db.Column(db.Integer, primary_key=True)
    user_id       = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'),
                              unique=True, nullable=False)
    badge_code    = db.Column(db.String(64), unique=True, nullable=True, index=True)
    pin_hash      = db.Column(db.String(200), nullable=True)
    pin_failures  = db.Column(db.Integer, default=0)
    locked_until  = db.Column(db.DateTime, nullable=True)
    updated_at    = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('station_badge', uselist=False,
                                                      cascade='all, delete-orphan'))


# ---------------------------------------------------------------------------
# Availability polls: "Who can do these dates?"  See routes/polls.py.
# ---------------------------------------------------------------------------

class AvailabilityPoll(db.Model):
    """A manager asks a group of people which of some dates / times they can do."""
    __tablename__ = 'availability_poll'
    id           = db.Column(db.Integer, primary_key=True)
    title        = db.Column(db.String(200), nullable=False)
    message      = db.Column(db.Text)
    # Optional: the event this poll is for (the default target when adding the Yes people)
    event_id     = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'), nullable=True, index=True)
    audience     = db.Column(db.String(20), nullable=False, default='all')   # all | people | skills
    audience_ids = db.Column(db.Text, nullable=False, default='[]')          # JSON user ids or skill ids
    answer_by    = db.Column(db.DateTime, nullable=True)                     # shown to crew; not enforced
    created_by   = db.Column(db.String(80))
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)
    closed_at    = db.Column(db.DateTime, nullable=True)
    closed_by    = db.Column(db.String(80))
    reminded_at  = db.Column(db.DateTime, nullable=True)
    event      = db.relationship('Event')
    slots      = db.relationship('AvailabilityPollSlot', backref='poll', cascade='all, delete-orphan',
                                 order_by='AvailabilityPollSlot.position')
    recipients = db.relationship('AvailabilityPollRecipient', backref='poll', cascade='all, delete-orphan')

    @property
    def is_open(self) -> bool:
        return self.closed_at is None


class AvailabilityPollSlot(db.Model):
    """One date / time slot in a poll; optionally one of an event's times."""
    __tablename__ = 'availability_poll_slot'
    id       = db.Column(db.Integer, primary_key=True)
    poll_id  = db.Column(db.Integer, db.ForeignKey('availability_poll.id', ondelete='CASCADE'),
                         nullable=False, index=True)
    label    = db.Column(db.String(150))
    start    = db.Column(db.DateTime, nullable=False)
    end      = db.Column(db.DateTime, nullable=True)
    all_day  = db.Column(db.Boolean, default=False)
    event_id = db.Column(db.Integer, db.ForeignKey('event.id', ondelete='SET NULL'), nullable=True)
    position = db.Column(db.Integer, default=0)
    event     = db.relationship('Event')
    responses = db.relationship('AvailabilityPollResponse', backref='slot', cascade='all, delete-orphan')


class AvailabilityPollRecipient(db.Model):
    """Someone asked in a poll (fixed when the poll is sent, so later sign-ups aren't chased)."""
    __tablename__ = 'availability_poll_recipient'
    __table_args__ = (db.UniqueConstraint('poll_id', 'user_id', name='uq_poll_recipient'),)
    id       = db.Column(db.Integer, primary_key=True)
    poll_id  = db.Column(db.Integer, db.ForeignKey('availability_poll.id', ondelete='CASCADE'),
                         nullable=False, index=True)
    user_id  = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    added_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship('User', backref=db.backref('poll_invites', cascade='all, delete-orphan'))


class AvailabilityPollResponse(db.Model):
    """One person's Yes / Maybe / No for one slot, with an optional note."""
    __tablename__ = 'availability_poll_response'
    __table_args__ = (db.UniqueConstraint('slot_id', 'user_id', name='uq_poll_response'),)
    id         = db.Column(db.Integer, primary_key=True)
    slot_id    = db.Column(db.Integer, db.ForeignKey('availability_poll_slot.id', ondelete='CASCADE'),
                           nullable=False, index=True)
    user_id    = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    answer     = db.Column(db.String(5), nullable=False)        # yes | maybe | no
    note       = db.Column(db.String(300))
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = db.relationship('User', backref=db.backref('poll_responses', cascade='all, delete-orphan'))
