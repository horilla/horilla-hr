"""
Pair individual punches into attendance activity: on request (the Punch Logs "Compute Activity" action) and live,
right after an employee punches.

Punches are grouped by the attendance day their shift window gives them (``shift_window``) and paired inside each
group. The work is done for many employees at once with a fixed number of queries: one for the punches, one set for
the roster, and a bulk write of only the rows that changed.
"""

import logging
from collections import defaultdict
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from attendance.methods.shift_window import DayIndex, local_naive, span_of
from attendance.models import AttendanceActivity, PunchLog

logger = logging.getLogger(__name__)

BATCH = 200  # employees handled per round, which bounds the memory a big run holds
LOOKBACK = timedelta(
    days=5
)  # a live run reads this far back: the group before the punch, whole


def _now():
    """The current time; one place to read it so a test can set it."""
    return timezone.now()


def _counts():
    return {"paired": 0, "open": 0, "conflict": 0, "unpaired": 0}


def pair_punches(punches, groups):
    """
    Pair one employee's punches, in time order, inside their groups.

    A check in followed by a check out is a pair. A check in followed by another check in, or left open when its
    group ends with more punches after it, is a conflict, and so is a check out with nothing open that has later
    punches. A lone trailing check out has no pair. The last check in, with nothing after it, is open.

    Parameters:
        punches: PunchLog rows sorted by time.
        groups: the group key of each punch.

    Returns:
        list of (first punch, second punch or None, status, group); a stray punch is alone in its unit.
    """
    units, open_in, open_group, last = [], None, None, len(punches) - 1
    for i, punch in enumerate(punches):
        group = groups[i]
        if open_in is not None and group != open_group:
            units.append((open_in, None, PunchLog.CONFLICT, open_group))
            open_in = None
        if punch.punch_code == PunchLog.IN:
            if open_in is not None:
                units.append((open_in, None, PunchLog.CONFLICT, open_group))
            open_in, open_group = punch, group
        elif open_in is not None:
            units.append((open_in, punch, PunchLog.PAIRED, group))
            open_in = None
        else:
            units.append(
                (
                    punch,
                    None,
                    PunchLog.CONFLICT if i < last else PunchLog.UNPAIRED,
                    group,
                )
            )
    if open_in is not None:
        units.append((open_in, None, PunchLog.OPEN, open_group))
    return units


def _tail_start(groups, first):
    """Where the group before the one holding index ``first`` begins."""
    begin = first
    while begin > 0 and groups[begin - 1] == groups[first]:
        begin -= 1
    if begin == 0:
        return 0
    before = begin - 1
    while before > 0 and groups[before - 1] == groups[begin - 1]:
        before -= 1
    return before


def _run(employees, since=None, attendance=False):
    """
    Rebuild the activity of these employees, or, with ``since``, only from the group before that moment.

    Returns:
        dict of the counts of the punches handled: paired, open, conflict, unpaired.
    """
    from base.methods import resolve_days
    from base.models import EmployeeShiftDay

    total = _counts()
    ids = sorted(employee.pk for employee in employees)
    if not ids:
        return total
    touched = {}  # employee id -> {attendance date: units}
    fresh = (
        {}
    )  # employee id -> first attendance date a live punch reaches; earlier days are only updated
    with transaction.atomic():
        # one run per employee at a time: two punches made together must not both rebuild the same rows
        list(
            type(employees[0])
            ._base_manager.select_for_update()
            .filter(pk__in=ids)
            .order_by("pk")
            .values_list("pk")
        )
        queryset = PunchLog.objects.filter(employee_id__in=ids)
        if (
            since is not None
        ):  # one employee: read back to the latest older punch and its days, so the group before is whole
            cutoff = since - LOOKBACK
            older = (
                PunchLog.objects.filter(employee_id__in=ids, punch_time__lt=cutoff)
                .order_by("-punch_time")
                .values_list("punch_time", flat=True)
                .first()
            )
            if older is not None:
                cutoff = min(cutoff, older - LOOKBACK)
            queryset = queryset.filter(punch_time__gte=cutoff)
        punches = list(
            queryset.order_by("employee_id", "punch_time", "id").only(
                "employee_id", "punch_time", "punch_code", "pair_status", "activity"
            )
        )
        per_employee = defaultdict(list)
        for punch in punches:
            per_employee[punch.employee_id_id].append(punch)
        if not per_employee:
            return total
        moments = {
            pid: [local_naive(p.punch_time) for p in rows]
            for pid, rows in per_employee.items()
        }
        roster = resolve_days(
            list(per_employee), *span_of([m for rows in moments.values() for m in rows])
        )
        shift_days = {day.day: day for day in EmployeeShiftDay.objects.all()}

        new_activities, changes, keep, seen = [], [], set(), set()
        for pid, rows in per_employee.items():
            index = DayIndex(roster, pid, moments[pid])
            located = [index.locate(moment) for moment in moments[pid]]
            groups = [key for key, _day in located]
            start = 0
            if since is not None:
                first = next(
                    (i for i, row in enumerate(rows) if row.punch_time >= since), None
                )
                if first is None:
                    continue
                start = _tail_start(groups, first)
            rows, groups = rows[start:], groups[start:]
            date_of = {row.pk: located[start + i][1] for i, row in enumerate(rows)}
            activity_ids = {row.activity_id for row in rows if row.activity_id}
            existing = {}
            if activity_ids:
                linked = defaultdict(set)
                for row in rows:
                    if row.activity_id:
                        linked[row.activity_id].add(row.pk)
                for activity in AttendanceActivity._base_manager.filter(
                    pk__in=activity_ids
                ):
                    existing[frozenset(linked[activity.pk])] = activity
            seen |= activity_ids
            days = touched.setdefault(pid, {})
            newest = date_of[
                next(row.pk for row in rows if since is None or row.punch_time >= since)
            ]
            fresh[pid] = newest
            closed = local_naive(_now())
            for first_punch, second, status, group in pair_punches(rows, groups):
                if status == PunchLog.OPEN and index.group_end(group) <= closed:
                    status = (
                        PunchLog.CONFLICT
                    )  # its window is over and no check out came: it was missed
                day = date_of[first_punch.pk]
                begin = timezone.localtime(first_punch.punch_time)
                if second is not None:
                    end = timezone.localtime(second.punch_time)
                else:
                    end = begin if first_punch.punch_code == PunchLog.OUT else None
                members = frozenset(
                    {first_punch.pk} | ({second.pk} if second else set())
                )
                activity = existing.get(members)
                if not (
                    activity
                    and activity.attendance_date == day
                    and activity.in_datetime == begin
                    and activity.out_datetime == end
                ):
                    activity = AttendanceActivity(
                        employee_id_id=pid,
                        attendance_date=day,
                        shift_day=shift_days.get(day.strftime("%A").lower()),
                        clock_in_date=begin.date(),
                        clock_in=begin.time(),
                        in_datetime=begin,
                    )
                    if end:
                        (
                            activity.clock_out_date,
                            activity.clock_out,
                            activity.out_datetime,
                        ) = (end.date(), end.time(), end)
                    new_activities.append(activity)
                else:
                    keep.add(activity.pk)
                for punch in (first_punch, second):
                    if punch is not None:
                        changes.append((punch, status, activity))
                        total[status] += 1
                days.setdefault(day, []).append(
                    (first_punch, second, status, begin, end)
                )
        AttendanceActivity._base_manager.bulk_create(new_activities)
        changed = []
        for punch, status, activity in changes:
            if punch.pair_status != status or punch.activity_id != activity.pk:
                punch.pair_status, punch.activity = status, activity
                changed.append(punch)
        if changed:
            PunchLog.objects.bulk_update(
                changed, ["pair_status", "activity"], batch_size=1000
            )
        obsolete = seen - keep
        if obsolete:
            AttendanceActivity._base_manager.filter(pk__in=obsolete).delete()
    if attendance:
        for employee in employees:
            for day, units in touched.get(employee.pk, {}).items():
                try:
                    sync_attendance(
                        employee, day, units, roster, create=day >= fresh[employee.pk]
                    )
                except (
                    Exception
                ):  # the pairing stands; the day is rebuilt by the next punch
                    logger.exception(
                        "Could not update the attendance of employee_id=%s on %s",
                        employee.pk,
                        day,
                    )
    return total


def sync_attendance(employee, day, units, roster, create=True):
    """
    Bring the Attendance of one day in line with its paired activity.

    The check in is the first check in of the day, the check out the last paired check out (none while a check in
    is open), and the worked hours the sum of the pairs. A day with only stray check outs has no attendance. A day
    whose attendance is a pending validate request is left to the person handling it. With ``create`` off, a day
    that has no attendance yet is left without one.
    """
    from attendance.methods.utils import (
        format_time,
        overtime_calculation,
        resolved_schedule,
    )
    from attendance.models import Attendance
    from attendance.views.clock_in_out import (
        early_out_create,
        early_out_due,
        late_come_create,
        late_come_due,
    )
    from attendance.views.views import attendance_validate
    from base.models import EmployeeShiftDay

    ins = [unit for unit in units if unit[0].punch_code == PunchLog.IN]
    if not ins:
        return
    first_in = min(unit[3] for unit in ins)
    clean = all(
        unit[2] in (PunchLog.PAIRED, PunchLog.OPEN) for unit in units
    )  # no conflict and no stray punch
    closed = [unit for unit in units if unit[2] == PunchLog.PAIRED]
    is_open = any(unit[2] == PunchLog.OPEN for unit in units)
    last_out = None if is_open or not closed else max(unit[4] for unit in closed)
    worked = sum((unit[4] - unit[3]).total_seconds() for unit in closed)

    work_info = employee.employee_work_info
    resolved = roster.day(employee.pk, day)
    minimum_hour, start_sec, end_sec = resolved_schedule(resolved)
    shift = resolved.shift or work_info.shift_id
    record = Attendance._base_manager.filter(
        employee_id=employee, attendance_date=day
    ).first()
    created = record is None
    if created and not create:
        return
    if created:
        record = Attendance(
            employee_id=employee,
            attendance_date=day,
            shift_id=shift,
            work_type_id=work_info.work_type_id,
            attendance_day=EmployeeShiftDay.objects.filter(
                day=day.strftime("%A").lower()
            ).first(),
            minimum_hour=minimum_hour,
        )
    elif record.is_validate_request:
        return
    # an attendance made without them (by an earlier run or by hand) takes the shift, day, work type and minimum hours
    if not created:
        record.shift_id = record.shift_id or shift
        record.work_type_id = record.work_type_id or work_info.work_type_id
        record.attendance_day = (
            record.attendance_day
            or EmployeeShiftDay.objects.filter(day=day.strftime("%A").lower()).first()
        )
        if not record.minimum_hour or record.minimum_hour == "00:00":
            record.minimum_hour = minimum_hour
    before = (
        record.attendance_clock_in_date,
        record.attendance_clock_in,
        record.attendance_clock_out_date,
        record.attendance_clock_out,
        record.attendance_worked_hour,
        record.attendance_validated,
    )
    stored = (
        Attendance._base_manager.filter(pk=record.pk)
        .values_list("shift_id", "minimum_hour", "attendance_day", "work_type_id")
        .first()
        if not created
        else None
    )
    record.attendance_clock_in_date, record.attendance_clock_in = (
        first_in.date(),
        first_in.time(),
    )
    record.attendance_clock_out_date = last_out.date() if last_out else None
    record.attendance_clock_out = last_out.time() if last_out else None
    record.attendance_worked_hour = format_time(worked)
    if last_out:
        record.attendance_overtime = overtime_calculation(record)
    # a day with a conflict is never validated on its own: someone has to look at it first
    if not clean:
        record.attendance_validated = False
    elif last_out:
        record.attendance_validated = attendance_validate(record)
    after = (
        record.attendance_clock_in_date,
        record.attendance_clock_in,
        record.attendance_clock_out_date,
        record.attendance_clock_out,
        record.attendance_worked_hour,
        record.attendance_validated,
    )
    filled = not created and stored != (
        record.shift_id_id,
        record.minimum_hour,
        record.attendance_day_id,
        record.work_type_id_id,
    )
    if not created and before == after and not filled:
        return
    record.save()
    marks = {mark.type: mark for mark in record.late_come_early_out.all()}
    late = late_come_due(record, start_sec, end_sec, shift)
    if late and "late_come" not in marks:
        late_come_create(record)
    elif late is False and "late_come" in marks:
        marks["late_come"].delete()
    if clean:  # a check out that may be wrong says nothing about leaving early
        early = bool(last_out) and early_out_due(record, start_sec, end_sec, shift)
        if early and "early_out" not in marks:
            early_out_create(record)
        elif not early and early is not None and "early_out" in marks:
            marks["early_out"].delete()


def pair_employee(employee, since=None, attendance=False):
    """
    Rebuild the activity of one employee from every punch they have, or from the group before ``since``;
    with ``attendance`` the attendance of the days rebuilt is brought in line too. Returns the counts of the punches.
    """
    if getattr(employee, "employee_work_info", None) is None:
        return _counts()
    return _run([employee], since=since, attendance=attendance)


def pair_live(employee, since):
    """
    Rebuild the activity and the attendance of an employee right after a punch made at ``since``.

    Only the group the punch falls in, and the one before it, are read and rewritten. It never raises: a punch is
    kept even when pairing it fails, and the next Compute Activity puts it right.
    """
    if getattr(employee, "employee_work_info", None) is None:
        return None
    try:
        return _run([employee], since=since, attendance=True)
    except Exception:
        logger.exception("Could not pair the punches of employee_id=%s", employee.pk)
        return None


def compute_activity(employee_ids):
    """Pair the punches of these employees; returns the summed counts and how many employees were skipped."""
    from employee.models import Employee

    total = dict(_counts(), skipped=0)
    employees = list(
        Employee.objects.filter(pk__in=employee_ids)
        .select_related("employee_work_info")
        .order_by("pk")
    )
    ready = [e for e in employees if getattr(e, "employee_work_info", None) is not None]
    total["skipped"] = len(employees) - len(ready)
    for begin in range(0, len(ready), BATCH):
        for key, value in _run(ready[begin : begin + BATCH]).items():
            total[key] += value
    return total
