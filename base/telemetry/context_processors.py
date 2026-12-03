import logging

from django.conf import settings
from django.utils.translation import gettext_lazy as _

from base.telemetry.schema import EUROPE_TIMEZONE_PREFIXES
from horilla import __version__ as HORILLA_VERSION

logger = logging.getLogger(__name__)

# What the terms screen lists. Keep in step with schema.ANONYMOUS_KEYS and
# docs/installation-intelligence.md.
SHARED_ITEMS = [
    _("Horilla, Python and Django versions"),
    _("Database type and operating system"),
    _("How Horilla is deployed"),
    _("Which official modules are switched on"),
    _("A size range for the active employees, such as 51-200"),
    _(
        "The country the report comes from, worked out on arrival (the address is not kept)"
    ),
]
NEVER_ITEMS = [
    _("Who the employees are, or any payroll or leave records"),
    _("Names or email addresses"),
    _("Company name or details"),
    _(
        "Your IP address, or any ID that could identify this installation (unless you switch that on)"
    ),
]


def stats_default_on() -> bool:
    """Whether the sharing switches on the terms screen start on.

    On everywhere except where the time zone suggests Europe, where they start off and the
    administrator turns them on (a pre-ticked box is not valid consent there). A default
    only: the admin can change either switch.
    """
    zone = str(getattr(settings, "TIME_ZONE", "") or "")
    return not zone.startswith(EUROPE_TIMEZONE_PREFIXES)


def _ensure_scheduler_started():
    """Start the scheduler lazily if it was deferred at import time.

    Under `gunicorn --preload` the app is imported in the master, where a
    scheduler thread would never fire a job. scheduler.py defers in that case
    and we start it here instead -- in a real worker, on the first request it
    serves. start() is idempotent and cheap after the first call.
    """
    try:
        from base.telemetry import scheduler

        if not scheduler._started:
            scheduler.start()
    except Exception:
        logger.debug("telemetry scheduler lazy start skipped", exc_info=True)


def telemetry_banners(request):
    _ensure_scheduler_started()
    user = getattr(request, "user", None)
    empty = {
        "show_telemetry_prompt": False,
        "show_telemetry_advisory": False,
        "telemetry_advisory_url": "",
        "telemetry_advisory_version": "",
        "telemetry_shared_items": SHARED_ITEMS,
        "telemetry_never_items": NEVER_ITEMS,
        "telemetry_default_on": stats_default_on(),
    }
    if not user or not user.is_authenticated or not user.is_superuser:
        return empty
    cached = getattr(request, "_telemetry_banners_cache", None)
    if cached is not None:
        return cached
    try:
        from base.telemetry.models import HorillaTelemetrySettings

        row = HorillaTelemetrySettings.load(create=False)
        pending = row is None or row.needs_terms()
        # Shown on every page until a superuser accepts the current terms; no "later".
        show_prompt = pending and bool(getattr(settings, "HORILLA_TELEMETRY", True))
        show_advisory = bool(
            row is not None
            and getattr(settings, "HORILLA_VERSION_CHECK", True)
            and row.version_check_enabled
            and row.advisory_current_version
            and row.advisory_current_version != HORILLA_VERSION
            and row.advisory_dismissed_version != row.advisory_current_version
            and row.advisory_url
        )
        context = {
            "show_telemetry_prompt": show_prompt,
            "show_telemetry_advisory": show_advisory,
            "telemetry_advisory_url": row.advisory_url if row else "",
            "telemetry_advisory_version": (row.advisory_current_version if row else ""),
            "telemetry_shared_items": SHARED_ITEMS,
            "telemetry_never_items": NEVER_ITEMS,
            "telemetry_default_on": stats_default_on(),
        }
        request._telemetry_banners_cache = context
        return context
    except Exception as exc:
        logger.debug("telemetry banners skipped: %s", exc)
        return empty
