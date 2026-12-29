import logging

from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_noop

from base.models import Department, JobPosition
from employee.models import Employee
from helpdesk.models import TICKET_STATUS as STATUS_CHOICES
from helpdesk.models import ClaimRequest, DepartmentManager
from horilla.company_scope import holds_permission_on
from notifications.signals import notify

logger = logging.getLogger(__name__)


def current_department_managers(department):
    """The department manager rows that count.

    Removing a department manager keeps the row and switches it off, so only an
    active row gives access to the tickets of the department or mails about them.
    """
    return DepartmentManager.objects.filter(
        department=department, is_active=True, manager__is_active=True
    )


def department_manager_to_tell(ticket):
    """The manager of the department the ticket was raised on, or None."""
    try:
        target = ticket.get_raised_on_object()
    except (ObjectDoesNotExist, ValueError):
        return None  # The department no longer exists.
    if not isinstance(target, Department):
        return None
    row = current_department_managers(target).first()
    return row.manager if row else None


def manages_department_of(employee, ticket):
    """Whether ``employee`` manages the department the ticket was raised on."""
    if employee is None or ticket.assigning_type not in ("job_position", "department"):
        return False
    try:
        target = ticket.get_raised_on_object()
    except (ObjectDoesNotExist, ValueError):
        return False  # The department or position no longer exists.
    department = (
        target.department_id if ticket.assigning_type == "job_position" else target
    )
    return current_department_managers(department).filter(manager=employee).exists()


def is_department_manager(request, ticket):
    """
    Method used to find the user is a department manger of given ticket
    """
    return manages_department_of(request.user.employee_get, ticket)


def is_ticket_allocated_to(employee, ticket):
    """Whether the ticket was raised on this employee's department, job position
    or the employee personally: the people the ticket list offers it to."""
    work_info = getattr(employee, "employee_work_info", None)
    target = str(ticket.raised_on)
    if ticket.assigning_type == "individual":
        return target == str(employee.pk)
    if not work_info:
        return False
    if ticket.assigning_type == "department":
        return target == str(work_info.department_id_id)
    if ticket.assigning_type == "job_position":
        return target == str(work_info.job_position_id_id)
    return False


def _works_on_ticket(request, ticket):
    """The owner of the ticket, the people assigned to it and the department manager."""
    employee = request.user.employee_get
    return bool(
        employee == ticket.employee_id
        or employee in ticket.assigned_to.all()
        or is_department_manager(request, ticket)
    )


def can_view_ticket(request, ticket):
    """Who may open a ticket, its comments and its files.

    The people of the ticket, the owner's reporting manager and holders of the
    view or change permission.
    """
    if ticket is None:
        return False
    return bool(
        holds_permission_on(request.user, "helpdesk.view_ticket", ticket)
        or holds_permission_on(request.user, "helpdesk.change_ticket", ticket)
        or _works_on_ticket(request, ticket)
        or ticket.employee_id.get_reporting_manager() == request.user.employee_get
    )


def can_change_ticket(request, ticket):
    """Who may change a ticket and its tags: the people of the ticket and holders of
    the change permission. For its status see ``allowed_statuses``."""
    return ticket is not None and (
        holds_permission_on(request.user, "helpdesk.change_ticket", ticket)
        or _works_on_ticket(request, ticket)
    )


def can_delete_ticket(request, ticket):
    """Who may delete a ticket: its owner and holders of the delete permission."""
    return ticket is not None and (
        holds_permission_on(request.user, "helpdesk.delete_ticket", ticket)
        or ticket.employee_id == request.user.employee_get
    )


def _can_write_comment(request, comment, perm):
    return can_view_ticket(request, comment.ticket) and (
        comment.employee_id == request.user.employee_get
        or holds_permission_on(request.user, perm, comment.ticket)
    )


def can_change_comment(request, comment):
    """Who may change a comment, or add a file to it: its author and holders of the permission."""
    return _can_write_comment(request, comment, "helpdesk.change_comment")


def can_delete_comment(request, comment):
    """Who may delete a comment: its author and holders of the permission."""
    return _can_write_comment(request, comment, "helpdesk.delete_comment")


def ticket_of_attachment(attachment):
    """The ticket a file belongs to, directly or through its comment."""
    return attachment.ticket or (
        attachment.comment.ticket if attachment.comment else None
    )


def can_delete_attachment(request, attachment):
    """Who may delete a file: the author of its comment, or for a file of the
    ticket itself the person who added it, and holders of the permission."""
    if not can_view_ticket(request, ticket_of_attachment(attachment)):
        return False
    if holds_permission_on(
        request.user, "helpdesk.delete_attachment", ticket_of_attachment(attachment)
    ):
        return True
    if attachment.comment:
        return attachment.comment.employee_id == request.user.employee_get
    return attachment.created_by_id == request.user.pk


def is_ticket_status(value):
    """Whether ``value`` is one of the statuses a ticket can have."""
    return value in dict(STATUS_CHOICES)


CLOSING_STATUSES = ("resolved", "canceled")


def allowed_statuses(user, ticket):
    """
    The statuses ``user`` may move ``ticket`` to, on the pages, the boards and the API.

    Holders of the change permission and the manager of the department may use any. The
    people a ticket is assigned to work on it while it is open, and the person who
    raised it may resolve or cancel it. A closed ticket is reopened by the first two.
    """
    others = [value for value, _label in STATUS_CHOICES if value != ticket.status]
    employee = getattr(user, "employee_get", None)
    if holds_permission_on(
        user, "helpdesk.change_ticket", ticket
    ) or manages_department_of(employee, ticket):
        return others
    if employee is None or ticket.status in CLOSING_STATUSES:
        return []
    if ticket.assigned_to.filter(pk=employee.pk).exists():
        return others
    if ticket.employee_id_id == employee.pk:
        return list(CLOSING_STATUSES)
    return []


def status_options(user, ticket):
    """The statuses to show ``user`` in a list: the present one and the allowed ones."""
    allowed = allowed_statuses(user, ticket)
    return [
        (value, label)
        for value, label in STATUS_CHOICES
        if value == ticket.status or value in allowed
    ]


def decide_claim(claim, approve):
    """
    Approve or reject a claim request. Returns the saved claim, or None when it has
    been decided already; an approval can still be taken back.

    Claiming needs no second person: everybody who may decide here may also take the
    ticket at once with "Claim" (``views.claim_ticket``).
    """
    with transaction.atomic():
        claim = (
            ClaimRequest._base_manager.select_for_update().filter(pk=claim.pk).first()
        )
        if claim is None or claim.is_rejected or (approve and claim.is_approved):
            return None
        claim.is_approved = approve
        claim.is_rejected = not approve
        claim.save()
        if approve:
            claim.ticket_id.assigned_to.add(claim.employee_id)
        else:
            claim.ticket_id.assigned_to.remove(claim.employee_id)
    return claim


def clean_raised_on(assigning_type, value, ticket=None):
    """
    The id a ticket is forwarded to, checked against its type.

    Returns the id as text, or None when no such department, job position or
    employee exists. The value ``ticket`` already has is accepted as it is.
    """
    value = str(value or "").strip()
    if (
        ticket is not None
        and ticket.pk
        and value
        and value == str(ticket.raised_on).strip()
        and assigning_type == ticket.assigning_type
    ):
        return value
    model = {
        "department": Department,
        "job_position": JobPosition,
        "individual": Employee,
    }.get(assigning_type)
    if model is None or not (value.isascii() and value.isdigit()):
        return None
    return value if model.objects.filter(pk=value).exists() else None


def ticket_audience(ticket, exclude=None):
    """The users to tell about a ticket: its owner, assignees and the forwarded department's managers."""
    people = [ticket.employee_id, *ticket.assigned_to.all()]
    try:
        target = ticket.get_raised_on_object()
    except Exception:  # pylint: disable=broad-except
        target = None  # The forwarded department or position no longer exists.
    department = (
        getattr(target, "department_id", None)
        if ticket.assigning_type == "job_position"
        else target
    )
    if department is not None:
        people += [item.manager for item in current_department_managers(department)]
    users, seen = [], set()
    for person in people:
        user = getattr(person, "employee_user_id", None)
        if (
            user is None
            or user.pk in seen
            or (exclude is not None and person == exclude)
        ):
            continue
        seen.add(user.pk)
        users.append(user)
    return users


def notify_ticket(actor, ticket, verb, **params):
    """Notify everyone on the ticket except [actor], linking to the ticket; never lets a failure reach the caller."""
    try:
        recipients = ticket_audience(ticket, exclude=actor)
        if not recipients:
            return
        notify.send(
            actor,
            recipient=recipients,
            verb=verb,
            verb_params={"ticket": str(ticket), "employee": str(actor), **params},
            icon="infinite",
            redirect=reverse("ticket-detail", kwargs={"ticket_id": ticket.id}),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Could not send the ticket notification for ticket %s",
            getattr(ticket, "id", None),
        )


# Marked for translation here, translated when shown.
TICKET_RAISED = gettext_noop("%(employee)s Raised A New Ticket - %(ticket)s.")
TICKET_REPLIED = gettext_noop("%(employee)s Replied On Ticket - %(ticket)s.")
TICKET_STATUS = gettext_noop(
    "The Status Of Ticket %(ticket)s Was Changed To %(status)s."
)
