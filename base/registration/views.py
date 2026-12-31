from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_GET, require_POST

from base.models import Company
from base.registration import client
from base.registration.forms import ChatForm, RegistrationForm, SupportForm
from base.registration.models import InstallRegistration, SupportMessage
from base.registration.schema import NOTICE_VERSION, PRIVACY_POLICY_URL
from horilla.decorators import hx_request_required, login_required, superuser_required

SHARED_ITEMS = [
    _("Your name and work email, and a phone number if you add one"),
    _("Company name, country and a size range"),
    _("How you plan to use Horilla"),
    _("The Horilla version and edition, and a random ID for this installation"),
]
NEVER_ITEMS = [
    _("Employee records, payroll, leave or any other HR data"),
    _("Passwords, keys or settings of this installation"),
    _("Your IP address (it is not stored)"),
]


def _prefill(request) -> dict:
    """Details already entered during setup, so the form starts filled in."""
    initial = {}
    try:
        employee = request.user.employee_get
        initial["full_name"] = employee.get_full_name()
        initial["email"] = employee.email or request.user.email
        initial["phone"] = employee.phone or ""
    except Exception:
        initial["email"] = getattr(request.user, "email", "") or ""
    company = Company.objects.first()
    if company:
        initial["company_name"] = company.company
        initial["country"] = company.country or ""
    return initial


def _notice_url() -> str:
    url = getattr(settings, "HORILLA_REGISTRATION_NOTICE_URL", "") or ""
    return url if url.startswith("https://") else PRIVACY_POLICY_URL


def _context(form, row):
    return {
        "delete_allowed": client.delete_allowed(),
        "form": form,
        "row": row,
        "shared_items": SHARED_ITEMS,
        "never_items": NEVER_ITEMS,
        "notice_version": NOTICE_VERSION,
        "registration_notice_url": _notice_url(),
    }


def _save(request, form, row) -> None:
    row.record(form.cleaned_data, request.user)
    client.send_in_background()


@superuser_required
@hx_request_required
def registration_wizard_view(request):
    """The last step of the setup wizard (shown in the wizard card)."""
    if not client.applies():
        response = HttpResponse(status=204)
        response["HX-Redirect"] = "/"
        return response
    row = InstallRegistration.load()
    if request.method == "POST":
        form = RegistrationForm(request.POST, instance=row)
        if form.is_valid():
            _save(request, form, row)
            response = HttpResponse(status=204)
            response["HX-Redirect"] = "/"
            return response
    else:
        client.mark_required()
        form = RegistrationForm(instance=row, initial=_prefill(request))
    return render(
        request, "initialize_database/horilla_register.html", _context(form, row)
    )


@login_required
@superuser_required
def registration_delete_view(request):
    """Delete the registration at Horilla, then forget it here. Only when Horilla confirmed."""
    if request.method != "POST" or not client.delete_allowed():
        return redirect("registration-page")
    row = InstallRegistration.load()
    if client.erase_remote(row):
        row.forget()
        messages.success(request, _("Your registration was deleted."))
    else:
        messages.error(
            request,
            _(
                "Horilla could not be reached, so nothing was deleted. Please try again later."
            ),
        )
    return redirect("registration-page")


@login_required
@superuser_required
def registration_page_view(request):
    """The same form as a page: the gate target, the reminder link and the Settings entry.

    Where registration does not apply (switched off, a hosted edition) nothing would ever be sent,
    so the page says so without the form, and a posted form is refused instead of stored.
    """
    skip_reason = client.skip_reason()
    if request.method == "POST" and skip_reason:
        messages.info(
            request, _("Registration is not active here, so nothing was saved.")
        )
        return redirect("registration-page")
    row = InstallRegistration.load()
    if request.method == "POST":
        form = RegistrationForm(request.POST, instance=row)
        if form.is_valid():
            _save(request, form, row)
            messages.success(request, _("Thank you. Your registration was saved."))
            return redirect("registration-page")
    else:
        form = RegistrationForm(instance=row, initial=_prefill(request))
    context = _context(form, row)
    context["skip_reason"] = skip_reason
    return render(request, "base/registration/page.html", context)


from base.registration.schema import CHAT_MAX_BODY as CHAT_MAX_BODY_LIMIT  # noqa: E402

SUPPORT_ERRORS = {
    "not_active": _("Support messages are not available on this installation."),
    "not_registered": _(
        "Register this installation first, so Horilla knows who to reply to."
    ),
    "not_sent": _(
        "Your registration has not reached Horilla yet. Messages can be sent as soon as it has."
    ),
    "email_not_confirmed": _(
        "Please confirm your email first. Horilla sent a confirmation link to the address you registered."
    ),
    "wrong_token": _(
        "Horilla could not verify this installation. Please save your registration again and retry."
    ),
    "too_many": _(
        "You have sent several messages today. Please wait a day, or reply to the email you receive."
    ),
    "network": _(
        "Horilla could not be reached. Nothing was sent. Please try again in a moment."
    ),
    "server": _(
        "Horilla could not take your message right now. Nothing was sent. Please try again later."
    ),
}


@login_required
@superuser_required
def support_page_view(request):
    """Support: a message that becomes a helpdesk ticket, answered by email."""
    row = InstallRegistration.load(create=False)
    state = "ready"
    if not client.applies():
        state = "inactive"
    elif row is None or not row.is_complete:
        state = "unregistered"
    elif row.status != "sent":
        state = "unsent"
    form = SupportForm(request.POST or None)
    if request.method == "POST" and state == "ready" and form.is_valid():
        data = form.cleaned_data
        result = client.send_support(
            row, data["topic"], data["subject"], data["message"]
        )
        if result["ok"]:
            SupportMessage.objects.create(
                reference=result["reference"] or "sent",
                topic=data["topic"],
                subject=data["subject"],
                sent_by=request.user.get_username()[:150],
            )
            messages.success(
                request,
                _("Message sent. Reference %(ref)s. The team replies to %(email)s.")
                % {"ref": result["reference"] or "", "email": row.email},
            )
            return redirect("support-page")
        form.add_error(
            None, SUPPORT_ERRORS.get(result["error"], SUPPORT_ERRORS["server"])
        )
    return render(
        request,
        "base/registration/support.html",
        {
            "form": form,
            "row": row,
            "state": state,
            "skip_reason": client.skip_reason(),
            "history": SupportMessage.objects.all()[:10],
        },
    )


CHAT_ERRORS = {
    "not_active": _("Chat is not available on this installation."),
    "not_registered": _(
        "Register this installation first, so Horilla knows who it is talking to."
    ),
    "not_sent": _(
        "Your registration has not reached Horilla yet. You can chat as soon as it has."
    ),
    "email_not_confirmed": _(
        "Please confirm your email first. Horilla sent a confirmation link to the address you registered."
    ),
    "wrong_token": _(
        "Horilla could not verify this installation. Please save your registration again."
    ),
    "too_many": _(
        "That was a lot of messages. Please wait a little before writing again."
    ),
    "network": _("Horilla could not be reached. Nothing was sent."),
    "server": _("Horilla could not take your message right now. Please try again."),
}
# Problems that need the person to do something, and so are worth showing; the rest are shown as a short note.
CHAT_BLOCKING = {
    "not_active",
    "not_registered",
    "not_sent",
    "email_not_confirmed",
    "wrong_token",
}


def _chat_context(row, error=None, fetch=None):
    """What the chat window shows: the messages, plus a notice when something is wrong."""
    result = fetch if fetch is not None else client.chat_fetch(row)
    messages = []
    if result["ok"]:
        for item in result["messages"]:
            try:
                at = parse_datetime(str(item.get("at", "")))
            except ValueError:
                at = None
            messages.append(
                {
                    "mine": item.get("from") == "me",
                    "bot": bool(item.get("bot")),
                    "author": str(item.get("author", ""))[:80],
                    "body": str(item.get("body", ""))[:2000],
                    "at": at,
                }
            )
    elif error is None:
        error = result["error"]
    return {
        "messages": messages,
        "error": CHAT_ERRORS.get(error) if error else "",
        "blocking": bool(error and error in CHAT_BLOCKING),
        "poll_seconds": client_poll_seconds(),
    }


def client_poll_seconds() -> int:
    from base.registration.schema import CHAT_POLL_SECONDS

    return CHAT_POLL_SECONDS


@login_required
@superuser_required
@require_GET
def chat_panel_view(request):
    """The chat window, loaded into the page when the administrator opens it."""
    row = InstallRegistration.load(create=False)
    context = _chat_context(row)
    context.update({"row": row, "max_body": CHAT_MAX_BODY_LIMIT})
    return render(request, "base/registration/chat_panel.html", context)


@login_required
@superuser_required
@require_GET
def chat_messages_view(request):
    """The conversation, asked for every few seconds while the window is open. A failed poll changes nothing."""
    row = InstallRegistration.load(create=False)
    result = client.chat_fetch(row)
    if not result["ok"] and result["error"] in ("network", "server", "too_many"):
        return HttpResponse(
            status=204
        )  # keep what is on screen; the next poll tries again
    return render(
        request,
        "base/registration/chat_messages.html",
        _chat_context(row, fetch=result),
    )


@login_required
@superuser_required
@require_POST
def chat_send_view(request):
    """One message from the administrator, then the conversation as it now stands."""
    row = InstallRegistration.load(create=False)
    form = ChatForm(request.POST)
    error = None
    if not form.is_valid():
        notice = _("Write a message of up to %(n)s characters.") % {
            "n": CHAT_MAX_BODY_LIMIT
        }
    else:
        notice = ""
        sent = client.chat_send(row, form.cleaned_data["body"])
        error = None if sent["ok"] else sent["error"]
    context = _chat_context(row, error=error)
    if notice:
        context["error"] = notice
    return render(request, "base/registration/chat_messages.html", context)
