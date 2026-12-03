"""Build and send the allowlisted heartbeat. The only outbound surface."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import time
from urllib.parse import urlparse

import django
import requests
from django.conf import settings
from django.utils import timezone
from requests import RequestException

from base.telemetry.schema import (
    ADVISORIES_PATH,
    ADVISORY_DEADLINE,
    ADVISORY_GITHUB_HOST,
    ADVISORY_GITHUB_PATH,
    ADVISORY_HOSTS,
    ADVISORY_SEVERITIES,
    ALLOWED_KEYS,
    ANONYMOUS_KEYS,
    ANONYMOUS_STATS_PATH,
    EDITIONS,
    ENGINE_MAP,
    FORBIDDEN_ADVISORY_KEYS,
    HEARTBEAT_PATH,
    INSTALLATION_ID_HEADER,
    INSTALLATION_PATH,
    MAX_ADVISORY_BYTES,
    MAX_ADVISORY_URL,
    MAX_EMPLOYEE_COUNT,
    MAX_HEARTBEAT_BYTES,
    OFFICIAL_APPS,
    REQUEST_TIMEOUT,
    SCHEMA_VERSION,
    TELEMETRY_HOST,
    employee_band,
    telemetry_url,
)
from horilla import __version__ as HORILLA_VERSION

logger = logging.getLogger(__name__)

_ENGINE_SUFFIX = {
    "postgresql": "postgresql",
    "postgresql_psycopg2": "postgresql",
    "sqlite3": "sqlite",
    "mysql": "mysql",
}


def ping_allowed_by_env() -> bool:
    return bool(getattr(settings, "HORILLA_TELEMETRY", True))


def version_check_allowed_by_env() -> bool:
    return bool(getattr(settings, "HORILLA_VERSION_CHECK", True))


def version_check_enabled(row) -> bool:
    """On by default; off if the operator forbids it or a superuser switched it off."""
    return version_check_allowed_by_env() and (row is None or row.version_check_enabled)


def _debug_blocks_send() -> bool:
    if not settings.DEBUG:
        return False
    return not bool(getattr(settings, "HORILLA_TELEMETRY_FORCE", False))


def can_send_heartbeat(row) -> bool:
    """The trend report. Like the anonymous one it waits for the current terms to be accepted:
    the switch alone is not enough (a POST can set it before anyone has seen the screen), and
    a new terms version must be accepted before sending resumes."""
    return bool(
        ping_allowed_by_env()
        and row.ping_enabled
        and not row.needs_terms()
        and not _debug_blocks_send()
    )


def can_send_anonymous(row) -> bool:
    """The default-on report: needs accepted terms, the switch, and no trend report.

    When the trend report is on, that one already tells Horilla everything this report
    would, so sending both would count the installation twice.
    """
    return bool(
        row is not None
        and ping_allowed_by_env()
        and not row.needs_terms()
        and row.anonymous_stats_enabled
        and not row.ping_enabled
        and not _debug_blocks_send()
    )


def _database_engine() -> str:
    engine = settings.DATABASES["default"]["ENGINE"]
    if engine in ENGINE_MAP:
        return ENGINE_MAP[engine]
    suffix = engine.rsplit(".", 1)[-1]
    return _ENGINE_SUFFIX.get(suffix, suffix)


def _deployment() -> str:
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        return "k8s"
    if os.path.exists("/.dockerenv"):
        return (
            "compose"
            if os.environ.get("DATABASE_URL", "").find("@db:") >= 0
            else "docker"
        )
    return "bare"


def _edition() -> str:
    value = str(getattr(settings, "HORILLA_EDITION", "community") or "community")
    return value if value in EDITIONS else "community"


def _enabled_modules() -> list:
    apps = getattr(settings, "APPS", []) or []
    labels = {a if isinstance(a, str) else a[0] for a in apps}
    return sorted(labels & OFFICIAL_APPS)[:64]


def _employee_count():
    """How many employees are active: a number, never who they are.

    The one thing this module reads from HR data. It goes through the app registry, not an
    import, and asks the database for COUNT(*) only: no names, ids or fields are loaded.
    Unfiltered by company on purpose (the whole installation). None if it cannot be read,
    in which case the key is left out of the report.
    """
    try:
        from django.apps import apps

        model = apps.get_model("employee", "Employee")
        return min(
            int(model._base_manager.filter(is_active=True).count()), MAX_EMPLOYEE_COUNT
        )
    except Exception:
        logger.debug("telemetry employee count unavailable", exc_info=True)
        return None


def _technical_facts() -> dict:
    """The facts both reports share. Technical metadata only; nothing about people."""
    return {
        "schema_version": SCHEMA_VERSION,
        "horilla_version": HORILLA_VERSION,
        "python_version": platform.python_version(),
        "django_version": django.get_version(),
        "database_engine": _database_engine(),
        "deployment": _deployment(),
        "os": platform.system(),
        "architecture": platform.machine(),
        "enabled_modules": _enabled_modules(),
        "edition": _edition(),
    }


def _acceptance_facts(row, with_date: bool) -> dict:
    """Which terms text was accepted, and (for the identified report only) on what day.

    Never who accepted: the name stays in this installation's database. The date has no time
    of day, like every date Horilla's server stores. Left out until the terms are accepted.
    """
    if row is None or row.needs_terms():
        return {}
    facts = {"terms_version": row.terms_version}
    if with_date and row.prompt_answered_at:
        facts["terms_accepted_on"] = row.prompt_answered_at.date().isoformat()
    return facts


def _checked(payload: dict, allowed: frozenset) -> dict:
    extra = set(payload) - allowed
    if extra:
        raise RuntimeError(f"telemetry payload extra keys: {extra}")
    body = json.dumps(payload, separators=(",", ":")).encode()
    if len(body) > MAX_HEARTBEAT_BYTES:
        raise RuntimeError("telemetry payload too large")
    return payload


def build_heartbeat_payload(row, mint=True) -> dict:
    """The trend report. Field-by-field allowlist. Never dump models or settings."""
    if mint:
        row.ensure_installation_id()
    payload = {
        "installation_id": str(row.installation_id) if row.installation_id else "",
        **_technical_facts(),
    }
    employees = _employee_count()
    if employees is not None:
        payload["employee_count"] = employees
    payload.update(_acceptance_facts(row, with_date=True))
    return _checked(payload, ALLOWED_KEYS)


def build_anonymous_payload(row) -> dict:
    """The default report: no installation ID, and a size band, not an exact count."""
    payload = _technical_facts()
    employees = _employee_count()
    if employees is not None:
        payload["employee_band"] = employee_band(employees)
    payload.update(_acceptance_facts(row, with_date=False))
    return _checked(payload, ANONYMOUS_KEYS)


def current_payload(row) -> dict:
    """What the next scheduled report will contain, for the preview."""
    if row.ping_enabled:
        return build_heartbeat_payload(row, mint=False)
    return build_anonymous_payload(row)


def _request_kwargs(headers: dict | None = None) -> dict:
    return {
        "timeout": REQUEST_TIMEOUT,
        "allow_redirects": False,
        "verify": True,
        "headers": headers or {},
    }


def _post(url: str, payload: dict | None = None, headers: dict | None = None):
    # ponytail: no retries; weekly job is the retry. add backoff if ingest is a paid SLA.
    kwargs = _request_kwargs(headers)
    if payload is not None:
        kwargs["json"] = payload
    return requests.post(url, **kwargs)


def send_heartbeat(row=None) -> bool:
    from base.telemetry.models import HorillaTelemetrySettings

    row = row or HorillaTelemetrySettings.load(create=False)
    if row is None or not can_send_heartbeat(row):
        return False
    # Build the payload OUTSIDE the network try/except. A RuntimeError here is
    # an allowlist/size breach -- a privacy-contract violation, not a flaky
    # network -- and must be loud rather than swallowed as a skipped ping.
    payload = build_heartbeat_payload(row)
    try:
        url = telemetry_url(HEARTBEAT_PATH)
        headers = {}
        if row.deletion_token:
            headers["X-Horilla-Deletion-Token"] = row.deletion_token
        response = _post(url, payload, headers)
        ok = response.status_code < 400
    except Exception:
        logger.info("installation heartbeat skipped (network or parse)")
        row.last_ping_ok = False
        row.last_ping_at = timezone.now()
        row.save(update_fields=["last_ping_ok", "last_ping_at"])
        return False
    row.last_ping_ok = ok
    row.last_ping_at = timezone.now()
    if ok:
        row.last_horilla_version_sent = HORILLA_VERSION
    row.save(
        update_fields=["last_ping_ok", "last_ping_at", "last_horilla_version_sent"]
    )
    return ok


def send_anonymous_stats(row=None) -> bool:
    """POST the identifier-free report. Same failure rules as the heartbeat."""
    from base.telemetry.models import HorillaTelemetrySettings

    row = row or HorillaTelemetrySettings.load(create=False)
    if not can_send_anonymous(row):
        return False
    # Outside the network try/except for the same reason as the heartbeat: an
    # allowlist breach is a contract violation and must be loud.
    payload = build_anonymous_payload(row)
    try:
        ok = _post(telemetry_url(ANONYMOUS_STATS_PATH), payload).status_code < 400
    except Exception:
        logger.info("anonymous usage report skipped (network or parse)")
        ok = False
    row.last_stats_ok = ok
    row.last_stats_at = timezone.now()
    row.save(update_fields=["last_stats_ok", "last_stats_at"])
    return ok


def send_reports(row=None) -> bool:
    """Send whichever report applies: the trend report if opted in, else the anonymous one."""
    from base.telemetry.models import HorillaTelemetrySettings

    row = row or HorillaTelemetrySettings.load(create=False)
    if row is None:
        return False
    return send_heartbeat(row) or send_anonymous_stats(row)


_VERSION_SHAPE = re.compile(r"^[0-9]+(\.[0-9]+){1,3}$")


def _valid_version(value) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 32
        and bool(_VERSION_SHAPE.match(value))
    )


def _valid_advisory_url(url: str) -> bool:
    """https, an allowed host, no user info, no port, and short enough to be stored."""
    if not isinstance(url, str) or len(url) > MAX_ADVISORY_URL:
        return False
    try:
        parts = urlparse(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or port is not None or parts.username or parts.password:
        return False
    host = (parts.hostname or "").lower()
    if host in ADVISORY_HOSTS:
        return True
    return host == ADVISORY_GITHUB_HOST and parts.path.startswith(ADVISORY_GITHUB_PATH)


def _read_advisory_body(url: str, params: dict):
    """The response body, or None. Read in chunks with a total deadline and a size cap, so a
    host that drips bytes, or sends a decompression bomb, cannot hold a worker or memory.
    """
    deadline = time.monotonic() + ADVISORY_DEADLINE
    response = requests.get(url, params=params, stream=True, **_request_kwargs())
    try:
        if response.status_code >= 400:
            return None
        body = bytearray()
        for chunk in response.iter_content(chunk_size=4096):
            body.extend(chunk)
            if len(body) > MAX_ADVISORY_BYTES or time.monotonic() > deadline:
                return None
        return bytes(body)
    finally:
        response.close()


def fetch_advisories(row=None) -> None:
    from base.telemetry.models import HorillaTelemetrySettings

    row = row or HorillaTelemetrySettings.load()
    if not version_check_enabled(row) or _debug_blocks_send():
        return
    # Nothing leaves before the terms are accepted. The exception: an operator who forbade
    # telemetry (HORILLA_TELEMETRY=0) has no terms screen to accept, and chose the version
    # check on its own switch.
    if row.needs_terms() and ping_allowed_by_env():
        return
    try:
        body = _read_advisory_body(
            telemetry_url(ADVISORIES_PATH),
            {
                "horilla_version": HORILLA_VERSION,
                "python_version": platform.python_version(),
            },
        )
        if body is None:
            return
        data = json.loads(body)
        if not isinstance(data, dict):
            return
        if FORBIDDEN_ADVISORY_KEYS & data.keys():
            data = {k: v for k, v in data.items() if k not in FORBIDDEN_ADVISORY_KEYS}
        version = data.get("current_horilla_version")
        if not _valid_version(version):
            version = ""
        url = ""
        for notice in data.get("notices") or []:
            if not isinstance(notice, dict):
                continue
            if FORBIDDEN_ADVISORY_KEYS & notice.keys():
                continue
            severity = notice.get("severity")
            if severity not in ADVISORY_SEVERITIES:
                continue
            candidate = notice.get("url") or ""
            if _valid_advisory_url(candidate):
                url = candidate
                break
        row.advisory_current_version = version
        row.advisory_url = url
        row.last_advisory_at = timezone.now()
        row.save(
            update_fields=[
                "advisory_current_version",
                "advisory_url",
                "last_advisory_at",
            ]
        )
    except (RequestException, ValueError, TypeError):
        logger.info("version check skipped (network or parse)")
    except Exception:
        logger.info("version check skipped")


def delete_remote_history(row) -> bool:
    """Ask ingest to erase this installation's records.

    Returns True only on a confirmed 2xx/3xx (or 404 -- already absent, which
    satisfies the same request). The caller must be able to tell success from
    failure: an erasure control that cannot be verified is worse than none,
    because the operator reports completion to a regulator on its word.
    """
    if not row.installation_id or not row.deletion_token:
        return False
    try:
        response = requests.delete(
            telemetry_url(INSTALLATION_PATH),
            **_request_kwargs(
                {
                    INSTALLATION_ID_HEADER: str(row.installation_id),
                    "X-Horilla-Deletion-Token": row.deletion_token,
                }
            ),
        )
    except Exception:
        logger.warning("telemetry delete failed (network)", exc_info=True)
        return False
    if response.status_code == 404 or response.status_code < 400:
        return True
    logger.warning("telemetry delete rejected: HTTP %s", response.status_code)
    return False


# TELEMETRY_HOST is a module constant (not an env URL) — privacy/security tests grep this.
