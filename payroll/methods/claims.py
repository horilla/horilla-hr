"""
The status of a claim: an expense, or leave days or bonus points paid out.

A claim is requested, then approved or rejected, and an approved one may still be
rejected until its payout is on a payslip. An approval takes the days or points and
makes the payout, an allowance for the next payslip; a rejection after that takes the
payout away and gives the days or points back. ``Reimbursement.save()`` and
``delete()`` use the functions below, so this happens once for each claim, whichever
page, form or API call it came from, and also when two people decide at the same time.

``decide_claim`` is the decision of a person, for the pages and the API.
"""

import math

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from employee.models import BonusPoint
from horilla.company_scope import holds_permission_on
from horilla.methods import is_choice
from horilla.own_request import OWN_REQUEST, decide, employee_of

# What may follow a status. A rejected claim is closed; the employee files a new one.
NEXT = {
    "requested": ("approved", "rejected"),
    "approved": ("rejected",),
    "rejected": (),
}
NOT_ENOUGH_POINTS = _("The employee does not have that many bonus points to encash.")
NOT_ENOUGH_DAYS = _("The employee does not have that many leave days to encash.")
NO_POINTS = _("The request has no bonus points to encash.")
NO_DAYS = _("The request has no leave days to encash.")


class ClaimNotFound(Exception):
    """There is no such claim, or not for this person."""


def lock_claim(pk):
    """The stored claim, held until the end of the transaction."""
    from payroll.models.models import Reimbursement

    return Reimbursement._base_manager.select_for_update().filter(pk=pk).first()


def decide_claim(user, pk, status, amount=None):
    """
    Approve or reject a claim as ``user``. ``amount`` is what an encashment pays when
    it differs from the claim. Raises ``ClaimNotFound``, or a ValidationError with the
    reason; nothing is changed then.
    """
    from payroll.models.models import Reimbursement

    if not is_choice(Reimbursement, "status", status):
        raise ValidationError(_("This is not a valid status."))
    if not Reimbursement.objects.filter(pk=pk).exists():
        raise ClaimNotFound
    with transaction.atomic():
        claim = lock_claim(pk)
        if claim is None or not holds_permission_on(
            user, "payroll.change_reimbursement", claim
        ):
            raise ClaimNotFound
        if status == claim.status == "requested":
            return claim
        check_next(claim.status, status)
        if status == "approved":
            if not decide(user, claim, "approved"):
                raise ValidationError(OWN_REQUEST)
            if amount not in (None, "") and claim.type != "reimbursement":
                claim.amount = parse_amount(amount)
            claim.approved_by = employee_of(user)
        claim.status = status
        claim.save()
    return claim


def check_next(old, new):
    """Refuse a status that does not follow the stored one."""
    if new not in NEXT.get(old, ()):
        raise ValidationError(
            _("The request is already %(status)s."),
            params={"status": _status_label(old)},
        )


def _status_label(status):
    from payroll.models.models import Reimbursement

    return str(dict(Reimbursement.status_types).get(status, status)).lower()


def parse_amount(value):
    """An amount that was sent as a number or as text."""
    try:
        if isinstance(value, bool):
            raise ValueError
        amount = float(value)
        if not math.isfinite(amount) or amount < 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError) as error:
        raise ValidationError(
            _("The amount must be a number of zero or more.")
        ) from error
    return amount


def quantity_problems(
    kind, employee, *, amount=None, points=None, leave_type=None, days=0, carried=0
):
    """What is wrong with the quantities of a requested claim, by field name."""
    problems = {}
    if kind == "reimbursement":
        if amount is not None and not _is_quantity(amount):
            problems["amount"] = _("Value can't be negative.")
    elif kind == "bonus_encashment":
        balance = BonusPoint.objects.filter(employee_id=employee).first()
        if not points or points <= 0:
            problems["bonus_to_encash"] = _(
                "Points must be greater than zero to redeem."
            )
        elif balance is None or balance.points < points:
            problems["bonus_to_encash"] = _("Not enough bonus points to redeem")
    elif kind == "leave_encashment":
        balance = leave_type and (
            leave_type.employee_available_leave.filter(
                employee_id=employee,
                total_leave_days__gte=1,
                leave_type_id__is_encashable=True,
            ).first()
        )
        if not balance:
            problems["leave_type_id"] = _("This leave type is not encashable")
            return problems
        for field, wanted, available, message in (
            (
                "cfd_to_encash",
                carried or 0,
                balance.carryforward_days,
                _("Not enough carryforward days to redeem"),
            ),
            (
                "ad_to_encash",
                days or 0,
                balance.available_days,
                _("Not enough available days to redeem"),
            ),
        ):
            if not _is_quantity(wanted):
                problems[field] = _("Value can't be negative.")
            elif wanted != half_days(wanted):
                problems[field] = _("Only whole and half days can be encashed.")
            elif wanted > available:
                problems[field] = message
        if not problems and not (days or carried):
            problems["ad_to_encash"] = _("Enter the days to encash.")
    return problems


def half_days(days):
    """``days`` as they are taken from the balance: in halves, and never negative."""
    return max(round(days * 2) / 2, 0)


def _is_quantity(number):
    return math.isfinite(number) and number >= 0


# ---- what a status does; called with the claim held by lock_claim -----------------


def pay_out(claim):
    """Take the days or points of ``claim`` and return the allowance that pays it."""
    from payroll.models.models import Allowance
    from payroll.system_components import policy_fields

    if not _is_quantity(claim.amount or 0):
        raise ValidationError(_("The amount must be a number of zero or more."))
    if claim.type == "bonus_encashment":
        balance = _lock_points(claim)
        points = claim.bonus_to_encash
        if points == 0:
            raise ValidationError(NO_POINTS)
        if balance is None or not 0 < points <= balance.points:
            raise ValidationError(NOT_ENOUGH_POINTS)
        balance.points -= points
        balance.reason = "bonus points has been redeemed."
        balance.save()
    elif claim.type == "leave_encashment":
        balance = _lock_days(claim)
        days, carried = claim.ad_to_encash, claim.cfd_to_encash
        if days == carried == 0:
            raise ValidationError(NO_DAYS)
        if (
            balance is None
            or not 0 <= days <= balance.available_days
            or not 0 <= carried <= balance.carryforward_days
        ):
            raise ValidationError(NOT_ENOUGH_DAYS)
        balance.available_days -= days
        balance.carryforward_days -= carried
        balance.save()

    payout = Allowance()
    payout.one_time_date = claim.allowance_on
    payout.title = claim.title
    payout.only_show_under_employee = True
    payout.include_active_employees = False
    payout.amount = claim.amount
    # An expense paid back, leave cashed in and bonus points cashed in are three
    # different things for tax. Each follows its own standard component.
    for field, value in policy_fields(claim.type, employee=claim.employee_id).items():
        setattr(payout, field, value)
    payout.save()
    payout.include_active_employees = False
    payout.specific_employees.add(claim.employee_id)
    payout.save()
    return payout


def take_back(claim):
    """Remove the payout of the stored ``claim`` and give the days or points back."""
    if claim.allowance_id_id and _is_on_a_payslip(claim):
        raise ValidationError(
            _(
                "The payout of this request is on a payslip. Delete that payslip "
                "first, or correct the amount with the next one."
            )
        )
    if claim.type == "bonus_encashment":
        balance = _lock_points(claim)
        if balance is not None:
            balance.points += claim.bonus_to_encash
            balance.reason = "bonus points has been given back."
            balance.save()
    elif claim.type == "leave_encashment":
        balance = _lock_days(claim)
        if balance is not None:
            balance.available_days += claim.ad_to_encash
            balance.carryforward_days += claim.cfd_to_encash
            balance.save()
    if claim.allowance_id_id:
        claim.allowance_id.delete()


def _lock_points(claim):
    return (
        BonusPoint._base_manager.select_for_update()
        .filter(employee_id=claim.employee_id_id)
        .first()
    )


def _lock_days(claim):
    if not apps.is_installed("leave"):
        return None
    AvailableLeave = apps.get_model("leave", "AvailableLeave")
    return (
        AvailableLeave._base_manager.select_for_update()
        .filter(
            employee_id=claim.employee_id_id,
            leave_type_id=getattr(claim, "leave_type_id_id", None),
        )
        .first()
    )


def _is_on_a_payslip(claim):
    from payroll.models.models import Payslip

    stored = Payslip._base_manager.filter(employee_id=claim.employee_id_id)
    return any(
        isinstance(line, dict) and line.get("allowance_id") == claim.allowance_id_id
        for pay_head in stored.values_list("pay_head_data", flat=True)
        if isinstance(pay_head, dict)
        for lines in pay_head.values()
        if isinstance(lines, list)
        for line in lines
    )
