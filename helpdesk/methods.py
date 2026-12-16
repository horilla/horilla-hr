import logging

from django.urls import reverse
from django.utils.translation import gettext_noop

from helpdesk.models import DepartmentManager
from notifications.signals import notify

logger = logging.getLogger(__name__)


def is_department_manager(request, ticket):
    """
    Method used to find the user is a department manger of given ticket
    """
    user_emp = request.user.employee_get
    if ticket.assigning_type == "job_position":
        job_position = ticket.get_raised_on_object()
        department = job_position.department_id
    elif ticket.assigning_type == "department":
        department = ticket.get_raised_on_object()
    else:
        return False
    return DepartmentManager.objects.filter(
        manager=user_emp, department=department
    ).exists()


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
        people += [
            item.manager
            for item in DepartmentManager.objects.filter(department=department)
        ]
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
