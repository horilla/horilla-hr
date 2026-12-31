"""
Bring the activity an older version recorded without punches into Punch Logs, as the employee is next dealt with.

Before Punch Logs, a check in and out only made an attendance activity. An employee who was checked in when the
code was updated has an open activity and no punch, so their check out found nothing to close. The missing punches
are written from the activity the first time that employee's punches are read or written; nothing is run by hand.
"""

import logging
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from attendance.models import AttendanceActivity, PunchLog

logger = logging.getLogger(__name__)

SOURCE = "import"  # a record brought across from before punches were kept


def _moment(stamp, day, clock):
    """The aware moment of an activity side: its stored date and time, else its date and clock."""
    if stamp is not None:
        return stamp
    if day is None or clock is None:
        return None
    return timezone.make_aware(datetime.combine(day, clock))


def _punch(activity, code, when, pair_status):
    side = "check_in" if code == PunchLog.IN else "check_out"
    return PunchLog(
        employee_id_id=activity.employee_id_id,
        punch_time=when,
        punch_code=code,
        source=SOURCE,
        latitude=getattr(activity, f"{side}_latitude"),
        longitude=getattr(activity, f"{side}_longitude"),
        address=getattr(activity, f"{side}_address"),
        activity=activity,
        pair_status=pair_status,
    )


def _unclaimed(ids):
    """The activities of these employees that no punch points to."""
    return list(
        AttendanceActivity._base_manager.filter(
            employee_id__in=ids, punch_logs__isnull=True
        ).exclude(clock_in__isnull=True)
    )


def _plan(ids):
    """The punches still to write for these employees' unclaimed activities."""
    orphans = _unclaimed(ids)
    if not orphans:
        return []
    held = set(
        PunchLog.with_archived.filter(employee_id__in=ids)
        .order_by()
        .values_list("employee_id", "punch_time", "punch_code")
    )  # a punch already there, or removed by hand, is not written again
    fresh = []
    for activity in orphans:
        came = _moment(
            activity.in_datetime,
            activity.clock_in_date or activity.attendance_date,
            activity.clock_in,
        )
        went = _moment(
            activity.out_datetime, activity.clock_out_date, activity.clock_out
        )
        if came is None or (activity.employee_id_id, came, PunchLog.IN) in held:
            continue
        if went is None:
            fresh.append(_punch(activity, PunchLog.IN, came, PunchLog.OPEN))
        elif went > came and (activity.employee_id_id, went, PunchLog.OUT) not in held:
            fresh.append(_punch(activity, PunchLog.IN, came, PunchLog.PAIRED))
            fresh.append(_punch(activity, PunchLog.OUT, went, PunchLog.PAIRED))
    return fresh


def adopt_legacy_activities(employees):
    """
    Write the Check In (and Check Out) punch of every activity of these employees that has none, linked to it,
    so the next Check Out pairs with it and replaces it like any other. Idempotent, and a read when nothing is
    left to bring across. Does nothing while punches are paired the old way (settings.PAIR_PUNCHES).

    Returns:
        how many punches were written.
    """
    if getattr(settings, "PAIR_PUNCHES", False):
        return 0
    ids = sorted({getattr(e, "pk", e) for e in employees if e is not None})
    if not ids or not _plan(ids):
        return 0
    from employee.models import Employee

    with transaction.atomic():
        # one writer per employee: two requests made together must not both bring the same activity across
        list(
            Employee._base_manager.select_for_update()
            .filter(pk__in=ids)
            .order_by("pk")
            .values_list("pk")
        )
        written = len(PunchLog.objects.bulk_create(_plan(ids), batch_size=1000))
    if written:
        logger.info(
            "Brought %s punches across from earlier attendance activity for %s employees",
            written,
            len(ids),
        )
    return written
