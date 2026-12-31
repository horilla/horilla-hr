"""Pair individual punches into attendance activity on request (the Punch Logs "Compute Activity" action)."""

import logging

from django.db import transaction
from django.utils import timezone

from attendance.methods.utils import clock_in_day
from attendance.models import AttendanceActivity, PunchLog

logger = logging.getLogger(__name__)


def _activity_for(employee, work_info, start, end):
    """Create the activity of a check in at ``start`` and its check out at ``end`` (None while still open)."""
    start = timezone.localtime(start)
    try:
        day = clock_in_day(employee, work_info, start.date(), start.strftime("%H:%M"))
        attendance_date, shift_day = day["attendance_date"], day["day"]
    except Exception:  # no schedule to read: the date of the check in
        logger.exception(
            "Could not resolve the attendance day for employee_id=%s", employee.pk
        )
        from base.models import EmployeeShiftDay

        attendance_date = start.date()
        shift_day = EmployeeShiftDay.objects.filter(
            day=start.strftime("%A").lower()
        ).first()
    fields = {
        "employee_id": employee,
        "attendance_date": attendance_date,
        "shift_day": shift_day,
        "clock_in_date": start.date(),
        "clock_in": start.time(),
        "in_datetime": start,
    }
    if end:
        end = timezone.localtime(end)
        fields.update(clock_out_date=end.date(), clock_out=end.time(), out_datetime=end)
    return AttendanceActivity.objects.create(**fields)


def pair_employee(employee):
    """
    Rebuild the activity of one employee from every punch they have, in time order.

    A check in followed by a check out is a pair. A check in followed by another punch with no check out between
    is a conflict, and so is a check out with nothing open that has later punches; each gets an activity of its own
    so it shows in the list. The last check in, with nothing after it, is an open activity. Activity made by an earlier run is replaced; any other activity is left alone.

    Returns:
        dict of counts: paired, open, conflict, unpaired.
    """
    counts = {"paired": 0, "open": 0, "conflict": 0, "unpaired": 0}
    work_info = getattr(employee, "employee_work_info", None)
    if work_info is None:
        return counts
    punches = list(
        PunchLog.objects.filter(employee_id=employee).order_by("punch_time", "id")
    )
    with transaction.atomic():
        AttendanceActivity.objects.filter(
            punch_logs__employee_id=employee
        ).distinct().delete()
        open_in = None
        result = {}  # punch id -> (status, activity)

        def stray(punch, status):
            """A punch with no pair gets an activity of its own, so it shows in the activity list too."""
            end = punch.punch_time if punch.punch_code == PunchLog.OUT else None
            result[punch.pk] = (
                status,
                _activity_for(employee, work_info, punch.punch_time, end),
            )

        for index, punch in enumerate(punches):
            later = index < len(punches) - 1
            if punch.punch_code == PunchLog.IN:
                if open_in is not None:
                    stray(open_in, PunchLog.CONFLICT)
                open_in = punch
            elif open_in is not None:
                activity = _activity_for(
                    employee, work_info, open_in.punch_time, punch.punch_time
                )
                result[open_in.pk] = (PunchLog.PAIRED, activity)
                result[punch.pk] = (PunchLog.PAIRED, activity)
                open_in = None
            else:
                stray(punch, PunchLog.CONFLICT if later else PunchLog.UNPAIRED)
        if open_in is not None:
            result[open_in.pk] = (
                PunchLog.OPEN,
                _activity_for(employee, work_info, open_in.punch_time, None),
            )
        for punch in punches:
            status, activity = result.get(punch.pk, (PunchLog.UNPAIRED, None))
            PunchLog.objects.filter(pk=punch.pk).update(
                pair_status=status, activity=activity
            )
            counts[status] += 1
    return counts


def compute_activity(employee_ids):
    """Pair the punches of these employees; returns the summed counts and how many employees were skipped."""
    from employee.models import Employee

    total = {"paired": 0, "open": 0, "conflict": 0, "unpaired": 0, "skipped": 0}
    for employee in Employee.objects.filter(pk__in=employee_ids).select_related(
        "employee_work_info"
    ):
        if getattr(employee, "employee_work_info", None) is None:
            total["skipped"] += 1
            continue
        for key, value in pair_employee(employee).items():
            total[key] += value
    return total
