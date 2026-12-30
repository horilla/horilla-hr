import calendar
import datetime
import json
import logging
from collections import defaultdict
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
from django.contrib import messages
from django.core import serializers
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop
from django.views.decorators.http import require_http_methods, require_POST

from base.auth_backends import company_scoped_active, get_allowed_company_ids
from base.import_template_data import import_template_frame, write_import_xlsx
from base.methods import (
    filtersubordinates,
    get_key_instances,
    get_pagination,
    get_session_company,
    has_export_access,
    parse_id_list,
    parse_sequence_map,
)
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.decorators import hx_request_required, login_required, permission_required
from horilla.error_sheets import generate_error_report
from horilla.export_safety import safe_frame
from horilla.http import HorillaRedirect
from horilla.http.response import with_bulk_result
from horilla.http.values import request_values
from horilla.methods import handle_no_permission
from horilla.upload_limits import UploadRefused, read_sheet
from horilla.write_rules import own_write_rule
from notifications.signals import notify
from project.methods import (
    can_change_task,
    can_change_timesheet,
    can_delete_task,
    can_delete_timesheet,
    can_log_time,
    can_manage_project_content,
    can_update_task_progress,
    can_view_employee_timesheets,
    can_view_task,
    can_view_timesheet,
    generate_colors,
    paginator_qry,
    strtime_seconds,
    time_sheet_update_permissions,
    visible_projects,
    visible_tasks,
)

from .decorator import *
from .filters import ProjectFilter, TaskAllFilter, TaskFilter, TimeSheetFilter
from .forms import *
from .methods import (
    is_project_manager_or_super_user,
    is_projectmanager_or_member_or_perms,
    process_project_records,
    project_import_error_template,
    valid_project_import_headers,
)
from .models import *

logger = logging.getLogger(__name__)

# Create your views here.
# Dash board view


@login_required
def dashboard_view(request):
    """
    Dashboard view of project
    Returns:
        it will redirect to dashboard.
    """

    # Get the current date
    today = datetime.date.today()
    # Find the last day of the current month
    last_day = calendar.monthrange(today.year, today.month)[1]
    # Construct the last date of the current month
    last_date = datetime.date(today.year, today.month, last_day)

    total_projects = Project.objects.all().count()
    new_projects = Project.objects.filter(status="new").count()
    projects_in_progress = Project.objects.filter(status="in_progress").count()
    date_range = {"end_till": last_date}
    projects_due_in_this_month = ProjectFilter(date_range).qs
    unexpired_project = []
    for project in projects_due_in_this_month:
        if project.status != "expired":
            unexpired_project.append(project)

    context = {
        "total_projects": total_projects,
        "new_projects": new_projects,
        "projects_in_progress": projects_in_progress,
        "unexpired_project": unexpired_project,
    }
    return render(request, "dashboard/project_dashboard.html", context=context)


@login_required
def project_status_chart(request):
    """
    This method is used generate project dataset for the dashboard
    """
    projects = visible_projects(request.user)
    initial_data = []
    data_set = []
    choices = Project.PROJECT_STATUS
    labels = [type[1] for type in choices]
    for label in choices:
        initial_data.append(
            {
                "label": label[1],
                "data": [],
            }
        )

    for status in choices:
        count = projects.filter(status=status[0]).count()
        data = []
        for index, label in enumerate(initial_data):
            if status[1] == initial_data[index]["label"]:
                data.append(count)
            else:
                data.append(0)
        data_set.append(
            {
                "label": status[1],
                "data": data,
            }
        )
    return JsonResponse({"dataSet": data_set, "labels": labels})


@login_required
def task_status_chart(request):
    """
    This method is used generate project dataset for the dashboard
    """
    tasks = visible_tasks(request.user)
    initial_data = []
    data_set = []
    choices = Task.TASK_STATUS
    labels = [type[1] for type in choices]
    for label in choices:
        initial_data.append(
            {
                "label": label[1],
                "data": [],
            }
        )
    # for status in choices:
    #    count = Project.objects.filter(status=status[0]).count()

    for status in choices:
        count = tasks.filter(status=status[0]).count()
        data = []
        for index, label in enumerate(initial_data):
            if status[1] == initial_data[index]["label"]:
                data.append(count)
            else:
                data.append(0)
        data_set.append(
            {
                "label": status[1],
                "data": data,
            }
        )
    return JsonResponse({"dataSet": data_set, "labels": labels})


@login_required
def project_detailed_view(request, project_id):
    project = Project.objects.get(id=project_id)
    task_count = project.task_set.count()
    context = {
        "project": project,
        "task_count": task_count,
    }
    return render(request, "dashboard/project_details.html", context=context)


# Project views


@login_required
@is_projectmanager_or_member_or_perms(perm="project.view_project")
def project_view(request):
    """
    Overall view of project, the default view
    """
    form = ProjectFilter()
    view_type = "card"
    if request.GET.get("view") == "list":
        view_type = "list"
    projects = Project.objects.all()
    if request.GET.get("search") is not None:
        projects = ProjectFilter(request.GET).qs
    previous_data = request.environ["QUERY_STRING"]
    page_number = request.GET.get("page")
    context = {
        "view_type": view_type,
        "projects": paginator_qry(projects, page_number),
        "pd": previous_data,
        "f": form,
    }
    return render(request, "project/new/overall.html", context)


@permission_required(perm="project.add_project")
@login_required
def create_project(request):
    """
    For creating new project
    """
    form = ProjectForm()
    if request.method == "POST":
        form = ProjectForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, _("New project created"))
            response = render(
                request,
                "project/new/forms/project_creation.html",
                context={"form": form},
            )
            return HorillaRedirect(request)
    return render(
        request, "project/new/forms/project_creation.html", context={"form": form}
    )


@login_required
@project_update_permission()
def project_update(request, project_id):
    """
    Update an existing project.

    Args:
        request: The HTTP request object.
        project_id: The ID of the project to update.

    Returns:
        If the request method is POST and the form is valid, redirects to the project overall view.
        Otherwise, renders the project update form.

    """
    project = Project.objects.get(id=project_id)
    project_form = ProjectForm(instance=project)
    if request.method == "POST":
        project_form = ProjectForm(request.POST, request.FILES, instance=project)
        if project_form.is_valid():
            project_form.save()
            messages.success(request, _("Project updated"))
            response = render(
                request,
                "project/new/forms/project_update.html",
                {"form": project_form, "project_id": project_id},
            )
            return HorillaRedirect(request)
    return render(
        request,
        "project/new/forms/project_update.html",
        {"form": project_form, "project_id": project_id},
    )


@require_POST
@login_required
@project_update_permission()
def change_project_status(request, project_id):
    """
    HTMX function to update the status of a project.
    Args:
    - project_id: ID of the Project object.
    """
    status = request.POST.get("status")
    try:
        project = get_object_or_404(Project, id=project_id)
        if status:
            if project.status != status:
                project.status = status
                project.save()
                messages.success(
                    request,
                    _(f"{project} status updated to {project.get_status_display()}."),
                )
                # Notify all project managers and task managers/members
                employees = project.managers.all()
                for task in project.task_set.all():
                    employees = (
                        employees | task.task_managers.all() | task.task_members.all()
                    )
                employees = employees.distinct()
                for employee in employees:
                    try:
                        notify.send(
                            request.user.employee_get,
                            recipient=employee.employee_user_id,
                            verb=gettext_noop(
                                "The status of the project '%(project)s' has been changed to %(get_status_display)s."
                            ),
                            verb_params={
                                "project": str(project),
                                "get_status_display": str(project.get_status_display()),
                            },
                            redirect=reverse(
                                "task-view",
                                kwargs={"project_id": project.id},
                            ),
                        )
                    except Exception as e:
                        logger.error(e)
            else:
                messages.info(
                    request,
                    _(
                        f"{project} status is already set to {project.get_status_display()}."
                    ),
                )
        else:
            messages.error(request, _("Invalid status or missing data."))

    except Http404:
        messages.error(request, _("The specified project does not exist."))
    return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")


@require_POST
@login_required
@project_delete_permission()
def project_delete(request, project_id):
    """
    For deleting existing project
    """
    view_type = request_values(request).get("view")
    project_view_url = reverse("project-view")
    redirected_url = f"{project_view_url}?view={view_type}"
    Project.objects.get(id=project_id).delete()
    if request.headers.get("HX-Request"):
        return HttpResponse(
            "<script>$('#applyFilter').click();$('#reloadMessagesButton').click();</script>"
        )
    return redirect(redirected_url)


@login_required
@hx_request_required
def project_filter(request):
    """
    For filtering projects
    """
    projects = ProjectFilter(request.GET, queryset=visible_projects(request.user)).qs
    templete = "project/new/project_kanban_view.html"
    if request.GET.get("view") == "list":
        templete = "project/new/project_list_view.html"
    previous_data = request.environ["QUERY_STRING"]
    page_number = request.GET.get("page")
    filter_obj = projects
    data_dict = parse_qs(previous_data)
    get_key_instances(Project, data_dict)
    context = {
        "projects": paginator_qry(projects, page_number),
        "pd": previous_data,
        "f": filter_obj,
        "filter_dict": data_dict,
    }
    return render(request, templete, context)


def convert_nan(field, dicts):
    """
    This method is returns None or field value
    """
    field_value = dicts.get(field)
    try:
        float(field_value)
        return None
    except ValueError:
        return field_value


@login_required
@permission_required("project.add_project")
def project_import_template(request):
    """
    Download the project import template.
    """
    data_frame = import_template_frame("project")
    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="project_template.xlsx"'
    write_import_xlsx(data_frame, response)
    return response


@login_required
@hx_request_required
@permission_required("project.add_project")
def project_import(request):
    """
    Import Project instances from a CSV/Excel file (same flow as the employee
    import). GET renders the import modal, POST processes the uploaded file.
    """
    template = "project/project_import.html"
    if request.method == "GET":
        return render(request, template)

    file = request.FILES.get("file")
    if not file:
        return render(request, template, {"error_message": _("No file uploaded.")})
    try:
        extension = file.name.split(".")[-1].lower()
        if extension == "csv":
            data_frame = read_sheet(file, is_csv=True)
        elif extension in ["xls", "xlsx"]:
            data_frame = read_sheet(file, is_csv=False)
        else:
            return render(
                request,
                template,
                {
                    "error_message": _(
                        "Unsupported file format. Please upload a CSV or Excel file."
                    )
                },
            )
        # Files made before the heading was spelled "Manager Badge ID" still import.
        data_frame = data_frame.rename(columns={"Manager Badge id": "Manager Badge ID"})
        valid, error_message = valid_project_import_headers(data_frame)
        if not valid:
            return render(request, template, {"error_message": error_message})

        allowed_ids = None
        if company_scoped_active() and not request.user.is_superuser:
            allowed_ids = set(get_allowed_company_ids(request.user) or [])
        created_count, error_list = process_project_records(
            data_frame.astype(object).replace({np.nan: None}),
            selected_company=get_session_company(request),
            allowed_ids=allowed_ids,
            user=request.user,
        )
    except UploadRefused as refused:
        return render(request, template, {"error_message": str(refused)})
    except Exception as exception:
        logger.error(f"Project import error: {exception}")
        return render(
            request,
            template,
            {
                "error_message": _(
                    "Failed to read file. Please ensure it is a valid CSV or Excel file. : {}"
                ).format(exception)
            },
        )

    path_info = (
        generate_error_report(
            request.user,
            error_list,
            project_import_error_template(),
            "ProjectsImportError.xlsx",
        )
        if error_list
        else None
    )
    messages.success(
        request,
        _("%(created_count)s projects imported.") % {"created_count": created_count},
    )
    result = render_to_string(
        "employee/employee_import_result.html",
        {
            "created_count": created_count,
            "total_count": created_count + len(error_list),
            "error_count": len(error_list),
            "model": _("Projects"),
            "path_info": path_info,
        },
        request,
    )
    result += (
        "<script>$('#objectCreateModalTarget').css('max-width', '440px');</script>"
    )
    return HttpResponse(result)


@login_required
# @permission_required("project.view_project")
@require_http_methods(["POST"])
def project_bulk_export(request):
    """
    This method is used to export bulk of Project instances
    """
    if not has_export_access(request, Project):
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")
    # No selection means "export everything", same convention as every other
    # list view's export flow - this used to hard-block instead of falling
    # back, so selecting nothing was the only way to get a "no rows" error.
    ids = parse_id_list(request.POST.get("ids"))
    projects = visible_projects(request.user)
    if ids:
        projects = projects.filter(pk__in=ids)
    data_list = []
    # Add headers to the worksheet
    headers = [
        "Title",
        "Managers",
        "Status",
        "Start Date",
        "End Date",
        "Description",
    ]

    # Get the list of field names for your model
    for project in projects:
        data = {
            "Title": f"{project.title}",
            # (an employee may have no last name)
            "Managers": ", ".join(
                f"{manager.employee_first_name or ''} {manager.employee_last_name or ''}".strip()
                for manager in project.managers.all()
            ),
            "Status": f"{project.status}",
            "Start Date": f'{project.start_date.strftime("%Y-%m-%d")}',
            "End Date": f'{project.end_date.strftime("%Y-%m-%d") if project.end_date else ""}',
            "Description": f"{project.description}",
        }
        data_list.append(data)
    data_frame = pd.DataFrame(data_list, columns=headers)
    # Export the DataFrame to an Excel file
    response = HttpResponse(content_type="application/ms-excel")
    response["Content-Disposition"] = 'attachment; filename="project details.xlsx"'
    writer = pd.ExcelWriter(response, engine="xlsxwriter")
    # data_frame.to_excel(response, index=False)
    safe_frame(data_frame).to_excel(
        writer,
        sheet_name="Project details",
        index=False,
        startrow=3,
    )
    workbook = writer.book
    worksheet = writer.sheets["Project details"]
    max_columns = len(headers)
    heading_format = workbook.add_format(
        {
            "bg_color": "#ffd0cc",
            "bold": True,
            "align": "center",
            "valign": "vcenter",
            "font_size": 20,
        }
    )
    header_format = workbook.add_format(
        {
            "bg_color": "#EDF1FF",
            "bold": True,
            "text_wrap": True,
            "font_size": 12,
            "align": "center",
            "border": 1,
        }
    )
    worksheet.set_row(0, 30)
    worksheet.merge_range(
        0,
        0,
        0,
        max_columns - 1,
        "Project details ",
        heading_format,
    )
    for col_num, value in enumerate(data_frame.columns.values):
        worksheet.write(3, col_num, value, header_format)
        col_letter = chr(65 + col_num)
        longest = "" if data_frame.empty else data_frame[value].astype(str).max()
        header_width = max(len(value) + 2, len(longest) + 2)
        worksheet.set_column(f"{col_letter}:{col_letter}", header_width)

    # worksheet.set_row(4, 30)

    writer.close()

    return response


@require_POST
@login_required
@hx_request_required
def project_bulk_archive(request):
    try:
        ids = parse_id_list(request.POST.getlist("ids"))
    except Exception:
        messages.error(request, _("Could not retrieve project IDs."))
        return HttpResponse("<script>$('#applyFilter').click();</script>")

    is_active_raw = request_values(request).get("is_active", "").lower()

    if is_active_raw in ["true"]:
        is_active = True
        message = "Un-Archived"
    elif is_active_raw in ["false"]:
        is_active = False
        message = "Archived"
    else:
        messages.error(
            request, _("Invalid value for 'is_active'. Use 'true' or 'false'.")
        )
        return HttpResponse("<script>$('#applyFilter').click();</script>")

    done = failed = 0
    for project_id in ids:
        project = Project.objects.filter(id=project_id).first()
        if project and is_project_manager_or_super_user(request, project):
            project.is_active = is_active
            project.save()
            done += 1
        else:
            failed += 1

    return with_bulk_result(
        HttpResponse("<script>$('#applyFilter').click();</script>"), done, failed
    )


@login_required
@hx_request_required
# @permission_required("project.delete_project")
def project_bulk_delete(request):
    """
    This method deletes a set of Project instances in bulk, after verifying permissions.
    """
    try:
        ids = parse_id_list(request.POST.getlist("ids"))
        if not ids:
            messages.warning(request, _("No project IDs were provided."))
            return HttpResponse("<script>$('#applyFilter').click();</script>")
    except Exception:
        messages.error(request, _("Could not retrieve project IDs."))
        return HttpResponse("<script>$('#applyFilter').click();</script>")

    projects = Project.objects.filter(id__in=ids)
    deletable_projects = []
    skipped = 0

    for project in projects:
        if is_project_manager_or_super_user(request, project):
            deletable_projects.append(project)
        else:
            skipped += 1

    # Delete in bulk
    if deletable_projects:
        # Project.objects.filter(id__in=[p.id for p in deletable_projects]).delete()
        messages.success(
            request,
            _("{count} project(s) deleted successfully.").format(
                count=len(deletable_projects)
            ),
        )

    if skipped:
        messages.warning(
            request,
            _("%(count)s project(s) were not deleted: you do not manage them.")
            % {"count": skipped},
        )

    return HttpResponse("<script>$('#applyFilter').click();</script>")


@require_POST
@login_required
@project_delete_permission()
def project_archive(request, project_id):
    """
    This method is used to archive project instance
    Args:
            project_id : Project instance id
    """
    project = Project.objects.get(id=project_id)
    project.is_active = not project.is_active
    project.save()
    message = _(f"{project} Un-Archived successfully.")
    if not project.is_active:
        message = _(f"{project} Archived successfully.")
    messages.success(request, message)
    if request.headers.get("HX-Request"):
        return HttpResponse(
            "<script>$('#applyFilter').click();$('#reloadMessagesButton').click();</script>"
        )
    return HorillaRedirect(request)


# Task views


def paginate_stage_tasks(request, stages, tasks, order_by, scroll=False):
    """
    Give each stage one page of its tasks as `stage.page_obj`.

    Every stage pages on its own: the page number is read from the
    `stage_page_<stage id>` query parameter, so moving one stage to its next
    page leaves the others where they are. Returns the stages as a list.

    With `scroll` (the card view) pages are loaded as the column is scrolled
    instead: every stage starts at its first page, only the stage named by
    `cards_stage` is asked for a later one, and `stage.next_page_url` is the
    request that fetches the page after it (unset on the last page).
    """
    per_page = get_pagination()
    tasks = tasks.distinct()
    stages = list(stages)
    scrolled_stage = request.GET.get("cards_stage")
    for stage in stages:
        stage_tasks = tasks.filter(stage=stage).order_by(*order_by)
        number = request.GET.get(f"stage_page_{stage.id}")
        if scroll and scrolled_stage != str(stage.id):
            number = 1
        stage.page_obj = Paginator(stage_tasks, per_page).get_page(number)
        stage.next_page_url = None
        if scroll and stage.page_obj.has_next():
            query = request.GET.copy()
            for key in [key for key in query if key.startswith("stage_page_")]:
                del query[key]
            query["view"] = "card"
            query["cards_stage"] = stage.id
            query[f"stage_page_{stage.id}"] = stage.page_obj.next_page_number()
            stage.next_page_url = (
                reverse("task-filter", kwargs={"project_id": stage.project_id})
                + "?"
                + query.urlencode()
            )
    return stages


@login_required
@project_update_permission()
def task_view(request, project_id, **kwargs):
    """
    For showing tasks
    """
    form = TaskAllFilter().form
    for field, value in form.fields.items():
        if form.fields.get(field) and form.fields[field].widget.attrs.get("id"):
            form.fields[field].widget.attrs["class"] = "w-100 oh-select oh-select2"
    view_type = "card"
    project = Project.objects.get(id=project_id)
    stages = ProjectStage.objects.filter(project=project).order_by("sequence")
    tasks = Task.objects.filter(project=project)
    form.fields["stage"].queryset = ProjectStage.objects.filter(project=project.id)
    if request.GET.get("view") == "list":
        view_type = "list"
    stages = paginate_stage_tasks(
        request,
        stages,
        tasks,
        ("-id",) if view_type == "list" else ("sequence", "-id"),
        scroll=view_type != "list",
    )
    context = {
        "view_type": view_type,
        "tasks": tasks,
        "stages": stages,
        "project_id": project_id,
        "project": project,
        "today": datetime.datetime.today().date(),
        "form": form,
    }
    return render(request, "task/new/overall.html", context)


@login_required
@hx_request_required
@own_write_rule("manager of the project")
def quick_create_task(request, stage_id):
    project_stage = ProjectStage.objects.filter(id=stage_id).first()
    if not project_stage:
        return HttpResponse()
    hx_target = request.META.get("HTTP_HX_TARGET")
    if (
        request.user.employee_get in project_stage.project.managers.all()
        or holds_permission_on(request.user, "project.add_task", project_stage.project)
    ):
        form = QuickTaskForm(
            initial={
                "stage": project_stage,
                "project": project_stage.project,
                "end_date": project_stage.project.end_date,
            }
        )
        if request.method == "POST":
            form = QuickTaskForm(request.POST)
            if form.is_valid():
                task = form.save(commit=False)
                # The check above is on the stage in the URL, but the save follows
                # what was posted: refuse a task aimed at another project or stage.
                if task.project_id != project_stage.project_id or (
                    task.stage_id != project_stage.id
                ):
                    return handle_no_permission(request)
                task.save()
                form.save_m2m()
                messages.success(request, _("The task has been created successfully!"))
                return HttpResponse(
                    f"<span hx-get='/project/task-filter/{project_stage.project.id}/?view=card' hx-trigger='load' hx-target='#viewContainer'></span>"
                )
        return render(
            request,
            "task/new/forms/quick_create_task_form.html",
            context={
                "form": form,
                "stage_id": stage_id,
                "project_id": project_stage.project.id,
                "hx_target": hx_target,
            },
        )
    messages.info(request, _("You don't have permission."))
    return HorillaRedirect(request)


@login_required
@own_write_rule("manager of the project")
def create_task(request, stage_id):
    """
    For creating new task in project view
    """
    project_stage = ProjectStage.objects.get(id=stage_id)
    project = project_stage.project
    if request.user.employee_get in project.managers.all() or holds_permission_on(
        request.user, "project.delete_project", project
    ):
        form = TaskForm(initial={"project": project})
        if request.method == "POST":
            form = TaskForm(request.POST, request.FILES)
            if form.is_valid():
                instance = form.save(commit=False)
                instance.stage = project_stage
                instance.save()

                messages.success(request, _("New task created"))
                response = render(
                    request,
                    "task/new/forms/create_task.html",
                    context={"form": form, "stage_id": stage_id},
                )
                return HorillaRedirect(request)
        return render(
            request,
            "task/new/forms/create_task.html",
            context={"form": form, "stage_id": stage_id},
        )
    messages.info(request, _("You don't have permission."))
    return HorillaRedirect(request)


@login_required
@own_write_rule("manager of the project")
def create_task_in_project(request, project_id):
    """
    For creating new task in project view
    """
    project = Project.find(project_id)
    if not project:
        return HorillaRedirect(request, message=_("Project not found"))
    stages = project.project_stages.all()

    # Serialize the queryset to JSON

    serialized_data = serializers.serialize("json", stages)
    if request.user.employee_get in project.managers.all() or holds_permission_on(
        request.user, "project.delete_project", project
    ):
        form = TaskFormCreate(initial={"project": project})
        if request.method == "POST":
            form = TaskFormCreate(request.POST, request.FILES)
            if form.is_valid():
                task = form.save(commit=False)
                if task.project_id != project.pk or (
                    task.stage_id and task.stage.project_id != project.pk
                ):
                    # authorised for the project in the URL, not for another one,
                    # and a stage belongs to exactly one project
                    return handle_no_permission(request)
                task.save()
                form.save_m2m()
                messages.success(request, _("New task created"))
                response = render(
                    request,
                    "task/new/forms/create_task_project.html",
                    context={"form": form, "project_id": project_id},
                )
                return HorillaRedirect(request)
        context = {
            "form": form,
            "project_id": project_id,
            "stages": serialized_data,
        }
        return render(
            request, "task/new/forms/create_task_project.html", context=context
        )
    messages.info(request, _("You don't have permission."))
    return HorillaRedirect(request)


@login_required
@task_update_permission()
def update_task(request, task_id):
    """
    For updating task in project view
    """

    task = Task.objects.get(id=task_id)
    project = task.project
    task_form = TaskForm(instance=task)
    if request.method == "POST":
        task_form = TaskForm(request.POST, request.FILES, instance=task)
        if task_form.is_valid():
            task_form.save()
            messages.success(request, _("Task updated"))
            response = render(
                request,
                "task/new/forms/update_task.html",
                {"form": task_form, "task_id": task_id},
            )
            return HorillaRedirect(request)
    return render(
        request,
        "task/new/forms/update_task.html",
        {
            "form": task_form,
            "task_id": task_id,
        },
    )


@require_POST
@login_required
@task_delete_permission()
def delete_task(request, task_id):
    """
    For delete task
    """
    view_type = request_values(request).get("view")
    path = urlparse(request.META["HTTP_REFERER"]).path
    url_after_project = path.split("project/")[1].rstrip("/")
    # Split into components
    parts = url_after_project.split("/")
    view_name = parts[0]
    object_id = parts[1] if len(parts) > 1 else None

    if not view_name == "task-all":
        task_view_url = reverse(view_name, kwargs={"project_id": object_id})
    else:
        task_view_url = reverse("task-all")
    redirected_url = f"{task_view_url}?view={view_type}"
    task = Task.objects.get(id=task_id)
    project_id = task.project.id
    task.delete()
    messages.success(request, _("The task has been deleted successfully."))
    if request.META.get("HTTP_HX_REQUEST"):
        return HttpResponse(
            "<script>$('#applyFilter').click();$('#reloadMessagesButton').click();</script>"
        )
    return redirect(redirected_url)


@login_required
def task_details(request, task_id):
    """
    For showing all details about task
    """
    task = Task.objects.filter(id=task_id).first()
    if not task:
        return HorillaRedirect(request, message=_("Task not found"))
    if not can_view_task(request.user, task):
        return handle_no_permission(request)
    return render(request, "task/new/task_details.html", context={"task": task})


@login_required
@project_update_permission()
def task_filter(request, project_id):
    """
    For filtering task
    """
    templete = "task/new/task_kanban_view.html"
    order_by = ("sequence", "-id")
    if request.GET.get("view") == "list":
        templete = "task/new/task_list_view.html"
        order_by = ("-id",)
    tasks = TaskFilter(request.GET).qs.filter(project_id=project_id)
    stages = (
        ProjectStage.objects.filter(project_id=project_id).order_by("sequence")
        # if len(request.GET) == 0 or len(request.GET) == 1
        # else ProjectStage.objects.filter(tasks__in=tasks)
        # .distinct()
        # .order_by("sequence")
    )
    is_card_view = templete == "task/new/task_kanban_view.html"
    cards_stage = request.GET.get("cards_stage", "")
    scroll_request = is_card_view and cards_stage.isdigit()
    if scroll_request:
        # Infinite scroll: only the next page of one stage's cards.
        stages = stages.filter(id=cards_stage)
    stages = paginate_stage_tasks(request, stages, tasks, order_by, scroll=is_card_view)
    if scroll_request:
        if not stages:
            return HttpResponse("")
        return render(
            request,
            "task/new/_kanban_stage_cards.html",
            {"stage": stages[0], "project_id": project_id},
        )
    previous_data = request.environ["QUERY_STRING"]
    data_dict = parse_qs(previous_data)
    get_key_instances(Task, data_dict)
    if data_dict.get("project"):
        del data_dict["project"]
    # Page numbers are not filters, so they get no filter tag.
    for key in [key for key in data_dict if key.startswith("stage_page_")]:
        del data_dict[key]
    context = {
        "tasks": tasks.distinct(),
        "stages": stages,
        "pd": request.GET.urlencode(),
        "project_id": project_id,
        "filter_dict": data_dict,
    }
    return render(request, templete, context)


@require_POST
@login_required
def task_stage_change(request, task_id):
    """
    This method is used to change the current stage of a task
    """
    stage_id = request_values(request).get("stage")
    task = Task.find(task_id)
    if not task:
        return HorillaRedirect(request, message=_("Task not found"))

    # a task only moves between the stages of its own project
    stage = ProjectStage.objects.filter(id=stage_id, project=task.project).first()
    if not stage:
        messages.error(request, _("Stage not found"))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")

    if task.end_date and task.end_date < datetime.date.today():
        messages.warning(request, _("Cannot update stage. Task has already expired."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")

    project = task.project
    if not (
        holds_permission_on(request.user, "project.change_task", project)
        or holds_permission_on(request.user, "project.change_project", project)
        or request.user.employee_get in task.task_managers.all()
        or request.user.employee_get in task.task_members.all()
        or request.user.employee_get in project.managers.all()
    ):
        messages.info(request, _("You don't have permission."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")

    task.stage = stage
    task.save()
    messages.success(request, _("Task stage has been updated successfully"))

    stages = ProjectStage.objects.filter(project=project).order_by("sequence")
    tasks = Task.objects.filter(project=project)
    stages = paginate_stage_tasks(request, stages, tasks, ("-id",))
    context = {
        "tasks": tasks.distinct(),
        "stages": stages,
        "project_id": project.id,
        "reopen_stage_id": stage.id,
    }
    html = render_to_string("task/new/task_list_view.html", context, request)
    return HttpResponse(html)


@login_required
def task_timesheet(request, task_id):
    """
    For showing all timesheet related to task
    """
    task = Task.objects.get(id=task_id)
    time_sheets = task.task_timesheet.all()
    context = {"time_sheets": time_sheets, "task_id": task_id}
    return render(
        request,
        "task/new/task_timesheet.html",
        context=context,
    )


@login_required
@own_write_rule("own time sheet")
def create_timesheet_task(request, task_id):
    task = Task.objects.get(id=task_id)
    project = task.project
    form = TimesheetInTaskForm(initial={"project_id": project, "task_id": task})
    if request.method == "POST":
        form = TimesheetInTaskForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, _("Timesheet created"))
            response = render(
                request,
                "task/new/forms/create_timesheet.html",
                {"form": form, "task_id": task_id},
            )
            return HorillaRedirect(request)
    context = {
        "form": form,
        "task_id": task_id,
    }
    return render(request, "task/new/forms/create_timesheet.html", context=context)


@login_required
@own_write_rule("own time sheet, or manager of the task")
def update_timesheet_task(request, timesheet_id):
    timesheet = TimeSheet.objects.filter(id=timesheet_id).first()
    if not timesheet:
        return HorillaRedirect(request, message=_("Timesheet not found"))
    if not can_change_timesheet(request.user, timesheet):
        return handle_no_permission(request)
    form = TimesheetInTaskForm(instance=timesheet)
    if request.method == "POST":
        form = TimesheetInTaskForm(request.POST, instance=timesheet)
        if form.is_valid():
            # the form carries the employee and task: the entry must stay one
            # the user may log time for
            if not can_log_time(
                request.user,
                form.instance.employee_id,
                form.instance.task_id,
                "project.change_timesheet",
            ):
                return handle_no_permission(request)
            form.save()
            messages.success(request, _("Timesheet updated"))
            response = render(
                request,
                "task/new/forms/update_timesheet.html",
                {"form": form, "timesheet_id": timesheet_id},
            )
            return HorillaRedirect(request)
    context = {
        "form": form,
        "timesheet_id": timesheet_id,
    }
    return render(request, "task/new/forms/update_timesheet.html", context=context)


@require_POST
@login_required
def drag_and_drop_task(request):
    """
    For drag and drop task into new stage
    """
    updated_stage_id = request.POST.get("updated_stage_id")
    previous_task_id = request.POST.get("previous_task_id")
    previous_stage_id = request.POST.get("previous_stage_id")
    if not updated_stage_id or not previous_task_id or not previous_stage_id:
        messages.error(request, _("Missing required parameters."))
        return JsonResponse({"error": "Missing required parameters."}, status=400)

    change = False
    task = Task.objects.filter(id=previous_task_id).first()
    if not task:
        messages.error(request, _("Task not found"))
        return JsonResponse({"error": "Task not found"}, status=404)

    if task.end_date and task.end_date < date.today():
        messages.warning(request, _("Cannot update status. Task has already expired."))
        return JsonResponse({"change": True})

    project = task.project
    if (
        holds_permission_on(request.user, "project.change_task", project)
        or holds_permission_on(request.user, "project.change_project", project)
        or request.user.employee_get in task.task_managers.all()
        or request.user.employee_get in task.task_members.all()
        or request.user.employee_get in project.managers.all()
    ):
        if previous_stage_id != updated_stage_id:
            stage = ProjectStage.objects.filter(
                id=updated_stage_id, project=project
            ).first()
            if stage is None:
                messages.error(request, _("Stage not found"))
                return JsonResponse({"error": "Stage not found"}, status=404)
            task.stage = stage
            task.save()
            change = True
        sequence = parse_sequence_map(request.POST.get("sequence"))
        for key, val in sequence.items():
            current = Task.objects.filter(id=key, project=project).first()
            if current is not None and current.sequence != val:
                Task.objects.filter(id=key).update(sequence=val)
                change = True
        message = (
            _("Task stage has been successfully updated.")
            if previous_stage_id != updated_stage_id
            else _("Tasks order has been successfully updated.")
        )
        messages.success(request, message)
        return JsonResponse({"change": change})
    change = True
    messages.info(request, _("You don't have permission."))
    return JsonResponse({"change": change})


# Task all views


@login_required
def task_all(request):
    """
    For showing all task
    """
    form = TaskAllFilter()
    view_type = "card"
    tasks = TaskAllFilter(request.GET).qs
    if request.GET.get("view") == "list":
        view_type = "list"
    context = {
        "tasks": paginator_qry(tasks, request.GET.get("page")),
        "pd": request.GET.urlencode(),
        "f": form,
        "view_type": view_type,
    }
    return render(request, "task_all/task_all_overall.html", context=context)


@login_required
def task_all_create(request):
    """
    For creating new task in task all view
    """
    form = TaskAllForm()
    if request.method == "POST":
        form = TaskAllForm(request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, _("New task created"))
            response = render(
                request,
                "task_all/forms/create_taskall.html",
                context={
                    "form": form,
                },
            )
            return HorillaRedirect(request)
    return render(
        request,
        "task_all/forms/create_taskall.html",
        context={
            "form": form,
        },
    )


@require_POST
@login_required
def update_project_task_status(request, task_id):
    status = request_values(request).get("status")
    task = Task.find(task_id)
    if not task:
        return HorillaRedirect(request, message=_("Task not found"))
    if not can_update_task_progress(request.user, task):
        return handle_no_permission(request)
    if status not in dict(Task.TASK_STATUS):
        messages.error(request, _("Invalid status."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")

    if task.end_date and task.end_date < date.today():
        messages.warning(request, _("Cannot update status. Task has already expired."))
        return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")

    task.status = status
    task.save()
    messages.success(request, _("Task status has been updated successfully"))
    return HttpResponse("<script>$('#reloadMessagesButton').click();</script>")


@login_required
def update_task_all(request, task_id):
    task = Task.objects.get(id=task_id)
    form = TaskAllForm(instance=task)
    if request.method == "POST":
        form = TaskAllForm(request.POST, request.FILES, instance=task)
        if form.is_valid():
            task = form.save()
            messages.success(request, _("Task updated successfully"))
            response = render(
                request,
                "task_all/forms/update_taskall.html",
                context={"form": form, "task_id": task_id},
            )
            return HorillaRedirect(request)
    return render(
        request,
        "task_all/forms/update_taskall.html",
        context={"form": form, "task_id": task_id},
    )


@login_required
@hx_request_required
def task_all_filter(request):
    """
    For filtering tasks in task all view
    """
    view_type = "card"
    templete = "task_all/task_all_card.html"
    if request.GET.get("view") == "list":
        view_type = "list"
        templete = "task_all/task_all_list.html"

    tasks = TaskAllFilter(request.GET, queryset=visible_tasks(request.user)).qs
    page_number = request.GET.get("page")
    previous_data = request.environ["QUERY_STRING"]
    data_dict = parse_qs(previous_data)
    get_key_instances(Task, data_dict)
    # tasks = tasks.filter(project_id=project_id)

    context = {
        "tasks": paginator_qry(tasks, page_number),
        "view_type": view_type,
        "pd": previous_data,
        "filter_dict": data_dict,
    }
    return render(request, templete, context)


@require_POST
@login_required
# @permission_required("project.change_task")
# @require_http_methods(["POST"])
def task_all_bulk_archive(request):
    """
    This method is used to archive bulk of Task instances
    """
    ids = parse_id_list(request.POST.get("ids"))
    if not ids:
        messages.error(request, _("Missing required parameter: ids"))
        return JsonResponse({"error": "Missing required parameter: ids"}, status=400)
    is_active = False
    if request_values(request).get("is_active") == "True":
        is_active = True
    done = failed = 0
    for task_id in ids:
        task = Task.objects.filter(id=task_id).first()
        if not task or not can_change_task(request.user, task):
            failed += 1
            continue
        task.is_active = is_active
        task.save()
        done += 1
    return with_bulk_result(JsonResponse({"message": "Success"}), done, failed)


@require_POST
@login_required
# @permission_required("project.delete_task")
def task_all_bulk_delete(request):
    """
    This method is used to delete set of Task instances
    """
    ids = parse_id_list(request.POST.get("ids"))
    if not ids:
        messages.error(request, _("Missing required parameter: ids"))
        return JsonResponse({"error": "Missing required parameter: ids"}, status=400)
    del_ids = []
    refused = 0
    for task_id in ids:
        task = Task.find(task_id)
        if not task:
            continue  # Skip if task not found
        if not can_delete_task(request.user, task):
            refused += 1
            continue
        try:
            task.delete()
            del_ids.append(task)
        except Exception as error:
            messages.error(request, error)
            messages.error(request, _("You cannot delete %(task)s.") % {"task": task})
    if refused:
        messages.warning(
            request,
            _("%(count)s task(s) were not deleted: you do not manage them.")
            % {"count": refused},
        )
    messages.success(request, _("{} tasks.".format(len(del_ids))))
    return JsonResponse({"message": "Success"})


@require_POST
@login_required
# @permission_required("project.change_task")
def task_all_archive(request, task_id):
    """
    This method is used to archive project instance
    Args:
            task_id : Task instance id
    """
    task = Task.objects.filter(id=task_id).first()
    if not task:
        return HorillaRedirect(request, message=_("Task not found"))
    if not can_change_task(request.user, task):
        return handle_no_permission(request)
    task.is_active = not task.is_active
    task.save()
    message = _(f"{task} un-archived")
    if not task.is_active:
        message = _(f"{task} archived")
    messages.success(request, message)
    if request.META.get("HTTP_HX_REQUEST"):
        return HttpResponse(
            "<script>$('#applyFilter').click();$('#reloadMessagesButton').click();</script>"
        )
    return HorillaRedirect(request)


# Project stage views
@login_required
@project_delete_permission()
@hx_request_required
def create_project_stage(request, project_id):
    """
    For create project stage
    """
    project = Project.objects.get(id=project_id)
    form = ProjectStageForm(initial={"project": project})
    if request.method == "POST":
        form = ProjectStageForm(
            request.POST,
        )
        if form.is_valid():
            instance = form.save(commit=False)
            instance.save()
            context = {"form": form, "project_id": project_id}

            messages.success(request, _("New project stage created"))
            response = render(
                request,
                "project_stage/forms/create_project_stage.html",
                context,
            )
            return HorillaRedirect(request)
    context = {"form": form, "project_id": project_id}
    return render(request, "project_stage/forms/create_project_stage.html", context)


@login_required
@project_stage_update_permission()
def update_project_stage(request, stage_id):
    """
    For update project stage
    """
    stage = ProjectStage.objects.get(id=stage_id)
    form = ProjectStageForm(instance=stage)
    if request.method == "POST":
        form = ProjectStageForm(request.POST, instance=stage)
        if form.is_valid():
            form.save()
            messages.success(request, _("Project stage updated successfully"))
            response = render(
                request,
                "project_stage/forms/update_project_stage.html",
                context={"form": form, "stage_id": stage_id},
            )
            return HorillaRedirect(request)
    return render(
        request,
        "project_stage/forms/update_project_stage.html",
        context={"form": form, "stage_id": stage_id},
    )


@require_POST
@login_required
@project_stage_delete_permission()
def delete_project_stage(request, stage_id):
    """
    For delete project stage
    """
    view_type = request_values(request).get("view")
    if view_type == None:
        view_type = "list"
    stage = ProjectStage.objects.filter(id=stage_id).first()
    if not stage:
        return HorillaRedirect(request, message=_("Project stage not found"))
    tasks = Task.objects.filter(stage=stage)
    project_id = stage.project.id
    if not tasks:
        stage.delete()
        messages.success(request, _("Stage deleted successfully"))
    else:
        messages.warning(request, _("Can't Delete. This stage contain some tasks"))
    if request.META.get("HTTP_HX_REQUEST"):
        # view_type is request-controlled and lands inside a single-quoted
        # attribute in hand-built HTML; format_html escapes it.
        return HttpResponse(
            format_html(
                "<span hx-get='/project/task-filter/{}/?view={}' "
                "hx-trigger='load' hx-target='#viewContainer'></span>",
                project_id,
                view_type,
            )
        )
    task_view_url = reverse("task-view", args=[project_id])
    redirected_url = f"{task_view_url}?view={view_type}"

    return redirect(redirected_url)


@login_required
@hx_request_required
def get_stages(request):
    """
    This is an ajax method to return json response to take only stages related
    to the project in the task-all form fields
    """
    project_id = request.GET.get("project_id")
    form = TaskAllForm()
    form.fields["stage"].choices = []
    if project_id:
        project = Project.objects.filter(id=project_id).first()
        if not can_manage_project_content(request.user, project, "project.add_task"):
            return handle_no_permission(request)
        stages = ProjectStage.objects.filter(project=project_id)
        form.fields["stage"].choices = (
            [("", _("Select Stage"))]
            + [(stage.id, stage.title) for stage in stages]
            + [("dynamic_create", _("Create %(label)s") % {"label": _("Stage")})]
        )
        # project = Project.objects.filter(id = project_id).first()
        # if (
        #     request.user.is_superuser or
        #     request.user.employee_get in project.managers.all()
        # ):
        #     form.fields['stage'].choices.append(('dynamic_create','Dynamic create'))
    return render(
        request, "cbv/tasks/task_form.html", {"request": request, "form": form}
    )


@login_required
@hx_request_required
@own_write_rule("manager of the project")
def create_stage_taskall(request):
    """
    This is an ajax method to return json response to create stage related
    to the project in the task-all form fields
    """
    if request.method == "GET":
        project_id = request.GET.get("project_id")
        if not project_id:
            messages.error(request, _("Missing required parameters: project_id"))
            return JsonResponse({"error": "Missing required parameters: project_id"})
        project = Project.objects.filter(id=project_id).first()
        if not can_manage_project_content(
            request.user, project, "project.add_projectstage"
        ):
            return handle_no_permission(request)
        form = ProjectStageForm(initial={"project": project})
    if request.method == "POST":
        form = ProjectStageForm(request.POST)
        if form.is_valid():
            if not can_manage_project_content(
                request.user,
                form.cleaned_data.get("project"),
                "project.add_projectstage",
            ):
                return handle_no_permission(request)
            instance = form.save()
            return JsonResponse({"id": instance.id, "name": instance.title})
        errors = form.errors.as_json()
        return JsonResponse({"errors": errors})
    return render(
        request,
        "task_all/forms/create_project_stage_taskall.html",
        context={"form": form},
    )


@require_POST
@login_required
def drag_and_drop_stage(request):
    """
    For drag and drop project stage into new sequence
    """
    sequence = parse_sequence_map(request.POST.get("sequence"))
    if not sequence:
        messages.error(request, _("Missing required parameters: sequence"))
        return JsonResponse({"error": "Missing required parameters: sequence"})
    stage_id = list(sequence.keys())[0]
    first_stage = ProjectStage.objects.filter(id=stage_id).first()
    if first_stage is None:
        messages.error(request, _("Project stage not found."))
        return JsonResponse({"error": "Project stage not found."})
    project = first_stage.project
    change = False
    if (
        holds_permission_on(request.user, "project.change_project", project)
        or request.user.employee_get in project.managers.all()
        or any(
            request.user.employee_get in task.task_managers.all()
            for task in project.task_set.all()
        )
        or any(
            request.user.employee_get in task.task_members.all()
            for task in project.task_set.all()
        )
    ):
        for key, val in sequence.items():
            current = ProjectStage.objects.filter(id=key, project=project).first()
            if current is not None and val != current.sequence:
                change = True
                ProjectStage.objects.filter(id=key).update(sequence=val)
        if change:
            messages.success(
                request, _("The project stage sequence has been successfully updated.")
            )
        return JsonResponse(
            {
                "change": change,
            }
        )
    messages.warning(request, _("You don't have permission."))
    return JsonResponse({"type": change})


# Time sheet views


# @permission_required(perm='project.view_timesheet')
@login_required
def time_sheet_view(request):
    """
    View function to display timesheets based on user permissions.

    If the user is a superuser, all timesheets will be shown.
    Otherwise, only the timesheets for the current user will be displayed.

    Parameters:
        request (HttpRequest): The HTTP request object.

    Returns:
        HttpResponse: The rendered HTTP response displaying the timesheets.
    """
    form = TimeSheetFilter()
    view_type = "card"
    if request.GET.get("view") == "list":
        view_type = "list"
    time_sheet_filter = TimeSheetFilter(request.GET).qs
    time_sheet_filter = filtersubordinates(
        request, time_sheet_filter, "project.view_timesheet"
    )
    time_sheet_filter = list(time_sheet_filter)
    for item in TimeSheet.objects.filter(employee_id=request.user.employee_get):
        if item not in time_sheet_filter:
            time_sheet_filter.append(item)

    time_sheets = paginator_qry(time_sheet_filter, request.GET.get("page"))
    context = {"time_sheets": time_sheets, "f": form, "view_type": view_type}
    return render(
        request,
        "time_sheet/time_sheet_view.html",
        context=context,
    )


# def get_members(request):
#     project_id = request.GET.get("project_id")
#     project = Project.objects.get(id=project_id)
#     user_employee = request.user.employee_get
#     members = project.members.all().values_list("employee_first_name", "id")
#     members = list(members)

#     # Include the user if not already a member
#     # if user_employee.id not in [member[1] for member in members]:
#     #     members.append((user_employee.first_name, user_employee.id))

#     return JsonResponse({'data': list(members)})


@login_required
@hx_request_required
def get_members(request):
    project_id = request.GET.get("project_id")
    task_id = request.GET.get("task_id")
    form = TimeSheetForm()
    if project_id and task_id:
        if task_id != "dynamic_create" and project_id != "dynamic_create":
            project = Project.objects.filter(id=project_id).first()
            task = Task.objects.filter(id=task_id).first()
            if (
                project is None
                or task is None
                or not (
                    can_view_task(request.user, task)
                    or holds_permission_on(
                        request.user, "project.add_timesheet", project
                    )
                )
            ):
                return HttpResponse(status=403)
            employee = Employee.objects.filter(id=request.user.employee_get.id)
            if employee.first() in project.managers.all():
                members = (
                    employee | task.task_managers.all() | task.task_members.all()
                ).distinct()
            elif employee.first() in task.task_managers.all():
                members = (employee | task.task_members.all()).distinct()
            else:
                members = employee
            form.fields["employee_id"].queryset = members
    else:
        form.fields["employee_id"].queryset = Employee.objects.none()

    employee_field_html = render_to_string(
        "cbv/timesheet/employee_field.html",
        {
            "form": form,
            "field_name": "employee_id",
            "field": form.fields["employee_id"],
            "task_id": task_id,
            "project_id": project_id,
        },
    )
    return HttpResponse(employee_field_html)


@login_required
@hx_request_required
def get_tasks_in_timesheet(request):
    project_id = request.GET.get("project_id")
    form = TimeSheetForm()
    if project_id and project_id != "dynamic_create":
        project = Project.objects.get(id=project_id)
        employee = request.user.employee_get
        all_tasks = Task.objects.filter(project=project)
        # ie the employee is a project manager return all tasks
        if employee in project.managers.all() or holds_permission_on(
            request.user, "project.add_timesheet", project
        ):
            tasks = all_tasks
        # if the employee is a task manager and task member
        elif (
            Task.objects.filter(project=project_id, task_managers=employee).exists()
            and Task.objects.filter(project=project_id, task_members=employee).exists()
        ):
            tasks = (
                Task.objects.filter(project=project_id, task_managers=employee)
                | Task.objects.filter(project=project_id, task_members=employee)
            ).distinct()
        # if the employee is manager of a task under the project
        elif Task.objects.filter(project=project_id, task_managers=employee).exists():
            tasks = Task.objects.filter(project=project_id, task_managers=employee)
        # if the employee ids a member of task under the project
        elif Task.objects.filter(project=project_id, task_members=employee).exists():
            tasks = Task.objects.filter(project=project_id, task_members=employee)
        else:
            tasks = Task.objects.none()
        form.fields["task_id"].queryset = tasks
        form.fields["task_id"].choices = list(form.fields["task_id"].choices)
        if employee in project.managers.all() or request.user.is_superuser:
            form.fields["task_id"].choices.append(
                ("dynamic_create", _("Create %(label)s") % {"label": _("Task")})
            )
        task_id = request.GET.get("task_id")
        if task_id:
            form.fields["task_id"].initial = task_id
    else:
        form.fields["task_id"].queryset = Task.objects.none()

    task_field_html = render_to_string(
        "cbv/timesheet/task_field.html",
        {
            "form": form,
            "field_name": "task_id",
            "field": form.fields["task_id"],
        },
    )
    return HttpResponse(task_field_html)


@login_required
@own_write_rule("own time sheet")
def time_sheet_creation(request):
    """
    View function to handle the creation of a new timesheet.

    If the request method is POST and the submitted form is valid,
    a new timesheet will be created and saved.

    Parameters:
        request (HttpRequest): The HTTP request object.

    Returns:
        HttpResponse: The rendered HTTP response displaying the form or
        redirecting to a new page after successful timesheet creation.
    """
    user = request.user.employee_get
    form = TimeSheetForm(initial={"employee_id": user}, request=request)
    # form = TimeSheetForm(initial={"employee_id": user})
    if request.method == "POST":
        form = TimeSheetForm(request.POST, request.FILES, request=request)
        if form.is_valid():
            form.save()
            messages.success(request, _("Time sheet created"))
            response = render(
                request, "time_sheet/form-create.html", context={"form": form}
            )
            return HorillaRedirect(request)
    return render(request, "time_sheet/form-create.html", context={"form": form})


@login_required
@hx_request_required
def time_sheet_project_creation(request):
    """
    View function to handle the creation of a new project from timesheet form.

    If the request method is POST and the submitted form is valid,
    a new project will be created and saved.

    Returns:
        HttpResponse or JsonResponse: Depending on the request type, it returns
        either an HTTP response rendering the form or a JSON response with the
        created project ID and name in case of successful creation,
        or the validation errors in case of an invalid form submission.
    """
    # this creates a project, so it needs the same permission as the project form
    if not (request.user.is_superuser or request.user.has_perm("project.add_project")):
        return handle_no_permission(request)
    form = ProjectTimeSheetForm()
    if request.method == "POST":
        form = ProjectTimeSheetForm(request.POST, request.FILES)
        if form.is_valid():
            instance = form.save()
            return JsonResponse({"id": instance.id, "name": instance.title})
        errors = form.errors.as_json()
        return JsonResponse({"errors": errors})
    return render(
        request, "time_sheet/form_project_time_sheet.html", context={"form": form}
    )


@login_required
@own_write_rule("manager of the project")
def time_sheet_task_creation(request):
    """
    View function to handle the creation of a new task from timesheet form.

    If the request method is GET, it initializes the task form with the
    provided project ID as an initial value.
    If the request method is POST and the submitted form is valid,
    a new task timesheet will be created and saved.

    Returns:
        HttpResponse or JsonResponse: Depending on the request type, it returns
        either an HTTP response rendering the form or a JSON response with the
        created task timesheet's ID and name in case of successful creation,
        or the validation errors in case of an invalid form submission.
    """
    if request.method == "GET":
        project_id = request.GET.get("project_id")
        if not project_id:
            return HorillaRedirect(
                request, message=_("Missing required parameters: project_id")
            )
        project = Project.objects.filter(id=project_id).first()
        if not can_manage_project_content(request.user, project, "project.add_task"):
            return handle_no_permission(request)
        stages = ProjectStage.objects.filter(project__id=project_id)
        task_form = TaskTimeSheetForm(initial={"project": project})
        task_form.fields["stage"].queryset = stages

    if request.method == "POST":
        task_form = TaskTimeSheetForm(request.POST, request.FILES)
        if task_form.is_valid():
            target = task_form.cleaned_data.get("project")
            stage = task_form.cleaned_data.get("stage")
            if (
                stage is not None
                and target is not None
                and stage.project_id != target.pk
            ) or not can_manage_project_content(
                request.user, target, "project.add_task"
            ):
                return handle_no_permission(request)
            instance = task_form.save()
            return JsonResponse({"id": instance.id, "name": instance.title})
        errors = task_form.errors.as_json()
        return JsonResponse({"errors": errors})
    return render(
        request,
        "time_sheet/form_task_time_sheet.html",
        context={"form": task_form, "project_id": project_id},
    )


@login_required
@own_write_rule("own time sheet, or manager of the project")
def time_sheet_update(request, time_sheet_id):
    """
    Update an existing timesheet.

    Args:
        request: The HTTP request object.
        timesheet_id: The ID of the timesheet to update.

    Returns:
        If the request method is POST and the form is valid, redirects to the timesheet view.
        Otherwise, renders the timesheet update form.

    """
    if time_sheet_update_permissions(request, time_sheet_id):
        time_sheet = TimeSheet.objects.get(id=time_sheet_id)
        update_form = TimeSheetForm(instance=time_sheet, request=request)
        update_form.fields["task_id"].queryset = time_sheet.project_id.task_set.all()

        if request.method == "POST":
            update_form = TimeSheetForm(request.POST, instance=time_sheet)

            if update_form.is_valid():
                update_form.save()
                messages.success(request, _("Time sheet updated"))
                form = TimeSheetForm()
                response = render(
                    request, "time_sheet/form-create.html", context={"form": form}
                )
                return HorillaRedirect(request)
        return render(
            request,
            "time_sheet/form-update.html",
            {
                "form": update_form,
            },
        )
    else:
        messages.error(request, _("You don't have permission."))
        return HorillaRedirect(request)


@require_POST
@login_required
def time_sheet_delete(request, time_sheet_id):
    """
    View function to handle the deletion of a timesheet.

    Parameters:
        request (HttpRequest): The HTTP request object.
        time_sheet_id (int): The ID of the timesheet to be deleted.

    Returns:
        HorillaRedirect: A redirect response to the timesheet view page.
    """
    timesheet = TimeSheet.objects.filter(id=time_sheet_id).first()
    if not timesheet:
        messages.error(request, _("Timesheet not found."))
        return HorillaRedirect(request)
    if can_delete_timesheet(request.user, timesheet):
        timesheet.delete()
        messages.success(request, _("The timesheet has been deleted successfully."))
        view_type = "card"
        if request_values(request).get("view") == "list":
            view_type = "list"
        task_id = request_values(request).get("task_id")
        if task_id:
            return redirect(f"/project/task-timesheet/{task_id}/")
        return redirect("/project/view-time-sheet" + "?view=" + view_type)

    return handle_no_permission(request)


@login_required
@hx_request_required
def time_sheet_filter(request):
    """
    Filter Time sheet based on the provided query parameters.

    Args:
        request: The HTTP request object containing the query parameters.

    Returns:
        Renders the Time sheet list template with the filtered Time sheet.

    """
    emp_id = request.user.employee_get.id
    filtered_time_sheet = TimeSheetFilter(request.GET).qs

    time_sheet_filter = filtersubordinates(
        request, filtered_time_sheet, "project.view_timesheet"
    )
    if filtered_time_sheet.filter(employee_id__id=emp_id).exists():
        time_sheet_filter = list(time_sheet_filter)
        for item in TimeSheet.objects.filter(employee_id=request.user.employee_get):
            if item not in time_sheet_filter:
                time_sheet_filter.append(item)
    time_sheets = paginator_qry(time_sheet_filter, request.GET.get("page"))
    previous_data = request.environ["QUERY_STRING"]
    data_dict = parse_qs(previous_data)
    get_key_instances(TimeSheet, data_dict)
    view_type = request.GET.get("view")
    template = "time_sheet/time_sheet_list_view.html"
    if view_type == "card":
        template = "time_sheet/time_sheet_card_view.html"
    elif view_type == "chart":
        return redirect("personal-time-sheet-view" + "?view=" + emp_id)
    return render(
        request,
        template,
        {
            "time_sheets": time_sheets,
            "filter_dict": data_dict,
        },
    )


@login_required
@hx_request_required
def time_sheet_initial(request):
    """
    This is an ajax method to return json response to take only tasks related
    to the project in the timesheet form fields
    """
    project_id = request.GET.get("project_id")
    if not project_id:
        messages.error(request, _("Missing required parameters: project_id."))
        return JsonResponse({"error": "Missing required parameters: project_id."})

    tasks = Task.objects.filter(project=project_id)
    if not holds_everywhere(request.user, "project.add_timesheet"):
        tasks = rows_or_own(
            request.user,
            tasks,
            visible_tasks(request.user, tasks),
            "project.add_timesheet",
        )
    return JsonResponse({"data": list(tasks.values("title", "id"))})


@login_required
def personal_time_sheet(request):
    """
    Ajax method to return JSON response for generating bar charts for employees.
    """

    emp_id = request.GET.get("emp_id")
    selected = request.GET.get("selected")
    month_number = request.GET.get("month")
    year = request.GET.get("year")
    week_number = request.GET.get("week")

    # Validate required parameters
    if not emp_id or not selected or not year:
        messages.error(request, _("Missing required parameters"))
        return JsonResponse({"error": "Missing required parameters"}, status=400)
    target = (
        Employee.objects.filter(id=emp_id).first() if str(emp_id).isdigit() else None
    )
    if target is None or not can_view_employee_timesheets(request.user, target):
        return JsonResponse({"error": "Permission denied"}, status=403)

    time_spent = []
    dataset = []

    projects = Project.objects.filter(project_timesheet__employee_id=emp_id).distinct()
    time_sheets = TimeSheet.objects.filter(employee_id=emp_id).order_by("date")

    if week_number:
        time_sheets = time_sheets.filter(date__week=week_number)

    # Generate labels
    if selected == "week" and week_number:
        start_date = datetime.date.fromisocalendar(int(year), int(week_number), 1)

        date_list = []
        labels = []

        for i in range(7):
            day = start_date + datetime.timedelta(days=i)
            date_list.append(day)
            labels.append(day.strftime("%d-%m-%Y %A"))

    elif selected == "month" and month_number:
        days_in_month = calendar.monthrange(int(year), int(month_number) + 1)[1]
        start_date = datetime.datetime(int(year), int(month_number) + 1, 1).date()

        date_list = []
        labels = []

        for i in range(days_in_month):
            day = start_date + datetime.timedelta(days=i)
            date_list.append(day)
            labels.append(day.strftime("%d-%m-%Y"))

    else:
        messages.error(request, _("Invalid selection"))
        return JsonResponse({"error": "Invalid selection"}, status=400)

    colors = generate_colors(len(projects))

    for project, color in zip(projects, colors):
        dataset.append(
            {
                "label": project.title,
                "data": [],
                "backgroundColor": color,
            }
        )

    total_hours_by_project_and_date = defaultdict(lambda: defaultdict(float))

    for label in date_list:
        time_sheets = TimeSheet.objects.filter(employee_id=emp_id, date=label)

        for time in time_sheets:
            time_spent = strtime_seconds(time.time_spent) / 3600
            total_hours_by_project_and_date[time.project_id.title][label] += time_spent

    for data in dataset:
        project_title = data["label"]
        data["data"] = [
            total_hours_by_project_and_date[project_title][label] for label in date_list
        ]

    response = {
        "dataSet": dataset,
        "labels": labels,
    }

    return JsonResponse(response)


@login_required
def personal_time_sheet_view(request, emp_id):
    """
    Function for viewing the barcharts for timesheet of a specific employee.

    Args:
        emp_id: id of the employee whose barchat to be rendered.

    Returns:
        Renders the chart.html template containing barchat of the specific employee.

    """
    emp = Employee.objects.filter(id=emp_id).first()
    if not emp:
        messages.error(request, _("Employee not found."))
        return HorillaRedirect(request)
    if not can_view_employee_timesheets(request.user, emp):
        return handle_no_permission(request)
    context = {
        "emp_id": emp_id,
        "emp_name": emp.get_full_name(),
    }

    return render(request, "time_sheet/chart.html", context=context)


@login_required
def time_sheet_single_view(request, time_sheet_id):
    """
    Renders a single timesheet view page.

    Parameters:
    - request (HttpRequest): The HTTP request object.
    - time_sheet_id (int): The ID of the timesheet to view.

    Returns:
        The rendered timesheet single view page.

    """
    timesheet = TimeSheet.find(time_sheet_id)
    if not timesheet:
        messages.error(request, _("Timesheet doesn't exist."))
        return HorillaRedirect(request)
    if not can_view_timesheet(request.user, timesheet):
        return handle_no_permission(request)
    context = {"time_sheet": timesheet}
    return render(request, "time_sheet/time_sheet_single_view.html", context)


@login_required
@require_http_methods(["POST"])
def time_sheet_bulk_delete(request):
    """
    This method is used to delete set of Task instances
    """
    ids = parse_id_list(request.POST.get("ids"))

    if not ids:
        messages.error(request, _("No ids provided."))
        return JsonResponse({"error": "No ids provided"}, status=400)

    refused = 0
    for timesheet_id in ids:
        timesheet = TimeSheet.objects.filter(id=timesheet_id).first()
        if timesheet is None:
            continue
        if not can_delete_timesheet(request.user, timesheet):
            refused += 1
            continue
        try:
            timesheet.delete()
            messages.success(
                request, _("%(timesheet)s deleted.") % {"timesheet": timesheet}
            )
        except Exception as error:
            messages.error(request, error)
            messages.error(
                request,
                _("You cannot delete %(timesheet)s.") % {"timesheet": timesheet},
            )
    if refused:
        messages.warning(
            request,
            _("%(count)s time sheet(s) were not deleted: you may not delete them.")
            % {"count": refused},
        )
    return JsonResponse({"message": "Success"})
