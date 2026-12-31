"""
clock_in_out.py

This module is used register endpoints to the check-in check-out functionalities
"""

import logging

from django.shortcuts import render
from django.template.loader import render_to_string

from horilla.http.response import HorillaRedirect

logger = logging.getLogger(__name__)
from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from attendance.methods.location import (
    extract_location_from_data,
    gps_denial_message,
    schedule_punch_geocode,
    schedule_reverse_geocode,
)
from attendance.methods.punch_restrictions import punch_place
from attendance.methods.utils import (
    activity_datetime,
    clock_in_day,
    employee_exists,
    format_time,
    overtime_calculation,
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
    PunchLog,
)
from attendance.views.views import attendance_validate
from base.context_processors import (
    enable_late_come_early_out_tracking,
    timerunner_enabled,
)
from base.models import Company, EmployeeShiftDay, Roster
from horilla.decorators import hx_request_required, login_required
from horilla.horilla_middlewares import _thread_locals


def open_activities(employee, on_date=None):
    """
    The employee's attendance activities still waiting for a check out that can belong to a punch made on
    ``on_date`` (today by default): those of that day and of the day before, for a shift that runs overnight.
    An older activity left open is history, not a running session. This is the same window the check in button
    uses to decide between Check In and Check Out, so a click does what the button says.
    """
    on_date = on_date or date.today()
    return AttendanceActivity.objects.filter(
        employee_id=employee,
        clock_out__isnull=True,
        attendance_date__in=(on_date - timedelta(days=1), on_date),
    )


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
    due = late_come_due(attendance, start_time, end_time, shift)
    if due is None:
        return
    if due:
        late_come_create(attendance)
    return True


def late_come_due(attendance, start_time, end_time, shift):
    """
    Whether the check in of this attendance is late for its shift, grace time allowed; None when late tracking
    does not apply (no shift, or the tracking is off).
    """
    if not shift or start_time == end_time:
        return None
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return None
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
        # night shift: a check in before noon is for the new day's shift, a later one for the previous day's
        return now_sec < mid_day_sec or now_sec > start_time
    return start_time < now_sec


def request_place(request, employee):
    """
    Where a punch was made: what the caller already worked out (a device's location, or the mobile app's
    coordinates), else the coordinates a browser sent with a web punch.
    """
    place = getattr(request, "punch_place", None)
    if place is None and hasattr(request, "POST"):
        try:
            place = punch_place(
                employee, request.POST.get("latitude"), request.POST.get("longitude")
            )
        except Exception:
            logger.exception(
                "Could not read the place of a punch for employee_id=%s", employee.pk
            )
    return place


def pairing_enabled():
    """Whether punches are paired into attendance activity (settings.PAIR_PUNCHES); off keeps only Punch Logs."""
    return getattr(settings, "PAIR_PUNCHES", False)


def log_punch(
    employee,
    punch_time,
    punch_code,
    source,
    place=None,
    device=None,
    location_data=None,
):
    """
    Write a PunchLog row and return it; a failure is logged and never stops the punch itself. The GPS fix of a
    company that tracks GPS (``location_data``) is kept on the punch, its address looked up in the background.
    """
    try:
        from attendance.methods.legacy_punches import adopt_legacy_activities

        adopt_legacy_activities(
            [employee]
        )  # a check in from before punches were kept is paired with this one
        if location_data:
            place = {
                **(place or {}),
                "latitude": location_data["latitude"],
                "longitude": location_data["longitude"],
                "address": location_data.get("address"),
            }
        punch = PunchLog.record(employee, punch_time, punch_code, source, place, device)
        if location_data and not location_data.get("address"):
            schedule_punch_geocode(
                punch_id=punch.pk,
                employee_id=employee.pk,
                latitude=location_data["latitude"],
                longitude=location_data["longitude"],
            )
        return punch
    except Exception:
        logger.exception(
            "Could not write the punch log for employee_id=%s", employee.pk
        )


def pair_after(request, employee, punch):
    """
    Pair the punches, and update the attendance, as soon as an employee punches: live, from the punch just made.
    A punch read from a biometric device is not a direct punch and is left to Compute Activity.
    """
    if punch is None or getattr(request, "punch_source", "web") == "biometric":
        return
    from attendance.methods.punch_pairing import pair_live

    pair_live(employee, punch.punch_time)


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
    source="web",
    place=None,
    location_data=None,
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
        check_in_latitude=location_data["latitude"] if location_data else None,
        check_in_longitude=location_data["longitude"] if location_data else None,
        check_in_address=location_data["address"] if location_data else None,
        check_in_location_timestamp=(
            location_data["timestamp"] if location_data else None
        ),
    )
    log_punch(employee, in_datetime, PunchLog.IN, source, place)
    # create attendance if not exist
    attendance = Attendance.objects.filter(
        employee_id=employee, attendance_date=attendance_date
    )
    if not attendance.exists():
        attendance = Attendance()
        attendance.employee_id = employee
        attendance.shift_id = shift
        attendance.work_type_id = attendance.employee_id.employee_work_info.work_type_id
        attendance.attendance_date = attendance_date
        attendance.attendance_day = day
        attendance.attendance_clock_in = now
        attendance.attendance_clock_in_date = date_today
        attendance.minimum_hour = minimum_hour
        if location_data:
            attendance.check_in_latitude = location_data["latitude"]
            attendance.check_in_longitude = location_data["longitude"]
            attendance.check_in_address = location_data["address"]
            attendance.check_in_location_timestamp = location_data["timestamp"]
        attendance.save()
        # check here late come or not

        attendance = Attendance.find(attendance.id)
        late_come(
            attendance=attendance, start_time=start_time, end_time=end_time, shift=shift
        )
    else:
        attendance = attendance[0]
        attendance.attendance_clock_out = None
        attendance.attendance_clock_out_date = None
        attendance.check_out_latitude = None
        attendance.check_out_longitude = None
        attendance.check_out_address = None
        attendance.check_out_location_timestamp = None
        # Only populate check-in location if not already recorded; never overwrite initial check-in location.
        if (
            location_data
            and attendance.check_in_latitude is None
            and attendance.check_in_longitude is None
        ):
            attendance.check_in_latitude = location_data["latitude"]
            attendance.check_in_longitude = location_data["longitude"]
            attendance.check_in_address = location_data["address"]
            attendance.check_in_location_timestamp = location_data["timestamp"]
        attendance.save()
        # delete if the attendance marked the early out
        early_out_instance = attendance.late_come_early_out.filter(type="early_out")
        if early_out_instance.exists():
            early_out_instance[0].delete()

    if location_data and not location_data.get("address"):
        schedule_reverse_geocode(
            activity_id=new_activity.pk,
            attendance_id=attendance.pk,
            kind="check_in",
            latitude=location_data["latitude"],
            longitude=location_data["longitude"],
        )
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


def _punching_company(request):
    """
    The company whose GPS rules apply to this punch: the employee's own. The selected
    company can be "All Companies", which would skip a company's mandatory GPS.
    """
    employee = getattr(request.user, "employee_get", None)
    return employee.get_company() if employee else None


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
            if not denial:
                denial = gps_denial_message(
                    request, _punching_company(request), "Check-In"
                )
            if denial:
                messages.error(request, denial)
                return punch_refused(request, 0)

        location_data = request.__dict__.get("location_data")
        if location_data is None and not request.__dict__.get("datetime"):
            try:
                location_data = extract_location_from_data(
                    request.POST,
                    company=_punching_company(request),
                    resolve_address=False,
                )
            except ValueError as exc:
                messages.error(request, str(exc))
                return punch_refused(request, 0)

        employee, work_info = employee_exists(request)
        datetime_now = timezone.localtime()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        if employee and work_info is not None and not pairing_enabled():
            if not request.__dict__.get("datetime") and PunchLog.repeated(
                employee, PunchLog.IN
            ):
                return render(
                    request, "attendance/components/in_out_component.html", {"run": 1}
                )
            punch = log_punch(
                employee,
                datetime_now,
                PunchLog.IN,
                getattr(request, "punch_source", "web"),
                request_place(request, employee),
                location_data=location_data,
            )
            pair_after(request, employee, punch)
            employee.refresh_from_db()
            return render(
                request, "attendance/components/in_out_component.html", {"run": 1}
            )
        if employee and work_info is not None:
            if (
                not request.__dict__.get("datetime")
                and open_activities(employee).exists()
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
                source=getattr(request, "punch_source", "web"),
                place=request_place(request, employee),
                location_data=location_data,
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


def clock_out_attendance_and_activity(
    employee,
    date_today,
    now,
    out_datetime=None,
    source="web",
    place=None,
    location_data=None,
):
    """
    Clock out the attendance and activity
    args:
        employee    : employee instance
        date_today  : today date
        now         : now
    """

    attendance_activities = AttendanceActivity.objects.filter(
        employee_id=employee,
    ).order_by("attendance_date", "id")
    attendance_activity = None  # Initialize attendance_activity
    open_now = open_activities(employee, date_today).order_by("attendance_date", "id")

    if open_now.exists():
        attendance_activity = open_now.last()
        attendance_activity.clock_out = out_datetime
        attendance_activity.clock_out_date = date_today
        attendance_activity.out_datetime = out_datetime
        attendance_activity.check_out_latitude = (
            location_data["latitude"] if location_data else None
        )
        attendance_activity.check_out_longitude = (
            location_data["longitude"] if location_data else None
        )
        attendance_activity.check_out_address = (
            location_data["address"] if location_data else None
        )
        attendance_activity.check_out_location_timestamp = (
            location_data["timestamp"] if location_data else None
        )
        attendance_activity.save()
        log_punch(employee, out_datetime or timezone.now(), PunchLog.OUT, source, place)

        attendance_activities = attendance_activities.filter(
            attendance_date=attendance_activity.attendance_date
        )
        # Here calculate the total durations between the attendance activities

        duration = 0
        for activity in attendance_activities:
            in_datetime, out_datetime = activity_datetime(activity)
            difference = out_datetime - in_datetime
            days_second = difference.days * 24 * 3600
            seconds = difference.seconds
            total_seconds = days_second + seconds
            duration = duration + total_seconds
        duration = format_time(duration)
        # update clock out of attendance
        attendance = Attendance.objects.filter(employee_id=employee).order_by(
            "-attendance_date", "-id"
        )[0]
        attendance.attendance_clock_out = now + ":00"
        attendance.attendance_clock_out_date = date_today
        attendance.attendance_worked_hour = duration
        # Overtime calculation
        attendance.attendance_overtime = overtime_calculation(attendance)

        # Validate the attendance as per the condition
        attendance.attendance_validated = attendance_validate(attendance)
        attendance.check_out_latitude = (
            location_data["latitude"] if location_data else None
        )
        attendance.check_out_longitude = (
            location_data["longitude"] if location_data else None
        )
        attendance.check_out_address = (
            location_data["address"] if location_data else None
        )
        attendance.check_out_location_timestamp = (
            location_data["timestamp"] if location_data else None
        )
        attendance.save()

        if location_data and not location_data.get("address"):
            schedule_reverse_geocode(
                activity_id=attendance_activity.pk,
                attendance_id=attendance.pk,
                kind="check_out",
                latitude=location_data["latitude"],
                longitude=location_data["longitude"],
            )

        return attendance

    logger.error("No attendance clock in activity found that needs clocking out.")
    return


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
    due = early_out_due(attendance, start_time, end_time, shift)
    if due:
        early_out_create(attendance)


def early_out_due(attendance, start_time, end_time, shift):
    """
    Whether the check out of this attendance is before its shift ends, grace time allowed; None when early out
    tracking does not apply (no shift, or the tracking is off).
    """
    if not shift:
        return None
    if not enable_late_come_early_out_tracking(None).get("tracking"):
        return None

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
        # night shift: a check out after noon is for the shift that began that day, an earlier one for the shift before
        return now_sec >= mid_day_sec or now_sec < end_time
    return end_time > now_sec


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
            if not denial:
                denial = gps_denial_message(
                    request, _punching_company(request), "Check-Out"
                )
            if denial:
                messages.error(request, denial)
                return punch_refused(request, 1)

        location_data = request.__dict__.get("location_data")
        if location_data is None and not request.__dict__.get("datetime"):
            try:
                location_data = extract_location_from_data(
                    request.POST,
                    company=_punching_company(request),
                    resolve_address=False,
                )
            except ValueError as exc:
                messages.error(request, str(exc))
                return punch_refused(request, 1)

        datetime_now = timezone.localtime()
        if request.__dict__.get("datetime"):
            datetime_now = request.datetime
        employee, work_info = employee_exists(request)
        if not pairing_enabled():
            if request.__dict__.get("datetime") or not PunchLog.repeated(
                employee, PunchLog.OUT
            ):
                punch = log_punch(
                    employee,
                    datetime_now,
                    PunchLog.OUT,
                    getattr(request, "punch_source", "web"),
                    request_place(request, employee),
                    location_data=location_data,
                )
                pair_after(request, employee, punch)
            employee.refresh_from_db()
            return render(
                request, "attendance/components/in_out_component.html", {"run": 1}
            )
        date_today = date.today()
        if request.__dict__.get("date"):
            date_today = request.date
        attendance = (
            Attendance.objects.filter(employee_id=employee)
            .order_by("id", "attendance_date")
            .last()
        )
        schedule_date = date_today
        if attendance is not None:
            if not attendance.attendance_day:
                day_name = attendance.attendance_date.strftime("%A").lower()
                attendance.attendance_day = EmployeeShiftDay.objects.get(day=day_name)
                attendance.save(update_fields=["attendance_day"])
            schedule_date = attendance.attendance_date
        now = datetime.now().strftime("%H:%M")
        if request.__dict__.get("time"):
            now = request.time.strftime("%H:%M")
        resolved = Roster.day_info(employee, schedule_date)
        shift = resolved.shift or work_info.shift_id
        minimum_hour, start_time_sec, end_time_sec = resolved_schedule(resolved)
        attendance = clock_out_attendance_and_activity(
            employee=employee,
            date_today=date_today,
            now=now,
            out_datetime=datetime_now,
            source=getattr(request, "punch_source", "web"),
            place=request_place(request, employee),
            location_data=location_data,
        )
        if attendance:
            early_out_instance = attendance.late_come_early_out.filter(type="early_out")
            is_night_shift = attendance.is_night_shift()
            next_date = attendance.attendance_date + timedelta(days=1)
            if not early_out_instance.exists():
                if is_night_shift:
                    now_sec = strtime_seconds(now)
                    mid_sec = strtime_seconds("12:00")

                    if (attendance.attendance_date == date_today) or (
                        # check is next day mid
                        mid_sec >= now_sec
                        and date_today == next_date
                    ):
                        early_out(
                            attendance=attendance,
                            start_time=start_time_sec,
                            end_time=end_time_sec,
                            shift=shift,
                        )
                elif attendance.attendance_date == date_today:
                    early_out(
                        attendance=attendance,
                        start_time=start_time_sec,
                        end_time=end_time_sec,
                        shift=shift,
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
