"""
views.py

This module contains the view functions for handling HTTP requests and rendering
responses in your application.

Each view function corresponds to a specific URL route and performs the necessary
actions to handle the request, process data, and generate a response.

This module is part of the recruitment project and is intended to
provide the main entry points for interacting with the application's functionality.
"""

import ast
import calendar
import contextlib
import json
import operator
import os
import threading
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import F, ProtectedError, Q
from django.db.models.query import QuerySet
from django.forms import DateInput, HiddenInput, Select
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, format_html
from django.utils.translation import gettext as __
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods, require_POST

from accessibility.decorators import enter_if_accessible
from accessibility.methods import (
    can_edit_own_profile,
    update_employee_accessibility_cache,
)
from accessibility.middlewares import ACCESSIBILITY_CACHE_USER_KEYS
from accessibility.models import DefaultAccessibility
from base.backends import ConfiguredEmailBackend
from base.forms import ModelForm
from base.import_template_data import import_template_frame, write_import_xlsx
from base.methods import (
    choosesubordinates,
    employees_in_scope,
    filtersubordinates,
    filtersubordinatesemployeemodel,
    get_key_instances,
    get_pagination,
    get_session_company,
    has_export_access,
    managed_employees,
    parse_id_list,
    sortby,
)
from base.models import (
    Company,
    Department,
    EmailLog,
    JobPosition,
    JobRole,
    RotatingShiftAssign,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkTypeRequest,
)
from base.views import generate_error_report
from employee.bulk_update import (
    bulk_update_employees,
    offered_fields,
    report_bulk_exceptions,
)
from employee.cbv.accessibility import directory_employees, without_former_colleagues
from employee.cbv.document_request import htmx_refresh_document_request_container
from employee.filters import DocumentRequestFilter, EmployeeFilter, EmployeeReGroup
from employee.forms import (
    BonusPointAddForm,
    BonusPointRedeemForm,
    BulkUpdateFieldForm,
    EmployeeBankDetailsForm,
    EmployeeBankDetailsUpdateForm,
    EmployeeExportExcelForm,
    EmployeeForm,
    EmployeeGeneralSettingPrefixForm,
    EmployeeNoteForm,
    EmployeeTagForm,
    EmployeeWorkInformationForm,
    EmployeeWorkInformationUpdateForm,
    LoginAddressForm,
    excel_columns,
)
from employee.methods.methods import (
    bulk_create_department_import,
    bulk_create_employee_import,
    bulk_create_employee_types,
    bulk_create_job_position_import,
    bulk_create_job_role_import,
    bulk_create_shifts,
    bulk_create_user_import,
    bulk_create_work_info_import,
    bulk_create_work_types,
    error_data_template,
    get_ordered_badge_ids,
    process_employee_records,
    send_employee_invitation,
    set_initial_password,
    valid_import_file_headers,
)
from employee.models import (
    BonusPoint,
    Employee,
    EmployeeBankDetails,
    EmployeeGeneralSetting,
    EmployeeNote,
    EmployeeTag,
    EmployeeWorkInformation,
    NoteFiles,
)
from employee.threading import InvitationMailSendThread
from horilla.base_address import mail_base_address
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.decorators import (
    company_setting,
    hx_request_required,
    logger,
    login_required,
    manager_can_enter,
    owner_can_enter,
    permission_required,
    scoped_manager_can_enter,
    shared_setting,
)
from horilla.export_safety import safe_cell
from horilla.filters import HorillaPaginator
from horilla.group_by import group_by_queryset
from horilla.http.response import HorillaRedirect, with_bulk_result
from horilla.import_permissions import (
    must_select_company,
    refused_columns_message,
    select_company_message,
)
from horilla.login_address import change_login_address, may_change_login_address
from horilla.methods import dynamic_attr, get_horilla_model_class, handle_no_permission
from horilla.posted_ids import parse_posted_id_list
from horilla.privilege import can_modify_employee_account
from horilla.week import week_start
from horilla.write_rules import own_write_rule
from horilla_audit.models import AccountBlockUnblock, HistoryTrackingFields
from horilla_auth.methods import generate_random_password
from horilla_auth.models import HorillaUser
from horilla_documents.access import visible_document_requests, visible_documents
from horilla_documents.forms import (
    DocumentForm,
    DocumentRejectForm,
    DocumentRequestForm,
    DocumentUpdateForm,
)
from horilla_documents.models import Document, DocumentRequest
from notifications.signals import notify


def return_none(a, b):
    return None


operator_mapping = {
    "equal": operator.eq,
    "notequal": operator.ne,
    "lt": operator.lt,
    "gt": operator.gt,
    "le": operator.le,
    "ge": operator.ge,
    "icontains": operator.contains,
    "range": return_none,
}
filter_mapping = {
    "work_type_id": {
        "filter": lambda employee, allowance: {
            "employee_id": employee,
            "work_type_id__id": allowance.work_type_id.id,
            "attendance_validated": True,
        }
    },
    "shift_id": {
        "filter": lambda employee, allowance,: {
            "employee_id": employee,
            "shift_id__id": allowance.shift_id.id,
            "attendance_validated": True,
        }
    },
    "overtime": {
        "filter": lambda employee, allowance: {
            "employee_id": employee,
            "attendance_overtime_approve": True,
            "attendance_validated": True,
        }
    },
    "attendance": {
        "filter": lambda employee, allowance: {
            "employee_id": employee,
            "attendance_validated": True,
        }
    },
}

BLOCKED_EXTENSIONS = {
    ".html",
    ".htm",
    ".js",
    ".svg",
    ".xml",
    ".php",
    ".py",
    ".sh",
    ".exe",
}


def _check_reporting_manager(request, *args, **kwargs):
    if kwargs.get("obj_id"):
        obj_id = kwargs["obj_id"]
        emp = Employee.objects.get(id=obj_id)
        re_manager = None
        if emp.employee_work_info.reporting_manager_id != None:
            re_manager = emp.employee_work_info.reporting_manager_id
        employee = request.user.employee_get
        if re_manager != None:
            return re_manager == employee
        else:
            return False
    return request.user.employee_get.reporting_manager.exists()


@login_required
def employee_profile(request):
    """
    This method is used to view own profile of employee.
    """
    employee = request.user.employee_get
    selected_company = request.session.get("selected_company")
    if selected_company != "all":
        company_id = getattr(
            getattr(getattr(employee, "employee_work_info", None), "company_id", None),
            "id",
            None,
        )

        if str(company_id) != str(selected_company):
            messages.error(
                request, _("Employee is not working in the selected company.")
            )
            return redirect("employee-view")

    today = datetime.today()
    now = timezone.now()
    return render(
        request,
        "employee/profile/profile_view.html",
        {
            "employee": employee,
            "current_date": today,
            "now": now,
        },
    )


@login_required
@enter_if_accessible(
    feature="profile_edit",
    perm="employee.change_employee",
)
def self_info_update(request):
    """
    This method is used to update own profile of an employee.
    """
    user = request.user
    employee = Employee.objects.filter(employee_user_id=user).first()
    badge_id = employee.badge_id
    bank_form = EmployeeBankDetailsForm(
        instance=EmployeeBankDetails.objects.filter(employee_id=employee).first()
    )
    form = EmployeeForm(instance=Employee.objects.filter(employee_user_id=user).first())
    if request.POST:
        if request.POST.get("employee_first_name") is not None:
            instance = Employee.objects.filter(employee_user_id=request.user).first()
            form = EmployeeForm(request.POST, instance=instance)
            if form.is_valid():
                instance = form.save(commit=False)
                instance.employee_user_id = user
                if instance.badge_id is None:
                    instance.badge_id = badge_id
                instance.save()
                messages.success(request, _("Profile updated."))
        elif request.POST.get("any_other_code1") is not None:
            instance = EmployeeBankDetails.objects.filter(employee_id=employee).first()
            bank_form = EmployeeBankDetailsForm(request.POST, instance=instance)
            if bank_form.is_valid():
                instance = bank_form.save(commit=False)
                instance.employee_id = employee
                instance.save()
                messages.success(request, _("Bank details updated."))
    return render(
        request,
        "employee/profile/profile.html",
        {
            "form": form,
            "bank_form": bank_form,
        },
    )


@require_POST
@login_required
@permission_required("accessibility.change_defaultaccessibility")
def profile_edit_access(request, emp_id):
    feature = request.GET.get("feature", None)
    accessibility = DefaultAccessibility.objects.filter(feature=feature).first()
    if accessibility:
        employees = Employee.objects.filter(id=emp_id)

        if employee := employees.first():
            if employee in accessibility.employees.all():
                accessibility.employees.remove(employee)
            else:
                accessibility.employees.add(employee)

            user_cache_key = ACCESSIBILITY_CACHE_USER_KEYS.get(
                employees.first().employee_user_id.id, None
            )
            if user_cache_key:
                cache.delete(user_cache_key[-1])
                update_employee_accessibility_cache(user_cache_key[-1], employee)

    return HorillaRedirect(request)


@login_required
@owner_can_enter("employee.view_employee", Employee)
def employee_view_individual(request, obj_id, **kwargs):
    """
    This method is used to view profile of an employee.
    """
    try:
        employee = Employee.objects.get(id=obj_id)
    except ObjectDoesNotExist:
        try:
            employee = Employee.objects.entire().get(id=obj_id)
            company = getattr(
                getattr(employee, "employee_work_info", None), "company_id", None
            )
            company_id = getattr(company, "pk", None)
            if company_id != request.session["selected_company"]:
                messages.error(
                    request, _("Employee is not working in the selected company.")
                )
                return redirect("employee-view")
        except Exception as e:
            return render(request, "404.html", status=404)

    # request_ids_str = json.dumps(
    #     [
    #         instance.id
    #         for instance in paginator_qry(
    #             filtered_employees, request.GET.get("page")
    #         ).object_list
    #     ]
    # )

    # # Convert the string to an actual list of integers
    # requests_ids = (
    #     ast.literal_eval(request_ids_str)
    #     if isinstance(request_ids_str, str)
    #     else request_ids_str
    # )

    # employee_id = employee.id
    # previous_id = None
    # next_id = None

    # for index, req_id in enumerate(requests_ids):
    #     if req_id == employee_id:

    #         if index == len(requests_ids) - 1:
    #             next_id = None
    #         else:
    #             next_id = requests_ids[index + 1]
    #         if index == 0:
    #             previous_id = None
    #         else:
    #             previous_id = requests_ids[index - 1]
    #         break

    # context = {
    #     "employee": employee,
    #     "previous": previous_id,
    #     "next": next_id,
    #     "requests_ids": requests_ids,
    #     "current_date": date.today(),
    #     "leave_request_ids": json.dumps([]),
    #     "enabled_block_unblock": enabled_block_unblock,
    # }
    # # if the requesting user opens own data
    # if request.user.employee_get == employee:
    #     context["user_leaves"] = employee_leaves
    # else:
    #     context["employee_leaves"] = employee_leaves

    return render(
        request,
        "employee/view/individual.html",
        # context,
    )


@login_required
@hx_request_required
@owner_can_enter("employee.view_employee", Employee)
def about_tab(request, pk, **kwargs):
    """
    This method is used to view profile of an employee.
    """
    employee = Employee.objects.filter(id=pk).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    contracts = employee.contract_set.all() if apps.is_installed("payroll") else None
    employee_leaves = (
        employee.available_leave.all() if apps.is_installed("leave") else None
    )
    bank_details = EmployeeBankDetails.objects.filter(employee_id=employee).first()
    work_info = EmployeeWorkInformation.objects.filter(employee_id=employee).first()
    # add_df is the dynamic fields app's "Add Field" button, not a value to show.
    custom_fields = [
        field
        for field in EmployeeForm(instance=employee).custom_fields()
        if field.name != "add_df"
    ]
    return render(
        request,
        "tabs/personal_tab.html",
        {
            "employee": employee,
            "employee_leaves": employee_leaves,
            "contracts": contracts,
            "bank_details": bank_details,
            "work_info": work_info,
            "custom_fields": custom_fields,
        },
    )


@login_required
@hx_request_required
@owner_can_enter("employee.view_employee", Employee)
def allowances_deductions_tab(request, pk):
    """
    Retrieve and render the allowances and deductions applicable to an employee.

    This view function retrieves the active contract, basic pay, allowances, and
    deductions for a specified employee. It filters allowances and deductions
    based on various conditions, including specific employee assignments and
    condition-based rules. The results are then rendered in the allowance and
    deduction tab template.
    """
    employee = Employee.objects.filter(id=pk).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    if getattr(request.user, "employee_get", None) != employee and not (
        holds_permission_on(request.user, "payroll.view_allowance", employee)
        and holds_permission_on(request.user, "payroll.view_deduction", employee)
    ):
        return handle_no_permission(request)
    active_contracts = (
        employee.contract_set.filter(contract_status="active").first()
        if apps.is_installed("payroll")
        else None
    )
    basic_pay = active_contracts.wage if active_contracts else None
    employee_allowances = []
    employee_deductions = []
    if basic_pay:
        # Find the applicable allowances for the employee
        Allowance = get_horilla_model_class(app_label="payroll", model="allowance")
        specific_allowances = Allowance.objects.filter(specific_employees=employee)
        conditional_allowances = Allowance.objects.filter(
            is_condition_based=True
        ).exclude(exclude_employees=employee)
        active_employees = Allowance.objects.filter(
            include_active_employees=True
        ).exclude(exclude_employees=employee)
        allowances = specific_allowances | conditional_allowances | active_employees
        for allowance in allowances:
            if allowance.is_condition_based:
                condition_field = allowance.field
                condition_operator = allowance.condition
                condition_value = allowance.value.lower().replace(" ", "_")
                employee_value = dynamic_attr(employee, condition_field)
                # employee_value = 0
                operator_func = operator_mapping.get(condition_operator)
                if employee_value is not None:
                    condition_value = type(employee_value)(condition_value)
                    if operator_func(employee_value, condition_value):
                        employee_allowances.append(allowance)
            else:
                employee_allowances.append(allowance)
            for allowance in employee_allowances:
                operator_func = operator_mapping.get(allowance.if_condition)
                condition_value = basic_pay if allowance.if_choice == "basic_pay" else 0
                if not operator_func(condition_value, allowance.if_amount):
                    employee_allowances.remove(allowance)

        # Find the applicable deductions for the employee
        Deduction = get_horilla_model_class(app_label="payroll", model="deduction")
        specific_deductions = Deduction.objects.filter(
            specific_employees=employee, is_pretax=True, is_tax=False
        )
        conditional_deduction = Deduction.objects.filter(
            is_condition_based=True, is_pretax=True, is_tax=False
        ).exclude(exclude_employees=employee)
        active_employee_deduction = Deduction.objects.filter(
            include_active_employees=True, is_pretax=True, is_tax=False
        ).exclude(exclude_employees=employee)
        deductions = (
            specific_deductions | conditional_deduction | active_employee_deduction
        )
        employee_deductions = list(set(deductions))
        for deduction in deductions:
            if deduction.is_condition_based:
                condition_field = deduction.field
                condition_operator = deduction.condition
                condition_value = deduction.value.lower().replace(" ", "_")
                employee_value = dynamic_attr(employee, condition_field)
                operator_func = operator_mapping.get(condition_operator)

                if (
                    employee_value is not None
                    and not operator_func(
                        employee_value, type(employee_value)(condition_value)
                    )
                    or employee_value is None
                ):
                    employee_deductions.remove(deduction)
    allowance_ids = (
        json.dumps([instance.id for instance in employee_allowances])
        if employee_allowances
        else None
    )
    deduction_ids = (
        json.dumps([instance.id for instance in employee_deductions])
        if employee_deductions
        else None
    )
    context = {
        "active_contracts": active_contracts,
        "basic_pay": basic_pay,
        "allowances": employee_allowances if employee_allowances else None,
        "allowance_ids": allowance_ids,
        "deductions": employee_deductions if employee_deductions else None,
        "deduction_ids": deduction_ids,
        "employee": employee,
    }
    return render(request, "tabs/allowance_deduction-tab.html", context=context)


@login_required
@hx_request_required
@owner_can_enter("perms.employee.view_employee", Employee)
def shift_tab(request, pk):
    """
    This function is used to view shift tab of an employee in employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return shift-tab template
    """
    employee = Employee.objects.filter(id=pk).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    work_type_requests = WorkTypeRequest.objects.filter(employee_id=pk)
    work_type_requests_ids = json.dumps(
        [instance.id for instance in work_type_requests]
    )
    rshift_assign = RotatingShiftAssign.objects.filter(employee_id=pk)
    rshift_assign_ids = json.dumps([instance.id for instance in rshift_assign])
    rwork_type_assign = RotatingWorkTypeAssign.objects.filter(employee_id=pk)
    rwork_type_assign_ids = json.dumps([instance.id for instance in rwork_type_assign])
    shift_requests = ShiftRequest.objects.filter(employee_id=pk)
    shift_requests_ids = json.dumps([instance.id for instance in shift_requests])

    context = {
        "work_data": work_type_requests,
        "work_type_requests_ids": work_type_requests_ids,
        "rshift_assign": rshift_assign,
        "rshift_assign_ids": rshift_assign_ids,
        "rwork_type_assign": rwork_type_assign,
        "rwork_type_assign_ids": rwork_type_assign_ids,
        "shift_data": shift_requests,
        "shift_requests_ids": shift_requests_ids,
        "emp_id": pk,
        "employee": employee,
    }
    return render(request, "tabs/shift-tab.html", context=context)


@login_required
@manager_can_enter("horilla_documents.view_documentrequest")
def document_request_view(request):
    """
    This function is used to view documents requests of employees.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_request template
    """
    previous_data = request.GET.urlencode()
    filter_class = DocumentRequestFilter()
    document_requests = visible_document_requests(
        request, DocumentRequest.objects.all()
    )
    documents = visible_documents(
        request, Document.objects.filter(document_request_id__isnull=False)
    )
    documents = group_by_queryset(
        documents, "document_request_id", request.GET.get("page"), "page"
    )
    data_dict = parse_qs(previous_data)
    get_key_instances(Document, data_dict)
    context = {
        "document_requests": document_requests,
        "documents": documents,
        "f": filter_class,
        "pd": previous_data,
        "filter_dict": data_dict,
    }
    return render(request, "documents/document_requests.html", context=context)


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.view_documentrequest")
def document_filter_view(request):
    """
    This method is used to filter employee.
    """
    document_requests = visible_document_requests(
        request, DocumentRequest.objects.all()
    )
    previous_data = request.GET.urlencode()
    documents = visible_documents(request, DocumentRequestFilter(request.GET).qs)
    documents = documents.exclude(document_request_id__isnull=True).order_by(
        "-document_request_id"
    )
    documents = group_by_queryset(
        documents, "document_request_id", request.GET.get("page"), "page"
    )
    # documents = paginator_qry(documents,request.GET.get("page"))
    data_dict = parse_qs(previous_data)
    get_key_instances(Document, data_dict)

    return render(
        request,
        "documents/requests.html",
        {
            "documents": documents,
            "f": EmployeeFilter(request.GET),
            "pd": previous_data,
            "filter_dict": data_dict,
            "document_requests": document_requests,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.add_documentrequest")
def document_request_create(request):
    """
    This function is used to create document requests of an employee in employee requests view.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_request_create_form template
    """
    form = DocumentRequestForm()
    form = choosesubordinates(request, form, "horilla_documents.add_documentrequest")
    if request.method == "POST":
        form = DocumentRequestForm(request.POST)
        form = choosesubordinates(
            request, form, "horilla_documents.add_documentrequest"
        )
        if form.is_valid():
            form = form.save()
            messages.success(request, _("Document request created successfully"))
            employees = [user.employee_user_id for user in form.employee_id.all()]

            notify.send(
                request.user.employee_get,
                recipient=employees,
                verb=gettext_noop("%(employee_get)s requested a document."),
                verb_params={"employee_get": str(request.user.employee_get)},
                redirect=reverse("employee-profile"),
                icon="chatbox-ellipses",
            )
            return HorillaRedirect(request)

    context = {
        "form": form,
    }
    return render(
        request, "documents/document_request_create_form.html", context=context
    )


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.change_documentrequest")
def document_request_update(request, id):
    """
    This function is used to update document requests of an employee in employee requests view.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_request_create_form template
    """
    document_request = get_object_or_404(DocumentRequest, id=id)
    documents = Document.objects.filter(document_request_id=document_request.id)
    form = DocumentRequestForm(instance=document_request)
    if request.method == "POST":
        form = DocumentRequestForm(request.POST, instance=document_request)
        if form.is_valid():
            doc_obj = form.save()
            doc_obj.employee_id.set(
                Employee.objects.filter(id__in=form.data.getlist("employee_id"))
            )
            documents.exclude(employee_id__in=doc_obj.employee_id.all()).delete()
            return HorillaRedirect(request)

    context = {
        "form": form,
        "document_request": document_request,
    }
    return render(
        request, "documents/document_request_create_form.html", context=context
    )


@login_required
@hx_request_required
@owner_can_enter("horilla_documents.view_document", Employee)
def document_tab(request, pk):
    """
    This function is used to view documents tab of an employee in employee individual
    & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return document_tab template
    """

    form = DocumentUpdateForm(request.POST, request.FILES)
    documents = Document.objects.filter(employee_id=pk)

    context = {
        "documents": documents,
        "form": form,
        "emp_id": pk,
    }
    return render(request, "tabs/document_tab.html", context=context)


@login_required
@hx_request_required
@owner_can_enter("horilla_documents.add_document", Employee)
def document_create(request, emp_id=None):
    """
    This function is used to create documents from employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee

    Returns: return document_tab template
    """
    employee_id = Employee.objects.filter(id=emp_id).first() if emp_id else None
    if not employee_id:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    form = DocumentForm(initial={"employee_id": employee_id, "expiry_date": None})
    if request.method == "POST":
        form = DocumentForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, _("Document created successfully."))
            return HorillaRedirect(request)

    context = {
        "form": form,
        "emp_id": emp_id,
    }
    return render(request, "tabs/htmx/document_create_form.html", context=context)


@hx_request_required
def get_notify_field(request):
    if not request.user.is_authenticated:
        return redirect(f"{reverse('login')}?next={request.path}")
    expiry_date = request.GET.get("expiry_date")
    form = DocumentForm()
    if not expiry_date:
        form.fields["notify_before"].widget = HiddenInput()
        form.fields["notify_before"].label = ""
    notify_field_html = render_to_string(
        "cbv/document/notify_field.html",
        {
            "form": form,
            "field_name": "notify_before",
            "field": form.fields["notify_before"],
        },
    )
    return HttpResponse(notify_field_html)


@login_required
@require_POST
def update_document_title(request, id):
    """
    This function is used to create documents from employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.

    Returns: return document_tab template
    """
    document = Document.find(id)
    if document is None:
        messages.error(request, _("No Document found matching the query."))
        return HttpResponse("")
    if not can_access_document(
        request, document, "horilla_documents.change_document", restrict_owner=True
    ):
        messages.error(
            request, _("You do not have permission to update this document.")
        )
        return HttpResponse("")
    name = request.POST.get("title")
    if request.method == "POST":
        document.title = name
        document.save()
        messages.success(request, _("Document title updated successfully"))
    else:
        messages.error(request, _("Invalid request"))
    return HttpResponse("")


@require_POST
@login_required
@hx_request_required
def document_delete(request, id):
    """
    Handle the deletion of a document, with permissions and error handling.

    This view function attempts to delete a document specified by its ID.
    If the user does not have the "delete_document" permission, it restricts
    deletion to documents owned by the user. It provides appropriate success
    or error messages based on the outcome. If the document is protected and
    cannot be deleted, it handles the exception and informs the user.
    """
    try:
        document_qs = Document.objects.filter(id=id)

        everything = document_qs
        if not holds_everywhere(request.user, "horilla_documents.delete_document"):
            document_qs = document_qs.filter(
                employee_id__employee_user_id=request.user
            ).exclude(document_request_id__isnull=False)
            document_qs = rows_or_own(
                request.user,
                everything,
                document_qs,
                "horilla_documents.delete_document",
            )

        document = document_qs.first()
        if document and document.is_locked_for(
            request.user, "horilla_documents.delete_document"
        ):
            messages.error(request, _("You cannot delete a document."))
            document = None
            refreshed = htmx_refresh_document_request_container(request)
            if refreshed is not None:
                return refreshed
            return HorillaRedirect(request)

        if document:
            document_first = document
            document.delete()

            message = (
                _("Document request %(doc)s for %(employee)s deleted successfully")
                if document_first.document_request_id_id
                else _("Document %(doc)s for %(employee)s deleted successfully")
            )
            messages.success(
                request,
                message
                % {
                    "doc": document_first,
                    "employee": document_first.employee_id,
                },
            )
            referrer = request.META.get("HTTP_REFERER", "")
            path = urlparse(referrer).path or ""

            if path.startswith("/employee/employee-view/") or path.endswith(
                "/employee/employee-profile/"
            ):
                existing_documents = Document.objects.filter(
                    employee_id=document_first.employee_id
                )
                if not existing_documents:
                    url = reverse(
                        "employee-document-tab",
                        kwargs={"employee_id": document_first.employee_id.id},
                    )

                    html = format_html(
                        "<span hx-get='{}?employee_view=true' "
                        "hx-target='#document_target' "
                        "hx-trigger='load'></span>",
                        url,
                    )
                    return HttpResponse(html)

            refreshed = htmx_refresh_document_request_container(request)
            if refreshed is not None:
                return refreshed

            return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
        else:
            messages.error(request, _("Document not found"))
    except ProtectedError:
        messages.error(request, _("You cannot delete this document."))
    refreshed = htmx_refresh_document_request_container(request)
    if refreshed is not None:
        return refreshed
    return HorillaRedirect(request)


def can_access_document(request, document, perm, restrict_owner=False):
    """
    Check if the current user is authorized to access the given document.

    With ``restrict_owner`` (use it when the request edits or deletes), the
    employee no longer gets access through owning a document that someone
    else uploaded; they still need ``perm`` or to be the reporting manager.
    """
    employee = request.user.employee_get
    owner_ok = document.employee_id == employee
    if restrict_owner and document.is_locked_for(request.user, perm):
        owner_ok = False
    return (
        owner_ok
        or document.employee_id.get_reporting_manager() == employee
        or holds_permission_on(request.user, perm, document)
    )


@login_required
@hx_request_required
@own_write_rule("own document")
def file_upload(request, id):
    """
    This function is used to upload documents of an employee in employee individual & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns: return document_form template
    """

    document_item = Document.find(id)
    if document_item is None:
        return HorillaRedirect(
            request, message=_("No Document found matching the query.")
        )

    if not can_access_document(
        request,
        document_item,
        "horilla_documents.change_document",
        restrict_owner=True,
    ):
        return HorillaRedirect(
            request, message=_("You do not have permission to update this document.")
        )

    form = DocumentUpdateForm(instance=document_item)
    if request.method == "POST":
        form = DocumentUpdateForm(request.POST, request.FILES, instance=document_item)
        if form.is_valid():
            form.save()
            messages.success(request, _("Document uploaded successfully"))
            try:
                notify.send(
                    request.user.employee_get,
                    recipient=request.user.employee_get.get_reporting_manager().employee_user_id,
                    verb=gettext_noop("%(employee_get)s uploaded a document"),
                    verb_params={"employee_get": str(request.user.employee_get)},
                    redirect=reverse(
                        "employee-view-individual",
                        kwargs={"obj_id": request.user.employee_get.id},
                    ),
                    icon="chatbox-ellipses",
                )
            except:
                pass
            return HorillaRedirect(request)

    context = {"form": form, "document": document_item}
    return render(request, "tabs/htmx/document_form.html", context=context)


def get_content_type(file_extension):
    """
    This function retuns the content type of a file
    parameters:

    file_extension: The file extension of the file
    """

    content_types = {
        "pdf": "application/pdf",
        "txt": "text/plain",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "jpg": "image/jpeg",
        "png": "image/png",
        "jpeg": "image/jpeg",
    }

    # Default to application/octet-stream if the file extension is not recognized
    return content_types.get(file_extension, "application/octet-stream")


@login_required
@hx_request_required
def view_file(request, id):
    """
    This function used to view the uploaded document in the modal.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns: return view_file template
    """

    # Scoped to the owner unless the caller may view documents generally.
    # @login_required alone meant any authenticated employee could read any
    # colleague's uploads -- resumes, identity documents, certificates -- by
    # incrementing the id. This is the employee-side twin of the candidate
    # portal issue reported as GHSA-p745-9729-g8jw, and it mirrors the scoping
    # document_delete above already applies.
    document_qs = Document.objects.filter(id=id)
    everything = document_qs
    if not holds_everywhere(request.user, "horilla_documents.view_document"):
        document_qs = document_qs.filter(employee_id__employee_user_id=request.user)
        document_qs = rows_or_own(
            request.user, everything, document_qs, "horilla_documents.view_document"
        )
    document_obj = document_qs.first()
    if document_obj is None:
        return HorillaRedirect(
            request, message=_("No Document found matching the query.")
        )

    if not can_access_document(
        request, document_obj, "horilla_documents.view_document"
    ):
        return HorillaRedirect(
            request, message=_("You do not have permission to view this document.")
        )

    context = {
        "document": document_obj,
    }

    if document_obj and document_obj.document:
        # Use name instead of path, Safe for local + GCS + S3
        file_name = document_obj.document.name
        file_extension = os.path.splitext(file_name)[1][1:].lower()

        content_type = get_content_type(file_extension)

        try:
            with document_obj.document.open("rb") as f:
                file_content = f.read()
        except Exception as e:
            file_content = None

        context.update(
            {
                "file_content": file_content,
                "file_extension": file_extension,
                "content_type": content_type,
            }
        )

    return render(request, "tabs/htmx/view_file.html", context)


def decidable_documents(request, ids=None):
    """
    The documents the caller may approve or reject.

    Holders of the document permissions decide on every document. Anyone else
    (a reporting manager) decides only on documents of their own reports, never
    on their own.
    """
    documents = Document.objects.all()
    if ids is not None:
        documents = documents.filter(id__in=ids)
    user = request.user
    if holds_everywhere(
        user, "horilla_documents.change_document", "horilla_documents.add_document"
    ):
        return documents
    documents = filtersubordinates(
        request, documents, "horilla_documents.change_document"
    )
    employee = getattr(user, "employee_get", None)
    return rows_or_own(
        user,
        documents,
        documents.exclude(employee_id=employee) if employee else documents.none(),
        "horilla_documents.change_document",
        "horilla_documents.add_document",
    )


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.add_document")
def document_approve(request, id):
    """
    This function used to view the approve uploaded document.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns:
    """

    document_obj = get_object_or_404(decidable_documents(request), id=id)
    refresh_url = request.GET.get("refresh_url") or request.POST.get("refresh_url")
    if document_obj.document:
        document_obj.status = "approved"
        document_obj.save()
        messages.success(request, _("Document request approved"))
    else:
        messages.error(request, _("No document uploaded"))

    refreshed = htmx_refresh_document_request_container(request)
    if refreshed is not None:
        return refreshed

    if refresh_url:
        # refresh_url comes from the request and is interpolated into
        # hand-built HTML, so autoescaping does not apply. format_html
        # escapes it.
        span = format_html(
            '<span hx-trigger="load" hx-get="{}" hx-target="#requestDocument{}" '
            'hx-select="#requestDocument{}" hx-swap="outerHTML"></span>',
            refresh_url,
            id,
            id,
        )
        return HttpResponse(span)

    return HorillaRedirect(request)


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.add_document")
def document_reject(request, id):
    """
    This function used to view the reject uploaded document.
    Parameters:

    request (HttpRequest): The HTTP request object.
    id (int): The id of the document.

    Returns:
    """
    document_obj = get_object_or_404(decidable_documents(request), id=id)
    if not document_obj.document_request_id:
        messages.error(request, _("Only document requests can be rejected"))
        return HorillaRedirect(request)
    form = DocumentRejectForm()
    if document_obj.document:
        if request.method == "POST":
            form = DocumentRejectForm(request.POST, instance=document_obj)
            if form.is_valid():
                test = form.save()
                document_obj.status = "rejected"
                document_obj.save()
                messages.error(request, _("Document request rejected"))

                return HorillaRedirect(request)
    else:
        messages.error(request, _("No document uploaded"))
        return HorillaRedirect(request)

    return render(
        request,
        "tabs/htmx/reject_form.html",
        {"form": form, "document_obj": document_obj},
    )


@login_required
@manager_can_enter("horilla_documents.add_document")
def document_bulk_approve(request):
    """
    This function is used to bulk-approve uploaded documents.

    Parameters:
        request (HttpRequest): The HTTP request object.

    Returns:
        HttpResponse: A 204 No Content response with HX-Refresh header.
    """
    if request.method == "POST":
        ids = request.POST.getlist("ids")

        # Documents with uploaded files
        approved_docs = (
            decidable_documents(request, ids)
            .filter(document_request_id__isnull=False)
            .exclude(document="")
        )
        count_approved = approved_docs.update(status="approved")

        # Documents without uploaded files
        not_uploaded_count = len(ids) - approved_docs.count()

        if count_approved:
            messages.success(
                request, _(f"{count_approved} document request(s) approved")
            )

        if not_uploaded_count:
            messages.info(
                request, _(f"{not_uploaded_count} document(s) skipped (not uploaded)")
            )

    response = htmx_refresh_document_request_container(request)
    if response is None:
        response = HorillaRedirect(request)
    if request.method == "POST":
        response = with_bulk_result(response, count_approved, not_uploaded_count)
    return response


@login_required
@hx_request_required
@manager_can_enter("horilla_documents.add_document")
def document_bulk_reject(request):
    """
    Handle bulk rejection of documents.

    On GET request, display a form to enter the rejection reason for selected documents.
    On POST request, validate the rejection reason and update the status of documents
    (excluding those already rejected) to 'rejected' with the provided reason.
    """
    ids = (
        request.POST.getlist("ids")
        if request.method == "POST"
        else request.GET.getlist("ids")
    )
    # DocumentRejectForm is a ModelForm but this view never calls form.save()
    # (the actual update is the manual queryset .update() below) - it's only
    # used to validate reject_reason. Without an instance, Django validates a
    # brand new blank Document(), and Document.clean() unconditionally checks
    # len(self.title) < 3 regardless of the form's fields, raising a
    # ValueError ("has no field named 'title'") since title isn't one of
    # them. Binding to any one of the actual target documents gives clean()
    # a real, already-valid title instead.
    ids = list(decidable_documents(request, ids).values_list("id", flat=True))
    if not ids:
        return handle_no_permission(request)
    form = DocumentRejectForm(
        request.POST or None, instance=Document.objects.filter(id__in=ids).first()
    )

    if request.method == "POST" and form.is_valid():
        reject_reason = form.cleaned_data["reject_reason"]
        updated_count = (
            decidable_documents(request, ids)
            .filter(document_request_id__isnull=False)
            .exclude(status="rejected")
            .update(status="rejected", reject_reason=reject_reason)
        )
        messages.success(
            request, _("{} Document request rejected").format(updated_count)
        )
        response = htmx_refresh_document_request_container(request)
        if response is None:
            response = HorillaRedirect(request)
        return with_bulk_result(
            response, updated_count, max(len(ids) - updated_count, 0)
        )

    return render(
        request, "documents/document_reject_reason.html", {"ids": ids, "form": form}
    )


def may_edit_own_or_report(request, employee_id, perm):
    """
    May the caller change the personal or bank details of this employee?

    Yes with ``perm``, and for the caller's reports. The own details follow the
    profile edit switch, as on every other way to change them.
    """
    if holds_permission_on(
        request.user, perm, Employee.objects.filter(pk=employee_id).first()
    ):
        return True
    if str(employee_id) == str(request.user.employee_get.pk):
        return can_edit_own_profile(request.user)
    return employees_in_scope(request, [employee_id], perm)


@login_required
@require_http_methods(["POST"])
@own_write_rule("own bank details")
def employee_profile_bank_details(request):
    """
    This method is used to fill self bank details
    """
    employee = request.user.employee_get
    if not may_edit_own_or_report(
        request, employee.pk, "employee.change_employeebankdetails"
    ):
        return handle_no_permission(request)
    instance = EmployeeBankDetails.objects.filter(employee_id=employee).first()
    form = EmployeeBankDetailsUpdateForm(request.POST, instance=instance)
    if form.is_valid():
        bank_info = form.save(commit=False)
        bank_info.employee_id = employee
        bank_info.save()
        messages.success(request, _("Bank details updated"))
    return HorillaRedirect(request)


@login_required
@permission_required("employee.view_profile")
@own_write_rule("own profile")
def employee_profile_update(request):
    """
    This method is used update own profile of the requested employee
    """

    employee_user = request.user
    employee = Employee.objects.get(employee_user_id=employee_user)
    if employee_user.has_perm("employee.change_profile"):
        if request.method == "POST":
            form = EmployeeForm(request.POST, request.FILES, instance=employee)
            if form.is_valid():
                form.save()
                messages.success(request, _("Profile updated."))
    return redirect("/employee/employee-profile")


@login_required
@permission_required("auth.delete_group")
@require_http_methods(["POST"])
def employee_user_group_assign_delete(_, obj_id):
    """
    This method is used to delete user group assign
    """
    user = HorillaUser.objects.get(id=obj_id)
    user.groups.clear()
    return redirect("/employee/employee-user-group-assign-view")


def paginator_qry(qryset, page_number):
    """
    This method is used to paginate query set
    """
    paginator = HorillaPaginator(qryset, get_pagination())
    qryset = paginator.get_page(page_number)
    return qryset


@login_required
@enter_if_accessible(
    feature="employee_view",
    perm="employee.view_employee",
    method=_check_reporting_manager,
)
def employee_view(request):
    """
    This method is used to render template for view all employee
    """
    view_type = request.GET.get("view")
    previous_data = request.GET.urlencode()
    page_number = request.GET.get("page")
    error_message = request.session.pop("error_message", None)

    queryset = without_former_colleagues(request, Employee.objects.filter())
    filter_obj = EmployeeFilter(request.GET, queryset=queryset).qs
    if request.GET.get("is_active") != "False":
        filter_obj = filter_obj.filter(is_active=True)

    update_fields = BulkUpdateFieldForm(offered=offered_fields(request.user))
    data_dict = parse_qs(previous_data)
    get_key_instances(Employee, data_dict)
    emp = queryset

    # Store the employees in the session
    request.session["filtered_employees"] = [employee.id for employee in queryset]

    return render(
        request,
        "employee_personal_info/employee_view.html",
        {
            "data": paginator_qry(filter_obj, page_number),
            "pd": previous_data,
            "f": EmployeeFilter(),
            "update_fields_form": update_fields,
            "view_type": view_type,
            "filter_dict": data_dict,
            "emp": emp,
            "gp_fields": EmployeeReGroup.fields,
            "error_message": error_message,
            "can_export_employee": has_export_access(request, Employee),
        },
    )


@login_required
@require_http_methods(["POST"])
@permission_required("employee.change_employee")
def view_employee_bulk_update(request):
    if request.method == "POST":
        offered = offered_fields(request.user)
        update_fields = [
            field for field in request.POST.getlist("update_fields") if field in offered
        ]
        bulk_employee_ids = request.POST.get("bulk_employee_ids")
        bulk_employee_ids_str = (
            json.dumps(bulk_employee_ids) if bulk_employee_ids else ""
        )
        if bulk_employee_ids_str:

            class EmployeeBulkUpdateForm(ModelForm):
                class Meta:
                    model = Employee
                    fields = []
                    widgets = {}
                    labels = {}
                    for field in update_fields:
                        try:
                            field_obj = Employee._meta.get_field(field)
                            if field_obj.name in ("country", "state"):
                                if not "country" in update_fields:
                                    fields.append("country")
                                    widgets["country"] = Select(
                                        attrs={"required": True}
                                    )
                                fields.append(field)
                                widgets[field] = Select(attrs={"required": True})
                            else:
                                fields.append(field)

                            if isinstance(field_obj, models.DateField):
                                widgets[field] = DateInput(
                                    attrs={
                                        "type": "date",
                                        "required": True,
                                        "data-pp": False,
                                    }
                                )
                        except:
                            continue

                def __init__(self, *args, **kwargs):
                    super(EmployeeBulkUpdateForm, self).__init__(*args, **kwargs)
                    for field_name, field in self.fields.items():
                        field.required = True

            class WorkInfoBulkUpdateForm(ModelForm):
                class Meta:
                    model = EmployeeWorkInformation
                    fields = []
                    widgets = {}
                    labels = {}
                    for field in update_fields:
                        try:
                            parts = str(field).split("__")
                            if parts[-1]:
                                if parts[0] == "employee_work_info":
                                    field_obj = EmployeeWorkInformation._meta.get_field(
                                        parts[-1]
                                    )

                                    if (
                                        parts[1] == "department_id"
                                        or parts[1] == "job_position_id"
                                        or parts[1] == "job_role_id"
                                    ):
                                        if (
                                            not "employee_work_info__department_id"
                                            in update_fields
                                        ):
                                            fields.append("department_id")
                                            widgets["department_id"] = Select(
                                                attrs={"required": True}
                                            )
                                        if (
                                            not "employee_work_info__job_position_id"
                                            in update_fields
                                        ):
                                            fields.append("job_position_id")
                                            widgets["job_position_id"] = Select(
                                                attrs={"required": False}
                                            )
                                        if (
                                            not "employee_work_info__job_role_id"
                                            in update_fields
                                        ):
                                            fields.append("job_role_id")
                                            widgets["job_role_id"] = Select(
                                                attrs={"required": False}
                                            )
                                        fields.append(parts[1])
                                        widgets[field] = Select(
                                            attrs={"required": True}
                                        )

                                    fields.append(parts[-1])

                                    # Remove inner lists
                                    fields = [
                                        item
                                        for item in fields
                                        if not isinstance(item, list)
                                    ]

                                    if isinstance(field_obj, models.DateField):
                                        widgets[parts[-1]] = DateInput(
                                            attrs={"type": "date"}
                                        )
                                    if parts[-1] in ("email", "mobile"):
                                        labels[parts[-1]] = (
                                            _("Work Email")
                                            if field_obj.name == "email"
                                            else _("Work Phone")
                                        )
                        except:
                            continue

                def __init__(self, *args, **kwargs):
                    super(WorkInfoBulkUpdateForm, self).__init__(*args, **kwargs)
                    if "department_id" in self.fields:
                        self.fields["department_id"].widget.attrs.update(
                            {
                                "onchange": "depChange($(this))",
                            }
                        )
                    if "job_position_id" in self.fields:
                        self.fields["job_position_id"].widget.attrs.update(
                            {
                                "onchange": "jobChange($(this))",
                            }
                        )
                    for field_name, field in self.fields.items():

                        if field_name in ["job_role_id", "job_position_id"] and (
                            field_name == "job_role_id"
                            or field_name == "job_position_id"
                        ):
                            field.required = False
                        else:
                            field.required = True

            class BankInfoBulkUpdateForm(ModelForm):
                class Meta:
                    model = EmployeeBankDetails
                    fields = []
                    widgets = {}
                    labels = {}
                    for field in update_fields:
                        try:
                            parts = str(field).split("__")
                            if parts[-1]:
                                if parts[0] == "employee_bank_details":
                                    field_obj = EmployeeBankDetails._meta.get_field(
                                        parts[-1]
                                    )
                                    fields.append(parts[-1])
                                    if isinstance(field_obj, models.DateField):
                                        widgets[parts[-1]] = DateInput(
                                            attrs={"type": "date"}
                                        )

                                    if field_obj.name in ("country", "state"):
                                        if not "country" in update_fields:
                                            fields.append("country")
                                            widgets["country"] = Select(
                                                attrs={"required": True}
                                            )
                                        fields.append(parts[-1])
                                        widgets[parts[-1]] = Select(
                                            attrs={"required": True}
                                        )
                                        labels[parts[-1]] = (
                                            _("Bank Country")
                                            if field_obj.name == "country"
                                            else _("Bank State")
                                        )

                        except:
                            continue

                def __init__(self, *args, **kwargs):
                    super(BankInfoBulkUpdateForm, self).__init__(*args, **kwargs)
                    for field_name, field in self.fields.items():
                        field.required = True

            form = EmployeeBulkUpdateForm()
            form1 = WorkInfoBulkUpdateForm()
            form2 = BankInfoBulkUpdateForm()

            keys = form1.fields.keys()
            # Convert dict_keys object to a list
            keys_list = list(keys)

            fields_list = []
            for i in keys_list:
                i = "employee_work_info__" + i
                fields_list.append(i)

            for i in fields_list:
                if i not in update_fields:
                    update_fields.append(i)

            update_fields_str = json.dumps(update_fields)

            context = {
                "form": form,
                "form1": form1,
                "form2": form2,
                "update_fields": update_fields_str,
                "bulk_employee_ids": bulk_employee_ids_str,
            }
            return render(
                request,
                "employee_personal_info/bulk_update.html",
                context=context,
            )
        else:
            messages.warning(
                request, _("There are no employees selected for bulk update.")
            )
            return redirect(f"{reverse('employee-view')}?view=list")


@login_required
@permission_required("employee.change_employee")
def save_employee_bulk_update(request):
    if request.method == "POST":
        update_fields_str = request.POST.get("update_fields", "")
        try:
            update_fields = json.loads(update_fields_str) if update_fields_str else []
        except ValueError:
            update_fields = []
        requested_ids = parse_posted_id_list(request.POST.get("bulk_employee_ids", ""))
        # Only ids that exist; an unknown id is skipped, not a server error.
        existing_ids = set(
            Employee.objects.filter(id__in=requested_ids).values_list("id", flat=True)
        )
        employee_list = [i for i in requested_ids if i in existing_ids]
        if not employee_list:
            messages.error(request, _("No employees selected."))
            return redirect("/employee/employee-view/?view=list")
        # The form posts the work and bank fields without their prefix
        values = {
            str(field): request.POST.get(str(field).rpartition("__")[2])
            for field in update_fields
        }
        # Every field of the form is required, except these two
        blank = [
            field
            for field, value in values.items()
            if not value and not field.endswith(("__job_position_id", "__job_role_id"))
        ]
        if blank or not values:
            messages.error(request, _("Enter a value for every selected field."))
            return redirect("/employee/employee-view/?view=list")
        try:
            updated, skipped, failed = bulk_update_employees(
                request.user, employee_list, values
            )
        except PermissionDenied as error:
            messages.error(request, str(error))
            return redirect("/employee/employee-view/?view=list")
        except ValidationError as error:
            for text in error.messages:
                messages.error(request, text)
            return redirect("/employee/employee-view/?view=list")
        if updated:
            messages.success(
                request,
                _("{} employees information updated successfully").format(len(updated)),
            )
        report_bulk_exceptions(request, skipped, failed)
    return redirect("/employee/employee-view/?view=list")


@require_POST
@login_required
@permission_required("employee.change_employee")
def employee_account_block_unblock(request, emp_id):
    employee = get_object_or_404(Employee, id=emp_id)
    if not employee:
        messages.info(request, _("Employee not found"))
        return redirect(f"{reverse('employee-view')}?view=list")
    user = get_object_or_404(HorillaUser, id=employee.employee_user_id.id)
    if not user:
        messages.info(request, _("Employee not found"))
        return redirect(f"{reverse('employee-view')}?view=list")
    if not user.is_superuser and not can_modify_employee_account(
        request.user, employee, "employee.change_employee"
    ):
        messages.info(
            request,
            _(
                "You can't block or unblock an account with more privileges than your own."
            ),
        )
    elif not user.is_superuser:
        user.is_active = not user.is_active
        action_message = _("blocked") if not user.is_active else _("unblocked")
        user.save()
        messages.success(
            request,
            _("{employee}'s account {action_message} successfully!").format(
                employee=employee, action_message=action_message
            ),
        )
    else:
        messages.info(
            request,
            _("{employee} is a superuser and cannot be blocked.").format(
                employee=employee
            ),
        )
    return redirect(employee_view_individual, obj_id=emp_id)


@login_required
@permission_required("employee.add_employee")
def employee_view_new(request):
    """
    This method is used to render form to create a new employee.
    """
    form = EmployeeForm()
    work_form = EmployeeWorkInformationForm()
    bank_form = EmployeeBankDetailsForm()
    filter_obj = EmployeeFilter(queryset=Employee.objects.all())
    additional_step = False
    if apps.is_installed("additional_info"):
        from additional_info.integration import has_step

        additional_step = has_step(request)
    return render(
        request,
        "employee/create_form/form_view.html",
        {
            "form": form,
            "work_form": work_form,
            "bank_form": bank_form,
            "f": filter_obj,
            "additional_step": additional_step,
        },
    )


@login_required
@manager_can_enter("employee.change_employee")
def employee_view_update(request, obj_id, **kwargs):
    """
    This method is used to render update form for employee.
    """
    container_mode = (
        request.GET.get("container") == "true"
        or request.POST.get("container") == "true"
    )
    employee = Employee.objects.filter(id=obj_id).first()
    emp = Employee.objects.entire().filter(id=obj_id).first()

    if not employee and not emp:
        return HorillaRedirect(
            request, message=_("No Employee found matching the query.")
        )
    # manager_can_enter admits anyone who manages anybody; the employee being
    # edited must be one of the caller's reports, themselves, or the caller
    # must hold the permission.
    if not employees_in_scope(
        request, [(employee or emp).id], "employee.change_employee", include_self=True
    ):
        return handle_no_permission(request)

    selected_company_id = request.session["selected_company"]
    user = Employee.objects.filter(employee_user_id=request.user).first()

    if not employee and emp and hasattr(emp, "employee_work_info"):
        if (
            emp.employee_work_info
            and emp.employee_work_info.company_id
            and emp.employee_work_info.company_id_id != selected_company_id
        ):

            messages.error(
                request, _("Employee is not working in the selected company.")
            )
            return redirect(f"{reverse('employee-view')}?view=list")

    tracking_company = None
    work_info_source = employee or emp
    if (
        work_info_source
        and hasattr(work_info_source, "employee_work_info")
        and work_info_source.employee_work_info
    ):
        tracking_company = work_info_source.employee_work_info.company_id
    elif selected_company_id and selected_company_id != "all":
        tracking_company = Company.objects.filter(id=selected_company_id).first()
    history_tracking = HistoryTrackingFields.for_company(tracking_company)
    work_info_history = bool(
        history_tracking is not None and history_tracking.work_info_track
    )

    if employee is None:
        employee = emp
        cmpny = Company.objects.get(id=selected_company_id)

        work = (
            EmployeeWorkInformation.objects.entire()
            .filter(employee_id=employee)
            .first()
        )

        if work and selected_company_id != "all":
            work.company_id = cmpny
            work.save()

        employee.save()

    if (
        user
        and user.reporting_manager.filter(employee_id=employee).exists()
        or holds_permission_on(request.user, "employee.change_employee", employee)
    ):
        form = EmployeeForm(instance=employee)
        work_form = EmployeeWorkInformationForm(
            instance=EmployeeWorkInformation.objects.filter(
                employee_id=employee
            ).first()
        )
        # The bank details have their own permissions; without them the tab
        # says so instead of showing the form.
        may_change_bank = employees_in_scope(
            request, [employee.id], "employee.change_employeebankdetails"
        )
        bank_form = None
        if may_change_bank or holds_permission_on(
            request.user, "employee.view_employeebankdetails", employee
        ):
            bank_form = EmployeeBankDetailsForm(
                instance=EmployeeBankDetails.objects.filter(
                    employee_id=employee
                ).first()
            )
        additional_form = None
        account = employee.employee_user_id
        may_change_login = account is not None and may_change_login_address(
            request.user, account
        )
        login_form = None
        if request.POST:
            if request.POST.get("form") == "login" and may_change_login:
                login_form = LoginAddressForm(request.POST)
                if login_form.is_valid():
                    address = login_form.cleaned_data["login_address"]
                    try:
                        change_login_address(request.user, account, address)
                    except ValidationError as error:
                        login_form.add_error("login_address", error)
                    else:
                        messages.success(request, _("Login email updated."))
                        login_form = None
            elif request.POST.get("form") == "personal":
                form = EmployeeForm(request.POST, instance=employee)
                if form.is_valid():
                    form.save()
                    messages.success(
                        request, _("Employee personal information updated.")
                    )
            elif request.POST.get("form") == "work":
                instance = EmployeeWorkInformation.objects.filter(
                    employee_id=employee
                ).first()
                work_form = EmployeeWorkInformationUpdateForm(
                    request.POST, instance=instance
                )
                if work_form.is_valid():
                    instance = work_form.save(commit=False)
                    instance.employee_id = employee
                    instance.save()
                    instance.tags.set(request.POST.getlist("tags"))
                    notify.send(
                        request.user.employee_get,
                        recipient=instance.employee_id.employee_user_id,
                        verb=gettext_noop("Your work details have been updated."),
                        redirect=reverse("employee-profile"),
                        icon="briefcase",
                    )
                    messages.success(request, _("Employee work information updated."))
                # work_form = EmployeeWorkInformationForm(
                #     instance=EmployeeWorkInformation.objects.filter(
                #         employee_id=employee
                #     ).first()
                # )
            elif request.POST.get("form") == "bank":
                if not may_change_bank:
                    return handle_no_permission(request)
                instance = EmployeeBankDetails.objects.filter(
                    employee_id=employee
                ).first()
                bank_form = EmployeeBankDetailsUpdateForm(
                    request.POST, instance=instance
                )
                if bank_form.is_valid():
                    instance = bank_form.save(commit=False)
                    instance.employee_id = employee
                    instance.save()
                    messages.success(request, _("Employee bank details updated."))
            elif request.POST.get("form") == "additional" and apps.is_installed(
                "additional_info"
            ):
                from additional_info.integration import save_form

                additional_form, saved = save_form(request, employee)
                if saved:
                    messages.success(request, _("Employee additional info updated."))
                    additional_form = None
        if additional_form is None and apps.is_installed("additional_info"):
            from additional_info.integration import edit_form

            additional_form = edit_form(request, employee)
        if may_change_login and login_form is None:
            # Read again: saving an address above may have moved it
            account.refresh_from_db(fields=["email"])
            login_form = LoginAddressForm(initial={"login_address": account.email})
        # Remember the page the edit form was opened from (list or a profile),
        # so Back returns there; later requests from the form itself reuse it.
        back_session_key = f"employee_edit_back_{obj_id}"
        origin = request.META.get("HTTP_HX_CURRENT_URL") or request.META.get(
            "HTTP_REFERER", ""
        )
        origin_parts = urlparse(origin)
        origin_path = origin_parts.path
        if (
            origin
            and origin_parts.netloc == request.get_host()
            and not origin_path.startswith(
                reverse("employee-view-update", kwargs={"obj_id": obj_id})
            )
        ):
            origin_url = origin_path + (
                f"?{origin_parts.query}" if origin_parts.query else ""
            )
            request.session[back_session_key] = origin_url
        back_url = request.session.get(
            back_session_key, f"{reverse('employee-view')}?view=list"
        )
        use_edit_fragment = request.META.get("HTTP_HX_REQUEST") == "true"
        template_name = (
            "employee/update_form/form_view_fragment.html"
            if use_edit_fragment
            else "employee/update_form/form_view.html"
        )
        submitted_form = request.POST.get("form", "") if request.POST else ""
        if submitted_form == "login":
            submitted_form = "personal"  # the tab it is on
        active_tab = (
            submitted_form
            if submitted_form in ("personal", "work", "bank", "additional")
            else ""
        )
        response = render(
            request,
            template_name,
            {
                "obj_id": obj_id,
                "form": form,
                "work_form": work_form,
                "bank_form": bank_form,
                "login_form": login_form,
                "additional_form": additional_form,
                "work_info_history": work_info_history,
                "container_mode": container_mode,
                "active_tab": active_tab,
                "back_url": back_url,
            },
        )
        return response
    return HorillaRedirect(request, fallback_url="/employee/employee-view")


@login_required
@require_http_methods(["POST"])
@permission_required("employee.change_employee")
def update_profile_image(request, obj_id):
    """
    This method is used to upload a profile image
    """
    try:
        employee = Employee.objects.get(id=obj_id)
        img = request.FILES["employee_profile"]
        employee.employee_profile = img
        employee.save()
        messages.success(request, _("Profile image updated."))
    except Exception:
        messages.error(request, _("Upload a valid image."))
    response = render(
        request,
        "employee/profile/profile_modal.html",
    )
    return HttpResponse(
        response.content.decode("utf-8") + "<script>location.reload();</script>"
    )


@login_required
@require_http_methods(["POST"])
def update_own_profile_image(request):
    """
    This method is used to update own profile image from profile view form
    """
    try:
        employee = request.user.employee_get
        img = request.FILES.get("employee_profile")
        employee.employee_profile = img
        employee.save()
        messages.success(request, _("Profile image updated."))
    except Exception:
        messages.error(request, _("Upload a valid image."))
    response = render(
        request,
        "employee/profile/profile_modal.html",
    )
    return HttpResponse(
        response.content.decode("utf-8") + "<script>location.reload();</script>"
    )


@login_required
@require_http_methods(["DELETE"])
@permission_required("employee.change_employee")
def remove_profile_image(request, obj_id):
    """
    This method is used to remove uploaded image
    Args: obj_id : Employee model instance id
    """
    employee = Employee.objects.get(id=obj_id)
    if employee.employee_profile.name == "":
        messages.info(request, _("No profile image to remove."))
        response = render(
            request,
            "employee/profile/profile_modal.html",
        )
        return HttpResponse(
            response.content.decode("utf-8") + "<script>location.reload();</script>"
        )
    file_path = employee.employee_profile.path
    absolute_path = os.path.join(settings.MEDIA_ROOT, file_path)
    os.remove(absolute_path)
    employee.employee_profile = None
    employee.save()
    messages.success(request, _("Profile image removed."))
    response = render(
        request,
        "employee/profile/profile_modal.html",
    )
    return HttpResponse(
        response.content.decode("utf-8") + "<script>location.reload();</script>"
    )


@login_required
@require_http_methods(["DELETE"])
def remove_own_profile_image(request):
    """
    This method is used to remove own profile image
    """
    employee = request.user.employee_get
    if employee.employee_profile.name == "":
        messages.info(request, _("No profile image to remove."))
        response = render(
            request,
            "employee/profile/profile_modal.html",
        )
        return HttpResponse(
            response.content.decode("utf-8") + "<script>location.reload();</script>"
        )
    file_path = employee.employee_profile.path
    absolute_path = os.path.join(settings.MEDIA_ROOT, file_path)
    os.remove(absolute_path)
    employee.employee_profile = None
    employee.save()

    messages.success(request, _("Profile image removed."))
    response = render(
        request,
        "employee/profile/profile_modal.html",
    )
    return HttpResponse(
        response.content.decode("utf-8") + "<script>location.reload();</script>"
    )


@login_required
@manager_can_enter("employee.change_employee")
@require_http_methods(["POST"])
def employee_create_update_personal_info(request, obj_id=None):
    """
    This method is used to update employee's personal info.
    """
    # manager_can_enter admits anyone who manages anybody. Creating an employee
    # (and sending the invitation) needs the add permission; updating one is
    # limited to the caller's reports, themselves, or a holder of the permission.
    if obj_id is None:
        if not request.user.has_perm("employee.add_employee"):
            return handle_no_permission(request)
    elif not may_edit_own_or_report(request, obj_id, "employee.change_employee"):
        return handle_no_permission(request)
    employee = Employee.objects.filter(id=obj_id).first()
    form = EmployeeForm(request.POST, request.FILES, instance=employee)
    if form.is_valid():
        form.save()
        if obj_id is None:
            # Saving an employee creates an empty work information row; put the
            # company the user is working in on it (None when "All companies"
            # is selected), or the employee has no company until someone edits
            # it, and drops out of the company-filtered lists.
            company = get_session_company(request)
            if company:
                EmployeeWorkInformation.objects.filter(
                    employee_id=form.instance, company_id__isnull=True
                ).update(company_id=company)
            messages.success(request, _("New Employee Added."))
            address = mail_base_address(request)
            if send_employee_invitation(form.instance, address.host, address.is_secure):
                messages.success(
                    request,
                    _("Invitation sent to %(employee)s.") % {"employee": form.instance},
                )
            form = EmployeeForm(request.POST, instance=form.instance)
            work_form = EmployeeWorkInformationForm(
                instance=EmployeeWorkInformation.objects.filter(
                    employee_id=form.instance
                ).first()
            )
            bank_form = EmployeeBankDetailsForm(
                instance=EmployeeBankDetails.objects.filter(
                    employee_id=form.instance
                ).first()
            )
            return redirect(
                f"/employee/employee-view-update/{form.instance.id}/",
                data={"form": form, "work_form": work_form, "bank_form": bank_form},
            )
        return HttpResponse(
            """
                <div class="oh-alert-container">
                    <div class="oh-alert oh-alert--animated oh-alert--success">
                        Personal Info updated
                    </div>
                </div>

        """
        )
    if obj_id is None:
        return render(
            request,
            "employee/create_form/form_view.html",
            {
                "form": form,
            },
        )
    errors = "\n".join(
        [
            f"<li>{escape(form.fields.get(field, field).label)}: {escape(', '.join(errors))}</li>"
            for field, errors in form.errors.items()
        ]
    )
    return HttpResponse(f'<ul class="alert alert-danger">{errors}</ul>')


@login_required
@manager_can_enter("employee.change_employeeworkinformation")
@require_http_methods(["POST"])
def employee_update_work_info(request, obj_id=None):
    """
    This method is used to update employee work info
    """
    # Work information holds the reporting manager and pay, so not even the
    # employee themselves may change it here without the permission.
    if not employees_in_scope(
        request, [obj_id], "employee.change_employeeworkinformation"
    ):
        return handle_no_permission(request)
    employee = Employee.objects.filter(id=obj_id).first()
    form = EmployeeWorkInformationForm(
        request.POST,
        instance=EmployeeWorkInformation.objects.filter(employee_id=employee).first(),
    )
    form.fields["employee_id"].required = False
    form.employee_id = employee
    if form.is_valid() and employee is not None:
        work_info = form.save(commit=False)
        work_info.employee_id = employee
        work_info.save()
        return HttpResponse(
            """

                <div class="oh-alert-container">
                    <div class="oh-alert oh-alert--animated oh-alert--success">
                        Personal Info updated
                    </div>
                </div>

        """
        )
    errors = "\n".join(
        [
            f"<li>{escape(form.fields.get(field, field).label)}: {escape(', '.join(errors))}</li>"
            for field, errors in form.errors.items()
        ]
    )
    return HttpResponse(f'<ul class="alert alert-danger">{errors}</ul>')


@login_required
@manager_can_enter("employee.change_employeebankdetails")
@require_http_methods(["POST"])
def employee_update_bank_details(request, obj_id=None):
    """
    This method is used to render form to create employee's bank information.
    """
    if not may_edit_own_or_report(
        request, obj_id, "employee.change_employeebankdetails"
    ):
        return handle_no_permission(request)
    employee = Employee.objects.filter(id=obj_id).first()
    form = EmployeeBankDetailsForm(
        request.POST,
        instance=EmployeeBankDetails.objects.filter(employee_id=employee).first(),
    )
    if form.is_valid() and employee is not None:
        bank_info = form.save(commit=False)
        bank_info.employee_id = employee
        bank_info.save()
        return HttpResponse(
            """
            <div class="oh-alert-container">
                <div class="oh-alert oh-alert--animated oh-alert--success">
                    Bank details updated
                </div>
            </div>
        """
        )
    errors = "\n".join(
        [
            f"<li>{escape(form.fields.get(field, field).label)}: {escape(', '.join(errors))}</li>"
            for field, errors in form.errors.items()
        ]
    )
    return HttpResponse(f'<ul class="alert alert-danger">{errors}</ul>')


@login_required
@hx_request_required
@enter_if_accessible(
    feature="employee_view",
    perm="employee.view_employee",
    method=_check_reporting_manager,
)
def employee_filter_view(request):
    """
    This method is used to filter employee.
    """
    previous_data = request.GET.urlencode()
    field = request.GET.get("field")
    queryset = without_former_colleagues(request, Employee.objects.filter())
    selected_company = request.session.get("selected_company")
    employees = EmployeeFilter(request.GET, queryset=queryset).qs
    if request.GET.get("is_active") != "False":
        employees = employees.filter(is_active=True)
    if (
        request.GET.get("employee_work_info__company_id") == None
        and selected_company != "all"
    ):
        employees = employees.filter(employee_work_info__company_id=selected_company)
    page_number = request.GET.get("page")
    view = request.GET.get("view")
    data_dict = parse_qs(previous_data)
    get_key_instances(Employee, data_dict)
    template = "employee_personal_info/employee_card.html"
    if view == "list":
        template = "employee_personal_info/employee_list.html"
    if field != "" and field is not None:
        employees = group_by_queryset(employees, field, page_number, "page")
        template = "employee_personal_info/group_by.html"
    else:
        employees = sortby(request, employees, "orderby")
        employees = paginator_qry(employees, page_number)

        # Store the employees in the session
        request.session["filtered_employees"] = [employee.id for employee in employees]

    return render(
        request,
        template,
        {
            "data": employees,
            "f": EmployeeFilter(request.GET),
            "pd": previous_data,
            "field": field,
            "filter_dict": data_dict,
        },
    )


@login_required
@manager_can_enter("employee.view_employee")
@hx_request_required
def employee_card(request):
    """
    This method renders card template to view all employees.
    """
    previous_data = request.GET.urlencode()
    search = request.GET.get("search")
    if isinstance(search, type(None)):
        search = ""
    employees = filtersubordinatesemployeemodel(
        request, Employee.objects.all(), "employee.view_employee"
    )
    if request.GET.get("is_active") is None:
        filter_obj = EmployeeFilter(
            request.GET,
            queryset=employees.filter(
                employee_first_name__icontains=search, is_active=True
            ),
        )
    else:
        filter_obj = EmployeeFilter(
            request.GET,
            queryset=employees.filter(employee_first_name__icontains=search),
        )
    page_number = request.GET.get("page")
    employees = sortby(request, filter_obj.qs, "orderby")
    return render(
        request,
        "employee_personal_info/employee_card.html",
        {
            "data": paginator_qry(employees, page_number),
            "f": filter_obj,
            "pd": previous_data,
        },
    )


@login_required
@manager_can_enter("employee.view_employee")
@hx_request_required
def employee_list(request):
    """
    This method renders template to view all employees
    """
    previous_data = request.GET.urlencode()
    search = request.GET.get("search")
    if isinstance(search, type(None)):
        search = ""
    if request.GET.get("is_active") is None:
        filter_obj = EmployeeFilter(
            request.GET,
            queryset=Employee.objects.filter(
                employee_first_name__icontains=search, is_active=True
            ),
        )
    else:
        filter_obj = EmployeeFilter(
            request.GET,
            queryset=Employee.objects.filter(employee_first_name__icontains=search),
        )
    employees = filtersubordinatesemployeemodel(
        request, filter_obj.qs, "employee.view_employee"
    )
    employees = sortby(request, employees, "orderby")
    page_number = request.GET.get("page")
    return render(
        request,
        "employee_personal_info/employee_list.html",
        {
            "data": paginator_qry(employees, page_number),
            "f": filter_obj,
            "pd": previous_data,
        },
    )


@login_required
@hx_request_required
@manager_can_enter("employee.view_employee")
def employee_update(request, obj_id):
    """
    This method is used to update employee if the form is valid
    args:
        obj_id : employee id
    """
    if not employees_in_scope(request, [obj_id], "employee.view_employee"):
        return handle_no_permission(request)
    employee = Employee.objects.filter(id=obj_id).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    form = EmployeeForm(instance=employee)
    work_info = EmployeeWorkInformation.objects.filter(employee_id=employee).first()
    bank_info = None
    if employees_in_scope(request, [obj_id], "employee.view_employeebankdetails"):
        bank_info = EmployeeBankDetails.objects.filter(employee_id=employee).first()
    work_form = EmployeeWorkInformationForm()
    bank_form = EmployeeBankDetailsUpdateForm()
    if work_info is not None:
        work_form = EmployeeWorkInformationForm(instance=work_info)
    if bank_info is not None:
        bank_form = EmployeeBankDetailsUpdateForm(instance=bank_info)
    if request.method == "POST":
        if holds_permission_on(request.user, "employee.change_employee", employee):
            form = EmployeeForm(request.POST, request.FILES, instance=employee)
            if form.is_valid():
                form.save()
                messages.success(request, _("Employee updated."))
    return render(
        request,
        "employee_personal_info/employee_update_form.html",
        {"form": form, "work_form": work_form, "bank_form": bank_form},
    )


@login_required
@permission_required("employee.delete_employee")
@require_http_methods(["POST"])
def employee_delete(request, obj_id):
    """
    This method is used to delete employee
    args:
        id  : employee id
    """

    try:
        view = request.POST.get("view")
        employee = Employee.objects.get(id=obj_id)
        user = employee.employee_user_id
        if not can_modify_employee_account(
            request.user, employee, "employee.delete_employee"
        ):
            messages.error(
                request,
                _("You can't delete an account with more privileges than your own."),
            )
            return HorillaRedirect(request, fallback_url=f"/view={view}")
        if (
            user is not None
            and user.is_superuser
            and Employee.objects.filter(
                is_active=True, employee_user_id__is_superuser=True
            ).count()
            <= 1
        ):
            messages.error(request, _("You can't delete the last superuser."))
            return HorillaRedirect(request, fallback_url=f"/view={view}")
        if apps.is_installed("payroll"):
            if employee.contract_set.all().exists():
                contracts = employee.contract_set.all()
                for contract in contracts:
                    if contract.contract_status != "active":
                        contract.delete()
        try:
            user.delete()
        except AttributeError:
            employee.delete()
        messages.success(request, _("Employee deleted"))

    except Employee.DoesNotExist:
        messages.error(request, _("Employee not found."))
    except ProtectedError as e:
        model_verbose_names_set = set()
        for obj in e.protected_objects:
            model_verbose_names_set.add(__(obj._meta.verbose_name.capitalize()))
        model_names_str = ", - ".join(model_verbose_names_set)
        error_message = _("- {}.".format(model_names_str))
        error_message = str(error_message)
        request.session["error_message"] = error_message
        return redirect(reverse("employee-view") + "?error_message=true")
    return HorillaRedirect(request, fallback_url=f"/view={view}")


def _employees_blocking_delete(employee_ids):
    """
    Ids (out of employee_ids) that Django would refuse to delete because a
    record points at them with on_delete=PROTECT.

    Asking Django to delete them just to find out costs ~0.5s each: it walks
    every relation before raising ProtectedError. One query per protecting
    relation answers it for the whole selection. Non-active contracts don't
    count, the delete removes them first.
    """
    blocked = set()
    for rel in Employee._meta.related_objects:
        if rel.on_delete is not models.PROTECT:
            continue
        queryset = rel.related_model._base_manager.filter(
            **{f"{rel.field.name}__in": employee_ids}
        )
        if rel.related_model._meta.model_name == "contract":
            queryset = queryset.filter(contract_status="active")
        blocked.update(queryset.values_list(rel.field.name, flat=True).distinct())
    return blocked


def _delete_employees(employees):
    """Delete the employees (and their logins); return how many went."""
    users = [e.employee_user_id_id for e in employees if e.employee_user_id_id]
    no_user = [e.pk for e in employees if not e.employee_user_id_id]
    with transaction.atomic():
        if apps.is_installed("payroll"):
            from payroll.models.models import Contract

            Contract.objects.filter(employee_id__in=[e.pk for e in employees]).exclude(
                contract_status="active"
            ).delete()
        if users:
            Employee.employee_user_id.field.related_model.objects.filter(
                pk__in=users
            ).delete()
        if no_user:
            Employee.objects.filter(pk__in=no_user).delete()
    return len(employees)


@login_required
@permission_required("employee.delete_employee")
def employee_bulk_delete(request):
    """
    This method is used to delete set of Employee instances.

    Returns a summary instead of queueing toasts: the list is reloaded right
    after this call and the toast pop-up was easy to miss, which left the user
    with no feedback when nothing could be deleted.

    The logged-in user's own employee is never deleted (counted as failed).
    """
    ids = parse_id_list(request.POST.get("ids"))
    selected = list(
        Employee.objects.filter(id__in=ids).select_related("employee_user_id")
    )
    employees = [e for e in selected if e.employee_user_id_id != request.user.pk]
    blocked_ids = _employees_blocking_delete([e.pk for e in employees])
    active_superuser_count = Employee.objects.filter(
        is_active=True, employee_user_id__is_superuser=True
    ).count()

    to_delete = []
    # The requester's own employee is never deleted, so it counts as failed:
    # that keeps total = deleted + failed, matching what they selected.
    failed = len(selected) - len(employees)
    for employee in employees:
        user = employee.employee_user_id
        is_superuser = user is not None and user.is_superuser
        if not can_modify_employee_account(
            request.user, employee, "employee.delete_employee"
        ):
            failed += 1
            continue
        if employee.pk in blocked_ids or (is_superuser and active_superuser_count <= 1):
            failed += 1
            continue
        if is_superuser:
            active_superuser_count -= 1
        to_delete.append(employee)

    deleted = 0
    if to_delete:
        try:
            deleted = _delete_employees(to_delete)
        except ProtectedError:
            # Something not caught by the pre-check (a protect a level down):
            # one at a time, so only the ones that really are blocked fail.
            for employee in to_delete:
                try:
                    deleted += _delete_employees([employee])
                except ProtectedError:
                    failed += 1
    return JsonResponse({"message": "Success", "deleted": deleted, "failed": failed})


@login_required
@permission_required("employee.delete_employee")
@require_http_methods(["POST"])
def employee_bulk_archive(request):
    """
    This method is used to archive bulk of Employee instances
    """
    ids = parse_id_list(request.POST.get("ids"))
    is_active = False
    if request.GET.get("is_active") == "True":
        is_active = True
    done = failed = 0
    for employee_id in ids:
        employee = Employee.objects.filter(id=employee_id).first()
        if employee is None:
            failed += 1
            continue
        user = employee.employee_user_id
        if not can_modify_employee_account(
            request.user, employee, "employee.delete_employee"
        ):
            failed += 1
            continue
        if not is_active and user is not None and user.pk == request.user.pk:
            # Never archive the account making the request; the rest of the
            # selection is still processed.
            failed += 1
            continue

        if user is not None and user.is_superuser and employee.is_active:
            count = Employee.objects.filter(
                is_active=True, employee_user_id__is_superuser=True
            ).count()
            if count == 1:
                failed += 1
                continue

        employee.is_active = is_active
        if employee.get_archive_condition() is False:
            employee.save()
            employee.sync_login_access()
            done += 1
        else:
            failed += 1
    return with_bulk_result(JsonResponse({"message": "Success"}), done, failed)


@login_required
@permission_required("employee.change_employee")
@require_http_methods(["POST"])
def employee_reset_password_admin(request, emp_id):
    """
    Generates a new random password for one employee and shows it once so
    the admin can relay it manually -- the password is never emailed,
    logged, or kept anywhere after this response.
    """
    employee = get_object_or_404(Employee, id=emp_id)
    results = []
    user = employee.employee_user_id
    if user == request.user:
        # Resetting your own password here would change the live
        # credentials of the session making this request -- Django
        # invalidates the session's auth hash on password change, logging
        # the admin out immediately and confusingly mid-action. Route them
        # to the normal self-service change-password flow instead.
        messages.warning(
            request,
            _(
                "You can't reset your own password here — use Change Password from your profile menu instead."
            ),
        )
    elif user and not can_modify_employee_account(
        request.user, employee, "employee.change_employee"
    ):
        messages.warning(
            request,
            _(
                "You can't reset the password of an account with more privileges than your own."
            ),
        )
    elif user:
        new_password = generate_random_password()
        user.set_password(new_password)
        user.is_new_employee = True
        user.save()
        results.append({"employee": employee, "password": new_password})
    return render(request, "employee/reset_password_result.html", {"results": results})


@login_required
@permission_required("employee.change_employee")
@require_http_methods(["POST"])
def employee_bulk_reset_password_admin(request):
    """
    Generates a new random password for each selected employee and shows
    them once -- same one-time-reveal contract as the individual action.
    """
    ids = parse_id_list(request.POST.get("ids"))
    employees = Employee.objects.filter(id__in=ids).select_related("employee_user_id")
    results = []
    skipped_self = False
    skipped_privileged = 0
    for employee in employees:
        user = employee.employee_user_id
        if not user:
            continue
        if not can_modify_employee_account(
            request.user, employee, "employee.change_employee"
        ):
            skipped_privileged += 1
            continue
        if user == request.user:
            # Same reasoning as the individual action: changing the
            # requesting admin's own password mid-bulk-action would
            # invalidate their own session immediately.
            skipped_self = True
            continue
        new_password = generate_random_password()
        user.set_password(new_password)
        user.is_new_employee = True
        user.save()
        results.append({"employee": employee, "password": new_password})
    if skipped_self:
        messages.warning(
            request,
            _(
                "Your own account was skipped — use Change Password from your profile menu instead."
            ),
        )
    if skipped_privileged:
        messages.warning(
            request,
            _("%(count)s account(s) with more privileges than yours were skipped.")
            % {"count": skipped_privileged},
        )
    return render(request, "employee/reset_password_result.html", {"results": results})


@require_POST
@login_required
@permission_required("employee.change_employee")
def employee_send_invitation(request, emp_id):
    """
    Emails one employee a link to set their own password (reuses the same
    token/reset-confirm flow as "forgot password"), with invitation-framed
    copy instead of the generic reset email.
    """
    employee = get_object_or_404(Employee, id=emp_id)
    if not employee.employee_user_id:
        messages.error(request, _("This employee has no linked login account."))
        return HorillaRedirect(request)
    if not can_modify_employee_account(
        request.user, employee, "employee.change_employee"
    ):
        messages.error(
            request,
            _("You can't manage an account with more privileges than your own."),
        )
        return HorillaRedirect(request)
    if not employee.employee_user_id.email:
        messages.error(request, _("This employee has no login email."))
        return HorillaRedirect(request)

    address = mail_base_address(request)
    sent = send_employee_invitation(employee, address.host, address.is_secure)
    if sent:
        messages.success(
            request, _("Invitation sent to %(employee)s.") % {"employee": employee}
        )
    else:
        messages.error(
            request,
            _(
                "Could not send invitation to %(employee)s. Check the mail server configuration."
            )
            % {"employee": employee},
        )
    return HorillaRedirect(request)


@login_required
@permission_required("employee.change_employee")
@require_http_methods(["POST"])
def employee_bulk_send_invitation(request):
    """
    Emails each selected employee an invitation link, sent asynchronously
    so the request returns immediately regardless of selection size.
    """
    ids = parse_id_list(request.POST.get("ids"))
    employees = list(
        Employee.objects.filter(id__in=ids).select_related("employee_user_id")
    )
    if not employees:
        messages.error(request, _("No IDs provided."))
        return JsonResponse({"message": "Success"})

    email_backend = ConfiguredEmailBackend()
    if not email_backend.configuration:
        messages.error(request, _("Primary mail server is not configured"))
        return JsonResponse({"message": "Success"})

    allowed = [
        e
        for e in employees
        if can_modify_employee_account(request.user, e, "employee.change_employee")
    ]
    if len(allowed) != len(employees):
        messages.warning(
            request,
            _("%(count)s account(s) with more privileges than yours were skipped.")
            % {"count": len(employees) - len(allowed)},
        )
    if not allowed:
        return JsonResponse({"message": "Success"})
    thread = InvitationMailSendThread(request, allowed)
    thread.start()
    messages.info(request, _("Invitations are being sent in the background."))
    return JsonResponse({"message": "Success"})


@require_POST
@login_required
@hx_request_required
@permission_required("employee.delete_employee")
def employee_archive(request, obj_id):
    """
    This method is used to archive employee instance
    Args:
            obj_id : Employee instance id
    """
    employee = Employee.objects.filter(id=obj_id).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    if not can_modify_employee_account(
        request.user, employee, "employee.delete_employee"
    ):
        messages.error(
            request,
            _("You can't archive an account with more privileges than your own."),
        )
        return HorillaRedirect(request)
    employee.is_active = not employee.is_active
    save = True
    message = "Employee un-archived"
    if not employee.is_active:

        emp = Employee.objects.get(id=obj_id)
        if emp.employee_user_id.is_superuser:
            count = 0
            employees = Employee.objects.filter(is_active=True)
            for super_emp in employees:
                if super_emp.employee_user_id.is_superuser:
                    count = count + 1
            if count == 1:
                messages.error(request, _("You can't archive the last superuser."))
                return HttpResponse("<script>$('#applyFilter').click();</script>")

        result = employee.get_archive_condition()
        if result:
            save = False
        else:
            message = _("Employee archived")
    if save:
        employee.save()
        employee.sync_login_access()
        messages.success(request, message)
        key = "HTTP_HX_REQUEST"
        if key not in request.META.keys():
            return HorillaRedirect(request)
        else:
            return HttpResponse("<script>$('#applyFilter').click();</script>")
    else:
        return render(
            request,
            "related_models.html",
            {
                "employee": employee,
                "related_models": result.get("related_models"),
                "related_model_fields": result.get("related_model_fields"),
                "employee_choices": result.get("employee_choices"),
                "title": _("Can't Archive"),
            },
        )


@login_required
@permission_required("employee.change_employee")
def replace_employee(request, emp_id):
    employee = Employee.objects.filter(id=emp_id).first()
    if not employee:
        return HorillaRedirect(
            request, message=_("No Employee found matching the query.")
        )

    title = request.GET.get("title")
    if title != "Change the Designations":
        # Everything but the designation change ends with archiving the employee,
        # which also ends their login: the same write as employee_archive, so it
        # takes the same permission and the same account rule.
        if not holds_permission_on(request.user, "employee.delete_employee", employee):
            return handle_no_permission(request)
        if not can_modify_employee_account(
            request.user, employee, "employee.delete_employee"
        ):
            return handle_no_permission(
                request,
                message=_(
                    "You can't archive an account with more privileges than your own."
                ),
            )
    related_models = (
        employee.get_archive_condition().get("related_models", "") if employee else None
    )
    if related_models and employee:
        for models in related_models:
            field_name = models.get("field_name", "")
            if field_name:
                replace_emp_id = request.POST.get(field_name)
                replace_emp = Employee.objects.filter(id=replace_emp_id).first()
                if (
                    field_name == "reporting_manager_id"
                    and str(emp_id) != replace_emp_id
                ):
                    reporting_manager = EmployeeWorkInformation.objects.filter(
                        reporting_manager_id=emp_id
                    ).update(reporting_manager_id=replace_emp)
                elif (
                    apps.is_installed("recruitment")
                    and field_name == "recruitment_managers"
                    and str(emp_id) != replace_emp_id
                ):
                    Recruitment = get_horilla_model_class(
                        app_label="recruitment", model="recruitment"
                    )
                    recruitment_query = Recruitment.objects.filter(
                        recruitment_managers=emp_id
                    )
                    if recruitment_query:
                        for recruitment in recruitment_query:
                            recruitment.recruitment_managers.remove(emp_id)
                            recruitment.recruitment_managers.add(replace_emp)
                elif (
                    apps.is_installed("recruitment")
                    and field_name == "recruitment_stage_managers"
                    and str(emp_id) != replace_emp_id
                ):
                    Stage = get_horilla_model_class(
                        app_label="recruitment", model="stage"
                    )
                    recruitment_stage_query = Stage.objects.filter(
                        stage_managers=emp_id
                    )
                    if recruitment_stage_query:
                        for stage in recruitment_stage_query:
                            stage.stage_managers.remove(emp_id)
                            stage.stage_managers.add(replace_emp)
                elif (
                    apps.is_installed("onboarding")
                    and field_name == "onboarding_stage_manager"
                    and str(emp_id) != replace_emp_id
                ):
                    OnboardingStage = get_horilla_model_class(
                        app_label="onboarding", model="onboardingstage"
                    )
                    onboarding_stage_query = OnboardingStage.objects.filter(
                        employee_id=emp_id
                    )
                    if onboarding_stage_query:
                        for stage in onboarding_stage_query:
                            stage.employee_id.remove(emp_id)
                            stage.employee_id.add(replace_emp)
                elif (
                    apps.is_installed("onboarding")
                    and field_name == "onboarding_task_manager"
                    and str(emp_id) != replace_emp_id
                ):
                    OnboardingTask = get_horilla_model_class(
                        app_label="onboarding", model="onboardingtask"
                    )
                    onboarding_task_query = OnboardingTask.objects.filter(
                        employee_id=emp_id
                    )
                    if onboarding_task_query:
                        for task in onboarding_task_query:
                            task.employee_id.remove(emp_id)
                            task.employee_id.add(replace_emp)
                else:
                    pass
    related_models = employee.get_archive_condition()
    if title == "Change the Designations":
        messages.success(request, _("Designation changed."))
        return redirect("/offboarding/offboarding-pipeline")
    if related_models is False and title != "Change the Designations":
        employee.is_active = False
        employee.save()
        # archiving must also end the login: the web and API sign-in read the
        # account flag, not the employee flag
        employee.sync_login_access()
        messages.success(request, _("{} archived successfully").format(employee))
    return redirect(f"{reverse('employee-view')}?view=list")


@require_POST
@login_required
@permission_required("employee.view_employee")
def get_manager_in(request):
    """
    This method is used to get the manager in records model
    """
    employee_id = request.GET.get("employee_id")
    employee = Employee.objects.filter(id=employee_id).first()
    if not employee:
        return HorillaRedirect(
            request, message=_("No Employee found matching the query.")
        )

    offboarding = request.GET.get("offboarding")
    if offboarding:
        title = _("Change the Designations")
    else:
        title = _("Can't Archive")
    employee.is_active = not employee.is_active
    save = True
    message = "Employee un-archived"
    if not employee.is_active:
        result = employee.get_archive_condition()
        if result:
            save = False
        else:
            message = _("Employee archived")
    if save:
        # Showing the records that block an archive needs only view access; the
        # archive / un-archive itself is the same write as employee_archive.
        if not holds_permission_on(request.user, "employee.delete_employee", employee):
            return handle_no_permission(request)
        # the same account rule as employee_archive: the two are one write
        if not can_modify_employee_account(
            request.user, employee, "employee.delete_employee"
        ):
            return handle_no_permission(
                request,
                message=_(
                    "You can't archive an account with more privileges than your own."
                ),
            )
        employee.save()
        employee.sync_login_access()
        messages.success(request, message)
        return HorillaRedirect(request)
    else:
        return render(
            request,
            "related_models.html",
            {
                "employee": employee,
                "related_models": result.get("related_models"),
                "related_model_fields": result.get("related_model_fields"),
                "employee_choices": result.get("employee_choices"),
                "title": title,
            },
        )


@login_required
@hx_request_required
@enter_if_accessible(
    feature="employee_view",
    perm="employee.view_employee",
    method=_check_reporting_manager,
)
def employee_search(request):
    """
    This method is used to search employee
    """
    search = request.GET.get("search")
    view = request.GET.get("view")
    previous_data = request.GET.urlencode()
    employees = EmployeeFilter(request.GET).qs
    if search == "":
        employees = employees.filter(is_active=True)
    page_number = request.GET.get("page")
    template = "employee_personal_info/employee_card.html"
    if view == "list":
        template = "employee_personal_info/employee_list.html"
    employees = filtersubordinatesemployeemodel(
        request, employees, "employee.view_employee"
    )
    employees = sortby(request, employees, "orderby")
    data_dict = parse_qs(previous_data)
    get_key_instances(Employee, data_dict)
    return render(
        request,
        template,
        {
            "data": paginator_qry(employees, page_number),
            "pd": previous_data,
            "filter_dict": data_dict,
        },
    )


@login_required
@manager_can_enter("employee.add_employeeworkinformation")
@require_http_methods(["POST"])
def employee_work_info_view_create(request, obj_id):
    """
    This method is used to create employee work information from employee single view template
    args:
        obj_id : employee instance id
    """
    if not employees_in_scope(
        request, [obj_id], "employee.add_employeeworkinformation"
    ):
        return handle_no_permission(request)

    employee = Employee.objects.get(id=obj_id)
    form = EmployeeForm(instance=employee)

    work_form = EmployeeWorkInformationUpdateForm(request.POST)

    bank_form = EmployeeBankDetailsUpdateForm()
    bank_form_instance = EmployeeBankDetails.objects.filter(
        employee_id=employee
    ).first()
    if bank_form_instance is not None:
        bank_form = EmployeeBankDetailsUpdateForm(
            instance=employee.employee_bank_details
        )

    if work_form.is_valid():
        work_info = work_form.save(commit=False)
        work_info.employee_id = employee
        work_info.save()
        messages.success(request, _("Created work information"))
    return render(
        request,
        "employee_personal_info/employee_update_form.html",
        {"form": form, "work_form": work_form, "bank_form": bank_form},
    )


@login_required
@manager_can_enter("employee.change_employeeworkinformation")
@require_http_methods(["POST"])
def employee_work_info_view_update(request, obj_id):
    """
    This method is used to update employee work information from single view template
    args:
        obj_id  : employee work information id
    """

    work_information = EmployeeWorkInformation.objects.get(id=obj_id)
    if not employees_in_scope(
        request,
        [work_information.employee_id_id],
        "employee.change_employeeworkinformation",
    ):
        return handle_no_permission(request)
    form = EmployeeForm(instance=work_information.employee_id)
    bank_form = EmployeeBankDetailsUpdateForm(
        instance=work_information.employee_id.employee_bank_details
    )
    work_form = EmployeeWorkInformationUpdateForm(
        request.POST,
        instance=work_information,
    )
    if work_form.is_valid():
        work_form.save()
        messages.success(request, _("Work Information Updated Successfully"))
    return render(
        request,
        "employee_personal_info/employee_update_form.html",
        {"form": form, "work_form": work_form, "bank_form": bank_form},
    )


@login_required
@manager_can_enter("employee.add_employeebankdetails")
@require_http_methods(["POST"])
def employee_bank_details_view_create(request, obj_id):
    """
    This method used to create bank details object from the view template
    args:
        obj_id : employee instance id
    """
    if not may_edit_own_or_report(request, obj_id, "employee.add_employeebankdetails"):
        return handle_no_permission(request)
    employee = Employee.objects.get(id=obj_id)
    form = EmployeeForm(instance=employee)
    bank_form = EmployeeBankDetailsUpdateForm(request.POST)
    work_form_instance = EmployeeWorkInformation.objects.filter(
        employee_id=employee
    ).first()
    work_form = EmployeeWorkInformationUpdateForm()
    if work_form_instance is not None:
        work_form = EmployeeWorkInformationUpdateForm(instance=work_form_instance)
    if bank_form.is_valid():
        bank_instance = bank_form.save(commit=False)
        bank_instance.employee_id = employee
        bank_instance.save()
        messages.success(request, _("Bank Details Created Successfully"))
    return render(
        request,
        "employee_personal_info/employee_update_form.html",
        {"form": form, "work_form": work_form, "bank_form": bank_form},
    )


@login_required
@manager_can_enter("employee.change_employeebankdetails")
@require_http_methods(["POST"])
def employee_bank_details_view_update(request, obj_id):
    """
    This method is used to update employee bank details.
    """
    employee_bank_instance = EmployeeBankDetails.objects.get(id=obj_id)
    # The account salary is paid into: the same rule as the API fix for
    # GHSA-39gq-9wwx-p8hx, applied to the web route.
    if not may_edit_own_or_report(
        request,
        employee_bank_instance.employee_id_id,
        "employee.change_employeebankdetails",
    ):
        return handle_no_permission(request)
    form = EmployeeForm(instance=employee_bank_instance.employee_id)
    work_form = EmployeeWorkInformationUpdateForm(
        instance=employee_bank_instance.employee_id.employee_work_info
    )
    bank_form = EmployeeBankDetailsUpdateForm(
        request.POST, instance=employee_bank_instance
    )
    if bank_form.is_valid():
        bank_instance = bank_form.save(commit=False)
        bank_instance.employee_id = employee_bank_instance.employee_id
        bank_instance.save()
        messages.success(request, _("Bank Details Updated Successfully"))
    return render(
        request,
        "employee_personal_info/employee_update_form.html",
        {"form": form, "work_form": work_form, "bank_form": bank_form},
    )


@login_required
@permission_required("employee.delete_employeeworkinformation")
@require_http_methods(["POST", "DELETE"])
def employee_work_information_delete(request, obj_id):
    """
    This method is used to delete employee work information
    args:
        obj_id : employee work information id
    """
    try:
        employee_work = EmployeeWorkInformation.objects.get(id=obj_id)
        employee_work.delete()
        messages.success(request, _("Employee work information deleted"))
    except EmployeeWorkInformation.DoesNotExist:
        messages.error(request, _("Employee work information not found."))
    except ProtectedError:
        messages.error(request, _("You cannot delete this Employee work information"))

    return redirect("/employee/employee-work-information-view")


@login_required
@permission_required("employee.add_employee")
def employee_import(request):
    """
    This method is used to create employee and corresponding user.
    """
    if request.method == "POST":
        file = request.FILES["file"]
        # Read the Excel file into a Pandas DataFrame
        data_frame = pd.read_excel(file)
        # Convert the DataFrame to a list of dictionaries
        employee_dicts = data_frame.to_dict("records")
        # Create or update Employee objects from the list of dictionaries
        error_list = []
        for employee_dict in employee_dicts:
            try:
                phone = employee_dict["phone"]
                email = employee_dict["email"]
                employee_full_name = employee_dict["employee_full_name"]
                existing_user = HorillaUser.objects.filter(username=email).first()
                if existing_user is None:
                    employee_first_name = employee_full_name
                    employee_last_name = ""
                    if " " in employee_full_name:
                        (
                            employee_first_name,
                            employee_last_name,
                        ) = employee_full_name.split(" ", 1)

                    user = HorillaUser.objects.create_user(
                        username=email,
                        email=email,
                        password=generate_random_password(),
                        is_superuser=False,
                    )
                    employee = Employee()
                    employee.employee_user_id = user
                    employee.employee_first_name = employee_first_name
                    employee.employee_last_name = employee_last_name
                    employee.email = email
                    employee.phone = phone
                    employee.save()
            except Exception:
                error_list.append(employee_dict)
        return HttpResponse(
            """
    <div class='alert-success p-3 border-rounded'>
        Employee data has been imported successfully.
    </div>

    """
        )
    data_frame = import_template_frame("employee")
    # Export the DataFrame to an Excel file
    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="employee_template.xlsx"'
    write_import_xlsx(data_frame, response)
    return response


@login_required
@permission_required("employee.view_employee")
def employee_export(request):
    """
    This method is used to export employee data to xlsx. If the caller
    selected specific employees in the list view (instance_ids), only those
    are exported; otherwise every employee is exported, same as before.
    """
    if not has_export_access(request, Employee):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )

    # Get the list of field names for your model
    field_names = [f.name for f in Employee._meta.get_fields() if not f.auto_created]
    field_names.remove("employee_user_id")
    field_names.remove("employee_profile")
    field_names.remove("additional_info")
    field_names.remove("is_from_onboarding")
    field_names.remove("is_directly_converted")
    field_names.remove("is_active")

    # Every field of every employee: limited to the requester and their team
    # unless they may view all employees.
    employees = filtersubordinatesemployeemodel(
        request, Employee.objects.all(), "employee.view_employee"
    )
    instance_ids = request.GET.get("instance_ids")
    if instance_ids:
        with contextlib.suppress(ValueError, SyntaxError):
            instance_ids = ast.literal_eval(instance_ids)
            if instance_ids:
                employees = employees.filter(pk__in=instance_ids)

    # Get the existing employee data and convert it to a DataFrame. Text is
    # guarded: employee-entered values can execute when the file is opened.
    employee_data = [
        [safe_cell(value) if isinstance(value, str) else value for value in row]
        for row in employees.values_list(*field_names)
    ]
    data_frame = pd.DataFrame(employee_data, columns=field_names)

    # Export the DataFrame to an Excel file

    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="employee_export.xlsx"'
    data_frame.to_excel(response, index=False)

    return response


def convert_nan(field, dicts):
    """
    This method is returns None or field value
    """
    field_value = dicts.get(field)
    try:
        float(field_value)
        return None
    except (ValueError, TypeError):
        return field_value


@login_required
@permission_required("employee.add_employee")
def work_info_import_file(request):
    """
    This method is used to return the excel file of import Employee instances
    """
    data_frame = pd.DataFrame(
        columns=[
            "Badge ID",
            "First Name",
            "Last Name",
            "Email",
            "Phone",
            "Gender",
            "Department",
            "Job Position",
            "Job Role",
            "Shift",
            "Work Type",
            "Reporting Manager",
            "Employee Type",
            "Location",
            "Date Joining",
            "Basic Salary",
            "Salary Hour",
            "CTC",
            "Contract End Date",
            "Company",
        ]
    )

    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="work_info_template.xlsx"'
    write_import_xlsx(data_frame, response)
    return response


def _work_info_import_refusal(user, rows, company):
    """Why ``user`` may not import these rows, or "" when they may.

    The sheet also fills work information, pay and login, and creates the
    departments, shifts and so on it names; each is held to its own permission.
    """
    from master_import.datasets import get_dataset

    dataset = get_dataset("employees")
    refused = [
        field.label
        for field in dataset.fields
        # This import never reads the bank and additional info columns.
        if field.group in ("Work", "Pay", "Login")
        and not dataset.may_write(user, field, "create")
        and any(
            row.get(field.key)
            # Every row has to name the selected company; that is no choice.
            and not (
                field.key == "Company"
                and company
                and str(row[field.key]).strip() == company.company
            )
            for row in rows
        )
    ]
    return refused_columns_message(refused) if refused else ""


def _work_info_new_record_refusal(user, rows):
    """The same for the records that valid rows would create by naming them."""
    from master_import.datasets import get_dataset
    from master_import.datasets.base import Checked, Context

    dataset = get_dataset("employees")
    checked = Checked(
        valid=rows, will_create=dataset._will_create(rows, Context(user=user))
    )
    checked = dataset.refuse_new_records(checked, user)
    return " ".join(dict.fromkeys(m for e in checked.errors for m in e["messages"]))


@login_required
@hx_request_required
@permission_required("employee.add_employee")
def work_info_import(request):
    from master_import.datasets import get_dataset

    if request.method == "GET":
        return render(request, "employee/employee_import.html")

    if request.method == "POST":
        if must_select_company(request):
            return render(
                request,
                "employee/employee_import.html",
                {"error_message": select_company_message()},
            )
        file = request.FILES.get("file")
        if not file:
            error_message = _("No file uploaded.")
            return render(
                request,
                "employee/employee_import.html",
                {"error_message": error_message},
            )

        file_extension = file.name.split(".")[-1].lower()

        try:
            if file_extension == "csv":
                data_frame = pd.read_csv(file)
            elif file_extension in ["xls", "xlsx"]:
                data_frame = pd.read_excel(file)
            else:

                error_message = _(
                    "Unsupported file format. Please upload a CSV or Excel file."
                )
                return render(
                    request,
                    "employee/employee_import.html",
                    {"error_message": error_message},
                )

            cleaned_data_frame = data_frame.astype(object).replace({np.nan: None})
            valid, error_message = valid_import_file_headers(data_frame)
            if not valid:
                return render(
                    request,
                    "employee/employee_import.html",
                    {"error_message": error_message},
                )
            # Only the columns of the employee sheet are read, whatever else it has.
            known = {field.key for field in get_dataset("employees").fields}
            cleaned_data_frame = cleaned_data_frame[
                [column for column in cleaned_data_frame.columns if column in known]
            ]
            error_message = _work_info_import_refusal(
                request.user,
                cleaned_data_frame.to_dict("records"),
                get_session_company(request),
            )
            if error_message:
                return render(
                    request,
                    "employee/employee_import.html",
                    {"error_message": error_message},
                )
            success_list, error_list, created_count = process_employee_records(
                cleaned_data_frame, get_session_company(request)
            )
            error_message = _work_info_new_record_refusal(request.user, success_list)
            if error_message:
                return render(
                    request,
                    "employee/employee_import.html",
                    {"error_message": error_message},
                )
            if success_list:
                try:
                    users = bulk_create_user_import(success_list)
                    employees = bulk_create_employee_import(success_list)
                    bulk_create_department_import(success_list, request.user)
                    bulk_create_job_position_import(success_list, request.user)
                    bulk_create_job_role_import(success_list, request.user)
                    bulk_create_work_types(success_list, request.user)
                    bulk_create_shifts(success_list, request.user)
                    bulk_create_employee_types(success_list, request.user)
                    bulk_create_work_info_import(success_list)
                    thread = threading.Thread(
                        target=set_initial_password, args=(employees,)
                    )
                    thread.start()

                except Exception as e:
                    messages.error(request, _("Error Occurred {}").format(e))
                    logger.error(e)

            path_info = (
                generate_error_report(
                    error_list, error_data_template, "EmployeesImportError.xlsx"
                )
                if error_list
                else None
            )

            context = {
                "created_count": created_count,
                "total_count": created_count + len(error_list),
                "error_count": len(error_list),
                "model": _("Employees"),
                "path_info": path_info,
            }
            messages.success(
                request,
                _("%(created_count)s employees created.")
                % {"created_count": created_count},
            )
            result = render_to_string("employee/employee_import_result.html", context)
            result += """
                        <script>
                            $('#objectCreateModalTarget').css('max-width', '440px');
                        </script>
                    """
            return HttpResponse(result)
        except Exception as e:
            messages.error(
                request,
                _(
                    "Failed to read file. Please ensure it is a valid CSV or Excel file. : {}"
                ).format(e),
            )
            logger.error(f"File import error: {e}")
            error_message = f"File import error: {e}"
    return render(
        request, "employee/employee_import.html", {"error_message": error_message}
    )


# Columns of the work-info export that only holders of ``employee.view_employee``
# may read; the bank and salary columns are gated by ``_export_part_allowed``.
_PERSONAL_EXPORT_COLUMNS = frozenset(
    {
        "dob",
        "address",
        "zip",
        "emergency_contact",
        "emergency_contact_name",
        "emergency_contact_relation",
    }
)


def work_info_column_allowed(user, column):
    """May ``user`` export this column of the work-info export?"""
    from horilla_views.views import _export_part_allowed

    if column in _PERSONAL_EXPORT_COLUMNS:
        return user.is_superuser or user.has_perm("employee.view_employee")
    return all(_export_part_allowed(user, part) for part in column.split("__"))


@login_required
@manager_can_enter("employee.view_employee")
def work_info_export(request):
    """
    This method is used to export employee data to xlsx
    """
    if not has_export_access(request, Employee):
        return HorillaRedirect(
            request, message=_("You don't have access to export this data")
        )

    if request.META.get("HTTP_HX_REQUEST"):
        context = {
            "export_filter": EmployeeFilter(),
            "export_form": EmployeeExportExcelForm(),
        }
        return render(request, "employee_export_filter.html", context)

    employees_data = {}
    selected_columns = []
    form = EmployeeExportExcelForm()
    field_overrides = {
        "employee_work_info__department_id": "employee_work_info__department_id__department",
        "employee_work_info__job_position_id": "employee_work_info__job_position_id__job_position",
        "employee_work_info__job_role_id": "employee_work_info__job_role_id__job_role",
        "employee_work_info__shift_id": "employee_work_info__shift_id__employee_shift",
        "employee_work_info__work_type_id": "employee_work_info__work_type_id__work_type",
        "employee_work_info__reporting_manager_id": "employee_work_info__reporting_manager_id__get_full_name",
        "employee_work_info__employee_type_id": "employee_work_info__employee_type_id__employee_type",
    }
    employees = EmployeeFilter(request.GET).qs
    employees = filtersubordinatesemployeemodel(
        request, employees, "employee.view_employee"
    )
    selected_fields = request.GET.getlist("selected_fields")
    if not selected_fields:
        selected_fields = form.fields["selected_fields"].initial
        id_list = json.loads(request.GET.get("ids", "[]"))
        # Select by id from the scoped set, not from every employee.
        employees = filtersubordinatesemployeemodel(
            request, Employee.objects.all(), "employee.view_employee"
        ).filter(id__in=id_list)
    # Bank, salary and personal-contact columns are for those who may see that
    # data, not for every manager who may export their team's names.
    selected_fields = [
        field
        for field in selected_fields
        if work_info_column_allowed(request.user, field)
    ]

    # Rows ticked in the employee list (the Export modal's instance_ids):
    # export exactly those, on top of whatever filter was applied.
    instance_ids = request.GET.get("instance_ids")
    if instance_ids:
        with contextlib.suppress(ValueError, SyntaxError):
            instance_ids = ast.literal_eval(instance_ids)
            if instance_ids:
                employees = employees.filter(pk__in=instance_ids)

    # The additional fields the export may carry, as ``{column value: field}``.
    info_fields = {}
    if apps.is_installed("additional_info"):
        from additional_info.integration import export_fields

        info_fields = {
            column: field
            for column, field in export_fields().items()
            if column in selected_fields
        }

    prefetch_fields = list(
        set(
            f.split("__")[0]
            for f in selected_fields
            if "__" in f and f not in info_fields
        )
    )
    if prefetch_fields:
        employees = employees.select_related(*prefetch_fields)

    excel_columns_map = dict(excel_columns)
    excel_columns_map.update(
        {column: field.label for column, field in info_fields.items()}
    )
    used_names = set()
    for value in selected_fields:
        if value in excel_columns_map:
            name = str(excel_columns_map[value])
            # A column is keyed by its heading, so two with one heading would overwrite each other.
            while name in used_names:
                name = f"{name} (2)"
            used_names.add(name)
            selected_columns.append((value, name))

    date_format = "YYYY-MM-DD"
    user = request.user
    emp = getattr(user, "employee_get", None)
    if emp:
        info = EmployeeWorkInformation.objects.filter(employee_id=emp).first()
        if info:
            company = Company.objects.filter(company=info.company_id).first()
            if company and company.date_format:
                date_format = company.date_format

    employees_data = {column_name: [] for _, column_name in selected_columns}
    employees = list(employees)
    info_cells = {}
    if info_fields:
        from additional_info.integration import export_cells

        info_cells = export_cells([e.pk for e in employees], info_fields, request)
    for employee in employees:
        for column_value, column_name in selected_columns:
            if column_value in info_fields:
                employees_data[column_name].append(
                    info_cells.get(employee.pk, {}).get(column_value, "")
                )
                continue
            if column_value in field_overrides:
                column_value = field_overrides[column_value]

            nested_attrs = column_value.split("__")
            value = employee
            for attr in nested_attrs:
                value = getattr(value, attr, None)
                if value is None:
                    break

            # Call the value if it's employee_work_info__reporting_manager_id__get_full_name
            if callable(value):
                try:
                    value = value()
                except Exception:
                    value = ""

            data = str(value) if value is not None else ""

            if isinstance(value, date):
                try:
                    data = value.strftime(
                        settings.HORILLA_DATE_FORMATS.get(date_format, "%Y-%m-%d")
                    )
                except Exception:
                    data = str(value)

            if data == "True":
                data = _("Yes")
            elif data == "False":
                data = _("No")

            employees_data[column_name].append(data)
    headers = list(employees_data)
    if not headers:
        return HttpResponseBadRequest(_("Select at least one column to export."))
    rows = [list(row) for row in zip(*employees_data.values())]

    # The standard export file's styled header over the rows, without the title block: this is a
    # list of employees to work with, and every column is as wide as it needs to be.
    from horilla.horilla_middlewares import ExportOptionsMiddleware
    from horilla_views.views import render_export_file

    file_name = (
        ExportOptionsMiddleware._clean_name(
            request.GET.get("hlv_export_name")
            or request.POST.get("hlv_export_name")
            or ""
        )
        or "employee_export"
    )
    return render_export_file(request, "xlsx", file_name, headers, rows, titled=False)


def birthday():
    """
    This method is used to find upcoming birthday and returns the queryset
    """
    today = datetime.now().date()
    last_day_of_month = calendar.monthrange(today.year, today.month)[1]
    employees = Employee.objects.filter(
        is_active=True,
        dob__day__gte=today.day,
        dob__month=today.month,
        dob__day__lte=last_day_of_month,
    ).order_by(F("dob__day").asc(nulls_last=True))

    for employee in employees:
        employee.days_until_birthday = employee.dob.day - today.day
    return employees


@login_required
@hx_request_required
@enter_if_accessible(feature="birthday_view", perm="employee.view_employee")
def get_employees_birthday(request):
    """
    Render all upcoming birthday employee details for the dashboard.
    """
    employees = birthday()
    default_avatar_url = "https://ui-avatars.com/api/?background=random&name="
    birthdays = [
        {
            "profile": (
                emp.get_avatar()
                if hasattr(emp, "get_avatar")
                else f"{default_avatar_url}{emp.employee_first_name}+{emp.employee_last_name}"
            ),
            "name": f"{emp.employee_first_name} {emp.employee_last_name}",
            "dob": emp.dob.strftime("%d %b"),
            "daysUntilBirthday": (
                _("Today")
                if emp.days_until_birthday == 0
                else (
                    _("Tomorrow")
                    if emp.days_until_birthday == 1
                    else f"In {emp.days_until_birthday} Days"
                )
            ),
            "department": (
                emp.get_department().department if emp.get_department() else ""
            ),
            "job_position": (
                emp.get_job_position().job_position if emp.get_job_position() else ""
            ),
        }
        for emp in employees
    ]
    return render(
        request, "dashboard/birthdays_container.html", {"birthdays": birthdays}
    )


@login_required
@manager_can_enter("employee.view_employee")
def dashboard(request):
    """
    This method is used to render individual dashboard for employee module
    """
    upcoming_birthdays = birthday()
    employees = Employee.objects.all()
    employees = filtersubordinates(request, employees, "employee.view_employee")
    active_employees = employees.filter(is_active=True)
    inactive_employees = employees.filter(is_active=False)
    active_ratio = 0
    inactive_ratio = 0
    if employees.exists():
        active_ratio = f"{(len(active_employees) / len(employees)) * 100:.1f}"
        inactive_ratio = f"{(len(inactive_employees) / len(employees)) * 100:.1f}"

    return render(
        request,
        "employee/dashboard/dashboard_employee.html",
        {
            "birthdays": upcoming_birthdays,
            "active_employees": len(active_employees),
            "inactive_employees": len(inactive_employees),
            "total_employees": len(employees),
            "active_ratio": active_ratio,
            "inactive_ratio": inactive_ratio,
        },
    )


@login_required
@hx_request_required
def total_employees_count(request):
    employees = managed_employees(request, Employee.objects.all()).count()
    return HttpResponse(employees)


@login_required
@hx_request_required
def joining_today_count(request):
    newbies_today = 0
    if apps.is_installed("recruitment"):
        from recruitment.methods import visible_candidates

        newbies_today = (
            visible_candidates(request.user)
            .filter(
                joining_date__range=[date.today(), date.today() + timedelta(days=1)],
                is_active=True,
            )
            .count()
        )
    return HttpResponse(newbies_today)


@login_required
@hx_request_required
def joining_week_count(request):
    newbies_week = 0
    if apps.is_installed("recruitment"):
        from recruitment.methods import visible_candidates

        newbies_week = (
            visible_candidates(request.user)
            .filter(
                joining_date__range=[
                    week_start(date.today()),
                    week_start(date.today()) + timedelta(days=6),
                ],
                is_active=True,
                hired=True,
            )
            .count()
        )
    return HttpResponse(newbies_week)


@login_required
@hx_request_required
def leave_today_count(request):
    leave_today = 0
    if apps.is_installed("leave"):
        LeaveRequest = get_horilla_model_class(app_label="leave", model="leaverequest")
        leave_today = filtersubordinates(
            request,
            LeaveRequest.objects.filter(
                Q(start_date__lte=date.today(), end_date__gte=date.today()),
                status__in=["approved", "cancel_requested"],
                is_active=True,
            ),
            "leave.view_leaverequest",
        ).count()
    return HttpResponse(leave_today)


@login_required
def dashboard_employee(request):
    """
    Active and in-active employee dashboard
    """
    labels = [
        _("Active"),
        _("In-Active"),
    ]
    employees = managed_employees(request, Employee.objects.filter())
    response = {
        "dataSet": [
            {
                "label": _("Employees"),
                "data": [
                    len(employees.filter(is_active=True)),
                    len(employees.filter(is_active=False)),
                ],
            },
        ],
        "labels": labels,
        # Stable, untranslated series keys. Consumers used to derive slice
        # colours and the drill-down filter from the label text, which only
        # works while the UI is English.
        "keys": ["active", "inactive"],
    }
    return JsonResponse(response)


@login_required
def dashboard_employee_gender(request):
    """
    This method is used to filter out gender vise employees
    """
    labels = [_("Male"), _("Female"), _("Other")]
    employees = managed_employees(request, Employee.objects.filter(is_active=True))

    response = {
        "dataSet": [
            {
                "label": _("Employees"),
                "data": [
                    len(employees.filter(gender="male")),
                    len(employees.filter(gender="female")),
                    len(employees.filter(gender="other")),
                ],
            },
        ],
        "labels": labels,
    }
    return JsonResponse(response)


@login_required
def dashboard_employee_department(request):
    """
    This method is used to find the count of employees corresponding to the departments
    """
    labels = []
    count = []
    employees = managed_employees(request, Employee.objects.filter(is_active=True))
    departments = Department.objects.all()
    for dept in departments:
        total = employees.filter(employee_work_info__department_id=dept).count()
        if total:
            labels.append(dept.department)
            count.append(total)
    response = {
        "dataSet": [{"label": "Department", "data": count}],
        "labels": labels,
        "message": _("No Data Found..."),
    }
    return JsonResponse(response)


@login_required
def widget_filter(request):
    """
    The ids of the employees that match the filter, for the employee picker.
    Only of employees the caller may list.
    """
    cleaned_get = request.GET.copy()
    for key in list(cleaned_get.keys()):
        # Remove keys with only empty string values
        if all(not v.strip() for v in cleaned_get.getlist(key)):
            del cleaned_get[key]
    employees = directory_employees(request, Employee.objects.all())
    ids = EmployeeFilter(data=cleaned_get, queryset=employees).qs.values_list(
        "id", flat=True
    )
    return JsonResponse({"ids": list(ids)})


@login_required
def employee_select(request):
    """
    This method is used to return all the id of the employees to select the employee row
    """
    page_number = request.GET.get("page")
    employees = directory_employees(request, Employee.objects.all())
    if page_number == "all":
        employees = employees.filter(is_active=True)

    employee_ids = [str(emp.id) for emp in employees]
    total_count = employees.count()

    context = {"employee_ids": employee_ids, "total_count": total_count}

    return JsonResponse(context, safe=False)


@login_required
@manager_can_enter("employee.view_employee")
def employee_select_filter(request):
    """
    This method is used to return all the ids of the filtered employees
    """
    page_number = request.GET.get("page")
    if page_number == "all":
        employee_filter = EmployeeFilter(
            request.GET, queryset=Employee.objects.filter()
        )

        filtered_employees = filtersubordinatesemployeemodel(
            request=request, queryset=employee_filter.qs, perm="employee.view_employee"
        )
        employee_ids = [str(emp.id) for emp in filtered_employees]
        total_count = filtered_employees.count()

        context = {"employee_ids": employee_ids, "total_count": total_count}

        return JsonResponse(context)
    else:
        return JsonResponse({"error": _("Invalid page number")}, status=400)


@login_required
@hx_request_required
@scoped_manager_can_enter("employee.view_employeenote", Employee)
def note_tab(request, pk):
    """
    This function is used to view note tab of an employee in employee individual
    & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return note-tab template

    """
    employee_obj = Employee.objects.filter(id=pk).first()
    if not employee_obj:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    notes = EmployeeNote.objects.filter(employee_id=pk).order_by("-id")
    notes = HorillaPaginator(notes, 10).get_page(request.GET.get("page"))

    return render(
        request,
        "tabs/main_note_tab.html",
        {"employee": employee_obj, "notes": notes},
    )


def _work_info_history(request, pk):
    """
    The employee and the work-information history the user may see of them
    (horilla_views.history_access), or a no-permission response.
    """
    from horilla.methods import handle_no_permission
    from horilla_views.history_access import NO_SALARY, history_scope, without_salary

    employee_obj = Employee.objects.filter(id=pk).first()
    if not employee_obj:
        messages.error(request, _("Employee not found."))
        return None, None, HorillaRedirect(request)
    scope = history_scope(request.user, employee_obj, EmployeeWorkInformation)
    if scope is None:
        return None, None, handle_no_permission(request)
    work_info = getattr(employee_obj, "employee_work_info", None)
    tracking = work_info.tracking() if work_info else []
    if scope == NO_SALARY:
        tracking = without_salary(tracking)
    return employee_obj, tracking, None


@login_required
def history_tab(request, pk):
    """
    Activity-history tab for employee profile / individual view.
    Renders the shared activity-history feed from work-information tracking.
    """
    employee_obj, tracking, refused = _work_info_history(request, pk)
    if refused:
        return refused
    return render(
        request,
        "tabs/history.html",
        {"employee": employee_obj, "history_tracking": tracking},
    )


@login_required
@hx_request_required
def employee_history_sidebar(request, pk):
    """
    Same activity-history feed as the profile page's History tab, wrapped
    with the #historySidebar's own header chrome (close chevron + title) --
    for opening it directly from the employee list's History column, the
    same way HorillaModel-based lists open their auto-added History column
    (see generic/history_col.html / horilla_history_view.html).
    """
    employee_obj, tracking, refused = _work_info_history(request, pk)
    if refused:
        return refused
    return render(
        request,
        "employee/history_sidebar.html",
        {"employee": employee_obj, "history_tracking": tracking},
    )


@login_required
@hx_request_required
@manager_can_enter(perm="employee.add_employeenote")
def add_note(request, emp_id=None):
    """
    Handles the addition of a note to a specific employee, including file attachments.
    Saves the note and redirects to the employee's note tab upon successful submission.
    """

    employee_obj = Employee.objects.filter(id=emp_id).first()
    if not employee_obj:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    if not employees_in_scope(request, [emp_id], "employee.add_employeenote"):
        return handle_no_permission(request)

    form = EmployeeNoteForm(initial={"employee_id": emp_id})
    if request.method == "POST":
        form = EmployeeNoteForm(
            request.POST,
            request.FILES,
        )

        if form.is_valid():
            note, attachment_ids = form.save(commit=False)
            note.employee_id = employee_obj
            note.updated_by = request.user.employee_get
            note.save()
            note.note_files.set(attachment_ids)
            messages.success(request, _("Note added successfully.."))
            return redirect(f"/employee/note-tab/{emp_id}")

    return render(
        request,
        "tabs/add_note.html",
        {
            "employee": employee_obj,
            "form": form,
        },
    )


@login_required
@manager_can_enter(perm="employee.change_employeenote")
def employee_note_update(request, note_id):
    """
    This method is used to update the note
    Args:
        id : stage note instance id
    """

    note = EmployeeNote.find(note_id)
    if not note:
        return HorillaRedirect(
            request, message=_("No Employee Note found matching the query.")
        )
    if not employees_in_scope(
        request, [note.employee_id_id], "employee.change_employeenote"
    ):
        return handle_no_permission(request)

    form = EmployeeNoteForm(instance=note)
    if request.POST:
        form = EmployeeNoteForm(request.POST, instance=note)
        if form.is_valid():
            form.save()
            messages.success(request, _("Note updated successfully..."))
            response = render(
                request,
                "tabs/update_note.html",
                {"form": form},
            )
            return HorillaRedirect(request)
    return render(
        request,
        "tabs/update_note.html",
        {
            "form": form,
        },
    )


@require_POST
@login_required
@manager_can_enter(perm="employee.delete_employeenote")
def employee_note_delete(request, note_id):
    """
    This method is used to delete the note
    Args:
        id : stage note instance id
    """

    note = EmployeeNote.find(note_id)
    if not note:
        return HorillaRedirect(
            request, message=_("No Employee Note found matching the query.")
        )
    if not employees_in_scope(
        request, [note.employee_id_id], "employee.delete_employeenote"
    ):
        return handle_no_permission(request)

    emp_id = note.employee_id.id
    note.delete()
    messages.success(request, _("Note deleted successfully."))
    return redirect(f"/employee/note-tab/{emp_id}")


@login_required
@hx_request_required
@manager_can_enter(perm="employee.add_notefiles")
def add_more_employee_files(request, note_id):
    """
    This method is used to Add more files to the Employee note.
    Args:
        id : stage note instance id
    """
    note = EmployeeNote.objects.filter(id=note_id).first()
    if not note:
        messages.error(request, _("Note not found."))
        return HorillaRedirect(request)
    if not employees_in_scope(request, [note.employee_id_id], "employee.add_notefiles"):
        return handle_no_permission(request)
    employee_id = note.employee_id.id

    if request.method == "POST":
        files = request.FILES.getlist("files")

        for file in files:
            ext = os.path.splitext(file.name)[1].lower()

            # Block dangerous file types
            if ext in BLOCKED_EXTENSIONS:
                messages.error(
                    request,
                    _("File type %(ext)s is not allowed for security reasons.")
                    % {"ext": ext},
                )
                continue  # skip this file

            instance = NoteFiles.objects.create(files=file)
            note.note_files.add(instance.id)
    return redirect(f"/employee/note-tab/{employee_id}")


@require_POST
@login_required
@hx_request_required
@manager_can_enter(perm="employee.delete_notefiles")
def delete_employee_note_file(request, note_file_id):
    """
    This method is used to delete the stage note file
    Args:
        id : stage file instance id
    """
    file = NoteFiles.objects.filter(id=note_file_id).first()
    if file:
        # A file belongs to a note about an employee; that employee must be in
        # the caller's scope. A file on no note needs the permission.
        note = EmployeeNote.objects.filter(note_files=file).first()
        owner = note.employee_id_id if note else None
        if not employees_in_scope(request, [owner], "employee.delete_notefiles"):
            return handle_no_permission(request)
        file.delete()
    return HttpResponse()


def _bonus_points_context(employee_obj, page_number):
    """
    Builds the {"points", "activity_list"} context shared by the Bonus Points
    tab's full render and its paginated "Points History" partial.
    """
    try:
        points = BonusPoint.objects.get(employee_id=employee_obj.id)
        if apps.is_installed("payroll"):
            Reimbursement = get_horilla_model_class(
                app_label="payroll", model="reimbursement"
            )
            requested_bonus_points = Reimbursement.objects.filter(
                employee_id=employee_obj.id,
                type="bonus_encashment",
                status="requested",
            )
        else:
            requested_bonus_points = QuerySet().none()
        trackings = points.tracking()
        activity_list = []
        for history in trackings:
            activity_list.append(
                {
                    "type": history["type"],
                    "date": history["pair"][0].history_date,
                    "points": history["pair"][0].points - history["pair"][1].points,
                    "user": getattr(
                        HorillaUser.objects.filter(
                            id=history["pair"][0].history_user_id
                        ).first(),
                        "employee_get",
                        None,
                    ),
                    "reason": history["pair"][0].reason,
                }
            )
        for requested in requested_bonus_points:
            activity_list.append(
                {
                    "type": "requested",
                    "date": requested.created_at,
                    "points": requested.bonus_to_encash,
                    "user": employee_obj.employee_user_id,
                    "reason": "Redeemed points",
                }
            )
        activity_list = sorted(activity_list, key=lambda x: x["date"], reverse=True)
        return {
            "points": points,
            "activity_list": paginator_qry(activity_list, page_number),
        }
    except ObjectDoesNotExist:
        return {
            "points": None,
            "activity_list": paginator_qry([], page_number),
        }


@login_required
@hx_request_required
@owner_can_enter("employee.view_bonuspoint", Employee)
def bonus_points_tab(request, pk):
    """
    This function is used to view Bonus Points tab of an employee in employee individual
    & profile view.

    Parameters:
    request (HttpRequest): The HTTP request object.
    emp_id (int): The id of the employee.

    Returns: return bonus_points template

    """
    employee_obj = Employee.objects.filter(id=pk).first()
    if not employee_obj:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    context = {
        "employee": employee_obj,
        **_bonus_points_context(employee_obj, request.GET.get("page")),
    }
    return render(
        request,
        "tabs/bonus_points.html",
        context,
    )


@login_required
@hx_request_required
@owner_can_enter("employee.view_bonuspoint", Employee)
def bonus_points_history_tab(request, pk):
    """
    Returns just the "Points History" card of the Bonus Points tab, used by
    its pagination controls so only that card is swapped, not the whole tab.

    Parameters:
    request (HttpRequest): The HTTP request object.
    pk (int): The id of the employee.

    Returns: return bonus_points_history template

    """
    employee_obj = Employee.objects.filter(id=pk).first()
    if not employee_obj:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    context = {
        "employee": employee_obj,
        **_bonus_points_context(employee_obj, request.GET.get("page")),
    }
    return render(
        request,
        "tabs/bonus_points_history.html",
        context,
    )


@login_required
@own_write_rule("the permission or the reporting manager")
def add_bonus_points(request, emp_id):
    """
    This function is used to add bonus points to an employee

    Args:
        request (HttpRequest): The HTTP request object.
        emp_id (int): The id of the employee.

    Returns: returns add_points form
    """
    from base.methods import check_manager

    # The permission, or being this employee's reporting manager. Managing
    # someone else is not enough, and the employee cannot add their own points.
    employee = Employee.objects.filter(id=emp_id).first()
    if not (
        holds_permission_on(request.user, "employee.add_bonuspoint", employee)
        or (employee and check_manager(request.user.employee_get, employee))
    ):
        return render(request, "no_perm.html")

    bonus_point = BonusPoint.find(emp_id)
    if not bonus_point:
        return HorillaRedirect(
            request, message=_("No Bonus Point found matching the query.")
        )

    form = BonusPointAddForm()
    if request.method == "POST":
        form = BonusPointAddForm(
            request.POST,
            request.FILES,
        )
        if form.is_valid():
            form.save(commit=False)
            bonus_point.points += form.cleaned_data["points"]
            bonus_point.reason = form.cleaned_data["reason"]
            bonus_point.save()
            messages.success(
                request,
                _("Added {} points to the bonus account").format(
                    form.cleaned_data["points"]
                ),
            )
            return HorillaRedirect(request)

    return render(
        request,
        "tabs/forms/add_points.html",
        {
            "form": form,
            "emp_id": emp_id,
        },
    )


@login_required
@owner_can_enter("employee.view_bonuspoint", Employee)
@own_write_rule("own bonus points")
def redeem_points(request, emp_id):
    """
    This function is used to redeem bonus points for an employee

    Args:
        request (HttpRequest): The HTTP request object.
        emp_id (int): The id of the employee.

    Returns: returns redeem_points_form form
    """
    try:
        employee = Employee.objects.get(id=emp_id)
    except Employee.DoesNotExist:
        return HorillaRedirect(
            request, message=_("No Employee found matching the query.")
        )
    # Points are redeemed by the person they belong to, or by somebody who may
    # file claims for others. Seeing the points of a report is not enough.
    if getattr(
        request.user, "employee_get", None
    ) != employee and not holds_permission_on(
        request.user, "payroll.add_reimbursement", employee
    ):
        return handle_no_permission(request)

    avialable_points = 0
    if BonusPoint.objects.filter(employee_id=employee).exists():
        avialable_points = (
            BonusPoint.objects.filter(employee_id=employee).first().points
        )
    form = BonusPointRedeemForm(initial={"points": avialable_points})
    form.instance.employee_id = employee

    amount_for_bonus_point = 0
    if apps.is_installed("payroll"):
        EncashmentGeneralSettings = get_horilla_model_class(
            app_label="payroll", model="encashmentgeneralsettings"
        )
        amount_for_bonus_point = (
            EncashmentGeneralSettings.objects.first().bonus_amount
            if EncashmentGeneralSettings.objects.first()
            else 1
        )
    if request.method == "POST":
        form = BonusPointRedeemForm(request.POST)
        form.instance.employee_id = employee
        if form.is_valid():
            form.save(commit=False)
            points = form.cleaned_data["points"]
            amount = amount_for_bonus_point * points
            if apps.is_installed("payroll"):
                Reimbursement = get_horilla_model_class(
                    app_label="payroll", model="reimbursement"
                )
                Reimbursement.objects.create(
                    title=f"Bonus point Redeem for {employee}",
                    type="bonus_encashment",
                    employee_id=employee,
                    bonus_to_encash=points,
                    amount=amount,
                    description=f"{employee} want to redeem {points} points",
                    allowance_on=date.today(),
                )
            return HorillaRedirect(request)
    return render(
        request,
        "tabs/forms/redeem_points_form.html",
        {
            "form": form,
            "employee": employee,
        },
    )


@login_required
def organisation_chart(request):
    """
    This method is used to view oganisation chart
    """
    selected_company = request.session.get("selected_company")
    if (
        request.GET.get("employee_work_info__company_id") == None
        and selected_company != "all"
    ):
        reporting_managers = Employee.objects.filter(
            is_active=True,
            reporting_manager__isnull=False,
            employee_work_info__company_id=selected_company,
        ).distinct()
    else:
        reporting_managers = Employee.objects.filter(
            is_active=True,
            reporting_manager__isnull=False,
        ).distinct()

    # Iterate through the queryset and add reporting manager id and name to the dictionary
    result_dict = {item.id: item.get_full_name() for item in reporting_managers}

    entered_req_managers = []

    # Helper function to recursively create the hierarchy structure
    def create_hierarchy(manager):
        """
        Hierarchy generator method
        """
        nodes = []
        # check the manager is a reporting manager if yes, store it into entered_req_managers
        if manager.id in result_dict.keys():
            entered_req_managers.append(manager)
        # filter the subordinates
        subordinates = Employee.objects.filter(
            is_active=True, employee_work_info__reporting_manager_id=manager
        ).exclude(id=manager.id)

        # itrating through subordinates
        for employee in subordinates:
            if employee in entered_req_managers:
                continue
            # check the employee is a reporting manager if yes,remove className store
            # it into entered_req_managers
            if employee.id in result_dict.keys():
                nodes.append(
                    {
                        "name": employee.get_full_name(),
                        "title": getattr(
                            employee.get_job_position(), "job_position", _("Not set")
                        ),
                        "children": create_hierarchy(employee),
                    }
                )
                entered_req_managers.append(employee)

            else:
                nodes.append(
                    {
                        "name": employee.get_full_name(),
                        "title": getattr(
                            employee.get_job_position(), "job_position", _("Not set")
                        ),
                        "className": "middle-level",
                        "children": create_hierarchy(employee),
                    }
                )
        return nodes

    selected_company = request.session.get("selected_company")
    if (
        request.GET.get("employee_work_info__company_id") == None
        and selected_company != "all"
    ):
        reporting_managers = Employee.objects.filter(
            is_active=True,
            reporting_manager__isnull=False,
            employee_work_info__company_id=selected_company,
        ).distinct()
    else:
        reporting_managers = Employee.objects.filter(
            is_active=True, reporting_manager__isnull=False
        ).distinct()

    manager = request.user.employee_get

    def top_of_chain(employee):
        """Walk up the reporting chain, staying inside the employee's company.

        The chart is company-scoped everywhere else in this view, so the walk
        stops at a company boundary: without that, an employee of one company
        who reports into another would be re-rooted onto that other company's
        tree and shown staff they cannot otherwise see.

        One query per hop, each pulling the next manager and their work info,
        and a hard depth cap so a pathological chain cannot dominate the view.
        """
        max_depth = 30
        start_company_id = getattr(
            getattr(employee, "employee_work_info", None), "company_id_id", None
        )
        seen = {employee.id}
        for _ in range(max_depth):
            work_info = (
                EmployeeWorkInformation.objects.filter(employee_id=employee)
                .select_related(
                    "reporting_manager_id",
                    "reporting_manager_id__employee_work_info",
                )
                .first()
            )
            above = getattr(work_info, "reporting_manager_id", None)
            # Bad data can point a chain back at itself; stop rather than spin.
            if above is None or not above.is_active or above.id in seen:
                return employee
            above_company_id = getattr(
                getattr(above, "employee_work_info", None), "company_id_id", None
            )
            if above_company_id != start_company_id:
                return employee
            seen.add(above.id)
            employee = above
        return employee

    # Rooting the chart at the logged-in employee gives anyone with no
    # subordinates a chart of exactly one node - themselves - which reads as a
    # chart that failed to load. Root at the top of their reporting chain
    # instead, so the chart shows the organisation they sit in. The dropdown and
    # the POST branch below still re-root it wherever the user wants.
    has_subordinates = (
        Employee.objects.filter(
            is_active=True, employee_work_info__reporting_manager_id=manager
        )
        .exclude(id=manager.id)
        .exists()
    )
    if not has_subordinates:
        manager = top_of_chain(manager)

    if len(reporting_managers) == 0:
        new_dict = {}
    else:
        new_dict = {reporting_managers[0].id: _("My view"), **result_dict}
    # POST method is used to change the reporting manager
    if request.method == "POST":
        if request.POST.get("manager_id"):
            manager_id = int(request.POST.get("manager_id"))
            manager = Employee.objects.get(id=manager_id)
        node = {
            "name": manager.get_full_name(),
            "title": getattr(manager.get_job_position(), "job_position", _("Not set")),
            "children": create_hierarchy(manager),
        }
        context = {"act_datasource": node}
        return render(request, "organisation_chart/chart.html", context=context)

    node = {
        "name": manager.get_full_name(),
        "title": getattr(manager.get_job_position(), "job_position", _("Not set")),
        "children": create_hierarchy(manager),
    }

    context = {
        "act_datasource": node,
        "reporting_manager_dict": new_dict,
        "act_manager_id": manager.id,
    }
    return render(request, "organisation_chart/org_chart.html", context=context)


@login_required
@hx_request_required
@permission_required("payroll.add_encashmentgeneralsettings")
@shared_setting
def encashment_condition_create(request):
    """
    Handle the creation and updating of encashment general settings.
    """
    if apps.is_installed("payroll"):
        from payroll.forms.forms import EncashmentGeneralSettingsForm

        EncashmentGeneralSettings = get_horilla_model_class(
            app_label="payroll", model="encashmentgeneralsettings"
        )
        instance = (
            EncashmentGeneralSettings.objects.first()
            if apps.is_installed("payroll")
            else QuerySet().none()
        )

        if request.method == "POST":
            encashment_form = EncashmentGeneralSettingsForm(
                request.POST, instance=instance
            )
            if encashment_form.is_valid():
                encashment_form.save()
                messages.success(request, _("Settings updated."))
                if request.headers.get("HX-Request"):
                    return HttpResponse("")
                return HorillaRedirect(request)
        else:
            encashment_form = EncashmentGeneralSettingsForm(instance=instance)

        return render(
            request,
            "settings/encashment_settings.html",
            {"encashment_form": encashment_form},
        )

    messages.warning(request, _("Payroll app not installed"))
    if request.headers.get("HX-Request"):
        return HttpResponse("", status=400)
    return HorillaRedirect(request)


@require_POST
@login_required
@hx_request_required
@permission_required("payroll.change_encashmentgeneralsettings")
@shared_setting
def toggle_leave_encashment(request):
    """
    Enable/disable the Leave Encashment section on its own -- kept separate
    from the redeem-unit form so toggling visibility doesn't depend on (or
    interfere with) saving the bonus/leave unit amounts.
    """
    if not apps.is_installed("payroll"):
        return HttpResponse("", status=400)

    EncashmentGeneralSettings = get_horilla_model_class(
        app_label="payroll", model="encashmentgeneralsettings"
    )
    instance = EncashmentGeneralSettings.objects.first()
    if not instance:
        instance = EncashmentGeneralSettings()
    instance.leave_encashment_enabled = (
        request.POST.get("leave_encashment_enabled") == "on"
    )
    instance.save()
    if instance.leave_encashment_enabled:
        messages.success(request, _("Leave Encashment is enabled successfully!"))
    else:
        messages.success(request, _("Leave Encashment is disabled successfully!"))
    return HttpResponse("")


@require_POST
@login_required
@hx_request_required
@permission_required("payroll.change_encashmentgeneralsettings")
@shared_setting
def toggle_encashment_apply_to_all(request):
    """
    "Apply to all employees" on its own -- an instant toggle like the
    enable/disable one above, instead of requiring the Employees/Department/
    Job Position form's Save button.
    """
    if not apps.is_installed("payroll"):
        return HttpResponse("", status=400)

    EncashmentGeneralSettings = get_horilla_model_class(
        app_label="payroll", model="encashmentgeneralsettings"
    )
    instance = EncashmentGeneralSettings.objects.first()
    if not instance:
        instance = EncashmentGeneralSettings()
    instance.is_applicable_to_all = request.POST.get("is_applicable_to_all") == "on"
    instance.save()
    if instance.is_applicable_to_all:
        messages.success(request, _("Leave Encashment now applies to all employees."))
    else:
        messages.success(
            request,
            _("Leave Encashment now applies only to the selected employees."),
        )
    return HttpResponse("")


@login_required
@hx_request_required
@permission_required("payroll.change_encashmentgeneralsettings")
@shared_setting
def encashment_eligibility_settings(request):
    """
    Who Leave Encashment applies to -- saved on its own, separate from both
    the redeem-unit amounts form and the enable/disable toggle.
    """
    if not apps.is_installed("payroll"):
        return HttpResponse("", status=400)

    from payroll.forms.forms import EncashmentEligibilityForm

    EncashmentGeneralSettings = get_horilla_model_class(
        app_label="payroll", model="encashmentgeneralsettings"
    )
    instance = EncashmentGeneralSettings.objects.first()
    if not instance:
        instance = EncashmentGeneralSettings.objects.create()

    if request.method == "POST":
        eligibility_form = EncashmentEligibilityForm(request.POST, instance=instance)
        if eligibility_form.is_valid():
            eligibility_form.save()
            messages.success(request, _("Leave Encashment eligibility updated."))
            eligibility_form = EncashmentEligibilityForm(instance=instance)
    else:
        eligibility_form = EncashmentEligibilityForm(instance=instance)

    return render(
        request,
        "settings/encashment_eligibility.html",
        {"eligibility_form": eligibility_form},
    )


@login_required
@permission_required("employee.add_employeegeneralsetting")
@company_setting
def initial_prefix(request):
    """
    This method is used to set the initial prefix using a form.
    """
    tracking_company = get_session_company(request)
    instance, _created = EmployeeGeneralSetting.objects.get_or_create(
        company_id=tracking_company
    )

    if request.method == "POST":
        form = EmployeeGeneralSettingPrefixForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
            messages.success(request, _("Initial prefix updated successfully."))
            if request.headers.get("HX-Request"):
                return HttpResponse("")
            return HorillaRedirect(request)
        else:
            messages.error(request, _("There was an error updating the prefix."))
    else:
        form = EmployeeGeneralSettingPrefixForm(instance=instance)

    if request.headers.get("HX-Request"):
        return HttpResponse("", status=400)
    return HorillaRedirect(request)


@login_required
@hx_request_required
@manager_can_enter("employee.view_employee")
def first_last_badge(request):
    """
    This method is used to return the first last badge ids in grouped and ordere
    """
    badge_ids = get_ordered_badge_ids()

    return render(
        request,
        "employee_personal_info/first_last_badge.html",
        {"badge_ids": badge_ids},
    )


@login_required
@hx_request_required
@manager_can_enter("employee.view_employee")
def employee_get_mail_log(request, pk=None):
    """
    This method is used to track mails sent along with the status
    """
    employee = None
    if pk:
        employee = filtersubordinatesemployeemodel(
            request, Employee.objects.filter(id=pk), "employee.view_employee"
        ).first()
    if not employee:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    tracked_mails = EmailLog.rows_of(
        employee,
        by_address=holds_permission_on(
            request.user, "employee.view_employee", employee
        ),
    ).order_by("-created_at")
    return render(request, "tabs/mail_log.html", {"tracked_mails": tracked_mails})


@login_required
def get_job_positions(request):
    department_id = request.GET.get("department_id")
    job_positions = (
        JobPosition.objects.filter(department_id=department_id).values_list(
            "id", "job_position"
        )
        if department_id
        else []
    )
    job_id = (
        request.GET.get("job_id") or job_positions.first()[0] if job_positions else None
    )

    job_roles = (
        JobRole.objects.filter(job_position_id=job_id).values_list("id", "job_role")
        if job_id
        else []
    )
    return JsonResponse(
        {"job_positions": dict(job_positions), "job_roles": dict(job_roles)}
    )


@login_required
@hx_request_required
def get_job_positions_hx(request):
    department_id = request.GET.get("department_id")
    job_position_id = request.GET.get("job_position_id")
    form = EmployeeWorkInformationUpdateForm()
    if department_id:
        job_positions = JobPosition.objects.filter(department_id=department_id)
        form.fields["job_position_id"].queryset = job_positions
        if job_position_id:
            form.fields["job_position_id"].initial = job_position_id
        else:
            form.fields["job_position_id"].initial = (
                form.fields["job_position_id"].queryset.first().id
            )

    job_position_field_html = render_to_string(
        "cbv/dashboard/job_position_field.html",
        {
            "form": form,
            "field_name": "job_position_id",
            "field": form.fields["job_position_id"],
        },
    )
    return HttpResponse(job_position_field_html)


@login_required
def get_job_roles(request):
    """
    Retrieve job roles associated with a specific job position.

    This view function extracts the job_id from the GET request, queries the
    JobRole model for job roles that match the provided job_position_id, and
    returns the results as a JSON response.
    """

    job_position_id = request.GET.get("job_position_id")
    job_position = JobPosition.objects.filter(id=job_position_id).first()
    department = job_position.department_id if job_position else None
    job_roles = (
        JobRole.objects.filter(job_position_id=job_position_id).values_list(
            "id", "job_role"
        )
        if job_position
        else []
    )
    all_departments = Department.objects.values_list("id", "department")
    return JsonResponse(
        {
            "department_id": department.id if department else None,
            "department_name": department.department if department else None,
            "job_roles": dict(job_roles),
            "departments": dict(all_departments),
        }
    )


@login_required
def get_position_department(request):
    """
    Retrieve job position and department associated with a specific job roles.

    This view function extracts the job_id from the GET request, queries the
    JobRole model for job roles that match the provided job_position_id, and
    returns the results as a JSON response.
    """

    job_role_id = request.GET.get("job_role_id")
    job_role = JobRole.objects.filter(id=job_role_id).first()
    job_position = job_role.job_position_id if job_role else None
    department = job_role.job_position_id.department_id if job_role else None

    all_departments = Department.objects.values_list("id", "department")
    all_job_position = (
        JobPosition.objects.filter(department_id=department.id).values_list(
            "id", "job_position"
        )
        if department
        else []
    )
    return JsonResponse(
        {
            "job_position_id": job_position.id if job_position else None,
            "job_position_name": job_position.job_position if job_position else None,
            "job_positions": dict(all_job_position),
            "departments": dict(all_departments),
            "department_id": department.id if department else None,
            "department_name": department.department if department else None,
        }
    )


@login_required
@hx_request_required
def get_job_roles_hx(request):
    """
    Retrieve job roles associated with a specific job position.

    This view function extracts the job_id from the GET request, queries the
    JobRole model for job roles that match the provided job_position_id, and
    returns the results as a JSON response.
    """
    job_position_id = request.GET.get("job_position_id")
    job_role_id = request.GET.get("job_role_id")
    form = EmployeeWorkInformationUpdateForm()
    if job_position_id:
        job_role = JobRole.objects.filter(job_position_id=job_position_id)
        form.fields["job_role_id"].queryset = job_role
        if job_role_id:
            form.fields["job_role_id"].initial = job_role_id
    job_role_field_html = render_to_string(
        "cbv/dashboard/job_role_field.html",
        {
            "form": form,
            "field_name": "job_role_id",
            "field": form.fields["job_role_id"],
        },
    )
    return HttpResponse(job_role_field_html)


@login_required
@permission_required("employee.view_employeetag")
def employee_tag_view(request):
    """
    This method is used to Employee tags
    """
    employeetags = EmployeeTag.objects.all()
    return render(
        request,
        "base/tags/employee_tags.html",
        {"employeetags": employeetags},
    )


@login_required
@hx_request_required
@permission_required("employee.add_employeetag")
def employee_tag_create(request):
    """
    This method renders form and template to create Ticket type
    """
    form = EmployeeTagForm()
    if request.method == "POST":
        form = EmployeeTagForm(request.POST)
        if form.is_valid():
            form.save()
            form = EmployeeTagForm()
            messages.success(request, _("Tag has been created successfully!"))
    return render(
        request,
        "base/employee_tag/employee_tag_form.html",
        {
            "form": form,
        },
    )


@login_required
@hx_request_required
@permission_required("employee.add_employeetag")
def employee_tag_update(request, tag_id):
    """
    This method renders form and template to create Ticket type
    """
    tag = EmployeeTag.objects.filter(id=tag_id).first()
    if not tag:
        messages.error(request, _("Tag not found."))
        return HorillaRedirect(request)
    form = EmployeeTagForm(instance=tag)
    if request.method == "POST":
        form = EmployeeTagForm(request.POST, instance=tag)
        if form.is_valid():
            form.save()
            form = EmployeeTagForm()
            messages.success(request, _("Tag has been updated successfully!"))
            return HorillaRedirect(request)
    return render(
        request,
        "base/employee_tag/employee_tag_form.html",
        {"form": form, "tag_id": tag_id},
    )
