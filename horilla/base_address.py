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


def _is_local(address):
    return is_local_host(split_domain_port(address.host)[0])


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
    2. The requested host, when it is written in full in ALLOWED_HOSTS or in
       CSRF_TRUSTED_ORIGINS. A local name counts only while DEBUG is on, or
       when nothing better follows.
    3. The first CSRF_TRUSTED_ORIGINS entry that is not a local name.
    4. The requested host, when a pattern such as ".example.com" covers it.
    5. The first local address that is configured.
    """
    if settings.HORILLA_BASE_URL:
        return _parse(settings.HORILLA_BASE_URL)

    origins = [_parse(url) for url in settings.CSRF_TRUSTED_ORIGINS if "*" not in url]
    names = [host for host in settings.ALLOWED_HOSTS if "*" not in host]
    exact_names = [host for host in names if not host.startswith(".")]

    asked = _requested(request)
    listed = False
    if asked:
        protocols = {origin.protocol for origin in origins if origin.host == asked.host}
        domain = split_domain_port(asked.host)[0]
        listed = bool(protocols) or validate_host(domain, exact_names)
        if protocols and asked.protocol not in protocols:
            asked = BaseAddress(protocols.pop(), asked.host)
        if listed and (settings.DEBUG or not _is_local(asked)):
            return asked

    for origin in origins:
        if not _is_local(origin):
            return origin

    if asked and (listed or validate_host(domain, names)):
        return asked

    logger.warning(
        "The web address of Horilla is not configured, so links in mails cannot "
        "be opened from other computers. Set HORILLA_BASE_URL."
    )
    return origins[0] if origins else BaseAddress("http", "localhost:8000")
