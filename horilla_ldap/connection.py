"""How Horilla talks to a directory server."""

import ssl

from django.conf import settings


def tls_options(server):
    """
    Keyword arguments for ldap3.Tls of an encrypted (ldaps) address, else None.

    The certificate of the server is checked. LDAP_CA_CERT_FILE names the
    authority of an own certificate, LDAP_VERIFY_TLS=False ends the check.
    """
    if not str(server).strip().lower().startswith("ldaps:"):
        return None
    verify = settings.LDAP_VERIFY_TLS
    return {
        "validate": ssl.CERT_REQUIRED if verify else ssl.CERT_NONE,
        "ca_certs_file": settings.LDAP_CA_CERT_FILE or None,
    }


def server_tls(Tls, address):
    """The ldap3.Tls object of an address, None for an unencrypted one."""
    options = tls_options(address)
    return Tls(**options) if options else None


def escape_name(value):
    """A value as one part of a distinguished name (RFC 4514)."""
    text = "".join(
        "\\00" if char == "\0" else f"\\{char}" if char in ',+"\\<>;=' else char
        for char in str(value)
    )
    if text[:1] in ("#", " "):
        text = f"\\{text}"
    if text.endswith(" ") and not text.endswith("\\ "):
        text = f"{text[:-1]}\\ "
    return text


def escape_filter(value):
    """A value inside a search filter (RFC 4515)."""
    return "".join(
        f"\\{ord(char):02x}" if char in "\\*()\0" else char for char in str(value)
    )
