"""Whom an onboarding link serves, and when it stops.

A link is issued for the address the candidate had at that moment and creates one
login account. It never uses an account it did not create: holding a link that was
mailed to an address does not prove that an existing account is the visitor's.
"""

from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from employee.models import Employee
from horilla_auth.models import HorillaUser
from notifications.signals import notify

CURRENT_EMPLOYEE = gettext_noop(
    "%(candidate)s: this address belongs to a current employee, so a new account"
    " cannot be made. Change the job in the employee's work information instead."
)
FORMER_EMPLOYEE = gettext_noop(
    "%(candidate)s: this address belongs to a former employee, so a new account"
    " cannot be made. Restore that employee record, or use another address."
)
ACCOUNT_EXISTS = gettext_noop(
    "%(candidate)s: a login account already uses this address, so a new account"
    " cannot be made. Use another address for the candidate."
)
ADDRESS_CHANGED = gettext_noop(
    "The onboarding link of %(candidate)s was stopped because the e-mail address"
    " changed after it was sent. Send the portal link again."
)
ALREADY_EMPLOYEE = gettext_noop(
    "The onboarding link of %(candidate)s was stopped. The employee record exists, so"
    " complete the bank details in the employee's profile."
)
SEND_AGAIN = gettext_noop(
    "The onboarding link of %(candidate)s was stopped because its account is missing."
    " Send the portal link again."
)


def _same_address(first, second):
    return (first or "").strip().casefold() == (second or "").strip().casefold()


def address_problem(candidate):
    """Why the candidate's address cannot get a new account, as one of the messages
    above that says what to do; "" when it can."""
    address = (candidate.email or "").strip()
    login = Q(username__iexact=address) | Q(email__iexact=address)
    accounts = HorillaUser.objects.filter(login)
    people = Employee.objects.entire().filter(
        Q(email__iexact=address) | Q(employee_user_id__in=accounts)
    )
    if not accounts.exists() and not people.exists():
        return ""
    # Only the candidate's own company is told about its people.
    active = people.filter(
        employee_work_info__company_id=candidate.recruitment_id.company_id
    ).values_list("is_active", flat=True)
    if not active:
        return ACCOUNT_EXISTS
    return CURRENT_EMPLOYEE if any(active) else FORMER_EMPLOYEE


def stop_reason(portal):
    """Why an open portal may not be used any further, or "" when it may."""
    candidate = portal.candidate_id
    if portal.account_id_id is None and candidate.converted_employee_id_id is None:
        if not _same_address(portal.issued_email, candidate.email):
            return ADDRESS_CHANGED
        return address_problem(candidate) or (SEND_AGAIN if portal.count > 2 else "")
    if (
        portal.account_id_id is None
        or not portal.account_id.is_active
        or portal_employee(portal) is None
        or not _same_address(portal.issued_email, candidate.email)
    ):
        return ALREADY_EMPLOYEE
    return ""


def portal_employee(portal):
    """The employee created through this portal, or None. Never one found by address."""
    if portal.account_id_id is None:
        return None
    return Employee.objects.entire().filter(employee_user_id=portal.account_id).first()


def explain(reason, candidate):
    return _(reason) % {"candidate": candidate.name}


def stop_portal(portal, reason):
    """End the link and tell the people who handle this candidate what to do."""
    # Two requests at once end it, and tell, only once.
    if (
        not type(portal)
        ._base_manager.filter(pk=portal.pk, is_active=True)
        .update(is_active=False)
    ):
        return
    candidate = portal.candidate_id
    managers = Q(recruitment__in=[candidate.recruitment_id_id])
    stage = getattr(candidate, "onboarding_stage", None)
    if stage is not None and stage.onboarding_stage_id_id:
        managers |= Q(onboardingstage__in=[stage.onboarding_stage_id_id])
    recipients = list(
        HorillaUser.objects.filter(
            Q(
                pk__in=Employee.objects.entire()
                .filter(managers)
                .values("employee_user_id")
            )
            | Q(pk=portal.created_by_id),
            is_active=True,
        )
    )
    if recipients:
        notify.send(
            HorillaUser.objects.filter(username="Horilla Bot").first() or recipients[0],
            recipient=recipients,
            verb=reason,
            verb_params={"candidate": candidate.name},
            icon="people-circle",
            redirect=reverse("onboarding-view"),
        )
