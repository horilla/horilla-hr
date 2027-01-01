"""
Pair individual punches into attendance activity: on request (the Punch Logs "Compute Activity" action) and live,
right after an employee punches.

Punches are grouped by the attendance day their shift window gives them (``shift_window``) and paired inside each
group. The work is done for many employees at once with a fixed number of queries: one for the punches, one set for
the roster, and a bulk write of only the rows that changed.
"""

import contextvars
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from attendance.methods.shift_window import DayIndex, local_naive, span_of
from attendance.models import AttendanceActivity, PunchLog

logger = logging.getLogger(__name__)

BATCH = 200  # employees handled per round, which bounds the memory a big run holds
LOOKBACK = timedelta(
    days=5
)  # a live run reads this far back: the group before the punch, whole
SPREAD = timedelta(days=14)  # employees whose reach differs by more are run apart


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


def reach_back(ids, since_of):
    """
    How far back a run from these moments reads: five days before the earliest, or before the latest older punch
    of an employee when theirs is further back, so the group before a punch is whole.
    """
    cutoff = min(since_of[pid] for pid in ids) - LOOKBACK
    older = (
        PunchLog.objects.filter(employee_id__in=ids, punch_time__lt=cutoff)
        .order_by()
        .values_list("employee_id")
        .annotate(last=Max("punch_time"))
    )
    return min([cutoff] + [last - LOOKBACK for _pid, last in older])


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


_REPORT = contextvars.ContextVar("punch_pairing_report", default=None)


class Report:
    """What a pairing run did: counts of each change, and the employee and day behind the first few."""

    ROWS = 300

    def __init__(self):
        self.counts = Counter()
        self.rows = []  # (kind, employee id, day)

    def add(self, kind, employee_id=None, day=None):
        self.counts[kind] += 1
        if employee_id is not None and len(self.rows) < self.ROWS:
            self.rows.append((kind, employee_id, day))


def note(kind, employee_id=None, day=None):
    """Tell the report being collected, if any, about one change."""
    report = _REPORT.get()
    if report is not None:
        report.add(kind, employee_id, day)


def dry_run(run):
    """
    Run ``run()`` as it would run for real, with everything it writes rolled back afterwards.

    Returns:
        (what ``run`` returned, the Report of what it would change).
    """
    report = Report()
    token = _REPORT.set(report)
    try:
        with transaction.atomic():
            value = run()
            transaction.set_rollback(True)
    finally:
        _REPORT.reset(token)
    return value, report


def _fix(punch):
    """The GPS fix a punch carries as (latitude, longitude, address, time), or None."""
    if punch is None or punch.latitude is None or punch.longitude is None:
        return None
    return (punch.latitude, punch.longitude, punch.address, punch.punch_time)


def _put(target, kind, fix):
    """Write a GPS fix (or none) to the ``check_in_*`` or ``check_out_*`` fields of an activity or an attendance."""
    for name, value in zip(
        ("latitude", "longitude", "address", "location_timestamp"),
        fix or (None, None, None, None),
    ):
        setattr(target, f"{kind}_{name}", value)


def _gps_fields(target):
    return tuple(
        getattr(target, f"{kind}_{name}")
        for kind in ("check_in", "check_out")
        for name in ("latitude", "longitude", "address")
    )


def gps_tracking(employee, memo):
    """Whether the employee's company tracks GPS (looked up once per company in ``memo``)."""
    from attendance.methods.location import get_gps_settings

    company = employee.get_company()
    key = company.pk if company is not None else None
    if key not in memo:
        memo[key] = get_gps_settings(company)[0]
    return memo[key]


def _run(employees, since=None, attendance=False, cutoff=None, override=()):
    """
    Rebuild the activity of these employees, or, with ``since``, only from the group before that moment.
    ``since`` is one moment, or a moment for each employee id; ``cutoff`` is how far back the punches are read
    (worked out from ``since`` when it is not given). A day whose attendance is locked (validated or approved) is
    left as it is once its shift is over, unless ``override`` holds it: only an approved fix request does that, and
    only for the days it names. While its shift is still on, the day takes new punches; a punch removed by hand is
    archived and never comes back.

    Returns:
        dict of the counts of the punches handled: paired, open, conflict, unpaired.
    """
    from attendance.models import Attendance
    from base.methods import resolve_days
    from base.models import EmployeeShiftDay

    total = _counts()
    ids = sorted(employee.pk for employee in employees)
    if not ids:
        return total
    reopened = frozenset(override)
    locked = {
        (pid, day)
        for pid, day in Attendance._base_manager.filter(
            employee_id__in=ids, punch_locked=True
        ).values_list("employee_id", "attendance_date")
        if day not in reopened
    }
    from attendance.methods.legacy_punches import adopt_legacy_activities

    adopt_legacy_activities(
        ids
    )  # activity from before punches were kept is paired with the new punches
    memo = {}  # company id -> whether it tracks GPS
    by_pk = {employee.pk: employee for employee in employees}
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
        since_of = since if isinstance(since, dict) else dict.fromkeys(ids, since)
        if (
            since is not None and cutoff is None
        ):  # read back to the latest older punch and its days, so the group before is whole
            cutoff = reach_back(ids, since_of)
        if since is not None:
            queryset = queryset.filter(punch_time__gte=cutoff)
        punches = list(
            queryset.order_by("employee_id", "punch_time", "id").only(
                "employee_id",
                "punch_time",
                "punch_code",
                "pair_status",
                "activity",
                "assigned_day",
                "latitude",
                "longitude",
                "address",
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
        running = set()  # (employee id, day) of locked days whose shift is not over
        for pid, rows in per_employee.items():
            index = DayIndex(roster, pid, moments[pid])
            located = [index.locate(moment) for moment in moments[pid]]
            for i, row in enumerate(rows):
                if row.assigned_day:  # a day chosen by hand wins over the shift window
                    located[i] = (
                        index.key_for_day(row.assigned_day, moments[pid][i]),
                        row.assigned_day,
                    )
            groups = [key for key, _day in located]
            start = 0
            from_time = since_of.get(pid)
            if since is not None:
                first = next(
                    (i for i, row in enumerate(rows) if row.punch_time >= from_time),
                    None,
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
                next(
                    row.pk
                    for row in rows
                    if since is None or row.punch_time >= from_time
                )
            ]
            fresh[pid] = newest
            closed = local_naive(_now())
            for first_punch, second, status, group in pair_punches(rows, groups):
                if status == PunchLog.OPEN and index.group_end(group) <= closed:
                    status = (
                        PunchLog.CONFLICT
                    )  # its window is over and no check out came: it was missed
                day = date_of[first_punch.pk]
                if (pid, day) in locked:
                    if (
                        index.group_end(group) <= closed
                    ):  # approved and over: what is paired stays, a new punch waits for a request
                        keep.update(
                            p.activity_id
                            for p in (first_punch, second)
                            if p is not None and p.activity_id
                        )
                        continue
                    running.add(
                        (pid, day)
                    )  # the shift is still on: a new punch is paired in, one removed by hand stays removed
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
                    in_fix = _fix(
                        first_punch if first_punch.punch_code == PunchLog.IN else None
                    )
                    out_fix = _fix(
                        second
                        or (
                            first_punch
                            if first_punch.punch_code == PunchLog.OUT
                            else None
                        )
                    )
                    if (in_fix or out_fix) and gps_tracking(
                        by_pk[pid], memo
                    ):  # where the person was, for a company that tracks it
                        _put(activity, "check_in", in_fix)
                        _put(activity, "check_out", out_fix)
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
        for _ in new_activities:
            note("activity_added")
        changed = []
        for punch, status, activity in changes:
            if punch.pair_status != status or punch.activity_id != activity.pk:
                punch.pair_status, punch.activity = status, activity
                changed.append(punch)
        if changed:
            PunchLog.objects.bulk_update(
                changed, ["pair_status", "activity"], batch_size=1000
            )
            for _ in changed:
                note("punch_changed")
        obsolete = seen - keep
        if obsolete:
            AttendanceActivity._base_manager.filter(pk__in=obsolete).delete()
            for _ in obsolete:
                note("activity_removed")
    if attendance:
        drop_orphan_attendance(touched.keys())
        for employee in employees:
            for day, units in touched.get(employee.pk, {}).items():
                try:
                    sync_attendance(
                        employee,
                        day,
                        units,
                        roster,
                        create=day >= fresh[employee.pk],
                        shift_days=shift_days,
                        override=day in reopened or (employee.pk, day) in running,
                        memo=memo,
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


def drop_orphan_attendance(employee_ids):
    """
    Remove the attendance a day keeps after its punches moved to another day (an earlier run, or a different shift
    window, counted them there). It is told by having no activity on its date while its check in, and its check
    out, are live punches of the same employee that are paired into another day. An attendance made by hand,
    imported or regularized has no such twin, so it stays; so does one with a pending validate request or approved
    overtime. A fixed number of queries, whatever the number of employees.

    Parameters:
        employee_ids: the employees to check.

    Returns:
        how many attendance records were removed.
    """
    from django.db.models import Exists, OuterRef

    from attendance.models import Attendance

    ids = list(employee_ids)
    if not ids:
        return 0
    candidates = list(
        Attendance._base_manager.filter(
            employee_id__in=ids,
            is_validate_request=False,
            punch_locked=False,
            attendance_overtime_approve=False,
            attendance_clock_in__isnull=False,
        )
        .annotate(
            has_activity=Exists(
                AttendanceActivity._base_manager.filter(
                    employee_id=OuterRef("employee_id"),
                    attendance_date=OuterRef("attendance_date"),
                )
            )
        )
        .filter(has_activity=False)
    )
    if not candidates:
        return 0

    def moments(record):
        found = [
            (
                record.attendance_clock_in_date or record.attendance_date,
                record.attendance_clock_in,
            )
        ]
        if record.attendance_clock_out is not None:
            found.append(
                (
                    record.attendance_clock_out_date or record.attendance_date,
                    record.attendance_clock_out,
                )
            )
        return [timezone.make_aware(datetime.combine(d, t)) for d, t in found]

    wanted = {moment for record in candidates for moment in moments(record)}
    elsewhere = defaultdict(
        set
    )  # (employee, punch time) -> the attendance days those punches are paired into
    for employee, moment, day in PunchLog.objects.filter(
        employee_id__in={r.employee_id_id for r in candidates},
        punch_time__in=wanted,
        activity__isnull=False,
    ).values_list("employee_id", "punch_time", "activity__attendance_date"):
        elsewhere[(employee, moment)].add(day)
    removed = 0
    for record in candidates:
        if not all(
            elsewhere[(record.employee_id_id, moment)] - {record.attendance_date}
            for moment in moments(record)
        ):
            continue
        try:
            with transaction.atomic():
                record.late_come_early_out.all().delete()
                record.delete()
            removed += 1
            note("attendance_removed", record.employee_id_id, record.attendance_date)
        except Exception:  # something still depends on it: leave it for a person
            logger.exception("Could not remove the stale attendance %s", record.pk)
    return removed


def sync_attendance(
    employee,
    day,
    units,
    roster,
    create=True,
    shift_days=None,
    override=False,
    memo=None,
):
    """
    Bring the Attendance of one day in line with its paired activity.

    The check in is the first check in of the day, the check out the last paired check out (none while a check in
    is open), and the worked hours the sum of the pairs. A day with only stray check outs has no attendance. A day
    whose attendance is a pending validate request is left to the person handling it. With ``create`` off, a day
    that has no attendance yet is left without one. ``shift_days`` is the weekday rows by name, when the caller has them.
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

    if shift_days is None:
        shift_days = {row.day: row for row in EmployeeShiftDay.objects.all()}
    weekday = shift_days.get(day.strftime("%A").lower())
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
    if record is not None:
        record._resolved = resolved
    if created and not create:
        return
    if created:
        record = Attendance(
            employee_id=employee,
            attendance_date=day,
            shift_id=shift,
            work_type_id_id=work_info.work_type_id_id,
            attendance_day=weekday,
            minimum_hour=minimum_hour,
        )
        record._resolved = resolved
    elif record.is_validate_request or (record.punch_locked and not override):
        return
    # an attendance made without them (by an earlier run or by hand) takes the shift, day, work type and minimum hours
    stored = (
        None
        if created
        else (
            record.shift_id_id,
            record.minimum_hour,
            record.attendance_day_id,
            record.work_type_id_id,
        )
    )
    if not created:
        if record.shift_id_id is None and shift is not None:
            record.shift_id = shift
        if record.work_type_id_id is None:
            record.work_type_id_id = work_info.work_type_id_id
        if record.attendance_day_id is None and weekday is not None:
            record.attendance_day = weekday
        if not record.minimum_hour or record.minimum_hour == "00:00":
            record.minimum_hour = minimum_hour
    before = (
        record.attendance_clock_in_date,
        record.attendance_clock_in,
        record.attendance_clock_out_date,
        record.attendance_clock_out,
        record.attendance_worked_hour,
        record.attendance_validated,
        _gps_fields(record),
    )
    record.attendance_clock_in_date, record.attendance_clock_in = (
        first_in.date(),
        first_in.time(),
    )
    record.attendance_clock_out_date = last_out.date() if last_out else None
    record.attendance_clock_out = last_out.time() if last_out else None
    record.attendance_worked_hour = format_time(worked)
    first_punch = min(ins, key=lambda unit: unit[3])[0]
    last_punch = max(closed, key=lambda unit: unit[4])[1] if last_out else None
    if (
        _fix(first_punch) or _fix(last_punch) or _gps_fields(record) != (None,) * 6
    ) and gps_tracking(employee, memo if memo is not None else {}):
        if _fix(
            first_punch
        ):  # the first check in's place stays, a later one never replaces it
            _put(record, "check_in", _fix(first_punch))
        _put(record, "check_out", _fix(last_punch))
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
        _gps_fields(record),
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
    note("attendance_created" if created else "attendance_updated", employee.pk, day)
    if not clean:
        note("attendance_attention", employee.pk, day)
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


def pair_employee(employee, since=None, attendance=False, override=()):
    """
    Rebuild the activity of one employee from every punch they have, or from the group before ``since``;
    with ``attendance`` the attendance of the days rebuilt is brought in line too. ``override`` holds the locked days
    that may be rebuilt; every other locked day stays as it is. Returns the counts of the punches.
    """
    if getattr(employee, "employee_work_info", None) is None:
        return _counts()
    return _run([employee], since=since, attendance=attendance, override=override)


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


def pair_batch(since_of, attendance=True):
    """
    Pair, right after punches were written, the employees that received them: ``since_of`` maps an employee id to
    the time of their earliest new punch. Each employee is rebuilt from the group before it. Employees whose
    reach differs a lot are run apart, so one long absence does not make everybody's read long. Never raises.
    """
    from employee.models import Employee

    try:
        employees = {
            e.pk: e
            for e in Employee.objects.filter(pk__in=since_of).select_related(
                "employee_work_info"
            )
            if getattr(e, "employee_work_info", None) is not None
        }
        if not employees:
            return _counts()
        since_of = {pid: since_of[pid] for pid in employees}
        ids = sorted(employees)
        reach = {pid: since_of[pid] - LOOKBACK for pid in ids}
        older = (
            PunchLog.objects.filter(
                employee_id__in=ids, punch_time__lt=min(reach.values())
            )
            .order_by()
            .values_list("employee_id")
            .annotate(last=Max("punch_time"))
        )
        for pid, last in older:
            reach[pid] = min(reach[pid], last - LOOKBACK)
        ids.sort(key=lambda pid: reach[pid])
        total = _counts()
        begin = 0
        while begin < len(ids):
            end = begin + 1
            while (
                end < len(ids)
                and end - begin < BATCH
                and reach[ids[end]] - reach[ids[begin]] <= SPREAD
            ):
                end += 1
            chunk = ids[begin:end]
            counts = _run(
                [employees[pid] for pid in chunk],
                since={pid: since_of[pid] for pid in chunk},
                attendance=attendance,
                cutoff=reach[chunk[0]],
            )
            for key, value in counts.items():
                total[key] += value
            begin = end
        return total
    except Exception:
        logger.exception("Could not pair the punches just written")
        return None


def compute_activity(employee_ids):
    """Pair the punches of these employees; returns the summed counts and how many employees were skipped."""
    from employee.models import Employee

    total = dict(_counts(), skipped=0, stale=0)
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
    try:  # attendance left on a day its punches no longer belong to goes with the recompute
        total["stale"] = drop_orphan_attendance([e.pk for e in ready])
    except Exception:
        logger.exception("Could not check for stale attendance")
    return total
