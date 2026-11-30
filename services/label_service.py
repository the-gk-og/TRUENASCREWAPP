"""services/label_service.py — QR label sheets for gear, kits and road cases.

Lays labels out on real sticker sheets (Avery L7160, L7651, L7169), on cable flags
cut from a full-sheet label, or one per page for a roll label printer, and draws
the QR codes as vector squares so they stay sharp at any size.

Every QR holds something the scan pages already read (see `resolve_code` in
routes/unit_tracking.py): the item's page link (/equipment/unit/<id>/view or
/equipment/<id>/view) or just its code (asset tag / barcode). The code is also
printed as text, so a handheld barcode-less search still works.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas


@dataclass(frozen=True)
class Sheet:
    key: str
    name: str
    hint: str
    label_w: float           # mm
    label_h: float
    cols: int
    rows: int
    left: float              # mm from the page's left edge to the first label
    top: float               # mm from the page's top edge to the first label
    h_pitch: float           # mm from one label's left edge to the next one's
    v_pitch: float
    page: tuple = (210.0, 297.0)
    corner: float = 0.0      # corner radius, for the outline / test page only
    style: str = 'auto'      # 'auto' or 'flag' (two copies with a wrap gap between)
    cut_lines: bool = False  # plain sheets you cut up: always draw faint cut guides

    @property
    def per_page(self):
        return self.cols * self.rows

    def origin(self, index):
        """Bottom-left corner (mm, PDF coordinates) of label `index` on its page."""
        col, row = index % self.cols, index // self.cols
        x = self.left + col * self.h_pitch
        y = self.page[1] - self.top - row * self.v_pitch - self.label_h
        return x, y


SHEETS = {s.key: s for s in (
    Sheet('l7160', 'Avery L7160 / J8160 — 21 per A4 sheet (63.5 × 38.1 mm)',
          'General gear: mics, DI boxes, lights, stands.',
          63.5, 38.1, 3, 7, left=7.25, top=15.15, h_pitch=66.0, v_pitch=38.1, corner=2.5),
    Sheet('l7651', 'Avery L7651 / J8651 — 65 per A4 sheet (38.1 × 21.2 mm)',
          'Small items: adaptors, wireless packs, clamps. Code only, no room for much else.',
          38.1, 21.2, 5, 13, left=4.75, top=10.7, h_pitch=40.6, v_pitch=21.2, corner=1.5),
    Sheet('cable', 'Cable flags — 26 per A4 (90 × 20 mm, cut from a full-sheet label)',
          'Print on a full-page sticker sheet (e.g. Avery L7167), cut along the guides, wrap the middle '
          'round the cable and stick the two ends back to back. Both sides show the code.',
          90.0, 20.0, 2, 13, left=12.0, top=18.5, h_pitch=96.0, v_pitch=20.0,
          style='flag', cut_lines=True),
    Sheet('l7169', 'Road case — Avery L7169 / J8169, 4 per A4 sheet (99.1 × 139 mm)',
          'One big label per case, readable across the dock.',
          99.1, 139.0, 2, 2, left=4.65, top=9.5, h_pitch=101.6, v_pitch=139.0, corner=3.0),
    Sheet('roll62', 'Label printer roll — 62 × 29 mm, one per page (Brother DK-11209)',
          'For a Brother QL or similar: set the printer to 62 × 29 mm labels and print at 100%.',
          62.0, 29.0, 1, 1, left=0.0, top=0.0, h_pitch=62.0, v_pitch=29.0, page=(62.0, 29.0)),
)}
DEFAULT_SHEET = 'l7160'


@dataclass
class Label:
    code: str                       # asset tag or barcode, printed under / beside the QR
    link: str                       # page path, e.g. /equipment/unit/12/view
    name: str = ''
    category: str = ''
    kind: str = 'unit'              # 'unit', 'type' (group label) or 'case'
    extra: str = ''                 # e.g. "6 items"
    ref: tuple = field(default=(), compare=False)   # ('unit', id) / ('type', id) for bookkeeping


@dataclass
class Options:
    show_name: bool = True
    show_category: bool = False
    property_text: str = ''          # "Property of …" line; blank leaves it off
    qr_content: str = 'link'         # 'link' (full URL, a phone camera opens it) or 'code'
    base_url: str = ''
    skip: int = 0                    # labels already used on the first sheet
    offset_x: float = 0.0            # mm, nudges everything right (printer drift)
    offset_y: float = 0.0            # mm, nudges everything down
    outline: bool = False            # draw each label's edge (for checking on plain paper)


# ---------------------------------------------------------------------------
# QR
# ---------------------------------------------------------------------------

def qr_matrix(data):
    """The QR modules (list of rows of bools), no quiet zone. Medium error correction."""
    import qrcode
    qr = qrcode.QRCode(border=0, error_correction=qrcode.constants.ERROR_CORRECT_M)
    qr.add_data(data)
    qr.make(fit=True)
    return qr.get_matrix()


def draw_qr(c, data, x, y, size):
    """Draw a QR code of side `size` (points) with its bottom-left at (x, y)."""
    matrix = qr_matrix(data)
    n = len(matrix)
    m = size / n
    c.saveState()
    c.setFillColorRGB(0, 0, 0)
    p = c.beginPath()
    for r, row in enumerate(matrix):
        col = 0
        while col < n:                          # one rectangle per horizontal run
            if row[col]:
                start = col
                while col < n and row[col]:
                    col += 1
                p.rect(x + start * m, y + size - (r + 1) * m, (col - start) * m, m)
            else:
                col += 1
    c.drawPath(p, stroke=0, fill=1)
    c.restoreState()
    return n


def qr_data(label, opts):
    if opts.qr_content == 'code':
        return label.code
    return (opts.base_url or '').rstrip('/') + label.link


# ---------------------------------------------------------------------------
# Text fitting
# ---------------------------------------------------------------------------

def _fit(c, text, font, max_size, min_size, width):
    """(size, text): the largest size ≤ max_size at which `text` fits `width`,
    ellipsized at min_size if it still doesn't."""
    size = max_size
    while size > min_size and c.stringWidth(text, font, size) > width:
        size = max(min_size, size - 0.25)
    if c.stringWidth(text, font, size) > width:
        while text and c.stringWidth(text + '…', font, size) > width:
            text = text[:-1]
        text = text.rstrip() + '…'
    return size, text


def _wrap(c, text, font, size, width):
    """Greedy word wrap; a single word longer than the width stays on its own line."""
    lines, cur = [], ''
    for word in text.split():
        trial = f'{cur} {word}'.strip()
        if cur and c.stringWidth(trial, font, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + ([cur] if cur else [])


def _fit_wrapped(c, text, font, max_size, min_size, width, max_lines):
    """(size, [lines]): the largest size at which `text` wraps into ≤ max_lines lines
    that each fit `width`; at min_size the last line is ellipsized."""
    size = max_size
    while True:
        lines = _wrap(c, text, font, size, width)
        if len(lines) <= max_lines and all(c.stringWidth(l, font, size) <= width for l in lines):
            return size, lines
        if size <= min_size:
            break
        size = max(min_size, size - 0.25)
    head = lines[:max_lines - 1]
    rest = ' '.join(lines[max_lines - 1:])
    return size, head + [_fit(c, rest, font, size, size, width)[1]]


def _text_lines(label, opts, big):
    """[(text, font, max_pt, min_pt, max_lines)] in print order. The code always comes first."""
    lines = [(label.code, 'Helvetica-Bold', 40 if big else 12, 5, 1)]
    if opts.show_name and label.name:
        name = label.name + (f' · {label.extra}' if label.extra else '')
        lines.append((name, 'Helvetica', 18 if big else 8, 5, 2))
    if opts.show_category and label.category:
        lines.append((label.category, 'Helvetica-Oblique', 13 if big else 6.5, 4.5, 1))
    if opts.property_text:
        lines.append((opts.property_text, 'Helvetica', 11 if big else 6, 4.5, 2))
    return lines


LEADING = 1.18


def _draw_text_block(c, lines, x, y, w, h, align='left'):
    """Fit `lines` into the box, dropping whole entries from the end if there isn't
    room, and centre the block vertically. Returns how many entries were drawn."""
    rows = []                                       # [(entry index, size, text, font)]
    for i, (t, f, mx, mn, n) in enumerate(l for l in lines if l[0]):
        size, parts = _fit_wrapped(c, t, f, mx, mn, w, n)
        rows += [(i, size, p, f) for p in parts]
    height = lambda rs: sum(r[1] * LEADING for r in rs)
    while rows and height(rows) > h and rows[-1][0] > 0:
        last = rows[-1][0]
        rows = [r for r in rows if r[0] != last]
    if not rows:
        return 0
    if height(rows) > h:                            # only the code left and still too tall
        _, s, t, f = rows[0]
        s = max(3, h / LEADING)
        rows = [(0, s, _fit(c, t, f, s, s, w)[1], f)]
    cy = y + (h + height(rows)) / 2
    for i, size, text, font in rows:
        cy -= size * LEADING
        c.setFont(font, size)
        c.setFillColorRGB(0, 0, 0) if i == 0 else c.setFillColorRGB(0.2, 0.2, 0.2)
        if align == 'center':
            c.drawCentredString(x + w / 2, cy + size * 0.25, text)
        else:
            c.drawString(x, cy + size * 0.25, text)
    return rows[-1][0] + 1


# ---------------------------------------------------------------------------
# One label
# ---------------------------------------------------------------------------

def _pad(w, h):
    return max(1.5 * mm, min(5 * mm, min(w, h) * 0.08))


def draw_label(c, label, opts, x, y, w, h, style='auto'):
    """Draw one label in the box (points) with bottom-left (x, y)."""
    data = qr_data(label, opts)
    if style == 'flag':
        wrap = 10 * mm                               # the middle goes round the cable
        half = (w - wrap) / 2
        for hx in (x, x + half + wrap):
            _draw_landscape(c, label, opts, data, hx, y, half, h)
        c.saveState()
        c.setStrokeColorRGB(0.6, 0.6, 0.6)
        c.setLineWidth(0.3)
        c.setDash(1, 2)
        for lx in (x + half, x + half + wrap):
            c.line(lx, y + 1.5 * mm, lx, y + h - 1.5 * mm)
        c.restoreState()
        return
    if h > w * 1.2:
        _draw_portrait(c, label, opts, data, x, y, w, h)
    else:
        _draw_landscape(c, label, opts, data, x, y, w, h)


def _draw_landscape(c, label, opts, data, x, y, w, h):
    pad = _pad(w, h)
    q = min(h - 2 * pad, w * 0.5)
    qx, qy = x + pad, y + (h - q) / 2
    draw_qr(c, data, qx, qy, q)
    tx = qx + q + max(pad * 0.8, 1.2 * mm)
    tw = x + w - pad * 0.8 - tx
    _draw_text_block(c, _text_lines(label, opts, big=False), tx, y + pad * 0.6, tw, h - 1.2 * pad)


def _draw_portrait(c, label, opts, data, x, y, w, h):
    pad = _pad(w, h)
    q = min(w - 2 * pad, h * 0.6)
    qx, qy = x + (w - q) / 2, y + h - pad - q
    draw_qr(c, data, qx, qy, q)
    _draw_text_block(c, _text_lines(label, opts, big=True), x + pad, y + pad,
                     w - 2 * pad, qy - (y + pad) - pad * 0.5, align='center')


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------

def _outline(c, sheet, x, y, w, h, dashed=False):
    c.saveState()
    c.setStrokeColorRGB(0.55, 0.55, 0.55)
    c.setLineWidth(0.3)
    if dashed:
        c.setDash(2, 2)
    r = sheet.corner * mm
    if r:
        c.roundRect(x, y, w, h, r, stroke=1, fill=0)
    else:
        c.rect(x, y, w, h, stroke=1, fill=0)
    c.restoreState()


def positions(sheet, count, skip=0):
    """[(page, index_on_page)] for `count` labels, starting after `skip` used ones."""
    skip = max(0, min(int(skip or 0), sheet.per_page - 1))
    return [divmod(skip + i, sheet.per_page) for i in range(count)]


def render_pdf(labels, sheet_key=DEFAULT_SHEET, opts=None, title='ShowWise labels'):
    """The labels as PDF bytes, laid out on `sheet_key`."""
    sheet = SHEETS.get(sheet_key) or SHEETS[DEFAULT_SHEET]
    opts = opts or Options()
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(sheet.page[0] * mm, sheet.page[1] * mm))
    c.setTitle(title)
    c.setAuthor('ShowWise')
    dx, dy = opts.offset_x * mm, -opts.offset_y * mm
    w, h = sheet.label_w * mm, sheet.label_h * mm
    page = 0
    for label, (p, idx) in zip(labels, positions(sheet, len(labels), opts.skip)):
        while page < p:
            c.showPage()
            page += 1
        ox, oy = sheet.origin(idx)
        x, y = ox * mm + dx, oy * mm + dy
        if opts.outline or sheet.cut_lines:
            _outline(c, sheet, x, y, w, h, dashed=sheet.cut_lines and not opts.outline)
        draw_label(c, label, opts, x, y, w, h, sheet.style)
    if not labels:
        c.setFont('Helvetica', 12)
        c.drawString(15 * mm, sheet.page[1] * mm - 20 * mm, 'No labels to print.')
    c.showPage()
    c.save()
    return buf.getvalue()


def render_test_page(sheet_key=DEFAULT_SHEET, offset_x=0.0, offset_y=0.0):
    """One page with every label's outline and number, plus a 100 mm ruler, to print
    on plain paper and hold against a label sheet up to the light."""
    sheet = SHEETS.get(sheet_key) or SHEETS[DEFAULT_SHEET]
    buf = io.BytesIO()
    pw, ph = sheet.page[0] * mm, sheet.page[1] * mm
    c = rl_canvas.Canvas(buf, pagesize=(pw, ph))
    c.setTitle(f'Alignment test — {sheet.name}')
    dx, dy = offset_x * mm, -offset_y * mm
    w, h = sheet.label_w * mm, sheet.label_h * mm
    for idx in range(sheet.per_page):
        ox, oy = sheet.origin(idx)
        x, y = ox * mm + dx, oy * mm + dy
        _outline(c, sheet, x, y, w, h)
        c.setFont('Helvetica', 7 if h > 15 * mm else 5)
        c.setFillColorRGB(0.4, 0.4, 0.4)
        c.drawCentredString(x + w / 2, y + h / 2 - 2, str(idx + 1))
    if sheet.page[1] >= 100:                         # a ruler to check "print at 100%"
        rx, ry = (pw - 100 * mm) / 2, 5 * mm
        c.setLineWidth(0.4)
        c.line(rx, ry, rx + 100 * mm, ry)
        for i in range(11):
            c.line(rx + i * 10 * mm, ry, rx + i * 10 * mm, ry + (2.5 if i % 5 else 4) * mm)
        c.setFont('Helvetica', 5.5)
        c.drawCentredString(pw / 2, ry + 1.2 * mm, 'this line is 100 mm — if not, print at "Actual size" / 100%')
    c.showPage()
    c.save()
    return buf.getvalue()
