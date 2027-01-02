"""
views.py

This module contains the view functions for handling HTTP requests and rendering
responses in your application.

Each view function corresponds to a specific URL route and performs the necessary
actions to handle the request, process data, and generate a response.

This module is part of the recruitment project and is intended to
provide the main entry points for interacting with the application's functionality.
"""

import logging

from base.import_template_data import import_template_frame, write_import_xlsx
from horilla.company_scope import (
    holds_everywhere,
    holds_permission_on,
    may_write_record,
    rows_or_own,
    rows_with_permission,
)
from horilla.date_range import chart_period, clamp_date_range
from horilla.error_sheets import keep_error_sheet
from horilla.error_text import error_text
from horilla.export_safety import safe_frame
from horilla.http.response import HorillaRedirect, with_bulk_result
from horilla.methods import handle_no_permission
from horilla.own_request import without_own
from horilla.posted_ids import posted_ids
from horilla.upload_limits import UploadRefused, read_sheet

logger = logging.getLogger(__name__)

import calendar
import contextlib
import io
import json
import os
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pandas as pd
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.core.validators import validate_ipv46_address
from django.db import connection, transaction
from django.db.models import ProtectedError, Q
from django.forms import ValidationError
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone as django_timezone
from django.utils.timezone import now
from django.utils.translation import gettext as __
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods
from PIL import Image
from xlsxwriter.utility import xl_range

from attendance.filters import (
    AttendanceActivityFilter,
    AttendanceActivityReGroup,
    AttendanceFilters,
    AttendanceOverTimeFilter,
    AttendanceOvertimeReGroup,
    AttendanceReGroup,
    LateComeEarlyOutFilter,
    LateComeEarlyOutReGroup,
)
from attendance.forms import (
    AttendanceActivityExportForm,
    AttendanceExportForm,
    AttendanceForm,
    AttendanceOverTimeExportForm,
    AttendanceOverTimeForm,
    AttendanceRequestCommentForm,
    AttendanceUpdateForm,
    AttendanceValidationConditionForm,
    GraceTimeAssignForm,
    GraceTimeForm,
    LateComeEarlyOutExportForm,
    NewRequestForm,
)
from attendance.methods import decisions
from attendance.methods.utils import (
    Request,
    attendance_day_checking,
    format_time,
    is_reportingmanger,
    monthly_leave_days,
    paginator_qry,
    parse_date,
    parse_datetime,
    parse_time,
    sort_activity_dicts,
    strtime_seconds,
)
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceConflictResolution,
    AttendanceGeneralSetting,
    AttendanceLateComeEarlyOut,
    AttendanceOverTime,
    AttendanceRequestComment,
    AttendanceRequestFile,
    AttendanceValidationCondition,
    BatchAttendance,
    GraceTime,
    PunchChange,
    PunchLog,
    WorkRecords,
)
from attendance.views.handle_attendance_errors import handle_attendance_errors
from attendance.views.process_attendance_data import process_attendance_data
from attendance.views.punch_fix import can_review
from base.forms import AttendanceAllowedIPForm, TrackLateComeEarlyOutForm
from base.methods import (
    choosesubordinates,
    closest_numbers,
    eval_validate,
    export_data,
    filtersubordinates,
    filtersubordinatesemployeemodel,
    get_key_instances,
    get_pagination,
    get_session_company,
    get_subordinate_employee_ids,
    has_export_access,
    parse_id_list,
)
from base.models import (
    AttendanceAllowedIP,
    EmployeeShiftSchedule,
    Holidays,
    TrackLateComeEarlyOut,
    WorkType,
)
from employee.filters import EmployeeFilter
from employee.models import Employee, EmployeeWorkInformation
from horilla.decorators import (
    can_act_on_employee,
    company_setting,
    hx_request_required,
    install_required,
    login_required,
    manager_can_enter,
    permission_required,
    scoped_ids,
    scoped_manager_can_enter,
)
from horilla.write_rules import own_write_rule
from notifications.signals import notify

# A longer day waits for a person when no auto validate rule says otherwise: a check out may have been forgotten.
NO_RULE_MAXIMUM = "09:00"


def attendance_validate(attendance):
    """
    Return True when the attendance may be validated on its own: the at work lies within the range of the auto
    validate rule of its shift, or is at most NO_RULE_MAXIMUM when no rule applies. Whether the day is clean is for
    the caller to decide.
    """

    condition = AttendanceValidationCondition.for_shift(attendance.shift_id)
    minimum_at_work, maximum_at_work = 0, strtime_seconds(NO_RULE_MAXIMUM)
    if condition is not None:
        minimum_at_work = strtime_seconds(
            condition.minimum_at_work_to_validate or "00:00"
        )
        maximum_at_work = strtime_seconds(condition.validation_at_work)
    at_work = strtime_seconds(attendance.attendance_worked_hour)
    return at_work <= maximum_at_work and (
        minimum_at_work == 0 or at_work >= minimum_at_work
    )


def _resolve_shift_minimum_hour(shift_id, schedule_today, default="00:00"):
    # Retain shift minimum hours on off-days/holidays instead of dropping to 00:00 (#1223).
    if schedule_today is not None and schedule_today.minimum_working_hour:
        return schedule_today.minimum_working_hour
    if shift_id:
        fallback_schedule = EmployeeShiftSchedule.objects.filter(
            shift_id=shift_id
        ).first()
        if fallback_schedule and fallback_schedule.minimum_working_hour:
            return fallback_schedule.minimum_working_hour
    return default


@login_required
@hx_request_required
def profile_attendance_tab(request):
    """
    This function is used to view attendance tab of an employee in profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return asset-request-tab template

    """
    user = request.user
    employee = user.employee_get
    employee_attendances = employee.employee_attendances.all()
    attendances_ids = json.dumps([instance.id for instance in employee_attendances])
    context = {
        "attendances": employee_attendances,
        "attendances_ids": attendances_ids,
    }
    return render(request, "tabs/profile-attendance-tab.html", context)


@login_required
@hx_request_required
@scoped_manager_can_enter("employee.view_employee", Employee, allow_self=True)
def attendance_tab(request, pk):
    """
    This function is used to view attendance tab of an employee in individual view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return attendance-tab template
    """

    requests = Attendance.objects.filter(
        is_validate_request=True,
        employee_id=pk,
    )
    attendances_ids = json.dumps([instance.id for instance in requests])
    validate_attendances = Attendance.objects.filter(
        attendance_validated=False, employee_id=pk
    )
    validate_attendances_ids = json.dumps(
        [instance.id for instance in validate_attendances]
    )
    accounts = AttendanceOverTime.objects.filter(employee_id=pk)
    accounts_ids = json.dumps([instance.id for instance in accounts])

    context = {
        "requests": requests,
        "attendances_ids": attendances_ids,
        "accounts": accounts,
        "accounts_ids": accounts_ids,
        "validate_attendances": validate_attendances,
        "validate_attendances_ids": validate_attendances_ids,
    }
    return render(request, "tabs/attendance-tab.html", context=context)


@login_required
@hx_request_required
@manager_can_enter("attendance.add_attendance")
def attendance_create(request):
    """
    This method is used to render attendance create form and save if it is valid
    """
    if request.GET.get("previous_url"):
        data = request.GET.dict()
        employee_list = request.GET.getlist("employee_id")
        data["employee_id"] = employee_list
        form = AttendanceForm(initial=data)
    else:
        form = AttendanceForm()
    form = choosesubordinates(request, form, "attendance.add_attendance")
    if request.method == "POST":
        form = AttendanceForm(request.POST)
        form = choosesubordinates(request, form, "attendance.add_attendance")
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance added."))
            return HorillaRedirect(request)
    return render(request, "attendance/attendance/form.html", {"form": form})


@login_required
@permission_required("attendance.add_attendance")
def attendance_excel(request):
    """
    Generate an empty Excel template for attendance data with predefined columns.

    Returns:
        HttpResponse: An HTTP response containing an empty Excel template with predefined columns.
    """
    if request.META.get("HTTP_SEC_FETCH_MODE") == "navigate":
        return render(request, "405.html", status=405)
    try:
        data_frame = import_template_frame("attendance")
        response = HttpResponse(content_type="application/ms-excel")
        response["Content-Disposition"] = 'attachment; filename="my_excel_file.xlsx"'
        write_import_xlsx(data_frame, response)
        return response
    except Exception as exception:
        return HttpResponse(exception)


@login_required
@permission_required("attendance.add_attendance")
@require_http_methods(["POST"])
def attendance_import(request):
    """
    Save the import of attendance data from an uploaded Excel file, validate the data,
    and return an Excel file with error details if validation fails for anyone
    of the attendance data.

    Parameters:
        request (HttpRequest): The HTTP request object containing the uploaded Excel file.

    Returns:
        HttpResponse or redirect: An HTTP response with an Excel file containing error details
        if validation fails, or a redirect to the attendance view if successful.
    """
    if request.method == "POST":
        file = request.FILES["attendance_import"]
        refused = None
        try:
            data_frame = read_sheet(file)
        except UploadRefused as error:
            refused = str(error)
        required_columns = [
            "Badge ID",
            "Shift",
            "Work type",
            "Attendance date",
            "Check-in date",
            "Check-in",
            "Check-out date",
            "Check-out",
            "Worked hour",
            "Minimum hour",
        ]
        missing_columns = not refused and [
            c for c in required_columns if c not in data_frame.columns
        ]
        if refused or missing_columns:
            message = refused or _(
                "These required headers are missing in the uploaded file: "
            ) + ", ".join(missing_columns)
            response = render(
                request,
                "attendance/attendance/import_error_alert.html",
                {"error_message": message},
            )
            response["HX-Retarget"] = "#attendanceImportError"
            response["HX-Reswap"] = "innerHTML"
            return response
        attendance_dicts = data_frame.to_dict("records")
        attendance_import = process_attendance_data(attendance_dicts)
        path_info = None
        if attendance_import:
            path_info = handle_attendance_errors(request.user, attendance_import)

    created_attendance_count = len(attendance_dicts) - len(attendance_import)
    context = {
        "created_count": created_attendance_count,
        "error_count": len(attendance_import),
        "model": _("Attendance"),
        "path_info": path_info,
    }
    html = render_to_string("import_popup.html", context)
    return HttpResponse(html)


@login_required
def attendance_export(request):
    resolver_match = request.resolver_match
    if (
        resolver_match
        and resolver_match.url_name
        and resolver_match.url_name == "attendance-info-export-form"
    ):
        # Only the filter form is an htmx fragment. The export itself is a
        # plain form GET (a file download, e.g. from the employee list's
        # "Export Individual Data"), so it must not require HX-Request.
        if "HTTP_HX_REQUEST" not in request.META:
            return render(request, "405.html", status=405)
        return render(
            request,
            "attendance/attendance/export_filter.html",
            context={
                "export": AttendanceFilters(queryset=Attendance.objects.all()),
                "export_form": AttendanceExportForm(),
            },
        )
    return export_data(
        request=request,
        model=Attendance,
        filter_class=AttendanceFilters,
        form_class=AttendanceExportForm,
        file_name="Attendance_export",
    )


@login_required
@manager_can_enter("attendance.view_attendance")
def attendance_view(request):
    """
    This method is used to view attendances.
    """
    previous_data = request.GET.urlencode()
    form = AttendanceForm()
    condition = AttendanceValidationCondition.objects.first()
    minot = strtime_seconds("00:00")
    if condition is not None and condition.minimum_overtime_to_approve is not None:
        minot = strtime_seconds(condition.minimum_overtime_to_approve)
    validate_attendances = Attendance.objects.filter(
        attendance_validated=False, employee_id__is_active=True
    )
    attendances = Attendance.objects.filter(
        attendance_validated=True, employee_id__is_active=True
    )
    # ot_attendances = Attendance.objects.filter(
    #     overtime_second__gte=minot,
    #     attendance_validated=True,
    #     employee_id__is_active=True,
    # )
    # for attendance in ot_attendances:
    #     attendance.min_ot_achieved = True
    ot_attendances = Attendance.objects.filter(
        overtime_second__gt=0,
        attendance_validated=True,
        employee_id__is_active=True,
    )
    filter_obj = AttendanceFilters(request.GET, queryset=attendances)
    attendances = filtersubordinates(
        request, filter_obj.qs, "attendance.view_attendance"
    )
    validate_attendances = AttendanceFilters(
        request.GET, queryset=validate_attendances
    ).qs
    validate_attendances = filtersubordinates(
        request, validate_attendances, "attendance.view_attendance"
    )
    ot_attendances = AttendanceFilters(request.GET, queryset=ot_attendances).qs
    ot_attendances = filtersubordinates(
        request, ot_attendances, "attendance.view_attendance"
    )
    check_attendance = Attendance.objects.all()
    if check_attendance.exists():
        template = "attendance/attendance/attendance_view.html"
    else:
        template = "attendance/attendance/attendance_empty.html"
    validate_attendances_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                validate_attendances, request.GET.get("vpage")
            ).object_list
        ]
    )
    ot_attendances_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                ot_attendances, request.GET.get("opage")
            ).object_list
        ]
    )
    attendances_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                attendances, request.GET.get("page")
            ).object_list
        ]
    )
    return render(
        request,
        template,
        {
            "form": form,
            # "validate_attendances": paginator_qry(
            #     validate_attendances, request.GET.get("vpage")
            # ),
            # "attendances": paginator_qry(attendances, request.GET.get("page")),
            # "overtime_attendances": paginator_qry(
            #     ot_attendances, request.GET.get("opage")
            # ),
            "validate_attendances_ids": validate_attendances_ids,
            "ot_attendances_ids": ot_attendances_ids,
            "attendances_ids": attendances_ids,
            "f": filter_obj,
            "pd": previous_data,
            "gp_fields": AttendanceReGroup.fields,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("attendance.change_attendance")
def attendance_update(request, obj_id):
    """
    This method render form to update attendance and save if the form is valid
    args:
        obj_id : attendance id
    """
    attendance = Attendance.objects.get(id=obj_id)
    if request.GET.get("previous_url"):
        form = AttendanceUpdateForm(initial=request.GET.dict())
    else:
        form = AttendanceUpdateForm(
            instance=attendance,
        )
    form = choosesubordinates(request, form, "attendance.change_attendance")
    if request.method == "POST":
        form = AttendanceUpdateForm(request.POST, instance=attendance)
        form = choosesubordinates(request, form, "attendance.change_attendance")
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance Updated."))
            urlencode = request.GET.urlencode()
            modified_url = f"/attendance/attendance-view/?{urlencode}"
            return HorillaRedirect(request)
    return render(
        request,
        "attendance/attendance/update_form.html",
        {"form": form, "urlencode": request.GET.urlencode(), "obj_id": obj_id},
    )


def attendance_view_redirect(request):
    """
    Full page redirect for normal navigation; for HTMX requests (attendance-view),
    trigger a client-side refresh of the list container without reloading the page.
    """
    if request.META.get("HTTP_HX_REQUEST"):
        response = HttpResponse("", status=200)
        response["HX-Trigger"] = json.dumps(
            {"reloadAttendanceView": True, "showMessages": True}
        )
        return response
    return HorillaRedirect(request)


@login_required
@permission_required("attendance.delete_attendance")
@require_http_methods(["POST"])
def attendance_delete(request, obj_id):
    """
    This method is used to delete attendance.
    args:
        obj_id : attendance id
    """
    try:
        attendance = Attendance.objects.get(id=obj_id)
        month = attendance.attendance_date
        month = month.strftime("%B").lower()
        overtime = attendance.employee_id.employee_overtime.filter(month=month).last()
        if overtime is not None:
            if attendance.attendance_overtime_approve:
                # Subtract overtime of this attendance
                total_overtime = strtime_seconds(overtime.overtime)
                attendance_overtime_seconds = strtime_seconds(
                    attendance.attendance_overtime
                )
                if total_overtime > attendance_overtime_seconds:
                    total_overtime = total_overtime - attendance_overtime_seconds
                else:
                    total_overtime = attendance_overtime_seconds - total_overtime
                overtime.overtime = format_time(total_overtime)
                overtime.save()
        try:
            attendance.delete()
            messages.success(request, _("Attendance deleted."))
        except ProtectedError as e:
            model_verbose_names_set = set()
            for obj in e.protected_objects:
                model_verbose_names_set.add(__(obj._meta.verbose_name.capitalize()))
            model_names_str = ", ".join(model_verbose_names_set)
            messages.error(
                request,
                _(
                    ("An attendance entry for {} already exists.").format(
                        model_names_str
                    )
                ),
            )
    except (Attendance.DoesNotExist, OverflowError):
        messages.error(request, _("Attendance Does not exists.."))
    return attendance_view_redirect(request)


@login_required
@permission_required("attendance.delete_attendance")
@require_http_methods(["POST"])
def attendance_bulk_delete(request):
    """
    This method is used to delete a bulk of attendances
    """
    success_count = 0
    error_messages = []
    # Repeated params or one JSON string; anything else is "nothing selected"
    # rather than a ValueError from id__in.
    ids = posted_ids(request.POST)
    if not ids:
        messages.error(request, _("No attendances selected."))
        return JsonResponse({"message": "No attendances selected."}, status=400)
    attendances = Attendance.objects.filter(id__in=ids)
    employee_ids = attendances.values_list("employee_id", flat=True)
    overtimes = AttendanceOverTime.objects.filter(
        employee_id__in=employee_ids
    ).in_bulk()

    with transaction.atomic():
        for attendance in attendances:
            try:
                month = attendance.attendance_date.strftime("%B").lower()
                overtime = overtimes.get(attendance.employee_id.id)

                if overtime and attendance.attendance_overtime_approve:
                    # Calculate the new overtime
                    total_overtime = strtime_seconds(overtime.overtime)
                    attendance_overtime_seconds = strtime_seconds(
                        attendance.attendance_overtime
                    )
                    total_overtime = abs(total_overtime - attendance_overtime_seconds)
                    overtime.overtime = format_time(total_overtime)
                    overtime.save()

                attendance.delete()
                success_count += 1

            except ProtectedError as e:
                model_verbose_names_set = {
                    __(obj._meta.verbose_name.capitalize())
                    for obj in e.protected_objects
                }
                model_names_str = ", ".join(model_verbose_names_set)
                error_messages.append(
                    f"An attendance entry is protected by: {model_names_str}."
                )

    # Build response messages
    if success_count:
        messages.success(
            request,
            _("%(success_count)s attendances deleted successfully.")
            % {"success_count": success_count},
        )
    for error in error_messages:
        messages.error(request, error)
    return JsonResponse({"message": "Success"})


@login_required
def view_my_attendance(request):
    """
    This method is used to view self attendances of employee
    """
    user = request.user
    try:
        employee = user.employee_get
    except:
        return redirect("/employee/employee-profile")
    employee = user.employee_get
    employee_attendances = employee.employee_attendances.all()
    filter = AttendanceFilters()
    if employee_attendances.exists():
        template = "attendance/own_attendance/view_own_attendances.html"
    else:
        template = "attendance/own_attendance/own_empty.html"
    attendances_ids = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                employee_attendances, request.GET.get("page")
            ).object_list
        ]
    )
    return render(
        request,
        template,
        {
            "attendances": paginator_qry(employee_attendances, request.GET.get("page")),
            "attendances_ids": attendances_ids,
            "f": filter,
            "gp_fields": AttendanceReGroup.fields,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("attendance.add_attendanceovertime")
def attendance_overtime_create(request):
    """
    This method is used to render overtime creating form and save if the form is valid
    """
    form = AttendanceOverTimeForm()
    form = choosesubordinates(request, form, "attendance.add_attendanceovertime")
    if request.method == "POST":
        form = AttendanceOverTimeForm(request.POST)
        form = choosesubordinates(request, form, "attendance.add_attendanceovertime")
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance account added."))
            return HorillaRedirect(request)
    return render(request, "attendance/attendance_account/form.html", {"form": form})


@login_required
def attendance_overtime_view(request):
    """
    This method is used to view attendance account or overtime account.
    """
    previous_data = request.GET.urlencode()
    filter_obj = AttendanceOverTimeFilter(request.GET)
    if filter_obj.qs.exists():
        template = "attendance/attendance_account/attendance_overtime_view.html"
    else:
        template = "attendance/attendance_account/overtime_empty.html"
    self_account = filter_obj.qs.filter(employee_id__employee_user_id=request.user)
    accounts = filtersubordinates(
        request, filter_obj.qs, "attendance.view_attendanceovertime"
    )
    accounts = accounts | self_account
    accounts = accounts.distinct()
    form = AttendanceOverTimeForm()
    form = choosesubordinates(request, form, "attendance.add_attendanceovertime")
    data_dict = parse_qs(previous_data)
    get_key_instances(AttendanceOverTime, data_dict)
    return render(
        request,
        template,
        {
            "accounts": paginator_qry(accounts, request.GET.get("page")),
            "form": form,
            "pd": previous_data,
            "f": filter_obj,
            "gp_fields": AttendanceOvertimeReGroup.fields,
            "filter_dict": data_dict,
        },
    )


@login_required
def attendance_account_export(request):
    if request.META.get("HTTP_HX_REQUEST") == "true":
        context = {
            "export_obj": AttendanceOverTimeFilter(),
            "export_fields": AttendanceOverTimeExportForm(),
        }

        return render(
            request,
            "attendance/attendance_account/attendance_account_export_filter.html",
            context=context,
        )
    return export_data(
        request=request,
        model=AttendanceOverTime,
        filter_class=AttendanceOverTimeFilter,
        form_class=AttendanceOverTimeExportForm,
        file_name="Attendance_Account",
    )


@login_required
@manager_can_enter("attendance.change_attendanceovertime")
@hx_request_required
def attendance_overtime_update(request, obj_id):
    """
    This method is used to update attendance overtime and save if the forms is valid
    args:
        obj_id : attendance overtime id
    """
    overtime = AttendanceOverTime.objects.get(id=obj_id)
    form = AttendanceOverTimeForm(instance=overtime)
    form = choosesubordinates(request, form, "attendance.change_attendanceovertime")
    if request.method == "POST":
        form = AttendanceOverTimeForm(request.POST, instance=overtime)
        form = choosesubordinates(request, form, "attendance.change_attendanceovertime")
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance account updated successfully."))
            return HorillaRedirect(request)
    return render(
        request, "attendance/attendance_account/update_form.html", {"form": form}
    )


@login_required
@permission_required("attendance.delete_attendanceovertime")
@require_http_methods(["POST"])
def attendance_overtime_delete(request, obj_id):
    """
    This method is used to delete attendance overtime
    args:
        obj_id : attendance overtime id
    """
    previous_data = request.GET.urlencode()
    hx_target = request.META.get("HTTP_HX_TARGET", None)
    employee_id = None
    try:
        attendance = AttendanceOverTime.objects.get(id=obj_id)
        employee_id = attendance.employee_id.id
        attendance.delete()
        if hx_target == "ot-table":
            messages.success(request, _("Hour account deleted."))
    except (AttendanceOverTime.DoesNotExist, OverflowError, ValueError):
        if hx_target == "ot-table":
            messages.error(request, _("Hour account not found"))
    except ProtectedError:
        if hx_target == "ot-table":
            messages.error(request, _("You cannot delete this hour account"))
    if hx_target and hx_target == "ot-table":
        hour_account = AttendanceOverTime.objects.all()
        if hour_account.exists():
            path = request.META.get("HTTP_HX_CURRENT_URL", "")
            parsed_url = urlparse(path)
            parsed_path = parsed_url.path.lstrip("/")
            if parsed_path == "attendance/attendance-overtime-view/":
                return redirect(
                    f"/attendance/attendance-overtime-search?{previous_data}"
                )
            elif employee_id is not None:
                return redirect(
                    f"/attendance/attendance-overtime-individual-tab/{employee_id}/?deleted=true"
                )
            else:
                return HorillaRedirect(request)
        else:
            return HorillaRedirect(request)
    elif hx_target:
        return HttpResponse()
    return HorillaRedirect(request)


@login_required
@require_http_methods(["POST"])
@permission_required("attendance.delete_attendanceovertime")
def attendance_account_bulk_delete(request):
    """
    This method is used to bulk delete for Payslip
    """
    ids = parse_id_list(request.POST.get("ids"))
    for id in ids:
        try:
            hour_account = AttendanceOverTime.objects.get(id=id)
            hour_account.delete()
            messages.success(
                request,
                _("{employee} hour account deleted.").format(
                    employee=hour_account.employee_id
                ),
            )
        except AttendanceOverTime.DoesNotExist:
            messages.error(request, _("Hour account not found."))
        except ProtectedError:
            messages.error(
                request,
                _("You cannot delete {hour_account}").format(hour_account=hour_account),
            )
    return JsonResponse({"message": "Success"})


@login_required
@hx_request_required
def form_shift_dynamic_data(request):
    """
    This method is used to update the shift details to the form
    """
    shift_id = request.POST.get("shift_id")
    attendance_date_str = request.POST.get("attendance_date")
    today = datetime.now()
    attendance_date = date(day=today.day, month=today.month, year=today.year)
    if attendance_date_str is not None and attendance_date_str != "":
        try:
            attendance_date = datetime.strptime(attendance_date_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    day = attendance_date.strftime("%A").lower()
    schedule_today = EmployeeShiftSchedule.objects.filter(
        shift_id__id=shift_id, day__day=day
    ).first()
    shift_start_time = ""
    shift_end_time = ""
    minimum_hour = _resolve_shift_minimum_hour(shift_id, schedule_today, "00:00")
    attendance_clock_out_date = attendance_date
    if schedule_today is not None:
        shift_start_time = schedule_today.start_time
        shift_end_time = schedule_today.end_time
        minimum_hour = _resolve_shift_minimum_hour(shift_id, schedule_today, "00:00")
        if shift_end_time < shift_start_time:
            attendance_clock_out_date = attendance_date + timedelta(days=1)
    worked_hour = minimum_hour
    if attendance_date == date(day=today.day, month=today.month, year=today.year):
        shift_end_time = datetime.now().strftime("%H:%M")
        worked_hour = "00:00"

    minimum_hour = attendance_day_checking(str(attendance_date), minimum_hour)

    return JsonResponse(
        {
            "shift_start_time": shift_start_time,
            "shift_end_time": shift_end_time,
            "checkin_date": attendance_date.strftime("%Y-%m-%d"),
            "minimum_hour": minimum_hour,
            "worked_hour": worked_hour,
            "checkout_date": attendance_clock_out_date.strftime("%Y-%m-%d"),
        }
    )


@login_required
def attendance_activity_view(request):
    """
    This method will render a template to view all attendance activities
    """
    previous_data = request.GET.urlencode()
    filter_obj = AttendanceActivityFilter(request.GET)
    attendance_activities = filter_obj.qs
    self_attendance_activities = attendance_activities.filter(
        employee_id__employee_user_id=request.user
    )
    attendance_activities = filtersubordinates(
        request, filter_obj.qs, "attendance.view_attendanceovertime"
    )
    attendance_activities = attendance_activities | self_attendance_activities
    attendance_activities = attendance_activities.distinct()
    attendance_activities = attendance_activities.order_by("-pk")
    activity_ids = json.dumps(
        [instance.id for instance in paginator_qry(attendance_activities, None)]
    )
    if attendance_activities.exists():
        template = "attendance/attendance_activity/attendance_activity_view.html"
    else:
        template = "attendance/attendance_activity/activity_empty.html"
    return render(
        request,
        template,
        {
            "data": paginator_qry(attendance_activities, request.GET.get("page")),
            "pd": previous_data,
            "f": filter_obj,
            "gp_fields": AttendanceActivityReGroup.fields,
            "activity_ids": activity_ids,
        },
    )


@login_required
def activity_single_view(request, obj_id):
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()
    # Not routed today; scoped like the activity list in case it is wired back.
    activity = filtersubordinates(
        request,
        AttendanceActivity.objects.filter(id=obj_id),
        "attendance.view_attendanceactivity",
    ).first()
    if activity is None:
        return handle_no_permission(request)

    instance_ids_json = request.GET.get("instances_ids", "")
    instance_ids = json.loads(instance_ids_json) if instance_ids_json else []
    previous_instance, next_instance = closest_numbers(instance_ids, obj_id)
    context = {
        "pd": previous_data,
        "activity": activity,
        "previous_instance": previous_instance,
        "next_instance": next_instance,
        "instance_ids_json": instance_ids_json,
    }
    if activity:
        attendance = Attendance.objects.filter(
            attendance_date=activity.attendance_date
        ).first()
        context["attendance"] = attendance

    return render(
        request,
        "attendance/attendance_activity/single_attendance_activity.html",
        context=context,
    )


@login_required
@permission_required("attendance.delete_attendanceactivity")
@require_http_methods(["POST", "DELETE"])
def attendance_activity_delete(request, obj_id):
    """
    This method is used to delete attendance activity
    args:attendance-activity-delete
        obj_id : attendance activity id
    """
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()
    try:
        AttendanceActivity.objects.get(id=obj_id).delete()
        messages.success(request, _("Attendance activity deleted"))
    except AttendanceActivity.DoesNotExist:
        messages.error(request, _("Attendance activity Does not exists.."))
    except ProtectedError:
        messages.error(request, _("You cannot delete this activity"))

    if not request.GET.get("instances_ids"):
        return redirect(f"/attendance/attendance-activity-search?{previous_data}")
    else:
        instances_ids = request.GET.get("instances_ids")
        instances_list = json.loads(instances_ids)
        if obj_id in instances_list:
            instances_list.remove(obj_id)
        previous_instance, next_instance = closest_numbers(
            json.loads(instances_ids), obj_id
        )
        return redirect(
            f"/attendance/attendance-activity-single-view/{next_instance}/?{previous_data}&instance_ids={instances_list}&deleted=true"
        )


@login_required
@permission_required("attendance.delete_attendanceactivity")
@require_http_methods(["POST"])
def attendance_activity_bulk_delete(request):
    """
    Deletes a bulk of AttendanceActivity records based on a list of IDs.
    """
    try:
        ids_json = request.POST.get("ids", "[]")

        try:
            ids = json.loads(ids_json)
        except json.JSONDecodeError:
            messages.error(request, _("Invalid list of IDs provided."))
            return HttpResponse("<script>$('.filterButton')[0].click()</script>")

        try:
            ids = [int(i) for i in ids]
        except (ValueError, TypeError):
            messages.error(request, _("Invalid list of IDs provided."))
            return HttpResponse("<script>$('.filterButton')[0].click()</script>")

        if not ids:
            messages.warning(
                request, _("No attendance activities selected for deletion.")
            )
            return HttpResponse("<script>$('.filterButton')[0].click()</script>")

        # Perform the delete operation in a transaction
        with transaction.atomic():
            activities = AttendanceActivity.objects.filter(id__in=ids)
            count = activities.count()
            activities.delete()

        if count > 0:
            messages.success(
                request,
                _("{count} attendance activities deleted successfully.").format(
                    count=count
                ),
            )
        else:
            messages.info(
                request,
                _("No matching attendance activities were found to delete."),
            )

    except Exception as e:
        logger.exception("Error during bulk delete of attendance activities")
        messages.error(
            request,
            _("Failed to delete attendance activities: {error}").format(
                error=error_text(e)
            ),
        )

    return HttpResponse("<script>$('.filterButton')[0].click()</script>")


def _archive_open(user, punches):
    """Archive the punches that are not of an approved day and write each down. Returns (archived, kept)."""
    people = defaultdict(list)
    for punch in punches.select_related("employee_id"):
        people[punch.employee_id].append(punch)
    archived = kept = 0
    with transaction.atomic():
        for employee, rows in people.items():
            locked = set(
                Attendance._base_manager.filter(
                    employee_id=employee, punch_locked=True
                ).values_list("attendance_date", flat=True)
            )
            day = days_of(
                employee, PunchLog.objects.filter(pk__in=[row.pk for row in rows])
            )
            for punch in rows:
                if day[punch.pk] in locked:
                    kept += 1
                    continue
                punch.archive(user)
                PunchChange.note(employee, PunchChange.REMOVED, punch)
                archived += 1
    return archived, kept


@login_required
@permission_required("attendance.delete_punchlog")
@require_http_methods(["POST"])
def punch_log_bulk_delete(request):
    """Archive the selected individual punches (kept out of every list, never re-fetched); built attendance is left alone."""
    try:
        ids = [int(i) for i in json.loads(request.POST.get("ids", "[]"))]
    except (ValueError, TypeError):
        messages.error(request, _("Invalid list of IDs provided."))
        return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")
    if not ids:
        messages.warning(request, _("No Punch Logs Selected For Deletion."))
    else:
        punches = rows_with_permission(
            request.user,
            PunchLog.objects.filter(id__in=ids),
            "attendance.delete_punchlog",
        )
        count, kept = _archive_open(request.user, without_own(request.user, punches))
        if count or not kept:
            messages.success(
                request,
                _("{count} Punch Logs Deleted Successfully.").format(count=count),
            )
        if kept:
            messages.warning(
                request,
                _(
                    "{count} Punch Logs Belong To An Approved Day And Were Kept, Corrections Go Through A Fix Request."
                ).format(count=kept),
            )
    return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")


RIBBON_DAYS = 14
RIBBON_REACH = 365


def request_day_link(day):
    """The address that opens a day in the employee's own request editor."""
    return reverse("punch-fix-request") + "?date=" + day.isoformat()


def _day_ribbon(employee, end, current, link=None, count=None):
    """
    The strip of days the editor shows to jump between dates: the ``RIBBON_DAYS`` days up to ``end``, each with
    what the day holds (validated, waiting to be validated, open, conflict, punches without attendance, nothing),
    and the address that opens it.
    """
    count = count or RIBBON_DAYS
    start = end - timedelta(days=count - 1)
    records = {
        a.attendance_date: a
        for a in Attendance.objects.filter(
            employee_id=employee, attendance_date__range=(start, end)
        )
    }
    stats = {}
    for day, status in PunchLog.objects.filter(
        employee_id=employee, activity__attendance_date__range=(start, end)
    ).values_list("activity__attendance_date", "pair_status"):
        row = stats.setdefault(day, {"punches": 0, "problems": 0})
        row["punches"] += 1
        row["problems"] += status in (PunchLog.CONFLICT, PunchLog.UNPAIRED)
    loose = {}
    low = django_timezone.make_aware(datetime.combine(start, datetime.min.time()))
    high = django_timezone.make_aware(
        datetime.combine(end + timedelta(days=1), datetime.min.time())
    )
    for pk, moment in (
        PunchLog.objects.filter(
            employee_id=employee,
            activity__isnull=True,
            punch_time__gte=low,
            punch_time__lt=high,
        )
        .order_by("punch_time")
        .values_list("pk", "punch_time")
    ):
        row = loose.setdefault(
            django_timezone.localtime(moment).date(), {"pk": pk, "punches": 0}
        )
        row["punches"] += 1
    days = []
    for offset in range(count):
        day = start + timedelta(days=offset)
        record, stat, free = records.get(day), stats.get(day), loose.get(day)
        punches = (stat["punches"] if stat else 0) + (free["punches"] if free else 0)
        url, state = "", "empty"
        if record is not None:
            url = reverse("attendance-regularize", args=[record.pk])
            if stat and stat["problems"]:
                state = "conflict"
            elif record.attendance_clock_out is None:
                state = "open"
            else:
                state = "validated" if record.attendance_validated else "clean"
        elif punches:
            state = "punches"
            first = (
                free["pk"]
                if free
                else PunchLog.objects.filter(
                    employee_id=employee, activity__attendance_date=day
                )
                .order_by("punch_time")
                .values_list("pk", flat=True)
                .first()
            )
            url = reverse("punch-log-resolve", args=[first]) if first else ""
        if link is not None:
            url = link(day) if day <= django_timezone.localdate() else ""
        days.append(
            {
                "date": day.isoformat(),
                "state": state,
                "punches": punches,
                "worked": record.attendance_worked_hour if record is not None else "",
                "url": url,
                "current": day == current,
            }
        )
    # the strip scrolls back through the calendar, days with nothing included, up to a year (joining dates are unreliable)
    floor = django_timezone.localdate() - timedelta(days=RIBBON_REACH)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": days,
        "older": start > floor,
        "newer": end < django_timezone.localdate(),
    }


@login_required
@manager_can_enter("attendance.change_attendance")
@require_http_methods(["GET"])
def attendance_regularize_days(request, employee_pk):
    """The day ribbon of one employee ending at ``end``: the editor pages through older and newer dates with it."""
    employee = get_object_or_404(Employee, pk=employee_pk)
    if not can_review(request.user, employee):
        return HttpResponse(status=403)
    try:
        end = datetime.strptime(request.GET.get("end", ""), "%Y-%m-%d").date()
        current = datetime.strptime(request.GET.get("current", ""), "%Y-%m-%d").date()
    except ValueError:
        return HttpResponseBadRequest()
    end = min(end, django_timezone.localdate())
    return JsonResponse(_day_ribbon(employee, end, current))


JOIN_REACH = timedelta(
    hours=16
)  # a check in and a check out further apart than this are not one session


def _join_candidates(employee, punches, day):
    """
    The pair a window boundary tore apart, if the shown punches hold half of it: a check out with no check in
    whose previous punch is a check in left open on the earlier day ("before"), or a last check in left open whose
    next punch is a check out that fell into the next day ("after"). Each says which punch to hand to which day.
    """
    if not punches:
        return {}
    shown = [p.pk for p in punches]
    base = PunchLog.objects.filter(employee_id=employee).exclude(pk__in=shown)
    found = {}

    def day_of(punch):
        from attendance.methods.shift_window import attendance_day

        return punch.assigned_day or attendance_day(employee, punch.punch_time)

    def stamp(punch):
        return django_timezone.localtime(punch.punch_time).strftime("%Y-%m-%dT%H:%M:%S")

    first, last = punches[0], punches[-1]
    if first.punch_code == PunchLog.OUT and first.pair_status in (
        PunchLog.CONFLICT,
        PunchLog.UNPAIRED,
    ):
        before = (
            base.filter(
                punch_time__lt=first.punch_time,
                punch_time__gte=first.punch_time - JOIN_REACH,
            )
            .order_by("-punch_time", "-id")
            .first()
        )
        if (
            before
            and before.punch_code == PunchLog.IN
            and before.pair_status in (PunchLog.CONFLICT, PunchLog.OPEN)
        ):
            found["before"] = {
                "punch": first.pk,
                "with": before.pk,
                "time": stamp(before),
                "day": day_of(before).isoformat(),
            }
    if last.punch_code == PunchLog.IN and last.pair_status in (
        PunchLog.CONFLICT,
        PunchLog.OPEN,
    ):
        after = (
            base.filter(
                punch_time__gt=last.punch_time,
                punch_time__lte=last.punch_time + JOIN_REACH,
            )
            .order_by("punch_time", "id")
            .first()
        )
        if (
            after
            and after.punch_code == PunchLog.OUT
            and after.pair_status in (PunchLog.CONFLICT, PunchLog.UNPAIRED)
        ):
            found["after"] = {
                "punch": after.pk,
                "with": last.pk,
                "time": stamp(after),
                "day": day_of(last).isoformat(),
            }
    return found


def _person(user):
    """The employee's name behind a user, else the user name."""
    if user is None:
        return ""
    try:
        return str(user.employee_get)
    except Exception:
        return str(user)


def day_seal(employee, day):
    """How a validated or locked day was settled (approved request, bulk resolve, by hand, plain validation), else None."""
    record = Attendance._base_manager.filter(
        employee_id=employee, attendance_date=day
    ).first()
    if record is None or not (record.attendance_validated or record.punch_locked):
        return None
    start = django_timezone.make_aware(datetime.combine(day, datetime.min.time()))
    span = (start, start + timedelta(days=1))
    last = (
        PunchChange.objects.filter(employee_id=employee)
        .filter(
            Q(time__gte=span[0], time__lt=span[1])
            | Q(old_time__gte=span[0], old_time__lt=span[1])
        )
        .select_related("created_by")
        .order_by("-created_at", "-id")
        .first()
    )
    bulk = (
        last is not None and last.via == "bulk"
    ) or AttendanceConflictResolution._base_manager.filter(
        employee_id=employee, date=day, conflict_type="bulk_resolve"
    ).exists()
    if last is not None and (last.via == "request" or last.request_id):
        state, title = "approved", _("Approved Through A Fix Request")
    elif bulk:
        state, title = "bulk", _("Resolved In Bulk")
    elif last is not None:
        state, title = "resolved", _("Resolved By Hand")
    elif record.is_validate_request_approved:
        state, title = "approved", _("Approved")
    else:
        state, title = "validated", _("Validated")
    if record.punch_locked:
        text = _(
            "The Devices Cannot Change It, Corrections Go Through A Request Or An Edit By A Manager"
        )
    else:
        text = _("A New Punch From A Device Can Still Pair Into This Day")
    return {
        "state": state,
        "title": title,
        "text": text,
        "locked": record.punch_locked,
        "validated": record.attendance_validated,
        "by": (
            _person(last.created_by) if last is not None and last.created_by_id else ""
        ),
        "at": (
            django_timezone.localtime(last.created_at).strftime("%d %b %Y %H:%M")
            if last is not None and last.created_at
            else ""
        ),
    }


def _manual_override(employee, day, punches):
    """
    What was done by hand to a day before, newest last: the logged edits (added, changed, removed, with who and when and
    through what), then punches marked by hand before the log existed, and the fix requests approved for the day.
    """
    from attendance.models import PunchFixRequest

    day_start = django_timezone.make_aware(datetime.combine(day, datetime.min.time()))
    span = (day_start, day_start + timedelta(days=1))
    logged = list(
        PunchChange.objects.filter(employee_id=employee)
        .filter(
            Q(time__gte=span[0], time__lt=span[1])
            | Q(old_time__gte=span[0], old_time__lt=span[1])
        )
        .select_related("created_by", "request")
    )
    seen = {c.punch_id for c in logged if c.punch_id}
    fmt = lambda moment: django_timezone.localtime(moment).strftime(
        "%H:%M:%S"
    )  # noqa: E731
    items = []
    for c in logged:
        items.append(
            {
                "kind": c.kind,
                "code": c.get_code_display(),
                "time": fmt(c.time),
                "was": (
                    f"{c.get_old_code_display()} · {fmt(c.old_time)}"
                    if c.old_time
                    else ""
                ),
                "now": f"{c.get_code_display()} · {fmt(c.time)}",
                "by": _person(c.created_by),
                "at": (
                    django_timezone.localtime(c.created_at).strftime("%d %b %Y %H:%M")
                    if c.created_at
                    else ""
                ),
                "via": (
                    f"{_('Approved Request')} #{c.request_id}"
                    if c.request_id
                    else (
                        _("Approved Request")
                        if c.via == "request"
                        else (_("Bulk Resolve") if c.via == "bulk" else "")
                    )
                ),
            }
        )
    # punches added by hand before changes were logged (source Import): who is known, when is not
    legacy = [p for p in punches if p.pk not in seen and p.source == "import"]
    for p in legacy:
        items.append(
            {
                "kind": "added",
                "code": p.get_punch_code_display(),
                "time": fmt(p.punch_time),
                "was": "",
                "by": _person(p.created_by),
                "at": "",
                "via": "",
            }
        )
    approved = list(
        PunchFixRequest.objects.filter(
            employee_id=employee, day=day, status=PunchFixRequest.APPROVED
        )
        .select_related("reviewed_by")
        .order_by("-reviewed_at")
    )
    count = lambda kind: sum(1 for i in items if i["kind"] == kind)  # noqa: E731
    return {
        "any": bool(items or approved),
        "added": count("added"),
        "changed": count("changed"),
        "removed": count("removed"),
        "manual_ids": [p.pk for p in punches if p.pk in seen or p in legacy],
        "items": items,
        "requests": [
            {
                "id": r.pk,
                "by": str(r.reviewed_by) if r.reviewed_by_id else "-",
                "at": (
                    django_timezone.localtime(r.reviewed_at).strftime("%d %b %Y %H:%M")
                    if r.reviewed_at
                    else ""
                ),
                "reason": r.reason,
                "summary": r.change_summary(),
            }
            for r in approved
        ],
        "last_by": items[-1]["by"] if items else "",
    }


def _punch_timeline(
    request,
    employee,
    day,
    focus,
    changed=False,
    attendance=None,
    request_mode=False,
    fix=None,
    reviewer=False,
):
    """
    Render the day's punches of one employee in the draggable timeline editor. For an attendance, the punches its
    activity was paired from (its whole shift window) are shown and the editor offers to validate it. In request
    mode the editor is the employee's own: nothing is changed, the edits are sent to a manager as a request. With
    ``fix`` (a request) the editor opens with its changes already drawn: the employee may edit them while it waits,
    and a ``reviewer`` may correct them and approve, which saves the punches as they stand on the timeline.
    """
    # a validated or approved day is only corrected through a request: the editor shows it but does not save to it
    locked = (
        not (request_mode or reviewer)
        and Attendance.objects.filter(
            employee_id=employee, attendance_date=day, punch_locked=True
        ).exists()
    )
    from attendance.methods.punch_fix_summary import day_punches

    punches = list(
        day_punches(employee, day).select_related("device")
    )  # the same punches Bulk Resolve, the details and the request figures read
    from attendance.methods.shift_window import window_anchors, window_layout

    can_delete = holds_permission_on(
        request.user, "attendance.delete_punchlog", employee
    )
    shown = [p.punch_time for p in punches] + [
        django_timezone.make_aware(datetime.combine(day, datetime.min.time())),
        django_timezone.make_aware(
            datetime.combine(day + timedelta(days=1), datetime.min.time())
        ),
    ]
    try:
        found, groups = window_layout(employee, shown)
        cuts = [c.strftime("%Y-%m-%dT%H:%M:%S") for c in found]
    except Exception:  # the preview then pairs the day as one run
        cuts, groups = [], []
    anchor = next(
        (p for p in punches if django_timezone.localtime(p.punch_time).date() == day),
        None,
    )
    handed = [p for p in punches if p.assigned_day]
    try:  # the editor groups a punch handed to a day with that day's window
        anchors = (
            {
                p.pk: a.strftime("%Y-%m-%dT%H:%M:%S")
                for p, a in zip(
                    handed,
                    window_anchors(
                        employee, [(p.punch_time, p.assigned_day) for p in handed]
                    ),
                )
            }
            if handed
            else {}
        )
    except Exception:
        anchors = {}
    from attendance.views.punch_fix import can_review, multi_range

    span = multi_range(request) if request_mode and fix is None else None
    for_other = request_mode and employee.pk != request.user.employee_get.pk
    if span:
        tail = f"&from={span[0].isoformat()}&till={span[-1].isoformat()}" + (
            f"&employee={employee.pk}" if for_other else ""
        )
        ribbon = _day_ribbon(
            employee,
            span[-1],
            day,
            link=lambda d: request_day_link(d) + tail,
            count=len(span),
        )
        ribbon["days"] = [
            d for d in ribbon["days"] if d["date"] in {x.isoformat() for x in span}
        ]
        ribbon["older"] = ribbon["newer"] = False
    else:
        ribbon = _day_ribbon(
            employee,
            max(day, min(day + timedelta(days=3), django_timezone.localdate())),
            day,
            link=request_day_link if request_mode else None,
        )
    override = _manual_override(employee, day, punches)
    manual_ids = set(override.pop("manual_ids"))
    data = {
        "override": override,
        "url": (
            (
                reverse("punch-fix-review", args=[fix.pk])
                if fix is not None
                else reverse("punch-fix-request")
                + (f"?employee={employee.pk}" if for_other else "")
            )
            if (request_mode or reviewer)
            else (
                reverse("punch-fix-request")
                if request_mode
                else (
                    reverse("attendance-regularize", args=[attendance.pk])
                    if attendance is not None
                    else (
                        reverse("punch-log-resolve", args=[anchor.pk]) if anchor else ""
                    )
                )
            )
        ),
        "mode": "review" if reviewer else "request" if request_mode else "",
        "fix": (
            {
                "id": fix.pk,
                "reason": fix.reason,
                "who": str(fix.employee_id),
                "count": fix.change_count,
            }
            if fix is not None
            else None
        ),
        "staged": list(fix.changes) if fix is not None else [],
        "day": day.isoformat(),
        "multi": {"days": [d.isoformat() for d in span]} if span else None,
        "focus": focus,
        "locked": locked,
        "seal": day_seal(employee, day),
        "can_add": attendance is not None
        or request_mode
        or reviewer
        or holds_permission_on(request.user, "attendance.add_punchlog", employee),
        "can_save": bool(
            request_mode
            and fix is None
            and not span
            and can_review(request.user, employee)
        ),  # whoever approves requests may also save the edits straight to the punches
        "fix_url": reverse("punch-fix-request")
        + f"?employee={employee.pk}",  # where the edits of a locked day are sent as a request
        "validate": (
            reverse("validate-this-attendance", args=[attendance.pk])
            if attendance is not None
            else ""
        ),
        "validated": bool(
            attendance
            and attendance.attendance_validated
            and attendance.attendance_clock_out is not None
        ),
        "open": bool(attendance and attendance.attendance_clock_out is None),
        "problems": attendance.punch_problems() if attendance is not None else 0,
        "cuts": cuts,
        "groups": groups,
        "ribbon": ribbon,
        "ribbon_url": (
            reverse("punch-fix-days")
            if request_mode
            else reverse("attendance-regularize-days", args=[employee.pk])
        ),
        "after": bool(punches)
        and PunchLog.objects.filter(
            employee_id=employee, punch_time__gt=punches[-1].punch_time
        ).exists(),
        "punches": [
            {
                "id": p.pk,
                "code": p.punch_code,
                "time": django_timezone.localtime(p.punch_time).strftime(
                    "%Y-%m-%dT%H:%M:%S"
                ),
                "source": p.get_source_display(),
                "device": p.device.name if p.device_id else "",
                "added": p.source == "import",
                "manual": p.pk in manual_ids,
                "can_remove": can_delete
                or added_by_hand(p)
                or request_mode
                or reviewer,
                "status": p.pair_status,
                "day": p.assigned_day.isoformat() if p.assigned_day else "",
                "group_at": anchors.get(p.pk, ""),
            }
            for p in punches
        ],
        "join": _join_candidates(employee, punches, day),
    }
    context = {
        "employee": employee,
        "day": day,
        "data": data,
        "changed": changed,
        "attendance": attendance,
        "request_mode": request_mode,
        "review_mode": reviewer,
        "fix": fix,
    }
    return render(request, "cbv/attendance_activity/punch_resolve_form.html", context)


def added_by_hand(punch):
    """Whether somebody added the punch in an editor; an imported or an earlier record has the same source."""
    return (
        punch.source == "import"
        and PunchChange.objects.filter(punch=punch, kind=PunchChange.ADDED).exists()
    )


class LockedDay(ValueError):
    """The edit changes the punches of a day that was approved; only a fix request does that."""


def has_happened(when):
    """Whether a time typed in an editor (naive wall clock) is not in the future."""
    return django_timezone.make_aware(when) <= django_timezone.now()


def days_of(employee, punches):
    """The attendance day of each punch, by id: the one chosen by hand, the one it was paired on, else its shift window's."""
    from attendance.methods.shift_window import attendance_day

    return {
        punch.pk: punch.assigned_day
        or getattr(punch.activity, "attendance_date", None)
        or attendance_day(employee, punch.punch_time)
        for punch in punches.select_related("activity")
    }


def locked_days_of(employee, ops):
    """
    The approved days these edits would change: the day a punch is on now, the day its new time falls on, and the
    day it is handed to.
    """
    from attendance.methods.shift_window import attendance_day

    locked = set(
        Attendance._base_manager.filter(
            employee_id=employee, punch_locked=True
        ).values_list("attendance_date", flat=True)
    )
    if not locked:
        return set()
    named = PunchLog.objects.filter(
        employee_id=employee, pk__in=[int(o["id"]) for o in ops if o.get("id")]
    )
    touched = set(days_of(employee, named).values())
    for op in ops:
        if op.get("day"):
            touched.add(datetime.strptime(op["day"], "%Y-%m-%d").date())
        if op.get("op") not in ("delete", "assign") and op.get("time"):
            when = datetime.strptime(op["time"], "%Y-%m-%dT%H:%M:%S")
            touched.add(attendance_day(employee, when))
    return touched & locked


def _apply_punch_batch(
    request,
    employee,
    ops,
    trusted=False,
    approved=False,
    fix=None,
    batch="",
    reopen=(),
):
    """
    Apply the edits staged in the timeline editor: update, delete and add. Returns how many were applied.
    ``trusted`` lets whoever may change the attendance add a punch to regularize it; ``approved`` marks edits a
    manager approved as a request, which may remove any punch. Without it an edit of a locked day outside
    ``reopen`` raises LockedDay.
    """
    from django.db import transaction

    if any(op.get("op") not in {"add", "update", "delete", "assign"} for op in ops):
        raise ValueError
    via = "request" if approved else ("bulk" if batch else "editor")
    ids = [int(o["id"]) for o in ops if o.get("id")]
    existing = {
        p.pk: p for p in PunchLog.objects.filter(pk__in=ids, employee_id=employee)
    }
    if not approved and locked_days_of(employee, ops) - set(reopen):
        raise LockedDay
    applied = 0
    with transaction.atomic():
        for op in ops:
            kind = op.get("op")
            if kind == "delete":
                punch = existing.get(int(op.get("id") or 0))
                if punch is None:
                    continue
                if not (
                    approved
                    or holds_permission_on(
                        request.user, "attendance.delete_punchlog", employee
                    )
                    or added_by_hand(punch)
                ):
                    raise PermissionError
                row = punch.activity
                punch.archive(request.user)
                PunchChange.note(
                    employee,
                    PunchChange.REMOVED,
                    punch,
                    via=via,
                    request=fix,
                    batch=batch,
                )
                if row is not None and not row.punch_logs.exists():
                    row.delete()
                applied += 1
                continue
            if kind == "assign":
                punch = existing.get(int(op.get("id") or 0))
                if punch is None:
                    continue
                day = (
                    datetime.strptime(op["day"], "%Y-%m-%d").date()
                    if op.get("day")
                    else None
                )
                if (
                    day
                    and abs(
                        (day - django_timezone.localtime(punch.punch_time).date()).days
                    )
                    > 1
                ):
                    raise ValueError  # a punch belongs to its own day, the one before or the one after
                PunchLog.objects.filter(pk=punch.pk).update(assigned_day=day)
                applied += 1
                continue
            code = int(op["code"])
            typed = datetime.strptime(op["time"], "%Y-%m-%dT%H:%M:%S")
            when = django_timezone.make_aware(typed)
            if code not in (PunchLog.IN, PunchLog.OUT):
                raise ValueError
            if not has_happened(typed):
                raise ValueError  # nobody was there yet
            if kind == "add":
                if not (
                    trusted
                    or holds_permission_on(
                        request.user, "attendance.add_punchlog", employee
                    )
                ):
                    raise PermissionError
                made = PunchLog.record(employee, when, code, source="import")
                PunchChange.note(
                    employee, PunchChange.ADDED, made, via=via, request=fix, batch=batch
                )
            else:
                punch = existing.get(int(op.get("id") or 0))
                if punch is None:
                    continue
                was = (punch.punch_code, punch.punch_time)
                if (when, code) != (
                    punch.punch_time,
                    punch.punch_code,
                ) and punch.source == "biometric":
                    punch.archive_original(
                        request.user
                    )  # the device still holds the original: a fetch must not add it back
                if when != punch.punch_time:
                    punch.assigned_day = (
                        None  # moved in time: the shift window decides its day again
                    )
                punch.punch_code, punch.punch_time = code, when
                punch.save()
                if (code, when) != was:
                    PunchChange.note(
                        employee,
                        PunchChange.CHANGED,
                        punch,
                        was=was,
                        via=via,
                        request=fix,
                        batch=batch,
                    )
            applied += 1
    return applied


@login_required
@permission_required("attendance.change_punchlog")
@require_http_methods(["GET", "POST"])
def punch_log_resolve(request, pk):
    """
    Show the day of a punch that has no pair as a timeline, and correct any punch on it: switch its direction,
    change its time or remove it. The employee's punches are paired again after each change.
    """
    from attendance.methods.punch_pairing import pair_employee

    own = PunchLog.objects.filter(employee_id__employee_user_id=request.user)
    team = filtersubordinates(
        request, PunchLog.objects.all(), "attendance.view_attendanceactivity"
    )
    punch = get_object_or_404((team | own).distinct(), pk=pk)
    employee = punch.employee_id
    day = django_timezone.localtime(punch.punch_time).date()
    focus = punch.pk
    if decisions.own_record(request.user, employee) or not holds_permission_on(
        request.user, "attendance.change_punchlog", employee
    ):
        # the own punches are corrected through a request that somebody else answers
        messages.error(
            request,
            (
                _("Send A Fix Request To Correct Your Own Punches.")
                if decisions.own_record(request.user, employee)
                else _("You don't have permission to change these punches.")
            ),
        )
        return HttpResponse(
            "<script>$('#genericModal').removeClass('oh-modal--show'); $('#reloadMessagesButton').click();</script>"
        )
    if request.method == "GET":
        return _punch_timeline(request, employee, day, focus)
    decisions.regularise(request.user, employee)

    try:
        focus = int(request.POST.get("focus") or focus)
    except ValueError:
        pass
    action = request.POST.get("action")
    edit = {"id": punch.pk}
    if action in ("add", "save"):
        edit = {"op": "add", "time": request.POST.get("punch_time", "")}
        if action == "save":
            edit = {**edit, "op": "update", "id": punch.pk}
    try:  # the punch may belong to the night shift of the day before, and a new time to another day
        refused = bool(locked_days_of(employee, [edit]))
    except ValueError:  # no valid time: said below
        refused = False
    if (
        refused
        or Attendance.objects.filter(
            employee_id=employee, attendance_date=day, punch_locked=True
        ).exists()
    ):
        messages.error(
            request,
            _("This Attendance Is Approved, Corrections Go Through A Fix Request."),
        )
        return _punch_timeline(request, employee, day, focus)
    if action == "batch":
        try:
            ops = json.loads(request.POST.get("ops", "[]"))
            applied = _apply_punch_batch(request, employee, ops)
        except PermissionError:
            return HttpResponse(status=403)
        except LockedDay:
            messages.error(
                request,
                _("This Attendance Is Approved, Corrections Go Through A Fix Request."),
            )
            return _punch_timeline(request, employee, day, focus)
        except (ValueError, KeyError, TypeError):
            messages.error(request, _("Enter A Valid Punch And Time."))
            return _punch_timeline(request, employee, day, focus, changed=True)
        counts = pair_employee(employee)
        text = _("{n} Changes Saved.").format(n=applied)
        if counts["conflict"] or counts["unpaired"]:
            messages.warning(
                request,
                _("{text} {n} Punches Still Need Attention.").format(
                    text=text, n=counts["conflict"] + counts["unpaired"]
                ),
            )
        else:
            messages.success(
                request, _("{text} The Punches Are Paired.").format(text=text)
            )
        return _punch_timeline(request, employee, day, focus, changed=True)
    if action == "delete":
        # a punch added by hand can be taken back by anyone who may edit punches
        if not (
            holds_permission_on(request.user, "attendance.delete_punchlog", employee)
            or added_by_hand(punch)
        ):
            return HttpResponse(status=403)
        row = (
            punch.activity
        )  # the stray punch's own activity row would be left behind otherwise
        punch.archive(request.user)
        PunchChange.note(employee, PunchChange.REMOVED, punch)
        if row is not None and not row.punch_logs.exists():
            row.delete()
        text = _("Punch Removed.")
    elif action == "add":
        if not holds_permission_on(request.user, "attendance.add_punchlog", employee):
            return HttpResponse(status=403)
        try:
            code = int(request.POST.get("punch_code"))
            when = datetime.strptime(
                request.POST.get("punch_time", ""), "%Y-%m-%dT%H:%M:%S"
            )
        except (TypeError, ValueError):
            messages.error(request, _("Enter A Valid Punch And Time."))
            return _punch_timeline(request, employee, day, focus, changed=True)
        if code not in (PunchLog.IN, PunchLog.OUT) or not has_happened(when):
            return HttpResponseBadRequest()
        made = PunchLog.record(
            employee, django_timezone.make_aware(when), code, source="import"
        )
        PunchChange.note(employee, PunchChange.ADDED, made)
        text = _("Punch Added.")
    elif action == "flip":
        was = (punch.punch_code, punch.punch_time)
        punch.punch_code = (
            PunchLog.OUT if punch.punch_code == PunchLog.IN else PunchLog.IN
        )
        punch.save()
        PunchChange.note(employee, PunchChange.CHANGED, punch, was=was)
        text = _("Punch Changed To {name}.").format(name=punch.get_punch_code_display())
    elif action != "save":
        return HttpResponseBadRequest()
    else:
        try:
            code = int(request.POST.get("punch_code", punch.punch_code))
            when = datetime.strptime(
                request.POST.get("punch_time", ""), "%Y-%m-%dT%H:%M:%S"
            )
        except (TypeError, ValueError):
            messages.error(request, _("Enter A Valid Punch And Time."))
            return _punch_timeline(request, employee, day, focus, changed=True)
        if code not in (PunchLog.IN, PunchLog.OUT) or not has_happened(when):
            return HttpResponseBadRequest()
        was = (punch.punch_code, punch.punch_time)
        punch.punch_code = code
        punch.punch_time = django_timezone.make_aware(when)
        punch.save()
        if (punch.punch_code, punch.punch_time) != was:
            PunchChange.note(employee, PunchChange.CHANGED, punch, was=was)
        text = _("Punch Updated.")
    counts = pair_employee(employee)
    if counts["conflict"] or counts["unpaired"]:
        messages.warning(
            request,
            _("{text} {n} Punches Still Need Attention.").format(
                text=text, n=counts["conflict"] + counts["unpaired"]
            ),
        )
    else:
        messages.success(request, _("{text} The Punches Are Paired.").format(text=text))
    return _punch_timeline(request, employee, day, focus, changed=True)


@login_required
@manager_can_enter("attendance.change_attendance")
@require_http_methods(["GET", "POST"])
def attendance_regularize(request, pk):
    """
    Open an attendance in the punch timeline to validate it as it is, or to regularize it first: move, add or remove
    punches and save, which pairs them again and brings the attendance in line. The rules of Validate apply: not
    your own attendance, and a manager only for their own team.
    """
    from attendance.methods.punch_pairing import pair_employee

    attendance = get_object_or_404(Attendance, pk=pk)
    employee = attendance.employee_id
    refused = None
    if decisions.own_record(request.user, employee):
        refused = _("You cannot validate your own attendance.")
    elif not can_review(request.user, employee):
        refused = _("You don't have permission to validate this attendance.")
    if refused:
        messages.error(request, refused)
        return HttpResponse(
            "<script>$('#genericModal').removeClass('oh-modal--show'); $('#reloadMessagesButton').click();</script>"
        )
    day = attendance.attendance_date
    if request.method == "GET":
        return _punch_timeline(request, employee, day, 0, attendance=attendance)
    if request.POST.get("action") != "batch":
        return HttpResponseBadRequest()
    if attendance.punch_locked:
        messages.error(
            request,
            _("This Attendance Is Approved, Corrections Go Through A Fix Request."),
        )
        return _punch_timeline(request, employee, day, 0, attendance=attendance)
    try:
        focus = int(request.POST.get("focus") or 0)
        ops = json.loads(request.POST.get("ops", "[]"))
        from attendance.methods.punch_fix_summary import summarize

        handed = any(
            op.get("op") == "assign" for op in ops
        )  # a punch handed to another day is judged by both days once they are paired
        if (
            not handed and summarize(employee, day, ops)["conflicts"]
        ):  # a day settled by hand is never saved in conflict
            messages.error(
                request, _("The Punches Still Conflict, Resolve Them Before Saving.")
            )
            return _punch_timeline(request, employee, day, 0, attendance=attendance)
        decisions.regularise(request.user, employee)
        applied = _apply_punch_batch(request, employee, ops, trusted=True)
    except (PermissionError, decisions.Refused):
        return HttpResponse(status=403)
    except LockedDay:
        messages.error(
            request,
            _("The Day Beside It Is Approved, Corrections Go Through A Fix Request."),
        )
        return _punch_timeline(request, employee, day, 0, attendance=attendance)
    except (ValueError, KeyError, TypeError):
        messages.error(request, _("Enter A Valid Punch And Time."))
        return _punch_timeline(
            request, employee, day, 0, changed=True, attendance=attendance
        )
    # a punch handed to a neighbouring day is paired from the day before this one
    given = [
        datetime.strptime(o["day"], "%Y-%m-%d").date()
        for o in ops
        if o.get("op") == "assign" and o.get("day")
    ]
    reach = min([day - timedelta(days=1)] + given) if given else day
    start = django_timezone.make_aware(datetime.combine(reach, datetime.min.time()))
    counts = pair_employee(employee, since=start, attendance=True)
    # a day settled by hand and validated is kept from the devices: only a request or another edit changes it again
    Attendance.objects.filter(pk=attendance.pk, attendance_validated=True).update(
        punch_locked=True
    )
    attendance.refresh_from_db()
    text = _("{n} Changes Saved.").format(n=applied)
    if counts["conflict"] or counts["unpaired"]:
        messages.warning(
            request,
            _("{text} {n} Punches Still Need Attention.").format(
                text=text, n=counts["conflict"] + counts["unpaired"]
            ),
        )
    else:
        messages.success(
            request, _("{text} The Attendance Is Updated.").format(text=text)
        )
    return _punch_timeline(
        request, employee, day, focus, changed=True, attendance=attendance
    )


@login_required
@permission_required("attendance.add_attendanceactivity")
@require_http_methods(["POST"])
def punch_log_compute_activity(request):
    """Pair the individual punches into attendance activity: the selected punches' employees, or everyone listed."""
    from attendance.methods.punch_pairing import compute_activity

    queryset = PunchLog.objects.all()
    own = queryset.filter(employee_id__employee_user_id=request.user)
    team = filtersubordinates(request, queryset, "attendance.view_attendanceactivity")
    visible = (team | own).distinct()
    try:
        ids = [int(i) for i in json.loads(request.POST.get("ids", "[]"))]
    except (ValueError, TypeError):
        ids = []
    if ids:
        visible = visible.filter(id__in=ids)
    employees = set(visible.values_list("employee_id", flat=True))
    if request.POST.get("preview"):
        # what the computation would do, shown before it is applied; nothing is kept
        from attendance.methods.punch_pairing import dry_run
        from attendance.methods.punch_report import render_summary

        counts, report = dry_run(lambda: compute_activity(employees))
        html, changed = render_summary(report, counts)
        return JsonResponse(
            {
                "html": html,
                "changed": changed,
                "title": (
                    _("Review Before Computing") if changed else _("Nothing To Change")
                ),
                "confirm": _("Confirm And Compute"),
                "cancel": _("Cancel"),
                "close": _("Close"),
                "waiting": _("Computing"),
            }
        )
    counts = compute_activity(employees)
    text = _(
        "{paired} Punches Paired, {open} Open, {conflict} In Conflict, {unpaired} Without A Pair."
    ).format(**counts)
    if counts.get("stale"):
        text += " " + _("{n} Stale Attendance Removed.").format(n=counts["stale"])
    if counts["conflict"]:
        messages.warning(request, text)
    else:
        messages.success(request, text)
    return HttpResponse("<script>$('#reloadMessagesButton').click()</script>")


def process_activity_dicts(activity_dicts):
    from attendance.views.clock_in_out import clock_in, clock_out

    if not activity_dicts:
        return []

    sorted_activity_dicts = sort_activity_dicts(activity_dicts)
    error_dicts = []  # List to store dictionaries with errors

    for activity in sorted_activity_dicts:
        badge_id = activity.get("Badge ID")
        if not badge_id:
            activity["Error 1"] = "Please add the Badge ID column in the Excel sheet."
            error_dicts.append(activity)
            continue

        employee = Employee.objects.filter(badge_id=badge_id).first()
        if not employee:
            activity["Error 2"] = "Invalid Badge ID"
            error_dicts.append(activity)
            continue

        check_in_date = parse_date(activity["In Date"], "Error 4", activity)
        check_out_date = parse_date(activity["Out Date"], "Error 5", activity)
        check_in_time = (
            parse_time(activity["Check In"])
            if not pd.isna(activity["Check In"])
            else None
        )
        check_out_time = (
            parse_time(activity["Check Out"])
            if not pd.isna(activity["Check Out"])
            else None
        )

        if any(key.startswith("Error") for key in activity.keys()):
            error_dicts.append(activity)
            continue

        if check_in_time:
            try:
                clock_in(
                    Request(
                        user=employee.employee_user_id,
                        date=check_in_date,
                        time=check_in_time,
                        datetime=django_timezone.make_aware(
                            datetime.combine(check_in_date, check_in_time)
                        ),
                        source="import",
                    )
                )
            except Exception as e:
                activity["Error 6"] = f"Got an error in import clock in {e}"
                error_dicts.append(activity)

        if check_out_time and check_out_date:
            try:
                clock_out(
                    Request(
                        user=employee.employee_user_id,
                        date=check_out_date,
                        time=check_out_time,
                        datetime=django_timezone.make_aware(
                            datetime.combine(check_out_date, check_out_time)
                        ),
                        source="import",
                    )
                )
            except Exception as e:
                activity["Error 7"] = f"Got an error in import clock out {e}"
                error_dicts.append(activity)

    return error_dicts


@login_required
@hx_request_required
@permission_required("attendance.add_attendanceactivity")
def attendance_activity_import(request):
    if request.method == "POST":
        file = request.FILES["activity_import"]
        try:
            data_frame = read_sheet(file, is_csv=False)
        except UploadRefused as refused:
            return HorillaRedirect(request, message=str(refused))
        activity_dicts = data_frame.to_dict("records")
        if activity_dicts:
            import_error_dicts = process_activity_dicts(activity_dicts)
            path_info = (
                keep_error_sheet(
                    request.user, pd.DataFrame(import_error_dicts), "ImportError.xlsx"
                )
                if import_error_dicts
                else None
            )
            created_activity_count = len(activity_dicts) - len(import_error_dicts)
            context = {
                "created_count": created_activity_count,
                "error_count": len(import_error_dicts),
                "model": _("Check-in / Check-out Log"),
                "path_info": path_info,
            }
            html = render_to_string("import_popup.html", context)
            messages.success(request, _("Attendance activity imported successfully"))
            return HttpResponse(html)
    return render(request, "attendance/attendance_activity/import_activity.html")


@login_required
@permission_required("attendance.add_attendanceactivity")
@require_http_methods(["GET"])
def attendance_activity_import_excel(request):
    if request.method == "GET":
        data_frame = import_template_frame("attendance_activity")
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = 'attachment; filename="activity_excel.xlsx"'
        write_import_xlsx(data_frame, response)
        return response


@login_required
@permission_required("attendance.change_attendanceactivity")
def attendance_activity_export(request):
    if request.META.get("HTTP_HX_REQUEST") == "true":
        export_form = AttendanceActivityExportForm()
        context = {
            "export_form": export_form,
            "export": AttendanceActivityFilter(
                queryset=AttendanceActivity.objects.all()
            ),
        }
        return render(
            request,
            "attendance/attendance_activity/export_filter.html",
            context=context,
        )
    return export_data(
        request=request,
        model=AttendanceActivity,
        filter_class=AttendanceActivityFilter,
        form_class=AttendanceActivityExportForm,
        file_name="Attendance_activity",
    )


@login_required
@hx_request_required
def on_time_view(request):
    """
    This method render template to view all on come early out entries
    """
    total_attendances = AttendanceFilters(
        request.GET,
        queryset=filtersubordinates(
            request, Attendance.objects.all(), "attendance.view_attendance"
        ),
    ).qs
    ids_to_exclude = AttendanceLateComeEarlyOut.objects.filter(
        attendance_id__in=total_attendances.values_list("id", flat=True),
        type="late_come",
    ).values_list("attendance_id", flat=True)
    # Filter out late-come attendances
    total_attendances = total_attendances.exclude(id__in=ids_to_exclude)

    paginator = Paginator(total_attendances, 50)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "attendances": page_obj.object_list,
    }
    return render(
        request, "attendance/attendance/attendance_on_time.html", context=context
    )


@login_required
@install_required
def late_come_early_out_view(request):
    """
    This method render template to view all late come early out entries
    """
    filter_obj = LateComeEarlyOutFilter(request.GET)
    if filter_obj.qs.exists():
        template = "attendance/late_come_early_out/reports.html"
    else:
        template = "attendance/late_come_early_out/reports_empty.html"
    self_reports = filter_obj.qs.filter(employee_id__employee_user_id=request.user)
    reports = filtersubordinates(
        request, filter_obj.qs, "attendance.view_attendancelatecomeearlyout"
    )

    reports = reports | self_reports
    reports = reports.distinct()
    late_in_early_out_ids = json.dumps(
        [instance.id for instance in paginator_qry(reports, None)]
    )
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(AttendanceLateComeEarlyOut, data_dict)
    return render(
        request,
        template,
        {
            "data": paginator_qry(reports, request.GET.get("page")),
            "f": filter_obj,
            "gp_fields": LateComeEarlyOutReGroup.fields,
            "filter_dict": data_dict,
            "late_in_early_out_ids": late_in_early_out_ids,
        },
    )


@login_required
@hx_request_required
def late_in_early_out_single_view(request, obj_id):
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()
    late_in_early_out = AttendanceLateComeEarlyOut.objects.filter(id=obj_id).first()
    instance_ids_json = request.GET["instances_ids"]
    instance_ids = json.loads(instance_ids_json) if instance_ids_json else []
    previous_instance, next_instance = closest_numbers(instance_ids, obj_id)
    context = {
        "late_in_early_out": late_in_early_out,
        "previous_instance": previous_instance,
        "next_instance": next_instance,
        "instance_ids_json": instance_ids_json,
        "pd": previous_data,
    }
    return render(
        request, "attendance/late_come_early_out/single_report.html", context=context
    )


@login_required
@permission_required("attendance.delete_attendancelatecomeearlyout")
@hx_request_required
@require_http_methods(["POST"])
def late_come_early_out_delete(request, obj_id):
    """
    This method is used to delete the late come early out instance
    args:
        obj_id : late come early out instance id
    """
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()
    try:
        AttendanceLateComeEarlyOut.objects.get(id=obj_id).delete()
        messages.success(request, _("Late-in early-out deleted"))
    except AttendanceLateComeEarlyOut.DoesNotExist:
        messages.error(request, _("Late-in early-out does not exists.."))
    except ProtectedError:
        messages.error(request, _("You cannot delete this Late-in early-out"))
    if not request.GET.get("instances_ids"):
        return redirect(f"/attendance/late-come-early-out-search?{previous_data}")
    else:
        instances_ids = request.GET.get("instances_ids")
        instances_list = json.loads(instances_ids)
        if obj_id in instances_list:
            instances_list.remove(obj_id)
        previous_instance, next_instance = closest_numbers(
            json.loads(instances_ids), obj_id
        )
        return redirect(
            f"/attendance/late-in-early-out-single-view/{next_instance}/?{previous_data}&instance_ids={instances_list}&deleted=true"
        )


@login_required
@permission_required("attendance.delete_attendancelatecomeearlyout")
@require_http_methods(["POST"])
def late_come_early_out_bulk_delete(request):
    """
    This method is used to delete bulk of attendances
    """
    ids = parse_id_list(request.POST.get("ids"))
    del_ids = []
    for attendance_id in ids:
        try:
            late_come = AttendanceLateComeEarlyOut.objects.get(id=attendance_id)
            late_come.delete()
            del_ids.append(late_come)
        except (AttendanceLateComeEarlyOut.DoesNotExist, OverflowError, ValueError):
            messages.error(request, _("Attendance not found."))
    messages.success(request, _("{} Late-in early-out deleted.".format(len(del_ids))))
    return JsonResponse({"message": "Success"})


@login_required
@permission_required("attendance.change_attendancelatecomeearlyout")
def late_come_early_out_export(request):
    """
    Export late come early out data to an Excel file.
    This view function takes a GET request and exports attendance late come early out data into an Excel file.
    The exported Excel file will include the selected fields from the AttendanceLateComeEarlyOut model.
    """
    if request.META.get("HTTP_HX_REQUEST") == "true":
        context = {
            "export": LateComeEarlyOutFilter(
                queryset=AttendanceLateComeEarlyOut.objects.all()
            ),
            "export_form": LateComeEarlyOutExportForm(),
        }

        return render(
            request,
            "attendance/late_come_early_out/export_filter.html",
            context=context,
        )
    return export_data(
        request=request,
        model=AttendanceLateComeEarlyOut,
        filter_class=LateComeEarlyOutFilter,
        form_class=LateComeEarlyOutExportForm,
        file_name="Late_come_",
    )


@login_required
@permission_required("attendance.change_attendancevalidationcondition")
@require_http_methods(["POST"])
def validation_condition_delete(request, obj_id):
    """
    This method is used to delete created validation condition
    args:
        obj_id  : validation condition id
    """
    try:
        AttendanceValidationCondition.objects.get(id=obj_id).delete()
        messages.success(request, _("validation condition deleted."))
    except AttendanceValidationCondition.DoesNotExist:
        messages.error(request, _("validation condition Does not exists.."))
    except ProtectedError:
        messages.error(request, _("You cannot delete this validation condition."))
    return redirect("/attendance/validation-condition-view")


def _may_act_on_attendance(request, attendance):
    """
    True when the caller may validate or approve this attendance record.

    ``manager_can_enter`` admits anyone who manages *any* employee, so a route
    that acts on a client-named record must also check that the caller is the
    reporting manager of that record's employee, unless they hold the
    ``attendance.change_attendance`` permission.
    """
    user = request.user
    return (
        user.is_superuser
        or holds_permission_on(user, "attendance.change_attendance", attendance)
        or is_reportingmanger(request, attendance)
    )


@login_required
@require_http_methods(["POST"])
@manager_can_enter("attendance.change_attendance")
def validate_bulk_attendance(request):
    """
    This method is used to validate a bulk of attendances.
    """
    ids = parse_id_list(request.POST.get("ids"))
    validate_req_count = 0
    success_messages = []
    error_messages = []
    filtered_ids = []

    for obj_id in ids:
        try:
            attendance = Attendance.objects.get(id=obj_id)
            if attendance.employee_id.id != request.user.employee_get.id and (
                _may_act_on_attendance(request, attendance)
            ):
                filtered_ids.append(obj_id)
        except Attendance.DoesNotExist:
            error_messages.append(_("Attendance not found"))
        except (OverflowError, ValueError):
            error_messages.append(_("Invalid attendance ID"))

    if request.user.is_superuser:
        filtered_ids = ids

    for obj_id in filtered_ids:
        try:
            attendance = Attendance.objects.get(id=obj_id)

            if attendance.is_validate_request:
                error_messages.append(
                    _(
                        "Pending attendance update request for {}'s attendance on {}!"
                    ).format(attendance.employee_id, attendance.attendance_date)
                )
                continue
            if (
                attendance.attendance_clock_out is None
            ):  # still open: nothing to validate until it is paired
                error_messages.append(
                    _("{}'s attendance on {} has no check-out yet.").format(
                        attendance.employee_id, attendance.attendance_date
                    )
                )
                continue
            if attendance.punch_problems():
                error_messages.append(
                    _("{}'s attendance on {} has conflicting punches.").format(
                        attendance.employee_id, attendance.attendance_date
                    )
                )
                continue

            attendance = decisions.validate(request.user, attendance)
            validate_req_count += 1

            # Send notification
            notify.send(
                request.user.employee_get,
                recipient=attendance.employee_id.employee_user_id,
                verb=gettext_noop(
                    "Your attendance for the date %(attendance_date)s is validated"
                ),
                verb_params={"attendance_date": str(attendance.attendance_date)},
                redirect=reverse("view-my-attendance") + f"?id={attendance.id}",
                icon="checkmark",
            )

        except decisions.Refused as refused:
            error_messages.append(refused.message)
        except Attendance.DoesNotExist:
            error_messages.append(_("Attendance not found"))
        except (OverflowError, ValueError):
            error_messages.append(_("Invalid attendance ID"))

    # Handle messages
    if validate_req_count > 0:
        messages.success(
            request, _("{} Attendances validated.").format(validate_req_count)
        )
    for msg in success_messages + error_messages:
        if "Pending" in msg:
            messages.info(request, msg)
        else:
            messages.error(request, msg)

    # Everything selected that wasn't validated (missing, own record, pending
    # update request) counts as failed. The browser shows these counts in a
    # result dialog instead of the toasts above.
    failed = max(len(set(map(str, ids))) - validate_req_count, 0)
    return with_bulk_result(
        JsonResponse({"message": "success"}), validate_req_count, failed
    )


@login_required
@require_http_methods(["POST"])
@manager_can_enter("attendance.change_attendance")
def validate_this_attendance(request, obj_id):
    """
    This method is used to validate attendance
    args:
        id  : attendance id
    """
    try:
        attendance = Attendance.objects.get(id=obj_id)
        if not request.user.is_superuser:
            if attendance.employee_id.id == request.user.employee_get.id:
                messages.error(request, _("You cannot validate your own attendance."))
                return attendance_view_redirect(request)
            # manager_can_enter admits anyone who manages *any* employee, so
            # scope it here: without the permission the caller must be the
            # reporting manager of this record's employee.
            if not holds_permission_on(
                request.user, "attendance.change_attendance", attendance
            ):
                work_info = getattr(attendance.employee_id, "employee_work_info", None)
                manager_id = getattr(work_info, "reporting_manager_id_id", None)
                if manager_id != request.user.employee_get.id:
                    messages.error(
                        request,
                        _("You don't have permission to validate this attendance."),
                    )
                    return attendance_view_redirect(request)
        attendance = decisions.validate(request.user, attendance)
        urlencode = request.GET.urlencode()
        modified_url = f"/attendance/attendance-view/?{urlencode}"
        messages.success(
            request,
            (
                _("%(employee)s %(date)s Attendance validated.")
                % {
                    "employee": attendance.employee_id,
                    "date": attendance.attendance_date.strftime("%d %b %Y"),
                }
            ),
        )
        notify.send(
            request.user.employee_get,
            recipient=attendance.employee_id.employee_user_id,
            verb=gettext_noop(
                "Your attendance for the date %(attendance_date)s is validated"
            ),
            verb_params={"attendance_date": str(attendance.attendance_date)},
            redirect=reverse("view-my-attendance") + f"?id={attendance.id}",
            icon="checkmark",
        )
    except decisions.Refused as refused:
        messages.error(request, refused.message)
    except (Attendance.DoesNotExist, ValueError):
        messages.error(request, _("Attendance not found"))

    return attendance_view_redirect(request)


@login_required
@require_http_methods(["POST"])
def revalidate_this_attendance(request, obj_id):
    """
    This method is used to not validate the attendance.
    args:
        id  : attendance id
    """

    attendance = Attendance.find(obj_id)
    if not attendance:
        return HorillaRedirect(
            request, message=_("No Attendance found matching the query.")
        )

    if is_reportingmanger(request, attendance) or holds_permission_on(
        request.user, "attendance.change_attendance", attendance
    ):
        attendance.attendance_validated = False
        attendance.save()
        with contextlib.suppress(Exception):
            notify.send(
                request.user.employee_get,
                recipient=attendance.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                verb=gettext_noop(
                    "%(employee)s requested revalidation for %(attendance_date)s attendance"
                ),
                verb_params={
                    "employee": str(attendance.employee_id),
                    "attendance_date": str(attendance.attendance_date),
                },
                redirect=reverse("view-my-attendance") + f"?id={attendance.id}",
                icon="refresh",
            )
        return HorillaRedirect(request)
    return HttpResponse("You Cannot Request for others attendance")


@login_required
@manager_can_enter("attendance.change_attendance")
@require_http_methods(["POST"])
def approve_overtime(request, obj_id):
    """
    This method is used to approve attendance overtime
    args:
        obj_id  : attendance id
    """
    try:
        attendance = Attendance.objects.get(id=obj_id)
        if not request.user.is_superuser:
            if attendance.employee_id.id == request.user.employee_get.id:
                messages.error(request, _("You cannot approve your own overtime."))
                return attendance_view_redirect(request)
            if not _may_act_on_attendance(request, attendance):
                messages.error(
                    request,
                    _("You don't have permission to approve this overtime."),
                )
                return attendance_view_redirect(request)
        attendance = decisions.approve_overtime(request.user, attendance)
        urlencode = request.GET.urlencode()
        modified_url = f"/attendance/attendance-view/?{urlencode}"
        messages.success(
            request,
            _("%(employee)s's %(date)s overtime approved")
            % {
                "employee": attendance.employee_id,
                "date": attendance.attendance_date.strftime("%d %b %Y"),
            },
        )
        with contextlib.suppress(Exception):
            notify.send(
                request.user.employee_get,
                recipient=attendance.employee_id.employee_user_id,
                verb=gettext_noop(
                    "Your %(attendance_date)s's attendance overtime approved."
                ),
                verb_params={"attendance_date": str(attendance.attendance_date)},
                redirect=reverse("attendance-overtime-view") + f"?id={attendance.id}",
                icon="checkmark",
            )
    except decisions.Refused as refused:
        messages.error(request, refused.message)
    except (Attendance.DoesNotExist, OverflowError):
        messages.error(request, _("Attendance not found"))
    return attendance_view_redirect(request)


@login_required
@require_http_methods(["POST"])
@manager_can_enter("attendance.change_attendance")
def approve_bulk_overtime(request):
    """
    This method is used to approve bulk of attendance
    """
    ids = parse_id_list(request.POST.get("ids"))
    valid_ids = []
    for raw_id in ids:
        try:
            valid_ids.append(int(raw_id))
        except (TypeError, ValueError, OverflowError):
            messages.error(request, _("Attendance not found"))

    # One query for the whole selection rather than one per id.
    found = {
        attendance.id: attendance
        for attendance in Attendance.objects.filter(id__in=valid_ids).select_related(
            "employee_id", "employee_id__employee_user_id"
        )
    }
    for missing_id in set(valid_ids) - set(found):
        messages.error(request, _("Attendance not found"))

    candidates = []
    for attendance in found.values():
        # Superusers may approve their own overtime; everyone else may not.
        if (
            not request.user.is_superuser
            and attendance.employee_id.employee_user_id == request.user
        ):
            continue
        if not _may_act_on_attendance(request, attendance):
            continue
        candidates.append(attendance)

    try:
        otapprove_ids = decisions.approve_overtimes(request.user, candidates)
    except Exception:
        # Fall back to one-by-one so a single bad record can't stop the rest.
        logger.exception("Bulk overtime approval failed, approving one by one")
        otapprove_ids = []
        # Re-read: the failed attempt had already flagged the in-memory rows.
        fresh = Attendance.objects.filter(
            id__in=[attendance.pk for attendance in candidates]
        ).select_related("employee_id", "employee_id__employee_user_id")
        for attendance in fresh:
            try:
                attendance = decisions.approve_overtime(request.user, attendance)
            except decisions.Refused:
                continue
            except Exception:
                logger.exception(
                    "Overtime approval failed for attendance %s", attendance.pk
                )
                continue
            otapprove_ids.append(attendance)

    # Notifying each employee costs ~30ms apiece (and fails quietly when push
    # isn't configured), so send them in the background rather than making the
    # approver wait for hundreds of them.
    if otapprove_ids:
        sender = request.user.employee_get
        notifications = [
            (
                attendance.employee_id.employee_user_id,
                str(attendance.attendance_date),
                reverse("attendance-overtime-view") + f"?id={attendance.id}",
            )
            for attendance in otapprove_ids
        ]

        def send_overtime_notifications():
            try:
                for recipient, attendance_date, redirect_url in notifications:
                    with contextlib.suppress(Exception):
                        notify.send(
                            sender,
                            recipient=recipient,
                            verb=gettext_noop(
                                "Overtime approved for %(attendance_date)s's attendance"
                            ),
                            verb_params={"attendance_date": attendance_date},
                            redirect=redirect_url,
                            icon="checkmark",
                        )
            finally:
                connection.close()

        threading.Thread(target=send_overtime_notifications, daemon=True).start()
    if otapprove_ids:
        messages.success(request, _(" {} Overtime approved".format(len(otapprove_ids))))

    # Selected but not approved (missing, own record, already approved) = failed.
    # The browser shows these counts in a result dialog instead of the toasts.
    failed = max(len(set(map(str, ids))) - len(otapprove_ids), 0)
    return with_bulk_result(
        JsonResponse({"message": "Success"}), len(otapprove_ids), failed
    )


@login_required
@hx_request_required
# @manager_can_enter("attendance.change_attendance")
def attendance_add_to_batch(request):
    """
    This method is used to add attendance to a batch
    """
    batches = BatchAttendance.objects.all()
    ids = request.GET.getlist("ids")
    if request.method == "POST":
        ids = request.GET.get("ids")
        if not ids:
            messages.error(request, _("Something went wrong."))
            return HorillaRedirect(request)
        # Remove brackets and quotes, then split and convert to integers
        try:
            int_ids = [int(x.strip().strip("'")) for x in ids.strip("[]").split(",")]
        except ValueError:
            messages.error(request, _("Something went wrong."))
            return HorillaRedirect(request)
        # Only the attendances the caller may change: their own, their
        # reports', or any with the permission.
        int_ids = scoped_ids(
            request.user,
            Attendance,
            int_ids,
            "attendance.change_attendance",
            allow_self=True,
        )
        batch_id = request.POST.get("batch_attendance_id")
        if batch_id:
            batch = BatchAttendance.objects.filter(id=batch_id).first()
            for id in int_ids:
                try:
                    attendance_req = Attendance.objects.filter(id=id).first()
                    attendance_req.batch_attendance_id = batch
                    attendance_req.save()
                except Exception as e:
                    logger.error(e)
                    messages.error(request, _("Something went wrong."))
                    return HorillaRedirect(request)
            messages.success(request, _(f"Attendances added to {batch}."))
            return HorillaRedirect(request)
        else:
            messages.error(request, _("Something went wrong."))
            return HorillaRedirect(request)
    return render(
        request,
        "attendance/attendance/attendance_add_batch.html",
        {"batches": batches, "ids": ids},
    )


def _attendance_form_people(request, employees):
    """
    The part of ``employees`` an attendance form is about for this caller: the
    caller and the people who report to them, or everybody for those who may
    add or change attendance.
    """
    if holds_everywhere(
        request.user, *("attendance.add_attendance", "attendance.change_attendance")
    ):
        return employees
    return rows_or_own(
        request.user,
        employees,
        employees.filter(
            id__in=[
                *get_subordinate_employee_ids(request),
                request.user.employee_get.id,
            ]
        ),
        *("attendance.add_attendance", "attendance.change_attendance"),
    )


def _employees_of_request(request):
    """
    The employees named in the address of a form helper, without those the form
    does not offer this caller and without ids that do not exist.
    """
    ids = [value for value in request.GET.getlist("employee_id") if value.isdecimal()]
    if not ids:
        return Employee.objects.none()
    return _attendance_form_people(request, Employee.objects.filter(id__in=ids))


def _limit_employee_choices(request, form):
    """
    Offer in the employee field of an attendance form only the people the form
    is about for this caller.
    """
    field = form.fields["employee_id"]
    field.queryset = _attendance_form_people(request, field.queryset)
    return form


@login_required
@hx_request_required
def update_fields_based_shift(request):
    shift_id = request.GET.get("shift_id")
    hx_target = request.META.get("HTTP_HX_TARGET")

    employee_queryset = _employees_of_request(request)
    if hx_target in [
        "attendanceUpdate",
        "attendanceUpdateFormFields",
        "attendanceRequest",
        "attendanceRequestDiv",
        "attendanceFormFields",
    ]:
        employee_queryset = employee_queryset.first()
    elif not employee_queryset:
        employee_queryset = None
    attendance_date_str = request.GET.get("attendance_date")

    attendance_date = (
        datetime.strptime(attendance_date_str, "%Y-%m-%d").date()
        if attendance_date_str
        else datetime.today().date()
    )
    day = attendance_date.strftime("%A").lower()

    schedule_today = (
        EmployeeShiftSchedule.objects.filter(shift_id=shift_id, day__day=day).first()
        if shift_id
        else None
    )

    shift_start_time = schedule_today.start_time if schedule_today else ""
    shift_end_time = schedule_today.end_time if schedule_today else ""
    minimum_hour = _resolve_shift_minimum_hour(shift_id, schedule_today, "00:00")

    if schedule_today and shift_end_time < shift_start_time:
        attendance_clock_out_date = (attendance_date + timedelta(days=1)).strftime(
            "%Y-%m-%d"
        )
    else:
        attendance_clock_out_date = attendance_date.strftime("%Y-%m-%d")

    if attendance_date == datetime.today().date():
        shift_end_time = datetime.now().time()
        worked_hour = "00:00"
    else:
        worked_hour = minimum_hour

    employee = employee_queryset if isinstance(employee_queryset, Employee) else None
    minimum_hour = attendance_day_checking(str(attendance_date), minimum_hour, employee)

    initial_data = {
        "work_type_id": WorkType.find(request.GET.get("work_type_id")),
        "shift_id": shift_id,
        "employee_id": employee_queryset,
        "minimum_hour": minimum_hour,
        "attendance_date": attendance_date.strftime("%Y-%m-%d"),
        "attendance_clock_in": (
            shift_start_time.strftime("%H:%M") if shift_start_time else ""
        ),
        "attendance_clock_out": (
            shift_end_time.strftime("%H:%M") if shift_end_time else ""
        ),
        "attendance_worked_hour": worked_hour,
        "attendance_clock_in_date": attendance_date.strftime("%Y-%m-%d"),
        "attendance_clock_out_date": attendance_clock_out_date,
    }
    form = (
        AttendanceUpdateForm(initial=initial_data)
        if hx_target in ["attendanceUpdate", "attendanceUpdateFormFields"]
        else (
            NewRequestForm(initial=initial_data)
            if hx_target in ["attendanceRequest", "attendanceRequestDiv"]
            else AttendanceForm(initial=initial_data)
        )
    )
    form = _limit_employee_choices(request, form)
    return render(
        request,
        "attendance/attendance/update_hx_form.html",
        {"request": request, "form": form},
    )


@login_required
def get_shift_based_fields(request):
    """
    Return the shift driven attendance field values as JSON.
    """
    shift_id = request.GET.get("shift_id")
    employees = _employees_of_request(request)
    employee = employees[0] if len(employees) == 1 else None
    attendance_date_str = request.GET.get("attendance_date")
    attendance_date = (
        datetime.strptime(attendance_date_str, "%Y-%m-%d").date()
        if attendance_date_str
        else datetime.today().date()
    )
    day = attendance_date.strftime("%A").lower()
    schedule_today = (
        EmployeeShiftSchedule.objects.filter(shift_id=shift_id, day__day=day).first()
        if shift_id
        else None
    )

    shift_start_time = schedule_today.start_time if schedule_today else ""
    shift_end_time = schedule_today.end_time if schedule_today else ""
    minimum_hour = _resolve_shift_minimum_hour(shift_id, schedule_today, "00:00")

    if schedule_today and shift_end_time < shift_start_time:
        attendance_clock_out_date = attendance_date + timedelta(days=1)
    else:
        attendance_clock_out_date = attendance_date

    if attendance_date == datetime.today().date():
        shift_end_time = datetime.now().time()
        worked_hour = "00:00"
    else:
        worked_hour = minimum_hour

    minimum_hour = attendance_day_checking(str(attendance_date), minimum_hour, employee)
    return JsonResponse(
        {
            "attendance_clock_in": (
                shift_start_time.strftime("%H:%M") if shift_start_time else ""
            ),
            "attendance_clock_out": (
                shift_end_time.strftime("%H:%M") if shift_end_time else ""
            ),
            "attendance_clock_in_date": attendance_date.strftime("%Y-%m-%d"),
            "attendance_clock_out_date": attendance_clock_out_date.strftime("%Y-%m-%d"),
            "attendance_worked_hour": worked_hour,
            "minimum_hour": minimum_hour,
        }
    )


@login_required
@hx_request_required
def update_worked_hour_field(request):
    """
    Update the worked hour field based on clock-in and clock-out times.

    This view function calculates the total worked hours for an employee
    by parsing the clock-in and clock-out dates and times from the request
    parameters. It computes the duration between the two times and formats
    the result as a string in the "HH:MM" format. The computed worked hours
    are then initialized in an AttendanceForm, which is rendered in the
    specified HTML template.
    """
    clock_in = parse_datetime(
        (
            now().strftime("%Y-%m-%d")
            if request.GET.get("create_bulk")
            else request.GET.get("attendance_clock_in_date")
        ),
        request.GET.get("attendance_clock_in"),
    )
    clock_out = parse_datetime(
        (
            now().strftime("%Y-%m-%d")
            if request.GET.get("create_bulk")
            else request.GET.get("attendance_clock_out_date")
        ),
        request.GET.get("attendance_clock_out"),
    )

    total_seconds = (
        (clock_out - clock_in).total_seconds() if clock_in and clock_out else -1
    )
    hours, minutes = divmod(max(total_seconds, 0), 3600)
    worked_hours_str = f"{int(hours):02}:{int(minutes // 60):02}"

    form = AttendanceForm(initial={"attendance_worked_hour": worked_hours_str})
    form = _limit_employee_choices(request, form)
    return render(
        request,
        "attendance/attendance/update_hx_form.html",
        {"request": request, "form": form},
    )


@login_required
@hx_request_required
def form_date_checking(request):
    minimum_hour = "00:00"
    attendance_date_str = request.POST.get("attendance_date")
    if not attendance_date_str:
        return JsonResponse(
            {
                "minimum_hour": minimum_hour,
            }
        )
    # Converting to date type.
    attendance_date = datetime.strptime(attendance_date_str, "%Y-%m-%d").date()

    if request.POST.get("shift_id"):
        shift_id = request.POST["shift_id"]
        day = attendance_date.strftime("%A").lower()
        schedule_today = EmployeeShiftSchedule.objects.filter(
            shift_id__id=shift_id, day__day=day
        ).first()

        # Checking the Shift is present in the selected attendance day.
        minimum_hour = _resolve_shift_minimum_hour(
            shift_id, schedule_today, minimum_hour
        )

    attendance_date = str(attendance_date)
    minimum_hour = attendance_day_checking(attendance_date, minimum_hour)

    return JsonResponse(
        {
            "minimum_hour": minimum_hour,
        }
    )


@login_required
def user_request_one_view(request, id):
    """
    function used to view one user attendance request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return one user attendance request view template
    """
    attendance_request = Attendance.find(id)
    if not attendance_request:
        return HorillaRedirect(
            request, message=_("No Attendance found matching the query.")
        )
    if not can_act_on_employee(
        request.user,
        attendance_request.employee_id,
        "attendance.view_attendance",
        allow_self=True,
    ):
        return handle_no_permission(request)

    at_work_seconds = attendance_request.at_work_second
    hours_at_work = at_work_seconds // 3600
    minutes_at_work = (at_work_seconds % 3600) // 60
    at_work = "{:02}:{:02}".format(hours_at_work, minutes_at_work)

    over_time_seconds = attendance_request.overtime_second
    hours_over_time = over_time_seconds // 3600
    minutes_over_time = (over_time_seconds % 3600) // 60
    over_time = "{:02}:{:02}".format(hours_over_time, minutes_over_time)
    instance_ids_json = request.GET["instances_ids"]
    instance_ids = json.loads(instance_ids_json) if instance_ids_json else []
    previous_instance, next_instance = closest_numbers(instance_ids, id)
    return render(
        request,
        "attendance/attendance/attendance_request_one.html",
        {
            "attendance_request": attendance_request,
            "at_work": at_work,
            "over_time": over_time,
            "previous_instance": previous_instance,
            "next_instance": next_instance,
            "instance_ids_json": instance_ids_json,
            "dashboard": request.GET.get("dashboard"),
        },
    )


@login_required
@hx_request_required
def get_attendance_activities(request, obj_id):
    attendance = Attendance.find(obj_id)
    if attendance is not None and not can_act_on_employee(
        request.user,
        attendance.employee_id,
        "attendance.view_attendance",
        allow_self=True,
    ):
        return handle_no_permission(request)
    return render(
        request,
        "attendance/attendance/attendance_activites_view.html",
        context={"attendance": attendance},
    )


@login_required
@hx_request_required
def hour_attendance_select(request):
    page_number = request.GET.get("page")
    context = {}

    if page_number == "all":
        if holds_everywhere(request.user, "attendance.view_attendanceovertime"):
            employees = AttendanceOverTime.objects.all()
        else:
            employees = AttendanceOverTime.objects.filter(
                employee_id__employee_user_id=request.user
            ) | AttendanceOverTime.objects.filter(
                employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
            )
            employees = rows_or_own(
                request.user,
                AttendanceOverTime.objects.all(),
                employees,
                "attendance.view_attendanceovertime",
            )

        employee_ids = [str(emp.id) for emp in employees]
        total_count = employees.count()

        context = {"employee_ids": employee_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
@hx_request_required
def hour_attendance_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        own = AttendanceOverTime.objects.filter(
            employee_id__employee_user_id=request.user
        ) | AttendanceOverTime.objects.filter(
            employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
        )
        attendance_filter = AttendanceOverTimeFilter(
            filters,
            queryset=rows_or_own(
                request.user,
                AttendanceOverTime.objects.all(),
                own,
                "attendance.view_attendanceovertime",
            ),
        )

        # Get the filtered queryset
        filtered_attendance = attendance_filter.qs

        attendance_ids = [str(attendance.id) for attendance in filtered_attendance]
        total_count = filtered_attendance.count()

        context = {"employee_ids": attendance_ids, "total_count": total_count}

    return JsonResponse(context)


@login_required
@hx_request_required
def activity_attendance_select(request):
    page_number = request.GET.get("page")
    activity = AttendanceActivity.objects.none()

    if page_number == "all":
        activity = filtersubordinates(
            request,
            AttendanceActivity.objects.all(),
            "attendance.view_attendanceactivity",
        )

    activity_ids = [str(act.id) for act in activity]
    total_count = activity.count()

    context = {"employee_ids": activity_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
@hx_request_required
def activity_attendance_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        activity_filter = AttendanceActivityFilter(
            filters,
            queryset=filtersubordinates(
                request,
                AttendanceActivity.objects.all(),
                "attendance.view_attendanceactivity",
            ),
        )

        # Get the filtered queryset
        filtered_activity = activity_filter.qs

        activity_ids = [str(emp.id) for emp in filtered_activity]
        total_count = filtered_activity.count()

        context = {"employee_ids": activity_ids, "total_count": total_count}

    return JsonResponse(context)


@login_required
@hx_request_required
def latecome_attendance_select(request):
    page_number = request.GET.get("page")
    late_objs = AttendanceLateComeEarlyOut.objects.none()

    if page_number == "all":
        if holds_everywhere(request.user, "attendance.view_attendancelatecomeearlyout"):
            late_objs = AttendanceLateComeEarlyOut.objects.all()
        else:
            late_objs = AttendanceLateComeEarlyOut.objects.filter(
                employee_id__employee_user_id=request.user
            ) | AttendanceLateComeEarlyOut.objects.filter(
                employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
            )
            late_objs = rows_or_own(
                request.user,
                AttendanceLateComeEarlyOut.objects.all(),
                late_objs,
                "attendance.view_attendancelatecomeearlyout",
            )

    late_ids = [str(emp.id) for emp in late_objs]
    total_count = late_objs.count()

    context = {"employee_ids": late_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
@hx_request_required
def latecome_attendance_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        own = AttendanceLateComeEarlyOut.objects.filter(
            employee_id__employee_user_id=request.user
        ) | AttendanceLateComeEarlyOut.objects.filter(
            employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
        )
        late_filter = LateComeEarlyOutFilter(
            filters,
            queryset=rows_or_own(
                request.user,
                AttendanceLateComeEarlyOut.objects.all(),
                own,
                "attendance.view_attendancelatecomeearlyout",
            ),
        )

        # Get the filtered queryset
        filtered_obj = late_filter.qs

        late_ids = [str(emp.id) for emp in filtered_obj]
        total_count = filtered_obj.count()

        context = {"employee_ids": late_ids, "total_count": total_count}

    return JsonResponse(context)


@login_required
@permission_required("attendance.add_gracetime")
def create_grace_time(request):
    """
    function used to create grace time .

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return grace time form template
    """
    # This endpoint returns only the modal form fragment; a genuine
    # top-level browser navigation/reload should land on the real Grace
    # Time settings page instead of showing the raw, unstyled fragment.
    # Sec-Fetch-Mode is set by the browser itself for a real navigation
    # and can't be spoofed by an htmx fetch() call, unlike HX-Request alone.
    if request.headers.get("Sec-Fetch-Mode") == "navigate":
        redirect_url = reverse("grace-time-view")
        query_string = request.GET.urlencode()
        if query_string:
            redirect_url = f"{redirect_url}?{query_string}"
        return redirect(redirect_url)
    is_default = False
    if request.GET.get("default"):
        is_default = eval_validate(request.GET.get("default"))
    form = GraceTimeForm(initial={"is_default": is_default})
    if request.method == "POST":
        form = GraceTimeForm(request.POST)
        if form.is_valid():
            cleaned_data = form.cleaned_data
            gracetime = form.save()
            shifts = cleaned_data.get("shifts")
            for shift in shifts:
                shift.grace_time_id = gracetime
                shift.save()
            messages.success(request, _("Grace time created successfully."))
            return HorillaRedirect(request)
    return render(
        request,
        "attendance/grace_time/grace_time_form.html",
        {"form": form, "is_default": is_default},
    )


@login_required
@hx_request_required
@permission_required("base.change_employeeshift")
def assign_shift(request, grace_id):
    gracetime = GraceTime.objects.filter(id=grace_id).first() if grace_id else None

    if gracetime:
        form = GraceTimeAssignForm()
        if request.method == "POST":
            form = GraceTimeAssignForm(request.POST)
            if form.is_valid():
                cleaned_data = form.cleaned_data
                shifts = cleaned_data.get("shifts")
                for shift in shifts:
                    shift.grace_time_id = gracetime
                    shift.save()
                messages.success(request, _("Grace time added to shifts successfully."))
                return HorillaRedirect(request)
        return render(
            request,
            "attendance/grace_time/assign_shift.html",
            {"form": form, "grace_time": gracetime},
        )
    messages.error(request, _("Grace time not found."))
    return HorillaRedirect(request)


@login_required
@hx_request_required
@permission_required("attendance.change_gracetime")
def update_grace_time(request, grace_id):
    """
    function used to create grace time .

    Parameters:
    request (HttpRequest): The HTTP request object.
    grace_id: id of grace time object
    Returns:
    GET : return grace time form template
    """
    grace_time = GraceTime.objects.filter(id=grace_id).first()
    if not grace_time:
        return HttpResponse()
    form = GraceTimeForm(instance=grace_time)
    if request.method == "POST":
        form = GraceTimeForm(request.POST, instance=grace_time)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.save()
            messages.success(request, _("Grace time updated successfully."))
            return HorillaRedirect(request)
    context = {
        "form": form,
        "grace_id": grace_id,
    }
    return render(
        request, "attendance/grace_time/grace_time_form.html", context=context
    )


@login_required
@require_http_methods(["POST"])
@permission_required("attendance.delete_gracetime")
def delete_grace_time(request, grace_id):
    """
    function used to delete grace time .

    Parameters:
    request (HttpRequest): The HTTP request object.
    grace_id: id of grace time object
    Returns:
    GET : return grace time form template
    """
    try:
        delete_error = False
        default_grace_time_count = GraceTime.objects.filter(is_default=True).count()
        grace_time_count = GraceTime.objects.filter(is_default=False).count()
        grace_time = GraceTime.objects.get(id=grace_id)
        grace_time_type = grace_time.is_default
        grace_time.delete()
        messages.success(request, _("Grace time deleted successfully."))
    except GraceTime.DoesNotExist:
        delete_error = True
        messages.error(request, _("Grace time does not exist."))
        return HorillaRedirect(request)
    except ProtectedError:
        delete_error = True
        messages.error(request, _("Related datas exists."))
    if delete_error:
        if grace_time_type:
            return HttpResponse(
                "<script>$('#default-containerReload').click();</script>"
            )
        return HttpResponse("<script>$('#gracetime-containerReload').click();</script>")
    elif default_grace_time_count == 1 and grace_time_type:
        return HttpResponse(
            "<script>$('#default-containerReload').click();$('.defaultGraceNav').click();</script>"
        )
    elif grace_time_count == 1 and not grace_time_type:
        return HttpResponse("<script>$('#gracetime-containerReload').click();</script>")
    return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required("attendance.update_gracetime")
def update_isactive_gracetime(request):
    """
    ajax function to update is active field in GraceTime.
    Args:
    - isChecked: Boolean value representing the state of grace time,
    - gracetimeId: Id of GraceTime object
    """
    isChecked = bool(request.POST.get("isChecked"))
    gracetimeId = request.POST.get("gracetimeId")
    if not gracetimeId:
        messages.error(request, _("GraceTime ID missing"))
        return HttpResponse("")

    gracetime = GraceTime.objects.filter(id=gracetimeId).first()
    if not gracetime:
        messages.error(request, _("GraceTime not found"))
        return HttpResponse("")

    gracetime.is_active = isChecked
    if isChecked:
        messages.success(request, _("Gracetime activated successfully."))
    else:
        messages.success(request, _("Gracetime deactivated successfully."))
    gracetime.save()
    return HttpResponse("")


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required("attendance.update_gracetime")
def update_gracetime_clock_in_clock_out(request):
    """
    ajax function to update is active field in grace time.
    Args:
    - isChecked: Boolean value representing the state of grace time,
    - gracetimeId: Id of PayslipAutoGenerate object
    """
    gracetimeId = request.POST.get("gracetimeId")
    if not gracetimeId:
        messages.error(request, _("GraceTime ID missing"))
        return HttpResponse("")

    isChecked = bool(request.POST.get("isChecked"))
    update = request.POST.get("update")
    gracetime = GraceTime.objects.filter(id=gracetimeId).first()
    if not gracetime:
        messages.error(request, _("GraceTime not found"))
        return HttpResponse("")

    if update == "clock_in":
        gracetime.allowed_clock_in = isChecked
        if isChecked:
            messages.success(request, _("Gracetime added to clock-in successfully."))
        else:
            messages.success(
                request, _("Gracetime removed from clock-in successfully.")
            )
    elif update == "clock_out":
        gracetime.allowed_clock_out = isChecked
        if isChecked:
            messages.success(request, _("Gracetime added to clock-out successfully."))
        else:
            messages.success(
                request, _("Gracetime removed from clock-out successfully.")
            )
    else:
        messages.error(request, _("Something went wrong ."))
        return HttpResponse("")
    gracetime.save()
    return HttpResponse("")


def _may_see_attendance_request(request, attendance):
    """The requester, the employee's reporting manager (nested when the
    setting is on), or a holder of the view permission."""
    if can_act_on_employee(
        request.user, attendance.employee_id, "attendance.view_attendance", True
    ):
        return True
    return filtersubordinates(
        request=request,
        perm="attendance.view_attendance",
        queryset=Attendance.objects.filter(pk=attendance.pk),
    ).exists()


@login_required
@hx_request_required
@own_write_rule("comment on a request the caller may open")
def create_attendancerequest_comment(request, attendance_id):
    """
    This method renders form and template to create Attendance request comments
    """
    previous_data = request.GET.urlencode()
    attendance = Attendance.objects.filter(id=attendance_id).first()
    if not attendance:
        return HorillaRedirect(request, message=_("Attendance not found."))
    if not _may_see_attendance_request(request, attendance):
        return handle_no_permission(request)

    emp = request.user.employee_get
    form = AttendanceRequestCommentForm(
        initial={"employee_id": emp.id, "request_id": attendance_id}
    )

    if request.method == "POST":
        form = AttendanceRequestCommentForm(request.POST)
        if form.is_valid():
            form.instance.employee_id = emp
            form.instance.request_id = attendance
            form.save()
            comments = AttendanceRequestComment.objects.filter(
                request_id=attendance_id
            ).order_by("-created_at")
            no_comments = False
            if not comments.exists():
                no_comments = True
            form = AttendanceRequestCommentForm(
                initial={"employee_id": emp.id, "request_id": attendance_id}
            )
            messages.success(request, _("Comment added successfully!"))
            work_info = EmployeeWorkInformation.objects.filter(
                employee_id=attendance.employee_id
            )
            if work_info.exists():
                if (
                    attendance.employee_id.employee_work_info.reporting_manager_id
                    is not None
                ):
                    if request.user.employee_get.id == attendance.employee_id.id:
                        rec = (
                            attendance.employee_id.employee_work_info.reporting_manager_id.employee_user_id
                        )
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's attendance request has received a comment."
                            ),
                            verb_params={"employee": str(attendance.employee_id)},
                            redirect=reverse("request-attendance-view")
                            + f"?id={attendance.id}",
                            icon="chatbox-ellipses",
                        )
                    elif (
                        request.user.employee_get.id
                        == attendance.employee_id.employee_work_info.reporting_manager_id.id
                    ):
                        rec = attendance.employee_id.employee_user_id
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "Your attendance request has received a comment."
                            ),
                            redirect=reverse("request-attendance-view")
                            + f"?id={attendance.id}",
                            icon="chatbox-ellipses",
                        )
                    else:
                        rec = [
                            attendance.employee_id.employee_user_id,
                            attendance.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        ]
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's attendance request has received a comment."
                            ),
                            verb_params={"employee": str(attendance.employee_id)},
                            redirect=reverse("request-attendance-view")
                            + f"?id={attendance.id}",
                            icon="chatbox-ellipses",
                        )
                else:
                    rec = attendance.employee_id.employee_user_id
                    notify.send(
                        request.user.employee_get,
                        recipient=rec,
                        verb=gettext_noop(
                            "Your attendance request has received a comment."
                        ),
                        redirect=reverse("request-attendance-view")
                        + f"?id={attendance.id}",
                        icon="chatbox-ellipses",
                    )
            return render(
                request,
                "requests/attendance/attendance_comment.html",
                {
                    "comments": comments,
                    "no_comments": no_comments,
                    "request_id": attendance_id,
                },
            )
    return render(
        request,
        "requests/attendance/attendance_comment.html",
        {
            "form": form,
            "request_id": attendance_id,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
def view_attendancerequest_comment(request, attendance_id):
    """
    This method is used to show Attendance request comments
    """
    attendance = Attendance.objects.filter(id=attendance_id).first()
    if attendance is None or not _may_see_attendance_request(request, attendance):
        return handle_no_permission(request)
    comments = AttendanceRequestComment.objects.filter(
        request_id=attendance_id
    ).order_by("-created_at")
    no_comments = False
    if not comments.exists():
        no_comments = True

    if request.FILES:
        files = request.FILES.getlist("files")
        comment_id = request.GET["comment_id"]
        comment = AttendanceRequestComment.objects.get(
            id=comment_id, request_id=attendance
        )
        attachments = []
        for file in files:
            file_instance = AttendanceRequestFile()
            file_instance.file = file
            file_instance.save()
            attachments.append(file_instance)
        comment.files.add(*attachments)

    return render(
        request,
        "requests/attendance/attendance_comment.html",
        {"comments": comments, "no_comments": no_comments, "request_id": attendance_id},
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
def delete_attendancerequest_comment(request, comment_id):
    """
    This method is used to delete Attendance request comments
    """
    comment = AttendanceRequestComment.find(comment_id)
    if not comment:
        return HorillaRedirect(
            request, message=_("No Comment found matching the query.")
        )

    # The requester, an authorized manager over them, or a holder of the
    # global view permission. Comment creation isn't restricted to the owner
    # or manager, so deletion can't be narrowed to "comment author only"
    # without blocking legitimate moderation by an authorized manager/HR.
    if not _may_see_attendance_request(request, comment.request_id):
        return HorillaRedirect(
            request,
            message=_("You don't have permission to delete this comment."),
        )

    script = ""
    comment.delete()
    messages.success(request, _("Comment deleted successfully!"))
    return HttpResponse(script)


@login_required
@require_http_methods(["POST"])
@hx_request_required
def delete_comment_file(request):
    """
    Used to delete attachment
    """
    script = ""
    ids = [i for i in request.GET.getlist("ids") if i.isdigit()]
    # Only files on comments of requests the caller may see.
    files = AttendanceRequestFile.objects.filter(
        id__in=ids, attendancerequestcomment__isnull=False
    ).distinct()
    deletable = [
        f.pk
        for f in files
        if all(
            _may_see_attendance_request(request, c.request_id)
            for c in f.attendancerequestcomment_set.all()
        )
    ]
    AttendanceRequestFile.objects.filter(id__in=deletable).delete()
    messages.success(request, _("File deleted successfully"))
    return HttpResponse(script)


@login_required
@manager_can_enter("attendance.view_attendance")
def work_records(request):
    """
    Deprecated: the Daily Work Status page. The Monthly Summary's Day-wise view shows the same
    grid (and the last regularisation of each day), so this address now opens that. The page and
    its template are kept, unlinked, until they are removed.
    """
    return redirect(f"{reverse('attendance-monthly-summary')}?view=daily")


@login_required
@manager_can_enter("attendance.view_attendance")
@hx_request_required
def work_records_change_month(request):
    previous_data = request.GET.urlencode()
    employee_filter_form = EmployeeFilter(request.GET or None)
    # This same instance renders employee_filters.html a SECOND time here
    # (inside work_record_list.html's own Export modal) -- work_record_
    # view.html (the outer page) already renders it once for the browse
    # filter panel, and Django's default auto_id ("id_%s") has no
    # per-request salt, so both ended up emitting the exact same field
    # ids. Company/Department/etc are AJAX-loaded Select2 comboboxes now
    # (EmployeeFilter.ajax_fields), and select2 keys its own generated
    # markup off the underlying element's id -- with two elements sharing
    # one id, the browse panel's copy silently never finished
    # initializing (confirmed live: it stayed plain .oh-select-ajax while
    # the modal's copy became select2-hidden-accessible). auto_id (not
    # `prefix`) only changes the rendered id= attribute, not the field
    # `name`, so request.GET binding here and in the separate
    # work-record-export view (which builds its own fresh, unprefixed
    # EmployeeFilter(request.GET)) are both untouched.
    employee_filter_form.form.auto_id = "id_wrexport_%s"

    employees = filtersubordinatesemployeemodel(
        request, employee_filter_form.qs, "attendance.view_attendance"
    )

    all_employees = employees

    paginator_emp = Paginator(employees, 20)
    page_emp = paginator_emp.get_page(request.GET.get("page"))

    month_str = request.GET.get("month", f"{date.today().year}-{date.today().month}")
    try:
        year, month = map(int, month_str.split("-"))
    except ValueError:
        year, month = date.today().year, date.today().month

    employees = [request.user.employee_get] + list(page_emp.object_list)

    start_date_str = request.GET.get("start_date")
    end_date_str = request.GET.get("end_date")

    if start_date_str or end_date_str:
        # Initialize as None
        start_date = None
        end_date = None

        # Try parsing the start date
        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            except ValueError:
                start_date = None

        # Try parsing the end date
        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
            except ValueError:
                end_date = None

        # Default end_date to today if missing or invalid
        if not end_date:
            today = date.today()
            last_day = calendar.monthrange(today.year, today.month)[1]
            end_date = date(today.year, today.month, last_day)

        # Default start_date to first day of end_date's month if missing or invalid
        if not start_date:
            start_date = date(year=end_date.year, month=end_date.month, day=1)

        # Ensure start_date is not after end_date
        if start_date > end_date:
            # Optional: raise error or swap, depending on your use case
            start_date = date(year=end_date.year, month=end_date.month, day=1)
        start_date, end_date = clamp_date_range(*chart_period(start_date, end_date))

        # Generate list of dates between start_date and end_date (inclusive)
        month_dates = []
        current_date = start_date
        while current_date <= end_date:
            month_dates.append(current_date)
            current_date += timedelta(days=1)
    else:
        month_dates = [
            datetime(year, month, day).date()
            for week in calendar.monthcalendar(year, month)
            for day in week
            if day
        ]

    work_records = WorkRecords.objects.filter(
        date__in=month_dates, employee_id__in=page_emp.object_list
    ).select_related("employee_id", "shift_id", "attendance_id")

    work_records_dict = {(wr.employee_id.id, wr.date): wr for wr in work_records}

    work_record_table = {
        employee: [
            work_records_dict.get((employee.id, current_date))
            for current_date in month_dates
        ]
        for employee in all_employees
    }

    paginated_table = list(work_record_table.items())

    paginator = Paginator(paginated_table, 20)
    page = paginator.get_page(request.GET.get("page"))

    specific_employee_holidays = {}
    specific_dates = set()
    for h in Holidays.objects.filter(
        is_specific=True, start_date__month=month, start_date__year=year
    ).prefetch_related("employees"):
        specific_dates.add(h.start_date)
        for emp in h.employees.all():
            specific_employee_holidays.setdefault(emp.pk, set()).add(h.start_date)

    export_exclude_keys = {"month", "start_date", "end_date", "name_or_badge", "page"}
    export_hidden_filter_params = [
        (key, value)
        for key, values in request.GET.lists()
        if key not in export_exclude_keys
        for value in values
    ]

    data_dict = parse_qs(previous_data)
    get_key_instances(Employee, data_dict)
    for key, values in list(data_dict.items()):
        # The month field's own <input> lives inside the same <form> as the
        # filter panel (see work_record_view.html) and that form's hx-get
        # already has "?{{pd}}" (the previously applied query string) baked
        # into its URL -- submitting it adds the input's own current value
        # on top, so "month" (and nothing else, since it's the only field
        # both inside this form and repeated into pd this way) ends up
        # twice in request.GET with the same value. Harmless to the actual
        # filtering, but duplicated the tag's displayed text.
        deduped = list(dict.fromkeys(values))
        # working_today is a tri-state Yes/No/Unknown select, not a
        # multi-choice field -- unlike Employee/Department/... (which
        # submit "" and get dropped by the `{% if values %}` check in
        # filter_tags.html when untouched), an untouched tri-state still
        # submits its "unknown" default, which isn't a filter the user
        # actually applied.
        if (
            key == "working_today"
            and deduped
            and deduped[0].strip().lower() == "unknown"
        ):
            del data_dict[key]
            continue
        data_dict[key] = deduped

    context = {
        "current_month_dates_list": month_dates,
        "leave_dates": [
            d for d in monthly_leave_days(month, year) if d not in specific_dates
        ],
        "specific_employee_holidays": specific_employee_holidays,
        "data": page,
        "pd": previous_data,
        "current_date": date.today(),
        "f": employee_filter_form,
        "month_str": month_str,
        "export_hidden_filter_params": export_hidden_filter_params,
        "can_export": has_export_access(request, WorkRecords),
        "filter_dict": data_dict,
    }

    return render(request, "attendance/work_record/work_record_list.html", context)


#  Matches the labels employee_filters.html already shows next to each of
#  these fields, so the "Applied Filters" summary reads the same way the
#  filter form does instead of a raw, auto-derived field name.
_FILTER_LABELS = {
    "employee_first_name": "First Name",
    "employee_last_name": "Last Name",
    "email": "Email",
    "phone": "Phone",
    "gender": "Gender",
    "country": "Country",
    "department": "Department",
    "employee_work_info__company_id": "Company",
    "employee_work_info__department_id": "Department",
    "employee_work_info__shift_id": "Shift",
    "employee_work_info__tags": "Employee Tag",
    "employee_work_info__reporting_manager_id": "Reporting Manager",
    "employee_work_info__job_position_id": "Job Position",
    "employee_work_info__work_type_id": "Work Type",
    "working_today": "Currently Working",
    "employee_user_id__groups": "Groups",
    "is_active": "Active",
    "employee_user_id__user_permissions": "Permissions",
}


def _build_applied_filters_summary(filterset, request_get):
    """
    Build a human readable "Field Equals Value" summary of the filters
    actually applied in request_get, for display in exported reports.
    """
    ignored_keys = {
        "month",
        "start_date",
        "end_date",
        "csrfmiddlewaretoken",
        "field",
        "orderby",
        "sortby",
        "page",
    }
    parts = []
    for key, bound_filter in filterset.filters.items():
        if key in ignored_keys or key not in request_get:
            continue
        values = [value for value in request_get.getlist(key) if value]
        if not values:
            continue
        label = _FILTER_LABELS.get(key, key.replace("_", " ").title())
        queryset = getattr(bound_filter.field, "queryset", None)
        # NullBooleanField (used for tri-state filters like "Working
        # Today") keeps its choices on the widget, not the field itself.
        choices = dict(
            getattr(bound_filter.field, "choices", None)
            or getattr(bound_filter.field.widget, "choices", [])
            or []
        )
        display_values = []
        for value in values:
            if queryset is not None:
                # Drop values that don't resolve to a real object (stale or
                # tampered-with query params) instead of showing a raw,
                # meaningless id.
                # The filter's own list can hold rows of other companies.
                obj = queryset.filter(
                    pk__in=queryset.model.objects.filter(pk=value).values("pk")
                ).first()
                if obj:
                    display_values.append(str(obj))
            elif choices:
                # Same idea for choice fields: skip values outside the
                # known choice set rather than showing them as-is. Also
                # skip NullBooleanSelect-style fields' default "Unknown"
                # option -- <select> elements always submit some value, so
                # an untouched tri-state filter (e.g. "Working Today")
                # still shows up in request.GET as its blank/default
                # choice even though the user never applied it.
                if value in choices:
                    display_text = str(choices[value])
                    if display_text.strip().lower() != "unknown":
                        display_values.append(display_text)
            else:
                display_values.append(value)
        if not display_values:
            continue
        parts.append(f"{label} Equals {', '.join(display_values)}")
    return "; ".join(parts)


@login_required
@permission_required("attendance.view_workrecords")
def work_record_export(request):
    if not has_export_access(request, WorkRecords):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )

    try:
        month_str = request.GET.get("month")
        if month_str:
            year, month = map(int, month_str.split("-"))
        else:
            today = date.today()
            year, month = today.year, today.month
    except ValueError:
        return HttpResponseBadRequest("Invalid month or year parameter.")

    employees = EmployeeFilter(request.GET).qs
    records = WorkRecords.objects.filter(date__month=month, date__year=year)
    # all_date_objects = [date(year, month, day) for day in range(1, num_days + 1)]

    start_date_str = request.GET.get("start_date")
    end_date_str = request.GET.get("end_date")

    # Initialize as None
    start_date = None
    end_date = None

    # Try parsing the start date
    if start_date_str:
        try:
            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
        except ValueError:
            start_date = None

    # Try parsing the end date
    if end_date_str:
        try:
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
        except ValueError:
            end_date = None

    # Default end_date to the last day of the selected month (from the
    # "month" filter) if missing or invalid, instead of always today's date
    # -- otherwise the calendar columns would ignore the selected month.
    if not end_date:
        last_day_of_month = calendar.monthrange(year, month)[1]
        end_date = date(year=year, month=month, day=last_day_of_month)

    # Default start_date to the first day of the selected month if missing
    # or invalid.
    if not start_date:
        start_date = date(year=year, month=month, day=1)

    # Ensure start_date is not after end_date
    if start_date > end_date:
        # Optional: raise error or swap, depending on your use case
        start_date = date(year=end_date.year, month=end_date.month, day=1)
    start_date, end_date = clamp_date_range(*chart_period(start_date, end_date))

    # Generate list of dates between start_date and end_date (inclusive)
    all_date_objects = []
    current_date = start_date
    while current_date <= end_date:
        all_date_objects.append(current_date)
        current_date += timedelta(days=1)
    _export_specific_dates = set(
        Holidays.objects.filter(
            is_specific=True, start_date__month=month, start_date__year=year
        ).values_list("start_date", flat=True)
    )
    leave_dates = {
        d for d in monthly_leave_days(month, year) if d not in _export_specific_dates
    }

    specific_employee_holidays = {}
    for h in Holidays.objects.filter(
        is_specific=True, start_date__month=month, start_date__year=year
    ).prefetch_related("employees"):
        for emp in h.employees.all():
            specific_employee_holidays.setdefault(emp.pk, set()).add(h.start_date)

    record_lookup = defaultdict(lambda: "ABS")
    for record in records:
        # Previously skipped records dated after today, which silently
        # dropped real, already-known statuses (e.g. an approved future
        # leave) from the lookup entirely. The day <= date.today() check
        # below already decides how each day should render; this loop just
        # needs every record available for it to consult.
        record_key = (record.employee_id, record.date)
        record_lookup[record_key] = record.work_record_type

    date_format = request.user.employee_get.get_date_format()
    format_string = settings.HORILLA_DATE_FORMATS.get(date_format)
    formatted_dates = [day.strftime(format_string) for day in all_date_objects]
    data_rows = []

    for employee in employees:
        row_data = {"Employee": employee}
        emp_specific_holidays = specific_employee_holidays.get(employee.pk, set())
        for day, formatted_day in zip(all_date_objects, formatted_dates):
            is_holiday_day = day in leave_dates or day in emp_specific_holidays
            if not is_holiday_day and day <= date.today():
                row_data[formatted_day] = record_lookup.get((employee, day), "DFT")
            else:
                data = record_lookup.get((employee, day), "")
                row_data[formatted_day] = data if data != "DFT" else ""
        data_rows.append(row_data)

    columns = ["Employee"] + formatted_dates
    df = pd.DataFrame(data_rows, columns=columns)

    export_format = request.GET.get("format", "xlsx")
    file_name = request.GET.get("file_name") or "Daily Work Status"

    if export_format == "csv":
        csv_output = io.StringIO()
        safe_frame(df).to_csv(csv_output, index=False)
        response = HttpResponse(csv_output.getvalue(), content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{file_name}.csv"'
        return response

    company = getattr(request, "selected_company_instance", None)
    logo_path = getattr(company, "icon", "") if company else ""
    company_title = getattr(company, "company", "") if company else ""
    company_address = getattr(company, "address", "") if company else ""
    company_location = (
        ", ".join(
            part
            for part in [
                getattr(company, "country", ""),
                getattr(company, "state", ""),
                getattr(company, "city", ""),
            ]
            if part
        )
        if company
        else ""
    )
    company_zip = getattr(company, "zip", "") if company else ""
    date_range = f"{start_date} TO {end_date}"
    applied_filters = _build_applied_filters_summary(
        EmployeeFilter(request.GET), request.GET
    )
    # now() is UTC-internal (USE_TZ=True); localtime() converts it to the
    # active/configured TIME_ZONE before formatting, otherwise the
    # "Generated on" timestamp always shows raw UTC.
    generated_on = django_timezone.localtime(now()).strftime("%d/%m/%Y %I:%M:%S %p")

    # Row layout (0-indexed): 0-3 company block, 4 blank, 5 applied filters,
    # 6 blank, 7 generated-on, 8 blank, 9 date range, 10 data header row.
    DATA_HEADER_ROW = 10

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        safe_frame(df).to_excel(
            writer, index=False, sheet_name="Sheet1", startrow=DATA_HEADER_ROW
        )  # leave space for header
        workbook = writer.book
        worksheet = writer.sheets["Sheet1"]

        total_columns = len(df.columns)

        # --- Header Formats ---
        company_format = workbook.add_format({"bold": True, "font_size": 14})
        address_format = workbook.add_format({"font_size": 10})
        filters_format = workbook.add_format(
            {
                "bold": True,
                "font_size": 10,
                "bg_color": "#FFF2CC",
                "valign": "vcenter",
            }
        )
        generated_format = workbook.add_format({"italic": True, "font_size": 9})
        date_format = workbook.add_format({"italic": True, "font_size": 11})
        data_header_format = workbook.add_format(
            {
                "bold": True,
                "font_color": "#ffffff",
                "bg_color": "#404040",
                "border": 1,
                "align": "center",
                "valign": "vcenter",
            }
        )

        # --- Company block: logo top-left, name/address beside it ---
        worksheet.write(0, 1, company_title or "", company_format)
        worksheet.write(1, 1, company_address or "", address_format)
        worksheet.write(2, 1, company_location or "", address_format)
        worksheet.write(
            3, 1, f"ZIP: {company_zip}" if company_zip else "", address_format
        )

        # Merge column A across the company block's rows so a taller logo
        # has enough room to render fully instead of being clipped to a
        # single row's height.
        worksheet.merge_range(0, 0, 2, 0, "")

        logo_full_path = (
            str(os.path.join(settings.MEDIA_ROOT, str(logo_path)))
            if logo_path
            else None
        )

        if logo_full_path and os.path.exists(logo_full_path):
            try:
                # A fixed scale factor sizes the logo relative to its own
                # source resolution, so it renders at a different size for
                # every company depending on what they uploaded. Scale
                # against the actual pixel dimensions instead, so the logo
                # always comes out at roughly the same size in the sheet.
                target_size = 60
                with Image.open(logo_full_path) as img:
                    width, height = img.size
                scale = min(target_size / width, target_size / height)
                worksheet.insert_image(
                    "A1",
                    logo_full_path,
                    {"x_scale": scale, "y_scale": scale},
                )
            except Exception as e:
                print(f"Logo insert failed: {e}")

        # --- Applied Filters banner ---
        if applied_filters:
            worksheet.merge_range(
                xl_range(5, 0, 5, total_columns - 1),
                f"Applied Filters: {applied_filters}",
                filters_format,
            )

        # --- Generated on ---
        worksheet.write(7, 0, f"Generated on: {generated_on}", generated_format)

        # --- Date range ---
        worksheet.merge_range(
            xl_range(9, 0, 9, total_columns - 1), date_range or "", date_format
        )

        # --- Data header row styling ---
        for col_idx, col in enumerate(df.columns):
            worksheet.write(DATA_HEADER_ROW, col_idx, col, data_header_format)

        # --- Cell formats for codes ---
        formats = {
            "ABS": workbook.add_format(
                {"bg_color": "#808080", "font_color": "#ffffff"}
            ),
            "FDP": workbook.add_format(
                {"bg_color": "#38c338", "font_color": "#ffffff"}
            ),
            "HDP": workbook.add_format(
                {"bg_color": "#dfdf52", "font_color": "#000000"}
            ),
            "CONF": workbook.add_format(
                {"bg_color": "#ed4c4c", "font_color": "#ffffff"}
            ),
            "DFT": workbook.add_format(
                {"bg_color": "#a8b1ff", "font_color": "#ffffff"}
            ),
        }

        # --- Apply cell formats ---
        for row_idx, row in enumerate(
            df.itertuples(index=False), start=DATA_HEADER_ROW + 1
        ):  # data starts right after the data header row
            for col_idx, cell_value in enumerate(row):
                if cell_value in formats:
                    worksheet.write(row_idx, col_idx, cell_value, formats[cell_value])

        # --- Auto column width ---
        for col_idx, col in enumerate(df.columns):
            # .max() on an empty column (no rows, e.g. filters matched no
            # employees) returns NaN, which later crashes xlsxwriter when
            # positioning the logo image against that column's width.
            content_len = df[col].astype(str).map(len).max()
            if pd.isna(content_len):
                content_len = 0
            max_len = max(content_len, len(col))
            worksheet.set_column(col_idx, col_idx, min(max_len + 2, 50))

    output.seek(0)

    response = HttpResponse(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{file_name}.xlsx"'
    return response


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required("attendance.add_attendancegeneralsetting")
@company_setting
def enable_timerunner(request):
    """
    Enable/disable Time Runner for the currently selected company, then refresh
    the navbar Check-In/Out control so the live timer appears immediately.
    When the company switcher is on "all", apply the change to every
    AttendanceGeneralSetting row (global + per-company).
    """
    company = get_session_company(request)
    enabled = "time_runner" in request.POST.keys()
    if company is None:
        # "All companies" — keep every tenant row in sync so the navbar timer
        # works no matter which company an employee belongs to.
        updated = AttendanceGeneralSetting.objects.entire().update(time_runner=enabled)
        if not updated:
            AttendanceGeneralSetting(company_id=None, time_runner=enabled).save()
    else:
        settings_qs = AttendanceGeneralSetting.objects.filter(company_id=company)
        if settings_qs.exists():
            settings_qs.update(time_runner=enabled)
        else:
            AttendanceGeneralSetting(company_id=company, time_runner=enabled).save()

    message = _("enabled") if enabled else _("disabled")
    messages.success(
        request, _("Time Runner has been {} successfully.").format(message)
    )

    # Retarget so the settings toggle form is left alone, while the navbar
    # attendance button re-renders with/without the live timer.
    response = render(
        request,
        "attendance/components/in_out_component.html",
        {"run": 1},
    )
    response["HX-Retarget"] = "#attendance-activity-container"
    response["HX-Reswap"] = "innerHTML"
    return response


@login_required
@permission_required("base.view_tracklatecomeearlyout")
def track_late_come_early_out(request):
    """
    This standalone page has been merged into the "Attendance Rule" settings
    page; direct access now redirects there.
    """
    return redirect("attendance-rule-view")


@login_required
@permission_required("base.change_tracklatecomeearlyout")
@company_setting
def enable_disable_tracking_late_come_early_out(request):
    """
    Enables or disables the tracking of late arrivals and early departures in attendance.
    """
    if request.method == "POST":
        from base.models import Company

        enable = bool(request.POST.get("is_enable"))
        selected_company = request.session.get("selected_company")
        if selected_company == "all":
            company = None
        else:
            company = Company.objects.filter(id=selected_company).first()

        tracking, created = TrackLateComeEarlyOut.objects.get_or_create(
            company_id=company
        )
        tracking.is_enable = enable
        tracking.save()
        message = _("enabled") if enable else _("disabled")
        messages.success(
            request, _("Tracking late come early out {} successfully").format(message)
        )
    return HorillaRedirect(request)


@login_required
def check_in_check_out_setting(request):
    """
    This standalone page has been merged into the "Attendance Rule" settings
    page; direct access now redirects there.
    """
    return redirect("attendance-rule-view")


@login_required
@hx_request_required
@permission_required("attendance.change_attendancegeneralsetting")
def enable_disable_check_in(request):
    """
    Enables or disables check-in check-out.
    """
    if request.method == "POST":
        is_checked = request.POST.get("isChecked")
        setting_id = request.POST.get("setting_Id")
        enable = bool(is_checked)

        setting = AttendanceGeneralSetting.objects.filter(id=setting_id).first()
        if setting is not None and not may_write_record(request.user, setting):
            messages.error(request, _("Select a company to change this setting."))
            return HorillaRedirect(request)
        updated = AttendanceGeneralSetting.objects.filter(id=setting_id).update(
            enable_check_in=enable
        )

        if updated:
            message = _("Check In/Check Out has been successfully {}.").format(
                _("enabled") if enable else _("disabled")
            )
            messages.success(request, message)
            if enable:
                return render(request, "attendance/components/in_out_component.html")

    return HttpResponse("")


@login_required
@permission_required("attendance.view_attendancevalidationcondition")
def time_policies_settings_view(request):
    """
    Legacy "Time Policies" settings page. Moved to the Attendance sidebar as
    its own tabbed page; redirect direct visits there.
    """
    return redirect("grace-time-view")


@login_required
@permission_required("attendance.view_attendancevalidationcondition")
def grace_time_view(request):
    """
    Legacy standalone Grace Time settings page. Moved to the Attendance
    sidebar as its own tabbed page; redirect direct visits there.
    """
    return redirect("grace-time-view")


@login_required
@permission_required("attendance.view_attendancevalidationcondition")
def grace_time_page_view(request):
    """
    Time Policies sidebar page with Grace Time and Validation Condition tabs.
    """
    return render(request, "attendance/grace_time/grace_time.html")


@login_required
@hx_request_required
@permission_required("attendance.view_attendancevalidationcondition")
def grace_time_list_tab(request):
    """
    HTMX tab body for the Grace Time tab.
    """
    return render(request, "attendance/grace_time/grace_time_table.html")


@login_required
@hx_request_required
@permission_required("attendance.view_attendancevalidationcondition")
def grace_time_validation_condition_tab(request):
    """
    HTMX tab body for the Validation Condition tab.
    """
    condition = AttendanceValidationCondition.objects.first()
    return render(
        request,
        "attendance/grace_time/validation_condition_tab.html",
        {"condition": condition},
    )


@login_required
@permission_required("attendance.view_attendancevalidationcondition")
def validation_condition_view(request):
    """
    Legacy standalone Attendance Break Point settings page. Moved to the
    Attendance sidebar as its own tabbed page; redirect direct visits there.
    """
    return redirect("grace-time-view")


@login_required
@hx_request_required
@permission_required("attendance.add_attendancevalidationcondition")
def validation_condition_create(request):
    """
    This method render a form to create attendance validation conditions,
    and create if the form is valid.
    """
    form = AttendanceValidationConditionForm()
    if request.method == "POST":
        form = AttendanceValidationConditionForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance Break-point settings created."))
            form = AttendanceValidationConditionForm()
    return render(
        request,
        "attendance/break_point/condition_form.html",
        {"form": form},
    )


@login_required
@hx_request_required
@permission_required("attendance.change_attendancevalidationcondition")
def validation_condition_update(request, obj_id):
    """
    This method is used to update validation condition
    Args:
        obj_id : validation condition instance id
    """
    condition = AttendanceValidationCondition.objects.filter(id=obj_id).first()
    if not condition:
        return HttpResponse()
    form = AttendanceValidationConditionForm(instance=condition)
    if request.method == "POST":
        form = AttendanceValidationConditionForm(request.POST, instance=condition)
        if form.is_valid():
            form.save()
            messages.success(request, _("Attendance Break-point settings updated."))
    return render(
        request,
        "attendance/break_point/condition_form.html",
        {"form": form, "condition": condition},
    )


@login_required
@permission_required("attendance.add_attendance")
def allowed_ips(request):
    """
    The standalone IP restriction page has been merged into the "Attendance
    Rule" settings page; direct access now redirects there. (Still used as the
    landing target after create/edit/delete of allowed IPs.)
    """
    return redirect("attendance-rule-view")


@login_required
@permission_required("attendance.add_attendance")
@require_http_methods(["POST"])
@company_setting
def enable_ip_restriction(request):
    """
    This function is used to toggle IP restriction for the active company.
    """
    company = get_session_company(request)
    obj, _created = AttendanceAllowedIP.objects.get_or_create(company_id=company)
    is_enabled = True if request.POST.get("is_enabled") == "on" else False
    obj.is_enabled = is_enabled
    obj.save()
    return HorillaRedirect(request)


@login_required
def attendance_rule_settings_view(request):
    """
    Merged "Attendance Rule" settings page that groups the attendance
    settings under a single header: Track Late Come & Early Out, Check In/Out,
    Biometric Attendance and Face Detection. Each section reuses its existing
    toggle endpoint; this view only gathers the current state of each.
    IP Restriction and Geofencing have their own pages.
    """
    from attendance.sidebar import attendance_rule_accessibility
    from base.models import BiometricAttendance

    # Whoever finds the page in the settings menu may open it.
    if not attendance_rule_accessibility(request, None, None):
        return handle_no_permission(request)

    company = get_session_company(request)

    tracking = TrackLateComeEarlyOut.objects.filter(company_id=company).first()

    setting, _created = AttendanceGeneralSetting.objects.get_or_create(
        company_id=company
    )
    attendance_general_settings = [setting]
    show_company = len(attendance_general_settings) > 1

    biometric = BiometricAttendance.objects.filter(company_id=company).first()

    facedetection = None
    from django.apps import apps

    if apps.is_installed("facedetection"):
        from facedetection.models import FaceDetection

        facedetection = FaceDetection.objects.filter(company_id=company).first()

    return render(
        request,
        "attendance/settings/attendance_rule.html",
        {
            "tracking": tracking,
            "attendance_general_settings": attendance_general_settings,
            "show_company": show_company,
            "biometric": biometric,
            "facedetection": facedetection,
        },
    )


def validate_ip_address(self, value):
    """
    This function is used to check if the provided IP is in the ipv4 or ipv6 format.

    Args:
        value: The IP address to validate
    """
    try:
        validate_ipv46_address(value)
    except ValidationError:
        raise ValidationError(_("Enter a valid IPv4 or IPv6 address."))
    return value


@login_required
@hx_request_required
@permission_required("attendance.add_attendance")
@company_setting
def create_allowed_ips(request):
    """
    This function is used to create the allowed IPs for the active company.
    """
    company = get_session_company(request)
    if request.method == "POST":
        form = AttendanceAllowedIPForm(request.POST)
        if form.is_valid():
            ip_addresses = form.cleaned_data.get("ip_addresses")
            obj, _created = AttendanceAllowedIP.objects.get_or_create(
                company_id=company,
                defaults={"additional_data": {"allowed_ips": []}, "is_enabled": True},
            )
            if not obj.additional_data:
                obj.additional_data = {"allowed_ips": []}
            existing_ips = set(obj.additional_data.get("allowed_ips", []))
            new_ips = set(ip_addresses)
            duplicates = new_ips & existing_ips
            if duplicates:
                messages.error(
                    request,
                    _("IP addresses already exist: %(ips)s")
                    % {"ips": ", ".join(duplicates)},
                )
            non_duplicates = new_ips - duplicates
            if non_duplicates:
                obj.additional_data["allowed_ips"] = list(existing_ips | non_duplicates)
                obj.save()
                messages.success(request, _("IP addresses saved successfully"))
            else:
                messages.info(
                    request,
                    _("All provided IP addresses are already in the allowed list."),
                )
            return HorillaRedirect(request)
    else:
        form = AttendanceAllowedIPForm()

    return render(
        request, "attendance/ip_restriction/restrict_form.html", {"form": form}
    )


@login_required
@require_http_methods(["POST"])
@permission_required("attendance.delete_attendance")
@company_setting
def delete_allowed_ips(request):
    """
    This function is used to delete the allowed ips for the active company.
    """
    company = get_session_company(request)
    try:
        ids = request.GET.getlist("id")
        obj = AttendanceAllowedIP.objects.filter(company_id=company).first()
        if obj:
            ips = (obj.additional_data or {}).get("allowed_ips", [])
            for id in ids:
                ips.pop(eval_validate(id))
            obj.additional_data["allowed_ips"] = ips
            obj.save()
        messages.success(request, _("IP address removed successfully"))
    except Exception:
        messages.error(request, _("Invalid id"))
    return redirect("allowed-ips")


@login_required
@permission_required("attendance.change_attendance")
@company_setting
def edit_allowed_ips(request):
    """
    This function is used to edit the allowed IPs for the active company.
    """
    company = get_session_company(request)
    obj = AttendanceAllowedIP.objects.filter(company_id=company).first()
    if not obj:
        messages.error(request, _("No allowed IPs found."))
        return redirect("allowed-ips")

    ips = (obj.additional_data or {}).get("allowed_ips", [])
    id = request.GET.get("id", request.POST.get("id"))

    try:
        id = int(id)
        if id < 0 or id >= len(ips):
            raise IndexError

        initial_ip = ips[id]
        form = AttendanceAllowedIPForm(initial={"ip_addresses": initial_ip})

        if request.method == "POST":
            form = AttendanceAllowedIPForm(request.POST)
            if form.is_valid():
                new_ip = form.cleaned_data["ip_addresses"][0]
                existing_ips = set(ips)
                if new_ip in existing_ips:
                    messages.error(request, _("IP address already exists."))
                else:
                    existing_ips.discard(initial_ip)
                    existing_ips.add(new_ip)
                    obj.additional_data["allowed_ips"] = list(existing_ips)
                    obj.save()
                    messages.success(request, _("IP address updated successfully"))
                return HorillaRedirect(request)

    except (TypeError, ValueError, IndexError):
        # A missing id (int(None) is a TypeError), a non-number or one outside
        # the list. There is no form to show, so go back to the list like
        # delete_allowed_ips does.
        messages.error(request, _("Invalid ID provided."))
        return redirect("allowed-ips")

    return render(
        request,
        "attendance/ip_restriction/restrict_form.html",
        {"form": form, "id": id},
    )
