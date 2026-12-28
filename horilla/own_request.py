"""
Nobody approves an own request.

A request (leave, overtime, a shift, a claim, a document, an asset) needs the decision
of a second person, also when the person who asked holds the permission or is their own
reporting manager. A superuser may decide on an own request, because a small company can
have nobody else; that decision is written to the change history of the record.

* ``may_decide(user, record)`` only answers: for buttons, lists and permission checks.
* ``decide(user, record)`` is called where the decision is saved, before the change and
  in the same transaction. It gives the same answer and records the decision of a
  superuser on an own request.

Taking an own request back (cancel, delete) is not a decision and has its own rules.
"""

from django.utils.translation import gettext_lazy as _

OWN_REQUEST = _("You cannot decide on your own request.")

# The fields that name the person a request is for.
_PERSON_FIELDS = ("employee_id", "requested_employee_id", "employee")


def employee_of(user):
    """The employee record of ``user``, or None (an account without one)."""
    if not getattr(user, "is_authenticated", False):
        return None
    return getattr(user, "employee_get", None)


def _people(record):
    from employee.models import Employee

    if isinstance(record, Employee):
        return {record.pk}
    for name in _PERSON_FIELDS:
        person = getattr(record, name, None)
        if isinstance(person, Employee):
            return {person.pk}
    return set()


def is_own_request(user, record):
    """``record`` is a request for ``user``. It may also be the employee concerned."""
    employee = employee_of(user)
    return employee is not None and employee.pk in _people(record)


def may_decide(user, record):
    """May ``user`` decide on ``record`` as far as the person is concerned?"""
    return user.is_superuser or not is_own_request(user, record)


def decide(user, record, decision="approved"):
    """
    ``may_decide`` for the place that saves the decision. ``decision`` is the word kept
    in the history of the record.
    """
    if not is_own_request(user, record):
        return True
    if not user.is_superuser:
        return False
    _note(user, record, decision)
    return True


def without_own(user, queryset, path="employee_id"):
    """The requests of ``queryset`` that ``user`` may decide on, for bulk actions."""
    employee = employee_of(user)
    if user.is_superuser or employee is None:
        return queryset
    return queryset.exclude(**{path: employee.pk})


def _note(user, record, decision):
    from auditlog.models import LogEntry

    LogEntry.objects.log_create(
        record,
        force_log=True,
        action=LogEntry.Action.UPDATE,
        actor=user,
        changes={"Decision on the own request": ["", str(decision)]},
    )
