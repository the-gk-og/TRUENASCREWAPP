"""
services/security/rate_limiter.py
=================================
Per-user rate limits on the expensive endpoints: PDF, spreadsheet and CSV exports, search and
imports. A crew member can call these as often as they like, and each one builds a document or
scans tables, so a loop (or a stuck browser tab) could tie up the workers.

Limits are looked up by endpoint name in LIMITS, so route modules don't need a decorator and
a new export only needs a line here. The key is the signed-in user's id (or, for an anonymous
caller, the client address as resolved by ProxyFix), so one person can't use up another's
allowance and people behind one school NAT don't share one.

State is in memory and per process, like services/security/throttle.py: with gunicorn's
2 workers the effective limit is up to twice the number here. That is enough to stop a loop
from swamping the server; it is not meant as exact accounting. Flask-Limiter with Redis would
give exact cross-process counts, at the cost of a new dependency and a Redis to run.
"""
from __future__ import annotations

import math
import threading
import time
from collections import defaultdict, deque

from flask import jsonify, request

# endpoint -> (requests, window in seconds)
PDF_LIMIT    = (30, 60)
EXPORT_LIMIT = (30, 60)
SEARCH_LIMIT = (120, 60)       # the search boxes fire as you type (debounced), so allow more
IMPORT_LIMIT = (20, 60)

LIMITS: dict[str, tuple[int, int]] = {
    # PDFs
    'events.export_event_pdf':        PDF_LIMIT,
    'input_list.export_pdf':          PDF_LIMIT,
    'labels.labels_pdf':              PDF_LIMIT,
    'labels.labels_preview':          PDF_LIMIT,
    'labels.labels_test_page':        PDF_LIMIT,
    # Spreadsheets / CSV
    'event_io.export_rows':           EXPORT_LIMIT,
    'input_list.export_csv':          EXPORT_LIMIT,
    'admin.export_events_csv':        EXPORT_LIMIT,
    # Search
    'unit_tracking.global_search':    SEARCH_LIMIT,
    'picklist.search_picklists':      SEARCH_LIMIT,
    'help.index':                     SEARCH_LIMIT,
    # Imports
    'event_io.import_rows':           IMPORT_LIMIT,
    'events.import_running_order':    IMPORT_LIMIT,
    'equipment.import_csv':           IMPORT_LIMIT,
    'hired_equipment.import_hired_csv': IMPORT_LIMIT,
}


class RateLimiter:
    """Sliding-window counter per (endpoint, user)."""

    def __init__(self, limits: dict[str, tuple[int, int]] | None = None):
        self.limits = LIMITS if limits is None else limits
        self.enabled = True
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque] = defaultdict(deque)

    # -- core ---------------------------------------------------------------
    def hit(self, bucket: str, key: str, limit: int, window: int) -> float:
        """Record one request. Returns 0 if allowed, else the seconds until the next one is."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[(bucket, key)]
            while q and now - q[0] >= window:
                q.popleft()
            if len(q) >= limit:
                return max(0.0, window - (now - q[0]))
            q.append(now)
            if len(self._hits) > 20000:           # keep memory bounded
                for k in [k for k, v in self._hits.items() if not v][:5000]:
                    self._hits.pop(k, None)
            return 0.0

    def reset(self):
        with self._lock:
            self._hits.clear()

    # -- Flask wiring -------------------------------------------------------
    @staticmethod
    def _key() -> str:
        try:
            from flask_login import current_user
            if current_user.is_authenticated:
                return f'u:{current_user.get_id()}'
        except Exception:
            pass
        return f'ip:{request.remote_addr or "unknown"}'

    def check(self):
        """before_request hook: a 429 if this user has used up the endpoint's allowance."""
        if not self.enabled or request.method in ('HEAD', 'OPTIONS'):
            return None
        rule = self.limits.get(request.endpoint or '')
        if not rule:
            return None
        limit, window = rule
        wait = self.hit(request.endpoint, self._key(), limit, window)
        if not wait:
            return None
        retry = max(1, math.ceil(wait))
        msg = f'Too many requests. Please wait {retry} seconds and try again.'
        if request.accept_mimetypes.best == 'text/html' and request.method == 'GET':
            resp = (msg, 429, {'Content-Type': 'text/plain; charset=utf-8'})
            from flask import make_response
            resp = make_response(*resp)
        else:
            resp = jsonify({'error': msg, 'code': 'rate_limited', 'retry_after': retry})
            resp.status_code = 429
        resp.headers['Retry-After'] = str(retry)
        return resp

    def init_app(self, app):
        self.enabled = app.config.get('RATELIMIT_ENABLED', True)
        self.reset()                              # a fresh app (tests make many) starts with no hits
        app.before_request(self.check)
        app.extensions['showwise_rate_limiter'] = self
        return self


# Global rate limiter instance
rate_limiter = RateLimiter()
