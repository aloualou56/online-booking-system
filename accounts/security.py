"""Small security helpers shared across apps: safe redirects, rate limiting, OTP attempts.

Rate limits use Django's cache. With the default local-memory cache they are
per-process; configure a shared cache (Redis/Memcached/database) in production
so limits hold across gunicorn workers.
"""
import hmac

from django.core.cache import cache
from django.utils.http import url_has_allowed_host_and_scheme

MAX_OTP_ATTEMPTS = 5


def safe_next_url(request, url, fallback=None):
    """Return ``url`` only if it points to this site, otherwise ``fallback``.

    Rejects absolute URLs to other hosts and scheme-relative ``//evil.com``.
    """
    url = (url or '').strip()
    if url and url_has_allowed_host_and_scheme(
        url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return url
    return fallback


def client_ip(request):
    """Best-effort client IP (first X-Forwarded-For hop when behind the reverse proxy)."""
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '') or 'unknown'


def hit_rate_limit(key, limit, window_seconds):
    """Count one hit for ``key``. Returns True when the limit is exceeded."""
    cache_key = f'rl:{key}'
    added = cache.add(cache_key, 1, timeout=window_seconds)
    if added:
        return False
    try:
        count = cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, timeout=window_seconds)
        return False
    return count > limit


def is_rate_limited(key, limit):
    """Check a limit without counting a hit."""
    return (cache.get(f'rl:{key}') or 0) >= limit


def reset_rate_limit(key):
    cache.delete(f'rl:{key}')


def otp_matches(expected, entered):
    """Constant-time comparison of OTP strings."""
    if not expected or not entered:
        return False
    return hmac.compare_digest(str(expected), str(entered))


def otp_attempts_exceeded(scope):
    return (cache.get(f'otp-fail:{scope}') or 0) >= MAX_OTP_ATTEMPTS


def register_otp_failure(scope, window_seconds=15 * 60):
    """Record a wrong OTP. Returns True once the attempt budget is used up."""
    key = f'otp-fail:{scope}'
    if cache.add(key, 1, timeout=window_seconds):
        count = 1
    else:
        try:
            count = cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=window_seconds)
            count = 1
    return count >= MAX_OTP_ATTEMPTS


def clear_otp_failures(scope):
    cache.delete(f'otp-fail:{scope}')
