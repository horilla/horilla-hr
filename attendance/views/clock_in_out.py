"""
clock_in_out.py

This module is used register endpoints to the check-in check-out functionalities
"""

import logging

from django.shortcuts import render
from django.template.loader import render_to_string

from horilla.http.response import HorillaRedirect

logger = logging.getLogger(__name__)
from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from attendance.methods.utils import (
    activity_datetime,
    clock_in_day,
    employee_exists,
    format_time,
    punch_denial_web,
    resolved_schedule,
    strtime_seconds,
)
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceGeneralSetting,
    AttendanceLateComeEarlyOut,
    GraceTime,
)
from attendance.views.views import attendance_validate
from base.context_processors import (
    enable_late_come_early_out_tracking,
    timerunner_enabled,
)
from base.models import Company, Roster
from employee.models import Employee
from horilla.decorators import hx_request_required, login_required
from horilla.horilla_middlewares import _thread_locals


def late_come_create(attendance):
    """
    used to create late come report
    args:
        attendance : attendance object
    """

    if AttendanceLateComeEarlyOut.objects.filter(
        type="late_come", attendance_id=attendance
    ).exists():
        late_come_obj = AttendanceLateComeEarlyOut.objects.filter(
            type="late_come", attendance_id=attendance
        ).first()
    else:
        late_come_obj = AttendanceLateComeEarlyOut()

    late_come_obj.type = "late_come"
    late_come_obj.attendance_id = attendance
    late_come_obj.employee_id = attendance.employee_id
    late_come_obj.save()
    return late_come_obj


def late_come(attendance, start_time, end_time, shift):
    """
    this method is used to mark the late check-in  attendance after the shift starts
    args:
        attendance : attendance obj
        start_time : attendance day shift start time
        end_time : attendance day shift end time

    """
    if not shift or start_time == end_time:
        return
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return
    request = getattr(_thread_locals, "request", None)
    now_sec = strtime_seconds(attendance.attendance_clock_in.strftime("%H:%M"))
    mid_day_sec = strtime_seconds("12:00")

    # Checking gracetime allowance before creating late come
    if shift and shift.grace_time_id:
        # checking grace time in shift, it has the higher priority
        if (
            shift.grace_time_id.is_active == True
            and shift.grace_time_id.allowed_clock_in == True
        ):
            # Setting allowance for the check in time
            now_sec -= shift.grace_time_id.allowed_time_in_secs
    # checking default grace time
    elif GraceTime.objects.filter(is_default=True, is_active=True).exists():
        grace_time = GraceTime.objects.filter(
            is_default=True,
            is_active=True,
        ).first()
        # Setting allowance for the check in time if grace allocate for clock in event
        if grace_time.allowed_clock_in:
            now_sec -= grace_time.allowed_time_in_secs
    else:
        pass
    if start_time > end_time and start_time != end_time:
        # night shift
        if now_sec < mid_day_sec:
            # Here  attendance or attendance activity for new day night shift
            late_come_create(attendance)
        elif now_sec > start_time:
            # Here  attendance or attendance activity for previous day night shift
            late_come_create(attendance)
    elif start_time < now_sec:
        late_come_create(attendance)
    return True


def _create_attendance(activity, clock_in, shift, minimum_hour, start_time, end_time):
    attendance = Attendance.objects.create(
        employee_id=activity.employee_id,
        shift_id=shift,
        work_type_id=activity.employee_id.employee_work_info.work_type_id,
        attendance_date=activity.attendance_date,
        attendance_day=activity.shift_day,
        attendance_clock_in=clock_in,
        attendance_clock_in_date=activity.clock_in_date,
        minimum_hour=minimum_hour,
    )
    late_come(attendance, start_time, end_time, shift)
    return attendance


@transaction.atomic
def clock_in_attendance_and_activity(
    employee,
    date_today,
    attendance_date,
    day,
    now,
    shift,
    minimum_hour,
    start_time,
    end_time,
    in_datetime,
):
    """
    This method is used to create attendance activity or attendance when an employee clocks-in
    args:
        employee        : employee instance
        date_today      : date
        attendance_date : the date that attendance for
        day             : shift day
        now             : current time
        shift           : shift object
        minimum_hour    : minimum hour in shift schedule
        start_time      : start time in shift schedule
        end_time        : end time in shift schedule
    """

    Employee._base_manager.select_for_update().only("id").get(pk=employee.pk)

    # attendance activity create
    activity = AttendanceActivity.objects.filter(
        employee_id=employee,
        attendance_date=attendance_date,
        clock_in_date=date_today,
        shift_day=day,
        clock_out=None,
    ).first()

    if activity and not activity.clock_out:
        activity.clock_out = in_datetime
        activity.clock_out_date = date_today
        activity.save()

    new_activity = AttendanceActivity.objects.create(
        employee_id=employee,
        attendance_date=attendance_date,
        clock_in_date=date_today,
        shift_day=day,
        clock_in=in_datetime,
        in_datetime=in_datetime,
    )
    # create attendance if not exist
    attendance = Attendance.objects.filter(
        employee_id=employee, attendance_date=attendance_date
    ).first()
    if attendance is None:
        return _create_attendance(
            new_activity,
            datetime.strptime(now, "%H:%M").time(),
            shift,
            minimum_hour,
            start_time,
            end_time,
        )

    attendance.attendance_clock_out = None
    attendance.attendance_clock_out_date = None
    attendance.save()
    attendance.late_come_early_out.filter(type="early_out").delete()
    return attendance


@login_required
def punch_status(request):
    """
    Where the signed-in person stands against their active places, for the header's info icon: the page asks
    for it with the position the browser gave (``latitude`` and ``longitude``), when the icon is opened.
    """
    from attendance.methods.punch_restrictions import locate
    from base.methods import get_session_company

    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return JsonResponse(
            {"has_position": False, "inside": None, "site": "", "distance_m": None}
        )
    company = get_session_company(request) or employee.get_company()
    return JsonResponse(
        locate(
            employee, company, request.GET.get("latitude"), request.GET.get("longitude")
        )
    )


@login_required
def my_ip(request):
    """The address the server sees the signed-in person on, for the info popover's "Show My IP" button."""
    from attendance.methods.utils import get_client_ip

    return JsonResponse({"ip": get_client_ip(request) or ""})


def punch_refused(request, run):
    """
    Answer a check in or out that was refused (the message is already in ``messages``) without reloading the page:
    the button is drawn as it is and the message appears as a toast. ``run`` is 1 while the employee is checked in.
    A request made for a biometric device has no page to update and is redirected as before.
    """
    if request.__dict__.get("datetime"):
        return HorillaRedirect(request)
    body = render_to_string(
        "attendance/components/in_out_component.html", {"run": run}, request=request
    )
    return HttpResponse(body + '<script>$("#reloadMessagesButton").click();</script>')


@login_required
@hx_request_required
def clock_in(request):
    """
    This method is used to mark the attendance once per a day and multiple attendance activities.
    """
    # check wether check in/check out feature is enabled
    selected_company = request.session.get("selected_company")
    if selected_company == "all":
        company = None
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=None
        ).first()
    else:
        company = Company.objects.filter(id=selected_company).first()
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=company
        ).first()
    # request.__dict__.get("datetime")' used to check if the request is from a biometric device
    if (
        attendance_general_settings
        and attendance_general_settings.enable_check_in
        or request.__dict__.get("datetime")
    ):
        if not request.__dict__.get("datetime"):
            if request.method != "POST":
                return HttpResponseNotAllowed(
                    ["POST"]
                )  # a punch is never made by a link or a prefetch
            # the network list and the location fence, treated as the company says
            # (attendance.methods.punch_restrictions)
            denial = punch_denial_web(request, company, "Check-In")
            if denial:
                messages.error(request, denial)
                return punch_refused(request, 0)

        employee, work_info = employee_exists(request)
        datetime_now = timezone.localtime()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        if employee and work_info is not None:
            if (
                not request.__dict__.get("datetime")
                and AttendanceActivity.objects.filter(
                    employee_id=employee, clock_out__isnull=True
                ).exists()
            ):
                # a second click while the first was still being checked: the punch is already open, so
                # nothing more is recorded and the button is drawn as it now is
                employee.refresh_from_db()
                return render(
                    request, "attendance/components/in_out_component.html", {"run": 1}
                )
            date_today = date.today()
            if request.__dict__.get("date"):
                date_today = request.date
            now = datetime.now().strftime("%H:%M")
            if request.__dict__.get("time"):
                now = request.time.strftime("%H:%M")
            punch_day = clock_in_day(employee, work_info, date_today, now)
            attendance = clock_in_attendance_and_activity(
                employee=employee,
                date_today=date_today,
                attendance_date=punch_day["attendance_date"],
                day=punch_day["day"],
                now=now,
                shift=punch_day["shift"],
                minimum_hour=punch_day["minimum_hour"],
                start_time=punch_day["start_time_sec"],
                end_time=punch_day["end_time_sec"],
                in_datetime=datetime_now,
            )
            # Refresh employee from DB so template re-evaluates is_clocked_in correctly
            employee.refresh_from_db()
            return render(
                request, "attendance/components/in_out_component.html", {"run": 1}
            )
        messages.error(
            request,
            _(
                "Check-In Unavailable: Your employee profile or work information is incomplete."
            ),
        )
        return punch_refused(request, 0)
    else:
        messages.error(
            request,
            _(
                "The attendance check-in/check-out feature has not been enabled for your company."
            ),
        )
        return punch_refused(request, 0)


def _consolidate_attendance(attendance, *, update_clock_in=False):
    activities = AttendanceActivity.objects.filter(
        employee_id=attendance.employee_id,
        attendance_date=attendance.attendance_date,
        clock_in_date__isnull=False,
    ).order_by("clock_in_date", "clock_in", "pk")
    first_activity = None
    last_out = None
    duration = 0
    for activity in activities:
        if first_activity is None:
            first_activity = activity
        if activity.clock_out is None or activity.clock_out_date is None:
            continue
        start, end = activity_datetime(activity)
        if end < start:
            continue
        duration += (end - start).total_seconds()
        if last_out is None or end > last_out:
            last_out = end

    if update_clock_in and first_activity:
        first_in = (first_activity.clock_in_date, first_activity.clock_in)
        if first_in != (
            attendance.attendance_clock_in_date,
            attendance.attendance_clock_in,
        ):
            (
                attendance.attendance_clock_in_date,
                attendance.attendance_clock_in,
            ) = first_in
            late_arrivals = attendance.late_come_early_out.filter(type="late_come")
            late_arrivals.filter(penaltyaccounts__isnull=True).delete()
            if not late_arrivals.exists():
                resolved = Roster.day_info(
                    attendance.employee_id, attendance.attendance_date
                )
                _, start_time, end_time = resolved_schedule(resolved)
                late_come(
                    attendance,
                    start_time,
                    end_time,
                    resolved.shift or attendance.shift_id,
                )

    if last_out is not None:
        checkout = (last_out.date(), last_out.time())
        if checkout != (
            attendance.attendance_clock_out_date,
            attendance.attendance_clock_out,
        ):
            attendance.late_come_early_out.filter(
                type="early_out", penaltyaccounts__isnull=True
            ).delete()
            (
                attendance.attendance_clock_out_date,
                attendance.attendance_clock_out,
            ) = checkout
        attendance.attendance_worked_hour = format_time(duration)
        attendance.attendance_validated = attendance_validate(attendance)
    attendance.save()
    if last_out is not None:
        _track_early_out(attendance, last_out)


def _close_activity(activity, clock_out_date, clock_out_time, out_datetime):
    activity.clock_out = clock_out_time
    activity.clock_out_date = clock_out_date
    activity.out_datetime = out_datetime
    activity.save()


@transaction.atomic
def import_attendance_activity(employee, check_in, check_out):
    """Import a spreadsheet row without matching its checkout to another row."""
    # Serialize imports for this employee, including retries of the same sheet.
    Employee._base_manager.select_for_update().only("id").get(pk=employee.pk)
    employee_activities = AttendanceActivity.objects.filter(employee_id=employee)
    matching = employee_activities.filter(
        clock_in_date=check_in.date(), clock_in=check_in.time()
    )
    if check_out is None:
        activity = matching.first()
    else:
        activity = matching.filter(
            clock_out_date=check_out.date(), clock_out=check_out.time()
        ).first()
        if activity is None:
            activity = matching.filter(clock_out__isnull=True).first()
            if activity is None and matching.exists():
                raise ValidationError("This check-in already has a different checkout.")

    new_activity = activity is None
    work_info = employee.employee_work_info
    if new_activity:
        punch_day = clock_in_day(
            employee, work_info, check_in.date(), check_in.strftime("%H:%M")
        )
        activity = employee_activities.create(
            employee_id=employee,
            attendance_date=punch_day["attendance_date"],
            shift_day=punch_day["day"],
            clock_in_date=check_in.date(),
            clock_in=check_in.time(),
            in_datetime=timezone.make_aware(check_in),
        )

    attendance = Attendance.objects.filter(
        employee_id=employee, attendance_date=activity.attendance_date
    ).first()
    if attendance is None:
        resolved = Roster.day_info(employee, activity.attendance_date)
        minimum_hour, start_time, end_time = resolved_schedule(resolved)
        attendance = _create_attendance(
            activity,
            activity.clock_in,
            resolved.shift or work_info.shift_id,
            minimum_hour,
            start_time,
            end_time,
        )
    elif not new_activity and (check_out is None or activity.clock_out is not None):
        return

    if check_out is not None and activity.clock_out is None:
        _close_activity(
            activity, check_out.date(), check_out.time(), timezone.make_aware(check_out)
        )
    _consolidate_attendance(attendance, update_clock_in=True)


@transaction.atomic
def clock_out_attendance_and_activity(employee, date_today, now, out_datetime=None):
    """Close the latest eligible activity and update its own attendance."""
    Employee._base_manager.select_for_update().only("id").get(pk=employee.pk)
    punch_time = (
        out_datetime.time()
        if out_datetime is not None
        else datetime.strptime(now, "%H:%M").time()
    )
    activity = (
        AttendanceActivity.objects.filter(
            employee_id=employee,
            clock_out__isnull=True,
            attendance_date__isnull=False,
        )
        .filter(
            Q(clock_in_date__lt=date_today)
            | Q(clock_in_date=date_today, clock_in__lte=punch_time)
        )
        .order_by("clock_in_date", "clock_in", "pk")
        .last()
    )
    if activity is None:
        logger.error("No attendance clock in activity found that needs clocking out.")
        return

    attendance = Attendance.objects.filter(
        employee_id=employee, attendance_date=activity.attendance_date
    ).first()
    if attendance is None:
        logger.error("No attendance found for the open activity.")
        return

    _close_activity(activity, date_today, punch_time, out_datetime)
    _consolidate_attendance(attendance)
    return attendance


def early_out_create(attendance):
    """
    Used to create early out report
    args:
        attendance : attendance obj
    """
    if AttendanceLateComeEarlyOut.objects.filter(
        type="early_out", attendance_id=attendance
    ).exists():
        late_come_obj = AttendanceLateComeEarlyOut.objects.filter(
            type="early_out", attendance_id=attendance
        ).first()
    else:
        late_come_obj = AttendanceLateComeEarlyOut()
    late_come_obj.type = "early_out"
    late_come_obj.attendance_id = attendance
    late_come_obj.employee_id = attendance.employee_id
    late_come_obj.save()
    return late_come_obj


def early_out(attendance, start_time, end_time, shift):
    """
    This method is used to mark the early check-out attendance before the shift ends
    args:
        attendance : attendance obj
        start_time : attendance day shift start time
        start_end : attendance day shift end time
    """
    if not shift:
        return
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return

    clock_out_time = attendance.attendance_clock_out
    if isinstance(clock_out_time, str):
        clock_out_time = datetime.strptime(clock_out_time, "%H:%M:%S")

    now_sec = strtime_seconds(clock_out_time.strftime("%H:%M"))
    mid_day_sec = strtime_seconds("12:00")
    # Checking gracetime allowance before creating early out
    if shift and shift.grace_time_id:
        if (
            shift.grace_time_id.is_active == True
            and shift.grace_time_id.allowed_clock_out == True
        ):
            now_sec += shift.grace_time_id.allowed_time_in_secs
    elif GraceTime.objects.filter(is_default=True, is_active=True).exists():
        grace_time = GraceTime.objects.filter(
            is_default=True,
            is_active=True,
        ).first()
        # Setting allowance for the check out time if grace allocate for clock out event
        if grace_time.allowed_clock_out:
            now_sec += grace_time.allowed_time_in_secs
    else:
        pass
    if start_time > end_time:
        # Early out condition for night shift
        if now_sec < mid_day_sec:
            if now_sec < end_time:
                # Early out condition for general shift
                early_out_create(attendance)
        else:
            early_out_create(attendance)
        return
    if end_time > now_sec:
        early_out_create(attendance)
    return


def _track_early_out(attendance, checkout):
    if attendance.late_come_early_out.filter(type="early_out").exists():
        return
    resolved = Roster.day_info(attendance.employee_id, attendance.attendance_date)
    if checkout.date() == attendance.attendance_date or (
        resolved.is_night
        and checkout.date() == attendance.attendance_date + timedelta(days=1)
        and checkout.time() <= time(12)
    ):
        _, start_time, end_time = resolved_schedule(resolved)
        early_out(attendance, start_time, end_time, resolved.shift or attendance.shift_id)


@login_required
@hx_request_required
def clock_out(request):
    """
    This method is used to set the out date and time for attendance and attendance activity
    """
    # check wether check in/check out feature is enabled
    selected_company = request.session.get("selected_company")
    if selected_company == "all":
        company = None
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=None
        ).first()
    else:
        company = Company.objects.filter(id=selected_company).first()
        attendance_general_settings = AttendanceGeneralSetting.objects.filter(
            company_id=company
        ).first()
    if (
        attendance_general_settings
        and attendance_general_settings.enable_check_in
        or request.__dict__.get("datetime")
    ):
        if not request.__dict__.get("datetime"):
            if request.method != "POST":
                return HttpResponseNotAllowed(
                    ["POST"]
                )  # a punch is never made by a link or a prefetch
            # the network list and the location fence, treated as the company says
            # (attendance.methods.punch_restrictions)
            denial = punch_denial_web(request, company, "Check-Out")
            if denial:
                messages.error(request, denial)
                return punch_refused(request, 1)

        datetime_now = timezone.localtime()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        employee, _ = employee_exists(request)
        date_today = date.today()
        if request.__dict__.get("date"):
            date_today = request.date
        now = datetime.now().strftime("%H:%M")
        if request.__dict__.get("time"):
            now = request.time.strftime("%H:%M")
        clock_out_attendance_and_activity(
            employee=employee, date_today=date_today, now=now, out_datetime=datetime_now
        )

        # Refresh employee from DB so template re-evaluates is_clocked_in correctly
        employee.refresh_from_db()
        return render(
            request, "attendance/components/in_out_component.html", {"run": 1}
        )

    else:
        messages.error(
            request,
            _(
                "The attendance check-in/check-out feature has not been enabled for your company."
            ),
        )
        return punch_refused(request, 1)
