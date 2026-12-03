"""Allowlisted installation-intelligence contract. This is the public schema."""

SCHEMA_VERSION = 1

TELEMETRY_HOST = "telemetry.horilla.com"
HEARTBEAT_PATH = "/v1/heartbeats"
# The default-on report: the same technical facts, no installation ID.
ANONYMOUS_STATS_PATH = "/v1/stats"
ADVISORIES_PATH = "/v1/advisories"
# The installation ID travels in a header, not the path, so it never lands in a
# request log on the telemetry server.
INSTALLATION_PATH = "/v1/installations"
INSTALLATION_ID_HEADER = "X-Horilla-Installation-Id"

REQUEST_TIMEOUT = 5
MAX_ADVISORY_BYTES = 16 * 1024
# Wall-clock limit for the whole version check. REQUEST_TIMEOUT only bounds each socket read,
# so a host that drips a byte every few seconds could otherwise hold the request open.
ADVISORY_DEADLINE = 8
MAX_HEARTBEAT_BYTES = 8 * 1024
# The only figure read from HR data: how many active employees. A number, never who.
MAX_EMPLOYEE_COUNT = 10_000_000

# Bump when the terms or the privacy notice change in substance: every administrator is
# then asked to accept the new text (the dialog returns until they do).
TERMS_VERSION = "2026-12"

# Employee counts leave an installation as a band, never as an exact figure, in the
# default report. Keep these labels identical to BAND_LABELS in the ingest server.
EMPLOYEE_BANDS = (
    ("0", 0, 0),
    ("1-10", 1, 10),
    ("11-50", 11, 50),
    ("51-200", 51, 200),
    ("201-1000", 201, 1000),
    ("1001+", 1001, MAX_EMPLOYEE_COUNT),
)


def employee_band(count: int) -> str:
    for label, low, high in EMPLOYEE_BANDS:
        if low <= count <= high:
            return label
    return EMPLOYEE_BANDS[-1][0]


# Time zones treated as "likely in Europe": the usage-statistics switch starts OFF there,
# because the rules on reading and storing anything from a user's system are strictest.
# It is a default only; an administrator can switch it on or off.
EUROPE_TIMEZONE_PREFIXES = (
    "Europe/",
    "Atlantic/Reykjavik",
    "Atlantic/Madeira",
    "Atlantic/Canary",
    "Atlantic/Azores",
    "Atlantic/Faroe",
)

ALLOWED_KEYS = frozenset(
    {
        "schema_version",
        "installation_id",
        "horilla_version",
        "python_version",
        "django_version",
        "database_engine",
        "deployment",
        "os",
        "architecture",
        "enabled_modules",
        "edition",
        "employee_count",
        "terms_version",
        "terms_accepted_on",
    }
)

# What the default report may contain. Note: no installation_id, no exact employee count.
# terms_version says which text was accepted before this report could be sent; it names
# no one, and is how Horilla can show that acceptance preceded every report it holds.
ANONYMOUS_KEYS = frozenset(
    {
        "schema_version",
        "horilla_version",
        "python_version",
        "django_version",
        "database_engine",
        "deployment",
        "os",
        "architecture",
        "enabled_modules",
        "edition",
        "employee_band",
        "terms_version",
    }
)

OFFICIAL_APPS = frozenset(
    {
        "base",
        "employee",
        "recruitment",
        "leave",
        "pms",
        "onboarding",
        "asset",
        "attendance",
        "payroll",
        "biometric",
        "helpdesk",
        "offboarding",
        "project",
        "whatsapp",
        "horilla_ldap",
        "horilla_backup",
        "horilla_meet",
        "report",
        "geofencing",
        "facedetection",
        "horilla_theme",
        "accessibility",
        "horilla_documents",
        "horilla_automations",
        "horilla_tour",
        "horilla_dbtemplate",
        "additional_info",
        "horilla_sso",
        "surveys",
    }
)

EDITIONS = frozenset({"community", "enterprise", "cloud", "partner"})

# A notice link must be https, on one of these hosts, with no user info or port. On github.com
# only the horilla organisation is allowed.
ADVISORY_HOSTS = frozenset({"horilla.com", "www.horilla.com", "docs.horilla.com"})
ADVISORY_GITHUB_HOST = "github.com"
ADVISORY_GITHUB_PATH = "/horilla/"
MAX_ADVISORY_URL = 200  # the database column's limit


ADVISORY_SEVERITIES = frozenset({"info", "security", "critical"})
FORBIDDEN_ADVISORY_KEYS = frozenset(
    {"action", "command", "script", "html", "disable", "enabled"}
)

ENGINE_MAP = {
    "django.db.backends.postgresql": "postgresql",
    "django.db.backends.postgresql_psycopg2": "postgresql",
    "django.db.backends.sqlite3": "sqlite",
    "django.db.backends.mysql": "mysql",
}


def telemetry_url(path: str) -> str:
    """Production host is hardcoded. DEBUG+LOCAL may use loopback only (not a free URL)."""
    try:
        from django.conf import settings

        if getattr(settings, "DEBUG", False) and getattr(
            settings, "HORILLA_TELEMETRY_LOCAL", False
        ):
            return f"http://127.0.0.1:8765{path}"
    except Exception:
        pass
    return f"https://{TELEMETRY_HOST}{path}"
