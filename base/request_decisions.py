"""
Decisions on work type and shift requests: one set of rules for the pages, the bulk
actions and the API.

A request waits, is approved or is rejected (``canceled``):

    waiting  -> approved, rejected
    approved -> rejected
    rejected -> nothing, a new request is needed

The person asked to take over a shift answers as long as the request itself waits:

    no answer -> available, not available
    available -> not available

A request is not approved while the person asked says no. Another person can be named
instead, who then answers anew.

``approve``, ``cancel`` and ``answer_reallocation`` lock the row, read it again, check
who decides and the state, and save. They return the saved record or raise
``DecisionRefused`` with the text for the user. Notifications are sent by the caller.
"""

import datetime

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from base.models import ShiftRequest, WorkTypeRequest
from employee.models import EmployeeWorkInformation
from horilla.company_scope import holds_permission_on
from horilla.decorators import can_act_on_employee
from horilla.own_request import OWN_REQUEST, decide, employee_of, may_decide

NO_PERMISSION = _("You don't have permission")
ALREADY_DECIDED = _("This request has already been decided.")
NOT_AVAILABLE = _("%(employee)s is not available to take over this shift.")


class DecisionRefused(Exception):
    """The decision was not taken; ``message`` says why."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _manages(user, record):
    """``user`` is the reporting manager of the employee the request is for."""
    manager = employee_of(user)
    work_info = getattr(record.employee_id, "employee_work_info", None)
    return (
        manager is not None
        and work_info is not None
        and work_info.reporting_manager_id_id == manager.pk
    )


def _holds(user, record, *actions):
    return any(
        holds_permission_on(user, f"base.{action}_{record._meta.model_name}", record)
        for action in actions
    )


def may_approve(user, record):
    """The reporting manager or a permission holder; not for an own request."""
    return _manages(user, record) or _holds(user, record, "approve", "change")


def may_cancel(user, record):
    """As for the approval, and the employee as long as the request waits."""
    return (
        _manages(user, record)
        or _holds(user, record, "cancel")
        or (record.employee_id == employee_of(user) and not record.approved)
    )


def may_answer_reallocation(user, record, available):
    """
    The employee asked to take the shift answers for themselves, and the permission
    holders and the reporting managers of the requester or of the asked employee decide.
    The requester may withdraw the question but not answer it.
    """
    employee = employee_of(user)
    requester, asked = record.employee_id, record.reallocate_to
    if available and not may_decide(user, record):
        return False
    if employee is not None and employee in (
        (asked,) if available else (asked, requester)
    ):
        return True
    return any(
        can_act_on_employee(user, person, f"base.{action}_shiftrequest")
        for action in ("approve" if available else "cancel", "change")
        for person in (requester, asked)
        if person is not None
    )


def _locked(record):
    """The row as it is now, locked until the transaction ends."""
    # _base_manager: the company manager joins other tables, which cannot be locked.
    row = type(record)._base_manager.select_for_update().filter(pk=record.pk).first()
    if row is None:
        raise DecisionRefused(_("The request does not exist any more."))
    return row


def decision_of(record):
    """The decision on ``record``, and for a shift swap the answer of the person asked."""
    return tuple(
        getattr(record, name, False)
        for name in (
            "approved",
            "canceled",
            "reallocate_approved",
            "reallocate_canceled",
        )
    )


def lock_waiting(record):
    """
    Whether the stored request still waits, with the answer that ``record`` was read with.
    Its row stays locked for the transaction this is called in, so an edit is not saved
    over a decision or an answer made in the meantime.
    """
    stored = _locked(record)
    return not (stored.approved or stored.canceled) and decision_of(
        stored
    ) == decision_of(record)


def _locked_work_info(record):
    """
    The work information of the employee, locked. It also makes two decisions on
    different requests of one employee wait for each other.
    """
    return (
        EmployeeWorkInformation._base_manager.select_for_update()
        .filter(employee_id=record.employee_id_id)
        .first()
    )


def _overlaps_an_approved_one(record):
    if isinstance(record, WorkTypeRequest):
        return record.is_any_work_type_request_exists()
    return record.is_any_request_exists()


def _refuse_overlap(record):
    if _overlaps_an_approved_one(record):
        raise DecisionRefused(
            _("An approved work type request already exists during this time period.")
            if isinstance(record, WorkTypeRequest)
            else _("An approved shift request already exists during this time period.")
        )


def _start_work_type(record, work_info):
    """
    Give the employee the work type when the period has begun. A later start is applied
    by the scheduled job (``base.scheduler.switch_work_type``). Shifts follow the
    request through ``base.signals``.
    """
    today = datetime.date.today()
    if (
        work_info is None
        or record.requested_date is None
        or record.requested_date > today
        or (record.requested_till and record.requested_till < today)
    ):
        return
    record.previous_work_type_id = work_info.work_type_id
    work_info.work_type_id = record.work_type_id
    work_info.save()
    record.work_type_changed = True


def _end_work_type(record, work_info):
    """
    Give the earlier work type back, unless the period is over (the scheduled job has
    done it) or somebody has changed the work type since.
    """
    if (
        work_info is not None
        and record.is_active
        and work_info.work_type_id_id == record.work_type_id_id
    ):
        work_info.work_type_id = record.previous_work_type_id
        work_info.save()
    record.work_type_changed = False


def approve(user, record):
    """Approve a waiting work type or shift request."""
    with transaction.atomic():
        record = _locked(record)
        if not may_approve(user, record):
            raise DecisionRefused(NO_PERMISSION)
        if not may_decide(user, record):
            raise DecisionRefused(OWN_REQUEST)
        if record.approved or record.canceled:
            raise DecisionRefused(ALREADY_DECIDED)
        if getattr(record, "reallocate_canceled", False) and record.reallocate_to:
            raise DecisionRefused(NOT_AVAILABLE % {"employee": record.reallocate_to})
        work_info = _locked_work_info(record)
        _refuse_overlap(record)
        decide(user, record, "approved")
        record.approved = True
        if isinstance(record, WorkTypeRequest):
            _start_work_type(record, work_info)
        record.save()
    return record


def cancel(user, record):
    """Reject a waiting request, or withdraw the approval of an approved one."""
    with transaction.atomic():
        record = _locked(record)
        if not may_cancel(user, record):
            raise DecisionRefused(NO_PERMISSION)
        if record.canceled:
            raise DecisionRefused(ALREADY_DECIDED)
        if record.approved and isinstance(record, WorkTypeRequest):
            _end_work_type(record, _locked_work_info(record))
        record.canceled = True
        record.approved = False
        record.save()
    return record


def answer_reallocation(user, record, available):
    """Store whether the asked employee takes over the shift."""
    with transaction.atomic():
        record = _locked(record)
        if not may_answer_reallocation(user, record, available):
            raise DecisionRefused(
                NO_PERMISSION
                if may_decide(user, record) or not available
                else OWN_REQUEST
            )
        if (
            record.approved
            or record.canceled
            or record.reallocate_canceled
            or (available and record.reallocate_approved)
        ):
            raise DecisionRefused(ALREADY_DECIDED)
        if available:
            _locked_work_info(record)
            _refuse_overlap(record)
            decide(user, record, "available")
        record.reallocate_approved = available
        record.reallocate_canceled = not available
        record.save()
    return record
