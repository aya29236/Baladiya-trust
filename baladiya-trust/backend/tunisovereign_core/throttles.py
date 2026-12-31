"""DRF rate limits for sensitive endpoints (F5)."""

from rest_framework.throttling import SimpleRateThrottle


class _UserOrIpThrottle(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        if request.user and request.user.is_authenticated:
            ident = f"user:{request.user.pk}"
        else:
            ident = f"ip:{self.get_ident(request)}"
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginRateThrottle(_UserOrIpThrottle):
    scope = "auth"
    rate = "20/min"


class RegistrationRateThrottle(_UserOrIpThrottle):
    scope = "registration"
    rate = "10/min"


class AgentRateThrottle(_UserOrIpThrottle):
    scope = "agent"
    rate = "30/min"


class AudioUploadRateThrottle(_UserOrIpThrottle):
    scope = "audio"
    rate = "10/min"
