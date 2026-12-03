import json
import logging
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from base.telemetry.client import (
    build_anonymous_payload,
    current_payload,
    delete_remote_history,
    fetch_advisories,
    send_reports,
)
from base.telemetry.forms import TelemetrySettingsForm
from base.telemetry.models import HorillaTelemetrySettings
from base.telemetry.schema import ALLOWED_KEYS, ANONYMOUS_KEYS
from horilla.decorators import login_required, superuser_required

logger = logging.getLogger(__name__)


def _row():
    return HorillaTelemetrySettings.load()


def _safe_next(request, default="/"):
    nxt = request.POST.get("next") or default
    if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return nxt
    return default


@login_required
@superuser_required
def telemetry_settings_view(request):
    row = _row()
    if request.method == "POST":
        form = TelemetrySettingsForm(request.POST, instance=row)
        if not form.is_valid():
            messages.error(request, _("Could not save that setting."))
            return redirect("telemetry-settings")
        row = form.save(commit=False)
        if row.ping_enabled:
            row.ensure_installation_id()
        row.save()
        messages.success(request, _("Privacy settings saved."))
        return redirect("telemetry-settings")
    payload = None
    anonymous_payload = None
    try:
        # The trend report is previewed only when it is on; the anonymous report is
        # always shown, since it is what is sent while the default is kept.
        anonymous_payload = build_anonymous_payload(row)
        if row.ping_enabled:
            payload = current_payload(row)
    except Exception:
        logger.exception("telemetry preview payload failed")
    return render(
        request,
        "base/telemetry/settings.html",
        {
            "row": row,
            "installation_id_short": (
                f"{str(row.installation_id)[:8]}…" if row.installation_id else "—"
            ),
            "payload_pretty": json.dumps(payload, indent=2) if payload else None,
            "anonymous_payload_pretty": (
                json.dumps(anonymous_payload, indent=2) if anonymous_payload else None
            ),
            "allowed_keys": sorted(
                ALLOWED_KEYS if row.ping_enabled else ANONYMOUS_KEYS
            ),
        },
    )


@login_required
@superuser_required
@require_POST
def telemetry_preview_view(request):
    return JsonResponse(current_payload(_row()))


@login_required
@superuser_required
@require_POST
def telemetry_send_view(request):
    try:
        sent = send_reports(_row())
    except Exception:
        logger.exception("telemetry test send aborted: payload contract")
        messages.error(
            request, _("Could not build a valid report -- nothing was sent.")
        )
        return redirect("telemetry-settings")
    if sent:
        messages.success(request, _("Test report sent."))
    else:
        messages.info(
            request,
            _("Nothing sent -- sharing is off, or the service was unreachable."),
        )
    return redirect("telemetry-settings")


@login_required
@superuser_required
@require_POST
def telemetry_regenerate_view(request):
    row = _row()
    # Erase the old record before minting a new identity. The old deletion
    # token is about to be overwritten, and it is the only credential that
    # can ever delete the old record -- losing it orphans that record
    # permanently. The documented backup/restore workflow lands here.
    had_remote = bool(row.installation_id and row.deletion_token)
    erased = delete_remote_history(row) if had_remote else True
    row.regenerate_installation_id()
    if not erased:
        messages.warning(
            request,
            _(
                "New installation ID generated, but the previous record could "
                "not be erased on the telemetry service. Contact "
                "support@horilla.com to have it removed."
            ),
        )
    else:
        messages.success(request, _("New installation ID generated."))
    return redirect("telemetry-settings")


@login_required
@superuser_required
@require_POST
def telemetry_delete_view(request):
    row = _row()
    if not (row.installation_id and row.deletion_token):
        messages.info(request, _("Nothing to erase -- no data has been sent."))
        return redirect("telemetry-settings")
    if delete_remote_history(row):
        # Only drop the local identity once the remote erasure is confirmed,
        # otherwise we lose the token needed to retry it.
        row.forget_installation()
        messages.success(
            request,
            _("Telemetry history erased and this installation's ID discarded."),
        )
    else:
        messages.error(
            request,
            _(
                "Could not reach the telemetry service -- nothing was erased. "
                "Your ID is unchanged so you can retry."
            ),
        )
    return redirect("telemetry-settings")


@login_required
@superuser_required
@require_POST
def telemetry_prompt_view(request):
    """The first-login screen: accept the terms and privacy notice, with two switches.

    The usage-statistics switch arrives pre-set (on, except for likely-European
    installs); the trend-report switch is off unless the administrator turns it on.
    An unticked box is simply absent from the POST, so absence means "off".
    """
    if request.POST.get("choice") != "accept":
        return HttpResponseBadRequest()
    row = _row()
    row.accept_terms(
        request.user,
        anonymous_stats=request.POST.get("anonymous_stats") == "on",
        trend_report=request.POST.get("trend_report") == "on",
    )
    send_reports(row)
    # The version check is part of the notice and runs either way, so the
    # administrator who just accepted sees an update notice straight away.
    fetch_advisories(row)
    return redirect(_safe_next(request))


@login_required
@superuser_required
def telemetry_docs_view(request):
    # The notice may live on a website. Only an https address set by the operator (never
    # anything from the request) is followed; otherwise the bundled file is shown.
    notice_url = str(
        getattr(settings, "HORILLA_TELEMETRY_NOTICE_URL", "") or ""
    ).strip()
    if notice_url:
        parsed = urlparse(notice_url)
        if parsed.scheme == "https" and parsed.netloc and not parsed.username:
            return redirect(notice_url)
    path = Path(settings.BASE_DIR) / "docs" / "installation-intelligence.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        text = "Allowed keys: " + ", ".join(sorted(ALLOWED_KEYS))
    return HttpResponse(text, content_type="text/plain; charset=utf-8")


@login_required
@superuser_required
@require_POST
def telemetry_dismiss_advisory_view(request):
    row = _row()
    row.advisory_dismissed_version = row.advisory_current_version
    row.save(update_fields=["advisory_dismissed_version"])
    return redirect(_safe_next(request))
