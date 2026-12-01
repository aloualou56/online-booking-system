"""
Security headers middleware.

Responsibilities:
- CORS: only the public, read-only JSON availability endpoints are readable
  cross-origin, with ``Access-Control-Allow-Origin: *`` and never with
  credentials. Every other response has any CORS header removed.
- Framing: only the embeddable widget and the public booking flow it can
  navigate to may be framed by other sites. Everything else is sent with
  ``X-Frame-Options: DENY`` and ``frame-ancestors 'none'``.
- Content-Security-Policy: built from the ``CSP_*`` settings and sent on every
  response, unless the view already set its own policy (e.g. the sandboxed
  custom landing pages).
"""
from django.conf import settings
from django.utils.deprecation import MiddlewareMixin


# URL names (namespace:name) of public, read-only JSON endpoints that third-party
# sites may call. They return only availability data and need no cookies.
PUBLIC_CORS_VIEW_NAMES = frozenset({
    'public_booking:get_slots',   # /b/<slug>/api/slots/
    'public_booking:get_dates',   # /b/<slug>/api/dates/
})

# URL names of pages that may be displayed inside an <iframe> on other sites:
# the widget itself plus the public booking pages the widget submits to or
# redirects to (create -> success, errors -> booking page -> confirm).
FRAMEABLE_VIEW_NAMES = frozenset({
    'widget',                             # /widget/<slug>/
    'public_booking:booking_page',        # /b/<slug>/
    'public_booking:booking_confirm',     # /b/<slug>/confirm/
    'public_booking:booking_create',      # /b/<slug>/create/
    'public_booking:booking_success',     # /b/<slug>/success/<id>/
})

CORS_HEADERS = (
    'Access-Control-Allow-Origin',
    'Access-Control-Allow-Credentials',
    'Access-Control-Allow-Methods',
    'Access-Control-Allow-Headers',
    'Access-Control-Expose-Headers',
    'Access-Control-Max-Age',
)

CSP_SETTINGS = (
    ('CSP_DEFAULT_SRC', 'default-src'),
    ('CSP_SCRIPT_SRC', 'script-src'),
    ('CSP_STYLE_SRC', 'style-src'),
    ('CSP_FONT_SRC', 'font-src'),
    ('CSP_IMG_SRC', 'img-src'),
    ('CSP_CONNECT_SRC', 'connect-src'),
    ('CSP_OBJECT_SRC', 'object-src'),
    ('CSP_BASE_URI', 'base-uri'),
)


def _view_name(request):
    match = getattr(request, 'resolver_match', None)
    return match.view_name if match else None


def cross_business_access_enabled():
    """Whether third-party sites may embed the widget and read the public APIs."""
    return bool(getattr(settings, 'ENABLE_CROSS_BUSINESS_ACCESS', True))


class SecurityHeadersMiddleware(MiddlewareMixin):
    """Apply CORS, framing and CSP headers based on an explicit allowlist."""

    def process_response(self, request, response):
        # Never let a view reflect an Origin or enable credentials; CORS is
        # decided here only.
        for header in CORS_HEADERS:
            if header in response:
                del response[header]

        # Debug/diagnostic headers must never leak.
        for header in ('X-Debug-Path', 'X-Debug-Host', 'X-Cross-Business-Enabled'):
            if header in response:
                del response[header]

        if self.is_public_cors_endpoint(request):
            response['Access-Control-Allow-Origin'] = '*'
            response['Access-Control-Allow-Methods'] = 'GET, OPTIONS'
            response['Access-Control-Allow-Headers'] = 'Accept, Accept-Language, Content-Type, X-Requested-With'
            response['Access-Control-Max-Age'] = '86400'

        frameable = self.is_cross_business_endpoint(request)
        if frameable:
            if 'X-Frame-Options' in response:
                del response['X-Frame-Options']
            frame_ancestors = '*'
        else:
            response['X-Frame-Options'] = 'DENY'
            frame_ancestors = "'none'"

        # Views that set their own policy (sandboxed user content) keep it.
        if 'Content-Security-Policy' not in response:
            policy = self.build_csp()
            policy.append(f'frame-ancestors {frame_ancestors}')
            response['Content-Security-Policy'] = '; '.join(policy)

        return response

    @staticmethod
    def build_csp():
        parts = []
        for setting_name, directive in CSP_SETTINGS:
            sources = getattr(settings, setting_name, None)
            if sources:
                parts.append(f"{directive} {' '.join(sources)}")
        return parts

    @staticmethod
    def is_public_cors_endpoint(request):
        """Public read-only JSON endpoints that any origin may read (no credentials)."""
        if not cross_business_access_enabled():
            return False
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            return False
        return _view_name(request) in PUBLIC_CORS_VIEW_NAMES

    @staticmethod
    def is_cross_business_endpoint(request):
        """Pages that third-party sites may embed in an iframe (explicit allowlist)."""
        if not cross_business_access_enabled():
            return False
        return _view_name(request) in FRAMEABLE_VIEW_NAMES
