"""
utils.py

This module is used write custom methods
"""

import calendar
import re
from datetime import date, datetime, time, timedelta

import pandas as pd
from django.apps import apps
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import models
from django.db.models import Q, Sum
from django.utils.translation import gettext_lazy as _

from base.methods import get_pagination
from base.models import WEEK_DAYS, CompanyLeaves, Holidays
from employee.models import Employee

MONTH_MAPPING = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


def current_year():
    """
    The year of today as text, asked for each time a record is made. A fixed value
    would stay at the year the server was started in.
    """
    return datetime.now().strftime("%Y")


def format_time(seconds):
    """
    this method is used to formate seconds to H:M and return it
    args:
        seconds : seconds
    """

    # Floor division on a negative value steps to the next hour down and
    # leaves a positive remainder, so -1:29 was stored as -2:31.
    sign = "-" if seconds < 0 else ""
    seconds = abs(int(seconds))
    hour = seconds // 3600
    minutes = (seconds % 3600) // 60
    return f"{sign}{hour:02d}:{minutes:02d}"


def strtime_seconds(time):
    """
    this method is used reconvert time in H:M formate string back to seconds and return it
    args:
        time : time in H:M format
    """

    negative = isinstance(time, str) and time.startswith("-")
    if negative:
        time = time[1:]
    ftr = [3600, 60, 1]
    total = sum(a * b for a, b in zip(ftr, map(int, time.split(":"))))
    return -total if negative else total


def get_diff_obj(first_instance, other_instance, exclude_fields=None):
    """
    Compare the fields of two instances and identify the changes.

    Args:
        first_instance: The first instance to compare.
        other_instance: The second instance to compare.
        exclude_fields: A list of field names to exclude from comparison (optional).

    Returns:
        A dictionary of changed fields with their old and new values.
    """
    difference = {}

    fields_to_compare = first_instance._meta.fields

    if exclude_fields:
        fields_to_compare = [
            field for field in fields_to_compare if field.name not in exclude_fields
        ]

    for field in fields_to_compare:
        old_value = getattr(first_instance, field.name)
        new_value = getattr(other_instance, field.name)

        if old_value != new_value:
            difference[field.name] = (old_value, new_value)

    return difference


def get_diff_dict(first_dict, other_dict, model=None):
    """
    Compare two dictionaries and identify differing key-value pairs.

    Args:
        first_dict: The first dictionary to compare.
        other_dict: The second dictionary to compare.
        model: The model class (optional, for verbose names and type-specific formatting)

    Returns:
        A dictionary of differing keys with their old and new values.
    """
    difference = {}

    for key, value in first_dict.items():
        other_value = other_dict.get(key)
        if value == other_value:
            continue  # Skip if values are the same

        if not model:
            difference[key] = (value, other_value)
            continue

        # Fetch the model field metadata
        field = model._meta.get_field(key)
        verbose_key = field.verbose_name

        # Handle specific field types
        if isinstance(field, models.DateField):
            value = (
                datetime.strptime(value, "%Y-%m-%d").strftime("%d %b %Y")
                if value and value != "None"
                else value
            )
            other_value = (
                datetime.strptime(other_value, "%Y-%m-%d").strftime("%d %b %Y")
                if other_value and other_value != "None"
                else other_value
            )
        elif isinstance(field, models.TimeField):

            def format_time(val):
                if val and val != "None":
                    val += ":00" if len(val.split(":")) == 2 else ""
                    return datetime.strptime(val, "%H:%M:%S").strftime("%I:%M %p")
                return val

            value = format_time(value)
            other_value = format_time(other_value)
        elif isinstance(field, models.ForeignKey):
            value = (
                field.related_model.objects.get(id=value)
                if value and str(value).isdigit()
                else value
            )
            other_value = (
                field.related_model.objects.get(id=other_value)
                if other_value and str(other_value).isdigit()
                else other_value
            )

        # Add the difference
        difference[verbose_key] = (value, other_value)

    return difference


def get_client_ip(request):
    """
    The caller's IP, the same address django-axes uses for lockouts
    (horilla.client_ip): X-Forwarded-For counts only when the connection comes
    from a trusted reverse proxy (HORILLA_TRUSTED_PROXIES). Trusting the
    header unconditionally lets any client claim to be calling from an
    allowed office network, since it is attacker-supplied.
    """
    from horilla.client_ip import client_ip

    return client_ip(request)


def geofence_denial_web(request, company):
    """
    The web clock-in/out views' counterpart to
    horilla_api...attendance.views.geofence_denial(): that one reads
    request.data, which only exists on a DRF Request, not the plain
    HttpRequest these views get. The mobile/API flow enforces a configured
    geo-fence; the web flow previously didn't check it at all, so an
    employee outside the fence could still punch in from a browser.

    Fails closed, the same reasoning as the API version: a fence that is
    enabled but can't be evaluated (no coordinates submitted, or the browser
    denied location access) should block the punch, not silently allow it.

    Returns an error message to show the employee, or None if the punch may
    proceed.
    """
    from geopy.distance import geodesic

    from geofencing.models import GeoFencing

    if company is None:
        # "All companies" is selected, so the clock-in/out view has no company of its own. The
        # punch still belongs to the employee, whose own company decides which fence applies.
        employee = getattr(request.user, "employee_get", None)
        company = employee.get_company() if employee else None
    if company is None:
        return None
    fence = GeoFencing.for_company(company)
    if fence is None or not fence.start:
        return None

    try:
        latitude = float(request.GET.get("latitude"))
        longitude = float(request.GET.get("longitude"))
    except (TypeError, ValueError):
        return _(
            "Could not verify your location. Please allow location access and try again."
        )

    distance = geodesic((fence.latitude, fence.longitude), (latitude, longitude)).meters
    if distance > fence.radius_in_meters:
        return _("Check-In Restricted: You are outside the permitted work location.")
    return None


# a browser punch carries a plain decimal position and the accuracy the device reported, nothing else
_COORDINATE = re.compile(r"^-?\d{1,3}(?:\.\d{1,15})?$")
_ACCURACY = re.compile(r"^\d{1,6}(?:\.\d{1,6})?$")
_GEO_ERRORS = ("denied", "insecure", "unavailable", "timeout")


def punch_position(request):
    """
    The position a browser punch was sent with, as ``(latitude, longitude, problem)``. Only the POST body is read
    (a link or a query string cannot carry one), and a position that is malformed, impossible, exactly 0,0 or
    reported less accurately than ``HORILLA_PUNCH_MAX_ACCURACY_M`` (1000 by default) is dropped, so it counts as
    no position and the punch is refused if a location rule applies. ``problem`` says why there is none.
    """
    data = request.POST
    latitude, longitude, accuracy = (
        data.get(name) for name in ("latitude", "longitude", "accuracy")
    )
    if not latitude and not longitude:
        reported = data.get("geo_error")
        return None, None, reported if reported in _GEO_ERRORS else None
    try:
        if not (
            _COORDINATE.match(latitude or "") and _COORDINATE.match(longitude or "")
        ):
            raise ValueError
        lat, lon = float(latitude), float(longitude)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            raise ValueError
    except ValueError:
        return None, None, "invalid"
    limit = getattr(settings, "HORILLA_PUNCH_MAX_ACCURACY_M", 1000)
    if not _ACCURACY.match(accuracy or "") or float(accuracy) > limit:
        return None, None, "inaccurate"
    return latitude, longitude, None


def punch_denial_web(request, company, action="Check-In"):
    """
    The message to show an employee whose browser punch is refused, or None when it may go ahead.

    ``company`` is the one selected in the session (None for "all companies"): the IP rule is that company's
    own, while the fence and the treatment follow the employee's company when none is selected. What is
    checked, and how the checks are combined, is decided in ``punch_restrictions``.
    """
    from attendance.methods.punch_restrictions import (
        NEITHER,
        NETWORK,
        OUTSIDE,
        SWITCHED_OFF,
        SWITCHED_OFF_MESSAGE,
        UNVERIFIED,
        WEB,
        evaluate_punch,
    )

    employee = getattr(request.user, "employee_get", None)
    if employee is not None and apps.is_installed("facedetection"):
        from facedetection.services import WEB_BLOCKED_MESSAGE, web_checkin_blocked

        if web_checkin_blocked(employee):
            return f"{_('Check-Out Restricted:') if action == 'Check-Out' else _('Check-In Restricted:')} {WEB_BLOCKED_MESSAGE}"
    fence_company = company
    if fence_company is None and employee is not None:
        fence_company = employee.get_company()
    latitude, longitude, position_problem = punch_position(request)
    decision = evaluate_punch(
        employee,
        fence_company=fence_company,
        ip_company=company,
        latitude=latitude,
        longitude=longitude,
        ip=lambda: get_client_ip(request),
        channel=WEB,
        clock_out=action == "Check-Out",
    )
    if decision.allowed:
        return None
    if decision.reason == SWITCHED_OFF:
        return str(SWITCHED_OFF_MESSAGE)
    check_out = action == "Check-Out"
    prefix = _("Check-Out Restricted:") if check_out else _("Check-In Restricted:")
    failed = decision.failed or (decision.reason,)

    def cause(reason):
        """What went wrong for one check, as exactly as is known."""
        if reason == NETWORK:
            text = str(
                _("Your current network is not authorized (the server sees %(ip)s).")
            ) % {"ip": get_client_ip(request)}
            allowed = _allowed_networks_text(
                employee, company, fence_company, check_out
            )
            return f"{text} {allowed}" if allowed else text
        if reason == OUTSIDE:
            return str(_("You are outside the permitted work location."))
        if reason == UNVERIFIED:
            return str(_location_unverified_text(position_problem))
        return ""

    if decision.reason == NEITHER:
        details = " ".join(
            text for text in (cause(why) for why in failed if why != OUTSIDE) if text
        )
        return (
            f"{prefix} {_('You are not at a permitted work location or on an authorized network.')}"
            + (f" {details}" if details else "")
        )
    causes = " ".join(
        text for text in (cause(why) for why in dict.fromkeys(failed)) if text
    )
    if not causes:
        causes = cause(OUTSIDE)
    note = ""
    if len(set(failed)) > 1:
        note = " " + str(_("Your Treatment Needs Every Active Restriction To Be Met."))
    return f"{prefix} {causes}{note}"


def punch_info(request):
    """
    What the header's info icon has to say about the signed-in person, or ``{}`` when nothing applies to them:
    ``network`` (an active IP restriction applies and their treatment looks at it) with the address the server
    sees and whether it is allowed, and ``location`` (an active place applies and their treatment looks at it).
    """
    from attendance.methods.punch_restrictions import (
        PunchTreatment,
        in_ip_restriction,
        ip_on_networks,
        location_sites,
        network_entries,
        resolve_treatment,
    )
    from base.methods import get_session_company

    employee = getattr(request.user, "employee_get", None)
    if employee is None:
        return {}
    company = get_session_company(request)
    fence_company = company or employee.get_company()
    try:
        mode = resolve_treatment(employee, fence_company).mode
        info = {
            "network": False,
            "location": False,
            "treatment": str(dict(PunchTreatment.MODE_CHOICES).get(mode, "")),
        }
        if in_ip_restriction(employee, company, fence_company):
            ip = get_client_ip(request) or ""
            entries, _restricted = network_entries(employee, company, fence_company)
            info.update(network=True, ip=ip, on_network=ip_on_networks(ip, entries))
        if mode in (
            PunchTreatment.ALL,
            PunchTreatment.ANY,
            PunchTreatment.LOCATION_ONLY,
        ) and location_sites(employee, fence_company):
            info["location"] = True
    except Exception:  # an icon is never worth a broken header
        return {}
    return info


def _allowed_networks_text(employee, ip_company, company, clock_out):
    """The addresses and ranges the employee may punch from, written for the refusal message (or empty)."""
    from attendance.methods.punch_restrictions import network_entries

    try:
        entries, _restricted = network_entries(employee, ip_company, company, clock_out)
    except Exception:  # the message is still worth showing without the list
        return ""
    return (
        str(_("Allowed networks: %(list)s.")) % {"list": ", ".join(entries)}
        if entries
        else ""
    )


def _location_unverified_text(reason):
    """Why the browser gave no location, from what the page reported (``geo_error``)."""
    return {
        "denied": _(
            "Your browser is blocking location access for this site. Click the lock icon beside the address, "
            "allow Location, then try again."
        ),
        "insecure": _(
            "Your browser only shares its location on a secure (HTTPS) page. Open this site over HTTPS, then try again."
        ),
        "unavailable": _(
            "Your device could not find its location. Turn on location services, then try again."
        ),
        "timeout": _("Finding your location took too long. Try again."),
        "invalid": _(
            "The location sent with this punch was not valid. Reload the page and try again."
        ),
        "inaccurate": _(
            "Your device could not pinpoint your location closely enough. Turn on precise location or "
            "move to a better signal, then try again."
        ),
    }.get(reason) or _(
        "Could not verify your location. Please allow location access and try again."
    )


def employee_exists(request):
    """
    This method return the employee instance and work info if not exists return None instead
    """
    employee, employee_work_info = None, None
    try:
        employee = request.user.employee_get
        employee_work_info = employee.employee_work_info
    except Exception:
        # Either attribute is absent for an AnonymousUser or a user with no
        # Employee/EmployeeWorkInformation row; callers expect None rather
        # than an exception. `except Exception` instead of a bare `finally`
        # so KeyboardInterrupt and SystemExit still propagate.
        pass
    return (employee, employee_work_info)


def shift_schedule_today(day, shift):
    """
    This function is used to find shift schedules for the day,
    it will returns min hour,start time seconds  end time seconds
    args:
        shift   : shift instance
        day     : shift day object
    """
    schedule_today = day.day_schedule.filter(shift_id=shift)
    start_time_sec, end_time_sec, minimum_hour = 0, 0, "00:00"
    if schedule_today.exists():
        schedule_today = schedule_today[0]
        minimum_hour = schedule_today.minimum_working_hour
        start_time_sec = strtime_seconds(schedule_today.start_time.strftime("%H:%M"))
        end_time_sec = strtime_seconds(schedule_today.end_time.strftime("%H:%M"))
    return (minimum_hour, start_time_sec, end_time_sec)


def resolved_schedule(resolved):
    """
    This function turns a resolved roster day into its schedule.

    Parameters:
        resolved: a ResolvedDay.

    Returns:
        tuple of (minimum hour as "HH:MM", start time seconds, end time seconds).
        A day without a schedule gives ("00:00", 0, 0).
    """
    if not resolved.is_working:
        return ("00:00", 0, 0)
    start = strtime_seconds(resolved.start.strftime("%H:%M")) if resolved.start else 0
    end = strtime_seconds(resolved.end.strftime("%H:%M")) if resolved.end else 0
    return (resolved.min_hours, start, end)


def minimum_hour_of_day(employee, day, shift):
    """
    The hours ``employee`` has to work on the date ``day`` in ``shift``: "00:00" on a day off,
    the hours of the roster when it plans this shift, otherwise those of the shift's schedule.
    """
    from base.models import EmployeeShiftDay, Roster

    resolved = Roster.day_info(employee, day)
    if not resolved.is_working:
        return "00:00"
    if shift is not None and resolved.shift == shift:
        return resolved_schedule(resolved)[0] or "00:00"
    shift_day = EmployeeShiftDay.objects.get(day=day.strftime("%A").lower())
    return shift_schedule_today(shift_day, shift)[0] or "00:00"


def clock_in_day(employee, work_info, date_today, now):
    """
    This function finds the attendance day a clock-in belongs to.

    Parameters:
        employee: the Employee clocking in.
        work_info: the employee's work information.
        date_today: the date of the punch.
        now: the time of the punch as "HH:MM".

    Returns:
        dict with attendance_date, day (the EmployeeShiftDay), shift, minimum_hour,
        start_time_sec and end_time_sec.
    """
    from attendance.models import Attendance
    from base.models import EmployeeShiftDay, Roster

    punch_time = datetime.strptime(now, "%H:%M").time()
    yesterday = date_today - timedelta(days=1)
    yesterday_open = (
        punch_time < time(12, 0)
        and Attendance.objects.filter(
            employee_id=employee,
            attendance_date=yesterday,
            attendance_clock_out__isnull=True,
        ).exists()
    )
    attendance_date, resolved = Roster.shift_day_for_punch(
        employee, datetime.combine(date_today, punch_time), yesterday_open
    )
    minimum_hour, start_time_sec, end_time_sec = resolved_schedule(resolved)
    return {
        "attendance_date": attendance_date,
        "day": EmployeeShiftDay.objects.get(day=attendance_date.strftime("%A").lower()),
        "shift": resolved.shift or work_info.shift_id,
        "minimum_hour": minimum_hour,
        "start_time_sec": start_time_sec,
        "end_time_sec": end_time_sec,
    }


def real_overtime_seconds(worked, minimum_hour, overtime_second):
    """The stored overtime, held to what was really worked beyond the minimum hours."""
    stored = overtime_second or 0
    if not stored:
        return 0
    minimum = strtime_seconds(minimum_hour) if minimum_hour else 0
    return min(stored, max(0, (worked or 0) - minimum))


def overtime_calculation(attendance):
    """
    This method is used to calculate overtime of the attendance, it will
    return difference between attendance worked hour and minimum hour if
    and only worked hour greater than minimum hour, else return 00:00
    args:
        attendance : attendance instance
    """

    minimum_hour = attendance.minimum_hour
    at_work = attendance.attendance_worked_hour
    at_work_sec = strtime_seconds(at_work)
    minimum_hour_sec = strtime_seconds(minimum_hour)
    if at_work_sec > minimum_hour_sec:
        return format_time((at_work_sec - minimum_hour_sec))
    return "00:00"


def is_reportingmanger(request, instance):
    """
    if the instance have employee id field then you can use this method to know the
    request user employee is the reporting manager of the instance
    args :
        request : request
        instance : an object or instance of any model contain employee_id foreign key field
    """

    manager = request.user.employee_get
    try:
        employee_workinfo_manager = (
            instance.employee_id.employee_work_info.reporting_manager_id
        )
    except Exception:
        # An HttpResponse object here used to be returned as-is, and every
        # caller uses this in a boolean `or` -- any truthy value (which an
        # HttpResponse is) granted access. An employee with no work info
        # record yet let ANY authenticated caller act as their manager.
        return False
    return manager == employee_workinfo_manager


def validate_hh_mm_ss_format(value):
    timeformat = "%H:%M:%S"
    try:
        validtime = datetime.strptime(value, timeformat)
        return validtime.time()  # Return the time object if needed
    except ValueError as e:
        raise ValidationError(_("Invalid format, it should be HH:MM:SS format"))


def validate_time_format(value):
    """
    this method is used to validate the format of duration like fields.
    """
    if value is None:
        raise ValidationError(_("Invalid format, it should be HH:MM format"))
    if value.count(":") == 2:
        # If the format is "H:MM:SS", check if it can be reduced to "HH:MM"
        # Django's DurationField internally converts it to a timedelta object, it becomes "0:00:00"
        value = ":".join(value.split(":")[:2])

    if len(value) > 6:
        raise ValidationError(_("Invalid format, it should be HH:MM format"))
    try:
        hour, minute = value.split(":")
        if len(hour) > 3 or len(minute) > 2:
            raise ValidationError(_("Invalid time"))
        hour = int(hour)
        minute = int(minute)
        if len(str(hour)) > 3 or len(str(minute)) > 2 or minute not in range(60):
            raise ValidationError(_("Invalid time, excepted MM:SS"))
    except ValueError as error:
        raise ValidationError(_("Invalid format")) from error


def attendance_date_validate(date):
    """
    Validates if the provided date is not a future date.

    :param date: The date to validate.
    :raises ValidationError: If the provided date is in the future.
    """
    today = datetime.today().date()
    if not date:
        raise ValidationError(_("Check date format."))
    elif date > today:
        raise ValidationError(_("You cannot choose a future date."))


def activity_datetime(attendance_activity):
    """
    This method is used to convert clock-in and clock-out of activity as datetime object
    args:
        attendance_activity : attendance activity instance
    """

    # in
    in_year = attendance_activity.clock_in_date.year
    in_month = attendance_activity.clock_in_date.month
    in_day = attendance_activity.clock_in_date.day
    in_hour = attendance_activity.clock_in.hour
    in_minute = attendance_activity.clock_in.minute
    # out
    out_year = attendance_activity.clock_out_date.year
    out_month = attendance_activity.clock_out_date.month
    out_day = attendance_activity.clock_out_date.day
    out_hour = attendance_activity.clock_out.hour
    out_minute = attendance_activity.clock_out.minute
    return datetime(in_year, in_month, in_day, in_hour, in_minute), datetime(
        out_year, out_month, out_day, out_hour, out_minute
    )


def get_week_start_end_dates(week):
    """
    This method is use to return the start and end date of the week
    """
    # Parse the ISO week date
    year, week_number = map(int, week.split("-W"))

    # Get the date of the first day of the week
    start_date = date.fromisocalendar(year, week_number, 1)

    # Calculate the end date by adding 6 days to the start date
    end_date = start_date + timedelta(days=6)

    return start_date, end_date


def get_month_start_end_dates(year_month):
    """
    This method is use to return the start and end date of the month
    """
    # split year and month separately
    year, month = map(int, year_month.split("-"))
    # Get the first day of the month
    start_date = datetime(year, month, 1).date()

    # Get the last day of the month
    _, last_day = calendar.monthrange(year, month)
    end_date = datetime(year, month, last_day).date()

    return start_date, end_date


def month_date_range(year, month):
    """Return (first_day, last_day) for a month as real dates.

    Exists so queries can say ``attendance_date__range=(...)`` instead of
    ``attendance_date__month=`` / ``__year=``. Those two wrap the column in a
    database function, which makes a plain B-tree index on the column
    unusable -- so the range form is what lets an index be used at all.

    ``get_month_start_end_dates`` above does the same thing from a "YYYY-MM"
    string; this takes the parts separately, which is what the model methods
    have to hand.
    """
    year = int(year)
    month = int(month)
    _, last_day = calendar.monthrange(year, month)
    return date(year, month, 1), date(year, month, last_day)


def worked_hour_data(labels, records):
    """
    To find all the worked hours
    """
    data = {
        "label": "Worked Hours",
        "backgroundColor": "rgba(75, 192, 192, 0.6)",
    }
    dept_records = []
    for dept in labels:
        total_sum = records.filter(
            employee_id__employee_work_info__department_id__department=dept
        ).aggregate(total_sum=Sum("hour_account_second"))["total_sum"]
        dept_records.append(total_sum / 3600 if total_sum else 0)
    data["data"] = dept_records
    return data


def pending_hour_data(labels, records):
    """
    To find all the pending hours
    """
    data = {
        "label": "Pending Hours",
        "backgroundColor": "rgba(255, 99, 132, 0.6)",
    }
    dept_records = []
    for dept in labels:
        total_sum = records.filter(
            employee_id__employee_work_info__department_id__department=dept
        ).aggregate(total_sum=Sum("hour_pending_second"))["total_sum"]
        dept_records.append(total_sum / 3600 if total_sum else 0)
    data["data"] = dept_records
    return data


def attendance_day_checking(attendance_date, minimum_hour, employee=None):
    """
    This function zeroes the minimum hour on a day that is not a working day.

    Parameters:
        attendance_date: the date as "YYYY-MM-DD".
        minimum_hour: the minimum hour as "HH:MM".
        employee: the Employee whose roster decides. Without one, only holidays that
            apply to everyone and company leave count.

    Returns:
        "00:00" on a non-working day, otherwise the minimum hour given.
    """
    from base.methods import is_company_leave
    from base.models import Roster

    day = datetime.strptime(attendance_date, "%Y-%m-%d").date()
    if employee is not None:
        return minimum_hour if Roster.day_info(employee, day).is_working else "00:00"
    holiday = (
        Holidays.objects.filter(is_specific=False)
        .filter(
            Q(start_date__lte=day, end_date__gte=day)
            | Q(recurring=True, start_date__month=day.month, start_date__day=day.day)
        )
        .exists()
    )
    return "00:00" if holiday or is_company_leave(day) else minimum_hour


def paginator_qry(qryset, page_number):
    """
    This method is used to paginate queryset
    """
    paginator = Paginator(qryset, get_pagination())
    qryset = paginator.get_page(page_number)
    return qryset


def monthly_leave_days(month, year):
    leave_dates = []
    holidays = Holidays.objects.filter(start_date__month=month, start_date__year=year)
    leave_dates += list(holidays.values_list("start_date", flat=True))

    company_leaves = CompanyLeaves.objects.all()
    for company_leave in company_leaves:
        year = year
        month = month
        based_on_week = company_leave.based_on_week
        based_on_week_day = company_leave.based_on_week_day
        if based_on_week != None:
            month_calendar = calendar.Calendar(firstweekday=6).monthdayscalendar(
                year, month
            )
            if int(based_on_week) >= len(month_calendar):
                continue
            weeks = month_calendar[int(based_on_week)]
            weekdays_in_weeks = [day for day in weeks if day != 0]
            for day in weekdays_in_weeks:
                date_name = datetime.strptime(
                    f"{year}-{month:02}-{day:02}", "%Y-%m-%d"
                ).date()
                if (
                    date_name.weekday() == int(based_on_week_day)
                    and date_name not in leave_dates
                ):
                    leave_dates.append(date_name)
        else:
            for day in range(1, calendar.monthrange(year, month)[1] + 1):
                date_name = datetime(year, month, day).date()
                if (
                    date_name.weekday() == int(based_on_week_day)
                    and date_name not in leave_dates
                ):
                    leave_dates.append(date_name)
    return leave_dates


def validate_time_in_minutes(value):
    """
    this method is used to validate the format of duration like fields.
    """
    if len(value) > 5:
        raise ValidationError(_("Invalid format, it should be MM:SS format"))
    try:
        minutes, sec = value.split(":")
        if len(minutes) > 2 or len(sec) > 2:
            raise ValidationError(_("Invalid time, excepted MM:SS"))
        minutes = int(minutes)
        sec = int(sec)
        if minutes not in range(60) or sec not in range(60):
            raise ValidationError(_("Invalid time, excepted MM:SS"))
    except ValueError as e:
        raise ValidationError(_("Invalid format,  excepted MM:SS")) from e


class Session(dict):
    """
    Fake session object that mimics Django's session for biometric requests.
    Provides session_key attribute and dict-like access for context processors.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Generate a unique session key for this fake session
        import uuid

        self.session_key = str(uuid.uuid4())


class Request:
    """
    Represents a request for clock-in or clock-out.

    Attributes:
    - user: The user associated with the request.
    - date: The date of the request.
    - time: The time of the request.
    - path: The path associated with the request (default: "/").
    - session: The session data associated with the request (default: Session with title=None).
    - punch_source: what made the punch, a PunchLog source (default "biometric").
    - punch_place: where it was made (see ``punch_restrictions.punch_place``). A biometric ``device`` gives its
      location, or its name when it has none.
    """

    def __init__(
        self,
        user,
        date,
        time,
        datetime,
        source="biometric",
        device=None,
        place=None,
        record_id="",
    ) -> None:
        self.user = user
        self.record_id = str(record_id or "")
        self.punch_source = source
        if place is None and device is not None:
            place = {
                "location": getattr(device, "location", "")
                or getattr(device, "name", "")
                or ""
            }
        self.punch_place = place
        self.device = device
        self.path = "/"
        self.session = Session({"title": None})
        self.date = date
        self.time = time
        self.datetime = datetime
        self.META = META()
        # Empty dict stands in for Django's QueryDict here -- only .get() is
        # ever called on request.GET (e.g. horilla_crumbs' breadcrumbs context
        # processor), and dict.get() already returns None for a missing key
        # exactly like QueryDict.get() does.
        self.GET = {}

    def build_absolute_uri(self, location=None):
        """
        Build an absolute URI from the location and the variables available in
        this request. Mimics Django's HttpRequest.build_absolute_uri() for
        context processors that need it (e.g. breadcrumbs).
        """
        if location is None:
            location = "/"
        # For fake requests from biometric devices, return a simple default URL
        # The actual URL doesn't matter since this is just for template rendering
        return f"http://localhost{location}"

    def is_secure(self):
        """
        Returns True if the request was made over HTTPS, False otherwise.
        For fake requests from biometric devices, always returns False.
        """
        return False

    def get_host(self):
        """
        Returns the host from the request. Mimics Django's HttpRequest.get_host()
        for context processors that need it.
        """
        return "localhost"


class META:
    """
    Provides access to HTTP metadata keys.
    Dict-like interface so Django context processors (e.g. debug) work when
    this fake request is used (e.g. from ZK biometric punch processing).
    """

    @classmethod
    def keys(cls):
        """
        Retrieve the list of available HTTP metadata keys.

        Returns:
            list: A list of HTTP metadata keys.
        """
        return ["HTTP_HX_REQUEST"]

    def get(self, key, default=None):
        """
        Return the value for key if key is in the metadata, else default.
        Required for Django context processors that call request.META.get().
        """
        return default

    def __contains__(self, key):
        """
        Support ``key in request.META`` (e.g. horilla_crumbs' breadcrumbs
        context processor checks "HTTP_HX_REQUEST" in request.META directly,
        not just via .keys()).
        """
        return key in self.keys()


def parse_time(time_str):
    if isinstance(time_str, time):  # Check if it's already a time object
        return time_str

    if isinstance(time_str, str):
        for format_str in settings.HORILLA_TIME_FORMATS.values():
            try:
                return datetime.strptime(time_str, format_str).time()
            except ValueError:
                continue
    return None


def parse_date(date_str, error_key, activity):
    try:
        return pd.to_datetime(date_str).date()
    except (pd.errors.ParserError, ValueError):
        activity[error_key] = f"Invalid date format for {error_key.split()[-1]}"
        return None


def parse_datetime(date_str, time_str):
    return (
        datetime.strptime(f"{date_str} {time_str[:5]}", "%Y-%m-%d %H:%M")
        if date_str and time_str
        else None
    )


def get_date(date):
    if isinstance(date, datetime):
        return date
    elif isinstance(date, str):
        for format_name, format_str in settings.HORILLA_DATE_FORMATS.items():
            try:
                return datetime.strptime(date, format_str)
            except ValueError:
                continue
    return None


def sort_activity_dicts(activity_dicts):

    for activity in activity_dicts:
        activity["Attendance Date"] = get_date(activity["Attendance Date"])

    # Filter out any entries where the date could not be parsed
    activity_dicts = [
        activity
        for activity in activity_dicts
        if activity["Attendance Date"] is not None
    ]
    sorted_activity_dicts = sorted(activity_dicts, key=lambda x: x["Attendance Date"])
    return sorted_activity_dicts


def get_employee_attendance_summary(employees, from_date, to_date):
    """
    Return per-employee attendance summary for a date range.

    Intended for use by other apps (e.g. payroll) without importing views.

    Args:
        employees  : Employee queryset, list of Employee instances, or list of PKs
        from_date  : datetime.date — range start (inclusive)
        to_date    : datetime.date — range end   (inclusive)

    Returns:
        dict keyed by employee PK::

            {
                emp_pk: {
                    "employee"             : Employee,
                    "present"              : float,   # 1.0 full day, 0.5 half day
                    "paid_leave"           : int,
                    "unpaid_leave"         : int,
                    "absent"               : float,
                    "week_off"             : int,
                    "holiday"              : int,
                    "total_working"        : int,     # working days in range
                    "conflict_days"        : int,
                    "resolved_conflicts"   : int,
                    "unresolved_conflicts" : int,
                }
            }

    Example::

        from attendance.methods.utils import get_employee_attendance_summary
        import datetime

        summary = get_employee_attendance_summary(
            employees=Employee.objects.filter(department_id=dept),
            from_date=datetime.date(2026, 6, 1),
            to_date=datetime.date(2026, 6, 30),
        )
        emp_data = summary[emp.pk]
        print(emp_data["present"], emp_data["absent"])
    """
    # Local import keeps this callable from any app; avoids circular imports
    # between attendance.methods and attendance.views.
    from attendance.views.summary import build_monthly_summary

    # Coerce str/datetime to date — handles "2026-06-01" and "2026-6-1"
    def _to_date(val):
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, date):
            return val
        y, m, d = str(val).split("-")
        return date(int(y), int(m), int(d))

    from_date = _to_date(from_date)
    to_date = _to_date(to_date)

    # Normalise employees to a queryset
    if not hasattr(employees, "model"):
        pks = [e.pk if hasattr(e, "pk") else int(e) for e in employees]
        employees = Employee.objects.filter(pk__in=pks)

    rows, _total_working, _totals = build_monthly_summary(from_date, to_date, employees)
    result = {}
    for row in rows:
        row["paid_days"] = (
            row["present"] + row["paid_leave"] + row["holiday"] + row["week_off"]
        )
        row["unpaid_days"] = row["absent"] + row["unpaid_leave"]
        result[row["employee"].pk] = row
    return result
