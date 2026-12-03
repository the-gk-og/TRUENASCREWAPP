"""
routes/event_io.py
==================
Import / export for an event's schedule and running order, plus PDF / photo uploads.

Spreadsheets (CSV or Excel .xlsx)
---------------------------------
* Download a template (xlsx or csv) - it has the right columns and example rows.
* Export what is on the event now, in exactly the template layout, so an
  exported file can be edited and imported back.
* Import a file.  Either add to what is there or replace it.  An import is
  all-or-nothing: if any row has a problem nothing is changed and every problem
  is listed with its row number.

PDF / photo attachments
-----------------------
* Attached to the schedule or the running order and shown as a gallery on the event.
* Photos are checked, auto-rotated, shrunk and given a thumbnail; PDFs are
  checked and stored as-is.  Files get random names on disk.

Who can do what: any crew member can download templates, export and view
files.  Admins (the same people who can edit the schedule and running order) import,
upload and delete.
"""

import csv
import io
import os
import re
import uuid
import zipfile
from datetime import date, datetime, time, timedelta

from flask import Blueprint, jsonify, request, send_file, send_from_directory, url_for
from flask_login import current_user, login_required
from PIL import Image, ImageOps, UnidentifiedImageError

from decorators import crew_required
from extensions import db
from models import CrewRunItem, Event, EventAttachment, EventSchedule, event_files_dir
from routes.events import (
    ApiError, _run_payload, _schedule_payload, event_end, manager_required,
)

event_io_bp = Blueprint('event_io', __name__)

MAX_IMPORT_BYTES = 2 * 1024 * 1024         # spreadsheet size
MAX_IMPORT_ROWS = 500
MAX_SCAN_ROWS = 3000                        # blank-row padding in a sheet is skipped, but not forever
MAX_FILE_BYTES = 15 * 1024 * 1024           # one PDF / photo (the app-wide request limit is 16 MB)
MAX_ATTACHMENTS_PER_TARGET = 30
MAX_PIXELS = 60_000_000
MAX_SIDE = 2400
THUMB_SIDE = 400
MAX_PROBLEMS_SHOWN = 25
TYPES = ['Band', 'Act', 'Song', 'Changeover', 'Interval', 'Speech', 'Other']
SONG_TYPES = {'song', 'track', 'number', 'tune'}     # a row of this type goes in the set of the act above it

# key, header shown to the user, column width
KINDS = {
    'schedule': {
        'label': 'Schedule', 'sheet': 'Schedule', 'slug': 'schedule',
        'columns': [('date', 'Date', 14), ('time', 'Time', 12), ('title', 'Title', 36), ('description', 'Description', 60)],
        'required': ('time', 'title'),
    },
    'run': {
        'label': 'Running order', 'sheet': 'Running order', 'slug': 'running-order',
        'columns': [('title', 'Title', 36), ('duration', 'Length', 14), ('kind', 'Type', 16),
                    ('description', 'Description', 50), ('notes', 'Notes', 40),
                    ('performers', 'Performers', 30), ('equipment', 'Equipment', 36)],
        'required': ('title',),
    },
}

# Other names people use for the same column (compared lower-case, punctuation squashed)
ALIASES = {
    'schedule': {
        'date': {'date', 'day'},
        'time': {'time', 'start', 'start time', 'when', 'at'},
        'title': {'title', 'what happens', 'item', 'name', 'activity', 'event', 'song', 'band', 'act',
                  'session', 'slot', 'what', 'performance'},
        'description': {'description', 'details', 'detail', 'desc', 'notes', 'note', 'musicians', 'musos',
                        'crew', 'who', 'people', 'performers', 'students'},
    },
    'run': {
        'title': {'title', 'item', 'name', 'what', 'act', 'song', 'band', 'band name', 'piece', 'group',
                  'performance', 'segment'},
        'duration': {'duration', 'length', 'dur', 'running time', 'set length', 'timing', 'mins', 'minutes'},
        'kind': {'type', 'kind', 'cue type', 'cue', 'department', 'dept', 'segment'},
        'description': {'description', 'details', 'detail', 'desc'},
        'notes': {'notes', 'note', 'comments', 'comment', 'tuning', 'tuning or other', 'other'},
        'performers': {'performers', 'performer', 'students', 'who', 'cast', 'artists', 'members', 'people',
                       'musicians', 'musos', 'instruments'},
        'equipment': {'equipment', 'equipment requirements', 'requirements', 'needs', 'tech', 'gear',
                      'technical requirements'},
    },
}


def _spec(kind: str) -> dict:
    if kind not in KINDS:
        raise ApiError('Unknown list - expected "schedule" or "run"', 404)
    return KINDS[kind]


# ---------------------------------------------------------------------------
# Reading dates, times and cell values
# ---------------------------------------------------------------------------

DATE_FORMATS = ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%d/%m/%y', '%d %b %Y', '%d %B %Y',
                '%d %b %y', '%a %d %b %Y', '%A %d %B %Y')
TIME_FORMATS = ('%H:%M', '%H:%M:%S', '%I:%M %p', '%I:%M:%S %p', '%I %p', '%H%M')


def _text(v) -> str:
    """A cell as clean text.  Undo the leading ' that CSV export adds to stop formulas running."""
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'Yes' if v else 'No'
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, timedelta):                       # Excel [h]:mm durations
        mins = int(v.total_seconds() // 60)
        return f'{mins // 60}:{mins % 60:02d}'
    if isinstance(v, time):
        return f'{v.hour}:{v.minute:02d}'
    if isinstance(v, (datetime, date)):
        return v.strftime('%Y-%m-%d')
    s = str(v).replace('\r\n', '\n').replace('\r', '\n').strip()
    if s[:1] == "'" and s[1:2] in ('=', '+', '-', '@'):
        s = s[1:]
    return s


def _parse_date_str(s: str) -> date:
    s = re.sub(r'\s+', ' ', s.strip().rstrip(','))
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f'Couldn\'t read "{s}" as a date (use day/month/year, e.g. 25/10/2026)')


def _parse_time_str(s: str) -> time:
    raw = s
    s = s.strip().upper()
    s = re.sub(r'\s*([AP])\.?\s*M\.?$', r' \1M', s)       # "9.30 a.m." -> "9.30 AM"
    s = re.sub(r'(?<=\d)\.(?=\d)', ':', s)                  # "9.30" -> "9:30"
    s = re.sub(r'\s+', ' ', s)
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    raise ValueError(f'Couldn\'t read "{raw}" as a time (use e.g. 09:30 or 9:30 AM)')


def _split_date_time(v):
    """Return (date|None, time|None) for whatever is in a Date or Time cell."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, None
    if isinstance(v, datetime):
        if v.year < 1910:                                  # Excel's "time only" epoch
            return None, v.time().replace(second=0, microsecond=0)
        if v.hour == 0 and v.minute == 0 and v.second == 0:
            return v.date(), None
        return v.date(), v.time().replace(second=0, microsecond=0)
    if isinstance(v, date):
        return v, None
    if isinstance(v, time):
        return None, v.replace(second=0, microsecond=0)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 0 <= v < 1:                                     # fraction of a day
            secs = round(v * 86400)
            return None, time(secs // 3600 % 24, secs // 60 % 60)
        if v >= 1:
            from openpyxl.utils.datetime import from_excel
            return _split_date_time(from_excel(v))
        raise ValueError(f'Couldn\'t read {v} as a date or time')
    s = str(v).strip()
    m = re.match(r'^(.+?)[ T]+(\d{1,2}[:.]\d{2}.*|\d{1,2}\s*[AaPp]\.?[Mm]\.?)$', s)
    if m:                                                  # "25/10/2026 09:30"
        return _parse_date_str(m.group(1)), _parse_time_str(m.group(2))
    try:
        return _parse_date_str(s), None
    except ValueError:
        pass
    return None, _parse_time_str(s.zfill(4) if re.fullmatch(r'\d{3,4}', s) else s)


def _when(date_cell, time_cell, event: Event) -> tuple[datetime, bool]:
    """Combine the Date and Time cells.  A missing date means the day the event starts.
    Returns (when, True if the day was guessed because the row had no date)."""
    def split(cell, label):
        try:
            return _split_date_time(cell)
        except ValueError as e:
            raise ValueError(f'{label}: {e}')

    d_from_date, t_from_date = split(date_cell, 'Date')
    d_from_time, t_from_time = split(time_cell, 'Time')
    when = t_from_time or t_from_date
    if when is None and isinstance(time_cell, datetime):   # a real Excel date-time at exactly midnight
        when = time(0, 0)
    if when is None:
        raise ValueError('Time is required')
    day = d_from_date or d_from_time
    if day is None:
        dt = datetime.combine(event.event_date.date(), when)
        # Overnight events: 00:30 on a 6pm-2am event belongs to the next morning.
        if dt < event.event_date and dt + timedelta(days=1) <= event_end(event):
            dt += timedelta(days=1)
        return dt, True
    return datetime.combine(day, when), False


# ---------------------------------------------------------------------------
# Reading the uploaded file into rows
# ---------------------------------------------------------------------------

def _read_csv(data: bytes) -> list[list]:
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = data.decode('cp1252', errors='replace')   # Excel on Windows "CSV (Comma delimited)"
    sample = text[:4096]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=',;\t').delimiter
    except csv.Error:
        delim = ','
    rows = []
    for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=delim)):
        if i >= MAX_SCAN_ROWS:
            break
        rows.append(row)
    return rows


def _read_xlsx(data: bytes, kind: str) -> list[list]:
    from openpyxl import load_workbook
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
                raise ApiError('That spreadsheet is too large to import')
    except zipfile.BadZipFile:
        raise ApiError('That doesn\'t look like a valid .xlsx file. Save it as .xlsx or .csv and try again.')
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ApiError('Couldn\'t open that spreadsheet. Save it as .xlsx or .csv and try again.')
    try:
        names = wb.sheetnames
        preferred = [n for n in names if _norm(n) in (_norm(KINDS[kind]['sheet']), 'schedule', 'run list', 'running order',
                                                       'run sheet', 'runsheet', 'run')]
        ordered = preferred + [n for n in names if n not in preferred and _norm(n) != 'instructions']
        for name in ordered or names:
            ws = wb[name]
            rows = []
            for i, row in enumerate(ws.iter_rows(min_row=1, min_col=1, values_only=True)):
                if i >= MAX_SCAN_ROWS:
                    break
                rows.append(list(row))
            if _find_header(kind, rows)[0] is not None:
                _fill_merged(rows, _merged_ranges(data, getattr(ws, '_worksheet_path', None)))
                return rows
        raise ApiError(_no_header_message(kind))
    finally:
        wb.close()


_MERGE_REF = re.compile(rb'<(?:\w+:)?mergeCell\s+ref="([A-Z]{1,3})(\d{1,7}):([A-Z]{1,3})(\d{1,7})"')


def _col_index(letters: bytes) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ch - 64)
    return n - 1


def _merged_ranges(data: bytes, sheet_path) -> list[tuple[int, int, int, int]]:
    """Merged ranges of one sheet as 0-based (first row, first col, last row, last col).
    read_only workbooks don't load them, so they are read from the sheet's XML (a simple,
    linear pattern over a file whose size is already capped)."""
    if not sheet_path:
        return []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read(sheet_path.lstrip('/'))
    except (KeyError, zipfile.BadZipFile):
        return []
    out = []
    for m in _MERGE_REF.finditer(xml):
        c1, r1, c2, r2 = _col_index(m.group(1)), int(m.group(2)) - 1, _col_index(m.group(3)), int(m.group(4)) - 1
        out.append((r1, c1, r2, c2))
    return out


def _fill_merged(rows: list[list], ranges) -> None:
    """A cell merged down several rows (a Day cell covering the matinee's items) belongs to every
    row it covers: copy its value into each covered cell.  Merges within a single row (a section
    heading spread across the table) are left as they are."""
    for r1, c1, r2, c2 in ranges:
        if r2 <= r1 or r1 >= len(rows):
            continue
        top = rows[r1][c1] if c1 < len(rows[r1]) else None
        for r in range(r1, min(r2, len(rows) - 1) + 1):
            row = rows[r]
            if c2 >= len(row):
                row.extend([None] * (c2 + 1 - len(row)))
            for c in range(c1, c2 + 1):
                row[c] = top


MAX_DOCX_XML = 10 * 1024 * 1024     # word/document.xml; a real schedule is a few hundred KB


_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def _docx_tables(xml: bytes) -> list[list[list[str]]]:
    """Every top-level table in word/document.xml as rows of cell text, read with an XML parser
    (linear time, no entity expansion: a DOCTYPE is refused before parsing).

    * a cell's paragraphs are joined with line breaks; w:tab is a space, w:br a line break
    * w:gridSpan (a cell spread across columns) pads the row so later cells stay in their column
    * w:vMerge (a cell merged down rows): the continuing cells take the text of the cell above"""
    import xml.etree.ElementTree as ET
    if b'<!DOCTYPE' in xml[:4096].upper() or b'<!ENTITY' in xml.upper():
        raise ApiError("That document couldn't be read. Save it again from Word as .docx and try again.")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise ApiError("That document couldn't be read. Save it again from Word as .docx and try again.")

    def para_text(p) -> str:
        out = []
        for node in p.iter():
            if node.tag == _W + 't':
                out.append(node.text or '')
            elif node.tag == _W + 'tab':
                out.append(' ')
            elif node.tag in (_W + 'br', _W + 'cr'):
                out.append('\n')
        return ''.join(out).strip()

    def cell_text(tc) -> str:
        return '\n'.join(t for t in (para_text(p) for p in tc.iter(_W + 'p')) if t)

    tables = []
    body = root.find(_W + 'body')
    for tbl in (body.iter(_W + 'tbl') if body is not None else []):
        rows, above = [], {}
        for tr in tbl.findall(_W + 'tr'):
            row, col = [], 0
            for tc in tr.findall(_W + 'tc'):
                pr = tc.find(_W + 'tcPr')
                span, vmerge = 1, None
                if pr is not None:
                    gs = pr.find(_W + 'gridSpan')
                    if gs is not None:
                        try:
                            span = max(1, min(int(gs.get(_W + 'val') or 1), 50))
                        except ValueError:
                            span = 1
                    vm = pr.find(_W + 'vMerge')
                    if vm is not None:
                        vmerge = vm.get(_W + 'val') or 'continue'
                text = above.get(col, '') if vmerge == 'continue' else cell_text(tc)
                row.append(text)
                above[col] = text
                row.extend([''] * (span - 1))
                col += span
            rows.append(row)
            if len(rows) >= MAX_SCAN_ROWS:
                break
        tables.append(rows)
    return tables


def _read_docx(data: bytes, kind: str) -> list[list]:
    """The first table in a Word document that has a header row we recognise, as rows of cells.
    Read straight from the XML: no macros, no network."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 60 * 1024 * 1024:
                raise ApiError('That document is too large to import')
            info = z.getinfo('word/document.xml')
            if info.file_size > MAX_DOCX_XML:
                raise ApiError('That document is too large to import. Copy the table into a new document '
                               '(or a spreadsheet) and try again.')
            xml = z.read(info)
    except (zipfile.BadZipFile, KeyError):
        raise ApiError("That doesn't look like a Word .docx file. Save it as .docx (or as a spreadsheet) and try again.")

    tables = _docx_tables(xml)
    for rows in tables:
        if _find_header(kind, rows)[0] is not None:
            return rows
    raise ApiError(_no_header_message(kind) if tables
                   else 'That document has no table in it. Put the list in a table (or a spreadsheet) and try again.')


def _norm(v) -> str:
    return re.sub(r'[\s_\-]+', ' ', str(v or '').strip().lower().rstrip('*').strip())


def _no_header_message(kind: str) -> str:
    need = ' and '.join(h for k, h, _ in KINDS[kind]['columns'] if k in KINDS[kind]['required'])
    return (f'Couldn\'t find a header row with {need} columns. '
            f'Download the template to see the layout.')


def _loose_header(kind: str, row: list, need_required: bool = True) -> dict | None:
    """Headings people write themselves: "Band Name, Piece and Artist", "Musicians/Crew",
    "Students, instruments and tech". Each cell goes to the first field one of whose names
    appears in it as a word or phrase. Only a row that reads like headings counts: no digits,
    short cells, and at least two of them recognised."""
    cells = [(ci, _norm(c)) for ci, c in enumerate(row) if _norm(c)]
    if len(cells) < 2 or any(re.search(r'\d', h) or len(h) > 60 for _, h in cells):
        return None
    cols = {}
    for ci, h in cells:
        words = set(re.findall(r'[a-z]+', h))
        for key, names in ALIASES[kind].items():
            if key not in cols and any((n in words) if ' ' not in n else (n in h) for n in names):
                cols[key] = ci
                break
    if not need_required:
        return cols
    if len(cols) < 2 or len(cols) * 2 < len(cells) or not all(r in cols for r in KINDS[kind]['required']):
        return None
    return cols


def _find_header(kind: str, rows: list[list]):
    """(index of header row, {field: column index}) or (None, None)."""
    idx, cols = _exact_header(kind, rows)
    if idx is not None:                       # "Time | Song | Musicians/Crew": add the loosely named ones
        loose = _loose_header(kind, rows[idx], need_required=False) or {}
        for key, ci in loose.items():
            if key not in cols and ci not in cols.values():
                cols[key] = ci
        return idx, cols
    for idx, row in enumerate(rows[:20]):
        if (cols := _loose_header(kind, row)):
            return idx, cols
    return None, None


def _exact_header(kind: str, rows: list[list]):
    for idx, row in enumerate(rows[:20]):
        cols = {}
        for ci, cell in enumerate(row):
            h = _norm(cell)
            if not h:
                continue
            for key, names in ALIASES[kind].items():
                if h in names and key not in cols:
                    cols[key] = ci
                    break
        if all(r in cols for r in KINDS[kind]['required']):
            return idx, cols
    return None, None


def _read_upload(kind: str):
    f = request.files.get('file')
    if not f or not f.filename:
        raise ApiError('Choose a file to import')
    name = f.filename.lower()
    data = f.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise ApiError('That file is too big to import (max 2 MB)')
    if name.endswith('.xls'):
        raise ApiError('Old .xls files aren\'t supported. In Excel choose Save As, then .xlsx or .csv.')
    if name.endswith(('.xlsx', '.xlsm')):
        return _read_xlsx(data, kind)
    if name.endswith('.docx'):
        return _read_docx(data, kind)
    if name.endswith(('.csv', '.txt', '.tsv')):
        rows = _read_csv(data)
        if _find_header(kind, rows)[0] is None:
            raise ApiError(_no_header_message(kind))
        return rows
    raise ApiError('Import a spreadsheet (.xlsx or .csv) or a Word document (.docx) with a table')


# ---------------------------------------------------------------------------
# Turning rows into validated records
# ---------------------------------------------------------------------------

def _cell(row, cols, key):
    i = cols.get(key)
    return row[i] if i is not None and i < len(row) else None


def _is_blank(row) -> bool:
    return all(_text(c) == '' for c in row)


def _is_example(title: str) -> bool:
    return title.lower().rstrip().endswith('(example)')


def _clock(t: time) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


_T = r'\d{1,2}(?:[:.]\d{2})?'
_AMPM = r'[ap]\.?\s*m\.?'


def _time_range(v):
    """A Time cell that may be a range or have words after it -> (start, end time or None, words).

    "10:30-10:40am" starts 10:30 am; "11:50-12.00pm" starts 11:50 am (not pm: that is after the
    end); "12:45pm onwards for warm-ups" starts 12:45 pm, and "Warm-ups" can be the title."""
    if not isinstance(v, str):
        return v, None, ''
    s = v.strip()
    m = re.match(rf'^({_T})\s*({_AMPM})?\s*(?:[-–—]|to)\s*({_T})\s*({_AMPM})?\s*(.*)$', s, re.I | re.S)
    if m:
        s1, m1, s2, m2, rest = m.groups()
        end = _parse_time_str(s2 + (f' {m2}' if m2 else ''))
        if m1:
            start = _parse_time_str(f'{s1} {m1}')
        elif m2:
            start = _parse_time_str(f'{s1} {m2}')
            if start > end:                                     # 11:50 "pm" would be after 12:00 pm
                other = 'AM' if 'p' in m2.lower() else 'PM'
                start = _parse_time_str(f'{s1} {other}')
        else:
            start = _parse_time_str(s1)
        return start, end, _tidy_words(rest)
    m = re.match(rf'^({_T}(?:\s*{_AMPM})?)\s+(?!{_AMPM}(?:\W|$))([^\d].*)$', s, re.I | re.S)
    if m:
        return m.group(1), None, _tidy_words(m.group(2))
    return v, None, ''


def _tidy_words(text: str) -> str:
    text = re.sub(r'^(?:onwards|on|from|until)\b\s*(?:for\b\s*)?', '', (text or '').strip(), flags=re.I).strip(' -–:')
    return text[:1].upper() + text[1:]


def _duration_text(v) -> str:
    """A length in minutes.  Two digits after the point are minutes.seconds, the way people type
    song lengths ("3.23" = 3 min 23 s).  One digit is a decimal ("1.5" = 1 min 30 s, "0.5" = 30 s)."""
    if isinstance(v, float) and not v.is_integer():
        v = f'{v:.2f}'.rstrip('0') if v < 1000 else str(v)
    s = _text(v)
    m = re.fullmatch(r'(\d{1,3})\.(\d{1,2})', s)
    if m and len(m.group(2)) == 2 and int(m.group(2)) < 60:
        return f'{m.group(1)}:{m.group(2)}'
    if m and len(m.group(2)) == 1:
        return f'{m.group(1)}:{int(m.group(2)) * 6:02d}'
    return s


def _act_lines(title: str) -> list[str]:
    """An act's cell, split into the act and its songs (see running_order.parse_table)."""
    from services.running_order import SONG_MARK, _clean_title, _lines
    lines = _lines(title)
    if len(lines) < 2:
        return [title]
    return [_clean_title(lines[0]) or lines[0]] + [t for t in (SONG_MARK.sub('', x) for x in lines[1:]) if t]


def _build(kind: str, rows: list[list], event: Event):
    """Return (records, problems, guessed).  records are payload dicts ready for the models;
    guessed lists schedule rows with no date that were put on the event's first day, when that
    may be wrong (the event runs over several days, or other rows have dates)."""
    h_idx, cols = _find_header(kind, rows)
    records, problems, no_date = [], [], []
    for offset, row in enumerate(rows[h_idx + 1:], start=h_idx + 2):    # 1-based sheet row number
        if _is_blank(row):
            continue
        title = _text(_cell(row, cols, 'title'))
        if _is_example(title):
            continue
        songs = []
        try:
            if kind == 'schedule':
                start, until, rest = _time_range(_cell(row, cols, 'time'))
                title = title or rest
                if not title:
                    raise ApiError('Title is required')
                when, defaulted = _when(_cell(row, cols, 'date'), start, event)
                if defaulted:
                    no_date.append({'row': offset, 'title': title[:100], 'when': when.isoformat(timespec='minutes')})
                desc = _text(_cell(row, cols, 'description'))
                if until is not None:
                    desc = f'Until {_clock(until)}' + (f'\n{desc}' if desc else '')
                payload = _schedule_payload({
                    'title': title,
                    'scheduled_time': when.isoformat(timespec='minutes'),
                    'description': desc,
                })
            else:
                lines = _act_lines(title)
                if len(lines) > 1:                       # "Killer Queens" then its song(s) in one cell
                    title, songs = lines[0], lines[1:]
                payload = _run_payload({
                    'title': title,
                    'description': _text(_cell(row, cols, 'description')),
                    'duration': _duration_text(_cell(row, cols, 'duration')),
                    'kind': _text(_cell(row, cols, 'kind')),
                    'notes': _text(_cell(row, cols, 'notes')),
                    'performers': _text(_cell(row, cols, 'performers')),
                    'equipment': _text(_cell(row, cols, 'equipment')),
                })
                if payload['kind'].strip().lower() in SONG_TYPES:
                    payload['kind'], payload['_song'] = '', True
                    songs = []
        except ApiError as e:
            problems.append({'row': offset, 'message': e.message})
            continue
        except ValueError as e:
            problems.append({'row': offset, 'message': str(e)})
            continue
        records.append(payload)
        records += [{**_run_payload({'title': t}), '_song': True} for t in songs]
        if len(records) > MAX_IMPORT_ROWS:
            raise ApiError(f'Too many rows - the limit is {MAX_IMPORT_ROWS} per import')
    dated = kind == 'schedule' and len(no_date) < sum(1 for r in records)
    multi_day = event_end(event).date() > event.event_date.date()
    guessed = no_date if (no_date and (dated or multi_day)) else []
    return records, problems, guessed


@event_io_bp.route('/events/<int:event_id>/io/import/<kind>', methods=['POST'])
@login_required
@crew_required
@manager_required
def import_rows(event_id, kind):
    event = Event.query.get_or_404(event_id)
    _spec(kind)
    mode = request.form.get('mode', 'append')
    if mode not in ('append', 'replace'):
        raise ApiError('Mode must be "append" or "replace"')

    skip_bad = request.form.get('skip_bad') in ('1', 'true')
    rows = _read_upload(kind)
    records, problems, guessed = _build(kind, rows, event)
    if problems and not (skip_bad and records):
        shown = problems[:MAX_PROBLEMS_SHOWN]
        n = len(problems)
        raise ApiError(f'Nothing was imported - {n} {"row has a problem" if n == 1 else "rows have problems"}. '
                       f'Fix {"it" if n == 1 else "them"} in the file, or import the other rows without '
                       f'{"it" if n == 1 else "them"}.',
                       422, problems=shown, more=max(0, n - len(shown)), can_skip=bool(records),
                       good_rows=len(records))
    if not records:
        raise ApiError('No rows to import. Add your items under the header row '
                       '(rows marked "(example)" are ignored).')

    replaced = 0
    if kind == 'schedule':
        if mode == 'replace':
            replaced = EventSchedule.query.filter_by(event_id=event_id).delete(synchronize_session=False)
        for rec in records:
            db.session.add(EventSchedule(event_id=event_id, **rec))
    else:
        start = 0
        if mode == 'replace':
            replaced = CrewRunItem.query.filter_by(event_id=event_id).delete(synchronize_session=False)
        else:
            start = db.session.query(db.func.max(CrewRunItem.order_number)).filter_by(
                event_id=event_id).filter(CrewRunItem.parent_id.is_(None)).scalar() or 0
        act, n, sn = None, start, 0
        for rec in records:
            if rec.pop('_song', False) and act is not None:      # a song: into the set of the act above
                sn += 1
                db.session.add(CrewRunItem(event_id=event_id, parent_id=act.id, order_number=sn, **rec))
                continue
            n, sn = n + 1, 0
            act = CrewRunItem(event_id=event_id, order_number=n, **rec)
            db.session.add(act)
            db.session.flush()
    db.session.commit()
    return jsonify({'success': True, 'imported': len(records), 'replaced': replaced,
                    'skipped_rows': problems[:MAX_PROBLEMS_SHOWN] if skip_bad else [],
                    'no_date': guessed[:MAX_PROBLEMS_SHOWN]})


# ---------------------------------------------------------------------------
# Template + export
# ---------------------------------------------------------------------------

XLSX_MIME = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _slug(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9]+', '-', text or '').strip('-')[:40] or 'event'


def _csv_safe(v) -> str:
    """Stop spreadsheet apps running a cell as a formula (CSV injection). Import undoes this."""
    s = '' if v is None else str(v)
    return "'" + s if s[:1] in ('=', '+', '-', '@') else s


def _example_rows(kind: str, event: Event) -> list[list]:
    d = event.event_date.date()
    if kind == 'schedule':
        return [
            [d, time(8, 0), 'Bump in (example)', 'Crew call. Unload truck and set stage.'],
            [d, time(17, 30), 'Doors open (example)', '- House lights to preset\n- Walk-in music on'],
            [None, time(18, 0), 'Show start (example)', 'Leave Date blank to use the event\'s day.'],
        ]
    return [
        ['The Openers (example)', '30 min', 'Band', 'Support act', 'Own drum kit', 'Sam, Alex, Jo',
         '2 vocal mics\nBass amp'],
        ['First Song (example)', '4:00', 'Song', '', ''],
        ['Second Song (example)', '3:30', 'Song', '', 'Acoustic guitar'],
        ['Changeover (example)', '15 min', 'Changeover', '', ''],
        ['Headliner (example)', '60 min', 'Band', '', ''],
    ]


def _xlsx(kind: str, event: Event, rows: list[list], *, template: bool) -> io.BytesIO:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    spec = KINDS[kind]
    wb = Workbook()
    ws = wb.active
    ws.title = spec['sheet']
    head_fill = PatternFill('solid', fgColor='1F2937')
    for ci, (key, label, width) in enumerate(spec['columns'], start=1):
        c = ws.cell(row=1, column=ci, value=label)
        c.font = Font(bold=True, color='FFFFFF')
        c.fill = head_fill
        c.alignment = Alignment(vertical='center')
        ws.column_dimensions[c.column_letter].width = width
    ws.freeze_panes = 'A2'

    keys = [k for k, _, _ in spec['columns']]
    for r, row in enumerate(rows, start=2):
        for ci, v in enumerate(row, start=1):
            if ci > len(keys):
                break
            c = ws.cell(row=r, column=ci)
            if isinstance(v, str):
                c.value = v
                c.data_type = 's'                     # never let Excel treat text as a formula
            else:
                c.value = v
            key = keys[ci - 1]
            if key == 'date':
                c.number_format = 'dd/mm/yyyy'
            elif key == 'time':
                c.number_format = 'hh:mm'
            elif key in ('duration', 'kind'):
                c.number_format = '@'
            if key in ('description', 'notes', 'performers', 'equipment'):
                c.alignment = Alignment(wrap_text=True, vertical='top')
            else:
                c.alignment = Alignment(vertical='top')
            if template:
                c.font = Font(italic=True, color='808080')

    # Text-format the empty rows below so typed "5 min" / "9:30" aren't mangled
    last = max(len(rows) + 1, 1)
    for r in range(last + 1, last + 201):
        for ci, key in enumerate(keys, start=1):
            if key in ('duration', 'kind', 'title'):
                ws.cell(row=r, column=ci).number_format = '@'
            elif key == 'date':
                ws.cell(row=r, column=ci).number_format = 'dd/mm/yyyy'
            elif key == 'time':
                ws.cell(row=r, column=ci).number_format = 'hh:mm'
    if kind == 'run':
        dv = DataValidation(type='list', formula1='"' + ','.join(TYPES) + '"', allow_blank=True,
                            showErrorMessage=False)
        ws.add_data_validation(dv)
        dv.add(f'C2:C{last + 200}')

    if template:
        ins = wb.create_sheet('Instructions')
        ins.column_dimensions['A'].width = 110
        if kind == 'schedule':
            lines = [
                f'{spec["label"]} import - {event.title}',
                '',
                'Fill in the "Schedule" sheet, save, then use Import on the event page.',
                '',
                'Time (required): 09:30, 9:30 AM or a real Excel time.',
                'Date (optional): day/month/year, e.g. 25/10/2026. Leave blank to use the day the event starts.',
                '   For an overnight event, a time after midnight with no date lands on the next morning.',
                'Title (required): up to 100 characters.',
                'Description (optional): Markdown works, e.g. "- item" for a bullet list.',
            ]
        else:
            lines = [
                f'{spec["label"]} import - {event.title}',
                '',
                'Fill in the "Running order" sheet, save, then use Import on the event page.',
                '',
                'The running order is the order of the rows: each act (a band, a changeover, the interval)',
                'followed by its songs. A row whose Type is "Song" goes in the set of the act above it.',
                'Title (required): up to 200 characters.',
                'Length (optional): e.g. "30 min", "1h 15" or "3:45" (minutes:seconds, for a song).',
                'Type (optional): pick from the list or type your own, e.g. Band, Changeover, Interval, Song.',
                'Description (optional): Markdown works.  Notes (optional): plain text.',
            ]
        lines += ['',
                  'Rows whose title ends with "(example)" are ignored, so you can leave the examples in or delete them.',
                  'Column headings must stay in row 1.  Import accepts .xlsx, .csv and a table in a Word .docx.']
        for i, line in enumerate(lines, start=1):
            c = ins.cell(row=i, column=1, value=line)
            c.alignment = Alignment(wrap_text=True)
            if i == 1:
                c.font = Font(bold=True, size=13)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _csv_bytes(kind: str, rows: list[list]) -> io.BytesIO:
    spec = KINDS[kind]
    out = io.StringIO(newline='')
    w = csv.writer(out)
    w.writerow([label for _, label, _ in spec['columns']])
    for row in rows:
        cells = []
        for v in row:
            if isinstance(v, datetime):
                v = v.strftime('%Y-%m-%d %H:%M')
            elif isinstance(v, date):
                v = v.strftime('%Y-%m-%d')
            elif isinstance(v, time):
                v = v.strftime('%H:%M')
            cells.append(_csv_safe(v))
        w.writerow(cells)
    # utf-8 with a BOM so Excel shows accents and emoji correctly
    return io.BytesIO(out.getvalue().encode('utf-8-sig'))


def _current_rows(kind: str, event_id: int) -> list[list]:
    if kind == 'schedule':
        items = EventSchedule.query.filter_by(event_id=event_id).order_by(
            EventSchedule.scheduled_time, EventSchedule.id).all()
        return [[s.scheduled_time.date(), s.scheduled_time.time().replace(second=0, microsecond=0),
                 s.title, s.description or ''] for s in items]
    from services.running_order import sequence
    return [[r.title, r.duration or '', 'Song' if r.parent_id else (r.kind or ''), r.description or '', r.notes or '',
             r.performers or '', r.equipment or '']
            for r in sequence(event_id)]


def _send(buf: io.BytesIO, fmt: str, filename: str):
    return send_file(buf, mimetype=XLSX_MIME if fmt == 'xlsx' else 'text/csv', as_attachment=True,
                     download_name=filename, max_age=0)


def _check_fmt(fmt: str):
    if fmt not in ('xlsx', 'csv'):
        raise ApiError('Format must be xlsx or csv', 404)


@event_io_bp.route('/events/<int:event_id>/io/template/<kind>.<fmt>')
@login_required
@crew_required
def download_template(event_id, kind, fmt):
    event = Event.query.get_or_404(event_id)
    spec = _spec(kind)
    _check_fmt(fmt)
    rows = _example_rows(kind, event)
    buf = _xlsx(kind, event, rows, template=True) if fmt == 'xlsx' else _csv_bytes(kind, rows)
    return _send(buf, fmt, f'{spec["slug"]}-template.{fmt}')


@event_io_bp.route('/events/<int:event_id>/io/export/<kind>.<fmt>')
@login_required
@crew_required
def export_rows(event_id, kind, fmt):
    event = Event.query.get_or_404(event_id)
    spec = _spec(kind)
    _check_fmt(fmt)
    rows = _current_rows(kind, event_id)
    buf = _xlsx(kind, event, rows, template=False) if fmt == 'xlsx' else _csv_bytes(kind, rows)
    return _send(buf, fmt, f'{_slug(event.title)}-{spec["slug"]}.{fmt}')


# ---------------------------------------------------------------------------
# PDF / photo attachments
# ---------------------------------------------------------------------------

def _clean_name(name: str) -> str:
    name = os.path.basename((name or '').replace('\\', '/'))
    name = re.sub(r'[\x00-\x1f\x7f]', '', name).strip()
    return name[:200] or 'file'


def serialize_attachment(a: EventAttachment) -> dict:
    file_url = url_for('event_io.attachment_file', aid=a.id)
    return {
        'id': a.id, 'target': a.target, 'kind': a.kind, 'name': a.original_name or 'file',
        'size': a.size_bytes or 0, 'url': file_url, 'download': file_url + '?download=1',
        'thumb': url_for('event_io.attachment_thumb', aid=a.id) if a.thumb_name else None,
    }


def attachments_for_event(event_id: int) -> dict:
    """{'schedule': [...], 'run': [...]} for the event page."""
    out = {'schedule': [], 'run': []}
    for a in EventAttachment.query.filter_by(event_id=event_id).order_by(EventAttachment.id).all():
        out.setdefault(a.target, []).append(serialize_attachment(a))
    return out


def _process_image(data: bytes):
    """Validate, orient, shrink.  Returns (main_bytes, thumb_bytes, ext, mimetype)."""
    try:
        img = Image.open(io.BytesIO(data))
        fmt = img.format
        if fmt not in ('JPEG', 'PNG', 'WEBP'):
            raise ApiError('Only PDF, JPG, PNG or WebP files can be uploaded')
        if img.width * img.height > MAX_PIXELS:
            raise ApiError('That image is too large')
        img.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError):
        raise ApiError('Only PDF, JPG, PNG or WebP files can be uploaded')

    img = ImageOps.exif_transpose(img)                       # phone photos: honour rotation
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)

    def flatten(im):                                         # JPEG has no transparency
        if im.mode in ('RGBA', 'LA', 'P'):
            im = im.convert('RGBA')
            bg = Image.new('RGB', im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            return bg
        return im.convert('RGB')

    main = io.BytesIO()
    if fmt == 'PNG':                                         # keep screenshots / run sheets crisp
        out = img if img.mode in ('RGB', 'RGBA', 'L') else img.convert('RGBA')
        out.save(main, 'PNG', optimize=True)
        ext, mime = 'png', 'image/png'
    else:
        flatten(img).save(main, 'JPEG', quality=88, optimize=True, progressive=True)
        ext, mime = 'jpg', 'image/jpeg'

    thumb = io.BytesIO()
    t = flatten(img)
    t.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.LANCZOS)
    t.save(thumb, 'JPEG', quality=80, optimize=True)
    return main.getvalue(), thumb.getvalue(), ext, mime


def _store_one(event: Event, target: str, f) -> EventAttachment:
    data = f.read(MAX_FILE_BYTES + 1)
    if not data:
        raise ApiError('That file is empty')
    if len(data) > MAX_FILE_BYTES:
        raise ApiError(f'Too large (max {MAX_FILE_BYTES // (1024 * 1024)} MB per file)')

    folder = event_files_dir()
    os.makedirs(folder, exist_ok=True)
    base = uuid.uuid4().hex
    written = []
    try:
        if b'%PDF-' in data[:1024]:
            kind, ext, mime, thumb_name, body = 'pdf', 'pdf', 'application/pdf', None, data
        else:
            body, thumb_bytes, ext, mime = _process_image(data)
            kind, thumb_name = 'image', f'{base}_t.jpg'
            with open(os.path.join(folder, thumb_name), 'wb') as fh:
                fh.write(thumb_bytes)
            written.append(thumb_name)
        stored = f'{base}.{ext}'
        with open(os.path.join(folder, stored), 'wb') as fh:
            fh.write(body)
        written.append(stored)
        att = EventAttachment(
            event_id=event.id, target=target, kind=kind, stored_name=stored, thumb_name=thumb_name,
            original_name=_clean_name(f.filename), mimetype=mime, size_bytes=len(body),
            uploaded_by=current_user.username)
        db.session.add(att)
        db.session.flush()
        return att
    except Exception:
        for name in written:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
        raise


@event_io_bp.route('/events/<int:event_id>/attachments', methods=['POST'])
@login_required
@crew_required
@manager_required
def upload_attachments(event_id):
    event = Event.query.get_or_404(event_id)
    target = request.form.get('target', '')
    if target not in KINDS:
        raise ApiError('Choose whether the file is for the schedule or the running order')
    files = [f for f in request.files.getlist('files') + request.files.getlist('file') if f and f.filename]
    if not files:
        raise ApiError('Choose a PDF or photo to upload')

    existing = EventAttachment.query.filter_by(event_id=event_id, target=target).count()
    added, errors = [], []
    for f in files:
        if existing + len(added) >= MAX_ATTACHMENTS_PER_TARGET:
            errors.append({'name': _clean_name(f.filename),
                           'error': f'Limit of {MAX_ATTACHMENTS_PER_TARGET} files reached'})
            continue
        try:
            added.append(_store_one(event, target, f))
        except ApiError as e:
            errors.append({'name': _clean_name(f.filename), 'error': e.message})
    db.session.commit()

    payload = {'success': bool(added), 'added': [serialize_attachment(a) for a in added], 'errors': errors}
    if not added:
        payload['error'] = errors[0]['error'] if len(errors) == 1 else 'None of the files could be uploaded'
        return jsonify(payload), 400
    return jsonify(payload)


def _attachment_or_404(aid: int) -> EventAttachment:
    return EventAttachment.query.get_or_404(aid)


def _serve(name: str, mimetype: str, download_name=None, as_attachment=False):
    resp = send_from_directory(event_files_dir(), name, mimetype=mimetype,
                               as_attachment=as_attachment, download_name=download_name, max_age=3600)
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, max-age=3600'
    return resp


@event_io_bp.route('/events/attachments/<int:aid>/file')
@login_required
@crew_required
def attachment_file(aid):
    a = _attachment_or_404(aid)
    return _serve(a.stored_name, a.mimetype or 'application/octet-stream',
                  download_name=a.original_name, as_attachment=request.args.get('download') == '1')


@event_io_bp.route('/events/attachments/<int:aid>/thumb')
@login_required
@crew_required
def attachment_thumb(aid):
    a = _attachment_or_404(aid)
    if not a.thumb_name:
        raise ApiError('No thumbnail', 404)
    return _serve(a.thumb_name, 'image/jpeg')


@event_io_bp.route('/events/attachments/<int:aid>', methods=['DELETE'])
@login_required
@crew_required
@manager_required
def delete_attachment(aid):
    db.session.delete(_attachment_or_404(aid))
    db.session.commit()                      # the files are removed once this commits
    return jsonify({'success': True})
