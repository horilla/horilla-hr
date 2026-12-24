"""
Production security gates and Django secure defaults.

Applied at the end of ``horilla/settings/__init__.py``, after the client
overrides, so what is checked is what the server really runs with.
"""

import ipaddress
import logging
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured

from horilla.startup_secrets import (
    is_published_key,
    is_published_password,
    setup_password_problem,
)

logger = logging.getLogger(__name__)

# Used when DEBUG is on and nothing else is configured.
LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
LOCAL_SECRET_KEY = "django-insecure-default-key"
LOCAL_DB_INIT_PASSWORD = "dev-init-password-change-in-production"

# Letters, digits, "-" and "_" only: a key that starts with "$" cannot be read from .env.
NEW_KEY_COMMAND = 'python -c "import secrets; print(secrets.token_urlsafe(50))"'
KEY_CHANGE_NOTE = (
    "A new key signs everybody out, and secrets saved in Horilla (single sign-on, "
    "e-signature) and registered faces must be entered again."
)


def is_production_mode(debug: bool, horilla_env: str) -> bool:
    return (not debug) or (horilla_env or "").strip().lower() == "production"


def is_local_host(name: str) -> bool:
    """Whether a host name (without port) can only mean the computer itself."""
    name = name.strip().lower().strip("[]")
    if name in ("localhost", "0.0.0.0") or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _matches_too_much(host: str) -> bool:
    """`*`, or a pattern such as ".com" that covers names of other owners."""
    host = host.strip()
    return "*" in host or (host.startswith(".") and "." not in host[1:].strip("."))


def validate_production_secrets(secret_key, allowed_hosts, db_init_password):
    """Raise ImproperlyConfigured when production uses unsafe defaults."""
    errors = []

    if not secret_key or is_published_key(secret_key):
        errors.append(
            "SECRET_KEY is missing or is an example value that anybody can read. "
            f"Generate one with: {NEW_KEY_COMMAND}. {KEY_CHANGE_NOTE}"
        )

    hosts = list(allowed_hosts or [])
    if not hosts or any(_matches_too_much(host) for host in hosts):
        errors.append(
            "ALLOWED_HOSTS must list your real hostnames in production. It must "
            'not be empty and no entry may be "*" or a bare ending such as ".com".'
        )

    problem = setup_password_problem(db_init_password)
    if problem and db_init_password and not is_published_password(db_init_password):
        # Too short, but their own. An installation that finished its setup has no
        # more use for the password and must start; the setup page refuses it.
        logger.warning(
            "DB_INIT_PASSWORD %s. The first-run setup stays closed until it is longer.",
            problem,
        )
    elif problem:
        errors.append(
            f"DB_INIT_PASSWORD {problem}. Set a random value of your own; it opens "
            "the first-run setup."
        )

    if errors:
        raise ImproperlyConfigured(
            "Horilla production security check failed:\n- "
            + "\n- ".join(errors)
            + "\nFor local development, copy .env.dist to .env (it sets DEBUG=True)."
        )


def validate_debug_secrets(secret_key, allowed_hosts):
    """With DEBUG on, an example key is accepted for this computer only."""
    if is_published_key(secret_key) and not all(map(is_local_host, allowed_hosts)):
        raise ImproperlyConfigured(
            "SECRET_KEY is an example value that anybody can read. With DEBUG=True it "
            "is accepted only while ALLOWED_HOSTS contains nothing but localhost, "
            "127.0.0.1 or [::1]. Set your own SECRET_KEY to use other hostnames. "
            f"Generate one with: {NEW_KEY_COMMAND}. {KEY_CHANGE_NOTE}"
        )


def clean_base_url(value):
    """HORILLA_BASE_URL as scheme://host[:port], or "" when it is not set."""
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    try:
        valid = (
            parts.scheme in ("http", "https")
            and parts.hostname
            and value == f"{parts.scheme}://{parts.netloc}"
            and "@" not in value
            and not any(char.isspace() or char == "*" for char in value)
            and (parts.port or True)
        )
    except ValueError:  # the port is not a number
        valid = False
    if not valid:
        raise ImproperlyConfigured(
            "HORILLA_BASE_URL must be the web address of Horilla without a path, "
            "for example https://hr.example.com"
        )
    return value


def apply_secure_defaults(env, debug: bool) -> dict:
    """
    Return Django security-related settings for non-DEBUG deployments.

    SECURE_SSL_REDIRECT / HSTS stay off unless SECURE_SSL_REDIRECT=true so
    plain-HTTP Docker + nginx :80 installs keep working.
    """
    settings = {
        "SESSION_COOKIE_SECURE": True,
        "CSRF_COOKIE_SECURE": True,
        "SECURE_CONTENT_TYPE_NOSNIFF": True,
        "SECURE_REFERRER_POLICY": "strict-origin-when-cross-origin",
        "SECURE_PROXY_SSL_HEADER": ("HTTP_X_FORWARDED_PROTO", "https"),
        "SECURE_SSL_REDIRECT": env.bool("SECURE_SSL_REDIRECT", default=False),
    }
    if settings["SECURE_SSL_REDIRECT"]:
        settings["SECURE_HSTS_SECONDS"] = env.int(
            "SECURE_HSTS_SECONDS", default=31536000
        )
        settings["SECURE_HSTS_INCLUDE_SUBDOMAINS"] = True
        settings["SECURE_HSTS_PRELOAD"] = True
    return settings
