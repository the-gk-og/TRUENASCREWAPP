"""Security initialisation: response headers and cross-site request protection."""
from urllib.parse import urlparse

from flask import request, jsonify

_UNSAFE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
# Endpoints that authenticate with something other than the browser's cookies, so a request
# from another site can't borrow the user's session through them.
#  - support_access.login: the one-time signed support token in the body is the credential, and
#    the ShowWise backend may post it from its own origin.
_EXEMPT_ENDPOINTS = frozenset({'support_access.login'})


def _host_of(url: str) -> str:
    try:
        return (urlparse(url).netloc or '').lower()
    except ValueError:
        return ''


def is_cross_site_write() -> bool:
    """
    True if this unsafe-method request was not made by one of our own pages.

    CSRF defence (security QC #2): every modern browser sends Origin on POST/PUT/PATCH/DELETE,
    from fetch() and from <form> posts alike, so it is checked against the host the request was
    sent to (ProxyFix has already applied X-Forwarded-Host). Without an Origin we fall back to
    the Referer, then to Sec-Fetch-Site. A request with none of the three is not from a browser
    (curl, the test client, server-to-server callers) and carries no ambient cookies, so it is let
    through. A sibling subdomain (another tenant on *.showwise.app) is "same-site" for SameSite
    cookies but a different host here, so it is refused.
    """
    host = (request.host or '').lower()
    origin = request.headers.get('Origin')
    if origin:
        return origin == 'null' or _host_of(origin) != host
    referer = request.headers.get('Referer')
    if referer:
        return _host_of(referer) != host
    site = request.headers.get('Sec-Fetch-Site')
    return bool(site) and site not in ('same-origin', 'none')


def init_security(app):
    """Register security headers, the same-origin check and the rate limits on *app*."""

    @app.before_request
    def reject_cross_site_writes():
        if request.method not in _UNSAFE_METHODS or request.endpoint in _EXEMPT_ENDPOINTS:
            return None
        if is_cross_site_write():
            return jsonify({'error': 'Cross-site request blocked'}), 403
        return None

    from services.security.rate_limiter import rate_limiter
    rate_limiter.init_app(app)

    @app.after_request
    def set_security_headers(response):
        h = response.headers
        h.setdefault('X-Content-Type-Options', 'nosniff')
        h.setdefault('X-Frame-Options', 'SAMEORIGIN')
        h.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        # Does not restrict scripts/styles (the templates use inline JS and CDNs), but blocks
        # clickjacking, <base> hijacking and plugin content.
        h.setdefault('Content-Security-Policy', "frame-ancestors 'self'; base-uri 'self'; object-src 'none'")
        if request.is_secure:
            h.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        return response

    return app
