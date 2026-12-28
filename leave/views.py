"""
views.py
"""

import ast
import calendar
import contextlib
import json
import math
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from io import BytesIO
from urllib.parse import parse_qs, unquote

import pandas as pd
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import ProtectedError, Q
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.html import format_html
from django.utils.translation import gettext as __
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods
from xhtml2pdf import pisa

from base.filters import PenaltyFilter
from base.forms import PenaltyAccountForm
from base.import_template_data import import_template_frame, write_import_xlsx
from base.methods import (
    check_manager,
    choosesubordinates,
    closest_numbers,
    employees_in_scope,
    eval_validate,
    export_data,
    filtersubordinates,
    filtersubordinatesemployeemodel,
    get_date_range,
    get_key_instances,
    get_pagination,
    is_holiday,
    parse_id_list,
    sortby,
)
from base.models import Holidays, PenaltyAccounts
from employee.models import Employee
from horilla.company_scope import (
    holds_everywhere,
    holds_permission_on,
    rows_or_own,
    work_where_held,
)
from horilla.decorators import (
    can_act_on_employee,
    company_setting,
    hx_request_required,
    logger,
    login_required,
    manager_can_enter,
    permission_required,
    scoped_manager_can_enter,
)
from horilla.group_by import group_by_queryset
from horilla.http.response import HorillaRedirect, with_bulk_result
from horilla.methods import (
    get_horilla_model_class,
    handle_no_permission,
    remove_dynamic_url,
)
from horilla.week import week_start
from horilla.write_rules import own_write_rule
from leave import forecast
from leave.decorators import *
from leave.filters import *
from leave.forms import *
from leave.methods import (
    attendance_days,
    decide_leave_cancellation,
    effective_requested_days,
    filter_conditional_leave_request,
    may_see_leave_balance,
    parse_excel_date,
    request_leave_cancellation,
    reset_available_leave,
    reset_balance_now,
    run_missed_resets,
)
from leave.models import *
from leave.services import (
    charge_leave_request,
    evaluate_leave_type_conditions,
    refund_leave_days,
)
from leave.threading import LeaveMailSendThread
from notifications.signals import notify


def generate_error_report(error_list, error_data, file_name):
    """
    Function used to generate error excle file for imported datas
    """
    for item in error_list:
        for key, value in error_data.items():
            if key in item:
                value.append(item[key])
            else:
                value.append(None)
    keys_to_remove = [
        key for key, value in error_data.items() if all(v is None for v in value)
    ]
    for key in keys_to_remove:
        del error_data[key]
    data_frame = pd.DataFrame(error_data, columns=error_data.keys())
    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'
    # Same plain .xlsx layout as the "Download Template" files
    write_import_xlsx(data_frame, response)

    def get_error_sheet(request):
        remove_dynamic_url(path_info)
        return response

    from leave.urls import path, urlpatterns

    path_info = f"error-sheet-{uuid.uuid4()}"
    urlpatterns.append(path(path_info, get_error_sheet, name=path_info))
    settings.DYNAMIC_URL_PATTERNS.append(path_info)
    path_info = f"leave/{path_info}"
    return path_info


def _leave_type_modal_response(
    request, form, template="leave/leave_type/leave_type_modal_form.html"
):
    """
    Render the two-step leave type form for the create / update modals.
    """
    context = {"form": form, "post_url": request.get_full_path()}
    return render(request, template, context)


def _leave_type_saved_response():
    """
    Close the modal, show the message and reload the leave type list.
    """
    from horilla_views.generic.cbv.views import HorillaFormView

    # HttpResponse() already reloads the open list (.reload-record), keeping
    # its search and filters.
    return HorillaFormView.HttpResponse()


@login_required
@permission_required("leave.add_leavetype")
def leave_type_creation(request):
    """
    function used to create leave type (opens in a modal).

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return the leave type modal form
    POST : save and close the modal, or re-render the form with errors
    """
    if request.headers.get("HX-Request") is None:
        return redirect("type-view")
    form = LeaveTypeForm()
    if request.method == "POST":
        form = LeaveTypeForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, _("New leave type Created.."))
            return _leave_type_saved_response()
    return _leave_type_modal_response(request, form)


# ---- Previous (full page) workflow, replaced by the modal above ----
# @login_required
# @permission_required("leave.add_leavetype")
# def leave_type_creation(request):
#     """
#     function used to create leave type.
#
#     Parameters:
#     request (HttpRequest): The HTTP request object.
#
#     Returns:
#     GET : return leave type creation template
#     POST : return leave view
#     """
#     is_htmx = request.headers.get("HX-Request") is not None
#     form = LeaveTypeForm()
#     if request.method == "POST":
#         form = LeaveTypeForm(request.POST, request.FILES)
#         if form.is_valid():
#             leave_type = form.save()
#             messages.success(request, _("New leave type Created.."))
#             update_url = reverse("type-update", kwargs={"id": leave_type.id})
#             if is_htmx:
#                 response = HttpResponse("", status=200)
#                 response["HX-Redirect"] = update_url
#                 return response
#             return redirect(update_url)
#     return render(request, "leave/leave_type/leave_type_creation.html", {"form": form})


def paginator_qry(qryset, page_number):
    """
    function used to paginate query set
    """
    paginator = Paginator(qryset, get_pagination())
    qryset = paginator.get_page(page_number)
    return qryset


@login_required
@permission_required("leave.view_leavetype")
def leave_type_view(request):
    """
    function used to view leave type.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave type template
    """

    queryset = LeaveType.objects.all().exclude(is_compensatory_leave=True)
    if (
        LeaveGeneralSetting.objects.first()
        and LeaveGeneralSetting.objects.first().compensatory_leave
    ):
        queryset = LeaveType.objects.all()
    page_number = request.GET.get("page")
    page_obj = paginator_qry(queryset, page_number)
    previous_data = request.GET.urlencode()
    leave_type_filter = LeaveTypeFilter()
    requests_ids = json.dumps(list(queryset.values_list("id", flat=True)))
    if not queryset.exists():
        template_name = "leave/leave_type/leave_type_empty_view.html"
    else:
        template_name = "leave/leave_type/leave_type_view.html"
    return render(
        request,
        template_name,
        {
            "leave_types": page_obj,
            "form": leave_type_filter.form,
            "pd": previous_data,
            "requests_ids": requests_ids,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("leave.view_leavetype")
def leave_type_individual_view(request, id):
    """
    function used to view one leave type.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return one leave type view template
    """
    leave_type = LeaveType.find(id)
    requests_ids_json = request.GET.get("instances_ids")
    compensatory = request.GET.get("compensatory")
    context = {"leave_type": leave_type, "compensatory": compensatory}
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, id)
        context["previous"] = previous_id
        context["next"] = next_id
        context["requests_ids"] = requests_ids_json
    return render(request, "leave/leave_type/leave_type_individual_view.html", context)


@login_required
@hx_request_required
@permission_required("leave.view_leavetype")
def leave_type_filter(request):
    """
    function used to filter view leave type.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave types template
    """
    queryset = LeaveType.objects.all()
    page_number = request.GET.get("page")
    leave_type_filter = LeaveTypeFilter(request.GET, queryset).qs
    page_obj = paginator_qry(leave_type_filter, page_number)
    previous_data = request.GET.urlencode()
    requests_ids = json.dumps(list(leave_type_filter.values_list("id", flat=True)))
    data_dict = parse_qs(previous_data)
    get_key_instances(LeaveType, data_dict)
    return render(
        request,
        "leave/leave_type/leave_types.html",
        {
            "leave_types": page_obj,
            "pd": previous_data,
            "filter_dict": data_dict,
            "requests_ids": requests_ids,
        },
    )


@login_required
@permission_required("leave.change_leavetype")
def leave_type_update(request, id, **kwargs):
    """
    function used to update leave type (opens in a modal).

    request (HttpRequest): The HTTP request object.
    id : leave type id

    Returns:
    GET : return the leave type modal form
    POST : save and close the modal, or re-render the form with errors
    """
    try:
        leave_type = LeaveType.objects.get(id=id)
    except (LeaveType.DoesNotExist, OverflowError, ValueError):
        messages.error(request, _("Leave type not found"))
        return redirect("type-view")
    if request.headers.get("HX-Request") is None:
        if request.GET.get("compensatory"):
            return redirect(compensatory_leave_settings_view)
        return redirect("type-view")
    form = LeaveTypeForm(instance=leave_type)
    if request.method == "POST":
        form = LeaveTypeForm(request.POST, request.FILES, instance=leave_type)
        if form.is_valid():
            form.save()
            messages.success(request, _("Leave type is updated successfully.."))
            return _leave_type_saved_response()
    return _leave_type_modal_response(request, form)


# ---- Previous (full page) workflow, replaced by the modal above ----
# @login_required
# @permission_required("leave.change_leavetype")
# def leave_type_update(request, id, **kwargs):
#     """
#     function used to update leave type.
#
#     request (HttpRequest): The HTTP request object.
#     id : leave type id
#
#     Returns:
#     GET : return leave type update template
#     POST : return leave type view
#     """
#     try:
#         leave_type = LeaveType.objects.get(id=id)
#     except (LeaveType.DoesNotExist, OverflowError, ValueError):
#         messages.error(request, _("Leave type not found"))
#         return redirect("type-view")
#     is_htmx = request.headers.get("HX-Request") is not None
#     form = UpdateLeaveTypeForm(instance=leave_type)
#     compensatory = request.GET.get("compensatory")
#     redirect_url = reverse("type-view")
#     if compensatory:
#         redirect_url = compensatory_leave_settings_view
#     if request.method == "POST":
#         form_data = UpdateLeaveTypeForm(
#             request.POST, request.FILES, instance=leave_type
#         )
#         if form_data.is_valid():
#             form_data.save()
#             messages.success(request, _("Leave type is updated successfully.."))
#             if is_htmx:
#                 response = HttpResponse("", status=200)
#                 response["HX-Trigger"] = json.dumps(
#                     {"reloadLeaveTypeList": {"target": "body"}}
#                 )
#                 return response
#             return redirect(redirect_url)
#         form = form_data
#     context = {
#         "form": form,
#         "title": _("Update Leave Type"),
#         "post_url": request.get_full_path(),
#         "is_htmx": is_htmx,
#     }
#     return render(request, "leave/leave_type/leave_type_update_page.html", context)


@login_required
@require_http_methods(["POST"])
@permission_required("leave.delete_leavetype")
def leave_type_delete(request, obj_id):
    """
    function used to delete leave type.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave type id

    Returns:
    GET : return leave type view template
    """
    try:
        LeaveType.objects.get(id=obj_id).delete()
        messages.success(request, _("Leave type deleted successfully.."))
    except (LeaveType.DoesNotExist, OverflowError, ValueError):
        messages.error(request, _("Leave type not found."))
    except ProtectedError as e:
        models_verbose_name_sets = set()
        for obj in e.protected_objects:
            models_verbose_name_sets.add(__(obj._meta.verbose_name))
        models_verbose_name_str = (",").join(models_verbose_name_sets)
        messages.error(
            request,
            _(
                "This leave types are already in use for {}".format(
                    models_verbose_name_str
                )
            ),
        )
    if request.META.get("HTTP_HX_REQUEST") == "true":
        if request.META.get("HTTP_HX_TARGET") == "objectDetailsModalTarget":
            instances_ids = request.GET.get("instances_ids")
            instances_list = json.loads(instances_ids)
            if obj_id in instances_list:
                instances_list.remove(obj_id)
            previous_instance, next_instance = closest_numbers(
                json.loads(instances_ids), obj_id
            )
            return redirect(
                f"/leave/leave-type-individual-view/{next_instance}?instances_ids={instances_list}"
            )
        return redirect(f"/leave/type-filter?{request.GET.urlencode()}")
    return redirect(reverse("type-view"))


@login_required
@hx_request_required
@manager_can_enter("leave.add_leaverequest")
def get_employee_leave_types(request):
    employee_id = request.GET.get("employee_id")
    if employee_id and not may_see_leave_balance(request, employee_id):
        return handle_no_permission(request)
    form = (
        LeaveRequestUpdationForm()
        if request.GET.get("form")
        and request.GET.get("form") == "LeaveRequestUpdationForm"
        else LeaveRequestCreationForm()
    )

    if employee_id:
        employee = get_object_or_404(Employee, id=employee_id)
        assigned_leave_types = LeaveType.objects.filter(
            id__in=employee.available_leave.values_list("leave_type_id", flat=True)
        )
        form.fields["leave_type_id"].queryset = assigned_leave_types
    else:
        form.fields["leave_type_id"].queryset = LeaveType.objects.none()

    leave_type_field_html = render_to_string(
        "leave/leave_request/leave_type_field.html",
        {
            "form": form,
            "field_name": "leave_type_id",
            "field": form.fields["leave_type_id"],
        },
    )
    return HttpResponse(leave_type_field_html)


def multiple_approvals_check(id):
    # In approval order: the last manager in this list is the one whose approval completes the request.
    approvals = (
        LeaveRequestConditionApproval.objects.filter(leave_request_id=id)
        .select_related("manager_id")
        .order_by("sequence")
    )
    requested_query = approvals.filter(is_approved=False).order_by("sequence")
    approved_query = approvals.filter(is_approved=True).order_by("sequence")
    managers = []
    for manager in approvals:
        managers.append(manager.manager_id)
    if approvals.exists():
        result = {
            "managers": managers,
            "approved": approved_query,
            "requested": requested_query,
            "approvals": approvals,
        }
    else:
        result = False
    return result


@login_required
@hx_request_required
@manager_can_enter("leave.add_leaverequest")
def leave_request_creation(request, type_id=None, emp_id=None):
    """
    function used to create leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave request form template
    POST : return leave request view
    """
    referer_parts = [
        part for part in request.META.get("HTTP_REFERER").split("/") if part != ""
    ]
    if request.GET.urlencode().startswith("pd="):
        previous_data = unquote(request.GET.urlencode())[len("pd=") :]
    else:
        request_copy = request.GET.copy()
        if "confirm" in request_copy:
            request_copy.pop("confirm")
        previous_data = request_copy.urlencode()

    form = LeaveRequestCreationForm()
    if request:
        employee_qs = form.fields["employee_id"].queryset
        post_emp_id = request.POST.get("employee_id")
        employee = employee_qs.filter(id=post_emp_id).first() or (
            request.user.employee_get
            if request.user.employee_get in employee_qs
            else employee_qs.first()
        )

        if employee:
            leave_type_ids = employee.available_leave.values_list(
                "leave_type_id", flat=True
            )
            assigned_leave_types = LeaveType.objects.filter(id__in=leave_type_ids)

            form.fields["leave_type_id"].queryset = assigned_leave_types

    if type_id and emp_id:
        initial_data = {
            "leave_type_id": type_id,
            "employee_id": emp_id,
        }
        form = LeaveRequestCreationForm(initial=initial_data)

    form = choosesubordinates(request, form, "leave.add_leaverequest")
    if request.method == "POST":
        form = LeaveRequestCreationForm(request.POST, request.FILES)
        # Set the queryset again on the bound form for the validation
        form.fields["leave_type_id"].queryset = assigned_leave_types
        form = choosesubordinates(request, form, "leave.add_leaverequest")
        if form.is_valid():
            leave_request = form.save(commit=False)
            save = True

            if leave_request.leave_type_id.require_approval == "no":
                employee_id = leave_request.employee_id
                leave_type_id = leave_request.leave_type_id
                available_leave = AvailableLeave.objects.get(
                    leave_type_id=leave_type_id, employee_id=employee_id
                )
                leave_request.created_by = request.user.employee_get
                leave_request.save()
                charge_leave_request(leave_request, available_leave)
                leave_request.status = "approved"
            if save:
                leave_request.created_by = request.user.employee_get
                leave_request.save()
                try:
                    available_leave.save()
                except:
                    pass

                if multiple_approvals_check(leave_request.id):
                    conditional_requests = multiple_approvals_check(leave_request.id)
                    managers = []
                    for manager in conditional_requests["managers"]:
                        managers.append(manager.employee_user_id)
                    with contextlib.suppress(Exception):
                        notify.send(
                            request.user.employee_get,
                            recipient=managers[0],
                            verb=gettext_noop(
                                "You have a new leave request to validate."
                            ),
                            icon="people-circle",
                            redirect=f"/leave/request-view?id={leave_request.id}",
                        )

                mail_thread = LeaveMailSendThread(
                    request, leave_request, type="request"
                )
                mail_thread.start()
                messages.success(request, _("Leave request created successfully.."))
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        verb=gettext_noop(
                            "New leave request created for %(employee)s."
                        ),
                        verb_params={"employee": str(leave_request.employee_id)},
                        icon="people-circle",
                        redirect=reverse("request-view") + f"?id={leave_request.id}",
                    )
                form = LeaveRequestCreationForm()
                if referer_parts[-2] == "employee-view":
                    return HorillaRedirect(request)

            leave_requests = LeaveRequest.objects.all()
            if len(leave_requests) == 1:
                return HorillaRedirect(request)
    referrer = request.META.get("HTTP_REFERER", "")
    referrer = "/" + "/".join(referrer.split("/")[3:])
    if referrer == "/":
        hx_url = reverse("leave-request-and-approve")
        hx_target = "#leaveApproveCardBody"
    else:
        hx_url = "/leave/request-filter?"
        hx_target = "#leaveRequest"
    return render(
        request,
        "leave/leave_request/leave_request_form.html",
        {
            "form": form,
            "pd": previous_data,
            "hx_url": hx_url,
            "hx_target": hx_target,
        },
    )


@login_required
@manager_can_enter("leave.view_leaverequest")
def leave_request_view(request):
    """
    function used to view leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave request view template
    """
    queryset = LeaveRequestFilter(request.GET).qs.order_by("-id").distinct()
    multiple_approvals = filter_conditional_leave_request(request).distinct()
    normal_requests = filtersubordinates(request, queryset, "leave.view_leaverequest")

    if not request.user.is_superuser:
        multi_approve_requests = LeaveRequestConditionApproval.objects.filter(
            is_approved=False, is_rejected=False
        )

        multi_ids = [request.leave_request_id.id for request in multi_approve_requests]

        # Create a new list excluding leave requests with IDs in multi_ids
        normal_requests = [
            leave.id for leave in normal_requests if leave.id not in multi_ids
        ]

        # Convert the list of IDs back to a queryset
        normal_requests = LeaveRequest.objects.filter(id__in=normal_requests).distinct()

    queryset = normal_requests | multiple_approvals
    page_number = request.GET.get("page")
    page_obj = paginator_qry(queryset, page_number)
    leave_request_filter = LeaveRequestFilter()

    # Fetching leave requests
    leave_requests = queryset

    leave_requests_with_interview = []
    if apps.is_installed("recruitment"):
        for leave_request in leave_requests:

            # Fetch interviews for the employee within the requested leave period
            InterviewSchedule = get_horilla_model_class(
                app_label="recruitment", model="interviewschedule"
            )

            interviews = InterviewSchedule.objects.filter(
                employee_id=leave_request.employee_id,
                interview_date__range=[
                    leave_request.start_date,
                    leave_request.end_date,
                ],
            )
            if interviews:
                # If interview exists then adding the leave request to the list
                leave_requests_with_interview.append(leave_request)

    requests = queryset.filter(status="requested").count()
    requests_ids = json.dumps(list(page_obj.object_list.values_list("id", flat=True)))
    approved_requests = queryset.filter(status="approved").count()
    rejected_requests = queryset.filter(status="cancelled").count()
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    get_key_instances(LeaveRequest, data_dict)
    return render(
        request,
        "leave/leave_request/request_view.html",
        {
            "leave_requests": page_obj,
            "pd": previous_data,
            "form": leave_request_filter.form,
            "requests": requests,
            "approved_requests": approved_requests,
            "rejected_requests": rejected_requests,
            "gp_fields": LeaveRequestReGroup.fields,
            "requests_ids": requests_ids,
            "current_date": date.today(),
            "filter_dict": data_dict,
            "leave_requests_with_interview": leave_requests_with_interview,
        },
    )


@login_required
@manager_can_enter("leave.view_leaverequest")
def leave_requests_export(request):
    if request.META.get("HTTP_HX_REQUEST") == "true":
        excel_column = LeaveRequestExportForm()
        export_filter = LeaveRequestFilter()
        context = {
            "excel_column": excel_column,
            "export_filter": export_filter.form,
        }

        return render(
            request,
            "leave/leave_request/leave_requests_export_filter.html",
            context=context,
        )
    return export_data(
        request=request,
        model=LeaveRequest,
        filter_class=LeaveRequestFilter,
        form_class=LeaveRequestExportForm,
        file_name="Leave_requests",
        perm="leave.view_leaverequest",
    )


def generate_leave_request_pdf(template_path, context, html=False):
    """
    Generate a PDF file from an HTML template and context data.

    Args:
        template_path (str): The path to the HTML template.
        context (dict): The context data to render the template.
        html (bool): If True, return raw HTML instead of a PDF.

    Returns:
        HttpResponse: A response with the generated PDF file or raw HTML.
    """
    try:
        html_content = render_to_string(template_path, context)

        if html:
            return HttpResponse(html_content)

        result = BytesIO()
        pdf_status = pisa.CreatePDF(src=html_content, dest=result)

        if pdf_status.err:
            logger.error("Error creating PDF")
            return HttpResponse("Error generating PDF", status=500)

        response = HttpResponse(result.getvalue(), content_type="application/pdf")
        response["Content-Disposition"] = 'inline; filename="leave_request.pdf"'
        return response

    except Exception as e:
        logger.exception("Error generating PDF")
        return HttpResponse(f"Error generating PDF: {str(e)}", status=500)


@login_required
@manager_can_enter("leave.view_leaverequest")
def create_leave_report(request):
    """
    Generate a Leave Report as a PDF and return it in an HttpResponse.

    Args:
        request (HttpRequest): The request object.

    Returns:
        HttpResponse: A response containing the PDF content.
    """
    if request.META.get("HTTP_SEC_FETCH_MODE") == "navigate":
        return render(request, "405.html", status=405)
    employee_data = {}
    company_id = request.session.get("selected_company")
    if company_id == "all" or not company_id:
        company = Company.objects.all()
    else:
        company = Company.objects.filter(id=company_id).first()

    leave_requests = filtersubordinates(
        request,
        LeaveRequest.objects.filter(
            status__in=["approved", "cancel_requested"]
        ).select_related("employee_id", "leave_type_id"),
        "leave.view_leaverequest",
    )
    used_days_map = defaultdict(float)
    leave_request_map = defaultdict(list)

    for lreq in leave_requests:
        key = (
            lreq.employee_id.id,
            lreq.leave_type_id.id if lreq.leave_type_id else None,
        )
        used_days_map[key] += lreq.requested_days
        leave_request_map[lreq.employee_id.id].append(lreq)

    employees = filtersubordinatesemployeemodel(
        request, Employee.objects.all(), "leave.view_leaverequest"
    )

    for employee in employees:
        employee_id = employee.id
        emp_data = {
            "employee": employee,
            "total_leave_days": 0,
            "used_leave_days": 0,
            "remaining_leave_days": 0,
            "leave_requests": leave_request_map.get(employee_id, []),
            "leave_types_counted": set(),
            "new_hire": False,
        }

        work_info = getattr(employee, "employee_work_info", None)
        if work_info:
            hire_date = work_info.date_joining
            if hire_date and (date.today() - hire_date) <= timedelta(days=365):
                emp_data["new_hire"] = True

        assigned_leave_types = LeaveType.objects.filter(
            id__in=employee.available_leave.values_list("leave_type_id", flat=True)
        )

        for leave_type in assigned_leave_types:
            leave_type_id = leave_type.id

            if leave_type_id in emp_data["leave_types_counted"]:
                continue

            emp_data["leave_types_counted"].add(leave_type_id)

            total_days = leave_type.total_days or 0
            emp_data["total_leave_days"] += total_days

            used_days = used_days_map.get((employee_id, leave_type_id), 0)
            emp_data["used_leave_days"] += used_days

        emp_data["remaining_leave_days"] = (
            emp_data["total_leave_days"] - emp_data["used_leave_days"]
        )

        sorted_reqs = sorted(
            emp_data["leave_requests"],
            key=lambda x: (x.end_date - x.start_date).days,
            reverse=True,
        )
        for i in range(3):
            if i < len(sorted_reqs):
                emp_data[f"period{i+1}_start"] = sorted_reqs[i].start_date
                emp_data[f"period{i+1}_end"] = sorted_reqs[i].end_date
            else:
                emp_data[f"period{i+1}_start"] = ""
                emp_data[f"period{i+1}_end"] = ""

        employee_data[employee_id] = emp_data

    final_employee_data = list(employee_data.values())
    final_employee_data.sort(key=lambda x: x["employee"].get_full_name())

    context = {
        "employee_data": final_employee_data,
        "company_data": company,
        "report_creation_date": date.today(),
        "request": request,
    }

    template_path = "leave/leave_request/leave_request_pdf.html"
    return generate_leave_request_pdf(template_path, context=context, html=False)


@login_required
@hx_request_required
# @manager_can_enter("leave.view_leaverequest")
def leave_request_filter(request):
    """
    function used to filter leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave request view template
    """
    previous_data = request.GET.urlencode()
    queryset = LeaveRequestFilter(request.GET).qs.order_by("-id")

    # Fetching leave requests
    leave_requests = queryset

    leave_requests_with_interview = []
    if apps.is_installed("recruitment"):
        for leave_request in leave_requests:

            # Fetch interviews for the employee within the requested leave period
            InterviewSchedule = get_horilla_model_class(
                app_label="recruitment", model="interviewschedule"
            )

            interviews = InterviewSchedule.objects.filter(
                employee_id=leave_request.employee_id,
                interview_date__range=[
                    leave_request.start_date,
                    leave_request.end_date,
                ],
            )
            if interviews:
                # If interview exists then adding the leave request to the list
                leave_requests_with_interview.append(leave_request)

    field = request.GET.get("field")
    multiple_approvals = filter_conditional_leave_request(request)
    queryset = filtersubordinates(request, queryset, "leave.view_leaverequest")

    if not request.user.is_superuser:
        multi_approve_requests = LeaveRequestConditionApproval.objects.filter(
            is_approved=False, is_rejected=False
        )

        multi_ids = [request.leave_request_id.id for request in multi_approve_requests]

        # Create a new list excluding leave requests with IDs in multi_ids
        queryset = [leave.id for leave in queryset if leave.id not in multi_ids]

        # Convert the list of IDs back to a queryset
        queryset = LeaveRequest.objects.filter(id__in=queryset)

    queryset = queryset.distinct()
    multiple_approvals = multiple_approvals.distinct()

    queryset = queryset | multiple_approvals
    leave_request_filter = LeaveRequestFilter(request.GET, queryset).qs
    page_number = request.GET.get("page")
    template = ("leave/leave_request/leave_requests.html",)
    if request.GET.get("sortby"):
        leave_request_filter = sortby(request, leave_request_filter, "sortby")

    if field != "" and field is not None:
        leave_request_filter = group_by_queryset(
            leave_request_filter, field, request.GET.get("page"), "page"
        )
        list_values = [entry["list"] for entry in leave_request_filter]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)

        requests_ids = json.dumps(list(id_list))
        template = "leave/leave_request/group_by.html"

    else:
        leave_request_filter = paginator_qry(
            leave_request_filter, request.GET.get("page")
        )
        requests_ids = json.dumps(
            [instance.id for instance in leave_request_filter.object_list]
        )

    data_dict = []

    if not request.GET.get("dashboard"):
        data_dict = parse_qs(previous_data)
        get_key_instances(LeaveRequest, data_dict)

    if "status" in data_dict:
        status_list = data_dict["status"]
        if len(status_list) > 1:
            data_dict["status"] = [status_list[-1]]
    return render(
        request,
        template,
        {
            "leave_requests": leave_request_filter,
            "pd": previous_data,
            "filter_dict": data_dict,
            "field": field,
            "dashboard": request.GET.get("dashboard"),
            "requests_ids": requests_ids,
            "current_date": date.today(),
            "leave_requests_with_interview": leave_requests_with_interview,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("leave.change_leaverequest")
def leave_request_update(request, id):
    """
    function used to update leave request.
    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    if leave_request is None or not _may_act_on_leave_request(
        request, leave_request, "leave.change_leaverequest"
    ):
        return handle_no_permission(request)
    if request.method == "POST":
        form = LeaveRequestUpdationForm(
            request.POST, request.FILES, instance=leave_request
        )
        form = choosesubordinates(request, form, "leave.add_leaverequest")
        if form.is_valid():
            leave_request = form.save(commit=False)
            save = True

            if save:
                leave_request.save()
                messages.success(request, _("Leave request is updated successfully.."))
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        verb=gettext_noop("Leave request updated for %(employee)s."),
                        verb_params={"employee": str(leave_request.employee_id)},
                        icon="people-circle",
                        redirect=reverse("request-view") + f"?id={leave_request.id}",
                    )
                return HorillaRedirect(request)
    else:
        form = LeaveRequestUpdationForm(instance=leave_request)
        form = choosesubordinates(request, form, "leave.add_leaverequest")

    return render(
        request,
        "leave/leave_request/request_update_form.html",
        {
            "form": form,
            "id": id,
        },
    )


def _may_act_on_leave_request(request, leave_request, perm, owner_allowed=False):
    """
    Whether this user may act on this particular leave (or allocation) request.

    ``manager_can_enter`` only asks whether the user manages *anyone* (or is
    in *any* approval chain), so on its own it let every line manager act on
    every employee's request by id. The API had the same hole, fixed in
    GHSA-97wm-28fj-g4pj; this is the same rule for the web views: the
    permission, the employee's reporting manager, or a manager a
    multiple-approval condition nominated for this request.
    """
    if holds_permission_on(request.user, perm, leave_request):
        return True
    employee = request.user.employee_get
    if owner_allowed and leave_request.employee_id == employee:
        return True
    if check_manager(employee, leave_request):
        return True
    multiple_approvals = getattr(leave_request, "multiple_approvals", None)
    conditional = multiple_approvals() if multiple_approvals else None
    return bool(conditional) and employee in conditional["managers"]


def _comment_on(model, comment_id, request_id):
    """
    The comment, but only if it belongs to the request named in the URL.

    The file-upload branch took a comment id from the query string and attached
    files to whichever comment that was, so access to one request's comments
    was enough to add files to another's. A missing or non-numeric id is
    refused here too, instead of raising.
    """
    if not str(comment_id or "").isdigit():
        return None
    return model.objects.filter(id=comment_id, request_id=request_id).first()


def _leave_decision_denied(request):
    """Denial in the shape the approve/reject callers read: the leave list
    and the calendar take the outcome from HX-Trigger's horillaMessage."""
    if not request.headers.get("HX-Request"):
        return handle_no_permission(request)
    response = HttpResponse("", status=200)
    response["HX-Trigger"] = json.dumps(
        {
            "horillaMessage": {
                "level": "error",
                "text": str(_("You don't have permission.")),
            }
        }
    )
    return response


@login_required
@require_http_methods(["POST"])
@hx_request_required
@manager_can_enter("leave.delete_leaverequest")
def leave_request_delete(request, id):
    """
    function used to delete leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id

    Returns:
    GET : return leave request view template
    """
    previous_data = request.GET.urlencode()
    try:
        leave_request = LeaveRequest.objects.get(id=id)
        if not _may_act_on_leave_request(
            request, leave_request, "leave.delete_leaverequest", owner_allowed=True
        ):
            return handle_no_permission(request)
        messages.success(request, _("Leave request deleted successfully.."))
        leave_request.delete()
    except (LeaveRequest.DoesNotExist, OverflowError, ValueError):
        messages.error(request, _("Leave request not found."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))
    hx_target = request.META.get("HTTP_HX_TARGET", None)
    if hx_target == "leaveRequest":
        leave_requests = LeaveRequest.objects.all()
        if leave_requests.exists():
            return redirect(f"/leave/request-filter?{previous_data}")
        else:
            return HorillaRedirect(request)
    return redirect(reverse("request-filter"))


def _days(value):
    return f"{round(value or 0, 2):g}"


def _leave_shortage(request, leave_request, available_leave, result):
    """What the "No Available Leave" alert shows when a request does not fit the balance of its end date."""
    now = forecast.balance_on(
        available_leave, timezone.localdate(), exclude=leave_request
    )
    can_reset = bool(
        result.can_reset_now
        and holds_permission_on(
            request.user, "leave.change_availableleave", leave_request
        )
        and leave_request.employee_id != request.user.employee_get
    )
    lines = [
        [_("Employee"), str(leave_request.employee_id)],
        [_("Leave Type"), str(leave_request.leave_type_id)],
        [_("Requested Days"), _days(leave_request.requested_days)],
        [_("Ends On"), leave_request.end_date.strftime("%d %b %Y")],
        [_("Balance Now"), _days(now.total)],
    ]
    if result.balance.resets:
        lines.append([_("Balance On End Date"), _days(result.balance.total)])
    lines.append([_("Short By"), _days(result.shortfall)])
    return {
        "title": str(_("No Available Leave")),
        "message": str(
            _("Reset The Balance Now And Approve This Leave?")
            if can_reset
            else _("The Balance Does Not Cover This Leave.")
        ),
        "lines": [[str(a), str(b)] for a, b in lines],
        "can_reset": can_reset,
        "url": request.path,
        "confirm": str(_("Reset Now & Approve")),
        "cancel": str(_("Cancel")),
    }


def _reset_to_approve(request, available_leave, leave_request):
    """
    Reset the balance today so a request that doesn't fit can be approved from the fresh one. Rolled back, and
    ``None`` returned, if it still would not fit. Otherwise returns the new check.
    """
    try:
        with transaction.atomic():
            reset_balance_now(
                available_leave, gettext_noop("Leave reset early to approve a request")
            )
            result = forecast.check(
                available_leave,
                leave_request.end_date,
                leave_request.requested_days,
                exclude=leave_request,
            )
            if not result.ok:
                raise ValueError("still short")
            approver = request.user.employee_get
            if approver:
                LeaverequestComment.objects.create(
                    request_id=leave_request,
                    employee_id=approver,
                    comment=_("Balance reset early to approve this request"),
                )
            return result
    except ValueError:
        available_leave.refresh_from_db()
        return None


@login_required
@require_http_methods(["GET", "POST"])
@manager_can_enter("leave.change_leaverequest")
def leave_request_approve(request, id, emp_id=None, summary_first=True):
    """
    function used to approve a leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id
    emp_id : employee id if the approval operation comes from "/employee/employee-view/{employee_id}/" template.
    summary_first : False when the caller already confirmed (bulk approval).


    Returns:
    POST : If `emp_id` is provided, it returns to the "/employee/employee-view/{employee_id}/" template after approval.
          Otherwise, it returns to the default leave request view template.
    GET : only the summary of a forecasted leave (?summary=1); a GET never approves.
    """
    if request.method != "POST" and not request.GET.get("summary"):
        return HttpResponseNotAllowed(["POST"])
    leave_request = LeaveRequest.find(id)
    if not leave_request:
        return HorillaRedirect(
            request, message=_("No leave request found matching the query.")
        )
    if not _may_act_on_leave_request(
        request, leave_request, "leave.change_leaverequest"
    ):
        return _leave_decision_denied(request)
    if leave_request.status == "cancel_requested":
        # Re-approving would deduct the days a second time.
        return _cancellation_response(
            request,
            "error",
            _("Decide on the pending cancellation request instead."),
        )
    employee_id = leave_request.employee_id
    if not request.user.is_superuser:
        if employee_id == request.user.employee_get:
            messages.error(request, _("You cannot approve your own leave request."))
            if emp_id is not None:
                employee_id = emp_id
                return redirect(f"/employee/employee-view/{employee_id}/")
            return HorillaRedirect(request)
    leave_type_id = leave_request.leave_type_id
    try:
        available_leave = AvailableLeave.objects.get(
            leave_type_id=leave_type_id, employee_id=employee_id
        )
    except AvailableLeave.DoesNotExist:
        messages.error(
            request,
            _("No available leave record found for this employee and leave type."),
        )
        if request.headers.get("HX-Request"):
            response = HttpResponse("", status=200)
            response["HX-Trigger"] = json.dumps(
                {
                    "reloadLeaveRequestList": {"target": "body"},
                    "horillaMessage": {
                        "level": "error",
                        "text": str(
                            _(
                                "No available leave record found for this employee and leave type."
                            )
                        ),
                    },
                }
            )
            return response
        return HorillaRedirect(request)

    send_notification = False
    approved = False
    error_message = ""
    shortage = None
    if leave_request.status != "approved":
        # Judged by the balance of the day the leave ends, after any reset before it.
        balance_check = forecast.check(
            available_leave,
            leave_request.end_date,
            leave_request.requested_days,
            exclude=leave_request,
        )
        if (
            not balance_check.ok
            and request.method == "POST"
            and request.POST.get("reset_now")
            and balance_check.can_reset_now
            and holds_permission_on(
                request.user, "leave.change_availableleave", leave_request
            )
        ):
            balance_check = (
                _reset_to_approve(request, available_leave, leave_request)
                or balance_check
            )
        if (
            balance_check.ok
            and balance_check.ahead
            and summary_first
            and request.headers.get("HX-Request")
            and not request.GET.get("confirm")
            and not request.POST.get("reset_now")
        ):
            # A forecasted leave brings the balance forward, so the approver sees the summary first.
            if request.GET.get("summary"):
                return render(
                    request,
                    "leave/leave_request/forecast_approve_summary.html",
                    {
                        "leave_request": leave_request,
                        "report": _forecast_report(
                            available_leave,
                            leave_request.end_date,
                            leave_request.requested_days,
                            leave_request.pk,
                        ),
                        "approve_url": request.path,
                    },
                )
            response = HttpResponse("", status=200)
            response["HX-Trigger"] = json.dumps(
                {
                    "leaveForecastSummary": {
                        "title": str(_("Approve Forecasted Leave")),
                        "url": request.path + "?summary=1",
                    }
                }
            )
            return response
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if balance_check.ok:
            charge_leave_request(
                leave_request,
                available_leave,
                carryforward_first=True,
                result=balance_check,
            )
            leave_request.status = "approved"
            if not leave_request.multiple_approvals():
                leave_request.save()
                available_leave.save()
                send_notification = True
                approved = True
            else:
                if request.user.is_superuser:
                    LeaveRequestConditionApproval.objects.filter(
                        leave_request_id=leave_request
                    ).update(is_approved=True)
                    leave_request.save()
                    available_leave.save()
                    send_notification = True
                    approved = True
                else:
                    conditional_requests = leave_request.multiple_approvals()
                    approver = next(
                        (
                            manager
                            for manager in conditional_requests["managers"]
                            if manager == request.user.employee_get
                        ),
                        None,
                    )
                    condition_approval = LeaveRequestConditionApproval.objects.filter(
                        manager_id=approver, leave_request_id=leave_request
                    ).first()
                    if condition_approval is None:
                        error_message = str(
                            _("You are not an approver for this leave request.")
                        )
                        messages.error(request, error_message)
                    else:
                        condition_approval.is_approved = True
                        managers = []
                        for manager in conditional_requests["managers"]:
                            managers.append(manager.employee_user_id)
                        if len(managers) > condition_approval.sequence:
                            with contextlib.suppress(Exception):
                                notify.send(
                                    request.user.employee_get,
                                    recipient=managers[condition_approval.sequence],
                                    verb=gettext_noop(
                                        "You have a new leave request to validate."
                                    ),
                                    icon="people-circle",
                                    redirect=f"/leave/request-view?id={leave_request.id}",
                                )
                        condition_approval.save()
                        approved = True
                        if approver == conditional_requests["managers"][-1]:
                            leave_request.save()
                            available_leave.save()
                            send_notification = True
            if approved:
                messages.success(request, _("Leave request approved successfully.."))
                if send_notification:
                    with contextlib.suppress(Exception):
                        notify.send(
                            request.user.employee_get,
                            recipient=leave_request.employee_id.employee_user_id,
                            verb=gettext_noop("Your Leave request has been approved"),
                            icon="people-circle",
                            redirect=reverse("user-request-view")
                            + f"?id={leave_request.id}",
                        )
                    mail_thread = LeaveMailSendThread(
                        request, leave_request, type="approve"
                    )
                    mail_thread.start()
        else:
            shortage = _leave_shortage(
                request, leave_request, available_leave, balance_check
            )
            error_message = str(
                _(f"{employee_id} dont have enough leave days to approve the request..")
            )
            if not request.headers.get("HX-Request"):
                messages.error(request, error_message)
    else:
        error_message = str(_("Leave request already approved"))
        messages.error(request, error_message)
    if request.headers.get("HX-Request"):
        response = HttpResponse("", status=200)
        trigger_data = {"reloadLeaveRequestList": {"target": "body"}}
        if shortage:
            trigger_data = {"leaveBalanceShort": shortage}
        elif approved:
            trigger_data["horillaMessage"] = {
                "level": "success",
                "text": str(_("Leave request approved successfully..")),
            }
        elif error_message:
            trigger_data["horillaMessage"] = {
                "level": "error",
                "text": error_message,
            }
        response["HX-Trigger"] = json.dumps(trigger_data)
        return response
    if emp_id is not None:
        employee_id = emp_id
        return redirect(f"/employee/employee-view/{employee_id}/")
    return HorillaRedirect(request)


def _posted_ids(request):
    """
    Ids posted either as repeated "ids" params or as one JSON list.
    """
    raw = request.POST.getlist("ids") or request.POST.getlist("request_ids")
    if len(raw) == 1 and raw[0].strip().startswith("["):
        try:
            raw = json.loads(raw[0])
        except ValueError:
            raw = []
    ids = []
    for value in raw:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    return ids


@login_required
@manager_can_enter("leave.change_leaverequest")
def leave_request_bulk_approve(request):
    """
    Approve a bulk of leave requests. Reports how many ended up approved
    (X-Hlv-Bulk-Result); the browser shows them in a result dialog.
    """
    if request.method != "POST":
        return HorillaRedirect(request)
    request_ids = _posted_ids(request)
    pending = []
    for request_id in request_ids:
        leave_request = LeaveRequest.objects.filter(id=request_id).first()
        # A request may not be approved by its own employee (superusers may).
        if leave_request is None or (
            not request.user.is_superuser
            and leave_request.employee_id == request.user.employee_get
        ):
            continue
        if leave_request.status == "requested" and (
            leave_request.start_date >= datetime.today().date()
            or holds_permission_on(
                request.user, "leave.change_leaverequest", leave_request
            )
        ):
            pending.append(leave_request.id)
    for request_id in pending:
        leave_request_approve(request, request_id, summary_first=False)
    done = LeaveRequest.objects.filter(id__in=pending, status="approved").count()
    return with_bulk_result(
        JsonResponse({"message": "Success"}), done, len(request_ids) - done
    )


def _reject_leave_request(request, leave_request, reason):
    """
    Reject one leave request: give the approved days back, record the reason as a
    comment, notify and mail the employee. Returns False when it was already
    rejected. Shared by the single and the bulk reject views.
    """
    if leave_request.status in ["rejected", "cancel_requested"]:
        return False
    employee_id = leave_request.employee_id
    leave_type_id = leave_request.leave_type_id
    available_leave = AvailableLeave.objects.get(
        leave_type_id=leave_type_id, employee_id=employee_id
    )
    refund_leave_days(leave_request, available_leave)
    leave_request.status = "rejected"
    leave_request.leave_clashes_count = 0

    if leave_request.multiple_approvals() and not request.user.is_superuser:
        conditional_requests = leave_request.multiple_approvals()
        approver = [
            manager
            for manager in conditional_requests["managers"]
            if manager.employee_user_id == request.user
        ]
        condition_approval = LeaveRequestConditionApproval.objects.filter(
            manager_id=approver[0], leave_request_id=leave_request
        ).first()
        condition_approval.is_approved = False
        condition_approval.is_rejected = True
        condition_approval.save()

    leave_request.reject_reason = reason
    leave_request.save()
    available_leave.save()
    comment = LeaverequestComment()
    comment.request_id = leave_request
    comment.employee_id = request.user.employee_get
    comment.comment = leave_request.reject_reason
    comment.save()

    with contextlib.suppress(Exception):
        notify.send(
            request.user.employee_get,
            recipient=leave_request.employee_id.employee_user_id,
            verb=gettext_noop("Your leave request has been rejected."),
            icon="people-circle",
            redirect=reverse("user-request-view") + f"?id={leave_request.id}",
        )

    mail_thread = LeaveMailSendThread(request, leave_request, type="reject")
    mail_thread.start()
    return True


@login_required
@manager_can_enter("leave.change_leaverequest")
@require_http_methods(["POST"])
def leave_bulk_reject(request):
    """
    Reject a bulk of leave requests with one reason. Reports how many were
    rejected (X-Hlv-Bulk-Result); the browser shows them in a result dialog.
    """
    request_ids = _posted_ids(request)
    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        return with_bulk_result(
            JsonResponse({"message": "A rejection reason is required."}, status=400),
            0,
            len(request_ids),
        )

    done = 0
    for request_id in request_ids:
        leave_request = LeaveRequest.objects.filter(id=request_id).first()
        if leave_request is None or not _may_act_on_leave_request(
            request, leave_request, "leave.change_leaverequest"
        ):
            continue
        try:
            if _reject_leave_request(request, leave_request, reason):
                done += 1
        except (AvailableLeave.DoesNotExist, IndexError, AttributeError):
            continue  # no leave balance / not an approver: counted as failed
    return with_bulk_result(
        JsonResponse({"message": "Success"}), done, len(request_ids) - done
    )


@login_required
@hx_request_required
@manager_can_enter("leave.change_leaverequest")
def leave_request_cancel(request, id, emp_id=None):
    """
    function used to Reject leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id
    emp_id : employee id if the cancel operation comes from "/employee/employee-view/{employee_id}/" template.

    Returns:
    GET : If `emp_id` is provided, it returns to the "/employee/employee-view/{employee_id}/" template after cancel.
          Otherwise, it returns to the default leave request view template.

    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    if leave_request is None or not _may_act_on_leave_request(
        request, leave_request, "leave.change_leaverequest"
    ):
        return _leave_decision_denied(request)
    if leave_request.status == "cancel_requested":
        return _cancellation_response(
            request,
            "error",
            _("Decide on the pending cancellation request instead."),
        )
    form = RejectForm()
    if request.method == "POST":
        form = RejectForm(request.POST)
        if form.is_valid():
            employee_id = leave_request.employee_id
            if _reject_leave_request(
                request, leave_request, form.cleaned_data["reason"]
            ):
                messages.success(request, _("Leave request rejected successfully.."))
            else:
                messages.error(request, _("Leave request already rejected."))

            if request.headers.get("HX-Request"):
                response = HttpResponse("", status=200)
                response["HX-Trigger"] = json.dumps(
                    {
                        "reloadLeaveRequestList": {"target": "body"},
                        "horillaMessage": {
                            "level": "success",
                            "text": str(_("Leave request rejected successfully..")),
                        },
                    }
                )
                return response
            if emp_id is not None:
                employee_id = emp_id
                return redirect(f"/employee/employee-view/{employee_id}/")
            return HorillaRedirect(request)
    return render(
        request, "leave/leave_request/cancel_form.html", {"form": form, "id": id}
    )


@login_required
@hx_request_required
@own_write_rule("own leave request")
def user_leave_cancel(request, id):
    """
    function used by an employee to request cancellation of an approved leave.

    The leave is not cancelled here: it moves from "approved" to
    "cancel_requested" and stays in force until a manager approves the
    cancellation (leave_cancellation_approve) or rejects it
    (leave_cancellation_reject).

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id

    Returns:
    GET : the cancellation reason form.
    POST : redirects to the default my leave request view template.
    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    if not leave_request:
        return HttpResponse()
    employee_id = leave_request.employee_id
    if not (
        request.user.is_superuser or employee_id.employee_user_id_id == request.user.id
    ):
        messages.error(request, _("You don't have the permission."))
        return HorillaRedirect(request)
    if (
        leave_request.status != "approved"
        or leave_request.end_date < date.today()
        or leave_request.cancellation_requested
    ):
        if leave_request.status == "cancel_requested":
            messages.error(
                request, _("A cancellation request is already pending for this leave.")
            )
        elif leave_request.cancellation_requested:
            messages.error(
                request,
                _("A cancellation has already been requested for this leave."),
            )
        else:
            messages.error(request, _("You can't cancel this leave request."))
        return HorillaRedirect(request)
    form = RejectForm(request.POST or None)
    form.fields["reason"].widget.attrs["placeholder"] = _("Reason for Cancellation")
    if request.method == "POST":
        if form.is_valid():
            leave_request, error = request_leave_cancellation(
                id, form.cleaned_data["reason"], request.user.employee_get
            )
            if error:
                messages.error(request, error)
                return HorillaRedirect(request)
            messages.success(request, _("Leave cancellation requested successfully.."))
            approver = employee_id.get_reporting_manager()
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=approver.employee_user_id,
                    verb=gettext_noop(
                        "%(employee)s has requested to cancel an approved leave."
                    ),
                    verb_params={"employee": str(employee_id)},
                    icon="people-circle",
                    redirect=reverse("request-view") + f"?id={leave_request.id}",
                )
            mail_thread = LeaveMailSendThread(request, leave_request, type="cancel")
            mail_thread.start()
            return HorillaRedirect(request)
    return render(
        request,
        "leave/leave_request/user_cancel_form.html",
        {"form": form, "id": id},
    )


def _cancellation_response(request, level, text):
    """Reload the leave lists and flash the outcome, as the approve view does."""
    if level == "success":
        messages.success(request, text)
    else:
        messages.error(request, text)
    if request.headers.get("HX-Request"):
        response = HttpResponse("", status=200)
        response["HX-Trigger"] = json.dumps(
            {
                "reloadLeaveRequestList": {"target": "body"},
                "horillaMessage": {"level": level, "text": str(text)},
            }
        )
        return response
    return HorillaRedirect(request)


def _cancellation_decision_denied(request, leave_request):
    """The response refusing this user a cancellation decision, or None."""
    if leave_request is None:
        return _cancellation_response(
            request, "error", _("No leave request found matching the query.")
        )
    if not _may_act_on_leave_request(
        request, leave_request, "leave.change_leaverequest"
    ):
        return _leave_decision_denied(request)
    if (
        not request.user.is_superuser
        and leave_request.employee_id == request.user.employee_get
    ):
        return _cancellation_response(
            request,
            "error",
            _("You cannot decide on the cancellation of your own leave request."),
        )
    return None


def _decide_cancellation(request, id, approve, reason=""):
    """
    Shared body of the cancellation approve/reject views: permission and
    transition checks, then the decision under a row lock.
    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    denied = _cancellation_decision_denied(request, leave_request)
    if denied:
        return denied
    leave_request, error = decide_leave_cancellation(
        id, approve, request.user.employee_get, reason
    )
    if error:
        return _cancellation_response(request, "error", error)
    employee_id = leave_request.employee_id

    with contextlib.suppress(Exception):
        notify.send(
            request.user.employee_get,
            recipient=employee_id.employee_user_id,
            verb=(
                gettext_noop("Your leave cancellation request has been approved.")
                if approve
                else gettext_noop("Your leave cancellation request has been rejected.")
            ),
            icon="people-circle",
            redirect=reverse("user-request-view") + f"?id={leave_request.id}",
        )
    mail_thread = LeaveMailSendThread(
        request, leave_request, type="cancel_approve" if approve else "cancel_reject"
    )
    mail_thread.start()
    return _cancellation_response(
        request,
        "success",
        (
            _("Leave cancellation approved successfully..")
            if approve
            else _("Leave cancellation rejected successfully..")
        ),
    )


@login_required
@hx_request_required
@manager_can_enter("leave.change_leaverequest")
@require_http_methods(["POST"])
def leave_cancellation_approve(request, id):
    """Approve a pending cancellation: the leave becomes cancelled, days are given back."""
    return _decide_cancellation(request, id, approve=True)


@login_required
@hx_request_required
@manager_can_enter("leave.change_leaverequest")
@require_http_methods(["GET", "POST"])
def leave_cancellation_reject(request, id):
    """
    Reject a pending cancellation: the leave goes back to approved.

    GET : the rejection reason form.
    POST : record the reason and reject the cancellation.
    """
    form = RejectForm(request.POST or None)
    # The modal title carries the visible label; this keeps an accessible name on the textarea.
    form.fields["reason"].widget.attrs["aria-label"] = form.fields["reason"].label
    if request.method == "POST" and form.is_valid():
        return _decide_cancellation(
            request, id, approve=False, reason=form.cleaned_data["reason"]
        )
    denied = _cancellation_decision_denied(
        request, LeaveRequest.objects.filter(id=id).first()
    )
    if denied:
        return denied
    return render(
        request,
        "leave/leave_request/cancellation_reject_form.html",
        {"form": form, "id": id},
    )


@login_required
@hx_request_required
@manager_can_enter("leave.view_leaverequest")
def one_request_view(request, id):
    """
    function used to view one leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return one leave request view template
    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    if not leave_request:
        return HttpResponse()
    if not _may_act_on_leave_request(
        request, leave_request, "leave.view_leaverequest", owner_allowed=True
    ):
        return handle_no_permission(request)
    context = {
        "leave_request": leave_request,
        "current_date": date.today(),
        "dashboard": request.GET.get("dashboard"),
    }
    requests_ids_json = request.GET.get("instances_ids")

    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, id)
        context["previous"] = previous_id
        context["next"] = next_id
        context["requests_ids"] = requests_ids_json
    return render(request, "leave/leave_request/one_request_view.html", context)


@login_required
@hx_request_required
@manager_can_enter("leave.add_availableleave")
def leave_assign_one(request, obj_id):
    """
    Assigns leave types to employees.

    Parameters:
    request (HttpRequest): The HTTP request object.
    obj_id: ID of the leave type.

    Returns:
    GET: Renders the leave type assignment form template.
    POST: Processes and assigns the leave type to selected employees.
    """
    form = LeaveOneAssignForm()
    form = choosesubordinates(request, form, "leave.add_availableleave")

    # Fetch the leave type
    leave_type = LeaveType.objects.filter(id=obj_id).first()
    if not leave_type:
        messages.error(request, _("Leave type not found."))
        return render(
            request,
            "leave/leave_assign/leave_assign_one_form.html",
            {"form": form, "id": obj_id},
        )

    if request.method == "POST":
        if leave_type.is_compensatory_leave:
            messages.info(
                request, _("Compensatory leave type cannot be assigned manually.")
            )
            return render(
                request,
                "leave/leave_assign/leave_assign_one_form.html",
                {"form": form, "id": obj_id},
            )

        employee_ids = list(map(int, request.POST.getlist("employee_id")))
        if not employees_in_scope(request, employee_ids, "leave.add_availableleave"):
            return handle_no_permission(request)

        existing_leaves_set = set(
            AvailableLeave.objects.filter(
                leave_type_id=leave_type, employee_id__in=employee_ids
            ).values_list("employee_id", flat=True)
        )

        new_employee_ids = list(set(employee_ids) - existing_leaves_set)
        new_employees_qs = Employee.objects.filter(id__in=new_employee_ids)

        # Evaluate conditions before assignment
        condition_blocked = []
        eligible_employees = []
        for employee in new_employees_qs:
            is_eligible, error_msg = evaluate_leave_type_conditions(
                leave_type, employee
            )
            if is_eligible:
                eligible_employees.append(employee)
            else:
                condition_blocked.append((employee, error_msg))
                messages.warning(
                    request,
                    _("{employee}: {reason}").format(
                        employee=employee.get_full_name(), reason=error_msg
                    ),
                )

        assigned_count = 0
        if eligible_employees:
            available_leaves = []
            for employee in eligible_employees:
                leave = AvailableLeave(
                    leave_type_id=leave_type,
                    employee_id=employee,
                    available_days=leave_type.total_days,
                )
                if leave.reset_date is None:
                    if leave_type.reset:
                        leave.reset_date = leave.set_reset_date(
                            assigned_date=leave.assigned_date, available_leave=leave
                        )

                leave.expired_date = leave_type.initial_expiry_date(leave.assigned_date)

                leave.total_leave_days = max(
                    leave.available_days + leave.carryforward_days, 0
                )
                leave.carryforward_days = max(leave.carryforward_days, 0)
                available_leaves.append(leave)

            AvailableLeave.objects.bulk_create(available_leaves)
            assigned_count = len(available_leaves)

            messages.success(
                request,
                _("Successfully assigned leave type to {} employees.").format(
                    assigned_count
                ),
            )
            form = LeaveOneAssignForm()

            notify_employees = Employee.objects.filter(
                id__in=[e.id for e in eligible_employees]
            ).only("id", "employee_user_id")
            notifications = [
                notify.send(
                    request.user.employee_get,
                    recipient=employee.employee_user_id,
                    verb=gettext_noop("New leave type is assigned to you"),
                    icon="people-circle",
                    redirect=reverse("user-request-view"),
                )
                for employee in notify_employees
            ]

        already_assigned_count = len(employee_ids) - len(new_employee_ids)
        if already_assigned_count:
            messages.info(
                request,
                _(
                    "Leave type is already assigned to some selected {} employees."
                ).format(already_assigned_count),
            )

    return render(
        request,
        "leave/leave_assign/leave_assign_one_form.html",
        {"form": form, "id": obj_id},
    )


@login_required
@manager_can_enter("leave.view_availableleave")
def leave_assign_view(request):
    """
    Function to view assigned employee leaves.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave assigned view template
    """
    queryset = filtersubordinates(
        request, AvailableLeave.objects.all(), "leave.view_availableleave"
    )
    previous_data = request.GET.urlencode() or "field=leave_type_id"
    field = request.GET.get("field", "leave_type_id")
    page_number = request.GET.get("page")

    # Paginate and group queryset by field
    page_obj = group_by_queryset(queryset.order_by("-id"), field, page_number)
    available_leave_ids = json.dumps(
        [instance.id for entry in page_obj for instance in entry["list"].object_list]
    )

    # Setting a condition for the template
    request.GET = request.GET.copy()
    request.GET["field"] = True

    return render(
        request,
        "leave/leave_assign/assign_view.html",
        {
            "available_leaves": page_obj,
            "f": AssignedLeaveFilter(),
            "pd": previous_data,
            "filter_dict": parse_qs(previous_data),
            "gp_fields": LeaveAssignReGroup.fields,
            "assign_form": AssignLeaveForm(),
            "available_leave_ids": available_leave_ids,
        },
    )


@login_required
@hx_request_required
@scoped_manager_can_enter(
    "leave.view_availableleave", AvailableLeave, lookup="obj_id", allow_self=True
)
def available_leave_single_view(request, obj_id):
    get_data = request.GET.copy()
    get_data.pop("instances_ids", None)
    previous_data = get_data.urlencode()

    available_leave = AvailableLeave.objects.filter(id=obj_id).first()
    instance_ids = json.loads(request.GET.get("instances_ids", "[]"))
    previous_instance, next_instance = (
        closest_numbers(instance_ids, obj_id) if instance_ids else (None, None)
    )

    content = {
        "available_leave": available_leave,
        "previous_instance": previous_instance,
        "next_instance": next_instance,
        "instance_ids_json": json.dumps(instance_ids),
        "pd": previous_data,
    }
    return render(
        request, "leave/leave_assign/single_assign_view.html", context=content
    )


@login_required
@hx_request_required
@manager_can_enter("leave.view_availableleave")
def leave_assign_filter(request):
    """
    function used to filter assign leave type to employees.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave type assigned view template
    """
    queryset = AvailableLeave.objects.all()
    assign_form = AssignLeaveForm()
    queryset = filtersubordinates(request, queryset, "leave.view_availableleave")
    assigned_leave_filter = AssignedLeaveFilter(request.GET, queryset).qs
    previous_data = request.GET.urlencode()
    field = request.GET.get("field")
    page_number = request.GET.get("page")
    template = ("leave/leave_assign/assigned_leave.html",)
    available_leaves = assigned_leave_filter.order_by("-id")
    if request.GET.get("sortby"):
        available_leaves = sortby(request, available_leaves, "sortby")
        available_leave_ids = json.dumps(
            [instance.id for instance in paginator_qry(available_leaves, None)]
        )
    if field != "" and field is not None:
        page_obj = group_by_queryset(available_leaves, field, page_number)
        list_values = [entry["list"] for entry in page_obj]
        id_list = []
        for value in list_values:
            for instance in value.object_list:
                id_list.append(instance.id)
        available_leave_ids = json.dumps(list(id_list))
        template = "leave/leave_assign/group_by.html"
    else:
        available_leave_ids = json.dumps(
            [instance.id for instance in paginator_qry(available_leaves, None)]
        )
        page_obj = paginator_qry(available_leaves, page_number)

    data_dict = parse_qs(previous_data)
    get_key_instances(AvailableLeave, data_dict)
    return render(
        request,
        template,
        {
            "available_leaves": page_obj,
            "pd": previous_data,
            "filter_dict": data_dict,
            "field": field,
            "assign_form": assign_form,
            "available_leave_ids": available_leave_ids,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("leave.add_availableleave")
def leave_assign(request):
    """
    Function to assign multiple leave types to employees.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET: Render the leave assign form template.
    POST: Handle the leave type assignment.
    """
    form = AssignLeaveForm()
    form = choosesubordinates(request, form, "leave.add_availableleave")
    page_reload = AvailableLeave.objects.count() == 0

    if request.method == "POST":
        form = AssignLeaveForm(request.POST)
        if form.is_valid():
            leave_type_ids = request.POST.getlist("leave_type_id")
            employee_ids = request.POST.getlist("employee_id")
            # manager_can_enter admits any manager of anybody; the employees named
            # here must be the caller's own reports unless they hold the permission.
            if not employees_in_scope(
                request, employee_ids, "leave.add_availableleave"
            ):
                return handle_no_permission(request)

            if leave_type_ids and employee_ids:
                leave_types = LeaveType.objects.filter(id__in=leave_type_ids)
                employees = Employee.objects.filter(id__in=employee_ids)

                existing_assignments = set(
                    AvailableLeave.objects.filter(
                        leave_type_id__in=leave_type_ids, employee_id__in=employee_ids
                    ).values_list("leave_type_id", "employee_id")
                )

                new_assignments = []
                success_messages = set()
                info_messages = set()

                for employee in employees:
                    for leave_type in leave_types:
                        assignment_key = (leave_type.id, employee.id)
                        if assignment_key not in existing_assignments:
                            # Evaluate conditions before creating the assignment
                            is_eligible, error_msg = evaluate_leave_type_conditions(
                                leave_type, employee
                            )
                            if not is_eligible:
                                messages.warning(
                                    request,
                                    _("{employee} — {leave_type}: {reason}").format(
                                        employee=employee.get_full_name(),
                                        leave_type=leave_type.name,
                                        reason=error_msg,
                                    ),
                                )
                                continue
                            new_assignment = AvailableLeave(
                                leave_type_id=leave_type,
                                employee_id=employee,
                                available_days=leave_type.total_days,
                            )
                            new_assignments.append(new_assignment)
                            new_assignment.pre_save_processing()
                            success_messages.add(employee.employee_user_id)
                        else:
                            info_messages.add(employee.employee_user_id)

                # Bulk create new assignments
                if new_assignments:
                    with transaction.atomic():
                        AvailableLeave.objects.bulk_create(new_assignments)
                        for user_id in success_messages:
                            with contextlib.suppress(Exception):
                                notify.send(
                                    request.user.employee_get,
                                    recipient=user_id,
                                    verb=gettext_noop(
                                        "New leave type is assigned to you"
                                    ),
                                    icon="people-circle",
                                    redirect=reverse("user-request-view"),
                                )
                        messages.success(
                            request, _("Leave types assigned successfully.")
                        )

                if info_messages:
                    messages.info(
                        request,
                        _(
                            "Some leave types were already assigned to {} employees."
                        ).format(len(info_messages)),
                    )

            if page_reload:
                return HorillaRedirect(request)

    return render(
        request, "leave/leave_assign/leave_assign_form.html", {"assign_form": form}
    )


@login_required
@hx_request_required
@scoped_manager_can_enter("leave.change_availableleave", AvailableLeave, lookup="id")
def available_leave_update(request, id):
    """
    function used to update available leave of an assigned leave type of an employee.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : available leave id

    Returns:
    GET : return available leave update form template
    POST : return leave type assigned  view
    """
    leave_assign = AvailableLeave.objects.filter(id=id).first()
    if not leave_assign:
        return HttpResponse()
    form = AvailableLeaveUpdateForm(instance=leave_assign)
    previous_data = request.GET.urlencode() or "field=leave_type_id"
    if request.method == "POST":
        form = AvailableLeaveUpdateForm(request.POST, instance=leave_assign)
        if form.is_valid():
            available_leave = form.save()
            messages.success(request, _("Available leaves updated successfully..."))
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=available_leave.employee_id.employee_user_id,
                    verb=gettext_noop("Your %(leave_type)s leave type updated."),
                    verb_params={"leave_type": str(available_leave.leave_type_id)},
                    icon="people-circle",
                    redirect=reverse("user-request-view"),
                )
    return render(
        request,
        "leave/leave_assign/available_update_form.html",
        {"form": form, "id": id, "pd": previous_data},
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
@scoped_manager_can_enter(
    "leave.delete_availableleave", AvailableLeave, lookup="obj_id"
)
def leave_assign_delete(request, obj_id):
    """
    Function to delete an assigned leave type of an employee.

    Parameters:
    - request (HttpRequest): The HTTP request object.
    - obj_id (int): Available leave ID.

    Returns:
    - Redirects to the assigned leave type view or refreshes the page.
    """
    pd = request.GET.urlencode()

    try:
        AvailableLeave.objects.get(id=obj_id).delete()
        messages.success(request, _("Assigned leave successfully deleted."))
    except AvailableLeave.DoesNotExist:
        messages.error(request, _("Assigned leave not found."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))
    if not request.GET.get("instances_ids"):
        if not AvailableLeave.objects.filter():
            return HorillaRedirect(request)
        return redirect("/leave/assign-filter?field=leave_type_id")
    else:
        instances_ids = request.GET.get("instances_ids")
        instances_list = json.loads(instances_ids)
        previous_instance, next_instance = closest_numbers(instances_list, obj_id)
        if obj_id in instances_list:
            instances_list.remove(obj_id)
        return redirect(
            f"/leave/available-leave-single-view/{next_instance}/?instances_ids={instances_list}&deleted=true"
        )
    # if not AvailableLeave.objects.exists():
    #     return HttpResponse("<script>window.location.reload()</script>")
    # return redirect(f"/leave/assign-filter?{pd}")


@login_required
@require_http_methods(["POST"])
@permission_required("leave.delete_availableleave")
def leave_assign_bulk_delete(request):
    """
    This method is used to delete bulk of assigned leaves
    """
    ids = parse_id_list(request.POST.get("ids"))
    count = 0
    for assigned_leave_id in ids:
        try:
            assigned_leave = AvailableLeave.objects.get(id=assigned_leave_id)
            assigned_leave.delete()
            count += 1
        except Exception as e:
            messages.error(request, _("Assigned leave not found."))
    messages.success(
        request, _("{} assigned leaves deleted successfully ").format(count)
    )
    return JsonResponse({"message": "Success"})


@login_required
@manager_can_enter("leave.add_availableleave")
def assign_leave_type_excel(request):
    """
    Generate an empty Excel template for asisgn leave type to employee with predefined columns.

    Returns:
        HttpResponse: An HTTP response containing an empty Excel template with predefined columns.
    """
    if request.META.get("HTTP_SEC_FETCH_MODE") == "navigate":
        return render(request, "405.html", status=405)
    try:
        data_frame = import_template_frame("assign_leave")
        response = HttpResponse(content_type="application/ms-excel")
        response["Content-Disposition"] = (
            'attachment; filename="assign_leave_type_excel.xlsx"'
        )
        write_import_xlsx(data_frame, response)
        return response
    except Exception as exception:
        return HttpResponse(exception)


@login_required
@hx_request_required
@manager_can_enter("leave.add_availableleave")
def assign_leave_type_import(request):
    """
    This function accepts a POST request containing an Excel file with assigned leave type to employee data.
    It processes the data, checks for errors, and either assigns leave types to employees
    or generates an error report in the form of an Excel file.
    """
    template_columns = [
        "Employee Badge ID",
        "Leave Type",
        "Available Days",
        "Carryforward Days",
        "Total Leave Days",
        "Assigned Date",
    ]
    error_data = {
        **{column: [] for column in template_columns},
        "Badge ID Error": [],
        "Leave Type Error": [],
        "Assigned Error": [],
        "Available Days Error": [],
        "Carryforward Days Error": [],
        "Total Leave Days Error": [],
        "Assigned Date Error": [],
        "Other Errors": [],
    }

    def is_blank(value):
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        return bool(pd.isna(value))

    def parse_days(row, column, default):
        """Return (days, error). Blank falls back to `default`."""
        value = row.get(column)
        if is_blank(value):
            return default, None
        try:
            days = float(value)
        except (TypeError, ValueError):
            return None, _("Must be a number.")
        if math.isnan(days) or math.isinf(days) or days < 0:
            return None, _("Must be a non-negative number.")
        return days, None

    def popup(created, errors, path_info=None):
        return HttpResponse(
            render_to_string(
                "import_popup.html",
                {
                    "created_count": created,
                    "error_count": errors,
                    "model": _("Leave Balances"),
                    "path_info": path_info,
                },
            )
        )

    if request.method == "POST":
        file = request.FILES.get("assign_leave_type_import")
        if not file:
            messages.error(request, _("Please choose a file to import."))
            return popup(0, 0)

        error_list = []
        assign_leave_dicts = []
        try:
            data_frame = pd.read_excel(file, dtype=object)
        except Exception:
            data_frame = None
            error_list.append(
                {
                    "Other Errors": _(
                        "The file could not be read. Please upload a valid .xlsx file."
                    )
                }
            )
        if data_frame is not None:
            data_frame.columns = [str(c).strip() for c in data_frame.columns]
            missing = [
                c
                for c in ("Employee Badge ID", "Leave Type")
                if c not in data_frame.columns
            ]
            if missing:
                error_list.append(
                    {
                        "Other Errors": _(
                            "Missing required column(s): {}. Please use the template."
                        ).format(", ".join(missing))
                    }
                )
            else:
                assign_leave_dicts = data_frame.dropna(how="all").to_dict("records")

        # Only employees the user may assign leave to; anyone else reads as
        # "does not exist" rather than confirming the badge is real.
        employees = {
            emp.badge_id.strip().lower(): emp
            for emp in filtersubordinatesemployeemodel(
                request, Employee.objects.all(), "leave.add_availableleave"
            )
            if emp.badge_id
        }
        leave_types = {lt.name.strip().lower(): lt for lt in LeaveType.objects.all()}
        existing = {
            (al.leave_type_id_id, al.employee_id_id)
            for al in AvailableLeave.objects.all()
        }

        assign_leave_list = []
        seen = set()

        for row in assign_leave_dicts:
            badge_raw = row.get("Employee Badge ID")
            type_raw = row.get("Leave Type")
            badge_id = "" if is_blank(badge_raw) else str(badge_raw).strip().lower()
            type_name = "" if is_blank(type_raw) else str(type_raw).strip().lower()
            employee = employees.get(badge_id)
            leave_type = leave_types.get(type_name)
            errors = {}

            if not badge_id:
                errors["Badge ID Error"] = _("Employee Badge ID is required.")
            elif not employee:
                errors["Badge ID Error"] = _("This Badge ID does not exist.")
            if not type_name:
                errors["Leave Type Error"] = _("Leave Type is required.")
            elif not leave_type:
                errors["Leave Type Error"] = _("This leave type does not exist.")

            if employee and leave_type:
                key = (leave_type.id, employee.id)
                if key in existing:
                    errors["Assigned Error"] = _(
                        "Leave type has already been assigned to the employee."
                    )
                elif key in seen:
                    errors["Assigned Error"] = _(
                        "Duplicate row: this employee and leave type appear more than once in the file."
                    )

            available_days, err = parse_days(
                row, "Available Days", leave_type.total_days if leave_type else 0
            )
            if err:
                errors["Available Days Error"] = err
            carryforward_days, err = parse_days(row, "Carryforward Days", 0)
            if err:
                errors["Carryforward Days Error"] = err
            if available_days is not None and carryforward_days is not None:
                total_leave_days, err = parse_days(
                    row, "Total Leave Days", available_days + carryforward_days
                )
            else:
                total_leave_days, err = parse_days(row, "Total Leave Days", 0)
            if err:
                errors["Total Leave Days Error"] = err

            assigned_date_raw = row.get("Assigned Date")
            assigned_date = None
            if is_blank(assigned_date_raw):
                assigned_date = timezone.now().date()
            else:
                assigned_date = parse_excel_date(assigned_date_raw)
                if not assigned_date:
                    errors["Assigned Date Error"] = _(
                        "Invalid date format. Please use YYYY-MM-DD or a supported format."
                    )

            if errors:
                row.update(errors)
                error_list.append(row)
                continue

            seen.add((leave_type.id, employee.id))
            available_leave = AvailableLeave(
                leave_type_id=leave_type,
                employee_id=employee,
                available_days=available_days,
                carryforward_days=carryforward_days,
                total_leave_days=total_leave_days,
                assigned_date=assigned_date,
            )
            if carryforward_days:
                available_leave.expired_date = leave_type.initial_expiry_date(
                    assigned_date
                )
                try:
                    available_leave.reset_date = leave_type.leave_type_next_reset_date()
                except Exception:
                    pass
            assign_leave_list.append(available_leave)

        if assign_leave_list:
            AvailableLeave.objects.bulk_create(assign_leave_list)

        path_info = None
        if error_list:
            path_info = generate_error_report(
                error_list, error_data, "AssignLeaveError.xlsx"
            )
        return popup(len(assign_leave_list), len(error_list), path_info)
    return HttpResponse("")


@login_required
@manager_can_enter("leave.add_leaverequest")
def leave_request_excel(request):
    """
    Generate an example Excel template for importing leave requests.
    """
    if request.META.get("HTTP_SEC_FETCH_MODE") == "navigate":
        return render(request, "405.html", status=405)
    try:
        data_frame = import_template_frame("leave_request")
        response = HttpResponse(content_type="application/ms-excel")
        response["Content-Disposition"] = (
            'attachment; filename="leave_request_excel.xlsx"'
        )
        write_import_xlsx(data_frame, response)
        return response
    except Exception as exception:
        return HttpResponse(exception)


@login_required
@hx_request_required
@manager_can_enter("leave.add_leaverequest")
def leave_request_import(request):
    """
    Import leave requests from an uploaded Excel/CSV file.

    Every row goes through LeaveRequestCreationForm, so it is held to the same
    rules as a request raised from the form (assigned leave type, balance,
    overlap, restricted days, ...). Valid rows are created; invalid rows are
    returned in an error workbook with the reason beside each. Mail and
    notifications are not sent for imported rows.
    """
    template_columns = [
        "Badge ID",
        "Leave Type",
        "Start Date",
        "Start Date Breakdown",
        "End Date",
        "End Date Breakdown",
        "Description",
    ]
    error_data = {
        **{column: [] for column in template_columns},
        "Badge ID Error": [],
        "Leave Type Error": [],
        "Start Date Error": [],
        "Start Date Breakdown Error": [],
        "End Date Error": [],
        "End Date Breakdown Error": [],
        "Description Error": [],
        "Requested Days Error": [],
        "Leave Balance Error": [],
        "Overlapping Leave Error": [],
        "Past Date Error": [],
        "Restricted Days Error": [],
        "Attachment Error": [],
        "Other Errors": [],
    }
    breakdowns = {
        "full day": "full_day",
        "full_day": "full_day",
        "first half": "first_half",
        "first_half": "first_half",
        "second half": "second_half",
        "second_half": "second_half",
    }
    # form field -> error column
    error_columns = {
        "employee_id": "Badge ID Error",
        "leave_type_id": "Leave Type Error",
        "start_date": "Start Date Error",
        "start_date_breakdown": "Start Date Breakdown Error",
        "end_date": "End Date Error",
        "end_date_breakdown": "End Date Breakdown Error",
        "description": "Description Error",
    }

    # Rule failures raised by the model's clean(), which come back as plain
    # messages rather than per-field errors -- bucketed by what they are about
    # so the error sheet says which rule a row broke.
    message_columns = (
        ("sufficient leave balance", "Leave Balance Error"),
        ("is zero", "Requested Days Error"),
        ("already has a leave request", "Overlapping Leave Error"),
        ("past dates", "Past Date Error"),
        ("restricted", "Restricted Days Error"),
        ("attachment", "Attachment Error"),
        ("end date should not be less", "End Date Error"),
        ("breakdown", "End Date Breakdown Error"),
    )

    def error_column(field, message):
        if field in error_columns:
            return error_columns[field]
        if field == "attachment":
            return "Attachment Error"
        lowered = str(message).lower()
        for needle, column in message_columns:
            if needle in lowered:
                return column
        return "Other Errors"

    def is_blank(value):
        if value is None:
            return True
        if isinstance(value, str):
            return not value.strip()
        return bool(pd.isna(value))

    def text(value):
        return "" if is_blank(value) else str(value).strip()

    def to_date(value):
        parsed = parse_excel_date(value)
        if isinstance(parsed, datetime):
            return parsed.date()
        return parsed

    def popup(created, errors, path_info=None):
        return HttpResponse(
            render_to_string(
                "import_popup.html",
                {
                    "created_count": created,
                    "error_count": errors,
                    "model": _("Leave Requests"),
                    "path_info": path_info,
                },
            )
        )

    if request.method != "POST":
        return HttpResponse("")

    file = request.FILES.get("leave_request_import")
    if not file:
        messages.error(request, _("Please choose a file to import."))
        return popup(0, 0)

    error_list = []
    rows = []
    try:
        if file.name.lower().endswith(".csv"):
            data_frame = pd.read_csv(file, dtype=object)
        else:
            data_frame = pd.read_excel(file, dtype=object)
    except Exception:
        data_frame = None
        error_list.append(
            {
                "Other Errors": _(
                    "The file could not be read. Please upload a valid .xlsx or .csv file."
                )
            }
        )
    if data_frame is not None:
        data_frame.columns = [str(c).strip() for c in data_frame.columns]
        missing = [
            c
            for c in ("Badge ID", "Leave Type", "Start Date", "End Date")
            if c not in data_frame.columns
        ]
        if missing:
            error_list.append(
                {
                    "Other Errors": _(
                        "Missing required column(s): {}. Please use the template."
                    ).format(", ".join(missing))
                }
            )
        else:
            rows = data_frame.dropna(how="all").to_dict("records")

    # Only employees the user may raise leave for; anyone else reads as
    # "does not exist" rather than confirming the badge is real.
    employees = {
        emp.badge_id.strip().lower(): emp
        for emp in filtersubordinatesemployeemodel(
            request, Employee.objects.all(), "leave.add_leaverequest"
        )
        if emp.badge_id
    }
    leave_types = {lt.name.strip().lower(): lt for lt in LeaveType.objects.all()}

    created = 0
    for row in rows:
        badge = text(row.get("Badge ID")).lower()
        type_name = text(row.get("Leave Type")).lower()
        employee = employees.get(badge)
        leave_type = leave_types.get(type_name)
        errors = {}

        if not badge:
            errors["Badge ID Error"] = _("Badge ID is required.")
        elif not employee:
            errors["Badge ID Error"] = _("This Badge ID does not exist.")
        if not type_name:
            errors["Leave Type Error"] = _("Leave Type is required.")
        elif not leave_type:
            errors["Leave Type Error"] = _("This leave type does not exist.")

        start_date = to_date(row.get("Start Date"))
        if not start_date:
            errors["Start Date Error"] = _(
                "A valid start date is required (YYYY-MM-DD)."
            )
        # A blank end date means a single-day request.
        end_date = (
            start_date
            if is_blank(row.get("End Date"))
            else to_date(row.get("End Date"))
        )
        if not end_date:
            errors["End Date Error"] = _("Invalid date format. Please use YYYY-MM-DD.")

        breakdown_values = {}
        for column, key in (
            ("Start Date Breakdown", "start_date_breakdown"),
            ("End Date Breakdown", "end_date_breakdown"),
        ):
            raw = text(row.get(column)).lower()
            if not raw:
                breakdown_values[key] = "full_day"
            elif raw in breakdowns:
                breakdown_values[key] = breakdowns[raw]
            else:
                errors[f"{column} Error"] = _(
                    "Must be Full Day, First Half or Second Half."
                )

        description = text(row.get("Description"))
        if not description:
            errors["Description Error"] = _("Description is required.")

        if not errors:
            form = LeaveRequestCreationForm(
                {
                    "employee_id": employee.pk,
                    "leave_type_id": leave_type.pk,
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                    "description": description,
                    **breakdown_values,
                }
            )
            if form.is_valid():
                try:
                    with transaction.atomic():
                        leave_request = form.save(commit=False)
                        leave_request.created_by = request.user.employee_get
                        leave_request.save()
                        if leave_type.require_approval == "no":
                            leave_request.no_approval()
                            leave_request.save()
                    created += 1
                    continue
                except Exception as exception:
                    errors["Other Errors"] = str(exception)
            else:
                for field, field_errors in form.errors.items():
                    message = " ".join(field_errors)
                    column = error_column(field, message)
                    errors[column] = (
                        f"{errors[column]} {message}" if column in errors else message
                    )

        row.update(errors)
        error_list.append(row)

    path_info = None
    if error_list:
        path_info = generate_error_report(
            error_list, error_data, "LeaveRequestError.xlsx"
        )
    return popup(created, len(error_list), path_info)


@login_required
def assigned_leaves_export(request):
    hx_request = request.META.get("HTTP_HX_REQUEST")
    if hx_request:
        export_filter = AssignedLeaveFilter()
        export_column = AvailableLeaveColumnExportForm()
        content = {
            "export_filter": export_filter,
            "export_column": export_column,
        }
        return render(
            request,
            "leave/leave_assign/assigned_leaves_export_form.html",
            context=content,
        )
    return export_data(
        request=request,
        model=AvailableLeave,
        filter_class=AssignedLeaveFilter,
        form_class=AvailableLeaveColumnExportForm,
        file_name="Assign_Leave",
        perm="leave.view_availableleave",
    )


@login_required
@hx_request_required
def get_job_positions(request):
    department_ids = [d for d in request.GET.getlist("department") if d]
    form = RestrictLeaveForm()
    queryset = JobPosition.objects.exclude(department_id__in=department_ids)
    form.fields["job_position"].queryset = queryset
    # Keep earlier picks that are still allowed; drop those belonging to
    # the newly chosen departments.
    selected = [p for p in request.GET.getlist("job_position") if p]
    form.initial["job_position"] = list(
        queryset.filter(pk__in=selected).values_list("pk", flat=True)
    )

    return render(request, "leave/job_position_field.html", {"form": form})


@login_required
@hx_request_required
@permission_required("leave.add_restrictleave")
def restrict_creation(request):
    """
    function used to create restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return restricted days creation form template
    POST : return restricted days view template
    """

    query_string = request.GET.urlencode()
    if query_string.startswith("pd="):
        previous_data = unquote(query_string[len("pd=") :])
    else:
        previous_data = unquote(query_string)
    form = RestrictLeaveForm()

    if request.method == "POST":
        form = RestrictLeaveForm(request.POST)
        if form.is_valid():
            form.save()
            form = RestrictLeaveForm()
            messages.success(request, _("Restricted day created successfully.."))
            if RestrictLeave.objects.filter().count() == 1:
                return HorillaRedirect(request)
    return render(
        request,
        "leave/restrict/restrict_form.html",
        {"form": form, "pd": previous_data},
    )


@login_required
def restrict_view(request):
    """
    function used to view restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return restricted days view  template
    """
    queryset = RestrictLeave.objects.all()[::-1]
    previous_data = request.GET.urlencode()
    page_number = request.GET.get("page")
    page_obj = paginator_qry(queryset, page_number)
    restrictday_filter = RestrictLeaveFilter()
    return render(
        request,
        "leave/restrict/view_restrict.html",
        {
            "restrictday": page_obj,
            "form": restrictday_filter.form,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
def restrict_filter(request):
    """
    function used to filter restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return restricted days view template
    """
    queryset = RestrictLeave.objects.all()
    previous_data = request.GET.urlencode()
    restrictday_filter = RestrictLeaveFilter(request.GET, queryset).qs
    if request.GET.get("sortby"):
        restrictday_filter = sortby(request, restrictday_filter, "sortby")
    page_number = request.GET.get("page")
    page_obj = paginator_qry(restrictday_filter[::-1], page_number)
    data_dict = parse_qs(previous_data)
    get_key_instances(RestrictLeave, data_dict)
    return render(
        request,
        "leave/restrict/restrict.html",
        {"restrictday": page_obj, "pd": previous_data, "filter_dict": data_dict},
    )


@login_required
@hx_request_required
@permission_required("leave.change_restrictleave")
def restrict_update(request, id):
    """
    function used to update restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : restricted days id

    Returns:
    GET : return restricted days update form template
    POST : return restricted days view template
    """
    query_string = request.GET.urlencode()
    if query_string.startswith("pd="):
        previous_data = unquote(query_string[len("pd=") :])
    else:
        previous_data = unquote(query_string)
    restrictday = RestrictLeave.objects.get(id=id)
    form = RestrictLeaveForm(instance=restrictday)
    if request.method == "POST":
        form = RestrictLeaveForm(request.POST, instance=restrictday)
        if form.is_valid():
            form.save()
            messages.success(request, _("Restricted day updated successfully.."))
    return render(
        request,
        "leave/restrict/restrict_update_form.html",
        {"form": form, "id": id, "pd": previous_data},
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required("leave.delete_restrictleave")
def restrict_delete(request, id):
    """
    function used to delete restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : restricted days id

    Returns:
    GET : return restricted days view template
    """
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()

    query_string = request.GET.urlencode()
    try:
        RestrictLeave.objects.get(id=id).delete()
        messages.success(request, _("Restricted day deleted successfully.."))
    except RestrictLeave.DoesNotExist:
        messages.error(request, _("Restricted day not found."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))

    hx_target = request.META.get("HTTP_HX_TARGET")
    if hx_target and hx_target == "genericModalBody":
        instances_ids = request.GET.get("instances_ids")
        if instances_ids:
            instances_list = json.loads(instances_ids)
            if id in instances_list:
                previous_instance, next_instance = closest_numbers(instances_list, id)
                instances_list.remove(id)
            return redirect(
                f"/leave/restricted-days-detail-view/{next_instance}/?{previous_data}&instance_ids={instances_list}&deleted=true"
            )
    if not RestrictLeave.objects.filter():
        return HorillaRedirect(request)
    return redirect(f"/leave/restrict-filter?{query_string}")


@login_required
@hx_request_required
@permission_required("leave.delete_restrictleave")
def restrict_days_bulk_delete(request):
    """
    function used to delete multiple restricted days.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return restricted days view template
    """
    pd = request.GET.urlencode()
    if request.method == "POST":
        restrict_day_ids = request.POST.getlist("ids")
        try:
            restrict_days = RestrictLeave.objects.filter(
                id__in=restrict_day_ids
            ).delete()
            count = len(restrict_day_ids)
            messages.success(
                request,
                _("{} Leave restricted days deleted successfully").format(count),
            )
        except (OverflowError, ValueError):
            messages.error(request, _("Restricted Days not found"))
        except:
            messages.error(request, _("Something went wrong"))
    return redirect(f"/leave/restrict-filter?{pd}")


@login_required
@permission_required("leave.add_restrictleave")
def restrict_day_select(request):
    page_number = request.GET.get("page")
    restrict_days = RestrictLeave.objects.none()
    if page_number == "all":
        restrict_days = RestrictLeave.objects.all()
    restrict_day_ids = [str(day.id) for day in restrict_days]
    total_count = len(restrict_day_ids)
    context = {"restrict_day_ids": restrict_day_ids, "total_count": total_count}
    return JsonResponse(context)


@login_required
@permission_required("leave.add_restrictleave")
def restrict_day_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        restrictday_filter = RestrictLeaveFilter(
            filters, queryset=RestrictLeave.objects.all()
        )
        restrictday_filter = restrictday_filter.qs
        restrictday_ids = [str(restrictday.id) for restrictday in restrictday_filter]
        total_count = restrictday_filter.count()
        context = {"restrict_day_ids": restrictday_ids, "total_count": total_count}
    return JsonResponse(context)


@login_required
@hx_request_required
@own_write_rule("own leave request")
def user_leave_request(request, id):
    """
    function used to create user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave type id

    Returns:
    GET : return user leave request creation form template
    POST : user my leave view template
    """
    previous_data = unquote(request.GET.urlencode())[len("pd=") :]
    employee = request.user.employee_get
    leave_type = LeaveType.objects.get(id=id)
    form = UserLeaveRequestForm(
        initial={"employee_id": employee, "leave_type_id": leave_type}
    )
    if request.method == "POST":
        form = UserLeaveRequestForm(request.POST, request.FILES, employee=employee)
        start_date = datetime.strptime(request.POST.get("start_date"), "%Y-%m-%d")
        end_date = datetime.strptime(request.POST.get("end_date"), "%Y-%m-%d")
        start_date_breakdown = request.POST.get("start_date_breakdown")
        end_date_breakdown = request.POST.get("end_date_breakdown")
        available_leave = AvailableLeave.objects.get(
            employee_id=employee, leave_type_id=leave_type
        )
        available_total_leave = (
            available_leave.available_days + available_leave.carryforward_days
        )
        requested_days = effective_requested_days(
            employee,
            start_date,
            end_date,
            leave_type,
            start_date_breakdown,
            end_date_breakdown,
        )

        if form.is_valid():
            leave_request = form.save(commit=False)
            save = True
            leave_request.leave_type_id = leave_type
            leave_request.employee_id = employee

            if leave_request.leave_type_id.require_approval == "no":
                employee_id = leave_request.employee_id
                leave_type_id = leave_request.leave_type_id
                available_leave = AvailableLeave.objects.get(
                    leave_type_id=leave_type_id, employee_id=employee_id
                )
                charge_leave_request(leave_request, available_leave)
                leave_request.status = "approved"
                available_leave.save()
            if save:
                leave_request.created_by = employee
                leave_request.save()

                if multiple_approvals_check(leave_request.id):
                    conditional_requests = multiple_approvals_check(leave_request.id)
                    managers = []
                    for manager in conditional_requests["managers"]:
                        managers.append(manager.employee_user_id)
                    with contextlib.suppress(Exception):
                        notify.send(
                            request.user.employee_get,
                            recipient=managers[0],
                            verb=gettext_noop(
                                "You have a new leave request to validate."
                            ),
                            icon="people-circle",
                            redirect=f"/leave/request-view?id={leave_request.id}",
                        )
                mail_thread = LeaveMailSendThread(
                    request, leave_request, type="request"
                )
                mail_thread.start()
                messages.success(request, _("Leave request created successfully.."))
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        verb=gettext_noop("You have a new leave request to validate."),
                        icon="people-circle",
                        redirect=reverse("request-view") + f"?id={leave_request.id}",
                    )
                if len(
                    LeaveRequest.objects.filter(employee_id=employee)
                ) == 1 or request.META.get("HTTP_REFERER").endswith(
                    "employee-profile/"
                ):
                    return HorillaRedirect(request)

        return render(
            request,
            "leave/user_leave/user_request_form.html",
            {
                "form": form,
                "id": id,
                "leave_type": leave_type,
                "pd": previous_data,
            },
        )
    form.fields["leave_type_id"].queryset = LeaveType.objects.filter(id=id)
    return render(
        request,
        "leave/user_leave/user_request_form.html",
        {
            "form": form,
            "id": id,
            "leave_type": leave_type,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
@own_write_rule("own leave request")
def user_request_update(request, id):
    """
    function used to update user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id

    Returns:
    GET : return user leave request update form template
    POST : return user leave request view template
    """
    previous_data = request.GET.urlencode()
    leave_request = LeaveRequest.objects.get(id=id)
    try:
        if (
            request.user.employee_get == leave_request.employee_id
            and leave_request.status != "approved"
        ):
            form = UserLeaveRequestForm(
                employee=leave_request.employee_id, instance=leave_request
            )
            if request.method == "POST":
                form = UserLeaveRequestForm(
                    request.POST,
                    request.FILES,
                    instance=leave_request,
                    employee=leave_request.employee_id,
                )
                if form.is_valid():
                    leave_request = form.save(commit=False)

                    start_date = leave_request.start_date
                    end_date = leave_request.end_date
                    start_date_breakdown = leave_request.start_date_breakdown
                    end_date_breakdown = leave_request.end_date_breakdown
                    leave_type = leave_request.leave_type_id
                    employee = request.user.employee_get
                    available_leave = AvailableLeave.objects.get(
                        employee_id=employee, leave_type_id=leave_type
                    )
                    available_total_leave = (
                        available_leave.available_days
                        + available_leave.carryforward_days
                    )
                    requested_days = effective_requested_days(
                        employee,
                        start_date,
                        end_date,
                        leave_type,
                        start_date_breakdown,
                        end_date_breakdown,
                    )
                    if requested_days <= available_total_leave:
                        leave_request.save()
                        messages.success(
                            request, _("Leave request updated successfully..")
                        )
                    else:
                        form.add_error(
                            None,
                            _("You don't have enough leave days to make the request.."),
                        )
            return render(
                request,
                "leave/user_leave/user_request_update.html",
                {
                    "form": form,
                    "id": id,
                    "pd": previous_data,
                },
            )
        else:
            messages.error(request, _("You can't update this leave request..."))
            return HorillaRedirect(request)
    except Exception as e:
        messages.error(request, _("User has no leave request.."))
    return render(
        request,
        "leave/user_leave/user_request_update.html",
        {
            "form": form,
            "id": id,
            "pd": previous_data,
        },
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
def user_request_delete(request, id):
    """
    function used to delete user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave request id

    Returns:
    GET : return user leave request view template
    """

    hx_target = request.META.get("HTTP_HX_TARGET", None)

    previous_data = request.GET.urlencode()
    try:
        leave_request = LeaveRequest.objects.get(id=id)
        if request.user.employee_get == leave_request.employee_id:
            messages.success(request, _("Leave request deleted successfully.."))
            leave_request.delete()
    except LeaveRequest.DoesNotExist:
        messages.error(request, _("User has no leave request.."))
    except ProtectedError:
        messages.error(request, _("Related entries exists"))
    if hx_target and hx_target == "genericModalBody":
        return HorillaRedirect(request)

    if not LeaveRequest.objects.filter(employee_id=request.user.employee_get):
        return HorillaRedirect(request)
    else:
        return redirect(f"/leave/user-request-filter?{previous_data}")


@login_required
@hx_request_required
def user_leave_filter(request):
    """
    function used to filter user assigned leave types.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return user assigned leave types view template
    """
    try:
        employee = request.user.employee_get
        queryset = employee.available_leave.all()
        previous_data = request.GET.urlencode()
        page_number = request.GET.get("page")
        assigned_leave_filter = AssignedLeaveFilter(request.GET, queryset).qs
        data_dict = parse_qs(previous_data)
        get_key_instances(AvailableLeave, data_dict)
        page_obj = paginator_qry(assigned_leave_filter, page_number)
        return render(
            request,
            "leave/user_leave/user_leave.html",
            {"user_leaves": page_obj, "pd": previous_data, "filter_dict": data_dict},
        )
    except Exception as e:
        messages.error(request, _("User is not an employee.."))
        return redirect("/")


@login_required
def user_request_view(request):
    """
    function used to view user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return user leave request view template
    """
    try:
        user = request.user.employee_get
        queryset = user.leaverequest_set.all()
        previous_data = request.GET.urlencode()
        page_number = request.GET.get("page")

        # Fetching leave requests
        leave_requests = queryset

        leave_requests_with_interview = []
        if apps.is_installed("recruitment"):
            for leave_request in leave_requests:

                # Fetch interviews for the employee within the requested leave period
                InterviewSchedule = get_horilla_model_class(
                    app_label="recruitment", model="interviewschedule"
                )

                interviews = InterviewSchedule.objects.filter(
                    employee_id=leave_request.employee_id,
                    interview_date__range=[
                        leave_request.start_date,
                        leave_request.end_date,
                    ],
                )
                if interviews:
                    # If interview exists then adding the leave request to the list
                    leave_requests_with_interview.append(leave_request)

        user_request_filter = UserLeaveRequestFilter(request.GET, queryset=queryset)
        page_obj = paginator_qry(user_request_filter.qs.order_by("-id"), page_number)
        request_ids = json.dumps(
            list(page_obj.object_list.values_list("id", flat=True))
        )
        user_leave = AvailableLeave.objects.filter(employee_id=user.id).exclude(
            leave_type_id__is_compensatory_leave=True
        )
        if (
            LeaveGeneralSetting.objects.first()
            and LeaveGeneralSetting.objects.first().compensatory_leave
        ):
            user_leave = AvailableLeave.objects.filter(employee_id=user.id)
        current_date = date.today()
        return render(
            request,
            "leave/user_leave/user_request_view.html",
            {
                "leave_requests": page_obj,
                "form": user_request_filter.form,
                "pd": previous_data,
                "current_date": current_date,
                "gp_fields": MyLeaveRequestReGroup.fields,
                "request_ids": request_ids,
                "user_leaves": user_leave,
                "leave_requests_with_interview": leave_requests_with_interview,
            },
        )
    except Exception as e:
        messages.error(request, _("User is not an employee.."))
        return redirect("/")


@login_required
@hx_request_required
def user_request_filter(request):
    """
    function used to filter user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return user leave request view template
    """
    try:
        user = request.user.employee_get
        queryset = user.leaverequest_set.all().order_by("-id")
        previous_data = request.GET.urlencode()
        page_number = request.GET.get("page")
        field = request.GET.get("field")

        # Fetching leave requests
        leave_requests = queryset

        leave_requests_with_interview = []
        if apps.is_installed("recruitment"):

            for leave_request in leave_requests:

                # Fetch interviews for the employee within the requested leave period
                InterviewSchedule = get_horilla_model_class(
                    app_label="recruitment", model="interviewschedule"
                )

                interviews = InterviewSchedule.objects.filter(
                    employee_id=leave_request.employee_id,
                    interview_date__range=[
                        leave_request.start_date,
                        leave_request.end_date,
                    ],
                )
                if interviews:
                    # If interview exists then adding the leave request to the list
                    leave_requests_with_interview.append(leave_request)

        queryset = sortby(request, queryset, "sortby")
        user_request_filter = UserLeaveRequestFilter(request.GET, queryset).qs
        template = ("leave/user_leave/user_requests.html",)

        if field != "" and field is not None:
            user_request_filter = group_by_queryset(
                user_request_filter, field, request.GET.get("page"), "page"
            )
            list_values = [entry["list"] for entry in user_request_filter]
            id_list = []
            for value in list_values:
                for instance in value.object_list:
                    id_list.append(instance.id)

            requests_ids = json.dumps(list(id_list))
            template = "leave/user_leave/group_by.html"

        else:
            user_request_filter = paginator_qry(
                user_request_filter, request.GET.get("page")
            )
            requests_ids = json.dumps(
                [instance.id for instance in user_request_filter.object_list]
            )

        data_dict = parse_qs(previous_data)
        get_key_instances(LeaveRequest, data_dict)
        if "status" in data_dict:
            status_list = data_dict["status"]
            if len(status_list) > 1:
                data_dict["status"] = [status_list[-1]]

        user_leave = AvailableLeave.objects.filter(employee_id=user.id)

        context = {
            "leave_requests": user_request_filter,
            "pd": previous_data,
            "filter_dict": data_dict,
            "field": field,
            "current_date": date.today(),
            "request_ids": requests_ids,
            "user_leaves": user_leave,
            "leave_requests_with_interview": leave_requests_with_interview,
        }
        return render(request, template, context=context)
    except Exception as e:
        messages.error(request, _("User is not an employee.."))
        return redirect("/")


def can_view_leave_request(request, leave_request):
    """Whether the requester may see this leave request.

    `@login_required` alone means a view resolving a request by client-supplied
    id serves any employee's leave to any other. Leave records carry the reason
    for absence, so cross-employee reads can expose medical information --
    special-category data under GDPR Art. 9. Reported as GHSA-mpw3-7c6v-vfjp.

    The rule: the owner, anyone holding the model permission, or a manager of
    *this* employee (see _may_act_on_leave_request). It first used
    is_reportingmanager(), which is true for anyone who manages anybody, so
    every line manager could still read every employee's request.
    """
    return _may_act_on_leave_request(
        request, leave_request, "leave.view_leaverequest", owner_allowed=True
    )


def can_view_employee_leave(request, employee):
    """Whether the requester may see this employee's leave tab.

    The same rule `can_view_leave_request` applies to a single request: the
    employee themselves, anyone holding the model permission, or a manager of
    *this* employee.
    """
    user = request.user
    if holds_permission_on(user, "leave.view_leaverequest", employee):
        return True
    viewer = getattr(user, "employee_get", None)
    return bool(viewer) and (viewer == employee or check_manager(viewer, employee))


@login_required
@hx_request_required
def user_request_one(request, id):
    """
    function used to view one user leave request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return one user leave request view template
    """
    leave_request = LeaveRequest.objects.filter(id=id).first()
    if not leave_request:
        return HttpResponse()
    if not can_view_leave_request(request, leave_request):
        messages.warning(request, _("You don't have permission"))
        return render(request, "decorator_404.html")
    try:
        requests_ids_json = request.GET.get("instances_ids")
        if requests_ids_json:
            requests_ids = json.loads(requests_ids_json)
            previous_id, next_id = closest_numbers(requests_ids, id)
        return render(
            request,
            "leave/user_leave/user_request_one.html",
            {
                "leave_request": leave_request,
                "instances_ids": requests_ids_json,
                "previous": previous_id,
                "next": next_id,
            },
        )
    except Exception as e:
        messages.error(request, _("User has no leave request.."))
        return redirect("/")


@login_required
@manager_can_enter("leave.can_view_on_leave")
def employee_leave(request):
    """
    function used to view employees are leave today.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of employee
    """
    leaves = filtersubordinates(
        request,
        LeaveRequest.employees_on_leave_today(status=LEAVE_IN_EFFECT_STATUSES),
        "leave.view_leaverequest",
    )
    requests_ids = list(leaves.values_list("id", flat=True))
    today_holidays = Holidays.today_holidays().filter(is_specific=False)
    return render(
        request,
        "leave/dashboard/on_leave.html",
        {
            "leaves": leaves,
            "requests_ids": requests_ids,
            "today_holidays": today_holidays,
        },
    )


@login_required
def overall_leave(request):
    """
    function used to view overall leave in the company.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, data
    """
    if not (
        request.user.is_superuser or request.user.has_perm("leave.view_leaverequest")
    ):
        return JsonResponse({"no_permission": True})
    work_where_held(request.user, "leave.view_leaverequest")

    labels = []
    data = []
    departments = Department.objects.all()
    leave_requests = LeaveRequestFilter(request.GET).qs
    for department in departments:
        count = leave_requests.filter(
            employee_id__employee_work_info__department_id=department
        ).count()
        if count:
            labels.append(department.department)
            data.append(count)
    return JsonResponse({"labels": labels, "data": data})


@login_required
@permission_required("leave.delete_leaverequest")
def dashboard(request):
    """
    function used to view Admin dashboard in the leave module.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Admin dasboard template.
    """
    today = date.today()
    requested = LeaveRequest.objects.filter(start_date__gte=today, status="requested")
    approved = LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"], start_date__month=today.month
    )
    rejected = LeaveRequest.objects.filter(
        status="rejected", start_date__month=today.month
    )
    holidays = Holidays.objects.filter(start_date__gte=today, is_specific=False)
    next_holiday = holidays.order_by("start_date").first() if holidays else None

    context = {
        "requested": requested,
        "approved": approved,
        "rejected": rejected,
        "next_holiday": next_holiday,
        "dashboard": "dashboard",
        "today": today.strftime("%Y-%m-%d"),
        "first_day": today.replace(day=1).strftime("%Y-%m-%d"),
        "last_day": date(
            today.year, today.month, calendar.monthrange(today.year, today.month)[1]
        ).strftime("%Y-%m-%d"),
    }
    return render(request, "leave/dashboard.html", context)


@login_required
@hx_request_required
def dashboard_leave_request(request):
    """
    function used to view leave request table.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave requests table.
    """
    requests_ids = []
    today = date.today()
    day = request.GET.get("date")
    employee = request.user.employee_get
    leave_requests = LeaveRequest.objects.filter(employee_id=employee)

    if day:
        day = datetime.strptime(day, "%Y-%m")
        leave_requests = leave_requests.filter(
            start_date__month=day.month, start_date__year=day.year
        )
    else:
        leave_requests = leave_requests.filter(
            start_date__month=today.month, start_date__year=today.year
        )

    requests_ids = [request.id for request in leave_requests]
    context = {
        "leave_requests": leave_requests,
        "dashboard": "dashboard",
        "requests_ids": requests_ids,
    }
    return render(request, "leave/leave_request/dashboard_leave_requests.html", context)


@login_required
def available_leave_chart(request):
    """
    function used to generate available leave chart in employee dashboard.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, dataset, message.
    """
    user = request.user.employee_get
    available_leaves = AvailableLeave.objects.filter(employee_id=user).exclude(
        available_days=0
    )
    leave_count = []
    labels = []
    for leave in available_leaves:
        leave_count.append(leave.available_days + leave.carryforward_days)

        labels.append(leave.leave_type_id.name)
    dataset = [
        {
            "label": _("Total leaves available"),
            "data": leave_count,
        },
    ]
    response = {
        "labels": labels,
        "dataset": dataset,
        "message": _("Oops!! No leaves available for you this month..."),
    }
    return JsonResponse(response)


@login_required
def employee_leave_chart(request):
    """
    function used to generate employee leave chart in Admin dashboard.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, dataset, message.
    """
    # Names and leave types of the whole company: the same rule as the
    # department chart next to it.
    if not (
        request.user.is_superuser or request.user.has_perm("leave.view_leaverequest")
    ):
        return JsonResponse({"no_permission": True})
    work_where_held(request.user, "leave.view_leaverequest")

    day = date.today()
    if request.GET.get("date"):
        day = request.GET.get("date")
        day = datetime.strptime(day, "%Y-%m")

    leave_requests = LeaveRequest.objects.filter(
        employee_id__is_active=True, status__in=["approved", "cancel_requested"]
    )
    leave_requests = leave_requests.filter(
        start_date__month=day.month, start_date__year=day.year
    )

    leave_types = leave_requests.values_list("leave_type_id__name", flat=True)

    labels = []
    dataset = []
    for employee in leave_requests.filter(
        start_date__month=day.month, start_date__year=day.year
    ):
        labels.append(employee.employee_id)

    for leave_type in list(set(leave_types)):
        dataset.append(
            {
                "label": leave_type,
                "data": [],
            }
        )

    labels = list(set(labels))
    total_leave_with_type = defaultdict(lambda: defaultdict(float))

    for label in labels:
        leaves = leave_requests.filter(
            employee_id=label, start_date__month=day.month, start_date__year=day.year
        )
        for leave in leaves:
            total_leave_with_type[leave.leave_type_id.name][label] += round(
                leave.requested_days, 2
            )

    for data in dataset:
        dataset_label = data["label"]
        data["data"] = [total_leave_with_type[dataset_label][label] for label in labels]

    employee_label = []
    for employee in list(set(labels)):
        employee_label.append(
            f"{employee.employee_first_name} {employee.employee_last_name}"
        )
    response = {
        "labels": employee_label,
        "dataset": dataset,
        "message": _("No leave request this month"),
    }
    return JsonResponse(response)


@login_required
def department_leave_chart(request):
    """
    function used to generate department leave chart in Admin dashboard.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, dataset.
    """
    if not (
        request.user.is_superuser or request.user.has_perm("leave.view_leaverequest")
    ):
        return JsonResponse({"no_permission": True})
    work_where_held(request.user, "leave.view_leaverequest")

    from_param = request.GET.get("from_date")
    to_param = request.GET.get("to_date")
    leave_request = LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"], employee_id__is_active=True
    )
    if from_param and to_param:
        try:
            range_start = date.fromisoformat(from_param)
            range_end = date.fromisoformat(to_param)
            leave_request = leave_request.filter(start_date__lte=range_end).filter(
                Q(end_date__gte=range_start)
                | Q(end_date__isnull=True, start_date__gte=range_start)
            )
        except ValueError:
            day = date.today()
            leave_request = leave_request.filter(
                start_date__month=day.month, start_date__year=day.year
            )
    else:
        day = date.today()
        if request.GET.get("date"):
            day = datetime.strptime(request.GET.get("date"), "%Y-%m")
        leave_request = leave_request.filter(
            start_date__month=day.month, start_date__year=day.year
        )

    departments = Department.objects.all()
    department_counts = {dep.department: 0 for dep in departments}
    leave_dates = []
    labels = []
    for leave in leave_request:
        for leave_date in leave.requested_dates():
            leave_dates.append(leave_date.strftime("%Y-%m-%d"))

        for dep in departments:
            if dep == leave.employee_id.get_department():
                department_counts[dep.department] += leave.requested_days

    for department, count in department_counts.items():
        if count != 0:
            labels.append(department)
    values = list(department_counts.values())
    values = [value for value in values if value != 0]
    dataset = [
        {
            "label": "",
            "data": values,
        },
    ]
    response = {
        "labels": labels,
        "dataset": dataset,
        "message": _("No leave requests for this month."),
    }
    return JsonResponse(response)


@login_required
def leave_type_chart(request):
    """
    function used to generate leave type chart in Admin dashboard.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, dataset.
    """
    # Totals of the whole company: the same rule as the charts next to it.
    if not (
        request.user.is_superuser or request.user.has_perm("leave.view_leaverequest")
    ):
        return JsonResponse({"no_permission": True})
    work_where_held(request.user, "leave.view_leaverequest")

    day = date.today()
    if request.GET.get("date"):
        day = request.GET.get("date")
        day = datetime.strptime(day, "%Y-%m")

    leave_types = LeaveType.objects.all()
    leave_type_count = {types.name: 0 for types in leave_types}
    leave_request = LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"]
    )
    leave_request = leave_request.filter(
        start_date__month=day.month, start_date__year=day.year
    )
    for leave in leave_request:
        for lev in leave_types:
            if lev == leave.leave_type_id:
                leave_type_count[lev.name] += leave.requested_days

    # labels = [leave_type.name for leave_type in leave_types]
    labels = []
    for leave_type, count in leave_type_count.items():
        if count != 0:
            labels.append(leave_type)
    values = list(leave_type_count.values())
    values = [value for value in values if value != 0]

    response = {
        "labels": labels,
        "dataset": [
            {
                "data": values,
            },
        ],
        "message": _("No leave requests for any leave type this month."),
    }
    return JsonResponse(response)


@login_required
def leave_over_period(request):
    """
    function used to generate leave over a week chart in Admin dashboard.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return Json response of labels, dataset.
    """
    if not (
        request.user.is_superuser or request.user.has_perm("leave.view_leaverequest")
    ):
        return JsonResponse({"no_permission": True})
    work_where_held(request.user, "leave.view_leaverequest")

    today = date.today()
    from_param = request.GET.get("from_date")
    to_param = request.GET.get("to_date")
    period_dates = None
    bucket = "day"
    if from_param and to_param:
        try:
            range_start = date.fromisoformat(from_param)
            range_end = date.fromisoformat(to_param)
            period_dates = [
                range_start + timedelta(days=i)
                for i in range((range_end - range_start).days + 1)
            ]
            bucket = request.GET.get("bucket")
            if bucket not in ("day", "week", "month"):
                span = len(period_dates)
                # A whole calendar month is at most 31 days and should read day by day.
                bucket = "day" if span <= 31 else "week" if span <= 180 else "month"
        except ValueError:
            period_dates = None
    if period_dates is None:
        if request.GET.get("period") == "month":
            # Full current calendar month -- used by the main analytics
            # dashboard, which wants the whole month's trend rather than just
            # the current week.
            start_of_month = today.replace(day=1)
            next_month = start_of_month.replace(day=28) + timedelta(days=4)
            end_of_month = next_month.replace(day=1) - timedelta(days=1)
            period_dates = [
                start_of_month + timedelta(days=i)
                for i in range((end_of_month - start_of_month).days + 1)
            ]
        else:
            start_of_week = week_start(today)
            period_dates = [start_of_week + timedelta(days=i) for i in range(6)]
    leave_request = LeaveRequest.objects.filter(
        status__in=["approved", "cancel_requested"],
        employee_id__is_active=True,
        start_date__lte=period_dates[-1],
    ).filter(
        Q(end_date__gte=period_dates[0])
        | Q(end_date__isnull=True, start_date__gte=period_dates[0])
    )
    by_department = request.GET.get("group") == "department"
    # ``count=requests`` counts each approved request once per point instead of
    # adding up the days it covers, so a two-day leave is one, not two.
    count_requests = request.GET.get("count") == "requests"
    per_day = {}
    per_dept_day = {}
    request_dates = []  # (department, request pk, its days) -- for count=requests
    for leave in leave_request.select_related(
        "employee_id__employee_work_info__department_id"
    ):
        dept_name = ""
        if by_department:
            work_info = getattr(leave.employee_id, "employee_work_info", None)
            dept = getattr(work_info, "department_id", None)
            dept_name = dept.department if dept else _("No department")
        leave_dates = list(leave.requested_dates())
        request_dates.append((dept_name, leave.pk, leave_dates))
        for leave_date in leave_dates:
            per_day[leave_date] = per_day.get(leave_date, 0) + 1
            if by_department:
                days = per_dept_day.setdefault(dept_name, {})
                days[leave_date] = days.get(leave_date, 0) + 1

    # Group the days into buckets (a bucket is clipped to the requested range).
    def bucket_key(day):
        if bucket == "week":
            return week_start(day)
        if bucket == "month":
            return day.replace(day=1)
        return day

    buckets = {}
    for period_date in period_dates:
        key = bucket_key(period_date)
        entry = buckets.setdefault(key, {"first": period_date, "last": period_date})
        entry["last"] = period_date

    def bucketed(day_counts):
        totals = {key: 0 for key in buckets}
        for day, n in day_counts.items():
            key = bucket_key(day)
            if key in totals and period_dates[0] <= day <= period_dates[-1]:
                totals[key] += n
        return list(totals.values())

    def unique_requests(department=None):
        """Distinct requests with at least one day in each bucket."""
        seen = {key: set() for key in buckets}
        for dept_name, pk, days in request_dates:
            if department is not None and dept_name != department:
                continue
            for day in days:
                if period_dates[0] <= day <= period_dates[-1]:
                    seen[bucket_key(day)].add(pk)
        return [len(pks) for pks in seen.values()]

    labels = []
    for key, entry in buckets.items():
        if bucket == "week":
            first, last = entry["first"], entry["last"]
            labels.append(
                first.strftime("%d %b")
                if first == last
                else f"{first.strftime('%d %b')} - {last.strftime('%d %b')}"
            )
        elif bucket == "month":
            labels.append(key.strftime("%b %Y"))
        else:
            labels.append(key.strftime("%d-%m-%Y"))

    if by_department:
        # Every department gets a line (flat if it had no leave), busiest first.
        for name in Department.objects.values_list("department", flat=True):
            per_dept_day.setdefault(name, {})
        dataset = [
            {
                "label": name,
                "data": unique_requests(name) if count_requests else bucketed(days),
            }
            for name, days in per_dept_day.items()
        ]
        dataset.sort(key=lambda d: (-sum(d["data"]), str(d["label"])))
    else:
        dataset = (
            {
                "label": _("Leave Trends"),
                "data": unique_requests() if count_requests else bucketed(per_day),
            },
        )

    response = {
        "labels": labels,
        # The exact days each bucket covers, so a caller can open the leave
        # behind a point without parsing the display label back into dates.
        "ranges": [
            {"from": entry["first"].isoformat(), "to": entry["last"].isoformat()}
            for entry in buckets.values()
        ],
        "dataset": dataset,
    }
    return JsonResponse(response)


@login_required
@hx_request_required
@own_write_rule("own leave request")
def leave_request_create(request):
    """
    function used to create leave request from calendar.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave request form template
    POST : return leave request view
    """
    previous_data = unquote(request.GET.urlencode())[len("pd=") :]
    emp = request.user.employee_get
    emp_id = emp.id

    form = UserLeaveRequestCreationForm(employee=emp)
    if request.method == "POST":
        form = UserLeaveRequestCreationForm(request.POST, request.FILES, employee=emp)
        if int(form.data["employee_id"]) == int(emp_id):
            if form.is_valid():
                leave_request = form.save(commit=False)
                save = True

                if leave_request.leave_type_id.require_approval == "no":
                    employee_id = leave_request.employee_id
                    leave_type_id = leave_request.leave_type_id
                    available_leave = AvailableLeave.objects.get(
                        leave_type_id=leave_type_id, employee_id=employee_id
                    )
                    charge_leave_request(leave_request, available_leave)
                    leave_request.status = "approved"
                    available_leave.save()
                if save:
                    leave_request.created_by = request.user.employee_get
                    leave_request.save()

                    if multiple_approvals_check(leave_request.id):
                        conditional_requests = multiple_approvals_check(
                            leave_request.id
                        )
                        managers = []
                        for manager in conditional_requests["managers"]:
                            managers.append(manager.employee_user_id)
                        with contextlib.suppress(Exception):
                            notify.send(
                                request.user.employee_get,
                                recipient=managers[0],
                                verb=gettext_noop(
                                    "You have a new leave request to validate."
                                ),
                                icon="people-circle",
                                redirect=f"/leave/request-view?id={leave_request.id}",
                            )

                    messages.success(request, _("Leave request created successfully.."))
                    with contextlib.suppress(Exception):
                        notify.send(
                            request.user.employee_get,
                            recipient=leave_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                            verb=gettext_noop(
                                "New leave request created for %(employee)s."
                            ),
                            verb_params={"employee": str(leave_request.employee_id)},
                            icon="people-circle",
                            redirect=reverse("request-view")
                            + f"?id={leave_request.id}",
                        )

                    mail_thread = LeaveMailSendThread(
                        request, leave_request, type="request"
                    )
                    mail_thread.start()
                    form = UserLeaveRequestCreationForm(employee=emp)
                    if len(LeaveRequest.objects.filter(employee_id=emp_id)) == 1:
                        return HorillaRedirect(request)
            return render(
                request,
                "leave/user_leave/request_form.html",
                {
                    "form": form,
                    "pd": previous_data,
                },
            )
        else:
            messages.error(request, _("You don't have permission"))
            return HorillaRedirect(request)
    return render(
        request,
        "leave/user_leave/request_form.html",
        {
            "form": form,
            "pd": previous_data,
        },
    )


@login_required
def employee_leave_details(request):
    balance_count = ""
    employee = request.POST.get("employee_id")
    if not employee:
        return HorillaRedirect(request, message=_("No leave found matching the query."))
    if not may_see_leave_balance(request, employee):
        return handle_no_permission(request)
    date = request.POST.get("date", "")
    if request.POST["leave_type"] and request.POST["employee_id"]:
        leave_type_id = request.POST["leave_type"]
        leave_type = LeaveType.objects.filter(id=leave_type_id).first()
        balance = AvailableLeave.objects.filter(
            Q(leave_type_id=leave_type.id) & Q(employee_id=employee)
        )
        for i in balance:
            balance_count = i.available_days
        if date:
            # forcasted_leaves takes the date being requested and returns the
            # days that will have been granted by then. This previously called
            # a no-argument overload that returned a {"YYYY-MM": days} dict and
            # subscripted it with date[:7]; that definition was shadowed by
            # this one further down leave/models.py, so the call raised
            # TypeError and the bare except dropped the forecast from the
            # reported balance entirely.
            #
            # `date` is unvalidated POST input and forcasted_leaves parses it
            # with strptime, so a malformed value raises ValueError. Caught
            # narrowly rather than with the previous bare except, which also
            # hid the TypeError above.
            first_balance = balance.first()
            if first_balance:
                try:
                    balance_count += first_balance.forcasted_leaves(date)
                except (ValueError, TypeError):
                    logger.warning(
                        "employee_leave_details: ignoring unparseable date %r",
                        date,
                    )
    return JsonResponse({"leave_count": balance_count, "employee": employee})


@login_required
def leave_allocation_request_view(request):
    """
    function used to view leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave allocation request view template
    """
    employee = request.user.employee_get
    queryset = LeaveAllocationRequest.objects.all().order_by("-id")
    queryset = LeaveAllocationRequestFilter(request.GET, queryset).qs
    queryset = filtersubordinates(
        request, queryset, "leave.view_leaveallocationrequest"
    )
    page_number = request.GET.get("page")
    leave_allocation_requests = paginator_qry(queryset, page_number)
    requests_ids = json.dumps(
        list(leave_allocation_requests.object_list.values_list("id", flat=True))
    )
    my_leave_allocation_requests = LeaveAllocationRequest.objects.filter(
        employee_id=employee.id
    ).order_by("-id")
    my_leave_allocation_requests = LeaveAllocationRequestFilter(
        request.GET, my_leave_allocation_requests
    ).qs
    my_page_number = request.GET.get("m_page")
    my_leave_allocation_requests = paginator_qry(
        my_leave_allocation_requests, my_page_number
    )
    my_requests_ids = json.dumps(
        list(my_leave_allocation_requests.object_list.values_list("id", flat=True))
    )
    leave_allocation_request_filter = LeaveAllocationRequestFilter()
    previous_data = request.GET.urlencode()
    data_dict = parse_qs(previous_data)
    data_dict = get_key_instances(LeaveAllocationRequest, data_dict)
    context = {
        "leave_allocation_requests": leave_allocation_requests,
        "my_leave_allocation_requests": my_leave_allocation_requests,
        "pd": previous_data,
        "form": leave_allocation_request_filter.form,
        "filter_dict": data_dict,
        "gp_fields": LeaveAllocationRequestReGroup.fields,
        "requests_ids": requests_ids,
        "my_requests_ids": my_requests_ids,
    }
    return render(
        request,
        "leave/leave_allocation_request/leave_allocation_request_view.html",
        context=context,
    )


@login_required
@hx_request_required
def leave_allocation_request_single_view(request, req_id):
    """
    function used to present the leave allocation request detailed view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    req_id : leave allocation request id

    Returns:
    return leave allocation request single view
    """
    my_request = False
    if request.GET.get("my_request") == "True":
        my_request = True
    requests_ids_json = request.GET.get("instances_ids")
    previous_id = next_id = None
    if requests_ids_json:
        requests_ids = json.loads(requests_ids_json)
        previous_id, next_id = closest_numbers(requests_ids, req_id)
    leave_allocation_request = LeaveAllocationRequest.find(req_id)
    if not leave_allocation_request:
        return HttpResponse()
    if not _may_act_on_leave_request(
        request,
        leave_allocation_request,
        "leave.view_leaveallocationrequest",
        owner_allowed=True,
    ):
        return handle_no_permission(request)
    context = {
        "leave_allocation_request": leave_allocation_request,
        "my_request": my_request,
        "instances_ids": requests_ids_json,
        "previous": previous_id,
        "next": next_id,
        "dashboard": request.GET.get("dashboard"),
    }
    return render(
        request,
        "leave/leave_allocation_request/leave_allocation_request_single_view.html",
        context=context,
    )


@login_required
@hx_request_required
@own_write_rule("allocation request for oneself or one's reports")
def leave_allocation_request_create(request):
    """
    function used to create leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns:
    GET : return leave allocation request form template
    POST : return leave allocation request view
    """
    employee = request.user.employee_get
    if request.method == "POST" and not employees_in_scope(
        request,
        request.POST.getlist("employee_id"),
        "leave.add_leaveallocationrequest",
        include_self=True,
    ):
        return handle_no_permission(request)
    form = LeaveAllocationRequestForm(initial={"employee_id": employee})
    form = choosesubordinates(request, form, "leave.add_leaveallocationrequest")
    form.fields["employee_id"].queryset = form.fields[
        "employee_id"
    ].queryset | Employee.objects.filter(employee_user_id=request.user)
    if request.method == "POST":
        form = LeaveAllocationRequestForm(request.POST, request.FILES)
        if form.is_valid():
            leave_allocation_request = form.save(commit=False)
            leave_allocation_request.skip_history = False
            leave_allocation_request.save()
            messages.success(request, _("New Leave allocation request is created"))
            with contextlib.suppress(Exception):
                notify.send(
                    request.user.employee_get,
                    recipient=leave_allocation_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                    verb=gettext_noop(
                        "New leave allocation request created for %(employee)s."
                    ),
                    verb_params={"employee": str(leave_allocation_request.employee_id)},
                    icon="people-cicle",
                    redirect=reverse("leave-allocation-request-view")
                    + f"?id={leave_allocation_request.id}",
                )
            return HorillaRedirect(request)
    context = {"form": form}
    return render(
        request,
        "leave/leave_allocation_request/leave_allocation_request_create.html",
        context=context,
    )


@login_required
@hx_request_required
def leave_allocation_request_filter(request):
    field = request.GET.get("field")
    employee = request.user.employee_get
    page_number = request.GET.get("page")
    my_page_number = request.GET.get("m_page")
    previous_data = request.GET.urlencode()
    template = "leave/leave_allocation_request/leave_allocation_request_list.html"

    # Filter leave allocation requests
    leave_allocation_requests_filtered = LeaveAllocationRequestFilter(
        request.GET
    ).qs.order_by("-id")
    my_leave_allocation_requests_filtered = LeaveAllocationRequest.objects.filter(
        employee_id=employee.id
    ).order_by("-id")
    my_leave_allocation_requests_filtered = LeaveAllocationRequestFilter(
        request.GET, my_leave_allocation_requests_filtered
    ).qs
    leave_allocation_requests_filtered = filtersubordinates(
        request, leave_allocation_requests_filtered, "leave.view_leaveallocationrequest"
    )

    # Sort leave allocation requests if requested
    if request.GET.get("sortby"):
        leave_allocation_requests_filtered = sortby(
            request, leave_allocation_requests_filtered, "sortby"
        )

    # Group leave allocation requests if field parameter is provided
    if field:
        leave_allocation_requests = group_by_queryset(
            leave_allocation_requests_filtered, field, page_number, "page"
        )
        my_leave_allocation_requests = group_by_queryset(
            my_leave_allocation_requests_filtered, field, my_page_number, "m_page"
        )

        # Convert IDs to JSON format for details view
        list_values = [entry["list"] for entry in leave_allocation_requests]
        id_list = [
            instance.id for value in list_values for instance in value.object_list
        ]
        requests_ids = json.dumps(list(id_list))

        list_values = [entry["list"] for entry in my_leave_allocation_requests]
        id_list = [
            instance.id for value in list_values for instance in value.object_list
        ]
        my_requests_ids = json.dumps(list(id_list))
        template = (
            "leave/leave_allocation_request/leave_allocation_request_group_by.html"
        )
    else:
        leave_allocation_requests = paginator_qry(
            leave_allocation_requests_filtered, page_number
        )
        my_leave_allocation_requests = paginator_qry(
            my_leave_allocation_requests_filtered, my_page_number
        )
        requests_ids = json.dumps(
            list(leave_allocation_requests.object_list.values_list("id", flat=True))
        )
        my_requests_ids = json.dumps(
            list(my_leave_allocation_requests.object_list.values_list("id", flat=True))
        )

    # Parse previous data and construct context for filter tag
    data_dict = parse_qs(previous_data)
    data_dict = get_key_instances(LeaveAllocationRequest, data_dict)
    data_dict.pop("m_page", None)

    context = {
        "leave_allocation_requests": leave_allocation_requests,
        "my_leave_allocation_requests": my_leave_allocation_requests,
        "pd": previous_data,
        "filter_dict": data_dict,
        "field": field,
        "requests_ids": requests_ids,
        "my_requests_ids": my_requests_ids,
    }
    return render(request, template, context=context)


@login_required
@hx_request_required
@leave_allocation_change_permission()
def leave_allocation_request_update(request, req_id):
    """
    function used to update leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    req_id : leave allocation request id

    Returns:
    GET : return leave allocation request update template
    POST : return leave allocation request view
    """
    leave_allocation_request = LeaveAllocationRequest.objects.get(id=req_id)
    if request.method == "POST" and not employees_in_scope(
        request,
        request.POST.getlist("employee_id"),
        "leave.change_leaveallocationrequest",
        include_self=True,
    ):
        return handle_no_permission(request)
    form = LeaveAllocationRequestForm(instance=leave_allocation_request)
    form = choosesubordinates(request, form, "leave.add_leaveallocationrequest")
    form.fields["employee_id"].queryset = form.fields[
        "employee_id"
    ].queryset | Employee.objects.filter(employee_user_id=request.user)
    if leave_allocation_request.status != "approved":
        if request.method == "POST":
            form = LeaveAllocationRequestForm(
                request.POST, request.FILES, instance=leave_allocation_request
            )
            if form.is_valid():
                leave_allocation_request = form.save(commit=False)
                leave_allocation_request.skip_history = False
                leave_allocation_request.save()
                messages.success(
                    request, _("Leave allocation request is updated successfully.")
                )
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=leave_allocation_request.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        verb=gettext_noop(
                            "Leave allocation request updated for %(employee)s."
                        ),
                        verb_params={
                            "employee": str(leave_allocation_request.employee_id)
                        },
                        icon="people-cicle",
                        redirect=reverse("leave-allocation-request-view")
                        + f"?id={leave_allocation_request.id}",
                    )
                return HorillaRedirect(request)
        return render(
            request,
            "leave/leave_allocation_request/leave_allocation_request_update.html",
            {"form": form, "req_id": req_id},
        )
    else:
        messages.error(request, _("You can't update this request..."))
        return HorillaRedirect(request)


def _approve_leave_allocation(request, leave_allocation_request):
    """
    Approve one leave allocation request: add the days to the employee's
    balance and notify them. Returns False unless it is still "requested".
    Shared by the single and the bulk approve views.
    """
    if leave_allocation_request.status != "requested":
        return False
    employee = leave_allocation_request.employee_id
    if (
        employee.available_leave.all()
        .filter(leave_type_id=leave_allocation_request.leave_type_id)
        .exists()
    ):
        available_leave = (
            employee.available_leave.all()
            .filter(leave_type_id=leave_allocation_request.leave_type_id)
            .first()
        )
    else:
        available_leave = AvailableLeave(
            leave_type_id=leave_allocation_request.leave_type_id,
            employee_id=employee,
        )
    available_leave.available_days += leave_allocation_request.requested_days
    available_leave.save()
    leave_allocation_request.status = "approved"
    leave_allocation_request.save()
    with contextlib.suppress(Exception):
        notify.send(
            request.user.employee_get,
            recipient=leave_allocation_request.employee_id.employee_user_id,
            verb=gettext_noop("Your leave allocation request has been approved"),
            icon="people-circle",
            redirect=reverse("leave-allocation-request-view")
            + f"?id={leave_allocation_request.id}",
        )
    return True


def _reject_leave_allocation(request, leave_allocation_request, reason):
    """
    Reject one leave allocation request (taking back days that were already
    granted) and notify the employee. Returns False unless it is "requested"
    or "approved". Shared by the single and the bulk reject views.
    """
    if leave_allocation_request.status not in ("requested", "approved"):
        return False
    leave_allocation_request.reject_reason = reason
    if leave_allocation_request.status == "approved":
        leave_type = leave_allocation_request.leave_type_id
        requested_days = leave_allocation_request.requested_days
        available_leave = AvailableLeave.objects.filter(
            leave_type_id=leave_type,
            employee_id=leave_allocation_request.employee_id,
        ).first()
        if available_leave:
            available_leave.available_days = max(
                0, available_leave.available_days - requested_days
            )
            available_leave.save()
    leave_allocation_request.status = "rejected"
    leave_allocation_request.save()
    with contextlib.suppress(Exception):
        notify.send(
            request.user.employee_get,
            recipient=leave_allocation_request.employee_id.employee_user_id,
            verb=gettext_noop("Your leave allocation request has been rejected"),
            icon="people-circle",
            redirect=reverse("leave-allocation-request-view")
            + f"?id={leave_allocation_request.id}",
        )
    return True


@login_required
@require_http_methods(["POST"])
@leave_allocation_reject_permission()
def leave_allocation_request_approve(request, req_id):
    """
    function used to approve a leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    req_id : leave allocation request id

    Returns:
    GET :It returns to the default leave allocation request view template.
    """
    leave_allocation_request = LeaveAllocationRequest.objects.get(id=req_id)
    if _approve_leave_allocation(request, leave_allocation_request):
        messages.success(request, _("Leave allocation request approved successfully"))
    else:
        messages.error(request, _("The leave allocation request can't be approved"))
    return HorillaRedirect(request)


@login_required
@hx_request_required
@leave_allocation_reject_permission()
def leave_allocation_request_reject(request, req_id):
    """
    function used to Reject leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave allocation request id

    Returns:
    GET : It returns to the default leave allocation request view template.

    """
    leave_allocation_request = LeaveAllocationRequest.objects.get(id=req_id)
    if (
        leave_allocation_request.status == "requested"
        or leave_allocation_request.status == "approved"
    ):
        form = LeaveAllocationRequestRejectForm()
        if request.method == "POST":
            form = LeaveAllocationRequestRejectForm(request.POST)
            if form.is_valid():
                _reject_leave_allocation(
                    request, leave_allocation_request, form.cleaned_data["reason"]
                )
                messages.success(
                    request, _("Leave allocation request rejected successfully")
                )
                return HorillaRedirect(request)
        return render(
            request,
            "leave/leave_allocation_request/leave_allocation_request_reject_form.html",
            {"form": form, "req_id": req_id},
        )
    else:
        messages.error(request, _("The leave allocation request can't be rejected"))
        return HorillaRedirect(request)


@login_required
@require_http_methods(["POST"])
@hx_request_required
@leave_allocation_delete_permission()
def leave_allocation_request_delete(request, req_id):
    """
    function used to delete leave allocation request.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id : leave allocation request id

    Returns:
    GET : return leave allocation request view template
    """
    request_copy = request.GET.copy()
    request_copy.pop("instances_ids", None)
    previous_data = request_copy.urlencode()

    try:
        leave_allocation_request = LeaveAllocationRequest.objects.get(id=req_id)

        if leave_allocation_request.status != "approved":
            leave_allocation_request.delete()
            messages.success(
                request, _("Leave allocation request deleted successfully..")
            )
        else:
            messages.error(request, _("Approved request can't be deleted."))
    except LeaveAllocationRequest.DoesNotExist:
        messages.error(request, _("Leave allocation request not found."))
    except OverflowError:
        messages.error(request, _("Leave allocation request not found."))

    except ProtectedError:
        messages.error(request, _("Related entries exist"))
    hx_target = request.META.get("HTTP_HX_TARGET")
    previous_data = request.GET.urlencode()
    if hx_target and hx_target == "leave-allocation":
        leave_allocations = LeaveAllocationRequest.objects.all()
        if leave_allocations.exists():
            return redirect(f"/leave/leave-allocation-request-filter?{previous_data}")
        else:
            return HorillaRedirect(request)
    elif hx_target and hx_target == "genericModalBody":
        instances_ids = request.GET.get("instances_ids")
        instances_list = json.loads(instances_ids)
        if req_id in instances_list:
            instances_list.remove(req_id)
            previous_instance, next_instance = closest_numbers(
                json.loads(instances_ids), req_id
            )
        return redirect(
            f"/leave/detail-leave-allocation-request/{next_instance}/?{previous_data}&instance_ids={instances_list}&deleted=true"
        )
    else:

        return redirect(reverse("leave-allocation-request-view"))


def _can_decide_leave_allocation(request, leave_allocation_request):
    """Approve / reject right, same rule as leave_allocation_reject_permission."""
    # Never your own request: approving credits the balance.
    if request.user.employee_get == leave_allocation_request.employee_id:
        return False
    work_info = getattr(
        leave_allocation_request.employee_id, "employee_work_info", None
    )
    manager = work_info.reporting_manager_id if work_info else None
    return holds_permission_on(
        request.user, "leave.change_leaveallocationrequest", leave_allocation_request
    ) or (manager is not None and request.user.employee_get == manager)


def _can_delete_leave_allocation(request, leave_allocation_request):
    """Delete right, same rule as leave_allocation_delete_permission."""
    return _can_decide_leave_allocation(request, leave_allocation_request) or (
        request.user.employee_get == leave_allocation_request.employee_id
    )


@login_required
@require_http_methods(["POST"])
def leave_allocation_bulk_approve(request):
    """
    Approve a bulk of leave allocation requests. Reports how many were approved
    (X-Hlv-Bulk-Result); the browser shows them in a result dialog.
    """
    ids = _posted_ids(request)
    done = 0
    for req_id in ids:
        allocation = LeaveAllocationRequest.objects.filter(id=req_id).first()
        if allocation and _can_decide_leave_allocation(request, allocation):
            if _approve_leave_allocation(request, allocation):
                done += 1
    return with_bulk_result(JsonResponse({"message": "Success"}), done, len(ids) - done)


@login_required
@require_http_methods(["POST"])
def leave_allocation_bulk_reject(request):
    """
    Reject a bulk of leave allocation requests with one reason. Reports how many
    were rejected (X-Hlv-Bulk-Result).
    """
    ids = _posted_ids(request)
    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        return with_bulk_result(
            JsonResponse({"message": "A rejection reason is required."}, status=400),
            0,
            len(ids),
        )
    done = 0
    for req_id in ids:
        allocation = LeaveAllocationRequest.objects.filter(id=req_id).first()
        if allocation and _can_decide_leave_allocation(request, allocation):
            if _reject_leave_allocation(request, allocation, reason):
                done += 1
    return with_bulk_result(JsonResponse({"message": "Success"}), done, len(ids) - done)


@login_required
@require_http_methods(["POST"])
def leave_allocation_bulk_delete(request):
    """
    Delete a bulk of leave allocation requests. Only "requested" ones can be
    deleted, the same rows whose Delete button is enabled in the list; approved
    and rejected ones are left alone. The browser works the Total / Deleted /
    Failed numbers out from which ids still exist, so no counts are returned here.
    """
    for req_id in _posted_ids(request):
        allocation = LeaveAllocationRequest.objects.filter(id=req_id).first()
        if (
            allocation
            and allocation.status == "requested"
            and _can_delete_leave_allocation(request, allocation)
        ):
            with contextlib.suppress(ProtectedError):
                allocation.delete()
    return JsonResponse({"message": "Success"})


@login_required
def assigned_leave_select(request):
    page_number = request.GET.get("page")
    employees = AvailableLeave.objects.none()

    if page_number == "all":
        if holds_everywhere(request.user, "leave.view_availableleave"):
            employees = AvailableLeave.objects.all()
        else:
            employees = AvailableLeave.objects.filter(
                employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
            )
            employees = rows_or_own(
                request.user,
                AvailableLeave.objects.all(),
                employees,
                "leave.view_availableleave",
            )

    employee_ids = [str(emp.id) for emp in employees]
    total_count = employees.count()

    context = {"employee_ids": employee_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
def assigned_leave_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        own = AvailableLeave.objects.filter(
            employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
        )
        employee_filter = AssignedLeaveFilter(
            filters,
            queryset=rows_or_own(
                request.user,
                AvailableLeave.objects.all(),
                own,
                "leave.view_availableleave",
            ),
        )

        # Get the filtered queryset
        filtered_employees = employee_filter.qs

        employee_ids = [str(emp.id) for emp in filtered_employees]
        total_count = filtered_employees.count()

        context = {"employee_ids": employee_ids, "total_count": total_count}

    return JsonResponse(context)


@login_required
@require_http_methods(["POST"])
@manager_can_enter("leave.delete_leaverequest")
def leave_request_bulk_delete(request):
    """
    This method is used to delete a bulk of leave requests.
    """
    ids = parse_id_list(request.POST.get("ids"))
    count = 0  # To track the number of successfully deleted requests
    for leave_request_id in ids:
        try:
            leave_request = LeaveRequest.objects.get(id=leave_request_id)
            employee = leave_request.employee_id
            # Same rule as the single delete: the decorator only asks whether
            # the caller manages anybody, so check each request.
            if not _may_act_on_leave_request(
                request, leave_request, "leave.delete_leaverequest", owner_allowed=True
            ):
                continue
            if leave_request.status == "requested":
                leave_request.delete()
                count += 1
            else:
                messages.error(
                    request,
                    _("{}'s leave request cannot be deleted.".format(employee)),
                )
        except Exception as e:
            messages.error(request, _("An error occurred: {}.".format(str(e))))

    if count > 0:
        messages.success(
            request,
            _("{count}  leave request(s) successfully deleted.".format(count=count)),
        )

    return JsonResponse({"message": "Success"})


@login_required
def leave_request_select(request):
    page_number = request.GET.get("page")
    leave_req = LeaveRequest.objects.none()

    if page_number == "all":
        if holds_everywhere(request.user, "leave.view_leaverequest"):
            leave_req = LeaveRequest.objects.all()
        else:
            leave_req = LeaveRequest.objects.filter(
                employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
            )
            leave_req = rows_or_own(
                request.user,
                LeaveRequest.objects.all(),
                leave_req,
                "leave.view_leaverequest",
            )

    req_ids = [str(lev.id) for lev in leave_req]
    total_count = leave_req.count()

    context = {"employee_ids": req_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
def leave_request_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    context = {}

    if page_number == "all":
        own = LeaveRequest.objects.filter(
            employee_id__employee_work_info__reporting_manager_id__employee_user_id=request.user
        )
        leave_filter = LeaveRequestFilter(
            filters,
            queryset=rows_or_own(
                request.user, LeaveRequest.objects.all(), own, "leave.view_leaverequest"
            ),
        )

        # Get the filtered queryset
        filtered_leave = leave_filter.qs

        req_ids = [str(lev.id) for lev in filtered_leave]
        total_count = filtered_leave.count()

        context = {"employee_ids": req_ids, "total_count": total_count}

    return JsonResponse(context)


@login_required
@require_http_methods(["POST"])
def user_request_bulk_delete(request):
    """
    This method is used to delete bulk of leaves requests
    """
    ids = parse_id_list(request.POST.get("ids"))
    for leave_request_id in ids:
        try:
            # Only the caller's own requests: the ids come from the client.
            leave_request = LeaveRequest.objects.get(
                id=leave_request_id, employee_id=request.user.employee_get
            )
            status = leave_request.status
            if leave_request.status == "requested":
                leave_request.delete()
                messages.success(
                    request,
                    _("Leave request deleted."),
                )
            else:
                messages.error(
                    request,
                    _("You cannot delete leave request with status {}.".format(status)),
                )
        except Exception as e:
            messages.error(request, _("Leave request not found."))
    return JsonResponse({"message": "Success"})


@login_required
def user_request_select(request):
    page_number = request.GET.get("page")
    user = request.user.employee_get
    leaves = LeaveRequest.objects.none()

    if page_number == "all":
        leaves = LeaveRequest.objects.filter(employee_id=user)

    req_id = [str(lev.id) for lev in leaves]
    total_count = leaves.count()

    context = {"employee_ids": req_id, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
def user_request_select_filter(request):
    page_number = request.GET.get("page")
    filtered = request.GET.get("filter")
    filters = json.loads(filtered) if filtered else {}
    user = request.user.employee_get
    context = {}

    if page_number == "all":
        leave_filter = UserLeaveRequestFilter(
            filters, queryset=LeaveRequest.objects.filter(employee_id=user)
        )

        # Get the filtered queryset
        filtered_leave = leave_filter.qs

        req_id = [str(emp.id) for emp in filtered_leave]
        total_count = filtered_leave.count()

        context = {"employee_ids": req_id, "total_count": total_count}

    return JsonResponse(context)


def _reset_policy(leave_type):
    """A line saying when a leave type resets, how much it gives and what it carries forward."""
    if not leave_type.reset:
        reset = _("Never Resets")
    elif leave_type.reset_based == "monthly":
        day = leave_type.reset_day
        reset = _("Resets Monthly On %(day)s") % {
            "day": (
                _("The Last Day") if day == "last day" else _("Day %(n)s") % {"n": day}
            )
        }
    elif leave_type.reset_based == "yearly":
        day = leave_type.reset_day
        month = calendar.month_name[int(leave_type.reset_month or 1)]
        reset = _("Resets Yearly On %(day)s %(month)s") % {
            "day": _("The Last Day Of") if day == "last day" else day,
            "month": month,
        }
    elif leave_type.reset_based == "weekly":
        reset = _("Resets Every %(day)s") % {
            "day": calendar.day_name[int(leave_type.reset_weekend or 0)]
        }
    else:
        reset = _("Resets Every %(n)s Days") % {
            "n": _days(leave_type.custom_reset_days or 1)
        }
    if leave_type.carryforward_type == "no carryforward":
        carry = _("No Carry Forward")
    else:
        if leave_type.carryforward_max is None:
            carry = _("Carry Forward, No Limit")
        else:
            carry = _("Carry Forward Up To %(n)s Days") % {
                "n": _days(leave_type.carryforward_max)
            }
        if leave_type.carryforward_type == "carryforward expire":
            carry = str(carry) + " (" + str(_("Expires")) + ")"
        else:
            carry = str(carry) + " (" + str(_("No Expiry")) + ")"
    allowance = _("%(n)s Days Each Reset") % {"n": _days(leave_type.total_days)}
    return " · ".join(str(part) for part in (reset, allowance, carry))


def _own_leave_request(request_id):
    """The request a form is editing (so it isn't counted against itself), from its id, or ``None``."""
    try:
        return (
            LeaveRequest.objects.filter(pk=int(request_id)).first()
            if request_id
            else None
        )
    except (TypeError, ValueError):
        return None


def _forecast_report(available_leave, end_date, needed, own_request_id=None):
    """
    The forecast shown on the leave request form: the balance now, each reset on the way to the day the leave
    ends, what is already taken from that cycle and what is left after this request. Judged the same way the
    form's validation is.
    """
    own = _own_leave_request(own_request_id)
    result = forecast.check(
        available_leave, end_date, needed, exclude=own, include_pending=True
    )
    balance = result.balance
    leave_type = available_leave.leave_type_id
    fmt = "%d %b %Y"
    now_available = available_leave.available_days or 0
    now_carryforward = available_leave.carryforward_days or 0
    steps = [
        {
            "date": timezone.localdate().strftime(fmt),
            "event": _("Balance Now"),
            "scheduled": "",
            "not_applied": False,
            "allowance": _days(now_available),
            "carryforward": _days(now_carryforward),
            "balance": _days(now_available + now_carryforward),
        }
    ]
    reset_label = (
        _("%(kind)s Reset") % {"kind": leave_type.get_reset_based_display()}
        if leave_type.reset_based
        else _("Reset")
    )
    # A leave the balance held now covers is taken from it; the resets on the way are listed because they refill
    # what is left, which is the figure the form ends on.
    shown = balance.steps
    after = ()  # the resets that refill a balance a leave was taken from
    if result.kind == forecast.OK_NOW:
        shown = after = forecast.reference_steps(
            available_leave, end_date, needed, exclude=own, include_pending=True
        )
    for step in shown:
        event = reset_label if step["kind"] == "reset" else _("Carry Forward Expiry")
        if step.get(
            "due_now"
        ):  # the date has passed; the scheduler applies it at its next run
            event = "%s (%s)" % (event, _("Due Now"))
        steps.append(
            {
                "date": step["date"].strftime(fmt),
                "event": event,
                # A reset applied late also shows the day it was meant for.
                "scheduled": (
                    step["scheduled"].strftime(fmt)
                    if step["scheduled"] != step["date"]
                    else ""
                ),
                # Past its date and still to be applied by the leave reset job.
                "not_applied": bool(step.get("due_now")),
                "allowance": _days(step["allowance"]),
                "carryforward": _days(step["carryforward"]),
                "balance": _days(step["allowance"] + step["carryforward"]),
            }
        )
    refilled_on = next(
        (step["date"] for step in reversed(after) if step["kind"] == "reset"), None
    )
    deductions = []
    if balance.pending:
        deductions.append((_("Waiting Requests"), "-" + _days(balance.pending)))
    deductions.append((_("This Request"), "-" + _days(needed)))
    fmt_range = "%d %b %Y"
    booked = []
    upcoming = (
        forecast._employee_requests(available_leave, ("requested", "approved"), own)
        .filter(end_date__gte=timezone.localdate())
        .order_by("start_date")[:10]
    )
    for other in upcoming:
        dates = other.start_date.strftime(fmt_range)
        if other.end_date != other.start_date:
            dates += " - " + other.end_date.strftime(fmt_range)
        status = _("Approved") if other.status == "approved" else _("Waiting")
        if other.provided_cycle:
            status = "%s · %s" % (status, _("Forecasted"))
        booked.append(
            {"dates": dates, "days": _days(other.requested_days or 0), "status": status}
        )
    return {
        "available": round(balance.total + balance.pending, 3),
        "booked": booked,
        "kind": result.kind,
        "policy": _reset_policy(leave_type),
        "steps": steps,
        "has_unapplied": any(step["not_applied"] for step in steps),
        "deductions": deductions,
        "left": _days(
            forecast.left_after(available_leave, balance, result.needed, after)
        ),
        # A leave the balance now covers comes off it first; ``left_now`` is what that leaves until the reset on
        # ``refilled_on`` (the last one listed) refills it, which ``left`` counts.
        "left_now": _days(balance.total - result.needed) if refilled_on else "",
        "refilled_on": refilled_on.strftime(fmt) if refilled_on else "",
        "short_by": _days(result.shortfall),
        "reset_on": balance.cycle_start,
    }


def _can_see_forecast(user):
    """The forecast table is for HR and managers; an employee only sees the balance."""
    from base.templatetags.basefilters import is_reportingmanager

    return user.has_perm("leave.view_availableleave") or is_reportingmanager(user)


@login_required
@hx_request_required
def employee_available_leave_count(request):
    leave_type_id = request.GET.get("leave_type_id")
    hx_target = request.META.get("HTTP_HX_TARGET")
    start_date_str = request.GET.get("start_date")
    end_date_str = request.GET.get("end_date")
    start_date_breakdown = request.GET.get("start_date_breakdown", "full_day")
    end_date_breakdown = request.GET.get("end_date_breakdown", "full_day")

    try:
        start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date()
    except:
        leave_type_id = None
    hx_target = request.META.get("HTTP_HX_TARGET", None)
    employee_id = (
        request.GET.getlist("employee_id")[0]
        if request.GET.getlist("employee_id")
        else None
    )
    referer = request.headers.get("Referer") or ""
    if employee_id and not may_see_leave_balance(request, employee_id):
        return handle_no_permission(request)

    if not employee_id and "user-request-view" in referer:
        employee_id = request.user.employee_get

    available_leave = (
        AvailableLeave.objects.filter(
            leave_type_id=leave_type_id, employee_id=employee_id
        ).first()
        if leave_type_id and employee_id
        else None
    )
    total_leave_days = available_leave.total_leave_days if available_leave else 0
    forcasted_days = 0

    effective_days = None
    try:
        end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        end_date = None

    if leave_type_id and start_date and end_date and end_date >= start_date:
        leave_type = LeaveType.objects.filter(id=leave_type_id).first()
        if leave_type:
            effective_days = effective_requested_days(
                employee_id,
                start_date,
                end_date,
                leave_type,
                start_date_breakdown,
                end_date_breakdown,
            )

    if not leave_type_id or not start_date:
        return render(
            request,
            "leave/leave_request/employee_available_leave_count.html",
            {"hx_target": hx_target},
        )

    employee_id = request.GET.getlist("employee_id")
    employee_id = employee_id[0] if employee_id else None

    available_leave = (
        AvailableLeave.objects.select_related("leave_type_id", "employee_id")
        .filter(leave_type_id=leave_type_id, employee_id=employee_id)
        .first()
    )

    total_leave_days = 0
    forcasted_days = 0
    pending_requests_days = 0

    reset_on = None
    report = None
    if available_leave:
        # The most that could be requested for these dates: what is held now, or what a reset before the end leaves.
        best = forecast.best_balance(available_leave, end_date or start_date)
        total_leave_days = max(best.total, 0)
        if best.resets:
            reset_on = best.cycle_start
            forcasted_days = available_leave.leave_type_id.total_days or 0
        if (
            available_leave.leave_type_id.limit_leave
            and end_date
            and end_date >= start_date
            and effective_days
        ):
            report = _forecast_report(
                available_leave,
                end_date,
                effective_days,
                request.GET.get("leave_request"),
            )
            # The badge shows the balance this request is judged against, the same figure the forecast ends on.
            total_leave_days = max(report["available"], 0)
            if report["kind"] != forecast.OK_FORECAST:
                forcasted_days = (
                    0  # the request comes off what is held now: no forecast to point at
                )

        # Only query pending requests if we have a valid employee
        if available_leave.employee_id_id:
            pending_requests_days = available_leave.employee_id.leaverequest_set.filter(
                status="requested",
                leave_type_id=leave_type_id,
                start_date__gte=datetime.today().date(),
            ).count()

    holiday_names = []
    if (
        start_date
        and end_date
        and start_date_breakdown == "full_day"
        and end_date_breakdown == "full_day"
    ):
        employee_obj = (
            available_leave.employee_id
            if available_leave
            else Employee.objects.filter(id=employee_id).first()
        )
        seen = set()
        for single_date in get_date_range(start_date, end_date):
            holiday = is_holiday(single_date, employee_obj)
            if holiday and holiday.name not in seen:
                seen.add(holiday.name)
                holiday_names.append(holiday.name)

    context = {
        "hx_target": hx_target,
        "leave_type_id": leave_type_id,
        "available_leave": available_leave,
        "total_leave_days": total_leave_days,
        "forcasted_days": forcasted_days,
        "reset_on": reset_on,
        "report": report,
        "can_see_forecast": _can_see_forecast(request.user),
        "pending_requests": pending_requests_days,
        "effective_requested_days": effective_days,
        "zero_requested_days": effective_days is not None and effective_days <= 0,
        "holiday_names": holiday_names,
    }
    return render(
        request, "leave/leave_request/employee_available_leave_count.html", context
    )


@login_required
@hx_request_required
@scoped_manager_can_enter(
    "base.add_penaltyaccounts", LeaveRequest, lookup="instance_id"
)
def cut_available_leave(request, instance_id):
    """
    This method is used to create the penalties
    """
    previous_data = request.GET.urlencode()
    instance = LeaveRequest.objects.filter(id=instance_id).first()
    if not instance:
        return HttpResponse()
    form = PenaltyAccountForm(employee=instance.employee_id)
    available = AvailableLeave.objects.filter(employee_id=instance.employee_id)
    if request.method == "POST":
        form = PenaltyAccountForm(request.POST, employee=instance.employee_id)
        if form.is_valid():
            penalty_instance = form.instance
            penalty = PenaltyAccounts()
            penalty.leave_request_id = instance
            penalty.deduct_from_carry_forward = (
                penalty_instance.deduct_from_carry_forward
            )
            penalty.employee_id = instance.employee_id
            penalty.leave_type_id = penalty_instance.leave_type_id
            penalty.minus_leaves = penalty_instance.minus_leaves
            penalty.penalty_amount = penalty_instance.penalty_amount
            penalty.save()
            form = PenaltyAccountForm(employee=instance.employee_id)
            messages.success(request, _("Penalty/Fine added"))
    return render(
        request,
        "leave/leave_request/penalty/form.html",
        {
            "available": available,
            "form": form,
            "instance": instance,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
@own_write_rule("comment on a request the caller may open")
def create_leaverequest_comment(request, leave_id):
    """
    This method renders form and template to create Leave request comments
    """
    leave = LeaveRequest.objects.filter(id=leave_id).first()
    if not leave:
        return HorillaRedirect(request, message=_("Leave request not found."))
    # Same visibility rule as reading: commenting on a request you cannot see
    # both writes to another employee's record and confirms the id exists.
    if not can_view_leave_request(request, leave):
        messages.warning(request, _("You don't have permission"))
        return render(request, "decorator_404.html")

    emp = request.user.employee_get
    form = LeaverequestcommentForm(
        initial={"employee_id": emp.id, "request_id": leave_id}
    )
    target = request.GET.get("target")
    url = "request-filter" if target == "leaveRequest" else "user-request-filter"
    previous_data = request.GET.urlencode()
    if request.method == "POST":
        form = LeaverequestcommentForm(request.POST)
        if form.is_valid():
            form.instance.employee_id = emp
            form.instance.request_id = leave
            form.save()
            comments = LeaverequestComment.objects.filter(request_id=leave_id).order_by(
                "-created_at"
            )
            no_comments = False
            if not comments.exists():
                no_comments = True
            form = LeaverequestcommentForm(
                initial={"employee_id": emp.id, "request_id": leave_id}
            )
            messages.success(request, _("Comment added successfully!"))
            work_info = EmployeeWorkInformation.objects.filter(
                employee_id=leave.employee_id
            )
            if work_info.exists():
                if (
                    leave.employee_id.employee_work_info.reporting_manager_id
                    is not None
                ):
                    if request.user.employee_get.id == leave.employee_id.id:
                        rec = (
                            leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id
                        )
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's leave request has received a comment."
                            ),
                            verb_params={"employee": str(leave.employee_id)},
                            redirect=reverse("request-view") + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                    elif (
                        request.user.employee_get.id
                        == leave.employee_id.employee_work_info.reporting_manager_id.id
                    ):
                        rec = leave.employee_id.employee_user_id
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "Your leave request has received a comment."
                            ),
                            redirect=reverse("user-request-view") + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                    else:
                        rec = [
                            leave.employee_id.employee_user_id,
                            leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        ]
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's leave request has received a comment."
                            ),
                            verb_params={"employee": str(leave.employee_id)},
                            redirect=reverse("request-view") + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                else:
                    rec = leave.employee_id.employee_user_id
                    notify.send(
                        request.user.employee_get,
                        recipient=rec,
                        verb=gettext_noop("Your leave request has received a comment."),
                        redirect=reverse("user-request-view") + f"?id={leave.id}",
                        icon="chatbox-ellipses",
                    )
            return render(
                request,
                "leave/leave_request/leave_comment.html",
                {
                    "comments": comments,
                    "no_comments": no_comments,
                    "request_id": leave_id,
                    "leave_request": leave,
                },
            )
    return render(
        request,
        "leave/leave_request/leave_comment.html",
        {
            "form": form,
            "request_id": leave_id,
            "pd": previous_data,
            "target": target,
            "url": url,
            "leave_request": leave,
        },
    )


@login_required
@hx_request_required
def view_leaverequest_comment(request, leave_id):
    """
    This method is used to show Leave request comments
    """
    leave_request = LeaveRequest.find(leave_id)
    if not leave_request:
        return HttpResponse()
    if not _may_act_on_leave_request(
        request, leave_request, "leave.view_leaverequestcomment", owner_allowed=True
    ):
        messages.warning(request, _("You don't have permission"))
        return render(request, "decorator_404.html")

    comments = LeaverequestComment.objects.filter(request_id=leave_id).order_by(
        "-created_at"
    )
    no_comments = False
    if not comments.exists():
        no_comments = True

    if request.FILES:
        files = request.FILES.getlist("files")
        comment = _comment_on(
            LeaverequestComment, request.GET.get("comment_id"), leave_id
        )
        if comment is None:
            return render(request, "decorator_404.html")
        attachments = []
        for file in files:
            file_instance = LeaverequestFile()
            file_instance.file = file
            file_instance.save()
            attachments.append(file_instance)
        comment.files.add(*attachments)

    return render(
        request,
        "leave/leave_request/leave_comment.html",
        {
            "comments": comments,
            "no_comments": no_comments,
            "leave_request": leave_request,
        },
    )


@login_required
@hx_request_required
@own_write_rule("comment on a request the caller may open")
def create_allocationrequest_comment(request, leave_id):
    """
    This method renders form and template to create Allocation request comments
    """
    previous_data = request.GET.urlencode()
    leave = LeaveAllocationRequest.objects.filter(id=leave_id).first()
    if not leave:
        return HorillaRedirect(
            request, message=_("Leave allocation request not found.")
        )

    emp = request.user.employee_get
    form = LeaveallocationrequestcommentForm(
        initial={"employee_id": emp.id, "request_id": leave_id}
    )
    # Same rule as viewing these comments: the owner, their manager, an
    # approver named for the request, or a holder of the permission.
    if not _may_act_on_leave_request(
        request,
        leave,
        "leave.add_leaveallocationrequestcomment",
        owner_allowed=True,
    ):
        messages.warning(request, _("You don't have permission"))
        return render(request, "decorator_404.html")

    if request.method == "POST":
        form = LeaveallocationrequestcommentForm(request.POST)
        if form.is_valid():
            form.instance.employee_id = emp
            form.instance.request_id = leave
            form.save()
            comments = LeaveallocationrequestComment.objects.filter(
                request_id=leave_id
            ).order_by("-created_at")
            no_comments = False
            if not comments.exists():
                no_comments = True
            form = LeaveallocationrequestcommentForm(
                initial={"employee_id": emp.id, "request_id": leave_id}
            )
            messages.success(request, _("Comment added successfully!"))
            work_info = EmployeeWorkInformation.objects.filter(
                employee_id=leave.employee_id
            )
            if work_info.exists():
                if (
                    leave.employee_id.employee_work_info.reporting_manager_id
                    is not None
                ):
                    if request.user.employee_get.id == leave.employee_id.id:
                        rec = (
                            leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id
                        )
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's leave allocation request has received a comment."
                            ),
                            verb_params={"employee": str(leave.employee_id)},
                            redirect=reverse("leave-allocation-request-view")
                            + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                    elif (
                        request.user.employee_get.id
                        == leave.employee_id.employee_work_info.reporting_manager_id.id
                    ):
                        rec = leave.employee_id.employee_user_id
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "Your leave allocation request has received a comment."
                            ),
                            redirect=reverse("leave-allocation-request-view")
                            + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                    else:
                        rec = [
                            leave.employee_id.employee_user_id,
                            leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                        ]
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "%(employee)s's leave allocation request has received a comment."
                            ),
                            verb_params={"employee": str(leave.employee_id)},
                            redirect=reverse("leave-allocation-request-view")
                            + f"?id={leave.id}",
                            icon="chatbox-ellipses",
                        )
                else:
                    rec = leave.employee_id.employee_user_id
                    notify.send(
                        request.user.employee_get,
                        recipient=rec,
                        verb=gettext_noop(
                            "Your leave allocation request has received a comment."
                        ),
                        redirect=reverse("leave-allocation-request-view")
                        + f"?id={leave.id}",
                        icon="chatbox-ellipses",
                    )
            return render(
                request,
                "leave/leave_allocation_request/leave_allocation_comment.html",
                {
                    "comments": comments,
                    "no_comments": no_comments,
                    "request_id": leave_id,
                },
            )
    return render(
        request,
        "leave/leave_allocation_request/leave_allocation_comment.html",
        {"form": form, "request_id": leave_id, "pd": previous_data},
    )


@login_required
@hx_request_required
def view_allocationrequest_comment(request, leave_id):
    """
    This method is used to show Allocation request comments
    """
    leave_alloc_request = LeaveAllocationRequest.find(leave_id)
    if not leave_alloc_request:
        return HttpResponse()
    if not _may_act_on_leave_request(
        request,
        leave_alloc_request,
        "leave.view_leaveallocationrequestcomment",
        owner_allowed=True,
    ):
        messages.warning(request, _("You don't have permission"))
        return render(request, "decorator_404.html")
    comments = LeaveallocationrequestComment.objects.filter(
        request_id=leave_id
    ).order_by("-created_at")
    no_comments = False
    if not comments.exists():
        no_comments = True

    if request.FILES:
        files = request.FILES.getlist("files")
        comment = _comment_on(
            LeaveallocationrequestComment, request.GET.get("comment_id"), leave_id
        )
        if comment is None:
            return render(request, "decorator_404.html")
        attachments = []
        for file in files:
            file_instance = LeaverequestFile()
            file_instance.file = file
            file_instance.save()
            attachments.append(file_instance)
        comment.files.add(*attachments)

    return render(
        request,
        "leave/leave_allocation_request/leave_allocation_comment.html",
        {
            "comments": comments,
            "no_comments": no_comments,
            "request_id": leave_id,
            "leave_alloc_request": leave_alloc_request,
        },
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
def delete_allocationrequest_comment(request, comment_id):
    """
    This method is used to delete Allocation request comments
    """
    script = ""
    comment = LeaveallocationrequestComment.find(comment_id)
    if not comment:
        return HttpResponse(script)
    request_id = comment.request_id.id
    if request.user.employee_get == comment.employee_id or _may_act_on_leave_request(
        request, comment.request_id, "leave.delete_leaveallocationrequestcomment"
    ):
        comment.delete()
        messages.success(request, _("Comment deleted successfully!"))
    else:
        script = f"""
                    <span hx-get="/leave/allocation-request-view-comment/{request_id}/" hx-target="#commentContainer" hx-trigger="load"></span>
                """
        messages.warning(request, _("You don't have permission"))
    return HttpResponse(script)


@login_required
@require_http_methods(["POST"])
def delete_allocation_comment_file(request):
    """
    Used to delete attachment
    """
    script = ""
    ids = request.GET.getlist("ids")
    leave_id = request.GET.get("leave_id")
    comment_id = request.GET.get("comment_id")
    comment = LeaveallocationrequestComment.find(comment_id)
    if not comment:
        return HorillaRedirect(
            request, message=_("No comment found matching the query.")
        )
    if request.user.employee_get == comment.employee_id or _may_act_on_leave_request(
        request, comment.request_id, "leave.delete_leaverequestfile"
    ):
        # Only this comment's own files: ids come from the query string, and
        # filtering LeaverequestFile by them alone deleted any attachment.
        comment.files.filter(id__in=ids).delete()
        messages.success(request, _("File deleted successfully"))
    else:
        messages.warning(request, _("You don't have permission"))
        # Same unescaped-interpolation issue as delete_leave_comment_file.
        script = format_html(
            "<span hx-get='/leave/allocation-request-view-comment/{}/' "
            "hx-target='#commentContainer' hx-trigger='load'></span>",
            leave_id,
        )
    return HttpResponse(script)


@login_required
@hx_request_required
def view_clashes(request, leave_request_id):
    """
    This method is used to filter or view the leave clashes
    """
    record = get_object_or_404(LeaveRequest, id=leave_request_id)
    if not _may_act_on_leave_request(request, record, "leave.view_leaverequest"):
        return handle_no_permission(request)

    if record.status == "rejected" or record.status == "cancelled":
        overlapping_requests = LeaveRequest.objects.none()
        clashed_due_to_department = LeaveRequest.objects.none()
        clashed_due_to_job_position = LeaveRequest.objects.none()
    else:
        record_department = record.employee_id.get_department()
        record_job_position = record.employee_id.get_job_position()
        record_company = record.employee_id.get_company()

        overlapping_requests = (
            LeaveRequest.objects.filter(
                (
                    Q(employee_id__employee_work_info__department_id=record_department)
                    | Q(
                        employee_id__employee_work_info__job_position_id=record_job_position
                    )
                )
                & Q(employee_id__employee_work_info__company_id=record_company),
                start_date__lte=record.end_date,
                end_date__gte=record.start_date,
            )
            .exclude(id=leave_request_id)
            .exclude(Q(status="cancelled") | Q(status="rejected"))
        )

        clashed_due_to_department = overlapping_requests.filter(
            employee_id__employee_work_info__department_id=record_department
        )

        clashed_due_to_job_position = overlapping_requests.filter(
            employee_id__employee_work_info__job_position_id=record_job_position
        )

    leave_request_filter = LeaveRequestFilter(request.GET, overlapping_requests).qs
    leave_request_filter = paginator_qry(leave_request_filter, request.GET.get("page"))

    requests_ids = json.dumps(
        [instance.id for instance in leave_request_filter.object_list]
    )

    return render(
        request,
        "leave/leave_request/leave_clashes.html",
        {
            "leave_request": record,
            "records": overlapping_requests,
            "current_date": date.today(),
            "requests_ids": requests_ids,
            "clashed_due_to_department": clashed_due_to_department,
            "clashed_due_to_job_position": clashed_due_to_job_position,
        },
    )


def _get_or_create_compensatory_leave_type(selected_company):
    """
    Return the single Compensatory Leave Type row, creating one only if
    none exists at all under the current company scope.

    LeaveType.objects.get_or_create(is_compensatory_leave=True,
    company_id_id=selected_company, ...) used to be called directly here --
    but that extra company_id_id lookup ignores an already-existing
    *shared* (company_id=None) compensatory leave type, which
    HorillaCompanyManager's own scoping would otherwise find under any
    company. The result: visiting this settings page under a specific
    company minted a brand new per-company duplicate every time, even
    though a perfectly usable shared one already existed -- exactly the
    "2 Compensatory Leave Type rows" bug. Checking for any existing row
    first (letting the manager's normal scoping run) reuses it instead.
    """
    existing = LeaveType.objects.filter(is_compensatory_leave=True).first()
    if existing:
        return existing, False
    if selected_company != "all":
        return LeaveType.objects.get_or_create(
            is_compensatory_leave=True,
            company_id_id=selected_company,
            defaults={"name": "Compensatory Leave Type", "payment": "paid"},
        )
    return LeaveType.objects.get_or_create(
        is_compensatory_leave=True,
        company_id=None,
        defaults={"name": "Compensatory Leave Type", "payment": "paid"},
    )


@login_required
@permission_required("leave.view_leavegeneralsetting")
def compensatory_leave_settings_view(request):
    selected_company = request.session.get("selected_company")
    if selected_company != "all":
        enabled_compensatory = (
            LeaveGeneralSetting.objects.filter(company_id_id=selected_company).exists()
            and LeaveGeneralSetting.objects.filter(company_id_id=selected_company)
            .first()
            .compensatory_leave
        )
    else:
        enabled_compensatory = (
            LeaveGeneralSetting.objects.exists()
            and LeaveGeneralSetting.objects.first().compensatory_leave
        )
    leave_type, create = _get_or_create_compensatory_leave_type(selected_company)
    request.session["ordered_ids_leavetype"] = []
    context = {"enabled_compensatory": enabled_compensatory, "leave_type": leave_type}
    return render(request, "compensatory_settings.html", context)


@login_required
@permission_required("leave.add_leavegeneralsetting")
@company_setting
def enable_compensatory_leave(request):
    """
    This method is used to enable/disable the compensatory leave feature.

    It is now only a toggle handler for the merged "Leave Rules" page, so any
    direct GET access is redirected to that unified settings page.
    """
    if request.method != "POST":
        return redirect("leave-rules-view")
    selected_company = request.session.get("selected_company")
    if selected_company != "all":
        compensatory_leave = LeaveGeneralSetting.objects.filter(
            company_id_id=selected_company
        ).first()
        if not compensatory_leave:
            compensatory_leave = LeaveGeneralSetting(company_id_id=selected_company)
    else:
        compensatory_leave = LeaveGeneralSetting.objects.first()
        compensatory_leave = (
            compensatory_leave if compensatory_leave else LeaveGeneralSetting()
        )
    enable = request.POST.get("compensatory_leave") == "on"
    compensatory_leave.compensatory_leave = enable
    compensatory_leave.save()
    if compensatory_leave.compensatory_leave:
        messages.success(request, _("Compensatory leave is enabled successfully!"))
    else:
        messages.success(request, _("Compensatory leave is disabled successfully!"))
    return HttpResponse("")


@login_required
@permission_required("leave.view_leavegeneralsetting")
def leave_rules_settings_view(request):
    """
    Merged settings page that groups the Compensatory Leave configuration and
    the Past Date Leave Request restriction under a single "Leave Rules" header.
    """
    selected_company = request.session.get("selected_company")
    if selected_company != "all":
        enabled_compensatory = (
            LeaveGeneralSetting.objects.filter(company_id_id=selected_company).exists()
            and LeaveGeneralSetting.objects.filter(company_id_id=selected_company)
            .first()
            .compensatory_leave
        )
        enabled_restriction = EmployeePastLeaveRestrict.objects.filter(
            company_id_id=selected_company
        ).first()
        if not enabled_restriction:
            enabled_restriction = EmployeePastLeaveRestrict.objects.create(
                enabled=True, company_id_id=selected_company
            )
    else:
        enabled_compensatory = (
            LeaveGeneralSetting.objects.exists()
            and LeaveGeneralSetting.objects.first().compensatory_leave
        )
        enabled_restriction = EmployeePastLeaveRestrict.objects.filter(
            company_id__isnull=True
        ).first()
        if not enabled_restriction:
            enabled_restriction = EmployeePastLeaveRestrict.objects.create(
                enabled=True, company_id=None
            )
    leave_type, _create = _get_or_create_compensatory_leave_type(selected_company)
    request.session["ordered_ids_leavetype"] = []
    context = {
        "enabled_compensatory": enabled_compensatory,
        "leave_type": leave_type,
        "enabled_restriction": enabled_restriction,
    }
    return render(request, "leave/settings/leave_rules.html", context)


@login_required
@permission_required("leave.view_restrictleave")
def restrict_leaves_settings_view(request):
    """
    Restricted Leave Periods settings page. Migrated from the main Leave navigation into
    Settings > Leave; reuses the existing nav/list HTMX endpoints.
    """
    return render(
        request,
        "leave/settings/restrict_leaves.html",
        {"pd": request.GET.urlencode()},
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
def delete_leaverequest_comment(request, comment_id):
    """
    This method is used to delete Leave request comments
    """
    script = ""
    comment = LeaverequestComment.find(comment_id)
    if not comment:
        return HttpResponse(script)
    if request.user.employee_get == comment.employee_id or _may_act_on_leave_request(
        request, comment.request_id, "leave.delete_leaverequestcomment"
    ):
        comment.delete()
        messages.success(request, _("Comment deleted successfully!"))
    else:
        messages.warning(request, _("You don't have permission"))
        script = f"""
            <span hx-get="/leave/leave-request-view-comment/{comment.request_id.id}/?&amp;target=leaveRequest" hx-target="#commentContainer" hx-trigger="load"></span>
        """
    return HttpResponse(script)


@login_required
@require_http_methods(["POST"])
def delete_leave_comment_file(request):
    """
    Used to delete attachment
    """
    script = ""
    ids = request.GET.getlist("ids")
    leave_id = request.GET.get("leave_id")
    if not leave_id:
        return HorillaRedirect(request, message=_("No leave found matching the query."))
    comment_id = request.GET.get("comment_id")
    comment = LeaverequestComment.find(comment_id)
    if not comment:
        return HorillaRedirect(
            request, message=_("No comment found matching the query.")
        )
    if request.user.employee_get == comment.employee_id or _may_act_on_leave_request(
        request, comment.request_id, "leave.delete_leaverequestfile"
    ):
        # Only this comment's own files: ids come from the query string, and
        # filtering LeaverequestFile by them alone deleted any attachment.
        comment.files.filter(id__in=ids).delete()
        messages.success(request, _("File deleted successfully"))
    else:
        messages.warning(request, _("You don't have permission"))
        # leave_id comes straight from the query string and is interpolated
        # into hand-built HTML, where Django's template autoescaping does not
        # apply. format_html escapes the value; this branch is reachable by
        # any authenticated user, since the view is @login_required only.
        script = format_html(
            '<span hx-get="/leave/leave-request-view-comment/{}/'
            '?&amp;target=leaveRequest" hx-target="#commentContainer" '
            'hx-trigger="load"></span>',
            leave_id,
        )
    return HttpResponse(script)


if apps.is_installed("attendance"):
    from leave.models import CompensatoryLeaveRequest, CompensatoryLeaverequestComment

    @login_required
    def get_leave_attendance_dates(request):
        """
        function used to return attendance dates that taken on leave days .

        Parameters:
        request (HttpRequest): The HTTP request object.

        Returns:
        GET : return attendance dates
        """
        if request.GET.get("employee_id"):
            # The people the compensatory leave form offers this caller.
            if not any(
                employees_in_scope(
                    request,
                    [request.GET.get("employee_id")],
                    perm,
                    include_self=True,
                )
                for perm in (
                    "leave.add_compensatoryleaverequest",
                    "leave.change_compensatoryleaverequest",
                )
            ):
                return handle_no_permission(request)
            employee = Employee.objects.filter(
                id=request.GET.get("employee_id")
            ).first()
            if employee is None:
                return HorillaRedirect(
                    request, message=_("No attendance found matching the query.")
                )
            holiday_attendance = get_leave_day_attendance(employee)
            # Get a list of tuples containing (id, attendance_date)
            attendance_dates = list(
                holiday_attendance.values_list("id", "attendance_date")
            )
            form = CompensatoryLeaveForm()
            form.fields["attendance_id"].choices = attendance_dates
            attendance_id = render_to_string(
                "leave/compensatory_leave/attendance_id.html",
                {
                    "form": form,
                },
            )
            return HttpResponse(f"{attendance_id}")
        return HorillaRedirect(
            request, message=_("No attendance found matching the query.")
        )

    @login_required
    @require_http_methods(["POST"])
    def delete_comment_compensatory_file(request):
        """
        Used to delete attachment
        """
        ids = request.GET.getlist("ids")
        leave_id = request.GET.get("leave_id")
        if not leave_id:
            return HorillaRedirect(
                request, message=_("No leave comment found matching the query.")
            )
        comments = CompensatoryLeaverequestComment.objects.all()
        everything = comments
        if not holds_everywhere(
            request.user, "leave.delete_compensatoryleaverequestcomment"
        ):
            comments = comments.filter(employee_id__employee_user_id=request.user)
            comments = rows_or_own(
                request.user,
                everything,
                comments,
                "leave.delete_compensatoryleaverequestcomment",
            )
        # Only files attached to comments this user may delete: it deleted any
        # LeaverequestFile by id before, for any logged-in user.
        LeaverequestFile.objects.filter(
            id__in=ids, compensatoryleaverequestcomment__in=comments
        ).delete()
        # These are CompensatoryLeaverequestComment rows, so the compensatory
        # template is the only one that can render them: the other branch fed
        # them to leave/leave_request/leave_comment.html, which reads
        # `leave_request` out of a context that never had it and 500s on
        # {% url %}. The single caller always sends ?compensatory=True.
        comments = comments.filter(request_id=leave_id).order_by("-created_at")
        return render(
            request,
            "leave/compensatory_leave/compensatory_leave_comment.html",
            {
                "comments": comments,
                "request_id": leave_id,
            },
        )

    @login_required
    @require_http_methods(["POST"])
    @hx_request_required
    def delete_leaverequest_compensatory_comment(request, comment_id):
        """
        This method is used to delete Leave request comments
        """
        if request.GET.get("compensatory"):
            comment = CompensatoryLeaverequestComment.objects.filter(id=comment_id)
            comment = rows_or_own(
                request.user,
                comment,
                comment.filter(employee_id__employee_user_id=request.user),
                "leave.delete_compensatoryleaverequestcomment",
            )
            redirect_url = "view-compensatory-leave-comment"
        else:
            comment = LeaverequestComment.objects.filter(id=comment_id)
            comment = rows_or_own(
                request.user,
                comment,
                comment.filter(employee_id__employee_user_id=request.user),
                "leave.delete_leaverequestcomment",
            )
            redirect_url = "leave-request-view-comment"
        if not comment.exists():
            return HttpResponse()
        leave_id = comment.first().request_id.id
        comment.delete()
        messages.success(request, _("Comment deleted successfully!"))
        return redirect(redirect_url, leave_id)

    @login_required
    @is_compensatory_leave_enabled()
    def view_compensatory_leave(request):
        """
        function used to view compensatory leave requests.

        Parameters:
        request (HttpRequest): The HTTP request object.

        Returns:
        GET : return compensetory leave request view template
        """
        employee = request.user.employee_get
        queryset = CompensatoryLeaveRequest.objects.all().order_by("-id")
        queryset = CompensatoryLeaveRequestFilter(request.GET, queryset).qs
        queryset = filtersubordinates(
            request, queryset, "leave.view_compensatoryleaverequest"
        )
        page_number = request.GET.get("page")
        comp_leave_requests = paginator_qry(queryset, page_number)
        requests_ids = json.dumps(
            list(comp_leave_requests.object_list.values_list("id", flat=True))
        )
        my_comp_leave_requests = CompensatoryLeaveRequest.objects.filter(
            employee_id=employee.id
        ).order_by("-id")
        my_comp_leave_requests = CompensatoryLeaveRequestFilter(
            request.GET, my_comp_leave_requests
        ).qs
        my_page_number = request.GET.get("m_page")
        my_comp_leave_requests = paginator_qry(my_comp_leave_requests, my_page_number)
        my_requests_ids = json.dumps(
            list(my_comp_leave_requests.object_list.values_list("id", flat=True))
        )
        comp_leave_requests_filter = CompensatoryLeaveRequestFilter()
        previous_data = request.GET.urlencode()
        data_dict = parse_qs(previous_data)
        data_dict = get_key_instances(CompensatoryLeaveRequest, data_dict)
        context = {
            "my_comp_leave_requests": my_comp_leave_requests,
            "comp_leave_requests": comp_leave_requests,
            "pd": previous_data,
            "form": comp_leave_requests_filter.form,
            "filter_dict": data_dict,
            "gp_fields": LeaveAllocationRequestReGroup.fields,
            "requests_ids": requests_ids,
            "my_requests_ids": my_requests_ids,
        }
        return render(
            request, "leave/compensatory_leave/compensatory_leave_view.html", context
        )

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    def filter_compensatory_leave(request):
        """
        function used to view compensatory leave requests.
        """
        field = request.GET.get("field")
        employee = request.user.employee_get
        page_number = request.GET.get("page")
        my_page_number = request.GET.get("m_page")
        previous_data = request.GET.urlencode()
        template = "leave/compensatory_leave/compensatory_leave_req_list.html"

        # Filter compensatory leave requests
        comp_leave_requests_filtered = CompensatoryLeaveRequestFilter(
            request.GET
        ).qs.order_by("-id")
        my_comp_leave_requests_filtered = CompensatoryLeaveRequest.objects.filter(
            employee_id=employee.id
        ).order_by("-id")
        my_comp_leave_requests_filtered = CompensatoryLeaveRequestFilter(
            request.GET, my_comp_leave_requests_filtered
        ).qs
        comp_leave_requests_filtered = filtersubordinates(
            request, comp_leave_requests_filtered, "leave.view_compensatoryleaverequest"
        )

        # Sort compensatory leave requests if requested
        if request.GET.get("sortby"):
            comp_leave_requests_filtered = sortby(
                request, comp_leave_requests_filtered, "sortby"
            )
            my_comp_leave_requests_filtered = sortby(
                request, my_comp_leave_requests_filtered, "sortby"
            )

        # Group compensatory leave requests if field parameter is provided
        if field:
            comp_leave_requests = group_by_queryset(
                comp_leave_requests_filtered, field, page_number, "page"
            )
            my_comp_leave_requests = group_by_queryset(
                my_comp_leave_requests_filtered, field, my_page_number, "m_page"
            )

            # Convert IDs to JSON format for details view
            list_values = [entry["list"] for entry in comp_leave_requests]
            id_list = [
                instance.id for value in list_values for instance in value.object_list
            ]
            requests_ids = json.dumps(list(id_list))

            list_values = [entry["list"] for entry in my_comp_leave_requests]
            id_list = [
                instance.id for value in list_values for instance in value.object_list
            ]
            my_requests_ids = json.dumps(list(id_list))
            template = (
                "leave/leave_allocation_request/leave_allocation_request_group_by.html"
            )
        else:
            comp_leave_requests = paginator_qry(
                comp_leave_requests_filtered, page_number
            )
            my_comp_leave_requests = paginator_qry(
                my_comp_leave_requests_filtered, my_page_number
            )
            requests_ids = json.dumps(
                list(comp_leave_requests.object_list.values_list("id", flat=True))
            )
            my_requests_ids = json.dumps(
                list(my_comp_leave_requests.object_list.values_list("id", flat=True))
            )

        # Parse previous data and construct context for filter tag
        data_dict = parse_qs(previous_data)
        data_dict = get_key_instances(CompensatoryLeaveRequest, data_dict)
        data_dict.pop("m_page", None)

        context = {
            "comp_leave_requests": comp_leave_requests,
            "my_comp_leave_requests": my_comp_leave_requests,
            "pd": previous_data,
            "filter_dict": data_dict,
            "field": field,
            "requests_ids": requests_ids,
            "my_requests_ids": my_requests_ids,
        }
        return render(request, template, context=context)

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    def create_compensatory_leave(request, comp_id=None):
        """
        function used to create or update compensatory leave request.

        Parameters:
        request (HttpRequest): The HTTP request object.

        Returns:
        GET : return leave allocation request form template
        POST : return leave allocation request view
        """
        employee = request.user.employee_get
        template = "leave/compensatory_leave/comp_leave_form.html"
        instance = None
        if comp_id != None:
            instance = CompensatoryLeaveRequest.objects.filter(id=comp_id).first()
            if instance is None or not can_act_on_employee(
                request.user,
                instance.employee_id,
                "leave.change_compensatoryleaverequest",
                allow_self=True,
            ):
                return handle_no_permission(request)
        form = CompensatoryLeaveForm(instance=instance)
        if request.method == "POST":
            form = CompensatoryLeaveForm(request.POST, instance=instance)
            if form.is_valid():
                comp_req = form.save()
                comp_req.requested_days = attendance_days(
                    comp_req.employee_id, comp_req.attendance_id.all()
                )
                comp_req.save()
                if comp_id != None:
                    messages.success(request, _("Compensatory Leave updated."))
                else:
                    messages.success(request, _("Compensatory Leave created."))
                return HorillaRedirect(request)

        context = {
            "employee": employee,
            "form": form,
        }
        return render(request, template, context)

    @login_required
    @require_http_methods(["POST"])
    @is_compensatory_leave_enabled()
    @hx_request_required
    @scoped_manager_can_enter(
        "leave.delete_compensatoryleaverequest",
        CompensatoryLeaveRequest,
        lookup="comp_id",
        allow_self=True,
    )
    def delete_compensatory_leave(request, comp_id):
        """
        function used to delete compensatory leave request,
        and reload the list view of compensatory leave requests.
        """
        try:
            comp_leave_req = CompensatoryLeaveRequest.objects.get(id=comp_id)
            if comp_leave_req.status == "approved":
                messages.info(
                    request,
                    _("An approved compensatory leave request cannot be deleted."),
                )
            else:
                comp_leave_req.delete()
                messages.success(request, _("Compensatory leave request deleted."))

        except:
            messages.error(request, _("Sorry, something went wrong!"))
        if request.GET.get("list") == "True":
            return redirect(filter_compensatory_leave)
        else:
            return HorillaRedirect(request)

    @login_required
    @require_http_methods(["POST"])
    @is_compensatory_leave_enabled()
    @hx_request_required
    @scoped_manager_can_enter(
        "leave.change_compensatoryleaverequest",
        CompensatoryLeaveRequest,
        lookup="comp_id",
    )
    def approve_compensatory_leave(request, comp_id):
        """
        function used to approve compensatory leave request,
        and reload the list view of compensatory leave requests.
        """
        try:
            comp_leave_req = CompensatoryLeaveRequest.objects.get(id=comp_id)
            if comp_leave_req.status == "requested":
                comp_leave_req.status = "approved"
                comp_leave_req.assign_compensatory_leave_type()
                comp_leave_req.save()
                messages.success(request, _("Compensatory leave request approved."))
                with contextlib.suppress(Exception):
                    notify.send(
                        request.user.employee_get,
                        recipient=comp_leave_req.employee_id.employee_user_id,
                        verb=gettext_noop(
                            "Your compensatory leave request has been approved"
                        ),
                        redirect=reverse("view-compensatory-leave")
                        + f"?id={comp_leave_req.id}",
                    )
            else:
                messages.info(
                    request,
                    _(
                        "The compensatory leave request is not in the 'requested' status."
                    ),
                )
        except:
            messages.error(request, _("Sorry, something went wrong!"))
        if request.GET.get("individual"):
            return HorillaRedirect(request)
        return redirect("compensatory-tab-view")

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    @scoped_manager_can_enter(
        "leave.delete_compensatoryleaverequest",
        CompensatoryLeaveRequest,
        lookup="comp_id",
    )
    def reject_compensatory_leave(request, comp_id):
        """
        function used to Reject compensatoey leave request.

        Parameters:
        request (HttpRequest): The HTTP request object.
        comp_id : compensatory leave request id

        Returns:
        GET : It returns to the default compensatory leave request view template.

        """
        comp_leave_req = CompensatoryLeaveRequest.objects.filter(id=comp_id).first()
        if not comp_leave_req:
            return HttpResponse()
        if comp_leave_req.status == "requested" or comp_leave_req.status == "approved":
            form = CompensatoryLeaveRequestRejectForm()
            if request.method == "POST":
                form = CompensatoryLeaveRequestRejectForm(request.POST)
                if form.is_valid():
                    comp_leave_req.reject_reason = form.cleaned_data["reason"]
                    comp_leave_req.status = "rejected"
                    comp_leave_req.exclude_compensatory_leave()
                    comp_leave_req.save()
                    messages.success(request, _("Compensatory Leave request rejected."))
                    with contextlib.suppress(Exception):
                        notify.send(
                            request.user.employee_get,
                            recipient=comp_leave_req.employee_id.employee_user_id,
                            verb=gettext_noop(
                                "Your compensatory leave request has been rejected"
                            ),
                            redirect=reverse("view-compensatory-leave")
                            + f"?id={comp_leave_req.id}",
                        )
                    return HorillaRedirect(request)
            return render(
                request,
                "leave/compensatory_leave/compensatory_leave_reject_form..html",
                {"form": form, "comp_id": comp_id},
            )
        else:
            messages.error(request, _("The leave allocation request can't be rejected"))
            return HorillaRedirect(request)

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    def compensatory_leave_individual_view(request, comp_leave_id):
        """
        function used to present the compensatory leave request detailed view.

        Parameters:
        request (HttpRequest): The HTTP request object.
        comp_leave_id : compensatory leave request id

        Returns:
        return compensatory leave request single view
        """
        requests_ids_json = request.GET.get("instances_ids")
        previous_id = next_id = None
        if requests_ids_json:
            requests_ids = json.loads(requests_ids_json)
            previous_id, next_id = closest_numbers(requests_ids, comp_leave_id)
        comp_leave_req = CompensatoryLeaveRequest.objects.filter(
            id=comp_leave_id
        ).first()
        if not comp_leave_req:
            return HttpResponse()
        if not can_act_on_employee(
            request.user,
            comp_leave_req.employee_id,
            "leave.view_compensatoryleaverequest",
            allow_self=True,
        ):
            return handle_no_permission(request)
        context = {
            "comp_leave_req": comp_leave_req,
            "my_request": eval_validate(request.GET.get("my_request")),
            "instances_ids": requests_ids_json,
            "previous": previous_id,
            "next": next_id,
        }
        return render(
            request,
            "leave/compensatory_leave/individual_view_compensatory.html",
            context=context,
        )

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    def view_compensatory_leave_comment(request, comp_leave_id):
        """
        This method is used to show Leave request comments
        """
        comp_leave = CompensatoryLeaveRequest.objects.filter(id=comp_leave_id).first()
        if not comp_leave:
            return HttpResponse()
        if not _may_act_on_leave_request(
            request,
            comp_leave,
            "leave.view_compensatoryleaverequestcomment",
            owner_allowed=True,
        ):
            messages.warning(request, _("You don't have permission"))
            return render(request, "decorator_404.html")

        comments = CompensatoryLeaverequestComment.objects.filter(
            request_id=comp_leave_id
        ).order_by("-created_at")
        no_comments = False
        if not comments.exists():
            no_comments = True

        if request.FILES:
            files = request.FILES.getlist("files")
            comment = _comment_on(
                CompensatoryLeaverequestComment,
                request.GET.get("comment_id"),
                comp_leave_id,
            )
            if comment is None:
                return render(request, "decorator_404.html")
            attachments = []
            for file in files:
                file_instance = LeaverequestFile()
                file_instance.file = file
                file_instance.save()
                attachments.append(file_instance)
            comment.files.add(*attachments)

        return render(
            request,
            "leave/compensatory_leave/compensatory_leave_comment.html",
            {
                "comments": comments,
                "no_comments": no_comments,
                "request_id": comp_leave_id,
            },
        )

    @login_required
    @is_compensatory_leave_enabled()
    @hx_request_required
    @own_write_rule("the employee, the managers of the request, or the permission")
    def create_compensatory_leave_comment(request, comp_leave_id):
        """
        This method renders form and template to create Compensatory leave comments
        """
        comp_leave = CompensatoryLeaveRequest.objects.filter(id=comp_leave_id).first()
        if not comp_leave:
            return HorillaRedirect(
                request, message=_("Compensatory leave request not found.")
            )
        if not _may_act_on_leave_request(
            request,
            comp_leave,
            "leave.add_compensatoryleaverequestcomment",
            owner_allowed=True,
        ):
            messages.warning(request, _("You don't have permission"))
            return render(request, "decorator_404.html")

        emp = request.user.employee_get
        form = CompensatoryLeaveRequestcommentForm(
            initial={"employee_id": emp.id, "request_id": comp_leave}
        )
        target = request.GET.get("target")
        url = "request-filter" if target == "leaveRequest" else "user-request-filter"
        previous_data = request.GET.urlencode()
        if request.method == "POST":
            form = CompensatoryLeaveRequestcommentForm(request.POST)
            if form.is_valid():
                form.instance.employee_id = emp
                form.instance.request_id = comp_leave
                form.save()
                comments = CompensatoryLeaverequestComment.objects.filter(
                    request_id=comp_leave
                ).order_by("-created_at")
                no_comments = False
                if not comments.exists():
                    no_comments = True
                form = CompensatoryLeaveRequestcommentForm(
                    initial={"employee_id": emp.id, "request_id": comp_leave}
                )
                messages.success(request, _("Comment added successfully!"))
                work_info = EmployeeWorkInformation.objects.filter(
                    employee_id=comp_leave.employee_id
                )
                if work_info.exists():
                    if (
                        comp_leave.employee_id.employee_work_info.reporting_manager_id
                        is not None
                    ):
                        if request.user.employee_get.id == comp_leave.employee_id.id:
                            rec = (
                                comp_leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id
                            )
                            notify.send(
                                request.user.employee_get,
                                recipient=rec,
                                verb=gettext_noop(
                                    "%(employee)s's Compensatory leave request has received a comment."
                                ),
                                verb_params={"employee": str(comp_leave.employee_id)},
                                redirect=reverse("view-compensatory-leave")
                                + f"?id={comp_leave.id}",
                                icon="chatbox-ellipses",
                            )
                        elif (
                            request.user.employee_get.id
                            == comp_leave.employee_id.employee_work_info.reporting_manager_id.id
                        ):
                            rec = comp_leave.employee_id.employee_user_id
                            notify.send(
                                request.user.employee_get,
                                recipient=rec,
                                verb=gettext_noop(
                                    "Your compensatory leave request has received a comment."
                                ),
                                redirect=reverse("view-compensatory-leave")
                                + f"?id={comp_leave.id}",
                                icon="chatbox-ellipses",
                            )
                        else:
                            rec = [
                                comp_leave.employee_id.employee_user_id,
                                comp_leave.employee_id.employee_work_info.reporting_manager_id.employee_user_id,
                            ]
                            notify.send(
                                request.user.employee_get,
                                recipient=rec,
                                verb=gettext_noop(
                                    "%(employee)s's compensatory leave request has received a comment."
                                ),
                                verb_params={"employee": str(comp_leave.employee_id)},
                                redirect=reverse("view-compensatory-leave")
                                + f"?id={comp_leave.id}",
                                icon="chatbox-ellipses",
                            )
                    else:
                        rec = comp_leave.employee_id.employee_user_id
                        notify.send(
                            request.user.employee_get,
                            recipient=rec,
                            verb=gettext_noop(
                                "Your compensatory leave request has received a comment."
                            ),
                            redirect=reverse("view-compensatory-leave")
                            + f"?id={comp_leave.id}",
                            icon="chatbox-ellipses",
                        )
                return render(
                    request,
                    "leave/compensatory_leave/compensatory_leave_comment.html",
                    {
                        "comments": comments,
                        "no_comments": no_comments,
                        "request_id": comp_leave_id,
                    },
                )
        return render(
            request,
            "leave/compensatory_leave/compensatory_leave_comment.html",
            {
                "form": form,
                "request_id": comp_leave_id,
                "pd": previous_data,
                "target": target,
                "url": url,
            },
        )


if apps.is_installed("recruitment"):

    @login_required
    def check_interview_conflicts(request):
        """
        How many interviews the employee holds on the days of a leave request.
        """
        start_date = request.GET.get("start_date")
        end_date = request.GET.get("end_date")
        employee_id = request.GET.get("employee_id")
        if not may_see_leave_balance(request, employee_id):
            return handle_no_permission(request)

        try:
            start_date_obj = datetime.strptime(start_date, "%Y-%m-%d")
            end_date_obj = datetime.strptime(end_date, "%Y-%m-%d")
            InterviewSchedule = get_horilla_model_class(
                app_label="recruitment", model="interviewschedule"
            )

            interviews = InterviewSchedule.objects.filter(
                employee_id=employee_id,
                interview_date__range=(start_date_obj.date(), end_date_obj.date()),
            )

            return JsonResponse({"interviews": interviews.count()})
        except Exception as e:
            logger.error(e)
            return HorillaRedirect(
                request, message=_("No interview found matching the query.")
            )


@login_required
@permission_required("leave.view_leavegeneralsetting")
def employee_past_leave_restriction(request):
    # Seeing the setting is not switching it.
    if request.method == "POST" and not request.user.has_perm(
        "leave.change_leavegeneralsetting"
    ):
        return handle_no_permission(request)
    selected_company = request.session.get("selected_company")
    if selected_company != "all":
        enabled_restriction = EmployeePastLeaveRestrict.objects.filter(
            company_id_id=selected_company
        ).first()
        if not enabled_restriction:
            enabled_restriction = EmployeePastLeaveRestrict.objects.create(
                enabled=True, company_id_id=selected_company
            )
    else:
        enabled_restriction = EmployeePastLeaveRestrict.objects.filter(
            company_id__isnull=True
        ).first()
        if not enabled_restriction:
            enabled_restriction = EmployeePastLeaveRestrict.objects.create(
                enabled=True, company_id=None
            )
    if request.method == "POST":
        enabled_restriction.enabled = "enabled" in request.POST
        enabled_restriction.save()

        if enabled_restriction.enabled:
            messages.success(
                request, _("Past Date Leave Request Restriction has been enabled")
            )
        else:
            messages.success(
                request, _("Past Date Leave Request Restriction has been disabled")
            )
        return HorillaRedirect(request)

    # This endpoint is now only a toggle handler for the merged "Leave Rules"
    # page; direct GET access should land on that unified settings page.
    return redirect("leave-rules-view")


@login_required
def employee_profile_leave_tab(request):
    """
    This method is used to view own profile of employee.
    """
    user = request.user
    employee = request.user.employee_get
    if apps.is_installed("leave"):
        instances = LeaveRequest.objects.filter(employee_id=employee)
        user_leaves = employee.available_leave.all().exclude(
            leave_type_id__is_compensatory_leave=True
        )
        if (
            LeaveGeneralSetting.objects.first()
            and LeaveGeneralSetting.objects.first().compensatory_leave
        ):
            user_leaves = employee.available_leave.all()
    else:
        user_leaves = None
        instances = None

    leave_request_ids = (
        json.dumps([instance.id for instance in instances])
        if instances
        else json.dumps([])
    )
    today = datetime.today()
    now = timezone.now()
    return render(
        request,
        "employee/profile/profile_view.html",
        {
            "employee": employee,
            "user_leaves": user_leaves,
            "leave_request_ids": leave_request_ids,
            "current_date": today,
            "now": now,
        },
    )


@login_required
def employee_view_individual_leave_tab(request, pk, **kwargs):
    """
    This method is used to view profile of an employee.
    """
    employee = Employee.objects.filter(id=pk).first()
    if not employee:
        return HorillaRedirect(
            request, message=_("No leave request found matching the query.")
        )
    if not can_view_employee_leave(request, employee):
        return handle_no_permission(request)
    instances = (
        LeaveRequest.objects.filter(employee_id=employee)
        if apps.is_installed("leave")
        else None
    )
    leave_request_ids = (
        json.dumps([instance.id for instance in instances])
        if instances
        else json.dumps([])
    )
    employee_leaves = employee.available_leave.all()
    filtered_employee_ids = request.session.get("filtered_employees", [])
    filtered_employees = Employee.objects.filter(id__in=filtered_employee_ids)

    request_ids_str = json.dumps(
        [
            instance.id
            for instance in paginator_qry(
                filtered_employees, request.GET.get("page")
            ).object_list
        ]
    )

    # Convert the string to an actual list of integers
    requests_ids = (
        ast.literal_eval(request_ids_str)
        if isinstance(request_ids_str, str)
        else request_ids_str
    )

    employee_id = employee.id
    previous_id = None
    next_id = None

    for index, req_id in enumerate(requests_ids):
        if req_id == employee_id:

            if index == len(requests_ids) - 1:
                next_id = None
            else:
                next_id = requests_ids[index + 1]
            if index == 0:
                previous_id = None
            else:
                previous_id = requests_ids[index - 1]
            break

    context = {
        "employee": employee,
        "previous": previous_id,
        "next": next_id,
        "requests_ids": requests_ids,
        "current_date": date.today(),
        "leave_request_ids": leave_request_ids,
    }
    # if the requesting user opens own data
    if request.user.employee_get == employee:
        context["user_leaves"] = employee_leaves
    else:
        context["employee_leaves"] = employee_leaves

    return render(request, "tabs/leave-tab.html", context=context)


@login_required
def leave_request_and_approve(request):
    previous_data = request.GET.urlencode()
    page_number = request.GET.get("page")
    leave_requests = LeaveRequest.objects.filter(
        status="requested",
        employee_id__is_active=True,
        start_date__gte=date.today(),
    )
    leave_requests = filtersubordinates(
        request, leave_requests, "leave.change_leaverequest"
    )

    # Filter the initial query set for multi_approve_requests
    multi_approve_requests = LeaveRequestConditionApproval.objects.filter(
        is_approved=False, is_rejected=False
    )
    if multi_approve_requests:
        multi_ids = [request.leave_request_id.id for request in multi_approve_requests]

        # Create a new list excluding leave requests with IDs in multi_ids
        leave_requests = [
            leave for leave in leave_requests if leave.id not in multi_ids
        ]

    leave_requests = paginator_qry(leave_requests, page_number)
    leave_requests_ids = json.dumps([instance.id for instance in leave_requests])
    return render(
        request,
        "leave/dashboard/leave_request_approve.html",
        {
            "leave_requests": leave_requests,
            "requests_ids": leave_requests_ids,
            "pd": previous_data,
            # "current_date":date.today(),
        },
    )


@login_required
def leave_allocation_approve(request):
    previous_data = request.GET.urlencode()
    page_number = request.GET.get("page")
    allocation_reqests = LeaveAllocationRequest.objects.filter(
        status="requested", employee_id__is_active=True
    )
    allocation_reqests = filtersubordinates(
        request, allocation_reqests, "leave.view_leaveallocationrequest"
    )
    allocation_reqests = paginator_qry(allocation_reqests, page_number)
    allocation_reqests_ids = json.dumps(
        [instance.id for instance in allocation_reqests]
    )
    return render(
        request,
        "leave/dashboard/leave_allocation_approve.html",
        {
            "allocation_reqests": allocation_reqests,
            "reqests_ids": allocation_reqests_ids,
            "pd": previous_data,
            # "current_date":date.today(),
        },
    )


# ---------------------------------------------------------------------------
# Leave Type Condition CRUD views
# ---------------------------------------------------------------------------


@login_required
@hx_request_required
@permission_required("leave.change_leavetype")
def leave_type_condition_create(request, leave_type_id):
    """
    HTMX view to add a condition to a LeaveType.
    Returns an updated conditions panel partial.
    """
    leave_type = get_object_or_404(LeaveType, id=leave_type_id)
    form = LeaveTypeConditionForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        condition = form.save()
        leave_type.conditions.add(condition)
        messages.success(request, _("Condition added successfully."))
        form = LeaveTypeConditionForm()
    return render(
        request,
        "leave/leave_type/conditions_panel.html",
        {
            "leave_type": leave_type,
            "condition_form": form,
        },
    )


@login_required
@require_http_methods(["POST"])
@hx_request_required
@permission_required("leave.change_leavetype")
def leave_type_condition_delete(request, leave_type_id, condition_id):
    """
    HTMX view to remove a condition from a LeaveType and delete it.
    """
    leave_type = get_object_or_404(LeaveType, id=leave_type_id)
    condition = get_object_or_404(LeaveTypeCondition, id=condition_id)
    leave_type.conditions.remove(condition)
    condition.delete()
    messages.success(request, _("Condition removed successfully."))
    return render(
        request,
        "leave/leave_type/conditions_panel.html",
        {
            "leave_type": leave_type,
            "condition_form": LeaveTypeConditionForm(),
        },
    )


def _ledger_context(instance):
    """What the leave ledger sidebar shows for one balance."""
    next_reset = instance.forecast_next_reset()
    return {
        "instance": instance,
        # Added here, not with the template's ``add`` filter, which cuts both numbers to whole days first.
        "current_balance": (instance.available_days or 0)
        + (instance.carryforward_days or 0),
        "ledger": instance.build_ledger(),
        "forecast": next_reset,
        "days_to_reset": (
            (next_reset["date"] - timezone.localdate()).days if next_reset else None
        ),
        "provided_ahead": instance.provided_ahead_days(),
        "expiry_forecast": instance.forecast_carryforward_expiry(),
        "reset_due": instance.is_reset_due(),
    }


@login_required
@hx_request_required
@permission_required("leave.view_availableleave")
def leave_balance_ledger(request, pk):
    """
    Renders the leave balance ledger sidebar for one AvailableLeave: a
    chronological running-balance table combining every reset/carryforward
    change (from its own history) with every approved leave request taken
    against it.
    """
    instance = get_object_or_404(AvailableLeave, pk=pk)
    return render(
        request,
        "cbv/assigned_leave/leave_ledger_sidebar.html",
        _ledger_context(instance),
    )


@login_required
@hx_request_required
@permission_required("leave.change_availableleave")
@require_http_methods(["POST"])
def leave_balance_reset(request, pk):
    """
    Runs the missed reset for one available leave and re-renders its ledger sidebar.
    """
    instance = AvailableLeave.find(pk)
    if not instance:
        messages.error(request, _("Leave balance not found."))
        return HttpResponse("")
    applied = instance.is_reset_due() and reset_available_leave(
        instance,
        timezone.localdate(),
        reset_reason=gettext_noop("Leave reset manually"),
        expiry_reason=gettext_noop("Carryforward expired manually"),
    )
    if applied:
        messages.success(request, _("Missed leave reset applied."))
    else:
        messages.info(request, _("No reset is due for this leave balance."))
    return render(
        request,
        "cbv/assigned_leave/leave_ledger_sidebar.html",
        {**_ledger_context(instance), "after_reset": True},
    )


@login_required
@hx_request_required
@permission_required("leave.change_leavetype")
@require_http_methods(["POST"])
def leave_type_run_missed_resets(request, pk):
    """
    Runs every missed reset for one leave type and reports the outcome as JSON.
    """
    leave_type = LeaveType.find(pk)
    if not leave_type:
        return JsonResponse({"error": __("Leave type not found.")}, status=404)
    if not leave_type.reset:
        return JsonResponse(
            {"error": __("This leave type does not reset.")}, status=400
        )
    total_count = leave_type.employee_available_leave.count()
    result = run_missed_resets(
        leave_type,
        reset_reason=gettext_noop("Leave reset manually"),
        expiry_reason=gettext_noop("Carryforward expired manually"),
    )
    reset_count = len(result["reset"])
    failed_count = len(result["failed"])
    return JsonResponse(
        {
            "reset": reset_count,
            "failed": failed_count,
            "not_due": max(total_count - reset_count - failed_count, 0),
            "reset_rows": [
                {
                    "name": str(row["available_leave"].employee_id),
                    "before": row["before"],
                    "after": row["after"],
                }
                for row in result["reset"][:100]
            ],
            "failed_rows": [
                {
                    "name": str(row["available_leave"].employee_id),
                    "error": row["error"],
                }
                for row in result["failed"][:100]
            ],
        }
    )
