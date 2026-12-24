"""
Modern attendance dashboard views — KPI summary + ApexCharts.

Accessible at /attendance/dashboard/modern/ alongside the existing dashboard.
"""

import calendar
import logging
from datetime import date, datetime, timedelta

from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils.translation import gettext as _

from base.decorators import manager_can_enter
from base.models import Department, EmployeeShift, WorkType
from horilla.date_range import clamp_date_range
from horilla.decorators import login_required
from horilla.week import week_start as _calendar_week_start

logger = logging.getLogger(__name__)


def _parse_period(request):
    """Parse from_date and to_date from GET params. Defaults to current month."""
    today = date.today()
    month_start, month_end = _current_month_bounds()
    from_str = request.GET.get("from_date")
    to_str = request.GET.get("to_date")
    try:
        from_date = date.fromisoformat(from_str) if from_str else month_start
    except (ValueError, TypeError):
        from_date = month_start
    try:
        to_date = date.fromisoformat(to_str) if to_str else month_end
    except (ValueError, TypeError):
        to_date = month_end
    if to_date < from_date:
        from_date, to_date = to_date, from_date
    return clamp_date_range(from_date, to_date)


def _period_label(from_date, to_date):
    """Human label for a period: "October 2026" for a single month, else a range."""
    if from_date.year == to_date.year and from_date.month == to_date.month:
        return from_date.strftime("%B %Y")
    if from_date == to_date:
        return from_date.strftime("%b %d, %Y")
    return f"{from_date.strftime('%b %d, %Y')} – {to_date.strftime('%b %d, %Y')}"


def _current_month_bounds():
    """First and last calendar day of the current month (server "today").

    Default period for the charts when the dashboard's from/to period
    picker sends no dates. (The KPI cards in attendance_kpi_data are
    day-scoped instead - see that function's own docstring.)
    """
    today = date.today()
    start = today.replace(day=1)
    last_day = calendar.monthrange(today.year, today.month)[1]
    end = today.replace(day=last_day)
    return start, end


def _missing_punches_employees(today=None, employee_ids=None):
    """
    Active employees who should already be at work today but haven't
    clocked in: their shift's scheduled start time for today has already
    passed, they're not on approved leave, and no AttendanceActivity
    (punch-in) row exists for them today.

    Employees with no shift assigned are skipped entirely -- there's no
    schedule to compare "has it started" against.

    `employee_ids`, when given (e.g. a manager's team-scoped id list from
    base.dashboard._scoped_active_employee_ids), restricts the candidates
    to that set -- shared with the main HR dashboard's own Offline KPI so
    both cards agree on both definition and scope.
    """
    from attendance.models import AttendanceActivity
    from base.models import EmployeeShiftSchedule
    from employee.models import Employee
    from leave.models import LeaveRequest

    today = today or date.today()
    now_time = datetime.now().time()
    weekday = today.strftime("%A").lower()

    on_leave_ids = LeaveRequest.employees_on_leave_today(
        today=today, status=["approved", "cancel_requested"]
    ).values_list("employee_id", flat=True)
    checked_in_ids = AttendanceActivity.objects.filter(
        attendance_date=today
    ).values_list("employee_id", flat=True)

    candidates = (
        Employee.objects.filter(is_active=True)
        .exclude(id__in=on_leave_ids)
        .exclude(id__in=checked_in_ids)
        .select_related("employee_work_info__shift_id")
    )
    if employee_ids is not None:
        candidates = candidates.filter(id__in=employee_ids)

    shift_ids = {
        emp.employee_work_info.shift_id_id
        for emp in candidates
        if getattr(emp, "employee_work_info", None)
        and emp.employee_work_info.shift_id_id
    }
    # One lookup for every shift's schedule on today's weekday, instead of a
    # query per candidate employee.
    schedules = {
        schedule.shift_id_id: schedule
        for schedule in EmployeeShiftSchedule.objects.filter(
            shift_id_id__in=shift_ids, day__day=weekday
        )
    }

    missing_ids = []
    for emp in candidates:
        work_info = getattr(emp, "employee_work_info", None)
        if not work_info or not work_info.shift_id_id:
            continue
        schedule = schedules.get(work_info.shift_id_id)
        if schedule and schedule.start_time and schedule.start_time <= now_time:
            missing_ids.append(emp.id)

    return Employee.objects.filter(id__in=missing_ids)


def _scoped_employees(request):
    """Active employees, restricted to a reporting manager's subordinates
    when they lack attendance.view_attendance; unrestricted otherwise."""
    from base.methods import filtersubordinatesemployeemodel
    from employee.models import Employee

    employees = Employee.objects.filter(is_active=True)
    return filtersubordinatesemployeemodel(
        request, employees, perm="attendance.view_attendance"
    )


def expected_employee_ids(employees, start, end):
    """
    Ids of the employees expected to attend between start and end: those
    with a shift, plus anyone without one who actually has attendance in
    the range. The shift is optional and someone without one can still
    clock in; they count when they do, but are never "absent". Used for the
    expected / absent / rate figures here and on the main dashboard.
    """
    from attendance.models import Attendance

    with_shift = set(
        employees.filter(employee_work_info__shift_id__isnull=False).values_list(
            "id", flat=True
        )
    )
    attended = set(
        Attendance.objects.filter(
            employee_id__in=employees,
            attendance_date__gte=start,
            attendance_date__lte=end,
        ).values_list("employee_id", flat=True)
    )
    return with_shift | attended


def half_day_leave_q(day):
    """
    Leave requests that are only half a day on ``day``: day itself is a
    half-day boundary. A multi-day leave's middle days are always full days,
    however its start and end are split.
    """
    halves = ["first_half", "second_half"]
    return Q(start_date=day, start_date_breakdown__in=halves) | Q(
        end_date=day, end_date_breakdown__in=halves
    )


def leave_employee_ids(leaves, day):
    """
    (on leave, on full-day leave) employee id sets for ``day`` from
    ``leaves``, the approved leave requests that cover it.
    """
    on_leave = set(leaves.values_list("employee_id", flat=True))
    full_day = set(
        leaves.exclude(half_day_leave_q(day)).values_list("employee_id", flat=True)
    )
    return on_leave, full_day


def expected_today_ids(employees, day, present_ids, on_leave_ids):
    """
    Ids of the employees expected in on ``day``, for the attendance rate on
    both dashboards: expected_employee_ids, less anyone on approved leave,
    plus whoever is present anyway (e.g. in for the other half of a half-day
    leave), so the rate never goes over 100%. On a working day this is
    exactly present + not checked in.
    """
    return (expected_employee_ids(employees, day, day) - on_leave_ids) | present_ids


def _expected_attendance_days(employees, start, end):
    """
    {employee id: [dates]} as in _expected_work_days for employees with a
    shift. An employee without a shift is expected only on the days they
    actually attended, so they are never counted absent.
    """
    from attendance.models import Attendance

    expected = _expected_work_days(employees, start, end)
    without_shift = set(
        employees.filter(employee_work_info__shift_id__isnull=True).values_list(
            "id", flat=True
        )
    )
    if without_shift:
        attended = {}
        for row in Attendance.objects.filter(
            employee_id__in=without_shift,
            attendance_date__gte=start,
            attendance_date__lte=end,
        ).values("employee_id", "attendance_date"):
            attended.setdefault(row["employee_id"], set()).add(row["attendance_date"])
        for emp_id in without_shift:
            expected[emp_id] = sorted(attended.get(emp_id, ()))
    return expected


@login_required
@manager_can_enter("attendance.view_attendance")
def attendance_dashboard_view(request):
    """Render the modern attendance dashboard page."""
    return render(request, "attendance/dashboard.html")


@login_required
def attendance_kpi_data(request):
    """Return attendance KPI summary data as JSON.

    Every card here (Checked In Today, On Time, Late Arrival, Not Checked
    In Today, OT Pending) is a real-time, current-day snapshot
    (attendance_date = today) - unlike the charts elsewhere in this file,
    which follow the dashboard's from/to period picker via _parse_period().
    """
    from attendance.filters import get_expected_to_check_in
    from attendance.models import Attendance, AttendanceLateComeEarlyOut
    from leave.models import LeaveRequest

    employees = _scoped_employees(request)
    total_employees = employees.count()

    # Strictly today's date, with no fallback to an older day that has data:
    # the card's own label ("Checked In Today") and the date actually being
    # filtered/linked to must agree - a 0 for today is a more honest result
    # than a non-zero count for some other day.
    today = date.today()

    on_leave_ids, full_day_leave_ids = leave_employee_ids(
        LeaveRequest.objects.filter(
            employee_id__in=employees,
            status__in=["approved", "cancel_requested"],
            start_date__lte=today,
        ).filter(Q(end_date__gte=today) | Q(end_date__isnull=True, start_date=today)),
        today,
    )

    # Everyone with an attendance row today, validated or not, except anyone
    # on a full-day approved leave (counted as on leave) - matches the main
    # HR dashboard's definition (base/dashboard.py's dashboard_kpi_data) and
    # the card's own link, which has no attendance_validated filter.
    present_ids = (
        set(
            Attendance.objects.filter(
                attendance_date=today,
                employee_id__is_active=True,
                employee_id__in=employees,
            ).values_list("employee_id", flat=True)
        )
        - full_day_leave_ids
    )
    present_today = len(present_ids)

    # Out of the employees expected today: those with a shift, plus anyone
    # without one who clocked in anyway, less anyone on approved leave
    # (expected_today_ids, the same rule as the main dashboard).
    expected_employees = len(
        expected_today_ids(employees, today, present_ids, on_leave_ids)
    )
    attendance_rate = (
        round((present_today / expected_employees * 100), 1)
        if expected_employees > 0
        else 0
    )

    # Not scoped to attendance_validated=False: "On Time" below is
    # present_ids less the late arrivals, so both sides need the same
    # validated+unvalidated scope or the subtraction undercounts lateness
    # and inflates "On Time". Late arrivals and early outs count only for
    # employees in present_ids, so someone on a full-day leave who clocked
    # in (counted as on leave, not present) is not late either, and
    # on time + late = checked in today.
    def _late_early_ids(kind):
        return (
            set(
                AttendanceLateComeEarlyOut.objects.filter(
                    type=kind,
                    attendance_id__attendance_date=today,
                    employee_id__in=employees,
                ).values_list("employee_id", flat=True)
            )
            & present_ids
        )

    late_ids = _late_early_ids("late_come")
    late_come = len(late_ids)
    early_out = len(_late_early_ids("early_out"))
    on_time = len(present_ids - late_ids)

    # Not Checked In Today - employees still expected to check in today: reuses the
    # exact "expected to check in" rule the main HR dashboard's KPI and the
    # employee list filter already share (attendance/filters.py::
    # get_expected_to_check_in - active, not already present today, not on
    # approved leave today), so this card's count and its destination list
    # agree.
    expected_to_check_in = get_expected_to_check_in(
        employees, "expected_to_check_in", today
    ).count()

    # Pending overtime approval, for today's attendance only - same
    # reasoning as "On Time" above, matches the "OT Attendances" tab's own
    # active-employee scoping.
    pending_overtime = 0
    try:
        pending_overtime = Attendance.objects.filter(
            attendance_date=today,
            attendance_overtime_approve=False,
            attendance_validated=True,
            overtime_second__gt=0,
            employee_id__is_active=True,
            employee_id__in=employees,
        ).count()
    except Exception:
        logger.exception("Pending overtime query failed")

    # ids (not just the count) so the dashboard tile can link straight to
    # the Employee list pre-filtered to exactly these people via repeated
    # ?employee_id=<id> params (EmployeeFilter.employee_id, a
    # ModelMultipleChoiceFilter on id) instead of a dedicated page.
    missing_punches_ids = list(
        _missing_punches_employees(today, employee_ids=employees).values_list(
            "id", flat=True
        )
    )

    return JsonResponse(
        {
            "total_employees": total_employees,
            "expected_employees": expected_employees,
            "present_today": present_today,
            "attendance_rate": attendance_rate,
            "on_time": on_time,
            "late_come": late_come,
            "early_out": early_out,
            "expected_to_check_in": expected_to_check_in,
            "pending_overtime": pending_overtime,
            "missing_punches": len(missing_punches_ids),
            "missing_punches_ids": missing_punches_ids,
            "date": today.isoformat(),
        }
    )


@login_required
def attendance_late_early_data(request):
    """Late come and early out breakdown by department for the current month."""
    from attendance.models import AttendanceLateComeEarlyOut

    month_start, month_end = _parse_period(request)
    late_data = []
    early_data = []
    employees = _scoped_employees(request)

    try:
        # Plain row count, not distinct-employee: AttendanceLateComeEarlyOut
        # is unique per (attendance, type) - see Attendance's own
        # unique_together - so over a month range this is total late-arrival
        # incidents in the department (per-department counts here sum to
        # the department total, unlike a distinct-employee dedup, which
        # would collapse an employee's multiple late days into one).
        late = (
            AttendanceLateComeEarlyOut.objects.filter(
                type="late_come",
                attendance_id__attendance_date__gte=month_start,
                attendance_id__attendance_date__lte=month_end,
                employee_id__in=employees,
            )
            .order_by()
            .values("employee_id__employee_work_info__department_id__department")
            .annotate(count=Count("id"))
            .order_by("-count")
        )
        for item in late:
            dept = item["employee_id__employee_work_info__department_id__department"]
            if dept:
                late_data.append({"department": dept, "count": item["count"]})

        early = (
            AttendanceLateComeEarlyOut.objects.filter(
                type="early_out",
                attendance_id__attendance_date__gte=month_start,
                attendance_id__attendance_date__lte=month_end,
                employee_id__in=employees,
            )
            .order_by()
            .values("employee_id__employee_work_info__department_id__department")
            .annotate(count=Count("id"))
            .order_by("-count")
        )
        for item in early:
            dept = item["employee_id__employee_work_info__department_id__department"]
            if dept:
                early_data.append({"department": dept, "count": item["count"]})
    except Exception:
        logger.exception("Late and early query failed")

    return JsonResponse(
        {
            "late_come": late_data,
            "early_out": early_data,
            "date": month_end.isoformat(),
            "from_date": month_start.isoformat(),
            "to_date": month_end.isoformat(),
            "month": _period_label(month_start, month_end),
        }
    )


@login_required
def attendance_overtime_summary(request):
    """Overtime summary by department for the current month."""
    from attendance.models import Attendance

    from_date, to_date = _parse_period(request)
    today = to_date
    first_of_month = from_date
    departments = []
    employees = _scoped_employees(request)

    try:
        data = (
            Attendance.objects.filter(
                attendance_date__gte=first_of_month,
                attendance_date__lte=today,
                attendance_validated=True,
                overtime_second__gt=0,
                employee_id__in=employees,
            )
            .order_by()
            .values("employee_id__employee_work_info__department_id__department")
            .annotate(
                total_ot=Sum("overtime_second"),
                total_approved=Sum("approved_overtime_second"),
                count=Count("employee_id", distinct=True),
            )
            .order_by("-total_ot")
        )

        for item in data:
            dept = item["employee_id__employee_work_info__department_id__department"]
            if dept:
                departments.append(
                    {
                        "department": dept,
                        "total_hours": round((item["total_ot"] or 0) / 3600, 1),
                        "approved_hours": round(
                            (item["total_approved"] or 0) / 3600, 1
                        ),
                        "pending_hours": round(
                            max(
                                (item["total_ot"] or 0) - (item["total_approved"] or 0),
                                0,
                            )
                            / 3600,
                            1,
                        ),
                        "employees": item["count"],
                    }
                )
    except Exception:
        # Keep the chart empty rather than failing the dashboard, but record
        # why: an empty chart from a failed query looks like "no overtime".
        logger.exception("Overtime summary query failed")

    return JsonResponse(
        {
            "departments": departments,
            "month": _period_label(first_of_month, today),
            "from_date": first_of_month.isoformat(),
            "to_date": today.isoformat(),
        }
    )


@login_required
def attendance_hours_distribution(request):
    """Pending hours and employees with pending hours, by department, for the selected period.

    Pending hours come from AttendanceOverTime (the "hour account"), which has
    no attendance_date - it's keyed by its own month/year accounting period,
    so the months overlapping the period bound it. Counts distinct employees
    whose pending balance is positive.
    """
    from attendance.models import AttendanceOverTime

    month_start, month_end = _parse_period(request)
    periods = []
    y, m = month_start.year, month_start.month
    while (y, m) <= (month_end.year, month_end.month):
        periods.append((calendar.month_name[m].lower(), str(y)))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    period_q = Q()
    for month_name, year in periods:
        period_q |= Q(month=month_name, year=year)
    departments = []
    employees = _scoped_employees(request)

    try:
        rows = (
            AttendanceOverTime.objects.filter(
                employee_id__is_active=True,
                employee_id__in=employees,
                hour_pending_second__gt=0,
            )
            .filter(period_q)
            .order_by()
            .values(
                "employee_id__employee_work_info__department_id",
                "employee_id__employee_work_info__department_id__department",
            )
            .annotate(
                pending_employees=Count("employee_id", distinct=True),
                pending_total=Sum("hour_pending_second"),
            )
            .order_by("-pending_total")
        )
        for row in rows:
            dept = row["employee_id__employee_work_info__department_id__department"]
            if dept:
                departments.append(
                    {
                        "department_id": row[
                            "employee_id__employee_work_info__department_id"
                        ],
                        "department": dept,
                        "pending_employees": row["pending_employees"],
                        "pending_hours": round((row["pending_total"] or 0) / 3600, 1),
                    }
                )
    except Exception:
        logger.exception("Hours distribution query failed")

    return JsonResponse({"departments": departments[:10]})


def _expected_work_days(employees, start, end):
    """{employee id: [dates]} each employee was expected to work in [start, end].

    Expected days exclude days before an employee's joining date, approved
    leave and the employee's days off. For an employee with a shift the days
    off come from the roster; one without a shift gets Mon-Fri minus the
    company-wide holidays.
    """
    from base.methods import resolve_days
    from base.models import Holidays
    from leave.methods import holiday_dates_list
    from leave.models import LeaveRequest

    holiday_dates = set(
        holiday_dates_list(
            Holidays.objects.filter(
                start_date__lte=end,
                end_date__gte=start,
                is_specific=False,
            )
        )
    )
    all_dates = [
        start + timedelta(days=offset) for offset in range((end - start).days + 1)
    ]
    default_dates = [d for d in all_dates if d.weekday() < 5 and d not in holiday_dates]

    leave_ranges = {}
    for leave in LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"],
        employee_id__in=employees,
        start_date__lte=end,
        end_date__gte=start,
    ).values("employee_id", "start_date", "end_date"):
        leave_ranges.setdefault(leave["employee_id"], []).append(
            (leave["start_date"], leave["end_date"] or leave["start_date"])
        )

    rows = list(
        employees.values(
            "id", "employee_work_info__date_joining", "employee_work_info__shift_id"
        )
    )
    roster = resolve_days(
        [row["id"] for row in rows if row["employee_work_info__shift_id"]], start, end
    )
    expected = {}
    for row in rows:
        emp_id = row["id"]
        join_date = row["employee_work_info__date_joining"]
        if row["employee_work_info__shift_id"]:
            holidays, week_offs = roster.off_sets(emp_id)
            scheduled = [
                d for d in all_dates if d not in holidays and d not in week_offs
            ]
        else:
            scheduled = default_dates
        ranges = leave_ranges.get(emp_id, ())
        expected[emp_id] = [
            d
            for d in scheduled
            if (not join_date or d >= join_date)
            and not any(first <= d <= last for first, last in ranges)
        ]
    return expected


def _half_day_leave_days(employees, start, end):
    """
    {employee id: {dates}} in [start, end] that are only half a day of an
    approved leave (half_day_leave_q): the first or last day of a leave
    split into halves.
    """
    from leave.models import LeaveRequest

    halves = ("first_half", "second_half")
    days = {}
    for leave in LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"],
        employee_id__in=employees,
        start_date__lte=end,
    ).filter(Q(end_date__gte=start) | Q(end_date__isnull=True, start_date__gte=start)):
        last = leave.end_date or leave.start_date
        for day, breakdown in (
            (leave.start_date, leave.start_date_breakdown),
            (last, leave.end_date_breakdown),
        ):
            if breakdown in halves and start <= day <= end:
                days.setdefault(leave.employee_id_id, set()).add(day)
    return days


def _group_attendance_stats(request, group_field):
    """Expected vs. attended employee-days per group, current month so far.

    `group_field` is an Employee lookup (department / shift / work type name).
    "Expected" days are as in _expected_attendance_days. Only attendance on
    an expected day counts as present (as top absentees): a day worked on a
    weekend, a holiday or a leave day doesn't make up for a weekday missed.
    A half-day leave day is expected when the employee came in for the other
    half, as on the Daily Attendance Rate chart, and not counted otherwise.
    Returns {group: {"expected": int, "absent": int}} for groups with at
    least one expected day.
    """
    from attendance.models import Attendance

    month_start, month_end = _parse_period(request)
    month_end = min(month_end, date.today())

    employees = _scoped_employees(request)
    rows = list(employees.values("id", group_field))
    if not rows:
        return {}
    expected_days = _expected_attendance_days(employees, month_start, month_end)

    attended = {}
    for row in Attendance.objects.filter(
        attendance_date__gte=month_start,
        attendance_date__lte=month_end,
        employee_id__is_active=True,
        employee_id__in=employees,
    ).values("employee_id", "attendance_date"):
        attended.setdefault(row["employee_id"], set()).add(row["attendance_date"])
    half_days = _half_day_leave_days(employees, month_start, month_end)

    stats = {}
    for emp in rows:
        group = emp[group_field]
        if not group:
            continue
        present = attended.get(emp["id"], set())
        expected = set(expected_days.get(emp["id"], ())) | (
            present & half_days.get(emp["id"], set())
        )
        absent = sum(1 for d in expected if d not in present)
        bucket = stats.setdefault(group, {"expected": 0, "absent": 0})
        bucket["expected"] += len(expected)
        bucket["absent"] += absent

    return {g: v for g, v in stats.items() if v["expected"] > 0}


def _group_rate_payload(request, stats, label_key, rate_of):
    month_start, month_end = _parse_period(request)
    # The period counted, as in _group_attendance_stats: up to today.
    month_end = max(month_start, min(month_end, date.today()))
    items = []
    for group, v in stats.items():
        absent_pct = round(v["absent"] / v["expected"] * 100, 1)
        items.append(
            {
                label_key: group,
                "rate": rate_of(absent_pct),
                "absent_days": v["absent"],
                "present_days": v["expected"] - v["absent"],
                "expected_days": v["expected"],
            }
        )
    return items, {
        "month": _period_label(month_start, month_end),
        "from_date": month_start.isoformat(),
        "to_date": month_end.isoformat(),
    }


ATTENDANCE_DIMENSIONS = {
    "shift": "employee_work_info__shift_id__employee_shift",
    "department": "employee_work_info__department_id__department",
    "work_type": "employee_work_info__work_type_id__work_type",
}


ATTENDANCE_DIMENSION_MODELS = {
    "shift": (EmployeeShift, "employee_shift"),
    "department": (Department, "department"),
    "work_type": (WorkType, "work_type"),
}


def _rate_by_dimension(request, rate_of):
    """Shared body of the Attendance % / Absence % endpoints.

    Both use _group_attendance_stats, so date scope, leave / holiday
    handling and employee scoping are identical. `rate_of` maps the absence
    percentage to the rate being charted; groups are returned highest first.
    """
    dimension = request.GET.get("dimension", "shift")
    group_field = ATTENDANCE_DIMENSIONS.get(dimension)
    if group_field is None:
        return JsonResponse({"error": "invalid dimension"}, status=400)

    items = []
    meta = {}
    try:
        stats = _group_attendance_stats(request, group_field)
        items, meta = _group_rate_payload(request, stats, "label", rate_of)
        items.sort(key=lambda x: x["rate"], reverse=True)
        # Ids let the chart redirect to the attendance list filtered on the group.
        model, name_field = ATTENDANCE_DIMENSION_MODELS[dimension]
        ids = dict(
            model.objects.filter(
                **{f"{name_field}__in": [i["label"] for i in items]}
            ).values_list(name_field, "id")
        )
        for item in items:
            item["id"] = ids.get(item["label"])
    except Exception:
        logger.exception("Attendance rate by %s query failed", dimension)
    return JsonResponse({"dimension": dimension, "items": items, **meta})


@login_required
def attendance_percentage_by_dimension(request):
    """Attendance rate (%) for the current month, grouped by ?dimension=
    (shift | department | work_type; default shift)."""
    return _rate_by_dimension(request, lambda pct: round(100 - pct, 1))


@login_required
def absence_percentage_by_dimension(request):
    """Absence rate (%) for the current month, grouped by ?dimension=
    (shift | department | work_type; default shift)."""
    return _rate_by_dimension(request, lambda pct: pct)


@login_required
def attendance_avg_working_hours(request):
    """Average working hours per department for the current month."""
    from attendance.models import Attendance

    from_date, to_date = _parse_period(request)
    today = to_date
    first_of_month = from_date
    departments = []
    employees = _scoped_employees(request)

    try:
        data = (
            Attendance.objects.filter(
                attendance_date__gte=first_of_month,
                attendance_date__lte=today,
                at_work_second__gt=0,
                employee_id__in=employees,
            )
            .order_by()
            .values("employee_id__employee_work_info__department_id__department")
            .annotate(
                total_seconds=Sum("at_work_second"),
                att_count=Count("id"),
                emp_count=Count("employee_id", distinct=True),
            )
            .order_by("-total_seconds")
        )

        for item in data:
            dept = item["employee_id__employee_work_info__department_id__department"]
            if not dept:
                continue
            total_hrs = (item["total_seconds"] or 0) / 3600
            avg_per_day = (
                round(total_hrs / item["att_count"], 1) if item["att_count"] > 0 else 0
            )
            departments.append(
                {
                    "department": dept,
                    "avg_hours_per_day": avg_per_day,
                    "total_hours": round(total_hrs, 1),
                    "employees": item["emp_count"],
                }
            )

        departments.sort(key=lambda x: x["avg_hours_per_day"], reverse=True)
    except Exception:
        logger.exception("Average working hours query failed")

    return JsonResponse(
        {
            "departments": departments[:10],
            "month": _period_label(first_of_month, today),
            "from_date": first_of_month.isoformat(),
            "to_date": today.isoformat(),
        }
    )


@login_required
def attendance_top_absentees(request):
    """Top 10 employees with most absences in the current month."""
    from attendance.models import Attendance

    from_date, to_date = _parse_period(request)
    today = min(to_date, date.today())
    first_of_month = from_date
    absentees = []

    try:
        employees = _scoped_employees(request)
        expected_days = _expected_attendance_days(employees, first_of_month, today)
        attended = {}
        for row in Attendance.objects.filter(
            employee_id__in=employees,
            attendance_date__gte=first_of_month,
            attendance_date__lte=today,
        ).values("employee_id", "attendance_date"):
            attended.setdefault(row["employee_id"], set()).add(row["attendance_date"])

        for emp in employees:
            expected = expected_days.get(emp.id, [])
            if not expected:
                continue
            present_days = sum(1 for d in expected if d in attended.get(emp.id, ()))
            absent_days = len(expected) - present_days
            if absent_days > 0:
                absentees.append(
                    {
                        "id": emp.id,
                        "name": emp.get_full_name(),
                        "avatar": emp.get_avatar(),
                        "absent_days": absent_days,
                        "present_days": present_days,
                        "total_days": len(expected),
                        "rate": round((absent_days / len(expected) * 100), 1),
                    }
                )

        absentees.sort(key=lambda x: x["absent_days"], reverse=True)
    except Exception:
        logger.exception("Top absentees query failed")

    return JsonResponse(
        {
            "absentees": absentees[:10],
            "month": _period_label(first_of_month, today),
        }
    )


def _frequent_late_early(request, kind):
    """
    Top 10 employees with the most days recorded as `kind` ("late_come" or
    "early_out") in the selected period, with the days they attended.
    """
    from attendance.models import Attendance, AttendanceLateComeEarlyOut

    from_date, to_date = _parse_period(request)
    today = min(to_date, date.today())
    rows = []

    try:
        employees = _scoped_employees(request)
        flagged = dict(
            AttendanceLateComeEarlyOut.objects.filter(
                type=kind,
                employee_id__in=employees,
                # As the Late Come / Early Out list, which each name opens.
                attendance_id__shift_id__isnull=False,
                attendance_id__attendance_date__gte=from_date,
                attendance_id__attendance_date__lte=today,
            )
            .order_by()
            .values("employee_id")
            .annotate(days=Count("attendance_id", distinct=True))
            .values_list("employee_id", "days")
        )
        attended = dict(
            Attendance.objects.filter(
                employee_id__in=list(flagged),
                attendance_date__gte=from_date,
                attendance_date__lte=today,
            )
            .order_by()
            .values("employee_id")
            .annotate(days=Count("id"))
            .values_list("employee_id", "days")
        )
        for emp in employees.filter(id__in=list(flagged)):
            days = flagged[emp.id]
            attended_days = max(attended.get(emp.id, 0), days)
            rows.append(
                {
                    "id": emp.id,
                    "name": emp.get_full_name(),
                    "avatar": emp.get_avatar(),
                    "days": days,
                    "attended_days": attended_days,
                    "rate": round(days / attended_days * 100, 1),
                }
            )
        rows.sort(key=lambda x: (-x["days"], -x["rate"], x["name"]))
    except Exception:
        # An empty list from a failed query would read as "nobody late".
        logger.exception("Frequent %s query failed", kind)

    return JsonResponse(
        {
            "employees": rows[:10],
            "month": _period_label(from_date, today),
            "from_date": from_date.isoformat(),
            "to_date": today.isoformat(),
        }
    )


@login_required
def attendance_frequent_late(request):
    """Top 10 employees with the most late arrivals in the period."""
    return _frequent_late_early(request, "late_come")


@login_required
def attendance_frequent_early(request):
    """Top 10 employees with the most early departures in the period."""
    return _frequent_late_early(request, "early_out")


def _daily_present_expected(employees, start, end):
    """
    {date: (present, expected, on_shift)} employee counts for each day in
    [start, end],
    by the "Checked In Today" card's rule, so today's rate matches the card:

    - present: employees with attendance that day, less anyone on a full-day
      approved leave (as attendance.filters.get_checked_in_on);
    - expected: employees with a shift, on their working days
      (_expected_work_days: no weekends, holidays, leave or days before
      joining), plus whoever is present anyway (someone without a shift who
      clocked in, the other half of a half-day leave, a Saturday), so the
      rate never goes over 100%;
    - on_shift: how many of the expected had a shift that day; 0 on a day
      off, when anyone who came in wasn't expected (a Saturday).
    """
    from attendance.models import Attendance
    from leave.models import LeaveRequest

    halves = ("first_half", "second_half")
    full_day_leave = {}
    for leave in LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"],
        employee_id__in=employees,
        start_date__lte=end,
    ).filter(Q(end_date__gte=start) | Q(end_date__isnull=True, start_date__gte=start)):
        first, last = leave.start_date, leave.end_date or leave.start_date
        d = max(first, start)
        while d <= min(last, end):
            half = (d == first and leave.start_date_breakdown in halves) or (
                d == last and leave.end_date_breakdown in halves
            )
            if not half:
                full_day_leave.setdefault(d, set()).add(leave.employee_id_id)
            d += timedelta(days=1)

    present = {}
    for row in Attendance.objects.filter(
        attendance_date__gte=start,
        attendance_date__lte=end,
        employee_id__in=employees,
    ).values("employee_id", "attendance_date"):
        d = row["attendance_date"]
        if row["employee_id"] not in full_day_leave.get(d, ()):
            present.setdefault(d, set()).add(row["employee_id"])

    expected = {}
    with_shift = employees.filter(employee_work_info__shift_id__isnull=False)
    for emp_id, dates in _expected_work_days(with_shift, start, end).items():
        for d in dates:
            expected.setdefault(d, set()).add(emp_id)

    counts = {}
    d = start
    while d <= end:
        here = present.get(d, set())
        on_shift = expected.get(d, set())
        counts[d] = (len(here), len(on_shift | here), len(on_shift))
        d += timedelta(days=1)
    return counts


@login_required
def attendance_calendar_heatmap(request):
    """Attendance rate per day (or per ISO week for longer ranges).

    The rate is present / expected, as in _daily_present_expected. A day
    when nobody was expected (a weekend, a holiday, a day still to come) has
    no rate (null) rather than 0%.

    For ≤ 31 days the chart shows one bar per day. Beyond that, daily bars
    cram together — so we aggregate to one bar per ISO week: the week's
    present / expected employee-days.
    """
    from_date, to_date = _parse_period(request)
    span = (to_date - from_date).days
    days = []
    aggregate = "daily"

    def rate_of(present, expected):
        return round(present / expected * 100, 1) if expected else None

    try:
        employees = _scoped_employees(request)
        # Nobody has attended a day still to come.
        last = min(to_date, date.today())
        counts = (
            _daily_present_expected(employees, from_date, last)
            if from_date <= last
            else {}
        )

        if span <= 31:
            d = from_date
            while d <= to_date:
                c, expected, on_shift = counts.get(d, (0, 0, 0))
                days.append(
                    {
                        "date": d.isoformat(),
                        "from_date": d.isoformat(),
                        "to_date": d.isoformat(),
                        "day": d.strftime("%a"),
                        "dom": d.day,
                        "label": (
                            d.strftime("%b %d")
                            if from_date.month != to_date.month
                            else d.day
                        ),
                        "count": c,
                        "expected": expected,
                        "on_shift": on_shift,
                        "rate": rate_of(c, expected),
                    }
                )
                d += timedelta(days=1)
        else:
            aggregate = "weekly"
            week_start = _calendar_week_start(from_date)
            while week_start <= to_date:
                week_end = week_start + timedelta(days=6)
                actual_start = max(week_start, from_date)
                actual_end = min(week_end, to_date)
                present_days = expected_days = on_shift_days = 0
                d = actual_start
                while d <= actual_end:
                    c, expected, on_shift = counts.get(d, (0, 0, 0))
                    present_days += c
                    expected_days += expected
                    on_shift_days += on_shift
                    d += timedelta(days=1)
                days.append(
                    {
                        "date": actual_start.isoformat(),
                        "from_date": actual_start.isoformat(),
                        "to_date": actual_end.isoformat(),
                        "day": actual_start.strftime("%b %d"),
                        "dom": actual_start.day,
                        "label": actual_start.strftime("%b %d"),
                        "count": present_days,
                        "expected": expected_days,
                        "on_shift": on_shift_days,
                        "rate": rate_of(present_days, expected_days),
                    }
                )
                week_start += timedelta(days=7)
    except Exception:
        # An empty chart from a failed query would read as "no attendance".
        logger.exception("Daily attendance rate query failed")

    if from_date.year == to_date.year and from_date.month == to_date.month:
        period_label = from_date.strftime("%B %Y")
    elif from_date.year == to_date.year:
        period_label = (
            f"{from_date.strftime('%b %d')} – {to_date.strftime('%b %d, %Y')}"
        )
    else:
        period_label = (
            f"{from_date.strftime('%b %d, %Y')} – {to_date.strftime('%b %d, %Y')}"
        )

    return JsonResponse(
        {
            "days": days,
            "month": period_label,
            "aggregate": aggregate,
            "period_label": period_label,
        }
    )


@login_required
def attendance_overview(request):
    """Department-wise on-time / late / early counts for the current month.

    One grouped query per metric (present/late/early) instead of the
    original per-department loop, so the query count stays constant no
    matter how many departments exist.
    """
    from attendance.models import Attendance, AttendanceLateComeEarlyOut

    month_start, month_end = _parse_period(request)

    labels = []
    on_time_series = []
    late_series = []
    early_series = []

    try:
        dept_field = "employee_id__employee_work_info__department_id__department"
        employees = _scoped_employees(request)

        present_by_dept = {
            row[dept_field]: row["c"]
            for row in (
                Attendance.objects.filter(
                    attendance_date__gte=month_start,
                    attendance_date__lte=month_end,
                    employee_id__is_active=True,
                    employee_id__in=employees,
                )
                .order_by()
                .values(dept_field)
                .annotate(c=Count("id"))
            )
        }
        late_by_dept = {
            row[dept_field]: row["c"]
            for row in (
                AttendanceLateComeEarlyOut.objects.filter(
                    type="late_come",
                    attendance_id__attendance_date__gte=month_start,
                    attendance_id__attendance_date__lte=month_end,
                    employee_id__is_active=True,
                    employee_id__in=employees,
                )
                .order_by()
                .values(dept_field)
                .annotate(c=Count("id"))
            )
        }
        early_by_dept = {
            row[dept_field]: row["c"]
            for row in (
                AttendanceLateComeEarlyOut.objects.filter(
                    type="early_out",
                    attendance_id__attendance_date__gte=month_start,
                    attendance_id__attendance_date__lte=month_end,
                    employee_id__is_active=True,
                    employee_id__in=employees,
                )
                .order_by()
                .values(dept_field)
                .annotate(c=Count("id"))
            )
        }

        for dept, present_count in sorted(
            present_by_dept.items(), key=lambda kv: kv[1], reverse=True
        ):
            if not dept or not present_count:
                continue
            late_count = late_by_dept.get(dept, 0)
            early_count = early_by_dept.get(dept, 0)
            labels.append(dept)
            on_time_series.append(max(0, present_count - late_count))
            late_series.append(late_count)
            early_series.append(early_count)
    except Exception:
        logger.exception("Attendance overview query failed")

    data_set = [
        {"label": _("On Time"), "data": on_time_series},
        {"label": _("Late Arrival"), "data": late_series},
        {"label": _("Early Departure"), "data": early_series},
    ]
    return JsonResponse(
        {
            "dataSet": data_set,
            "labels": labels,
            "date": month_end.isoformat(),
            "from_date": month_start.isoformat(),
            "to_date": month_end.isoformat(),
            "month": _period_label(month_start, month_end),
        }
    )
