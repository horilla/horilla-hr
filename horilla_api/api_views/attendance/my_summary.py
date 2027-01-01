"""
The employee's own month for the mobile app: the day-wise calendar and the hour figures, taken from the same
calculation as the web Monthly Summary, so the app and the summary page always agree.
"""

import calendar
from datetime import date, datetime

from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance.methods.leave_days import shared_calendar_data
from attendance.views.summary import (
    _build_calendar_context,
    _daily_status_labels,
    _expected_secs,
    _preload_calendar_rows,
    daily_cell,
)
from base.methods import joining_date, resolve_days

OFF_STATUSES = ("paid_leave", "unpaid_leave", "week_off", "holiday", "weekend")


def _month(text):
    """The first day of the asked month ("YYYY-MM"), or of the current one."""
    try:
        return datetime.strptime(str(text), "%Y-%m").date().replace(day=1)
    except ValueError:
        return timezone.localdate().replace(day=1)


def _weight(cell):
    """How much of a working day a cell expects: a day of leave expects none, half a day of leave half."""
    status = cell["status"] if cell else None
    if status in OFF_STATUSES:
        return 0
    if status == "half_present":
        return 0.5
    if status == "split":
        return 0.5 * sum(1 for code in cell.get("halves") or () if code in ("P", "A"))
    return 1


class MyMonthlySummaryView(APIView):
    """GET ``?month=YYYY-MM``: the caller's day-wise statuses, day counts and hours for that month."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        employee = getattr(request.user, "employee_get", None)
        if employee is None:
            return Response({"error": "No employee profile"}, status=404)
        first = _month(request.query_params.get("month"))
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        today = timezone.localdate()
        through = min(last, today) if first <= today else first
        labels = _daily_status_labels()

        with shared_calendar_data():
            _preload_calendar_rows([employee], first, through)
            context = _build_calendar_context(
                employee, first, through, show_future_leave=True
            )
        cells = {
            c["date"]: c
            for m in context["months"]
            for w in m["weeks"]
            for c in w
            if c and c["status"] != "out_of_range"
        }
        roster = resolve_days([employee.pk], first, last)
        joined = joining_date(employee)

        days, credited, expected = [], 0, 0.0
        for n in range((last - first).days + 1):
            day = date.fromordinal(first.toordinal() + n)
            cell = cells.get(day)
            resolved = roster.day(employee.pk, day)
            if joined and day < joined:
                continue
            if resolved.is_working:
                expected += _expected_secs(resolved) * _weight(cell)
            if not cell:
                continue
            shown = daily_cell(cell)
            seconds = int(cell.get("hours_second") or 0)
            credited += seconds if day <= today else 0
            days.append(
                {
                    "date": day.isoformat(),
                    "status": shown["status"],
                    "code": shown["code"],
                    "label": labels.get(shown["status"], shown["status"]),
                    "detail": cell.get("detail") or "",
                    "seconds": seconds,
                    "hours": cell.get("hours_label") or "",
                    "conflict": shown["conflict"],
                    "reason": cell.get("conflict_reason") or "",
                    "resolved": shown["resolved"],
                    "ahead": shown["ahead"],
                }
            )

        counts = context["cal_summary"]
        overtime = (
            counts["ot_regular_seconds"]
            + counts["ot_week_off_seconds"]
            + counts["ot_holiday_seconds"]
        )
        expected = int(expected)
        return Response(
            {
                "month": first.strftime("%Y-%m"),
                "from": first.isoformat(),
                "to": last.isoformat(),
                "counts": {
                    key: counts[key]
                    for key in (
                        "present",
                        "absent",
                        "paid_leave",
                        "unpaid_leave",
                        "week_off",
                        "holiday",
                        "upcoming",
                        "conflict",
                    )
                },
                "hours": {
                    "worked_seconds": credited,
                    "expected_seconds": expected,
                    "pending_seconds": max(expected - credited, 0),
                    "overtime_seconds": overtime,
                },
                "days": days,
            }
        )
