"""Static files are linked with a fingerprint of their contents, so a deploy never leaves
browsers (or the offline service worker) running last version's CSS or JavaScript."""
import os, re, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import url_for                                                   # noqa: E402
from tests.test_events import app, client_for, mk                          # noqa: E402,F401  (fixtures)


def test_static_urls_carry_a_content_fingerprint(app):
    with app.test_request_context():
        a = url_for('static', filename='js/running-order.js')
        b = url_for('static', filename='js/event-io.js')
        missing = url_for('static', filename='js/no-such-file.js')
    assert re.fullmatch(r'/static/js/running-order\.js\?v=[0-9a-f]{10}', a)
    assert a.split('v=')[1] != b.split('v=')[1]
    assert missing == '/static/js/no-such-file.js'          # nothing to fingerprint: plain URL


def test_fingerprint_follows_the_file_in_debug(app, tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'static_folder', str(tmp_path))
    monkeypatch.setattr(app, 'debug', True)
    f = tmp_path / 'x.js'
    f.write_text('one')
    with app.test_request_context():
        first = url_for('static', filename='x.js')
        f.write_text('two')
        os.utime(f, (1, 1))                                  # a different mtime, as an edit would give
        second = url_for('static', filename='x.js')
    assert first != second


def test_event_page_scripts_are_fingerprinted(app):
    c = client_for(app, 'boss')
    html = c.get(f'/events/{mk(c)}').get_data(as_text=True)
    srcs = re.findall(r'src="(/static/js/[^"]+)"', html)
    assert srcs and all('?v=' in s for s in srcs)


def test_fingerprinted_static_is_cached_for_a_year(app):
    c = app.test_client()
    with app.test_request_context():
        url = url_for('static', filename='js/sw-ui.js')
    r = c.get(url)
    assert r.status_code == 200 and 'immutable' in r.headers['Cache-Control']
    # An old or made-up fingerprint isn't promised to stay the same
    assert 'immutable' not in (c.get('/static/js/sw-ui.js?v=0000000000').headers.get('Cache-Control') or '')
    assert 'immutable' not in (c.get('/static/js/sw-ui.js').headers.get('Cache-Control') or '')
