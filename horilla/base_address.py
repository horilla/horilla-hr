"""
The web address of this installation, for links in outgoing mail.

A mail is read away from the page that caused it, so its links must not follow
the Host header of the request: whoever sends the request writes that header,
and ALLOWED_HOSTS may be "*". The address comes from the configuration, and the
request only chooses between names that are configured.
"""

import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http.request import split_domain_port, validate_host

from horilla.settings.security import is_local_host

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BaseAddress:
    protocol: str
    host: str  # with the port, when there is one

    @property
    def is_secure(self):
        return self.protocol == "https"

    @property
    def url(self):
        return f"{self.protocol}://{self.host}"


def _parse(url):
    parts = urlsplit(url.strip())
    return BaseAddress(parts.scheme, parts.netloc.lower())


def _name(address):
    """The host name without the port."""
    return split_domain_port(address.host)[0]


def _is_local(address):
    return is_local_host(_name(address))


def _requested(request):
    """The address the caller asked for; not to be believed yet."""
    if request is None:
        return None
    try:
        host = request.get_host().lower()
    except DisallowedHost:
        return None
    return BaseAddress("https" if request.is_secure() else "http", host)


def mail_base_address(request=None):
    """
    The address to put in front of a path in a mail. In this order:

    1. HORILLA_BASE_URL.
    2. The CSRF_TRUSTED_ORIGINS entry with the requested host name, in full: its
       scheme, name and port, not those of the request. Of several entries with
       that name the one with the requested port is used, and https before http.
    3. The requested host, when its name is written in full in ALLOWED_HOSTS and
       no CSRF_TRUSTED_ORIGINS entry has that name.
    4. The first CSRF_TRUSTED_ORIGINS entry that is not a local name.
    5. The requested host, when a pattern such as ".example.com" covers it, or
       a local name that is listed.
    6. The first local address that is configured.

    In 3 and 5 the scheme and the port are those of the request, because nothing
    else says on which port Horilla listens (http://10.0.0.5:8000 without a proxy
    in front). Set HORILLA_BASE_URL, or add the address to CSRF_TRUSTED_ORIGINS,
    so that the request has no say in it.

    Local names (localhost) skip 2, and count in 3 only while DEBUG is on.
    """
    if settings.HORILLA_BASE_URL:
        return _parse(settings.HORILLA_BASE_URL)

    origins = [_parse(url) for url in settings.CSRF_TRUSTED_ORIGINS if "*" not in url]
    public_origins = [origin for origin in origins if not _is_local(origin)]
    names = [host for host in settings.ALLOWED_HOSTS if "*" not in host]
    exact_names = [host for host in names if not host.startswith(".")]

    asked = _requested(request)
    if asked:
        domain = _name(asked)
        same_name = [origin for origin in public_origins if _name(origin) == domain]
        if same_name:
            same_port = [origin for origin in same_name if origin.host == asked.host]
            # min() keeps the configured order among equals.
            return min(same_port or same_name, key=lambda origin: not origin.is_secure)
        if validate_host(domain, exact_names) and (
            settings.DEBUG or not _is_local(asked)
        ):
            return asked

    if public_origins:
        return public_origins[0]

    if asked and (asked in origins or validate_host(domain, names)):
        return asked

    logger.warning(
        "The web address of Horilla is not configured, so links in mails cannot "
        "be opened from other computers. Set HORILLA_BASE_URL."
    )
    return origins[0] if origins else BaseAddress("http", "localhost:8000")
