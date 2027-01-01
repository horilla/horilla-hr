"""
The Face Detection settings page (Settings > Attendance): the company's face policy, the registration requests
waiting for a decision, and every employee's registration, with the per-employee face and web check-in settings.

The rules themselves live in ``facedetection.services``; this module only collects the choices and shows them.
Only users with ``facedetection.change_facedetection`` reach it.
"""

from urllib.parse import urlencode

from django import forms
from django.apps import apps
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from base.methods import get_session_company
from horilla.company_scope import companies_to_choose, may_write_company
from horilla.decorators import login_required, permission_required

PERMISSION = "facedetection.change_facedetection"
PAGE_SIZE = 25


def _installed():
    if not apps.is_installed("facedetection"):
        raise Http404


def _company(request):
    """The company being managed: the one selected, else the signed-in user's own, or the
    first one they may manage when their own is not among them."""
    company = get_session_company(request)
    if company is None:
        employee = getattr(request.user, "employee_get", None)
        company = employee.get_company() if employee else None
        if not may_write_company(request.user, company):
            company = companies_to_choose(request.user).order_by("pk").first()
    return company


def _actor(request):
    return getattr(request.user, "employee_get", None)


def policy_form_class():
    from facedetection.models import FaceDetection

    class PolicyForm(forms.ModelForm):
        class Meta:
            model = FaceDetection
            fields = [
                "start",
                "require_authorization",
                "authorization_method",
                "approval_channel",
                "authorize_with_password",
                "authorize_with_face",
                "verify_privileged",
                "block_web_checkin",
                "require_side_face",
                "max_failed_attempts",
            ]

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.fields["authorization_method"].widget.attrs.update(
                {"class": "oh-select w-100"}
            )
            self.fields["approval_channel"].widget.attrs.update(
                {"class": "oh-select w-100"}
            )
            self.fields["approval_channel"].required = False
            self.fields["max_failed_attempts"].widget.attrs.update(
                {"class": "oh-input w-100", "min": 1, "max": 20}
            )
            self.fields["max_failed_attempts"].min_value = 1

        def clean_approval_channel(self):
            return (
                self.cleaned_data.get("approval_channel")
                or self.instance.approval_channel
                or FaceDetection.CHANNEL_BOTH
            )

        def clean_max_failed_attempts(self):
            value = self.cleaned_data["max_failed_attempts"]
            if not 1 <= value <= 20:
                raise forms.ValidationError(_("Enter A Number Between 1 And 20."))
            return value

    return PolicyForm


@login_required
@permission_required(PERMISSION)
def face_detection_settings_view(request):
    """Policy, pending requests and the employee table."""
    _installed()
    from employee.models import Employee
    from facedetection import services
    from facedetection.models import (
        EmployeeFacePolicy,
        FaceDetection,
        FaceRegistrationRequest,
    )

    company = _company(request)
    policy = FaceDetection.objects.filter(company_id=company).first() or FaceDetection(
        company_id=company
    )
    form = policy_form_class()(instance=policy)
    from facedetection.engine import requirements_report

    requirements = requirements_report()

    people = (
        Employee.objects.entire()
        .filter(is_active=True, employee_work_info__company_id=company)
        .select_related(
            "employee_work_info",
            "face_detection",
            "face_policy",
            "face_detection__authorized_by",
        )
        .order_by("employee_first_name", "employee_last_name", "id")
    )
    pending = FaceRegistrationRequest.objects.filter(
        status=FaceRegistrationRequest.REQUESTED,
        employee_id__employee_work_info__company_id=company,
    ).select_related("employee_id")
    has_face = Q(face_detection__embedding__isnull=False)
    total = people.count()
    registered = people.filter(
        has_face, face_detection__needs_reregistration=False
    ).count()
    stats = {
        "total": total,
        "registered": registered,
        "pending": pending.count(),
        "not_registered": total - people.filter(has_face).count(),
        "reregistration": people.filter(
            has_face, face_detection__needs_reregistration=True
        ).count(),
    }

    search = (request.GET.get("q") or "").strip()
    if search:
        people = people.filter(
            Q(employee_first_name__icontains=search)
            | Q(employee_last_name__icontains=search)
            | Q(badge_id__icontains=search)
        )
    chosen = request.GET.get("status") or ""
    narrowed = {
        "registered": lambda found: found.filter(
            has_face, face_detection__needs_reregistration=False
        ),
        "not_registered": lambda found: found.exclude(has_face),
        "reregistration": lambda found: found.filter(
            has_face, face_detection__needs_reregistration=True
        ),
        "requested": lambda found: found.filter(pk__in=pending.values("employee_id")),
    }
    if chosen in narrowed:
        people = narrowed[chosen](people)
    else:
        chosen = ""
    rows = []
    page = Paginator(people, PAGE_SIZE).get_page(request.GET.get("page"))
    for employee in page:
        state = services.registration_status(employee)
        face = getattr(employee, "face_detection", None)
        own = getattr(employee, "face_policy", None)
        rows.append(
            {
                "employee": employee,
                "department": getattr(
                    getattr(employee, "employee_work_info", None), "department_id", None
                ),
                "status": state,
                "status_label": services.STATUS_LABELS[state],
                "has_face": face is not None,
                "face_valid": services.template_valid(face),
                "registered_at": face.registered_at if face else None,
                "authorized_by": face.authorized_by if face else None,
                "face_mode": own.face_mode if own else EmployeeFacePolicy.INHERIT,
                "web_checkin": own.web_checkin if own else EmployeeFacePolicy.INHERIT,
                "bypass": services.bypass_active(employee),
                "required": services.face_required_for(employee),
                "web_blocked": services.web_checkin_blocked(employee),
            }
        )
    kept = {name: value for name, value in (("q", search), ("status", chosen)) if value}
    return render(
        request,
        "attendance/settings/face_detection.html",
        {
            "form": form,
            "policy": policy,
            "rows": rows,
            "page": page,
            "search": search,
            "status_filter": chosen,
            "query": urlencode(kept),
            "stats": stats,
            "status_labels": services.STATUS_LABELS,
            "face_choices": EmployeeFacePolicy.FACE_CHOICES,
            "web_choices": EmployeeFacePolicy.WEB_CHOICES,
            "models_ready": _models_ready(),
            "requirements": requirements,
            "missing": [item for item in requirements if not item["ok"]],
            "unregistered_privileged": (
                services.unregistered_privileged(company) if company else 0
            ),
        },
    )


def _models_ready():
    from facedetection.engine import models_installed

    return models_installed()


@require_POST
@login_required
@permission_required(PERMISSION)
def face_detection_policy_save(request):
    """
    Save the company policy, refusing a change that would lock the administrators out. The page saves each
    switch as it is changed (an AJAX call, answered in JSON); a plain form post still redirects.
    """
    _installed()
    from facedetection import services
    from facedetection.models import FaceDetection

    ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def finish(ok=True):
        if (
            ajax
        ):  # the page shows the Django message itself, through Horilla's reload-messages button
            return JsonResponse({"ok": ok}, status=200 if ok else 400)
        return redirect("face-detection-settings")

    company = _company(request)
    policy = FaceDetection.objects.filter(company_id=company).first() or FaceDetection(
        company_id=company
    )
    was_verifying = policy.verify_privileged
    form = policy_form_class()(request.POST, instance=policy)
    if not form.is_valid():
        messages.error(
            request,
            _("The Face Detection Settings Were Not Saved: %(errors)s")
            % {"errors": form.errors.as_text()},
        )
        return finish(False)
    chosen = form.save(commit=False)
    if (
        chosen.require_authorization
        and chosen.authorization_method == FaceDetection.ASSISTED
        and not (chosen.authorize_with_password or chosen.authorize_with_face)
    ):
        messages.error(
            request,
            _("Turn On At Least One Way For A Manager To Authorize, Password Or Face."),
        )
        return finish(False)
    actor = _actor(request)
    if chosen.verify_privileged and not was_verifying and chosen.start:
        face = getattr(actor, "face_detection", None) if actor else None
        if not services.template_valid(face):
            messages.error(
                request,
                _(
                    "Register Your Own Face First. Admins And Managers Cannot Be Asked To Verify Until You Have, Or You Could Lock Yourself Out."
                ),
            )
            return finish(False)
    chosen.company_id = company
    chosen.save()
    if actor is not None:
        services.log(
            actor,
            "policy_changed",
            actor=actor,
            channel="web",
            **{name: form.cleaned_data[name] for name in form.fields},
        )
    missing = (
        services.unregistered_privileged(company)
        if company and chosen.verify_privileged
        else 0
    )
    if missing:
        messages.warning(
            request,
            _(
                "%(count)s Admins Or Managers Have Not Registered Their Face Yet. Ask Them To Register Before Their Next Punch."
            )
            % {"count": missing},
        )
    if chosen.start:
        from facedetection import engine

        if engine.models_installed():
            engine.start_in_background()
    messages.success(request, _("Face Detection Settings Saved."))
    return finish()


def _employee_in_company(request, pk):
    from employee.models import Employee

    company = _company(request)
    return get_object_or_404(
        Employee.objects.entire(), pk=pk, employee_work_info__company_id=company
    )


def _refuse_own(request, employee, change):
    """
    Whether to refuse a change that makes face verification easier for the caller. Somebody
    else decides that; a superuser may, and it is recorded.
    """
    from horilla.own_request import decide

    if decide(request.user, employee, change):
        return False
    messages.error(
        request, _("You Cannot Change The Face Verification Rules For Yourself.")
    )
    return True


@require_POST
@login_required
@permission_required(PERMISSION)
def face_employee_set(request, pk):
    """Set one employee's face requirement and web check-in, from their row."""
    _installed()
    from facedetection import services
    from facedetection.models import EmployeeFacePolicy

    employee = _employee_in_company(request, pk)
    if _refuse_own(request, employee, "face verification rules changed"):
        return redirect("face-detection-settings")
    policy, _created = EmployeeFacePolicy.objects.get_or_create(employee_id=employee)
    face_mode, web_checkin = request.POST.get("face_mode"), request.POST.get(
        "web_checkin"
    )
    if face_mode in dict(EmployeeFacePolicy.FACE_CHOICES):
        policy.face_mode = face_mode
    if web_checkin in dict(EmployeeFacePolicy.WEB_CHOICES):
        policy.web_checkin = web_checkin
    policy.save()
    services.log(
        employee,
        "employee_policy",
        actor=_actor(request),
        channel="web",
        face_mode=policy.face_mode,
        web_checkin=policy.web_checkin,
    )
    messages.success(request, _("Saved For %(name)s.") % {"name": employee})
    return redirect("face-detection-settings")


@require_POST
@login_required
@permission_required(PERMISSION)
def face_employee_action(request, pk):
    """Reset, flag, or give a temporary bypass to one employee."""
    _installed()
    from facedetection import services

    employee = _employee_in_company(request, pk)
    actor = _actor(request)
    action = request.POST.get("action")
    if action == "revoke":
        services.revoke(actor, employee)
        messages.success(
            request, _("%(name)s's Face Was Removed.") % {"name": employee}
        )
    elif action == "flag":
        services.revoke(actor, employee, flag_only=True)
        messages.success(
            request, _("%(name)s Must Register Their Face Again.") % {"name": employee}
        )
    elif action == "bypass" and _refuse_own(
        request, employee, "bypass of the face check granted"
    ):
        pass
    elif action == "bypass":
        services.grant_bypass(actor, employee)
        messages.success(
            request,
            _("%(name)s May Punch Without A Face Check For 24 Hours.")
            % {"name": employee},
        )
    elif action == "clear_bypass":
        services.clear_bypass(actor, employee)
        messages.success(
            request, _("The Bypass For %(name)s Was Removed.") % {"name": employee}
        )
    else:
        messages.error(request, _("Unknown Action."))
    return redirect("face-detection-settings")


@require_POST
@login_required
@permission_required(PERMISSION)
def face_request_decide(request, pk):
    """Approve or reject a registration request."""
    _installed()
    from facedetection import services
    from facedetection.models import FaceRegistrationRequest

    item = get_object_or_404(FaceRegistrationRequest, pk=pk)
    approve = request.POST.get("approve") == "1"
    try:
        services.decide_request(_actor(request), item, approve, channel=services.WEB)
    except services.FaceError as error:
        messages.error(request, error.message)
    else:
        messages.success(
            request,
            (
                _("The Request Was Approved.")
                if approve
                else _("The Request Was Rejected.")
            ),
        )
    return redirect("face-detection-settings")


def _can_approve(request):
    """Admins and managers, while face detection and registration approval are on for the company."""
    from facedetection import services

    actor = _actor(request)
    return (
        actor is not None
        and services.approvals_enabled(actor)
        and (services.is_admin(actor) or services.is_manager(actor))
    )


@login_required
def face_registrations_view(request):
    """The registrations waiting for the signed-in manager or admin, and the latest decisions."""
    _installed()
    from facedetection import services

    actor = _actor(request)
    if not _can_approve(request):
        messages.error(request, _("You Do Not Have Access To Face Registrations."))
        return redirect("/")
    search = request.GET.get("q", "").strip()
    kind = request.GET.get("type", "")
    decision = request.GET.get("decision", "")
    pending = (
        []
        if kind == "scan"
        else list(
            services.search_employee(services.pending_requests_for(actor), search)
        )
    )
    scans = (
        []
        if kind == "request"
        else list(services.search_employee(services.held_scans_for(actor), search))
    )
    return render(
        request,
        "attendance/face_registrations.html",
        {
            "pending": pending,
            "scans": scans,
            "waiting_count": len(pending) + len(scans),
            "decided": services.decided_requests_for(
                actor, search=search, decision=decision
            ),
            "search": search,
            "kind": kind,
            "decision": decision,
            "tab": request.GET.get("tab", ""),
            "filtered": bool(search or kind or decision),
            "filter_count": bool(kind) + bool(decision),
            "web_allowed": services.approval_allowed(actor, services.WEB),
            "policy": services.company_policy(actor),
        },
    )


@login_required
def face_request_photo(request, pk):
    """The face photo a request carries, only for the manager or admin who may decide it."""
    _installed()
    from django.http import FileResponse

    from facedetection import services
    from facedetection.models import FaceRegistrationRequest

    if not _can_approve(request):
        raise Http404
    item = get_object_or_404(FaceRegistrationRequest, pk=pk)
    image = services.submitted_photo(_actor(request), item)
    if image is None:
        raise Http404
    response = FileResponse(image.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    return response


@require_POST
@login_required
def face_scan_decide(request, pk):
    """Approve or reject a scan an employee took on their phone and that is waiting for verification."""
    _installed()
    from facedetection import services
    from facedetection.models import FaceRegistrationRequest

    if not _can_approve(request):
        raise Http404
    held = get_object_or_404(FaceRegistrationRequest, pk=pk)
    approve = request.POST.get("approve") == "1"
    try:
        services.decide_scan(_actor(request), held, approve, channel=services.WEB)
    except services.FaceError as error:
        messages.error(request, error.message)
    else:
        messages.success(
            request,
            _("The Face Was Registered.") if approve else _("The Scan Was Rejected."),
        )
    return redirect("face-registrations")


@require_POST
@login_required
def face_registrations_bulk(request):
    """Approve or reject every selected waiting registration and scan in one go."""
    _installed()
    from facedetection import services

    if not _can_approve(request):
        raise Http404
    ids = [int(value) for value in request.POST.getlist("ids") if value.isdigit()]
    approve = request.POST.get("approve") == "1"
    if not ids:
        messages.warning(request, _("Select At Least One Registration First."))
        return redirect("face-registrations")
    done, failed, error = services.decide_many(
        _actor(request), ids, approve, channel=services.WEB
    )
    if done:
        text = (
            _("%(count)s Registrations Approved.")
            if approve
            else _("%(count)s Registrations Rejected.")
        )
        messages.success(request, text % {"count": done})
    if failed:
        messages.error(
            request,
            _("%(count)s Could Not Be Decided: %(error)s")
            % {"count": failed, "error": error},
        )
    if not done and not failed:
        messages.warning(
            request, _("None Of The Selected Registrations Are Waiting Any More.")
        )
    return redirect("face-registrations")


@require_POST
@login_required
def face_registration_decide(request, pk):
    """Approve or reject a request from the Face Registrations page; the service checks the actor's authority."""
    _installed()
    from facedetection import services
    from facedetection.models import FaceRegistrationRequest

    if not _can_approve(request):
        raise Http404
    item = get_object_or_404(FaceRegistrationRequest, pk=pk)
    approve = request.POST.get("approve") == "1"
    try:
        services.decide_request(
            _actor(request),
            item,
            approve,
            note=(request.POST.get("note") or "")[:255],
            channel=services.WEB,
        )
    except services.FaceError as error:
        messages.error(request, error.message)
    else:
        messages.success(
            request,
            (
                _("The Request Was Approved.")
                if approve
                else _("The Request Was Rejected.")
            ),
        )
    return redirect("face-registrations")
