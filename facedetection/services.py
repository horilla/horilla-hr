"""
Face detection policy and the work behind it: who must verify, who may register, and the checks themselves.

The server is the only authority. The mobile app asks (``mobile_block``) and shows, but registration
(``register``) and every punch (``verify_punch``) are decided here, and every decision is written to ``FaceEvent``.
"""

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop

from horilla.rate_limit import within_limit
from horilla.upload_limits import UploadRefused

from . import crypto
from .engine import FaceEngineUnavailable, get_engine, similarity
from .models import (
    EmployeeFaceDetection,
    EmployeeFacePolicy,
    FaceChallenge,
    FaceDetection,
    FaceEvent,
    FaceRegistrationRequest,
)

logger = logging.getLogger(__name__)

# registration states, computed (see ``registration_status``)
NOT_REGISTERED = "not_registered"
REQUESTED = "requested"
IN_PROGRESS = "in_progress"
REGISTERED = "registered"
FAILED = "failed"
REREGISTRATION_REQUIRED = "reregistration_required"
STATUS_LABELS = {
    NOT_REGISTERED: _("Not Registered"),
    REQUESTED: _("Authorization Pending"),
    IN_PROGRESS: _("Registration In Progress"),
    REGISTERED: _("Registered"),
    FAILED: _("Registration Failed"),
    REREGISTRATION_REQUIRED: _("Re-Registration Required"),
}

MOBILE = "mobile"
WEB = "web"

GRANT_MINUTES = 5
PENDING_MINUTES = 30
REQUEST_DAYS = 7
APPROVAL_HOURS = 24
CHALLENGE_MINUTES = 3
LOCK_WINDOW_MINUTES = 15
MAX_FRAME_BYTES = 5 * 1024 * 1024

REQUEST_VERB = gettext_noop("%(employee)s Asked To Register Their Face.")
APPROVED_VERB = gettext_noop(
    "Your Face Registration Was Approved. Open The App To Capture Your Face."
)
APPROVED_SCAN_VERB = gettext_noop(
    "Your Face Registration Was Approved. Your Face Is Registered."
)
REJECTED_VERB = gettext_noop("Your Face Registration Request Was Rejected.")


class FaceError(Exception):
    """A refusal with a stable ``code`` the apps can act on and a message fit to show."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _setting(name, default):
    return getattr(settings, name, default)


def match_threshold():
    return _setting("HORILLA_FACE_MATCH_THRESHOLD", 0.363)


# --- who is who -----------------------------------------------------------------------------------------


def company_of(employee):
    try:
        return employee.get_company()
    except Exception:  # pylint: disable=broad-except
        return None


def company_policy(employee):
    """The company's ``FaceDetection`` row for ``employee``, or None when it has never been set."""
    company = company_of(employee)
    if company is None:
        return None
    return FaceDetection.objects.filter(company_id=company).first()


def side_face_required(employee):
    """Whether a punch needs the head turned to the side as well as a straight photo; on unless the company turned it off."""
    row = company_policy(employee)
    return True if row is None else row.require_side_face


def approvals_enabled(employee):
    """Face detection is on for the company and registrations need a manager, either way."""
    row = company_policy(employee)
    return bool(row and row.start and row.require_authorization)


def is_admin(employee):
    user = getattr(employee, "employee_user_id", None)
    return bool(
        user
        and (user.is_superuser or user.has_perm("facedetection.change_facedetection"))
    )


def is_manager(employee):
    from employee.models import EmployeeWorkInformation

    return EmployeeWorkInformation.objects.filter(
        reporting_manager_id=employee
    ).exists()


def is_privileged(employee):
    return is_admin(employee) or is_manager(employee)


def privileged_employees(company):
    """The active admins and managers of ``company``: superusers, users holding the face permission, reporting managers."""
    from django.db.models import Q

    from employee.models import Employee

    managers = Employee.objects.filter(pk__in=_manager_ids(company)).values_list(
        "pk", flat=True
    )
    admins = Employee.objects.filter(
        Q(employee_user_id__is_superuser=True)
        | Q(employee_user_id__groups__permissions__codename="change_facedetection")
        | Q(employee_user_id__user_permissions__codename="change_facedetection"),
        employee_work_info__company_id=company,
    ).values_list("pk", flat=True)
    return Employee.objects.filter(is_active=True, pk__in=set(managers) | set(admins))


def _manager_ids(company):
    from employee.models import EmployeeWorkInformation

    return EmployeeWorkInformation.objects.filter(
        company_id=company, reporting_manager_id__isnull=False
    ).values_list("reporting_manager_id", flat=True)


def unregistered_privileged(company):
    """How many admins and managers of ``company`` have no usable face yet."""
    return sum(
        1
        for employee in privileged_employees(company).select_related("face_detection")
        if not template_valid(getattr(employee, "face_detection", None))
    )


def can_authorize(actor, employee):
    """An admin of the company the employee works in, or the employee's reporting
    manager; never the employee themself."""
    from employee.cbv.accessibility import works_in_reach
    from horilla.privilege import holds_permission_over

    if actor is None or actor.pk == employee.pk:
        return False
    user = getattr(actor, "employee_user_id", None)
    if user and (
        user.is_superuser
        or (
            works_in_reach(user, employee)
            and holds_permission_over(
                user, "facedetection.change_facedetection", employee
            )
        )
    ):
        return True
    work = getattr(employee, "employee_work_info", None)
    return bool(work and work.reporting_manager_id_id == actor.pk)


def log(employee, action, actor=None, channel="", score=None, **detail):
    return FaceEvent.objects.create(
        employee_id=employee,
        action=action,
        actor=actor,
        channel=channel,
        score=score,
        detail=detail,
    )


# --- policy ---------------------------------------------------------------------------------------------


def bypass_active(employee):
    policy = getattr(employee, "face_policy", None)
    return bool(policy and policy.bypass_until and policy.bypass_until > timezone.now())


def face_required_for(employee, channel=MOBILE):
    """
    Whether this employee has to verify their face to punch from ``channel``. Only the mobile app verifies; the
    web is handled by ``web_checkin_blocked``. Order: temporary bypass, the employee's own setting, the punch
    treatment that reaches them, then the company default (admins and managers only when it says so).
    """
    from attendance.methods.punch_restrictions import resolve_treatment

    if channel != MOBILE:
        return False
    company_row = company_policy(employee)
    if company_row is None or not company_row.start:
        return False
    if bypass_active(employee):
        return False
    own = getattr(employee, "face_policy", None)
    if own is not None and own.face_mode != EmployeeFacePolicy.INHERIT:
        return own.face_mode == EmployeeFacePolicy.REQUIRED
    treatment = resolve_treatment(employee, company_of(employee))
    mode = getattr(treatment, "face_mode", "inherit")
    if mode != "inherit":
        return mode == "required"
    if is_privileged(employee):
        return company_row.verify_privileged
    return True


def web_checkin_blocked(employee):
    """True when this employee may not punch from the web: set on them, or inherited from the company."""
    if employee is None:
        return False
    own = getattr(employee, "face_policy", None)
    if own is not None and own.web_checkin != EmployeeFacePolicy.INHERIT:
        return own.web_checkin == EmployeeFacePolicy.BLOCK
    company_row = company_policy(employee)
    if company_row is None or not (company_row.start and company_row.block_web_checkin):
        return False
    return face_required_for(employee, MOBILE)


WEB_BLOCKED_MESSAGE = _(
    "Check-In From The Web Is Turned Off For You. Please Use The Mobile App."
)


def authorization_required(employee):
    row = company_policy(employee)
    return bool(row and row.start and row.require_authorization)


# --- status ---------------------------------------------------------------------------------------------


def template_valid(face):
    """A usable template. While the engine is unavailable the version cannot be compared, so it is not held against it."""
    version = _engine_version()
    return bool(
        face
        and face.embedding
        and not face.needs_reregistration
        and (not version or face.model_version == version)
    )


def _engine_version():
    try:
        return get_engine().version
    except FaceEngineUnavailable:
        return ""


def open_request(employee):
    """The registration request that is waiting or can still be used, if any."""
    now = timezone.now()
    requests = FaceRegistrationRequest.objects.filter(employee_id=employee)
    waiting = requests.filter(status=FaceRegistrationRequest.REQUESTED).first()
    if waiting:
        return waiting
    return (
        requests.filter(
            status=FaceRegistrationRequest.APPROVED, method=FaceDetection.REQUEST
        )
        .filter(expires_at__gt=now)
        .first()
    )


def assisted_in_use(employee):
    """Manager-assisted authorization is how this employee's company lets faces be registered."""
    row = company_policy(employee)
    return bool(
        row
        and row.start
        and row.require_authorization
        and row.authorization_method == FaceDetection.ASSISTED
    )


def request_in_use(employee):
    """Approval requests are how this employee's company lets faces be registered."""
    row = company_policy(employee)
    return bool(
        row
        and row.start
        and row.require_authorization
        and row.authorization_method == FaceDetection.REQUEST
    )


def scanned_request(employee, request_id=None):
    """The scan held for a manager to verify (not yet expired), if any."""
    held = FaceRegistrationRequest.objects.filter(
        employee_id=employee,
        status=FaceRegistrationRequest.SCANNED,
        expires_at__gt=timezone.now(),
    )
    if request_id:
        held = held.filter(pk=request_id)
    return held.order_by("-requested_at").first()


def approval_allowed(employee, channel):
    """Whether the company lets registration requests be approved from ``channel`` (``web`` or ``mobile``)."""
    row = company_policy(employee)
    if row is None:
        return True
    return row.approval_channel in (FaceDetection.CHANNEL_BOTH, channel)


def registration_status(employee):
    if scanned_request(employee) is not None:
        return REQUESTED
    pending = open_request(employee)
    if pending is not None:
        return (
            REQUESTED
            if pending.status == FaceRegistrationRequest.REQUESTED
            else IN_PROGRESS
        )
    face = EmployeeFaceDetection.objects.filter(employee_id=employee).first()
    if template_valid(face):
        return REGISTERED
    if face is not None:
        return REREGISTRATION_REQUIRED
    last = FaceEvent.objects.filter(
        employee_id=employee, action__in=("registered", "registration_failed")
    ).first()
    if last is not None and last.action == "registration_failed":
        return FAILED
    return NOT_REGISTERED


def can_register_now(employee):
    """Whether the employee may capture their face right now (authorization, if required, is in place)."""
    allowed, _request, _reason = authorization_state(employee)
    return allowed or assisted_in_use(employee) or request_in_use(employee)


def mobile_block(employee):
    """What the mobile app needs to know, read fresh on every home load."""
    row = company_policy(employee)
    enabled = bool(row and row.start)
    if not enabled:
        return {"enabled": False}
    status = registration_status(employee)
    held = scanned_request(employee)
    return {
        "enabled": True,
        "required": face_required_for(employee, MOBILE),
        "status": status,
        "status_label": str(STATUS_LABELS[status]),
        "can_register": can_register_now(employee),
        "authorization_required": row.require_authorization
        and not _bootstrap_admin(employee),
        "authorization_method": row.authorization_method,
        "web_blocked": web_checkin_blocked(employee),
        "side_face": row.require_side_face,
        "bypass": bypass_active(employee),
        "can_authorize": is_admin(employee) or is_manager(employee),
        "authorize_password": row.authorize_with_password,
        "authorize_face": row.authorize_with_face,
        "pending_verification": (
            {
                "id": held.pk,
                "expires_in": max(
                    int((held.expires_at - timezone.now()).total_seconds()), 0
                ),
            }
            if held
            else None
        ),
        "approve_on_web": approval_allowed(employee, WEB),
        "approve_on_mobile": approval_allowed(employee, MOBILE),
    }


# --- authorization --------------------------------------------------------------------------------------


def _bootstrap_admin(employee):
    """An admin with no usable template may enrol themselves, so the first admin is never locked out."""
    face = EmployeeFaceDetection.objects.filter(employee_id=employee).first()
    return is_admin(employee) and not template_valid(face)


def hash_grant(token):
    return hashlib.sha256(token.encode()).hexdigest()


def authorization_state(employee, grant_token=None):
    """``(allowed, request_to_use, reason)`` for registering ``employee`` now."""
    row = company_policy(employee)
    if row is None or not row.start:
        return False, None, "disabled"
    if not row.require_authorization:
        return True, None, ""
    if _bootstrap_admin(employee):
        return True, None, ""
    now = timezone.now()
    if grant_token:
        grant = FaceRegistrationRequest.objects.filter(
            employee_id=employee,
            grant_hash=hash_grant(grant_token),
            status=FaceRegistrationRequest.APPROVED,
            expires_at__gt=now,
        ).first()
        if grant is not None:
            return True, grant, ""
    approved = (
        FaceRegistrationRequest.objects.filter(
            employee_id=employee,
            method=FaceDetection.REQUEST,
            status=FaceRegistrationRequest.APPROVED,
            expires_at__gt=now,
        )
        .order_by("-decided_at")
        .first()
    )
    if approved is not None:
        return True, approved, ""
    return False, None, "authorization_required"


def issue_grant(manager, employee, via="password"):
    """
    Manager-assisted authorization: ``manager`` has just proven who they are. Returns a one-time token valid for a
    few minutes that lets ``employee`` capture their face on this device.
    """
    if not can_authorize(manager, employee):
        raise FaceError(
            "not_allowed", str(_("You Are Not Allowed To Authorize This Employee."))
        )
    token = secrets.token_urlsafe(24)
    now = timezone.now()
    FaceRegistrationRequest.objects.create(
        employee_id=employee,
        method=FaceDetection.ASSISTED,
        status=FaceRegistrationRequest.APPROVED,
        decided_by=manager,
        decided_at=now,
        expires_at=now + timedelta(minutes=GRANT_MINUTES),
        grant_hash=hash_grant(token),
    )
    log(
        employee,
        "authorized",
        actor=manager,
        channel=MOBILE,
        method="assisted",
        via=via,
    )
    return token


def _hold(request):
    """
    Lock a request and read it again, inside the transaction of a decision: somebody else may
    have decided it, or the employee may have replaced it, since the caller read it.
    """
    row = (
        FaceRegistrationRequest._base_manager.select_for_update()
        .filter(pk=request.pk)
        .first()
    )
    if row is None:
        raise FaceError("not_pending", str(_("This Request Was Already Decided.")))
    request.refresh_from_db()


def finalize_pending(manager, held, via="password"):
    """
    A manager has just proven who they are for the scan ``held`` is keeping: make it the employee's face.
    The scan was already checked (live, one face, not someone else's) when it was taken.
    """
    employee = held.employee_id
    if not can_authorize(manager, employee):
        raise FaceError(
            "not_allowed", str(_("You Are Not Allowed To Authorize This Employee."))
        )
    with transaction.atomic():
        _hold(held)
        now = timezone.now()
        waiting = held.status in (
            FaceRegistrationRequest.SCANNED,
            FaceRegistrationRequest.REQUESTED,
        )
        if (
            not waiting
            or held.embedding is None
            or held.expires_at is None
            or held.expires_at <= now
        ):
            raise FaceError(
                "pending_expired",
                str(_("This Face Scan Has Expired. Please Scan Again.")),
            )
        face = EmployeeFaceDetection.objects.filter(
            employee_id=employee
        ).first() or EmployeeFaceDetection(employee_id=employee)
        if face.image:
            face.image.delete(save=False)
        with held.image.open("rb") as handle:
            face.image.save(
                f"{employee.pk}.jpg", ContentFile(handle.read()), save=False
            )
        face.embedding = bytes(held.embedding)
        face.model_version = held.model_version
        face.registered_at = now
        face.authorized_by = manager
        face.needs_reregistration = False
        face.save()
        held.image.delete(save=False)
        held.image = None
        held.embedding = None
        held.status = FaceRegistrationRequest.USED
        held.decided_by = manager
        held.decided_at = now
        held.save()
    log(
        employee,
        "authorized",
        actor=manager,
        channel=MOBILE,
        method="assisted",
        via=via,
    )
    log(
        employee,
        "registered",
        actor=manager,
        channel=MOBILE,
        authorized_by=str(manager),
        via=via,
    )
    return face


def complete_authorization(manager, employee, via, held=None):
    """
    The manager's proof is in. With a held scan the registration is finished now and the face is returned;
    without one a one-time grant for a capture to follow is returned.
    """
    if held is not None:
        return finalize_pending(manager, held, via=via)
    return issue_grant(manager, employee, via=via)


def request_registration(employee):
    row = company_policy(employee)
    if row is None or not row.start:
        raise FaceError("disabled", str(_("Face Detection Is Not Turned On.")))
    if (
        not row.require_authorization
        or row.authorization_method != FaceDetection.REQUEST
    ):
        raise FaceError("not_needed", str(_("A Registration Request Is Not Needed.")))
    existing = open_request(employee)
    if existing is not None:
        return existing
    request = FaceRegistrationRequest.objects.create(
        employee_id=employee, method=FaceDetection.REQUEST
    )
    log(employee, "requested", actor=employee, channel=MOBILE)
    _notify_managers(employee, REQUEST_VERB)
    return request


def decide_request(actor, request, approve, note="", channel=None):
    """
    Approve or reject a registration request. A request that carries the employee's scan (the app sends it with the
    request) registers that face on approval; an older request without one lets the employee capture afterwards.
    """
    with transaction.atomic():
        _hold(request)
        if request.status != FaceRegistrationRequest.REQUESTED:
            raise FaceError("not_pending", str(_("This Request Was Already Decided.")))
        if channel and not approval_allowed(request.employee_id, channel):
            where = _("The Web") if channel == WEB else _("The Mobile App")
            raise FaceError(
                "channel_not_allowed",
                str(
                    _("Requests Cannot Be Approved From %(where)s.") % {"where": where}
                ),
            )
        if not can_authorize(actor, request.employee_id):
            raise FaceError(
                "not_allowed", str(_("You Are Not Allowed To Decide This Request."))
            )
        employee = request.employee_id
        carries_scan = request.embedding is not None
        if approve and carries_scan:
            finalize_pending(actor, request, via=channel or "request")
            verb = APPROVED_SCAN_VERB
        else:
            now = timezone.now()
            request.decided_by = actor
            request.decided_at = now
            request.note = note[:255]
            if approve:
                request.status = FaceRegistrationRequest.APPROVED
                request.expires_at = now + timedelta(hours=APPROVAL_HOURS)
            else:
                request.status = FaceRegistrationRequest.REJECTED
                if request.image:
                    request.image.delete(save=False)
                    request.image = None
                request.embedding = None
            request.save()
            verb = APPROVED_VERB if approve else REJECTED_VERB
    log(
        employee,
        "approved" if approve else "rejected",
        actor=actor,
        channel=channel or "",
        method="request",
    )
    _notify_employee(employee, actor, verb)
    return request


def _scope_for(actor, found):
    """Narrow ``found`` requests to the ones ``actor`` may handle: their company if an admin, their reports if not."""
    found = found.select_related(
        "employee_id", "employee_id__employee_work_info", "decided_by"
    )
    if is_admin(actor):
        company = company_of(actor)
        if company is None:
            return found
        return found.filter(employee_id__employee_work_info__company_id=company)
    return found.filter(employee_id__employee_work_info__reporting_manager_id=actor)


def pending_requests_for(actor):
    """Requests ``actor`` may decide, oldest first."""
    waiting = FaceRegistrationRequest.objects.filter(
        status=FaceRegistrationRequest.REQUESTED
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    return _scope_for(actor, waiting).order_by("requested_at")


def submitted_photo(actor, request):
    """The face photo a request carries, when ``actor`` may look at it; None otherwise."""
    if not request.image or not can_authorize(actor, request.employee_id):
        return None
    return request.image


def held_scans_for(actor):
    """Scans taken on a phone that wait for a manager's verification and that ``actor`` may handle, oldest first."""
    held = FaceRegistrationRequest.objects.filter(
        status=FaceRegistrationRequest.SCANNED, expires_at__gt=timezone.now()
    )
    return _scope_for(actor, held).order_by("requested_at")


def decide_scan(actor, held, approve, channel=WEB):
    """
    Approve or reject a held scan from ``channel`` (the web, where the manager is already signed in). Approving
    makes the scan the employee's face; rejecting throws it away and the employee scans again.
    """
    with transaction.atomic():
        _hold(held)
        if held.status != FaceRegistrationRequest.SCANNED:
            raise FaceError("not_pending", str(_("This Scan Was Already Handled.")))
        if not can_authorize(actor, held.employee_id):
            raise FaceError(
                "not_allowed", str(_("You Are Not Allowed To Decide This Request."))
            )
        if channel and not approval_allowed(held.employee_id, channel):
            where = _("The Web") if channel == WEB else _("The Mobile App")
            raise FaceError(
                "channel_not_allowed",
                str(
                    _("Requests Cannot Be Approved From %(where)s.") % {"where": where}
                ),
            )
        if approve:
            return finalize_pending(actor, held, via=channel)
        employee = held.employee_id
        held.delete()
    log(employee, "rejected", actor=actor, channel=channel, method="assisted")
    return None


def search_employee(queryset, text):
    """Narrow requests to employees whose name or badge holds every word of ``text``."""
    for word in (text or "").split():
        queryset = queryset.filter(
            Q(employee_id__employee_first_name__icontains=word)
            | Q(employee_id__employee_last_name__icontains=word)
            | Q(employee_id__badge_id__icontains=word)
        )
    return queryset


def decide_many(actor, ids, approve, channel=WEB):
    """Decide every waiting request or held scan in ``ids`` that ``actor`` may handle; returns (done, failed, first error)."""
    done = failed = 0
    first_error = ""
    waiting = list(pending_requests_for(actor).filter(pk__in=ids)) + list(
        held_scans_for(actor).filter(pk__in=ids)
    )
    for item in waiting:
        try:
            if item.status == FaceRegistrationRequest.SCANNED:
                decide_scan(actor, item, approve, channel=channel)
            else:
                decide_request(actor, item, approve, channel=channel)
            done += 1
        except FaceError as error:
            failed += 1
            first_error = first_error or error.message
    return done, failed, first_error


def decided_requests_for(actor, limit=20, search="", decision=""):
    """The latest decisions ``actor`` may see, newest first; ``decision`` is "approved" or "rejected"."""
    approved = (FaceRegistrationRequest.APPROVED, FaceRegistrationRequest.USED)
    statuses = {
        "approved": approved,
        "rejected": (FaceRegistrationRequest.REJECTED,),
    }.get(decision, approved + (FaceRegistrationRequest.REJECTED,))
    # every face that was registered under the policy is a decision, however it was authorized
    done = FaceRegistrationRequest.objects.filter(
        Q(method=FaceDetection.REQUEST, status__in=statuses)
        | Q(status=FaceRegistrationRequest.USED, status__in=statuses)
    )
    return search_employee(_scope_for(actor, done), search).order_by("-decided_at")[
        :limit
    ]


def _users_to_notify(employee):
    """The active users who can decide a request of ``employee``: the reporting manager and the admins who see it."""
    User = get_user_model()
    company = company_of(employee)
    admins = (
        User.objects.filter(
            Q(is_superuser=True)
            | Q(groups__permissions__codename="change_facedetection")
            | Q(user_permissions__codename="change_facedetection"),
            is_active=True,
            employee_get__is_active=True,
        )
        .select_related("employee_get")
        .distinct()
    )
    ids = {
        user.pk
        for user in admins
        if company_of(user.employee_get) in (None, company)
        and can_authorize(user.employee_get, employee)
    }
    work = getattr(employee, "employee_work_info", None)
    manager = work.reporting_manager_id if work else None
    if manager is not None and manager.pk != employee.pk:
        ids.add(manager.employee_user_id_id)
    return User.objects.filter(pk__in=ids, is_active=True)


def _notify_managers(employee, verb):
    try:
        from django.urls import reverse

        from notifications.signals import notify

        recipients = _users_to_notify(employee)
        if not recipients:
            return
        notify.send(
            employee.employee_user_id,
            recipient=recipients,
            verb=verb,
            verb_params={"employee": str(employee)},
            icon="camera-outline",
            redirect=reverse("face-registrations"),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not send the face registration notification")


def _notify_employee(employee, actor, verb):
    try:
        from django.urls import reverse

        from notifications.signals import notify

        notify.send(
            actor.employee_user_id,
            recipient=employee.employee_user_id,
            verb=verb,
            icon="camera-outline",
            redirect=reverse("face-detection-settings") + "?registration=1",
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not send the face registration notification")


# --- challenges and photos --------------------------------------------------------------------------------


def issue_challenge(employee, purpose):
    FaceChallenge.objects.filter(
        employee_id=employee, used=False, expires_at__lt=timezone.now()
    ).delete()
    return FaceChallenge.objects.create(
        employee_id=employee,
        purpose=purpose,
        expires_at=timezone.now() + timedelta(minutes=CHALLENGE_MINUTES),
    )


def read_frame(frame):
    """The bytes of an uploaded photo, refusing anything missing or too big."""
    if frame is None:
        raise FaceError("face_required", str(_("A Face Photo Is Required.")))
    data = frame if isinstance(frame, (bytes, bytearray)) else frame.read()
    if not data:
        raise FaceError("face_required", str(_("A Face Photo Is Required.")))
    if len(data) > MAX_FRAME_BYTES:
        raise FaceError("face_invalid", str(_("The Photo Is Too Large.")))
    return bytes(data)


def _count_check(employee, purpose):
    """Reading a face photo is a lot of work for the server, so a person has a number of tries in a minute."""
    most = _setting("HORILLA_FACE_CHECKS_PER_MINUTE", 20)
    if most and not within_limit(f"face-check:{purpose}:{employee.pk}", most, 60):
        raise FaceError(
            "face_too_many",
            str(_("Too Many Face Checks. Wait A Minute And Try Again.")),
        )


def may_guide(employee):
    """Count one frame of on-screen guidance; False after too many in a minute."""
    most = _setting("HORILLA_FACE_GUIDES_PER_MINUTE", 300)
    return not most or within_limit(f"face-guide:{employee.pk}", most, 60)


def _single_face(engine, data):
    try:
        faces = engine.analyze(data)
    except UploadRefused as refused:
        raise FaceError("face_invalid", str(refused)) from refused
    if not faces:
        raise FaceError(
            "face_not_found",
            str(_("No Face Was Found. Face The Camera In Good Light.")),
        )
    if len(faces) > 1:
        raise FaceError("face_multiple", str(_("More Than One Face Was Found.")))
    face = faces[0]
    if face.width < _setting("HORILLA_FACE_MIN_WIDTH", 80):
        raise FaceError("face_too_small", str(_("Move Closer To The Camera.")))
    if face.sharpness < _setting("HORILLA_FACE_MIN_SHARPNESS", 25):
        raise FaceError(
            "face_blurry", str(_("The Photo Is Blurry. Hold Still And Try Again."))
        )
    return face


def _check_challenge(employee, token, purpose):
    """Use up the challenge; committed on its own so a failed check cannot be retried with the same one."""
    with transaction.atomic():
        challenge = (
            FaceChallenge.objects.select_for_update()
            .filter(token=token or "", employee_id=employee)
            .first()
        )
        if (
            challenge is None
            or challenge.used
            or challenge.purpose != purpose
            or challenge.expires_at < timezone.now()
        ):
            raise FaceError(
                "challenge_invalid",
                str(_("The Face Check Expired. Please Start Again.")),
            )
        challenge.used = True
        challenge.save(update_fields=["used"])


def analyze_single(engine, straight):
    """The face to match when the punch asks for one straight photo only: one face, looking at the camera."""
    first = _single_face(engine, read_frame(straight))
    if abs(first.yaw) > _setting("HORILLA_FACE_MAX_NEUTRAL_YAW", 0.25):
        raise FaceError(
            "face_liveness_failed", str(_("Look Straight At The Camera First."))
        )
    return first


def analyze_pair(engine, neutral, turned):
    """
    The face to match, after checking both photos are of one live-looking person: a face looking at the camera,
    then the same face with the head turned. A photograph held up to the camera cannot do both.
    """
    first = _single_face(engine, read_frame(neutral))
    second = _single_face(engine, read_frame(turned))
    if abs(first.yaw) > _setting("HORILLA_FACE_MAX_NEUTRAL_YAW", 0.25):
        raise FaceError(
            "face_liveness_failed", str(_("Look Straight At The Camera First."))
        )
    if abs(first.yaw - second.yaw) < _setting("HORILLA_FACE_MIN_TURN", 0.18):
        raise FaceError(
            "face_liveness_failed", str(_("Turn Your Head Slowly When Asked."))
        )
    if similarity(first.embedding, second.embedding) < match_threshold():
        raise FaceError(
            "face_liveness_failed", str(_("The Face Changed During The Check."))
        )
    return first


def analyze_trio(engine, straight, left, right):
    """
    Registration's stronger check: a face looking at the camera, then the head turned one way, then the other. The
    two turns must be on opposite sides, and all three photos of one person.
    """
    first = _single_face(engine, read_frame(straight))
    second = _single_face(engine, read_frame(left))
    third = _single_face(engine, read_frame(right))
    if abs(first.yaw) > _setting("HORILLA_FACE_MAX_NEUTRAL_YAW", 0.25):
        raise FaceError(
            "face_liveness_failed", str(_("Look Straight At The Camera First."))
        )
    minimum = _setting("HORILLA_FACE_MIN_TURN", 0.18)
    turns = (second.yaw - first.yaw, third.yaw - first.yaw)
    if min(abs(turns[0]), abs(turns[1])) < minimum:
        raise FaceError(
            "face_liveness_failed", str(_("Turn Your Head Slowly When Asked."))
        )
    if turns[0] * turns[1] > 0:
        raise FaceError(
            "face_liveness_failed",
            str(_("Turn Your Head To Each Side, One After The Other.")),
        )
    threshold = match_threshold()
    if (
        similarity(first.embedding, second.embedding) < threshold
        or similarity(first.embedding, third.embedding) < threshold
    ):
        raise FaceError(
            "face_liveness_failed", str(_("The Face Changed During The Check."))
        )
    return first


# --- registration ---------------------------------------------------------------------------------------


def register(
    employee,
    neutral,
    turned,
    challenge_token,
    grant_token=None,
    channel=MOBILE,
    turned_other=None,
    hold=False,
):
    """
    Capture and store ``employee``'s face. Raises ``FaceError``; every refusal is logged. With ``turned_other`` the
    head is checked turned to both sides (straight, one way, the other); without it, one turn. With ``hold`` and
    manager-assisted authorization, a scan nobody has authorized yet is kept for a manager to verify and the held
    ``FaceRegistrationRequest`` is returned instead of a face.
    """
    row = company_policy(employee)
    if row is None or not row.start:
        raise FaceError("disabled", str(_("Face Detection Is Not Turned On.")))
    allowed, request, _reason = authorization_state(employee, grant_token)
    hold = (
        hold and not allowed and (assisted_in_use(employee) or request_in_use(employee))
    )
    if not allowed and not hold:
        log(
            employee,
            "registration_refused",
            actor=employee,
            channel=channel,
            reason="authorization_required",
        )
        raise FaceError(
            "authorization_required",
            str(_("A Manager Or Admin Must Authorize Your Face Registration.")),
        )
    _count_check(employee, FaceChallenge.REGISTER)
    try:
        engine = get_engine()
        neutral = read_frame(
            neutral
        )  # an uploaded file can be read once; keep the bytes for the reference photo
        turned = read_frame(turned)
        if turned_other is not None:
            turned_other = read_frame(turned_other)
        _check_challenge(employee, challenge_token, FaceChallenge.REGISTER)
        if turned_other is not None:
            face = analyze_trio(engine, neutral, turned, turned_other)
        else:
            face = analyze_pair(engine, neutral, turned)
        threshold = match_threshold()
        for other in EmployeeFaceDetection.objects.exclude(employee_id=employee).filter(
            employee_id__employee_work_info__company_id=company_of(employee),
            embedding__isnull=False,
        ):
            vector = crypto.unseal(other.embedding)
            if vector is not None and similarity(face.embedding, vector) >= threshold:
                raise FaceError(
                    "face_duplicate",
                    str(_("This Face Is Already Registered To Another Employee.")),
                )
    except FaceEngineUnavailable:
        raise FaceError(
            "engine_unavailable",
            str(_("Face Matching Is Not Available On The Server.")),
        ) from None
    except FaceError as error:
        log(
            employee,
            "registration_failed",
            actor=employee,
            channel=channel,
            reason=error.code,
        )
        raise

    if hold:
        return _hold_scan(
            employee, neutral, face, engine, channel, submit=request_in_use(employee)
        )

    with transaction.atomic():
        existing = EmployeeFaceDetection.objects.filter(employee_id=employee).first()
        reference = ContentFile(neutral, name=f"{employee.pk}.jpg")
        if existing is None:
            existing = EmployeeFaceDetection(employee_id=employee)
        elif existing.image:
            existing.image.delete(save=False)
        existing.image.save(f"{employee.pk}.jpg", reference, save=False)
        existing.embedding = crypto.seal(face.embedding)
        existing.model_version = engine.version
        existing.registered_at = timezone.now()
        existing.authorized_by = request.decided_by if request is not None else None
        existing.needs_reregistration = False
        existing.save()
        if request is not None:
            request.status = FaceRegistrationRequest.USED
            request.save(update_fields=["status"])
        elif row.require_authorization:
            # an admin enrolling themselves needs no approval; the decisions list still records it
            FaceRegistrationRequest.objects.create(
                employee_id=employee,
                method=row.authorization_method,
                status=FaceRegistrationRequest.USED,
                decided_by=employee,
                decided_at=timezone.now(),
            )
        approver = request.decided_by if request is not None else None
        log(
            employee,
            "registered",
            actor=approver or employee,
            channel=channel,
            authorized_by=str(approver) if approver else "",
        )
    return existing


def _hold_scan(employee, neutral, face, engine, channel, submit=False):
    """
    Keep a checked scan until a manager decides. With ``submit`` (approval-request method) the scan is the request
    itself and managers are told; otherwise it waits for a manager to verify on the phone. A newer scan replaces
    an older one.
    """
    with transaction.atomic():
        FaceRegistrationRequest.objects.filter(
            employee_id=employee,
            status__in=(
                FaceRegistrationRequest.SCANNED,
                FaceRegistrationRequest.REQUESTED,
            ),
            embedding__isnull=False,
        ).delete()
        now = timezone.now()
        held = FaceRegistrationRequest(
            employee_id=employee,
            method=FaceDetection.REQUEST if submit else FaceDetection.ASSISTED,
            status=(
                FaceRegistrationRequest.REQUESTED
                if submit
                else FaceRegistrationRequest.SCANNED
            ),
            expires_at=now
            + (
                timedelta(days=REQUEST_DAYS)
                if submit
                else timedelta(minutes=PENDING_MINUTES)
            ),
            embedding=crypto.seal(face.embedding),
            model_version=engine.version,
        )
        held.image.save(
            f"{employee.pk}.jpg",
            ContentFile(neutral, name=f"{employee.pk}.jpg"),
            save=False,
        )
        held.save()
    log(employee, "requested" if submit else "scanned", actor=employee, channel=channel)
    if submit:
        _notify_managers(employee, REQUEST_VERB)
    return held


def delete_expired_scans():
    """
    Delete the scans nobody decided about in time, with their photo and template. They could not be approved any
    more, and the person can scan again. A decided request keeps its row but no scan.
    """
    expired = FaceRegistrationRequest.objects.filter(expires_at__lt=timezone.now())
    waiting = (FaceRegistrationRequest.SCANNED, FaceRegistrationRequest.REQUESTED)
    count, _rows = (
        expired.filter(status__in=waiting)
        .filter(Q(embedding__isnull=False) | (Q(image__isnull=False) & ~Q(image="")))
        .delete()
    )
    for request in expired.exclude(status__in=waiting).filter(embedding__isnull=False):
        if request.image:
            request.image.delete(save=False)
        request.embedding = None
        request.save(update_fields=["image", "embedding"])
    return count


def revoke(actor, employee, flag_only=False):
    """Delete the template (or just flag it for re-registration)."""
    face = EmployeeFaceDetection.objects.filter(employee_id=employee).first()
    if face is None:
        return False
    if flag_only:
        face.needs_reregistration = True
        face.save(update_fields=["needs_reregistration"])
        log(employee, "flagged", actor=actor)
    else:
        face.delete()
        log(employee, "revoked", actor=actor)
    return True


def grant_bypass(actor, employee, hours=24):
    policy, _created = EmployeeFacePolicy.objects.get_or_create(employee_id=employee)
    policy.bypass_until = timezone.now() + timedelta(hours=hours)
    policy.bypass_by = actor
    policy.save()
    log(employee, "bypass_granted", actor=actor, hours=hours)


def clear_bypass(actor, employee):
    EmployeeFacePolicy.objects.filter(employee_id=employee).update(bypass_until=None)
    log(employee, "bypass_removed", actor=actor)


# --- punch ----------------------------------------------------------------------------------------------


PUNCH_FAILS = ("mismatch", "liveness_failed")
AUTHORIZE_FAILS = ("authorize_mismatch", "authorize_liveness_failed")


def _recent_failures(employee, actions=PUNCH_FAILS):
    since = timezone.now() - timedelta(minutes=LOCK_WINDOW_MINUTES)
    return FaceEvent.objects.filter(
        employee_id=employee, action__in=actions, created_at__gte=since
    ).count()


def _verify_live(
    employee,
    neutral,
    turned,
    challenge_token,
    *,
    purpose,
    fails,
    ok,
    channel,
    not_registered,
    side=True,
):
    """
    The live check behind a punch and behind a manager's face authorization: both photos must show a live face
    that matches ``employee``'s registered one, or with ``side`` off only the straight one. ``fails`` are the two
    event names a failure is logged under (their count in the last minutes locks the check), ``ok`` the one a pass is
    logged under.
    """
    row = company_policy(employee)
    limit = row.max_failed_attempts if row else 5
    try:
        get_engine()
    except FaceEngineUnavailable:
        raise FaceError(
            "engine_unavailable",
            str(_("Face Matching Is Not Available On The Server.")),
        ) from None
    face = EmployeeFaceDetection.objects.filter(employee_id=employee).first()
    if not template_valid(face):
        raise FaceError("face_not_registered", not_registered)
    if _recent_failures(employee, fails) >= limit:
        log(employee, "locked", actor=employee, channel=channel, purpose=purpose)
        raise FaceError(
            "face_locked",
            str(
                _(
                    "Too Many Failed Attempts. Ask Your Manager To Unlock Face Verification."
                )
            ),
        )
    if neutral is None or (side and turned is None):
        raise FaceError("face_required", str(_("A Face Check Is Required.")))
    _count_check(employee, purpose)
    mismatch, liveness = fails
    try:
        engine = get_engine()
        _check_challenge(employee, challenge_token, purpose)
        probe = (
            analyze_pair(engine, neutral, turned)
            if side
            else analyze_single(engine, neutral)
        )
    except FaceEngineUnavailable:
        raise FaceError(
            "engine_unavailable",
            str(_("Face Matching Is Not Available On The Server.")),
        ) from None
    except FaceError as error:
        if error.code in ("face_liveness_failed", "challenge_invalid"):
            log(employee, liveness, actor=employee, channel=channel, reason=error.code)
        raise
    reference = crypto.unseal(face.embedding)
    score = similarity(probe.embedding, reference) if reference is not None else 0.0
    if score < match_threshold():
        log(employee, mismatch, actor=employee, channel=channel, score=round(score, 4))
        raise FaceError(
            "face_mismatch", str(_("Your Face Did Not Match. Please Try Again."))
        )
    log(employee, ok, actor=employee, channel=channel, score=round(score, 4))
    return score


def verify_punch(employee, neutral, turned, challenge_token, channel=MOBILE):
    """
    Check a punch's photos against the registered face. Returns the match score; raises ``FaceError`` when the
    punch must be refused. Not called for employees ``face_required_for`` says do not need it.
    """
    return _verify_live(
        employee,
        neutral,
        turned,
        challenge_token,
        purpose=FaceChallenge.PUNCH,
        fails=PUNCH_FAILS,
        ok="verified",
        channel=channel,
        not_registered=str(_("Register Your Face Before Punching.")),
        side=side_face_required(employee),
    )


def authorize_with_face(
    manager, employee, neutral, turned, challenge_token, channel=MOBILE, held=None
):
    """
    Manager-assisted authorization by the manager's own face: the live check must match ``manager``'s registered
    face. Returns the same one-time grant as a password sign-in does. Counted and locked apart from punches, so
    failed tries on someone else's phone cannot lock the manager out of their own punching.
    """
    row = company_policy(employee)
    if row is None or not (
        row.start and row.require_authorization and row.authorize_with_face
    ):
        raise FaceError("not_needed", str(_("Face Authorization Is Not Used Here.")))
    if not can_authorize(manager, employee):
        raise FaceError(
            "not_allowed", str(_("You Are Not Allowed To Authorize This Employee."))
        )
    _verify_live(
        manager,
        neutral,
        turned,
        challenge_token,
        purpose=FaceChallenge.AUTHORIZE,
        fails=AUTHORIZE_FAILS,
        ok="authorize_verified",
        channel=channel,
        not_registered=str(
            _("This Manager Has Not Registered A Face. Use The Password Instead.")
        ),
    )
    return complete_authorization(manager, employee, "face", held)
