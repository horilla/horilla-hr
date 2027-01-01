"""
Screen-shaped aggregates for the mobile client.

Everything else in this API is resource-shaped, and rightly so. The home
screen is the exception: it renders punch state, today's hours, a role band,
who is on leave, the latest announcement and an unread badge, which came to
eight or more round trips on a cold start over a mobile network. The previous
Flutter app made fourteen.

Deliberately narrow. This returns exactly what the home screen draws and
nothing else -- it is a view of existing data, not a second API. Resist
growing it into a general-purpose "give me everything" endpoint; if another
screen needs an aggregate, it gets its own, so each one stays readable and
cheap.
"""

from datetime import date, datetime, timedelta

from django.apps import apps
from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from attendance.methods.shift_window import current_attendance_day
from attendance.methods.utils import get_client_ip
from attendance.models import Attendance, AttendanceActivity
from base.methods import resolve_days
from horilla_api.api_methods.base.announcements import announcements_for
from horilla_api.api_methods.base.capabilities import build_capabilities


def _format_seconds(seconds):
    seconds = max(int(seconds or 0), 0)
    return f"{seconds // 3600:02}:{(seconds % 3600) // 60:02}:{seconds % 60:02}"


def _todays_activities(employee, day=None):
    """The activities of the attendance day of the shift window that holds now."""
    return list(
        AttendanceActivity.objects.filter(
            employee_id=employee,
            attendance_date=day or current_attendance_day(employee),
        ).order_by("in_datetime")
    )


def _moment(day, moment):
    """
    Rebuild a datetime from the date+time pair rather than reading the
    nullable DateTimeField beside it.

    AttendanceActivity carries two parallel representations: clock_in_date +
    clock_in (always written) and in_datetime (nullable, written by a
    different path), and the same on the way out. A row can therefore carry a
    clock_out with no out_datetime, which is what demo and imported data look
    like. attendance.methods.utils.activity_datetime rebuilds from the pairs
    for this reason; it is not reused here because it insists on both ends of
    an activity and the last one of a day is usually still open.
    """
    return datetime.combine(day, moment) if day and moment else None


def _break_seconds(activities):
    """
    Time between clocking out and clocking back in again today.

    Not a stored field -- Attendance records at_work_second and
    overtime_second but no break total -- so it is derived from the gaps
    between consecutive activity pairs. Computed here rather than in the
    client so every caller agrees on the number.
    """
    total = 0
    for previous, nxt in zip(activities, activities[1:]):
        left = _moment(previous.clock_out_date, previous.clock_out)
        right = _moment(nxt.clock_in_date, nxt.clock_in)
        if left and right:
            gap = (right - left).total_seconds()
            if gap > 0:
                total += gap
    return int(total)


def _punch_log_block(employee, day=None):
    """The clock state from the individual punches of the current shift window: open when the latest is a check in."""
    from attendance.methods.punch_fix_summary import day_punches
    from attendance.models import PunchLog

    today = day_punches(employee, day or current_attendance_day(employee))
    first_in = today.filter(punch_code=PunchLog.IN).first()
    open_now = PunchLog.is_open(
        employee
    )  # a check in whose shift window is over no longer counts as open
    last = (
        PunchLog.objects.filter(employee_id=employee)
        .order_by("punch_time", "id")
        .last()
        if open_now
        else today.last()
    )
    return {
        "is_clocked_in": open_now,
        "clock_in_time": (
            timezone.localtime(first_in.punch_time).strftime("%H:%M")
            if first_in
            else None
        ),
        "last_activity_at": (
            timezone.localtime(last.punch_time).isoformat() if open_now else None
        ),
    }


def _punch_block(employee, activities, day=None):
    if not getattr(settings, "PAIR_PUNCHES", False):
        return _punch_log_block(employee, day)
    open_activity = next((a for a in activities if not a.clock_out), None)
    first = activities[0] if activities else None
    return {
        "is_clocked_in": open_activity is not None,
        "clock_in_time": first.clock_in.strftime("%H:%M") if first else None,
        "last_activity_at": (
            _moment(open_activity.clock_in_date, open_activity.clock_in).isoformat()
            if open_activity
            and _moment(open_activity.clock_in_date, open_activity.clock_in)
            else None
        ),
    }


def _geofence_block(employee, client_ip=None):
    """
    Config only. The client sends coordinates and the punch endpoint rules.

    ``geofences`` lists every place this employee may punch from and ``location_required`` says whether a
    mobile punch of theirs is checked against them at all (their treatment decides). The other keys are the
    original ones, for app versions that read only those: the company's default fence when it reaches the
    employee, otherwise ``enabled: false``, so an old app never blocks a punch the server would allow.
    """
    from attendance.methods.punch_restrictions import (
        in_ip_restriction,
        ip_on_networks,
        location_required_on_mobile,
        location_sites,
        network_entries,
    )
    from geofencing.models import GeoFencing

    company = employee.get_company()
    sites = location_sites(employee, company) if company else []
    block = {"enabled": False}
    # the company's own fence, else the global one
    fence = GeoFencing.for_company(company) if company else None
    if fence is not None and fence.start:
        default = next(
            (
                s
                for s in sites
                if (s[1], s[2], s[3])
                == (fence.latitude, fence.longitude, fence.radius_in_meters)
            ),
            None,
        )
        if default is not None:
            block = {
                "enabled": True,
                "latitude": fence.latitude,
                "longitude": fence.longitude,
                "radius_in_meters": fence.radius_in_meters,
            }
    block["geofences"] = [
        {
            "name": name,
            "latitude": lat,
            "longitude": lon,
            "radius_in_meters": radius,
            "unrestricted_out": unrestricted_out,
        }
        for name, lat, lon, radius, unrestricted_out in sites
    ]
    block["location_required"] = bool(sites) and location_required_on_mobile(
        employee, company
    )
    # the address the server sees, only for someone an IP restriction applies to: for the rest it means nothing
    if client_ip and company and in_ip_restriction(employee, company, company):
        block["client_ip"] = client_ip
        block["on_network"] = ip_on_networks(
            client_ip, network_entries(employee, company, company)[0]
        )
    return block


def _face_block(employee):
    """Face detection as it stands for this employee right now; ``{"enabled": false}`` when it is not installed or off."""
    if not apps.is_installed("facedetection"):
        return {"enabled": False}
    from facedetection.services import mobile_block

    try:
        return mobile_block(employee)
    except Exception:  # pylint: disable=broad-except
        return {"enabled": False}


def _on_leave_today(employee):
    if not apps.is_installed("leave"):
        return []
    LeaveRequest = apps.get_model("leave", "LeaveRequest")
    today = date.today()
    requests = (
        LeaveRequest.objects.filter(
            status__in=["approved", "cancel_requested"],
            start_date__lte=today,
            end_date__gte=today,
        )
        .select_related("employee_id")
        .exclude(employee_id=employee)[:10]
    )
    return [
        {
            "id": leave.employee_id.id,
            "name": leave.employee_id.get_full_name(),
            "leave_type": getattr(leave.leave_type_id, "leave_type", None),
        }
        for leave in requests
        if leave.employee_id
    ]


def _latest_announcement(employee):
    """
    The newest announcement this employee is actually an audience for.

    Announcements carry targeting (``employees``, ``department``,
    ``job_position``, or the denormalised ``filtered_employees``) and an
    ``expire_date``. Taking ``objects.order_by("-created_at").first()`` ignores
    both, so the home screen served a department-targeted or long-expired
    announcement to everyone in the company. The manager scopes by company, so
    this was never cross-tenant -- but "everyone in the company" is not the
    audience the author chose.
    """
    announcement = announcements_for(employee).order_by("-created_at").first()
    if not announcement:
        return None
    return {
        "id": announcement.id,
        "title": announcement.title,
        "created_at": announcement.created_at.isoformat(),
    }


def _unread_notification_count(user):
    return user.notifications.unread().count()


def _pending_approvals(request):
    """
    What is waiting on this caller to decide, by kind.

    Built from the same scoping the list endpoints use, so the count matches
    what a client sees when it opens those lists. The caller's own requests
    are excluded: every list includes them, and no one approves their own.
    Kinds with no manager path (reimbursements need the payroll permission)
    count only for callers who could act on them.
    """
    from base.methods import filtersubordinates
    from base.models import ShiftRequest, WorkTypeRequest
    from horilla_api.api_methods.base.methods import permission_based_queryset

    employee = request.user.employee_get
    by_kind = {}

    if apps.is_installed("leave"):
        from leave.methods import filter_conditional_leave_request

        LeaveRequest = apps.get_model("leave", "LeaveRequest")
        LeaveAllocationRequest = apps.get_model("leave", "LeaveAllocationRequest")
        leave = filtersubordinates(
            request, LeaveRequest.objects.all(), "leave.view_leaverequest"
        ) | filter_conditional_leave_request(request)
        by_kind["leave"] = (
            leave.filter(status="requested")
            .exclude(employee_id=employee)
            .distinct()
            .count()
        )
        by_kind["allocation"] = (
            filtersubordinates(
                request,
                LeaveAllocationRequest.objects.all(),
                "leave.view_leaveallocationrequest",
            )
            .filter(status="requested")
            .exclude(employee_id=employee)
            .count()
        )

    by_kind["attendance"] = (
        filtersubordinates(
            request=request,
            perm="attendance.view_attendance",
            queryset=Attendance.objects.filter(is_validate_request=True),
        )
        .exclude(employee_id=employee)
        .count()
    )

    for kind, model, perm in (
        ("shift", ShiftRequest, "base.view_shiftrequest"),
        ("work_type", WorkTypeRequest, "base.view_worktyperequest"),
    ):
        by_kind[kind] = (
            permission_based_queryset(
                request.user, perm, model.objects.all(), user_obj=True
            )
            .filter(approved=False, canceled=False)
            .exclude(employee_id=employee)
            .count()
        )

    if apps.is_installed("payroll") and request.user.has_perm(
        "payroll.change_reimbursement"
    ):
        Reimbursement = apps.get_model("payroll", "Reimbursement")
        by_kind["reimbursement"] = (
            Reimbursement.objects.filter(status="requested")
            .exclude(employee_id=employee)
            .count()
        )

    return {"total": sum(by_kind.values()), "by_kind": by_kind}


class MobileHomeAPIView(APIView):
    """Everything the home screen draws, in one request."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        employee = request.user.employee_get
        day = current_attendance_day(
            employee
        )  # every figure below is of the shift window that holds now
        activities = _todays_activities(employee, day)

        attendance_today = Attendance.objects.filter(
            employee_id=employee, attendance_date=day
        ).first()
        worked_seconds = employee.get_forecasted_at_work().get(
            "forecasted_at_work_seconds", 0
        )

        return Response(
            {
                "employee": {
                    "id": employee.id,
                    "name": employee.get_full_name(),
                    "avatar": employee.get_avatar(),
                },
                "capabilities": build_capabilities(request.user),
                "punch": _punch_block(employee, activities, day),
                "geofence": _geofence_block(employee, get_client_ip(request)),
                "face": _face_block(employee),
                "today": {
                    "worked": _format_seconds(worked_seconds),
                    "break": _format_seconds(_break_seconds(activities)),
                    "overtime": _format_seconds(
                        attendance_today.overtime_second if attendance_today else 0
                    ),
                },
                "on_leave_today": _on_leave_today(employee),
                "announcement": _latest_announcement(employee),
                "unread_notifications": _unread_notification_count(request.user),
                "pending_approvals": _pending_approvals(request),
            },
            status=200,
        )


# The longest window one request may ask for: a calendar month with the days of the
# neighbouring weeks that fill its first and last rows.
ROSTER_MAX_DAYS = 62
ROSTER_DEFAULT_DAYS = 28


def _roster_date(raw, name):
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Use the format YYYY-MM-DD."})


def _roster_window(params):
    """
    The date range asked for, from ``start`` and ``end`` (both YYYY-MM-DD).

    Defaults to four weeks from today, and refuses a range longer than ROSTER_MAX_DAYS.
    """
    start = params.get("start")
    end = params.get("end")
    start = _roster_date(start, "start") if start else date.today()
    end = (
        _roster_date(end, "end")
        if end
        else start + timedelta(days=ROSTER_DEFAULT_DAYS - 1)
    )
    if end < start:
        raise ValidationError({"end": "End must not be before start."})
    if (end - start).days + 1 > ROSTER_MAX_DAYS:
        raise ValidationError(
            {"end": f"Ask for at most {ROSTER_MAX_DAYS} days at a time."}
        )
    return start, end


def _roster_day(found):
    return {
        "date": found.day.isoformat(),
        "kind": found.kind,
        "source": found.source,
        "shift": str(found.shift) if found.shift else None,
        "start": found.start.strftime("%H:%M") if found.start else None,
        "end": found.end.strftime("%H:%M") if found.end else None,
        "min_hours": found.min_hours,
        "is_night": found.is_night,
        "holiday_name": found.holiday_name or None,
        "unscheduled": found.unscheduled,
    }


class MobileRosterAPIView(APIView):
    """
    The caller's own published roster, one entry per day, for the calendar screen.

    Resolved the same way as the web My Roster page: published roster rows first, then the
    rotating shift or the default shift, with holidays and company leave marked. Drafts are
    never included.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        employee = request.user.employee_get
        start, end = _roster_window(request.query_params)
        resolved = resolve_days([employee], start, end)
        return Response(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "days": [
                    _roster_day(found) for found in resolved.days(employee, start, end)
                ],
            },
            status=200,
        )
