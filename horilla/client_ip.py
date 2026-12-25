"""
The client's IP address, for login lockouts (django-axes) and the attendance
office-IP restriction.

X-Forwarded-For is written by whoever sends the request, so it is only
believed when the connection itself comes from a trusted reverse proxy
(settings.HORILLA_TRUSTED_PROXIES: IPs, CIDR ranges or hostnames such as the
Docker service name "nginx"). nginx's $proxy_add_x_forwarded_for appends the
address it saw, so the chain is read from the right: each trusted proxy hands
over to the entry before it, and the first address that is not a trusted
proxy is the client. Anything a client put in the header itself sits further
left and is never reached. With no trusted proxies configured (the default)
the header is ignored and REMOTE_ADDR is used, as for a direct connection.

A reverse proxy that is not listed is therefore the "client" of every request
it passes on: lockouts and rate limits then count all visitors as one. The
first time the header arrives from an address that is not listed, the log says
so, because nothing else shows it.

A hosting platform may replace the function `client_ip` of this module at
start, when its proxy names the visitor in another way. Callers therefore look
it up on the module at the time of the call (`import horilla.client_ip as
client_address`, or an import inside the function), not once at import.
"""

import ipaddress
import logging
import socket
import time

from django.conf import settings

logger = logging.getLogger(__name__)

# Hostnames are re-resolved at most this often, so a restarted proxy container
# with a new address is picked up without a restart of the app.
RESOLVE_SECONDS = 60

_resolved = {}  # hostname -> (time resolved, {addresses})

# Each unlisted sender of a forwarding header is reported once per process, and
# no more than this many of them: a visitor can send the header too.
WARN_ADDRESSES = 5

_warned = set()


def _address(value):
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # An IPv4 client reaching a dual-stack listener arrives as ::ffff:a.b.c.d.
    # Treat it as the IPv4 address it is, so trusted-proxy ranges, lockouts and
    # office-IP rules written in IPv4 still match.
    if address.version == 6 and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _resolve(hostname):
    cached = _resolved.get(hostname)
    if cached and time.monotonic() - cached[0] < RESOLVE_SECONDS:
        return cached[1]
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(hostname, None)}
    except OSError:
        addresses = set()
    _resolved[hostname] = (time.monotonic(), addresses)
    return addresses


def is_trusted_proxy(address):
    """Whether `address` (an ip_address) is one of HORILLA_TRUSTED_PROXIES."""
    for entry in getattr(settings, "HORILLA_TRUSTED_PROXIES", []):
        entry = entry.strip()
        if not entry:
            continue
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
            continue
        except ValueError:
            pass  # not an IP or range: a hostname
        if str(address) in _resolve(entry):
            return True
    return False


def _report_unlisted_sender(address):
    if address in _warned or len(_warned) >= WARN_ADDRESSES:
        return
    _warned.add(address)
    logger.warning(
        "A request from %s carries an X-Forwarded-For header, but %s is not in "
        "HORILLA_TRUSTED_PROXIES, so the header is not believed. If %s is your "
        "reverse proxy, add it to HORILLA_TRUSTED_PROXIES: until then every "
        "visitor has this one address, wrong passwords of one person lock "
        "that account for everybody, and the rate limits count all visitors "
        "together. If it is not a proxy of yours, nothing needs to change.",
        address,
        address,
        address,
    )


def client_ip(request):
    """The client's address (a string), or REMOTE_ADDR as given if unparseable."""
    remote = request.META.get("REMOTE_ADDR")
    address = _address(remote or "")
    if address is None:
        return remote
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded and not is_trusted_proxy(address):
        _report_unlisted_sender(address)
        return str(address)
    hops = forwarded.split(",")
    while is_trusted_proxy(address) and hops:
        previous = _address(hops.pop())
        if previous is None:
            break  # a malformed entry: stop at the last proxy we trust
        address = previous
    return str(address)
