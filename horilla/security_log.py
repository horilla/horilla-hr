"""
Log lines for refused access.

One line per event, from the logger ``horilla.security``: what happened, the account,
the route and the address of the visitor. The route is the pattern of the URL, not the
address that was called, because some addresses carry a token.
"""

import logging

import horilla.client_ip as client_address

logger = logging.getLogger("horilla.security")


def log_refused(request, event):
    """Write that ``event`` happened to the caller of ``request``."""
    match = getattr(request, "resolver_match", None)
    user = getattr(request, "user", None)
    try:
        address = client_address.client_ip(request)
    except Exception:  # a log line must not break the answer
        address = None
    logger.warning(
        "%s: user=%s route=%s method=%s address=%s",
        event,
        getattr(user, "pk", None) or "anonymous",
        getattr(match, "route", None) or "unknown",
        request.method,
        address or "unknown",
    )
