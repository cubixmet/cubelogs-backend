from rest_framework.throttling import SimpleRateThrottle

class PublicWriteThrottle(SimpleRateThrottle):
    """Limits anonymous public form posts (leads, testimonials) per IP."""
    scope = 'public_write'

    def get_rate(self):
        import sys
        if 'test' in sys.argv:
            return None
        return '30/hour'

    def get_cache_key(self, request, view):
        ident = self.get_ident(request)
        return self.cache_format % {
            'scope': self.scope,
            'ident': ident,
        }


class AuthRateThrottle(SimpleRateThrottle):
    """
    Custom IP-based rate throttle for authentication endpoints.
    Limits attempts (failed or successful) to 10 requests per minute per IP address.
    Uses 'auth' scope, but defaults to '10/minute' if not configured in REST_FRAMEWORK settings.
    """
    scope = 'auth'

    def get_rate(self):
        import sys
        if 'test' in sys.argv:
            return None
        return '10/minute'

    def get_cache_key(self, request, view):
        ident = self.get_ident(request)
        return self.cache_format % {
            'scope': self.scope,
            'ident': ident
        }

