import random

import pandas as pd
from django.core.paginator import Paginator
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from base.methods import get_pagination, get_subordinates
from employee.models import Employee
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.http import HorillaRedirect
from horilla.write_rules import rule_passed
from project.models import Project, Task, TimeSheet

decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


def strtime_seconds(time):
    """
    this method is used to reconvert time in H:M formate string back to seconds and return it
    args:
        time : time in H:M format
    """
    ftr = [3600, 60, 1]
    return sum(a * b for a, b in zip(ftr, map(int, time.split(":"))))


def paginator_qry(qryset, page_number):
    """
    This method is used to generate common paginator limit.
    """
    paginator = Paginator(qryset, get_pagination())
    qryset = paginator.get_page(page_number)
    return qryset


def random_color_generator():
    r = random.randint(0, 255)
    g = random.randint(0, 255)
    b = random.randint(0, 255)
    if r == g or g == b or b == r:
        random_color_generator()
    return f"rgba({r}, {g}, {b} , 0.7)"


# color_palette=[]
# Function to generate distinct colors for each project
def generate_colors(num_colors):
    # Define a color palette with distinct colors
    color_palette = [
        "rgba(255, 99, 132, 1)",  # Red
        "rgba(54, 162, 235, 1)",  # Blue
        "rgba(255, 206, 86, 1)",  # Yellow
        "rgba(75, 192, 192, 1)",  # Green
        "rgba(153, 102, 255, 1)",  # Purple
        "rgba(255, 159, 64, 1)",  # Orange
    ]

    if num_colors > len(color_palette):
        for i in range(num_colors - len(color_palette)):
            color_palette.append(random_color_generator())

    colors = []
    for i in range(num_colors):
        # color=random_color_generator()
        colors.append(color_palette[i % len(color_palette)])

    return colors


def employees_for_project(project):
    """
    Employees eligible to be selected as managers/members for the given
    project. Restricted to the project's own company; projects without a
    company assignment (legacy data) are left unrestricted.
    """
    if not project:
        return Employee.objects.none()
    if project.company_id:
        return Employee.objects.filter(
            employee_work_info__company_id=project.company_id
        )
    return Employee.objects.all()


def any_project_manager(user):
    employee = getattr(user, "employee_get", None)
    if not employee:
        return False
    return employee.project_managers.all().exists()


def any_task_manager(user):
    employee = getattr(user, "employee_get", None)
    if not employee:
        return False
    return employee.task_set.all().exists()


def any_task_member(user):
    employee = getattr(user, "employee_get", None)
    if not employee:
        return False
    return employee.tasks.all().exists()


@decorator_with_arguments
def is_projectmanager_or_member_or_perms(function, perm):
    def _function(request, *args, **kwargs):
        """
        This method is used to check the employee is project manager or not
        """
        user = request.user
        if (
            user.has_perm(perm)
            or any_project_manager(user)
            or any_task_manager(user)
            or any_task_member(user)
        ):
            return function(request, *args, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))

    return _function


def is_task_member(request, task_id):
    """
    This method is used to check the employee is task member or not
    """
    task = Task.find(task_id)
    if not task:
        return False  # Task not found, treat as not a member
    if (
        request.user.has_perm("project.change_task")
        or request.user.employee_get in task.task_managers.all()
        or request.user.employee_get in task.task_members.all()
    ):
        return True
    return False


def is_task_manager(request, task_id):
    """
    This method is used to check the employee is task member or not
    """
    task = Task.find(task_id)
    if not task:
        return False  # Task not found, treat as not a manager
    if (
        request.user.has_perm("project.delete_task")
        or request.user.employee_get in task.task_managers.all()
    ):
        return True
    return False


def time_sheet_update_permissions(request, time_sheet_id):
    timesheet = TimeSheet.find(time_sheet_id)
    if not timesheet:
        return False  # Timesheet not found, treat as no permission
    if (
        request.user.has_perm("project.change_timesheet")
        or request.user.employee_get == timesheet.employee_id
        or timesheet.employee_id
        in Employee.objects.filter(
            employee_work_info__reporting_manager_id=request.user.employee_get
        )
    ):
        return True
    else:
        return False


def time_sheet_delete_permissions(request, time_sheet_id):
    employee = request.user.employee_get
    timesheet = TimeSheet.objects.filter(id=time_sheet_id).first()
    if (
        request.user.has_perm("project.delete_timesheet")
        or timesheet.employee_id == employee
        or employee in timesheet.task_id.task_managers.all()
        or employee in timesheet.task_id.project.managers.all()
    ):
        return True
    else:
        return False


def get_all_project_members_and_managers():
    all_projects = Project.objects.all()
    all_tasks = Task.objects.all()

    all_ids = set()

    for project in all_projects:
        all_ids.update(
            manager.id for manager in project.managers.all()
        )  # Add manager ID

    for task in all_tasks:
        all_ids.update(
            task_manager.id for task_manager in task.task_managers.all()
        )  # Add task manager ID
        all_ids.update(
            task_member.id for task_member in task.task_members.all()
        )  # Add task member IDs

    # Return a single queryset for all employees
    return Employee.objects.filter(id__in=all_ids)


def has_subordinates(request):
    """
    used to check whether the project contain users subordinates or not
    """
    all_members_info = get_all_project_members_and_managers()
    subordinates = get_subordinates(request)

    member = {member for member in all_members_info}

    for subordinate in subordinates:
        if subordinate in member:
            return True

    return False


def is_project_manager_or_super_user(request, project):
    """
    Method to check whether user is a manager of project or
    user is a super user.
    """
    return (
        request.user.employee_get in project.managers.all() or request.user.is_superuser
    )


def _is_task_or_project_manager(user, task):
    employee = getattr(user, "employee_get", None)
    return bool(
        employee
        and (
            task.project.managers.filter(pk=employee.pk).exists()
            or task.task_managers.filter(pk=employee.pk).exists()
        )
    )


def can_manage_project_content(user, project, perm):
    """Whether the user may add or change what lives inside a project (tasks,
    stages): a superuser, a holder of ``perm``, or one of the project's managers."""
    if project is None:
        return bool(user.is_superuser or holds_permission_on(user, perm, project))
    employee = getattr(user, "employee_get", None)
    return bool(
        user.is_superuser
        or holds_permission_on(user, perm, project)
        or (employee and project.managers.filter(pk=employee.pk).exists())
    )


def manageable_projects(user, perm):
    """The projects ``can_manage_project_content`` lets the user add to or
    change: all of them with ``perm``, otherwise the ones the user manages."""
    if holds_everywhere(user, perm):
        return Project.objects.all()
    employee = getattr(user, "employee_get", None)
    if employee is None:
        return Project.objects.none()
    return rows_or_own(
        user,
        Project.objects.all(),
        Project.objects.filter(managers=employee).distinct(),
        perm,
    )


def can_change_task(user, task):
    """Who may edit or archive a task: a superuser, a holder of the change
    permission, a manager of its project or one of its task managers."""
    return bool(
        user.is_superuser
        or holds_permission_on(user, "project.change_task", task)
        or _is_task_or_project_manager(user, task)
    )


def can_delete_task(user, task):
    """Who may delete a task: the same people, with the delete permission (the
    rule ``task_delete_permission`` applies to the by-id route)."""
    return bool(
        user.is_superuser
        or holds_permission_on(user, "project.delete_task", task)
        or _is_task_or_project_manager(user, task)
    )


def _employee_of(user):
    return getattr(user, "employee_get", None)


def is_project_participant(user, project):
    """A manager of the project, or a manager or member of one of its tasks."""
    employee = _employee_of(user)
    if employee is None or project is None:
        return False
    return bool(
        project.managers.filter(pk=employee.pk).exists()
        or project.task_set.filter(task_managers=employee).exists()
        or project.task_set.filter(task_members=employee).exists()
    )


def can_view_project(user, project):
    """Who may open a project by id: a superuser, a holder of the view
    permission, or someone working on it."""
    return bool(
        user.is_superuser
        or holds_permission_on(user, "project.view_project", project)
        or is_project_participant(user, project)
    )


def visible_projects(user, queryset=None):
    """``queryset`` (default: all projects) narrowed to the projects ``can_view_project``
    would open: every project for a holder of the view permission, otherwise the
    ones the user manages or works on."""
    queryset = Project.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "project.view_project"):
        return queryset
    employee = _employee_of(user)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(managers=employee)
            | Q(task__task_managers=employee)
            | Q(task__task_members=employee)
        ).distinct(),
        "project.view_project",
    )


def visible_tasks(user, queryset=None):
    """The same narrowing for tasks (``can_view_task``): the view permission, or a
    manager of the task or of its project, or one of its members."""
    queryset = Task.objects.all() if queryset is None else queryset
    if holds_everywhere(user, "project.view_task"):
        return queryset
    employee = _employee_of(user)
    if employee is None:
        return queryset.none()
    return rows_or_own(
        user,
        queryset,
        queryset.filter(
            Q(task_managers=employee)
            | Q(task_members=employee)
            | Q(project__managers=employee)
        ).distinct(),
        "project.view_task",
    )


def _is_task_participant(user, task):
    employee = _employee_of(user)
    return bool(
        employee
        and (
            _is_task_or_project_manager(user, task)
            or task.task_members.filter(pk=employee.pk).exists()
        )
    )


def can_view_task(user, task):
    """Who may open a task by id: a superuser, a holder of the view permission,
    a manager of its project, or one of its managers or members."""
    return bool(
        user.is_superuser
        or holds_permission_on(user, "project.view_task", task)
        or _is_task_participant(user, task)
    )


def can_update_task_progress(user, task):
    """Who may move a task's status: the people ``task_update_permission``
    allows, so members keep updating the tasks they work on."""
    return bool(
        user.is_superuser
        or holds_permission_on(user, "project.change_task", task)
        or _is_task_participant(user, task)
    )


def _manages_timesheet_task(user, timesheet):
    task = getattr(timesheet, "task_id", None)
    if task is not None:
        return _is_task_or_project_manager(user, task)
    employee = _employee_of(user)
    project = getattr(timesheet, "project_id", None)
    return bool(
        employee and project and project.managers.filter(pk=employee.pk).exists()
    )


def _timesheet_rule(user, timesheet, perm):
    if timesheet is None:
        return False
    if user.is_superuser or holds_permission_on(user, perm, timesheet):
        return True
    employee = _employee_of(user)
    if employee is None:
        return False
    owner = timesheet.employee_id
    if owner is not None and owner.pk == employee.pk:
        return True
    if (
        owner is not None
        and getattr(
            getattr(owner, "employee_work_info", None), "reporting_manager_id_id", None
        )
        == employee.pk
    ):
        return True
    return _manages_timesheet_task(user, timesheet)


def can_view_timesheet(user, timesheet):
    """The owner, the owner's reporting manager, the task or project manager,
    or a holder of the view permission."""
    return _timesheet_rule(user, timesheet, "project.view_timesheet")


def can_change_timesheet(user, timesheet):
    return _timesheet_rule(user, timesheet, "project.change_timesheet")


def can_delete_timesheet(user, timesheet):
    return _timesheet_rule(user, timesheet, "project.delete_timesheet")


def can_log_time(user, employee, task, perm):
    """May ``user`` save a timesheet entry for ``employee`` on ``task``?

    A holder of ``perm`` in the company of both may log for anyone. Otherwise the
    task must be one the user works on, and the entry must be the user's own unless
    the user manages the task or its project (the people the form offers them).
    """
    concerned = [record for record in (employee, task) if record is not None]
    if user.has_perm(perm) and all(
        holds_permission_on(user, perm, record) for record in concerned
    ):
        return True
    me = _employee_of(user)
    if me is None or task is None or employee is None:
        return False
    if not _is_task_participant(user, task):
        return False
    if employee.pk == me.pk:
        return True
    return _is_task_or_project_manager(user, task)


def can_view_employee_timesheets(user, employee):
    """The timesheet chart of an employee: themselves, their reporting manager
    or a holder of the view permission."""
    from horilla.decorators import can_act_on_employee

    return can_act_on_employee(
        user, employee, "project.view_timesheet", allow_self=True
    )


PROJECT_IMPORT_REQUIRED_HEADERS = ["Title", "Status", "Start Date", "Description"]

PROJECT_IMPORT_ERROR_COLUMNS = [
    "Title",
    "Manager Badge ID",
    "Status",
    "Start Date",
    "End Date",
    "Description",
    "Company",
    "Title Error",
    "Company Error",
    "Manager Error",
    "Status Error",
    "Start Date Error",
    "End Date Error",
    "Description Error",
    "Duplicate Error",
    "Other Error",
]


def project_import_error_template():
    """Fresh column map for generate_error_report (it mutates what it is given)."""
    return {column: [] for column in PROJECT_IMPORT_ERROR_COLUMNS}


def valid_project_import_headers(data_frame):
    """Return ``(is_valid, message)`` for the uploaded project file."""
    if data_frame.empty:
        return False, _("The uploaded file is empty, Not contain records.")
    missing = [
        h for h in PROJECT_IMPORT_REQUIRED_HEADERS if h not in data_frame.columns
    ]
    if missing:
        return False, _(
            "These required headers are missing in the uploaded file: "
        ) + ", ".join(missing)
    return True, ""


def resolve_project_import_company(
    name, companies, selected_company=None, allowed_ids=None
):
    """
    Resolve the "Company" cell of one import row to ``(company, error)``
    (same rules as the employee import).

    - `selected_company` (a Company instance): the row must name that company;
      a blank Company is rejected.
    - None ("All Company"/no selection): the row may name any existing
      company, or leave it blank (company_id=None).
    ``allowed_ids`` (set for non-superusers) limits which companies may be
    named. ``companies`` maps lower-cased company name -> Company.
    """
    name = str(name).strip() if name is not None and not pd.isna(name) else ""
    if selected_company and not name:
        return None, _(
            "Company is required and must match the selected company '{}'."
        ).format(selected_company.company)
    if not name:
        return None, None
    company = companies.get(name.lower())
    if company is None:
        return None, _("Company '{}' does not exist.").format(name)
    if selected_company and company.pk != selected_company.pk:
        return None, _("Company '{}' does not match the selected company.").format(name)
    if allowed_ids is not None and company.pk not in allowed_ids:
        return None, _("You do not have access to company '{}'.").format(name)
    return company, None


def can_overwrite_project_on_import(user, project):
    """
    An import row that names an existing project rewrites it. That takes the
    change permission, or being a manager of that project.
    """
    if user is None:
        return False
    if user.has_perm("project.change_project"):
        return True
    employee = getattr(user, "employee_get", None)
    return bool(employee and project.managers.filter(pk=employee.pk).exists())


def process_project_records(
    data_frame, selected_company=None, allowed_ids=None, user=None
):
    """
    Validate and save the rows of a project import file.

    Returns ``(created_count, error_list)``; every failed row is returned as
    its original cells plus ``* Error`` entries, ready for the error report.
    Valid rows are saved even when others fail. A title that already exists in
    the same company is updated when ``user`` may change that project, and
    reported as an error otherwise; the same title in another company is a
    separate project (title + company is unique).
    """
    from django.db import transaction

    from base.models import Company
    from employee.methods.methods import clean_badge_id, import_valid_date

    companies = {c.company.lower(): c for c in Company.objects.all()}
    status_lookup = {}
    for value, label in Project.PROJECT_STATUS:
        status_lookup[value.lower()] = value
        status_lookup[str(label).lower()] = value

    created_count, error_list = 0, []
    for row in data_frame.to_dict("records"):
        errors = {}
        title = row.get("Title")
        title = str(title).strip() if title is not None else ""
        if not title:
            errors["Title Error"] = _("Title is a required field.")
        elif len(title) > 200:
            errors["Title Error"] = _("Title cannot exceed 200 characters.")

        company, company_error = resolve_project_import_company(
            row.get("Company"), companies, selected_company, allowed_ids
        )
        if company_error:
            errors["Company Error"] = company_error

        status = row.get("Status")
        status = str(status).strip() if status is not None else ""
        if not status:
            errors["Status Error"] = _("Status is a required field.")
        elif status.lower() not in status_lookup:
            errors["Status Error"] = _("{} not available in Project status").format(
                status
            )
        else:
            status = status_lookup[status.lower()]

        start_date = import_valid_date(
            row.get("Start Date"), "Start Date", errors, "Start Date Error"
        )
        if not start_date and "Start Date Error" not in errors:
            errors["Start Date Error"] = _("Start Date is a required field.")
        end_date = import_valid_date(
            row.get("End Date"), "End Date", errors, "End Date Error"
        )
        if start_date and end_date and end_date < start_date:
            errors["End Date Error"] = _("End date must be greater than Start date")

        description = row.get("Description")
        description = str(description).strip() if description is not None else ""
        if not description:
            errors["Description Error"] = _("Description is a required field.")

        managers = []
        raw_badges = row.get("Manager Badge ID")
        if raw_badges is not None and not pd.isna(raw_badges):
            badge_ids = [
                clean_badge_id(b) for b in str(raw_badges).split(",") if b.strip()
            ]
            found = {
                e.badge_id: e
                for e in Employee.objects.entire()
                .filter(badge_id__in=badge_ids)
                .select_related("employee_work_info")
            }
            problems = []
            for badge_id in badge_ids:
                employee = found.get(badge_id)
                if employee is None:
                    problems.append(f"{badge_id} - This id not exists")
                    continue
                work_info = getattr(employee, "employee_work_info", None)
                employee_company_id = work_info.company_id_id if work_info else None
                if company and employee_company_id != company.pk:
                    problems.append(
                        f"{badge_id} - Does not belong to company '{company.company}'"
                    )
                    continue
                managers.append(employee)
            if problems:
                errors["Manager Error"] = "; ".join(problems)

        existing = None
        if title and "Company Error" not in errors:
            # Title is unique per company: same title + company is updated.
            existing = (
                Project.objects.entire().filter(title=title, company_id=company).first()
            )
            if existing and not can_overwrite_project_on_import(user, existing):
                errors["Title Error"] = _(
                    "A project with this title already exists. "
                    "You do not have permission to change it."
                )

        if not errors:
            try:
                with transaction.atomic():
                    project = existing or Project(title=title)
                    project.company_id = company
                    project.status = status
                    project.start_date = start_date
                    project.end_date = end_date
                    project.description = description
                    project.save()
                    if managers:
                        project.managers.add(*managers)
                created_count += 1
                continue
            except Exception as exception:
                errors["Other Error"] = str(exception)
        row.update(errors)
        error_list.append(row)
    return created_count, error_list
