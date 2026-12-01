"""
Decorators for cross-business integration and security.
"""
from functools import wraps
from django.views.decorators.clickjacking import xframe_options_exempt
from django.http import HttpResponse


def cross_business_api(view_func):
    """
    Decorator for the public booking API views.
    Answers CORS preflight requests; the actual CORS headers are added by
    SecurityHeadersMiddleware, and only for its explicit allowlist of public,
    read-only endpoints (never with credentials).
    """
    @wraps(view_func)
    @xframe_options_exempt
    def wrapper(request, *args, **kwargs):
        if request.method == 'OPTIONS':
            return HttpResponse(status=204)
        return view_func(request, *args, **kwargs)

    return wrapper


def cross_business_view(view_func):
    """
    Decorator to make regular views compatible with cross-business embedding.
    Removes X-Frame-Options to allow iframe embedding.
    """
    @wraps(view_func)
    @xframe_options_exempt
    def wrapper(request, *args, **kwargs):
        response = view_func(request, *args, **kwargs)

        # Ensure the response can be embedded
        if hasattr(response, '__setitem__'):
            # Remove any X-Frame-Options that might block embedding
            if 'X-Frame-Options' in response:
                del response['X-Frame-Options']

        return response

    return wrapper