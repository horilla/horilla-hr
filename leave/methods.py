from datetime import date, datetime, timedelta

import pandas as pd
from django.apps import apps
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from base.models import Holidays
from employee.models import Employee
from horilla.methods import get_horilla_model_class
from horilla.upload_limits import limit


def exclude_disabled_compensatory_leave(queryset):
    """Hide the Compensatory Leave type unless the feature is actually
    enabled.
    """
    setting = apps.get_model("leave", "LeaveGeneralSetting").objects.first()
    if setting and setting.compensatory_leave:
        return queryset
    return queryset.exclude(is_compensatory_leave=True)


def calculate_requested_days(
    start_date, end_date, start_date_breakdown, end_date_breakdown
):
    if start_date == end_date:
        return (
            1
            if start_date_breakdown == "full_day" and end_date_breakdown == "full_day"
            else 0.5
        )

    # Count full days between the two dates, excluding start and end
    middle_days = (end_date - start_date).days - 1

    # Count start and end days
    start_day_value = 1 if start_date_breakdown == "full_day" else 0.5
    end_day_value = 1 if end_date_breakdown == "full_day" else 0.5

    return middle_days + start_day_value + end_day_value


def leave_too_long(start_date, end_date):
    """
    The message for a leave that is longer than HORILLA_MAX_PERIOD_DAYS, else None.
    Its days are looked at one by one, for the holidays, the days off and the clashes.
    """
    most = limit("HORILLA_MAX_PERIOD_DAYS")
    if start_date and end_date and (end_date - start_date).days >= most:
        return _("A leave can be at most %(days)s days long.") % {"days": most}
    return None


def holiday_names_between(start_date, end_date, employee=None):
    """The names of the holidays of these days, in the order of the days, each once."""
    holidays = Holidays.objects.filter(
        Q(start_date__lte=end_date, end_date__gte=start_date) | Q(recurring=True)
    )
    if employee is not None:
        holidays = holidays.filter(Q(is_specific=False) | Q(employees=employee))
    holidays = list(holidays if holidays.ordered else holidays.order_by("pk"))
    names = []
    for i in range((end_date - start_date).days + 1):
        day = start_date + timedelta(days=i)
        for holiday in holidays:
            first = holiday.start_date
            if first <= day <= (holiday.end_date or date.min) or (
                holiday.recurring and (first.month, first.day) == (day.month, day.day)
            ):
                if holiday.name not in names:
                    names.append(holiday.name)
                break
    return names


def holiday_dates_list(holidays):
    """
    :return: This function returns a list of all holiday dates.
    """
    holiday_dates = []
    for holiday in holidays:
        holiday_start_date = holiday.start_date
        holiday_end_date = holiday.end_date or holiday_start_date
        holiday_dates.extend(
            holiday_start_date + timedelta(i)
            for i in range((holiday_end_date - holiday_start_date).days + 1)
        )
    return holiday_dates


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def excluded_leave_dates(employee, start_date, end_date, leave_type):
    """
    The dates of a leave that its type does not take as leave.

    Parameters:
        employee: an Employee instance or id, or None for the company-wide holidays
            and company leave.
        start_date: first date of the leave.
        end_date: last date of the leave, or None for a single day.
        leave_type: the LeaveType; its exclude_holiday and exclude_company_leave decide.

    Returns:
        set of dates inside the leave.
    """
    if (
        leave_type.exclude_holiday != "yes"
        and leave_type.exclude_company_leave != "yes"
    ):
        return set()
    from attendance.methods.leave_days import excluded_dates, exclusion_sets
    from base.methods import get_company_leave_dates, get_holiday_dates

    start = _as_date(start_date)
    end = _as_date(end_date or start_date)
    if employee:
        if isinstance(employee, str) and employee.isdigit():
            employee = int(employee)
        holidays, week_offs = exclusion_sets(employee, start, end)
    else:
        holidays = set(get_holiday_dates(start, end))
        week_offs = {
            leave_date
            for year in range(start.year, end.year + 1)
            for leave_date in get_company_leave_dates(year)
        }
    return {
        leave_date
        for leave_date in excluded_dates(leave_type, holidays, week_offs)
        if start <= leave_date <= end
    }


def effective_requested_days(
    employee,
    start_date,
    end_date,
    leave_type,
    start_date_breakdown="full_day",
    end_date_breakdown="full_day",
):
    """
    The days a leavakes from the balance.

    Parameters:
        employee: an Employee instance or id, or None for the company-wide holidays
            and company leave.
        start_date: first date of the leave.
        end_date: last date of the leave, or None for a single day.
        leave_type: the LeaveType.
        start_date_breakdown: "full_day" or a half day, for the first date.
        end_date_breakdown: "full_day" or a half day, for the last date.

    Returns:
        the requested days less the days the leave type excludes. An excluded date that
        is a half day at either end takes off half a day.
    """
    start = _as_date(start_date)
    end = _as_date(end_date or start_date)
    days = calculate_requested_days(
        start, end, start_date_breakdown, end_date_breakdown
    )
    for leave_date in excluded_leave_dates(employee, start, end, leave_type):
        half = (leave_date == start and start_date_breakdown != "full_day") or (
            leave_date == end and end_date_breakdown != "full_day"
        )
        days -= 0.5 if half else 1
    return days


def get_leave_day_attendance(employee, comp_id=None):
    """
    This function returns a queryset of the employee's validated attendances that fall on
    a non-working day in the roster, leaving out those already in a compensatory request.

    Parameters:
        employee: the Employee.
        comp_id: id of a compensatory request whose attendances stay eligible.

    Returns:
        queryset of Attendance.
    """
    from base.methods import resolve_days

    Attendance = get_horilla_model_class(app_label="attendance", model="attendance")
    from leave.models import CompensatoryLeaveRequest

    attendances_to_exclude = Attendance.objects.none()  # Empty queryset to start with
    # Check for compensatory leave requests that are not rejected and not the current one
    if (
        CompensatoryLeaveRequest.objects.filter(employee_id=employee)
        .exclude(Q(id=comp_id) | Q(status="rejected"))
        .exists()
    ):
        comp_leave_reqs = CompensatoryLeaveRequest.objects.filter(
            employee_id=employee
        ).exclude(Q(id=comp_id) | Q(status="rejected"))
        for req in comp_leave_reqs:
            attendances_to_exclude |= req.attendance_id.all()
    candidates = Attendance.objects.filter(
        employee_id=employee, attendance_validated=True
    ).exclude(id__in=attendances_to_exclude.values_list("id", flat=True))
    dates = set(candidates.values_list("attendance_date", flat=True))
    if not dates:
        return candidates.none()
    resolved = resolve_days([employee], min(dates), max(dates))
    off_dates = [day for day in dates if not resolved.day(employee, day).is_working]
    return candidates.filter(attendance_date__in=off_dates)


def attendance_days(employee, attendances):
    """
    This function returns count of workrecord from the attendance
    """
    attendance_days = 0
    if apps.is_installed("attendance"):
        from attendance.models import WorkRecords

        for attendance in attendances:
            if WorkRecords.objects.filter(
                employee_id=employee, date=attendance.attendance_date
            ).exists():
                work_record_type = (
                    WorkRecords.objects.filter(
                        employee_id=employee, date=attendance.attendance_date
                    )
                    .first()
                    .work_record_type
                )
                if work_record_type == "HDP":
                    attendance_days += 0.5
                elif work_record_type == "FDP":
                    attendance_days += 1
    return attendance_days


LEAVE_BALANCE_PERMS = (
    "leave.view_availableleave",
    "leave.add_leaverequest",
    "leave.change_leaverequest",
)


def may_see_leave_balance(request, employee_id):
    """
    Who is shown the leave balance and the leave types of an employee.

    The employee, the people they report to, whoever may see balances or fill in
    a leave request for everybody, and a manager a multiple-approval condition
    named for a request of this employee.
    """
    from base.methods import employees_in_scope
    from leave.models import LeaveRequestConditionApproval

    if any(request.user.has_perm(perm) for perm in LEAVE_BALANCE_PERMS):
        return True
    if not str(employee_id or "").isdigit():
        return False
    if employees_in_scope(
        request, [employee_id], LEAVE_BALANCE_PERMS[0], include_self=True
    ):
        return True
    return LeaveRequestConditionApproval.objects.filter(
        manager_id__employee_user_id=request.user,
        leave_request_id__employee_id=employee_id,
    ).exists()


def filter_conditional_leave_request(request):
    """
    Filters and returns LeaveRequest objects that have been conditionally approved by the previous sequence of approvals.
    """
    approval_manager = Employee.objects.filter(employee_user_id=request.user).first()
    leave_request_ids = []
    if apps.is_installed("leave"):
        from leave.models import LeaveRequest, LeaveRequestConditionApproval

        multiple_approval_requests = LeaveRequestConditionApproval.objects.filter(
            manager_id=approval_manager
        )

    else:
        multiple_approval_requests = None
    for instance in multiple_approval_requests:
        if instance.sequence > 1:
            # Their turn comes when every earlier stage is approved.
            if not LeaveRequestConditionApproval.objects.filter(
                leave_request_id=instance.leave_request_id,
                sequence__lt=instance.sequence,
                is_approved=False,
            ).exists():
                leave_request_ids.append(instance.leave_request_id.id)
        else:
            leave_request_ids.append(instance.leave_request_id.id)
    return LeaveRequest.objects.filter(pk__in=leave_request_ids)


def parse_excel_date(value):
    """
    Convert Excel date values into a valid Python date object.
    Supports multiple formats: YYYY-MM-DD, DD-MM-YYYY, DD Month YYYY, MM/DD/YYYY, etc.
    """
    if not value or pd.isna(value):
        return None

    if isinstance(value, date):
        # Already a date (from Excel or pandas)
        return value

    if isinstance(value, datetime):
        # Datetime object → convert to date
        return value.date()

    if isinstance(value, str):
        value = value.strip()
        # Try multiple formats
        date_formats = [
            "%Y-%m-%d",  # 2025-07-22
            "%d-%m-%Y",  # 22-07-2025
            "%d/%m/%Y",  # 22/07/2025
            "%m/%d/%Y",  # 07/22/2025
            "%d %B %Y",  # 22 July 2025
            "%d %B, %Y",  # 22 July, 2025
            "%d-%b-%Y",  # 22-Jul-2025
        ]
        for fmt in date_formats:
            try:
                return datetime.strptime(value, fmt).date()
            except ValueError:
                continue

    # If nothing matches, return None (caller should handle error)
    return None


def request_leave_cancellation(leave_request_id, reason, employee):
    """
    Move an approved leave to "cancel_requested". The leave stays in force
    until a manager decides on the cancellation.

    The row is locked so two submissions can't both pass the status check.
    Returns (leave_request, error_message); error_message is None on success.
    """
    from django.db import transaction
    from django.utils.translation import gettext as _

    from leave.models import LeaveRequest, LeaverequestComment

    with transaction.atomic():
        leave_request = (
            LeaveRequest._base_manager.select_for_update()
            .filter(id=leave_request_id)
            .first()
        )
        if leave_request is None:
            return None, _("Leave request not found.")
        if leave_request.status == "cancel_requested":
            return leave_request, _(
                "A cancellation request is already pending for this leave."
            )
        if leave_request.cancellation_requested:
            return leave_request, _(
                "A cancellation has already been requested for this leave."
            )
        if leave_request.status != "approved" or leave_request.end_date < date.today():
            return leave_request, _("You can't cancel this leave request.")
        leave_request.cancellation_requested = True
        leave_request.reject_reason = reason
        leave_request.status = "cancel_requested"
        leave_request.save()
        LeaverequestComment.objects.create(
            request_id=leave_request,
            employee_id=employee,
            comment=_("Cancellation requested: %(reason)s") % {"reason": reason},
        )
    return leave_request, None


def decide_leave_cancellation(leave_request_id, approve, employee, reason=""):
    """
    Approve or reject a pending cancellation request.

    Approve: the leave becomes "cancelled" and its approved days go back to the
    employee's balance (the same refund a rejection makes). Reject: the leave
    returns to "approved", dates and allocation untouched. Locked rows make
    concurrent decisions apply only once. ``employee`` is the one who decides:
    not on an own request, and that of a superuser is recorded.
    Returns (leave_request, error_message); error_message is None on success.
    """
    from django.db import transaction
    from django.utils.translation import gettext as _

    from horilla.own_request import OWN_REQUEST, decide
    from leave.models import AvailableLeave, LeaveRequest, LeaverequestComment
    from leave.services import refund_leave_days

    with transaction.atomic():
        leave_request = (
            LeaveRequest._base_manager.select_for_update()
            .filter(id=leave_request_id)
            .first()
        )
        if leave_request is None:
            return None, _("Leave request not found.")
        if leave_request.status != "cancel_requested":
            return leave_request, _(
                "This leave request has no pending cancellation request."
            )
        if not decide(
            employee.employee_user_id,
            leave_request,
            "cancellation approved" if approve else "cancellation rejected",
        ):
            return leave_request, OWN_REQUEST
        if approve:
            available_leave = (
                AvailableLeave._base_manager.select_for_update()
                .filter(
                    leave_type_id=leave_request.leave_type_id,
                    employee_id=leave_request.employee_id,
                )
                .first()
            )
            if available_leave is None:
                return leave_request, _(
                    "No available leave record found for this employee and leave type."
                )
            refund_leave_days(leave_request, available_leave)
            available_leave.save()
            leave_request.status = "cancelled"
            comment_text = _("Cancellation approved")
        else:
            leave_request.status = "approved"
            leave_request.reject_reason = ""
            comment_text = _("Cancellation rejected")
        if reason:
            comment_text = f"{comment_text}: {reason}"
        leave_request.save()
        LeaverequestComment.objects.create(
            request_id=leave_request, employee_id=employee, comment=comment_text
        )
    return leave_request, None


def due_available_leaves(leave_type, today_date=None):
    """
    Available leaves of a leave type whose reset or carryforward expiry date has passed.
    """
    today_date = today_date or timezone.localdate()
    return leave_type.employee_available_leave.filter(
        Q(reset_date__lte=today_date) | Q(expired_date__lte=today_date)
    )


def reset_available_leave(available_leave, today_date, reset_reason, expiry_reason):
    """
    Apply the reset and carryforward expiry already due on one available leave;
    returns True if anything was applied, False if nothing was due.
    """
    reset_date = available_leave.reset_date
    expired_date = available_leave.expired_date
    applied = False
    if reset_date and reset_date <= today_date:
        available_leave.update_carryforward()
        available_leave.reset_date = available_leave.set_reset_date(
            assigned_date=today_date, available_leave=available_leave
        )
        available_leave._change_reason = reset_reason
        available_leave.save()
        applied = True
    # Moves the date forward in the same save (per the leave type's expiry
    # method), so a balance is never expired twice.
    if expired_date and available_leave.expire_carryforward(
        today_date, reason=expiry_reason
    ):
        applied = True
    return applied


def reset_balance_now(available_leave, reason, today_date=None):
    """
    Reset one balance today instead of on its reset date: the same reset the scheduler makes, with the next reset
    worked out from today. Saves the balance.
    """
    today_date = today_date or timezone.localdate()
    available_leave.update_carryforward()
    available_leave.reset_date = available_leave.set_reset_date(
        assigned_date=today_date, available_leave=available_leave
    )
    available_leave._change_reason = reason
    available_leave.save()
    # The reason belongs to this save only: whatever is saved on the balance next must not carry it.
    available_leave._change_reason = None


def run_missed_resets(leave_type, reset_reason, expiry_reason, today_date=None):
    """
    Apply every reset and expiry already due for a leave type, then roll the
    type's own carryforward expiry date; returns the per-balance outcome as
    {"reset": [...], "failed": [...], "type_expiry_rolled": bool}.
    """
    import logging

    from django.db import transaction

    today_date = today_date or timezone.localdate()
    result = {"reset": [], "failed": [], "type_expiry_rolled": False}
    due_balances = due_available_leaves(leave_type, today_date).select_related(
        "employee_id"
    )
    for available_leave in due_balances:
        before = round(
            (available_leave.available_days or 0)
            + (available_leave.carryforward_days or 0),
            2,
        )
        try:
            with transaction.atomic():
                applied = reset_available_leave(
                    available_leave, today_date, reset_reason, expiry_reason
                )
        except Exception as error:
            logging.getLogger(__name__).exception(
                "Leave reset failed for available leave %s", available_leave.pk
            )
            result["failed"].append(
                {"available_leave": available_leave, "error": str(error)}
            )
            continue
        if applied:
            after = round(
                (available_leave.available_days or 0)
                + (available_leave.carryforward_days or 0),
                2,
            )
            result["reset"].append(
                {"available_leave": available_leave, "before": before, "after": after}
            )
    # The shared date only exists for the "First Expiry Date" method.
    if (
        leave_type.carryforward_expiry_method == "first_expiry_date"
        and leave_type.carryforward_expire_date
        and leave_type.carryforward_expire_date <= today_date
    ):
        leave_type.carryforward_expire_date = leave_type.set_expired_date(today_date)
        leave_type.save()
        result["type_expiry_rolled"] = True
    return result
