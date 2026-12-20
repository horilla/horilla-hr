"""Build and send the registration. The only outbound surface of this feature."""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import timedelta

import requests
from django.conf import settings
from django.utils import timezone

from base.registration.schema import (
    ALLOWED_KEYS,
    CHAT_PATH,
    CHAT_TIMEOUT,
    FINAL_STATUS,
    MAX_ATTEMPTS_BEFORE_REJECT,
    MAX_PAYLOAD_BYTES,
    PERMANENT_STATUS,
    REGISTRATION_PATH,
    REQUEST_TIMEOUT,
    RETRY_MINUTES,
    SCHEMA_VERSION,
    SUPPORT_PATH,
    SUPPORT_TIMEOUT,
)
from base.telemetry.schema import telemetry_url
from horilla import __version__ as HORILLA_VERSION

logger = logging.getLogger(__name__)


def _in_test_run() -> bool:
    return "test" in sys.argv


def skip_reason() -> str:
    """Why registration does not apply here, or "" when it does.

    Automated installs must neither see the step nor create leads: test runs, CI, Horilla's own
    hosted editions (Horilla already knows those customers), and an operator who switched the
    feature off. DEBUG does NOT skip it: most self-hosted installations keep the DEBUG=True of
    the example settings, and a developer who does not want the step sets HORILLA_REGISTRATION=False.
    """
    if not getattr(settings, "HORILLA_REGISTRATION", True):
        return "disabled by the operator"
    if _in_test_run():
        return "test run"
    if os.environ.get("CI"):
        return "continuous integration"
    if getattr(settings, "HORILLA_EDITION", "community") != "community":
        return "not the community edition"
    return ""


def applies() -> bool:
    return not skip_reason()


def delete_allowed() -> bool:
    """Whether administrators get the self-service "Delete my registration" button."""
    return bool(getattr(settings, "HORILLA_REGISTRATION_ALLOW_DELETE", False))


def mark_required() -> None:
    """An installation created through the setup wizard must register before it is used."""
    if not applies():
        return
    from base.registration.models import InstallRegistration

    row = InstallRegistration.load()
    if not row.required:
        row.required = True
        row.save(update_fields=["required"])


def _request_url() -> str:
    override = getattr(settings, "HORILLA_REGISTRATION_URL", "") or ""
    if override.startswith("https://"):
        return override
    return telemetry_url(REGISTRATION_PATH)


def build_payload(row) -> dict:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "installation_id": str(row.installation_id),
        "notice_version": row.notice_version,
        "full_name": row.full_name,
        "email": row.email,
        "phone": row.phone,
        "company_name": row.company_name,
        "country": row.country,
        "company_size": row.company_size,
        "usage": row.usage,
        "contact_ok": bool(row.contact_ok),
        "horilla_version": HORILLA_VERSION,
        "edition": getattr(settings, "HORILLA_EDITION", "community"),
        "accepted_on": row.accepted_at.date().isoformat() if row.accepted_at else "",
    }
    return _checked(payload)


def _checked(payload: dict) -> dict:
    """Refuse to send anything outside the contract. A breach is a bug, so it is loud."""
    extra = set(payload) - ALLOWED_KEYS
    if extra:
        raise RuntimeError(
            f"registration payload has keys outside the allowlist: {sorted(extra)}"
        )
    if len(json.dumps(payload).encode()) > MAX_PAYLOAD_BYTES:
        raise RuntimeError("registration payload is larger than the limit")
    return payload


def _post(url: str, payload: dict, token: str = ""):
    return requests.post(
        url,
        json=payload,
        headers={"X-Horilla-Deletion-Token": token},
        timeout=REQUEST_TIMEOUT,
        allow_redirects=False,
        verify=True,
    )


def _back_off(row) -> None:
    step = RETRY_MINUTES[min(row.attempts - 1, len(RETRY_MINUTES) - 1)]
    row.next_attempt_at = timezone.now() + timedelta(minutes=step)


STATE_FIELDS = (
    "status",
    "attempts",
    "last_attempt_at",
    "next_attempt_at",
    "sent_at",
    "last_error",
)


def _save_state(row) -> bool:
    """Write only the sending state, and only while this is still the same registration.

    A send runs in the background and can finish after the administrator deleted the registration.
    Saving the whole row then would write the erased details back, so this updates just the state
    columns and matches on the installation ID, which a deletion replaces: after one, it changes
    nothing.
    """
    from base.registration.models import InstallRegistration

    return bool(
        InstallRegistration.objects.filter(
            pk=row.pk, installation_id=row.installation_id
        ).update(**{name: getattr(row, name) for name in STATE_FIELDS})
    )


def _finish(row, caller) -> None:
    """Store the outcome, and show it on the object the caller handed in."""
    _save_state(row)
    for name in STATE_FIELDS:
        setattr(caller, name, getattr(row, name))


def send_registration(row=None) -> bool:
    """Send the stored registration once. Failure never raises and never blocks setup."""
    from base.registration.models import InstallRegistration

    caller = row = row or InstallRegistration.load(create=False)
    if row is None or not applies():
        return False
    # Work from what is stored now, not from a copy that may be stale: the registration may have
    # been deleted or replaced since this send was queued.
    fresh = InstallRegistration.objects.filter(pk=row.pk).first()
    if (
        fresh is None
        or fresh.installation_id != row.installation_id
        or not fresh.is_complete
        or fresh.status == "sent"
    ):
        return False
    row = fresh
    # Outside the network try/except: an allowlist breach must not look like a flaky network.
    payload = build_payload(row)
    row.attempts += 1
    row.last_attempt_at = timezone.now()
    _save_state(row)  # "a send is in flight" is on record before the request goes out
    try:
        status = _post(_request_url(), payload, row.deletion_token).status_code
    except Exception:
        logger.info("registration not sent (network)")
        row.last_error = "network"
        _back_off(row)
        _finish(row, caller)
        return False
    if (
        200 <= status < 300
    ):  # a redirect or a captive-portal page is not the collector saying yes
        row.status, row.sent_at, row.last_error, row.next_attempt_at = (
            "sent",
            timezone.now(),
            "",
            None,
        )
        _finish(row, caller)
        return True
    row.last_error = f"server answered {status}"
    # Data the server refuses is final. A 401/403/404/410 can just as well be a bad deploy or a
    # misrouted proxy on the collector's side, so those are retried (slowly) before giving up.
    if status in FINAL_STATUS or (
        status in PERMANENT_STATUS and row.attempts >= MAX_ATTEMPTS_BEFORE_REJECT
    ):
        row.status, row.next_attempt_at = "rejected", None
    else:
        _back_off(row)
    _finish(row, caller)
    return False


def erase_remote(row) -> bool:
    """Ask Horilla to delete the stored registration. True when it is gone (or never arrived)."""
    # Only when no send was ever attempted is there nothing at Horilla to erase. A registration that
    # was edited after it was sent is "pending" again here, yet Horilla still holds the old copy.
    if row.sent_at is None and row.attempts == 0:
        return True
    try:
        response = requests.delete(
            _request_url(),
            headers={
                "X-Horilla-Installation-Id": str(row.installation_id),
                "X-Horilla-Deletion-Token": row.deletion_token,
            },
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
            verify=True,
        )
    except Exception:
        logger.info("registration erasure not sent (network)")
        return False
    if response.status_code == 204:
        return True
    if response.status_code == 404:
        # "No such registration" counts as gone only when the collector itself says so; any other 404
        # (a misrouted proxy, a deploy in progress) must not make this installation forget its token.
        try:
            return response.json().get("error") == "not_found"
        except Exception:
            return False
    return False


def _support_url() -> str:
    """Where messages go: the same collector as the registration (a staging address keeps both together)."""
    override = getattr(settings, "HORILLA_REGISTRATION_URL", "") or ""
    if override.startswith("https://"):
        return override.rsplit("/v1/", 1)[0] + SUPPORT_PATH
    return telemetry_url(SUPPORT_PATH)


def _origin_url(path: str) -> str:
    """A path on the same collector the registration goes to (a staging address keeps them together)."""
    override = getattr(settings, "HORILLA_REGISTRATION_URL", "") or ""
    if override.startswith("https://"):
        return override.rsplit("/v1/", 1)[0] + path
    return telemetry_url(path)


def chat_state(row) -> str:
    """Whether this installation can chat: inactive, unregistered, unsent or ready."""
    if not applies():
        return "inactive"
    if row is None or not row.is_complete:
        return "unregistered"
    if row.status != "sent":
        return "unsent"
    return "ready"


def _chat_call(row, method: str, *, params=None, body=None):
    """One call to the chat endpoint: (HTTP status, parsed JSON or {}), or (0, {}) when Horilla is unreachable."""
    try:
        response = requests.request(
            method,
            _origin_url(CHAT_PATH),
            params=params,
            json=body,
            headers={
                "X-Horilla-Installation-Id": str(row.installation_id),
                "X-Horilla-Deletion-Token": row.deletion_token,
            },
            timeout=CHAT_TIMEOUT,
            allow_redirects=False,
            verify=True,
            stream=True,
        )
        raw = response.raw.read(CHAT_MAX_BYTES + 1, decode_content=True)
    except Exception:
        logger.info("chat not reached (network)")
        return 0, {}
    finally:
        try:
            response.close()
        except Exception:
            pass
    if len(raw) > CHAT_MAX_BYTES:
        return (
            response.status_code,
            {},
        )  # far more than a conversation can be: treated as no answer
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        data = {}
    return response.status_code, data if isinstance(data, dict) else {}


CHAT_MAX_BYTES = 256 * 1024
CHAT_MAX_MESSAGES = 200
_CHAT_ERRORS = {"not_registered", "email_not_confirmed", "wrong_token", "too_many"}


def _chat_error(status: int, data: dict) -> str:
    if status == 0:
        return "network"
    error = str(data.get("error", ""))
    return error if error in _CHAT_ERRORS else "server"


def chat_fetch(row, after: int = 0) -> dict:
    """The conversation so far. {"ok": True, "messages": [...]} or {"ok": False, "error": code}."""
    state = chat_state(row)
    if state != "ready":
        return {
            "ok": False,
            "error": {
                "inactive": "not_active",
                "unregistered": "not_registered",
                "unsent": "not_sent",
            }[state],
        }
    status, data = _chat_call(row, "GET", params={"after": int(after)})
    if status == 200 and isinstance(data.get("messages"), list):
        # Only the latest, and only well-formed items: a broken or hostile answer cannot break the window.
        return {
            "ok": True,
            "messages": [
                m for m in data["messages"][-CHAT_MAX_MESSAGES:] if isinstance(m, dict)
            ],
        }
    return {"ok": False, "error": _chat_error(status, data)}


def chat_send(row, text: str) -> dict:
    """Say something to the team. {"ok": True} or {"ok": False, "error": code}."""
    state = chat_state(row)
    if state != "ready":
        return {
            "ok": False,
            "error": {
                "inactive": "not_active",
                "unregistered": "not_registered",
                "unsent": "not_sent",
            }[state],
        }
    status, data = _chat_call(
        row, "POST", body={"schema_version": SCHEMA_VERSION, "body": text}
    )
    if status == 202:
        return {"ok": True}
    return {"ok": False, "error": _chat_error(status, data)}


def send_support(row, topic: str, subject: str, message: str) -> dict:
    """Send one message to Horilla. Returns {"ok": True, "reference": "HS-000123"} or {"ok": False, "error": code}.

    Codes: not_active, not_registered (nothing at Horilla to prove who we are), not_sent (the registration has
    not reached Horilla yet), email_not_confirmed, wrong_token, too_many, network, server. A message is never
    queued: the person is waiting for an answer, so a failure is shown at once and they can try again.
    """
    if not applies():
        return {"ok": False, "error": "not_active"}
    if row is None or not row.is_complete:
        return {"ok": False, "error": "not_registered"}
    if row.status != "sent":
        return {"ok": False, "error": "not_sent"}
    body = {
        "schema_version": SCHEMA_VERSION,
        "topic": topic,
        "subject": subject,
        "message": message,
        "horilla_version": HORILLA_VERSION,
    }
    try:
        response = requests.post(
            _support_url(),
            json=body,
            headers={
                "X-Horilla-Installation-Id": str(row.installation_id),
                "X-Horilla-Deletion-Token": row.deletion_token,
            },
            timeout=SUPPORT_TIMEOUT,
            allow_redirects=False,
            verify=True,
        )
    except Exception:
        logger.info("support message not sent (network)")
        return {"ok": False, "error": "network"}
    if response.status_code == 202:
        try:
            return {
                "ok": True,
                "reference": str(response.json().get("reference", ""))[:20],
            }
        except ValueError:
            return {"ok": True, "reference": ""}
    try:
        error = str(response.json().get("error", ""))
    except ValueError:
        error = ""
    known = {"not_registered", "email_not_confirmed", "wrong_token", "too_many"}
    return {"ok": False, "error": error if error in known else "server"}


def retry_due() -> bool:
    """Scheduler hook: send a registration that is pending and whose back-off has passed."""
    from base.registration.models import InstallRegistration

    row = InstallRegistration.load(create=False)
    if row is None or row.status != "pending" or not row.is_complete:
        return False
    if row.next_attempt_at and row.next_attempt_at > timezone.now():
        return False
    return send_registration(row)


def send_in_background() -> None:
    """Try right away without holding the request open. The scheduler retries on failure."""

    def run():
        try:
            send_registration()
        except Exception:
            logger.error("registration send aborted", exc_info=True)
        finally:
            from django.db import connection

            connection.close()  # a thread's own database connection is not returned by itself

    threading.Thread(target=run, name="horilla-registration", daemon=True).start()
