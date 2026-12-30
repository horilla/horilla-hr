"""
The only way out to an attendance device.

Every client of a device is made here. The address of a device is typed by a
person, so it is checked each time a connection is made: a device can stand in
the office network (10.x, 192.168.x) or on the internet, but it is never this
server itself, one of its services, or an address that has a meaning for the
network only.

Settings (``horilla/settings/base.py``), each with an environment variable:

* ``BIOMETRIC_ALLOWED_HOSTS``: names, addresses or networks that are always
  accepted, for a tunnel that ends on this server.
* ``BIOMETRIC_BLOCK_PRIVATE_ADDRESSES``: also refuse private addresses.
* ``BIOMETRIC_UNVERIFIED_TLS_HOSTS``: devices with a self-signed certificate.
"""

import ipaddress
import logging
import socket
from functools import wraps
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.contrib import messages
from django.utils.translation import gettext_lazy as _
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from zk import ZK
from zk.exception import ZKError, ZKNetworkError

from horilla.encrypted_fields import UNREADABLE_MESSAGE, is_unreadable
from horilla.http.response import HorillaRedirect

logger = logging.getLogger(__name__)

# Addresses at which a cloud provider answers questions about this server.
PROVIDER_ADDRESSES = {
    ipaddress.ip_address("100.100.100.200"),
    ipaddress.ip_address("168.63.129.16"),
}
PROVIDER_NETWORKS = (
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("fd00:ec2::/32"),
)
NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")

ADDRESS_FORMAT = _(
    "Enter an IP address or a host name, for example 192.168.1.20. For a device "
    "that is reached over HTTP it may start with http:// or https:// and end "
    "with a port."
)
URL_FORMAT = _("Enter a web address that starts with https:// or http://.")
NAME_UNKNOWN = _("The name of the device is not known to this server.")
ADDRESS_REFUSED = _(
    "This address is not accepted for a device: it belongs to this server or is "
    "reserved. An administrator can allow it in BIOMETRIC_ALLOWED_HOSTS."
)


class DeviceConnectionError(Exception):
    """The connection was not made; the text can be shown to the user."""


def _parts(address, schemes):
    """``(parsed address, host, port or None)`` of what was typed."""
    address = (address or "").strip()
    if address.count(":") > 1 and "[" not in address and "://" not in address:
        address = f"[{address}]"  # an IPv6 address
    has_scheme = "://" in address
    try:
        url = urlsplit(address if has_scheme else f"//{address}")
        host, port = url.hostname, url.port
    except ValueError:
        host = port = None
    if (
        not host
        or any(character.isspace() or character in "\\%" for character in host)
        or url.username is not None
        or url.password is not None
        or (has_scheme and url.scheme not in schemes)
    ):
        raise DeviceConnectionError(ADDRESS_FORMAT)
    return url, host, port


def _entries(name):
    return [entry.strip().lower() for entry in getattr(settings, name, []) if entry]


def _listed(name, host, ip=None):
    """Whether the setting ``name`` lists this host, its address or its network."""
    for entry in _entries(name):
        if entry == host.lower():
            return True
        try:
            if ip is not None and ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue  # a name
    return False


def _lookup(host):
    """The addresses of a host; empty when the name is not known."""
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    return [ipaddress.ip_address(entry[4][0].split("%")[0]) for entry in found]


def _is_this_server(ip):
    """Whether the system would use ``ip`` itself to reach ``ip``; sends nothing."""
    family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.connect((str(ip), 9))
            return ipaddress.ip_address(probe.getsockname()[0].split("%")[0]) == ip
    except (OSError, ValueError):
        return False


def _service_hosts():
    """The hosts of the database and the cache of this installation."""
    hosts = {config.get("HOST") for config in settings.DATABASES.values()}
    urls = [getattr(settings, "REDIS_URL", None)]
    for config in settings.CACHES.values():
        location = config.get("LOCATION") or []
        urls += [location] if isinstance(location, str) else location
    for url in urls:
        if url and "://" in str(url):
            hosts.add(urlsplit(str(url)).hostname)
    return {host for host in hosts if host and not host.startswith("/")}


def _plain(ip):
    """An IPv4 address that is written as an IPv6 one."""
    if ip.version == 6 and ip in NAT64_NETWORK:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.version == 6:
        return ip.ipv4_mapped or ip.sixtofour or ip
    return ip


def check_ip(ip, host=""):
    """Raise ``DeviceConnectionError`` when a device cannot be at this address."""
    ip = _plain(ip)
    if _listed("BIOMETRIC_ALLOWED_HOSTS", host, ip):
        return
    private = settings.BIOMETRIC_BLOCK_PRIVATE_ADDRESSES and not ip.is_global
    if (
        private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
        or ip in PROVIDER_ADDRESSES
        or any(ip in network for network in PROVIDER_NETWORKS)
        or getattr(ip, "teredo", None)
        or (ip.version == 4 and ip in THIS_NETWORK)
        or _is_this_server(ip)
        or any(ip in _lookup(name) for name in _service_hosts())
    ):
        raise DeviceConnectionError(ADDRESS_REFUSED)


def check_host(host):
    """Check every address of a host; returns the first one, or None."""
    addresses = _lookup(host)
    for ip in addresses:
        check_ip(ip, host)
    return addresses[0] if addresses else None


def check_device_address(address, http=False):
    """
    What a form accepts as the address of a device. A name that is not known at
    this moment is accepted; it is checked again before each connection.
    """
    url, host, port = _parts(address, ("http", "https") if http else ())
    if not http and port is not None:
        raise DeviceConnectionError(ADDRESS_FORMAT)
    if url.path.strip("/") or url.query or url.fragment:
        raise DeviceConnectionError(ADDRESS_FORMAT)
    check_host(host)


def check_service_url(address):
    """What a form accepts as the address of an attendance service."""
    try:
        url, host, _port = _parts(address, ("http", "https"))
    except DeviceConnectionError as error:
        raise DeviceConnectionError(URL_FORMAT) from error
    if not url.scheme:
        raise DeviceConnectionError(URL_FORMAT)
    check_host(host)


def device_url(address):
    """
    The start of the URLs of a device, without a slash at the end. An address
    without http:// or https:// is reached over http, as before.
    """
    check_device_address(address, http=True)
    url, _host, _port = _parts(address, ("http", "https"))
    return f"{url.scheme or 'http'}://{url.netloc}"


class _CheckedConnection:
    """Checks where the connection really ended, before anything is sent."""

    def _new_conn(self):
        connection = super()._new_conn()
        try:
            peer = connection.getpeername()[0].split("%")[0]
            check_ip(ipaddress.ip_address(peer), self.host)
        except Exception:
            connection.close()
            raise
        return connection


class _HTTPConnection(_CheckedConnection, HTTPConnection):
    pass


class _HTTPSConnection(_CheckedConnection, HTTPSConnection):
    pass


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTPConnection


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPSConnection


class _DeviceAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": _HTTPPool,
            "https": _HTTPSPool,
        }


class DeviceSession(requests.Session):
    """
    HTTP to a device: the address is checked, a redirect is not followed, there
    is always a time limit, and a certificate is verified unless the device is
    listed in BIOMETRIC_UNVERIFIED_TLS_HOSTS.
    """

    def __init__(self, timeout=20):
        super().__init__()
        self.timeout = timeout
        self.mount("http://", _DeviceAdapter())
        self.mount("https://", _DeviceAdapter())

    def request(self, method, url, **kwargs):
        host = urlsplit(url).hostname or ""
        ip = check_host(host)
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self.timeout)
        if _listed("BIOMETRIC_UNVERIFIED_TLS_HOSTS", host, ip):
            kwargs["verify"] = False
        return super().request(method, url, **kwargs)


def _secret(device, name):
    value = getattr(device, name)
    if is_unreadable(value):
        raise DeviceConnectionError(UNREADABLE_MESSAGE)
    return value


def zk_client(device, timeout=60):
    """A ZKTeco device. It gets the checked address, so the name is read once."""
    check_device_address(device.machine_ip)
    ip = check_host(device.machine_ip.strip())
    if ip is None:
        # The library would look the name up again, without the check.
        raise DeviceConnectionError(NAME_UNKNOWN)
    try:
        password = int(_secret(device, "zk_password") or 0)
    except ValueError as error:
        raise DeviceConnectionError(
            _("The password must be a number for a ZKTeco device.")
        ) from error
    return ZK(
        str(ip),
        port=device.port,
        timeout=timeout,
        password=password,
        force_udp=False,
        ommit_ping=False,
    )


def cosec_client(device, timeout=60):
    from .cosec import COSECBiometric

    return COSECBiometric(
        device.machine_ip,
        device.port,
        device.bio_username,
        _secret(device, "bio_password"),
        timeout=timeout,
    )


def dahua_client(device):
    from .dahua import DahuaAPI

    return DahuaAPI(
        ip=device.machine_ip,
        username=device.bio_username,
        password=_secret(device, "bio_password"),
    )


def anviz_client(device):
    from .anviz import CrossChexCloudAPI

    return CrossChexCloudAPI(
        api_url=device.api_url,
        api_key=_secret(device, "api_key"),
        api_secret=_secret(device, "api_secret"),
        anviz_request_id=device.anviz_request_id,
    )


def etimeoffice_client(device):
    from .etimeoffice import ETimeOfficeAPI

    return ETimeOfficeAPI(
        username=device.bio_username, password=_secret(device, "bio_password")
    )


def device_errors(view):
    """Show the reason when a connection is refused, and draw the page again."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except DeviceConnectionError as error:
            messages.error(request, str(error))
        except (requests.RequestException, ZKError, ZKNetworkError):
            logger.exception("No connection to the device")
            messages.error(
                request,
                _("The device did not answer. Check its address, port and password."),
            )
        return HorillaRedirect(request)

    return wrapper
