"""
leave/services.py

Centralised business-logic helpers for the leave app.
Condition evaluation follows the same pattern as payroll allowance eligibility checks.
"""

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop

from horilla.company_scope import holds_permission_on
from horilla.own_request import OWN_REQUEST, decide, employee_of, is_own_request
from leave import compensatory_credits, forecast


def evaluate_leave_type_conditions(leave_type, employee):
    """
    Evaluate all conditions configured on a LeaveType against an employee.

    Returns a (is_eligible, error_message) tuple.  When all conditions pass,
    returns (True, None).  On the first failing condition it returns
    (False, <translated error string>).

    Usage::

        is_eligible, msg = evaluate_leave_type_conditions(leave_type, employee)
        if not is_eligible:
            raise ValidationError(msg)
    """
    from leave.models import AvailableLeave

    for condition in leave_type.conditions.all():
        ctype = condition.condition_type

        if ctype == "gender":
            emp_gender = (getattr(employee, "gender", None) or "").lower()
            required_gender = (condition.value or "").lower()
            if emp_gender and required_gender and emp_gender != required_gender:
                return False, _(
                    "This leave type is restricted to {gender} employees only."
                ).format(gender=condition.value)

        elif ctype == "once_per_employment":
            already_assigned = AvailableLeave.objects.filter(
                employee_id=employee,
                leave_type_id=leave_type,
            ).exists()
            if already_assigned:
                return False, _(
                    "'{leave_type}' can only be assigned once per employment and has already been assigned to this employee."
                ).format(leave_type=leave_type.name)

        elif ctype == "marital_status":
            emp_status = (getattr(employee, "marital_status", None) or "").lower()
            required_status = (condition.value or "").lower()
            if emp_status and required_status and emp_status != required_status:
                return False, _(
                    "This leave type is restricted to employees with marital status: {status}."
                ).format(status=condition.value)

        elif ctype == "nationality":
            emp_country = (getattr(employee, "country", None) or "").lower()
            required_country = (condition.value or "").lower()
            if emp_country and required_country and emp_country != required_country:
                return False, _(
                    "This leave type is restricted to employees with nationality: {nationality}."
                ).format(nationality=condition.value)

        elif ctype == "department":
            dept = None
            work_info = getattr(employee, "employee_work_info", None)
            if work_info:
                dept_obj = getattr(work_info, "department_id", None)
                if dept_obj:
                    dept = str(dept_obj).lower()
            required_dept = (condition.value or "").lower()
            if dept and required_dept and dept != required_dept:
                return False, _(
                    "This leave type is restricted to employees in the {department} department."
                ).format(department=condition.value)

        elif ctype == "employment_type":
            emp_type = None
            work_info = getattr(employee, "employee_work_info", None)
            if work_info:
                emp_type_obj = getattr(work_info, "employee_type_id", None)
                if emp_type_obj:
                    emp_type = str(emp_type_obj).lower()
            required_type = (condition.value or "").lower()
            if emp_type and required_type and emp_type != required_type:
                return False, _(
                    "This leave type is restricted to employees with employment type: {emp_type}."
                ).format(emp_type=condition.value)

        elif ctype == "grade":
            grade = None
            work_info = getattr(employee, "employee_work_info", None)
            if work_info:
                grade_obj = getattr(work_info, "job_position_id", None)
                if grade_obj:
                    grade = str(grade_obj).lower()
            required_grade = (condition.value or "").lower()
            if grade and required_grade and grade != required_grade:
                return False, _(
                    "This leave type is restricted to employees with grade: {grade}."
                ).format(grade=condition.value)

    return True, None


def has_sufficient_leave_balance(available_leave, requested_days) -> bool:
    """
    Gate used by leave_request_approve before deducting balance.

    Returns True when available_days + carryforward_days covers requested_days.
    """
    total = (available_leave.available_days or 0) + (
        available_leave.carryforward_days or 0
    )
    return total >= float(requested_days or 0)


def get_condition_display_choices():
    """
    Returns a dict of {condition_type: suggested value choices} for UI hints.
    """
    return {
        "gender": [("male", _("Male")), ("female", _("Female")), ("other", _("Other"))],
        "marital_status": [
            ("single", _("Single")),
            ("married", _("Married")),
            ("divorced", _("Divorced")),
        ],
        "once_per_employment": [],
        "nationality": [],
        "department": [],
        "employment_type": [],
        "grade": [],
        "service_duration": [],
    }


PROVIDED_RESET = "Leave reset provided"
PROVIDED_EXPIRY = "Carryforward expired provided"
PROVIDED_TAKEN = "Forecasted leave taken"
PROVIDED_REFUND = "Forecasted leave refunded"
PROVIDED_UNDONE = "Leave approval undone"


def provide_resets(available_leave, balance):
    """
    Bring a balance forward to the cycle of a later date, in memory: every reset (and carryforward expiry) between
    now and then is applied, the way the scheduler would on each of those days, and the next reset moves to the
    one after that cycle. The scheduler therefore never runs them again. The resets are written to the balance's
    history, one row each, when the balance is saved (see ``AvailableLeave.save``).
    """
    steps = balance.steps
    if not steps:
        return
    resets = [step["date"] for step in steps if step["kind"] == "reset"]
    following = forecast.reset_after(available_leave, resets[-1]) if resets else None
    available_leave._provided_steps = [
        {
            "date": step["date"],
            "reason": f"{PROVIDED_RESET if step['kind'] == 'reset' else PROVIDED_EXPIRY}: {step['date'].isoformat()}",
            "available": step["allowance"],
            "carryforward": step["carryforward"],
        }
        for step in steps
    ]
    last = steps[-1]
    available_leave.available_days = last["allowance"]
    available_leave.carryforward_days = last["carryforward"]
    if following:
        available_leave.reset_date = following
    if last["kind"] == "expiry" or any(step["kind"] == "expiry" for step in steps):
        expiry = next(step["date"] for step in steps if step["kind"] == "expiry")
        available_leave.expired_date = available_leave.next_expiry_date(expiry)


def charge_leave_request(
    leave_request, available_leave, carryforward_first=False, result=None
):
    """
    Take the days of an approved request from the balance.

    A leave that ends after the balance's next reset is charged to the cycle that reset starts, so the balance is
    first brought forward to that cycle (``provide_resets``) and the days come out of it; the request remembers the
    cycle in ``provided_cycle``. So does a later leave of a cycle the balance was already brought forward to: its
    days come out of what was brought (``forecast.brought_forward``). Anything else comes out of the balance now. Available days go first (carryforward
    first with ``carryforward_first``) and the split is kept on the request for a refund. Nothing is saved: the
    caller saves both. Returns the ``forecast.Check`` that decided it.
    """
    days = leave_request.requested_days or 0
    result = result or forecast.check(
        available_leave, leave_request.end_date, days, exclude=leave_request
    )
    leave_request.provided_cycle = None
    if result.ahead:
        provide_resets(available_leave, result.balance)
        leave_request.provided_cycle = result.balance.cycle_start
        available_leave._change_reason = (
            f"{PROVIDED_TAKEN}: {result.balance.cycle_start.isoformat()}"
        )
    elif result.ok and available_leave.leave_type_id.limit_leave:
        cycle = forecast.cycle_of(available_leave, leave_request.end_date)
        if cycle:
            leave_request.provided_cycle = cycle
            available_leave._change_reason = f"{PROVIDED_TAKEN}: {cycle.isoformat()}"
    usable = available_leave.available_days
    if compensatory_credits.tracked(available_leave.leave_type_id):
        usable = min(usable, result.balance.available)
    if carryforward_first:
        from_carryforward = min(days, available_leave.carryforward_days)
        available_leave.carryforward_days -= from_carryforward
        available_leave.available_days -= days - from_carryforward
        leave_request.approved_carryforward_days = from_carryforward
        leave_request.approved_available_days = days - from_carryforward
    elif days > usable:
        rest = days - usable
        leave_request.approved_available_days = usable
        available_leave.available_days -= usable
        available_leave.carryforward_days -= rest
        leave_request.approved_carryforward_days = rest
    else:
        available_leave.available_days -= days
        leave_request.approved_available_days = days
    return result


def refund_leave_days(leave_request, available_leave):
    """
    Give the days of a rejected or cancelled leave back to its balance (in memory; the caller saves it).

    A leave that was approved ahead of its cycle brought the balance forward, so when nothing has touched the
    balance since and that cycle has not started, the balance goes back to what it was before the approval: the
    resets taken in advance are taken back with it. Otherwise the days are simply added back.
    """
    if not rewind_provided(leave_request, available_leave):
        available_leave.available_days += compensatory_credits.refundable(
            leave_request, restore=True
        )
        available_leave.carryforward_days += leave_request.approved_carryforward_days
        if leave_request.provided_cycle:
            # Dated by the cycle it was charged to, so the ledger puts it after that leave's own row.
            available_leave._change_reason = (
                f"{PROVIDED_REFUND}: {leave_request.provided_cycle.isoformat()}"
            )
    leave_request.approved_available_days = 0
    leave_request.approved_carryforward_days = 0


def rewind_provided(leave_request, available_leave):
    """
    Put a balance back as it was before the approval of ``leave_request`` brought it forward. Only when that
    approval is the latest thing in the balance's history, so nothing later is lost. Returns whether it did.
    """
    cycle = leave_request.provided_cycle
    if not cycle or cycle <= timezone.localdate():
        return False
    rows = list(available_leave.history.order_by("-history_id"))
    if (
        not rows
        or rows[0].history_change_reason != f"{PROVIDED_TAKEN}: {cycle.isoformat()}"
    ):
        return False
    index = 1
    while index < len(rows) and (rows[index].history_change_reason or "").startswith(
        (PROVIDED_RESET, PROVIDED_EXPIRY)
    ):
        index += 1
    if index == 1 or index >= len(rows):
        return False  # nothing was brought forward, or no earlier state to go back to
    before = rows[index]
    available_leave.available_days = before.available_days
    available_leave.carryforward_days = before.carryforward_days
    available_leave.expired_date = before.expired_date
    # The next reset was the first one the approval brought forward. (The old history row can hold an earlier
    # date if the schedule was changed since, because that change is not a save of the balance.)
    from leave.models import provided_date

    first_reset = next(
        (
            provided_date(row.history_change_reason)
            for row in reversed(rows[1:index])
            if (row.history_change_reason or "").startswith(PROVIDED_RESET)
        ),
        None,
    )
    available_leave.reset_date = first_reset or before.reset_date
    available_leave._change_reason = (
        f"{PROVIDED_UNDONE}: resets brought forward were taken back"
    )
    return True


# ---------------------------------------------------------------------------
# Decisions
#
# The web views, the forms, the bulk actions and the API all decide through the functions below. Each one locks the
# request and the balance of the employee it is for, reads them again, checks the state, and saves both together, so
# a request is decided once and its balance moves once. Whether the caller may reach the request at all (permission,
# manager, named approver) stays with the view; that nobody decides on an own request is asked here.
# ---------------------------------------------------------------------------

NO_BALANCE = _("No available leave record found for this employee and leave type.")
NOT_ENOUGH = _("Does not have sufficient leave balance for the requested dates.")
NOT_FOUND = _("No leave request found matching the query.")
CANCELLATION_PENDING = _("Decide on the pending cancellation request instead.")


@dataclass
class Decision:
    """What came of a decision. ``message`` says why nothing was changed."""

    done: bool = False
    message: object = ""
    record: object = None
    finished: bool = False  # a leave request: the last open stage was approved
    next_approver: object = None
    ahead: bool = False  # not decided yet: the approver sees the forecast first
    shortage: object = None  # the ``forecast.Check`` the balance failed
    available_leave: object = None

    def __bool__(self):
        return self.done


def _locked(model, pk):
    """The row of ``model`` as it is stored now, locked for this transaction; None when there is none."""
    return model._base_manager.select_for_update().filter(pk=pk).first()


def lock_waiting(record):
    """
    Is ``record`` (a leave, allocation or compensatory request) still waiting for a decision? Its row stays locked for
    the transaction this is called in, so an edit can't be saved over a decision made in the meantime.
    """
    stored = _locked(type(record), record.pk)
    return stored is not None and stored.status == "requested"


def lock_balance(record):
    """The balance the days of ``record`` come from or go to (its employee, its leave type), locked."""
    from leave.models import AvailableLeave

    return (
        AvailableLeave._base_manager.select_for_update()
        .filter(
            leave_type_id=record.leave_type_id_id, employee_id=record.employee_id_id
        )
        .first()
    )


def _open_stage(user, leave_request):
    """
    The stages of the approval chain that ``user`` closes by approving now, and why they may not.

    The stages are approved in their order: a manager closes the first open one, and the ones right after it that are
    theirs too. A superuser closes them all. A stage of the employee who asked is closed when the request is made
    (``auto_approve_self_approval_stage``), so when no stage belongs to anybody else, somebody with the permission
    decides. Returns (stages, error); no stage at all means there is no chain, or that none of it is open.
    """
    from leave.models import LeaveRequestConditionApproval

    stages = list(
        LeaveRequestConditionApproval.objects.filter(
            leave_request_id=leave_request
        ).order_by("sequence", "pk")
    )
    still_open = [stage for stage in stages if not stage.is_approved]
    if not stages or user.is_superuser:
        return still_open, None
    employee = employee_of(user)
    own = employee.pk if employee else None
    if not still_open:
        others = {stage.manager_id_id for stage in stages} - {
            leave_request.employee_id_id
        }
        if own in others or holds_permission_on(
            user, "leave.change_leaverequest", leave_request
        ):
            return [], None
        return [], _("You are not an approver for this leave request.")
    mine = [stage for stage in stages if stage.manager_id_id == own]
    if not mine:
        return [], _("You are not an approver for this leave request.")
    if all(stage.is_approved for stage in mine):
        return [], _("You have already approved this leave request.")
    if still_open[0].manager_id_id != own:
        return [], _("An earlier approver has not approved this leave request yet.")
    closing = []
    for stage in still_open:
        if stage.manager_id_id != own:
            break
        closing.append(stage)
    return closing, None


def _reset_to_approve(user, available_leave, leave_request):
    """
    Reset the balance today so a request that doesn't fit can be approved from the fresh one. Rolled back, and
    ``None`` returned, if it still would not fit. Otherwise returns the new check.
    """
    from leave.methods import reset_balance_now
    from leave.models import LeaverequestComment

    try:
        with transaction.atomic():
            reset_balance_now(
                available_leave, gettext_noop("Leave reset early to approve a request")
            )
            result = forecast.check(
                available_leave,
                leave_request.end_date,
                leave_request.requested_days,
                exclude=leave_request,
            )
            if not result.ok:
                raise ValueError("still short")
            approver = employee_of(user)
            if approver:
                LeaverequestComment.objects.create(
                    request_id=leave_request,
                    employee_id=approver,
                    comment=_("Balance reset early to approve this request"),
                )
            return result
    except ValueError:
        available_leave.refresh_from_db()
        return None


@transaction.atomic
def approve_leave_request(
    user, pk, *, reset_now=False, ask_first=False, carryforward_first=False
):
    """
    Approve a waiting leave request, or the stage of its approval chain that is the caller's.

    The leave is approved, and its days taken from the balance, when no stage is open any more. ``reset_now`` lets
    the balance be reset today when it falls short; ``ask_first`` returns without deciding when the approval would
    bring the balance forward, so the approver can be shown the forecast.
    """
    from leave.models import LeaveRequest, LeaveRequestConditionApproval

    leave_request = _locked(LeaveRequest, pk)
    if leave_request is None:
        return Decision(message=NOT_FOUND)
    outcome = Decision(record=leave_request)
    if leave_request.status == "cancel_requested":
        # Approving again would take the days a second time.
        outcome.message = CANCELLATION_PENDING
    elif leave_request.status == "approved":
        outcome.message = _("Leave request already approved")
    elif leave_request.status != "requested":
        outcome.message = _("Only a waiting leave request can be approved.")
    elif is_own_request(user, leave_request) and not user.is_superuser:
        outcome.message = OWN_REQUEST
    if outcome.message:
        return outcome
    available_leave = outcome.available_leave = lock_balance(leave_request)
    if available_leave is None:
        outcome.message = NO_BALANCE
        return outcome
    closing, outcome.message = _open_stage(user, leave_request)
    if outcome.message:
        return outcome
    # Judged by the balance of the day the leave ends, after any reset before it.
    result = forecast.check(
        available_leave,
        leave_request.end_date,
        leave_request.requested_days,
        exclude=leave_request,
    )
    if (
        not result.ok
        and reset_now
        and result.can_reset_now
        and holds_permission_on(user, "leave.change_availableleave", leave_request)
    ):
        result = _reset_to_approve(user, available_leave, leave_request) or result
    if not result.ok:
        outcome.shortage = result
        outcome.message = _(
            "%(employee)s don't have enough leave days to approve the request.."
        ) % {"employee": leave_request.employee_id}
        return outcome
    if ask_first and result.ahead:
        outcome.ahead = True
        return outcome

    decide(user, leave_request, "approved")
    LeaveRequestConditionApproval.objects.filter(
        pk__in=[stage.pk for stage in closing]
    ).update(is_approved=True)
    waiting = (
        LeaveRequestConditionApproval.objects.filter(
            leave_request_id=leave_request, is_approved=False
        )
        .order_by("sequence", "pk")
        .first()
    )
    outcome.done = True
    if waiting:
        outcome.next_approver = waiting.manager_id
        return outcome
    charge_leave_request(
        leave_request,
        available_leave,
        carryforward_first=carryforward_first,
        result=result,
    )
    leave_request.status = "approved"
    leave_request.save()
    compensatory_credits.consume(leave_request, available_leave)
    available_leave.save()
    outcome.finished = True
    return outcome


@transaction.atomic
def reject_leave_request(user, pk, reason=None):
    """
    Reject a waiting leave request, or an approved one, whose days then go back to the balance of the employee.

    An own request that waits may be taken back like this; an own approved leave is given back through a
    cancellation, which somebody else decides on.
    """
    from leave.models import LeaveRequest, LeaveRequestConditionApproval

    leave_request = _locked(LeaveRequest, pk)
    if leave_request is None:
        return Decision(message=NOT_FOUND)
    outcome = Decision(record=leave_request)
    was_approved = leave_request.status == "approved"
    if leave_request.status == "cancel_requested":
        outcome.message = CANCELLATION_PENDING
    elif leave_request.status == "rejected":
        outcome.message = _("Leave request already rejected.")
    elif leave_request.status not in ("requested", "approved"):
        outcome.message = _("This leave request can't be rejected.")
    elif was_approved and not decide(user, leave_request, "rejected"):
        outcome.message = OWN_REQUEST
    if outcome.message:
        return outcome
    if was_approved:
        available_leave = lock_balance(leave_request)
        if available_leave is None:
            outcome.message = NO_BALANCE
            return outcome
        refund_leave_days(leave_request, available_leave)
        available_leave.save()
    employee = employee_of(user)
    if employee and not user.is_superuser:
        LeaveRequestConditionApproval.objects.filter(
            leave_request_id=leave_request, manager_id=employee
        ).update(is_approved=False, is_rejected=True)
    leave_request.status = "rejected"
    if reason:
        leave_request.reject_reason = reason
    leave_request.save()
    outcome.done = outcome.finished = True
    return outcome


def approve_without_decision(leave_request):
    """
    Grant a request of a leave type that needs no approval: its days are taken and it is saved as approved, together.
    Returns False, with nothing saved, when the balance does not cover it any more.
    """
    with transaction.atomic():
        available_leave = lock_balance(leave_request)
        if available_leave is None:
            return False
        # The days are otherwise only known once the request is saved.
        leave_request.calculate_effective_requested_days()
        result = forecast.check(
            available_leave,
            leave_request.end_date,
            leave_request.requested_days,
            exclude=leave_request,
        )
        if not result.ok:
            return False
        charge_leave_request(leave_request, available_leave, result=result)
        leave_request.status = "approved"
        leave_request.save()
        compensatory_credits.consume(leave_request, available_leave)
        available_leave.save()
    return True


def save_new_leave_request(leave_request):
    """
    Save a request that was just made: granted at once when its leave type needs no approval, else waiting for a
    decision. Returns False, with nothing saved, when the balance does not cover it any more.
    """
    if leave_request.leave_type_id.require_approval == "no":
        return approve_without_decision(leave_request)
    leave_request.save()
    return True


def may_edit_leave_request(user, leave_request):
    """
    May this request still be edited, as far as its state is concerned?

    A waiting one, yes: who may is up to the view. One that waits for a decision on its cancellation, no. A decided one
    only by somebody who holds the permission to change leave requests and is not the employee it is for (a superuser
    may correct an own one).
    """
    if leave_request.status == "requested":
        return True
    if leave_request.status == "cancel_requested":
        return False
    return holds_permission_on(user, "leave.change_leaverequest", leave_request) and (
        user.is_superuser or not is_own_request(user, leave_request)
    )


def save_edited_leave_request(user, leave_request):
    """
    Save the changes a form made to ``leave_request``. Returns (saved, error).

    A corrected text or attachment leaves the state and the balance alone. When the days of an approved leave change,
    the days taken for it go back to the balance they came from and the leave waits for approval again; a leave type
    that needs no approval is charged for the new days at once.
    """
    from leave.models import LeaveRequest

    with transaction.atomic():
        stored = _locked(LeaveRequest, leave_request.pk)
        if stored is None:
            return False, NOT_FOUND
        if stored.status != leave_request.status or not may_edit_leave_request(
            user, stored
        ):
            return False, _("You can't update this leave request...")
        moved = leave_request.differs_from(stored)
        if stored.status != "approved" or not moved:
            leave_request.save()
            return True, None
        available_leave = lock_balance(stored)
        if available_leave is None:
            return False, NO_BALANCE
        refund_leave_days(stored, available_leave)
        available_leave.save()
        leave_request.approved_available_days = 0
        leave_request.approved_carryforward_days = 0
        leave_request.provided_cycle = None
        leave_request.status = "requested"
        if leave_request.leave_type_id.require_approval == "no":
            if not approve_without_decision(leave_request):
                transaction.set_rollback(True)
                return False, NOT_ENOUGH
        else:
            leave_request.save()
    return True, None


def _days_asked(record):
    """The days of an allocation or compensatory request when they are more than none, else None."""
    days = record.requested_days
    return days if days is not None and 0 < days < float("inf") else None


def _give_days(record, days):
    """Add ``days`` to the balance ``record`` is about, which is made when there is none yet."""
    from leave.models import AvailableLeave

    available_leave = lock_balance(record)
    if available_leave is None:
        available_leave = AvailableLeave(
            leave_type_id=record.leave_type_id, employee_id=record.employee_id
        )
    available_leave.available_days = (available_leave.available_days or 0) + days
    available_leave.save()
    return available_leave


def _take_days_back(record, days):
    """Take ``days`` back from the balance ``record`` is about: from the available days first, then from what was
    carried forward, and never below zero."""
    available_leave = lock_balance(record)
    if available_leave is None:
        return
    days = compensatory_credits.revoke(record, available_leave, days)
    if days is None:
        return _("Cancel the leave using this credit before rejecting the award.")
    if not days:
        return
    from_available = min(days, max(available_leave.available_days, 0))
    available_leave.available_days = max(available_leave.available_days - days, 0)
    available_leave.carryforward_days = max(
        available_leave.carryforward_days - (days - from_available), 0
    )
    available_leave.save()


def _approve_days(user, record):
    """Approve a request for more leave days (an allocation or a compensatory request)."""
    stored = _locked(type(record), record.pk)
    outcome = Decision(record=stored)
    if stored is None:
        outcome.message = _("The request was not found.")
        return outcome
    days = _days_asked(stored)
    if stored.status != "requested":
        outcome.message = _("This request is not waiting for a decision.")
    elif days is None:
        outcome.message = _("The requested days must be more than zero.")
    elif not decide(user, stored, "approved"):
        outcome.message = OWN_REQUEST
    if outcome.message:
        return outcome
    outcome.available_leave = _give_days(stored, days)
    stored.status = "approved"
    stored.save()
    outcome.done = outcome.finished = True
    return outcome


def _reject_days(user, record, reason, take_back):
    """
    Reject a request for more leave days. Days that were already given are taken back with ``take_back``. Giving an
    own request up is no gain for anybody, so it is not refused here; that of a superuser is recorded.
    """
    stored = _locked(type(record), record.pk)
    outcome = Decision(record=stored)
    if stored is None:
        outcome.message = _("The request was not found.")
        return outcome
    was_approved = stored.status == "approved"
    if stored.status not in ("requested", "approved"):
        outcome.message = _("This request is already decided.")
        return outcome
    if was_approved:
        error = take_back(stored, stored.requested_days or 0)
        if error:
            outcome.message = error
            return outcome
    decide(user, stored, "rejected")
    stored.status = "rejected"
    if reason:
        stored.reject_reason = reason
    stored.save()
    outcome.done = outcome.finished = True
    return outcome


def _take_allocation_back(record, days):
    """Take an allocation back from the available days, never below zero."""
    available_leave = lock_balance(record)
    if available_leave is not None:
        available_leave.available_days = max(0, available_leave.available_days - days)
        available_leave.save()


@transaction.atomic
def approve_allocation(user, allocation_request):
    """Approve a leave allocation request: its days are added to the balance of its employee, once."""
    return _approve_days(user, allocation_request)


@transaction.atomic
def reject_allocation(user, allocation_request, reason=None):
    """Reject a leave allocation request; the days of an approved one are taken back."""
    return _reject_days(user, allocation_request, reason, _take_allocation_back)


@transaction.atomic
def approve_compensatory(user, compensatory_request):
    """
    Approve a compensatory leave request: its days are added to the balance of its employee, once. A day worked that
    an approved request already counted is not counted again.
    """
    from employee.models import Employee

    model = type(compensatory_request)
    # The requests of one employee are decided one after the other.
    _locked(Employee, compensatory_request.employee_id_id)
    worked = model.attendance_id.through.objects.filter(
        compensatoryleaverequest_id=compensatory_request.pk
    ).values("attendance_id")
    if (
        model._base_manager.filter(status="approved", attendance_id__in=worked)
        .exclude(pk=compensatory_request.pk)
        .exists()
    ):
        return Decision(
            record=compensatory_request,
            message=_("This attendance is already converted to compensatory leave."),
        )
    outcome = _approve_days(user, compensatory_request)
    if outcome.done:
        compensatory_credits.award(outcome.record, outcome.available_leave)
    return outcome


@transaction.atomic
def reject_compensatory(user, compensatory_request, reason=None):
    """Reject a compensatory leave request; only the days of an approved one are taken back."""
    return _reject_days(user, compensatory_request, reason, _take_days_back)
