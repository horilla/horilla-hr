"""
The rate limits of the API.

The stock throttles of the REST framework identify a caller without a login by
the X-Forwarded-For header as it arrives, and the sender writes that header.
These read the address from horilla/client_ip.py, which believes the header
only on a connection from a reverse proxy listed in HORILLA_TRUSTED_PROXIES.
"""

from rest_framework import throttling

import horilla.client_ip as client_address


class ClientAddressMixin:
    def get_ident(self, request):
        return client_address.client_ip(request) or ""


class AnonRateThrottle(ClientAddressMixin, throttling.AnonRateThrottle):
    pass


class UserRateThrottle(ClientAddressMixin, throttling.UserRateThrottle):
    pass


class ScopedRateThrottle(ClientAddressMixin, throttling.ScopedRateThrottle):
    pass
