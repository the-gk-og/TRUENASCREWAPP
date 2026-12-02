"""QR label sheets: sheet geometry, what gets labelled, the PDF routes, and that a
printed label's QR is something the scan pages resolve.
Run: pytest tests/test_labels.py"""
import os, re, shutil, subprocess, sys, tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extensions import db                                                  # noqa: E402
from models import Equipment, EquipmentUnit                                # noqa: E402
from services import label_service as ls                                   # noqa: E402
from tests.test_events import app, admin, alice, client_for                # noqa: E402,F401  (fixtures)
from tests.test_quarantine_and_bulk import mk_event, tag, scan             # noqa: E402


@pytest.fixture()
def gear(app, admin):
    """3 mics (MIC-01..03, Sound), 10 cables counted in bulk (XLR, Sound), a road case RC-01 holding MIC-01."""
    for body in ({'name': 'Shure SM58', 'barcode': 'MIC', 'quantity_owned': 3, 'tracking': 'individual',
                  'category': 'Sound'},
                 {'name': 'XLR cable 10m', 'barcode': 'XLR', 'quantity_owned': 10, 'tracking': 'bulk',
                  'category': 'Sound'},
                 {'name': 'Road case', 'barcode': 'RC', 'quantity_owned': 1, 'tracking': 'individual',
                  'is_case': True, 'category': 'Cases'}):
        r = admin.post('/equipment/add', json=body)
        assert r.status_code == 200, r.get_json()
    case = tag('RC-01')
    assert admin.post(f'/equipment/case/{case.id}/items', json={'code': 'MIC-01'}).status_code == 200
    return case.id


def pdf(c, **form):
    return c.post('/equipment/labels/pdf', data=form)


def preview(c, **body):
    r = c.post('/equipment/labels/preview', json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


# ── Sheet geometry ───────────────────────────────────────────────────────────

@pytest.mark.parametrize('key', list(ls.SHEETS))
def test_every_sheet_fits_its_page_symmetrically(key):
    s = ls.SHEETS[key]
    pw, ph = s.page
    right = pw - (s.left + (s.cols - 1) * s.h_pitch + s.label_w)
    bottom = ph - (s.top + (s.rows - 1) * s.v_pitch + s.label_h)
    assert right >= -0.01 and bottom >= -0.01, 'labels run off the page'
    assert abs(right - s.left) < 0.2 and abs(bottom - s.top) < 0.2, 'margins should match the maker\'s template'
    assert s.h_pitch >= s.label_w and s.v_pitch >= s.label_h, 'labels overlap'


def test_avery_templates_match_the_published_sizes():
    a = ls.SHEETS['l7160']
    assert (a.cols * a.rows, a.label_w, a.label_h, a.left, a.top, a.h_pitch) == (21, 63.5, 38.1, 7.25, 15.15, 66.0)
    b = ls.SHEETS['l7651']
    assert (b.cols * b.rows, b.label_w, b.label_h, b.top, b.h_pitch) == (65, 38.1, 21.2, 10.7, 40.6)
    assert ls.SHEETS['l7169'].per_page == 4


def test_origin_counts_across_then_down_from_the_top_left():
    s = ls.SHEETS['l7160']
    assert s.origin(0) == pytest.approx((7.25, 297 - 15.15 - 38.1))
    assert s.origin(1)[0] == pytest.approx(7.25 + 66.0)
    assert s.origin(3) == pytest.approx((7.25, 297 - 15.15 - 2 * 38.1))
    assert s.origin(20)[1] == pytest.approx(15.15)                    # last row sits on the bottom margin


def test_positions_skip_used_labels_and_spill_onto_new_pages():
    s = ls.SHEETS['l7169']                                            # 4 per page
    assert ls.positions(s, 3, skip=2) == [(0, 2), (0, 3), (1, 0)]
    assert ls.positions(s, 1, skip=99) == [(0, 3)]                    # can't skip a whole sheet


def test_long_names_are_shortened_to_fit():
    from reportlab.pdfgen import canvas
    import io
    c = canvas.Canvas(io.BytesIO())
    size, text = ls._fit(c, 'A very very long equipment name that cannot fit ' * 3, 'Helvetica', 8, 5, 100)
    assert size == 5 and text.endswith('…') and c.stringWidth(text, 'Helvetica', size) <= 100


# ── What gets labelled ───────────────────────────────────────────────────────

def test_preview_picked_items_and_group_labels(app, admin, gear):
    mic2 = tag('MIC-02').id
    xlr = Equipment.query.filter_by(barcode='XLR').first().id
    p = preview(admin, source='picked', unit_ids=[mic2], type_ids=[xlr], sheet='l7160')
    assert [l['code'] for l in p['labels']] == ['XLR', 'MIC-02'] and p['pages'] == 1


def test_preview_whole_category_labels_each_item_and_bulk_lots_once(app, admin, gear):
    p = preview(admin, source='category', category='Sound')
    assert sorted(l['code'] for l in p['labels']) == ['MIC-01', 'MIC-02', 'MIC-03', 'XLR']


def test_preview_case_is_the_case_then_its_contents(app, admin, gear):
    p = preview(admin, source='case', case_id=gear)
    assert [(l['code'], l['kind']) for l in p['labels']] == [('RC-01', 'case'), ('MIC-01', 'unit')]


def test_unlabelled_shrinks_once_printed_and_skips_retired(app, admin, gear):
    u = tag('MIC-03'); u.status = 'retired'; db.session.commit()
    first = preview(admin, source='unlabelled')
    assert sorted(l['code'] for l in first['labels']) == ['MIC-01', 'MIC-02', 'RC-01', 'XLR']
    r = pdf(admin, source='picked', unit_ids='%d,%d' % (tag('MIC-01').id, tag('RC-01').id))
    assert r.status_code == 200
    assert sorted(l['code'] for l in preview(admin, source='unlabelled')['labels']) == ['MIC-02', 'XLR']
    assert tag('MIC-01').label_printed_at is not None


def test_not_marking_or_a_plain_paper_test_leaves_items_unlabelled(app, admin, gear):
    mic = str(tag('MIC-02').id)
    pdf(admin, source='picked', unit_ids=mic, mark_printed=['0'])
    pdf(admin, source='picked', unit_ids=mic, mark_printed=['0', '1'], outline='1')
    assert tag('MIC-02').label_printed_at is None
    pdf(admin, source='picked', unit_ids=mic, mark_printed=['0', '1'])  # hidden "0" then the ticked box
    assert tag('MIC-02').label_printed_at is not None


# ── Routes ───────────────────────────────────────────────────────────────────

def test_pdf_is_a_print_ready_a4_pdf(app, admin, gear):
    r = pdf(admin, source='category', category='Sound', sheet='l7651', show_category='1',
            show_property='1', property_text='Property of Test School')
    assert r.status_code == 200 and r.mimetype == 'application/pdf'
    assert r.data.startswith(b'%PDF') and 'inline' in r.headers['Content-Disposition']
    assert b'/MediaBox [ 0 0 595.2756 841.8898 ]' in r.data            # A4 in points


def test_roll_printer_puts_one_label_per_page(app, admin, gear):
    r = pdf(admin, source='category', category='Sound', sheet='roll62')
    assert len(re.findall(rb'/Type /Page(?!s)', r.data)) == 4
    assert b'/MediaBox [ 0 0 175.748 82.20472 ]' in r.data            # 62 x 29 mm


def test_empty_choice_is_refused(app, admin, gear):
    r = pdf(admin, source='picked')
    assert r.status_code == 400 and 'Tick' in r.get_json()['error']
    assert pdf(admin, source='bogus').status_code == 400


def test_test_page_and_picker_page(app, admin, gear):
    r = admin.get('/equipment/labels/test.pdf?sheet=l7169&offset_x=1')
    assert r.status_code == 200 and r.data.startswith(b'%PDF')
    page = admin.get(f'/equipment/labels?case={gear}').get_data(as_text=True)
    assert 'Avery L7160' in page and 'RC-01' in page and 'MIC-02' in page


def test_crew_cannot_print_labels(app, alice, gear):
    assert alice.post('/equipment/labels/pdf', data={'source': 'unlabelled'}).status_code == 403
    assert alice.post('/equipment/labels/preview', json={'source': 'unlabelled'}).status_code == 403
    assert alice.get('/equipment/labels').status_code == 302


# ── The QR is something the scanners understand ─────────────────────────────

@pytest.mark.parametrize('content', ['link', 'code'])
def test_every_label_qr_resolves_at_the_scan_pages(app, admin, gear, content):
    from routes.labels import collect_labels, type_label
    from routes.unit_tracking import resolve_code
    labels, _ = collect_labels({'source': 'category', 'category': 'Sound'})
    labels += collect_labels({'source': 'case', 'case_id': gear})[0]
    labels.append(type_label(Equipment.query.filter_by(barcode='MIC').first()))
    opts = ls.Options(qr_content=content, base_url='https://crew.example.org')
    with app.test_request_context(base_url='https://crew.example.org'):
        for label in labels:
            kind, hit = resolve_code(ls.qr_data(label, opts))
            if label.kind == 'type':
                assert kind == 'type' and hit.barcode == label.code
            else:
                assert kind == 'unit' and hit.asset_tag == label.code
    # Another ShowWise site's sticker (a borrowed item) never moves our item with the same id
    with app.test_request_context(base_url='https://crew.example.org'):
        kind, err = resolve_code(f'https://another-venue.example.net{labels[0].link}')
        assert kind is None and 'another site' in err
    # Labels printed from an internal address still scan on the public one
    from routes.unit_tracking import remember_label_host
    with app.test_request_context(base_url='http://192.168.1.20:5000'):
        remember_label_host('http://192.168.1.20:5000')
        db.session.commit()
    with app.test_request_context(base_url='https://crew.example.org'):
        assert resolve_code(f'http://192.168.1.20:5000{labels[0].link}')[0] in ('unit', 'type')


def test_scanning_a_printed_case_label_checks_the_case_out(app, admin, gear):
    from routes.labels import unit_label
    data = ls.qr_data(unit_label(db.session.get(EquipmentUnit, gear)), ls.Options(base_url='http://localhost'))
    r = scan(admin, mk_event('Panto'), data)
    assert r.status_code == 200, r.get_json()
    assert tag('RC-01').open_checkout is not None and tag('MIC-01').open_checkout is not None


@pytest.mark.skipif(not (shutil.which('pdftoppm') and shutil.which('zbarimg')),
                    reason='needs poppler (pdftoppm) and zbar (zbarimg) to read a printed sheet')
@pytest.mark.parametrize('sheet', ['l7160', 'l7651', 'cable', 'l7169'])
def test_printed_sheet_qrs_decode(app, admin, gear, sheet):
    """Rasterise the PDF at 300 dpi like a printer would and read every QR back."""
    from routes.labels import collect_labels
    labels, _ = collect_labels({'source': 'category', 'category': 'Sound'})
    opts = ls.Options(qr_content='code' if sheet in ('l7651', 'cable') else 'link',
                      base_url='http://localhost:5077', property_text='Property of Test School')
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, 'l.pdf'), 'wb') as f:
            f.write(ls.render_pdf(labels, sheet, opts))
        subprocess.run(['pdftoppm', '-r', '300', '-png', '-singlefile', os.path.join(d, 'l.pdf'),
                        os.path.join(d, 'p')], check=True)
        out = subprocess.run(['zbarimg', '--quiet', '--raw', '-Sdisable', '-Sqrcode.enable',
                              os.path.join(d, 'p.png')], capture_output=True, text=True).stdout
    found = sorted(out.split())
    want = sorted(ls.qr_data(l, opts) for l in labels)
    if ls.SHEETS[sheet].style == 'flag':
        want = sorted(want * 2)                                       # both ends of a cable flag
    assert found == want


@pytest.mark.skipif(not shutil.which('pdftoppm'), reason='needs poppler (pdftoppm)')
@pytest.mark.parametrize('sheet,nudge', [('l7160', 0), ('l7651', 0), ('l7169', 0), ('l7160', 2)])
def test_printed_ink_stays_inside_each_label(app, admin, gear, sheet, nudge):
    """Every inked pixel lands inside a label on the sheet (with the nudge applied),
    so nothing prints across the gaps or margins."""
    from PIL import Image
    from routes.labels import collect_labels
    s = ls.SHEETS[sheet]
    labels = collect_labels({'source': 'category', 'category': 'Sound'})[0] * 6
    opts = ls.Options(show_category=True, property_text='Property of Test School', base_url='http://x',
                      offset_x=nudge, offset_y=nudge)
    dpi = 100
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, 'l.pdf'), 'wb') as f:
            f.write(ls.render_pdf(labels, sheet, opts))
        subprocess.run(['pdftoppm', '-r', str(dpi), '-gray', '-singlefile', '-png', os.path.join(d, 'l.pdf'),
                        os.path.join(d, 'p')], check=True)
        img = Image.open(os.path.join(d, 'p.png')).convert('L')
    px = img.load()
    k = dpi / 25.4
    boxes = []
    for i in range(s.per_page):
        x, y = s.origin(i)
        top = s.page[1] - y - s.label_h
        boxes.append(((x + nudge) * k - 1, (top + nudge) * k - 1,
                      (x + nudge + s.label_w) * k + 1, (top + nudge + s.label_h) * k + 1))
    used = set()
    for yy in range(img.height):
        for xx in range(img.width):
            if px[xx, yy] < 200:
                hit = next((i for i, b in enumerate(boxes) if b[0] <= xx <= b[2] and b[1] <= yy <= b[3]), None)
                assert hit is not None, f'ink outside every label at {xx / k:.1f}, {yy / k:.1f} mm'
                used.add(hit)
    assert len(used) == min(len(labels), s.per_page)
