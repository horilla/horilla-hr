"""
CBV of timesheet page
"""

from typing import Any

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import resolve, reverse
from django.utils.decorators import method_decorator
from django.utils.formats import localize
from django.utils.functional import cached_property
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from employee.models import Employee
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import RecordAccessMixin, login_required
from horilla_views.generic.cbv.views import (
    HorillaCardView,
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    HorillaTabContentShell,
    HorillaTabView,
    TemplateView,
)
from project.cbv.cbv_decorators import is_projectmanager_or_member_or_perms
from project.cbv.projects import DynamicProjectCreationFormView
from project.cbv.tasks import DynamicTaskCreateFormView
from project.filters import TimeSheetFilter
from project.forms import TimeSheetForm
from project.methods import (
    any_project_manager,
    any_task_manager,
    any_task_member,
    can_change_timesheet,
    can_log_time,
    can_view_task,
    can_view_timesheet,
)
from project.models import Project, Task, TimeSheet


@method_decorator(login_required, name="dispatch")
class TimeSheetView(TemplateView):
    """
    for timesheet page
    """

    template_name = "cbv/timesheet/timesheet.html"


@method_decorator(login_required, name="dispatch")
class TimeSheetTabView(HorillaTabView):
    """My Timesheets / All Timesheets tabs."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "timesheetTabContainer"
        self.tabs = [
            {
                "title": _("My Timesheets"),
                "url": reverse("my-time-sheet-tab-shell"),
            },
        ]
        user = self.request.user
        # Built before dispatch() runs the login check; an anonymous user has
        # no employee, and dispatch() redirects them to the login page anyway.
        if not (user and user.is_authenticated):
            return
        if (
            user.has_perm("project.view_timesheet")
            or any_project_manager(user)
            or any_task_manager(user)
            or any_task_member(user)
        ):
            self.tabs.append(
                {
                    "title": _("All Timesheets"),
                    "url": reverse("time-sheet-tab-shell"),
                }
            )


class TimeSheetTabShell(HorillaTabContentShell):
    """All Timesheets tab pane."""

    nav_url_name = "time-sheet-nav"
    container_id = "listContainer"
    tabs_root_id = "timesheetTabContainer"


class MyTimeSheetTabShell(HorillaTabContentShell):
    """My Timesheets tab pane."""

    nav_url_name = "my-time-sheet-nav"
    container_id = "myListContainer"
    tabs_root_id = "timesheetTabContainer"


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_timesheet"), name="dispatch"
)
class TimeSheetNavView(HorillaNavView):
    """
    Nav bar
    """

    filter_form_context_name = "form"
    filter_instance = TimeSheetFilter()
    search_swap_target = "#listContainer"
    filter_body_template = "cbv/timesheet/filter.html"
    modern_filter = True
    group_by_fields = [
        "employee_id",
        "project_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]

    # Mirrors TimeSheetList.nested_group_by_fields below
    nested_group_by_fields = [
        "employee_id",
        "project_id",
        "task_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("time-sheet-list")
        self.search_in = [
            ("employee_id", _("Employee")),
            ("project_id", _("Project")),
            ("task_id", _("Task")),
        ]
        self.actions = [
            {
                "action": _("Delete"),
                "attrs": """
                    class="oh-dropdown__link--danger"
                    data-action ="delete"
                    onclick="deleteTimeSheet();"
                    style="cursor: pointer; color:red !important"
                    """,
            },
        ]
        self.create_attrs = f"""
                                onclick = "event.stopPropagation();"
                                data-toggle="oh-modal-toggle"
                                data-target="#genericModal"
                                hx-target="#genericModalBody"
                                hx-get="{reverse('create-time-sheet')}"
                                """

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        url = f"{reverse('personal-time-sheet-view',kwargs={'emp_id': self.request.user.employee_get.id})}"
        self.view_types = [
            {
                "type": "list",
                "icon": "list-outline",
                "url": reverse("time-sheet-list"),
                "attrs": f"""
                        title ='{_("List")}'
                        """,
            },
            {
                "type": "card",
                "icon": "grid-outline",
                "url": reverse("time-sheet-card"),
                "attrs": f"""
                          title ='{_("Card")}'
                          """,
            },
            {
                "type": "graph",
                "icon": "bar-chart",
                "url": url,
                "attrs": f"""
                          title ='Graph'
                          """,
            },
        ]
        context["view_types"] = self.view_types
        return context


@method_decorator(login_required, name="dispatch")
class MyTimeSheetNavView(HorillaNavView):
    """Nav bar for the My Timesheets tab."""

    filter_form_context_name = "form"
    filter_instance = TimeSheetFilter()
    search_swap_target = "#myListContainer"
    filter_body_template = "cbv/timesheet/filter.html"
    modern_filter = True
    group_by_fields = [
        "employee_id",
        "project_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]

    # Mirrors MyTimeSheetList.nested_group_by_fields below.
    nested_group_by_fields = [
        "employee_id",
        "project_id",
        "task_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("my-time-sheet-list")
        self.search_in = [
            ("project_id", _("Project")),
            ("task_id", _("Task")),
        ]
        self.actions = [
            {
                "action": _("Delete"),
                "attrs": """
                    class="oh-dropdown__link--danger"
                    data-action ="delete"
                    onclick="deleteTimeSheet();"
                    style="cursor: pointer; color:red !important"
                    """,
            },
        ]
        self.create_attrs = f"""
                                onclick = "event.stopPropagation();"
                                data-toggle="oh-modal-toggle"
                                data-target="#genericModal"
                                hx-target="#genericModalBody"
                                hx-get="{reverse('create-time-sheet')}"
                                """


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_timesheet"), name="dispatch"
)
class TimeSheetList(HorillaListView):
    """
    Time sheet list view
    """

    model = TimeSheet
    filter_class = TimeSheetFilter
    view_id = "timeSheetListContainer"

    def get_queryset(self):
        queryset = super().get_queryset()
        everything = queryset
        if not holds_everywhere(self.request.user, "project.view_timesheet"):
            employee = self.request.user.employee_get
            queryset = queryset.filter(
                Q(task_id__task_managers=employee)
                | Q(project_id__managers=employee)
                | Q(employee_id=employee)
            ).distinct()
            queryset = rows_or_own(
                self.request.user, everything, queryset, "project.view_timesheet"
            )
        return queryset

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        self.search_url = reverse("time-sheet-list")
        self.action_method = "actions"

    header_attrs = {
        "action": """style="width:110px !important;" """,
    }

    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        "project_id",
        "task_id",
        "date",
        "time_spent",
        (_("Status"), "get_status_display"),
        (_("Description"), "get_description_col"),
    ]

    @cached_property
    def sortby_mapping(self):
        get_field = self.model()._meta.get_field
        return [
            (
                get_field("employee_id").verbose_name,
                "employee_id__employee_first_name",
                "employee_id__get_avatar",
            ),
            (get_field("project_id").verbose_name, "project_id__title"),
            (get_field("task_id").verbose_name, "task_id__title"),
            (get_field("time_spent").verbose_name, "time_spent"),
            (get_field("date").verbose_name, "date"),
        ]

    row_status_indications = [
        (
            "in-progress--dot",
            _("In progress"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('in_Progress');
                $('#applyFilter').click();

            "
            """,
        ),
        (
            "completed--dot",
            _("Completed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('completed');
                $('#applyFilter').click();

            "
            """,
        ),
    ]
    show_quick_date_filters = True
    quick_date_fields = ("date", "start_from", "end_till")

    row_attrs = """
                hx-get='{detail_view}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """

    row_status_class = "status-{status}"

    # Mirrors TimeSheetNavView.nested_group_by_fields
    nested_group_by_fields = [
        "employee_id",
        "project_id",
        "task_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]


@method_decorator(login_required, name="dispatch")
class MyTimeSheetList(HorillaListView):
    """List view for the My Timesheets tab -- own logged entries only."""

    model = TimeSheet
    filter_class = TimeSheetFilter
    view_id = "myTimeSheetListContainer"

    def get_queryset(self):
        queryset = super().get_queryset()
        employee = self.request.user.employee_get
        queryset = queryset.filter(employee_id=employee)
        return queryset

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("my-time-sheet-list")
        self.action_method = "actions"

    header_attrs = {
        "action": """style="width:110px !important;" """,
    }

    columns = [
        (_("Employee"), "employee_id", "employee_id__get_avatar"),
        "project_id",
        "task_id",
        "date",
        "time_spent",
        (_("Status"), "get_status_display"),
        (_("Description"), "get_description_col"),
    ]

    @cached_property
    def sortby_mapping(self):
        get_field = self.model()._meta.get_field
        return [
            (
                get_field("employee_id").verbose_name,
                "employee_id__employee_first_name",
                "employee_id__get_avatar",
            ),
            (get_field("project_id").verbose_name, "project_id__title"),
            (get_field("task_id").verbose_name, "task_id__title"),
            (get_field("time_spent").verbose_name, "time_spent"),
            (get_field("date").verbose_name, "date"),
        ]

    row_status_indications = [
        (
            "in-progress--dot",
            _("In progress"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('in_Progress');
                $('#applyFilter').click();

            "
            """,
        ),
        (
            "completed--dot",
            _("Completed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('completed');
                $('#applyFilter').click();

            "
            """,
        ),
    ]
    show_quick_date_filters = True
    quick_date_fields = ("date", "start_from", "end_till")

    row_attrs = """
                hx-get='{detail_view}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """

    row_status_class = "status-{status}"

    nested_group_by_fields = [
        "employee_id",
        "project_id",
        "task_id",
        "date",
        "status",
        "employee_id__employee_work_info__reporting_manager_id",
        "employee_id__employee_work_info__department_id",
        "employee_id__employee_work_info__job_position_id",
        "employee_id__employee_work_info__employee_type_id",
        "employee_id__employee_work_info__company_id",
    ]


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_timesheet"), name="dispatch"
)
class TaskTimeSheet(RecordAccessMixin, TimeSheetList):

    record_model = Task
    record_kwarg = "task_id"
    record_rule = staticmethod(can_view_task)

    row_attrs = ""
    row_status_indications = False
    show_filter_tags = False
    show_quick_date_filters = False
    bulk_select_option = False

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "task-timesheet-container"
        task_id = resolve(self.request.path_info).kwargs.get("task_id")
        self.request.task_id = task_id
        employee_id = self.request.GET.get("employee_id")
        if employee_id:
            self.action_method = "actions"

    def get_context_data(self, **kwargs: Any):
        context = super().get_context_data(**kwargs)
        task_id = self.kwargs.get("task_id")
        task = Task.find(task_id)
        if not task:
            return context
        project = task.project
        context["task_id"] = task_id
        context["project"] = project
        context["task"] = task
        self.template_name = "cbv/timesheet/task_timesheet.html"
        return context

    def get_queryset(self):
        # The rows follow the signed-in user, as in the list of all time sheets:
        # everything for a manager of the task or project, else the own entries.
        return super().get_queryset().filter(task_id=self.kwargs.get("task_id"))


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.add_timesheet"), name="dispatch"
)
class TimeSheetFormView(HorillaFormView):
    """
    form view for create project
    """

    form_class = TimeSheetForm
    model = TimeSheet
    new_display_title = _("Create") + " " + model._meta.verbose_name

    def dispatch(self, request, *args, **kwargs):
        # This endpoint returns only the modal form fragment; a genuine
        # top-level browser navigation/reload should land on the real
        # Timesheet page instead of showing the raw, unstyled fragment.
        if request.headers.get("Sec-Fetch-Mode") == "navigate":
            return redirect(reverse("view-time-sheet"))
        pk = kwargs.get("pk")
        if pk:
            timesheet = TimeSheet.objects.filter(pk=pk).first()
            if timesheet is not None and not can_change_timesheet(
                request.user, timesheet
            ):
                return handle_no_permission(request)
        task_id = kwargs.get("task_id")
        if task_id:
            task = Task.objects.filter(pk=task_id).first()
            if task is not None and not (
                holds_permission_on(request.user, "project.add_timesheet", task)
                or can_view_task(request.user, task)
            ):
                return handle_no_permission(request)
        if request.method == "POST" and not self._may_log(request, pk):
            return handle_no_permission(request)
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def _may_log(request, pk):
        """The employee and task on the submitted form must be ones the user
        may log time for (the dropdowns are narrowed only when rendered)."""
        employee = Employee.objects.filter(
            pk=request.POST.get("employee_id") or 0
        ).first()
        task_value = request.POST.get("task_id")
        task = None
        if task_value and str(task_value).isdigit():
            task = Task.objects.filter(pk=task_value).first()
        if task is None or employee is None:
            # let the form report the missing field; nothing is saved
            return True
        project_value = request.POST.get("project_id")
        if project_value and str(project_value) != str(task.project_id):
            return False
        perm = "project.change_timesheet" if pk else "project.add_timesheet"
        return can_log_time(request.user, employee, task, perm)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.dynamic_create_fields = [
            ("task_id", DynamicTaskCreateFormView),
        ]
        if self.request.user.has_perm("project.add_project"):
            self.dynamic_create_fields.append(
                ("project_id", DynamicProjectCreationFormView)
            )

    form_class = TimeSheetForm
    model = TimeSheet
    new_display_title = _("Create") + " " + model._meta.verbose_name
    # template_name = "cbv/timesheet/form.html"

    def get_initial(self) -> dict:
        initial = super().get_initial()
        task_id = self.kwargs.get("task_id")
        if task_id:
            task = Task.find(task_id)
            if not task:
                return initial
            project_id = task.project
            initial["project_id"] = project_id.id
            initial["task_id"] = task.id
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        task_id = self.kwargs.get("task_id")
        user_employee_id = self.request.user.employee_get.id
        project = None
        if task_id:
            task = Task.objects.filter(id=task_id).first()
            if task:
                project = task.project
                employee = Employee.objects.filter(id=user_employee_id)

        if self.form.instance.pk:
            task_id = self.form.instance.task_id.id
            project = self.form.instance.project_id
            tasks = Task.objects.filter(project=project)
            employee = Employee.objects.filter(id=user_employee_id)
            task = Task.objects.get(id=task_id)
            self.form.fields["task_id"].queryset = tasks
            self.form.fields["task_id"].choices = [
                (item.id, item.title) for item in tasks
            ]
            self.form.fields["task_id"].choices.append(
                ("dynamic_create", _("Create %(label)s") % {"label": _("Task")})
            )
            task_id = self.request.GET.get("task_id")
            self.form_class.verbose_name = _("Update Timesheet")
        # If the timesheet create from task or project
        if project:
            if self.request.user.is_superuser or holds_permission_on(
                self.request.user, "project.add_project", project
            ):
                members = (
                    project.managers.all()
                    | task.task_members.all()
                    | task.task_managers.all()
                ).distinct()
            elif employee.first() in project.managers.all():
                members = (
                    employee | task.task_members.all() | task.task_managers.all()
                ).distinct()
            elif employee.first() in task.task_managers.all():
                members = (employee | task.task_members.all()).distinct()
            else:
                members = employee
            if task_id:
                self.form.fields["project_id"].widget = forms.HiddenInput()
                self.form.fields["task_id"].widget = forms.HiddenInput()
            self.form.fields["employee_id"].queryset = members

        # If the timesheet create directly
        else:
            employee = self.request.user.employee_get
            if self.request.user.has_perm("project.add_timesheet"):
                projects = Project.objects.all()
            else:
                projects = (
                    Project.objects.filter(managers=employee)
                    | Project.objects.filter(
                        id__in=Task.objects.filter(task_managers=employee).values_list(
                            "project", flat=True
                        )
                    )
                    | Project.objects.filter(
                        id__in=Task.objects.filter(task_members=employee).values_list(
                            "project", flat=True
                        )
                    )
                ).distinct()
            self.form.fields["project_id"].queryset = projects
        return context

    def _may_save(self, form):
        """The rule of ``_may_log`` on what the form read from the request: it also
        accepts an id that is written in another way."""
        task = form.cleaned_data.get("task_id")
        employee = form.cleaned_data.get("employee_id")
        project = form.cleaned_data.get("project_id")
        if task is None or employee is None:
            return False
        if project is not None and project.pk != task.project_id:
            return False
        perm = (
            "project.change_timesheet" if form.instance.pk else "project.add_timesheet"
        )
        return can_log_time(self.request.user, employee, task, perm)

    def form_valid(self, form: TimeSheetForm) -> HttpResponse:
        if form.is_valid():
            if not self._may_save(form):
                return handle_no_permission(self.request)
            if form.instance.pk:
                message = _(f"{self.form.instance} Updated")
            else:
                message = _("New timesheet created")
            form.save()
            messages.success(self.request, _(message))
            return self.HttpResponse()
        return super().form_valid(form)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_timesheet"), name="dispatch"
)
class TimeSheetCardView(HorillaCardView):
    """
    For card view
    """

    model = TimeSheet
    filter_class = TimeSheetFilter
    records_per_page = 20

    def get_queryset(self):
        queryset = (
            super()
            .get_queryset()
            .select_related(
                "employee_id",
                "employee_id__employee_work_info",
                "employee_id__employee_work_info__company_id",
                "project_id",
                "task_id",
            )
        )
        everything = queryset
        if not holds_everywhere(self.request.user, "project.view_timesheet"):
            employee = self.request.user.employee_get
            queryset = queryset.filter(
                Q(task_id__task_managers=employee)
                | Q(project_id__managers=employee)
                | Q(employee_id=employee)
            ).distinct()
            queryset = rows_or_own(
                self.request.user, everything, queryset, "project.view_timesheet"
            )
        return queryset

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("time-sheet-card")
        self.actions = [
            {
                "action": _("Edit"),
                "attrs": """
                         hx-get='{get_update_url}'
                         hx-target='#genericModalBody'
                         data-toggle="oh-modal-toggle"
                         data-target="#genericModal"
                         class="oh-dropdown__link"
                         """,
            },
            {
                "action": _("Delete"),
                "attrs": """
                onclick="
                            event.stopPropagation()
                            deleteItem({get_delete_url});
                            "
                            class="oh-dropdown__link oh-dropdown__link--danger"
                """,
            },
        ]

    details = {
        "image_src": "employee_id__get_avatar",
        "title": "{employee_id}",
        "subtitle": format_lazy(
            "<b>{date_str}</b> <br>"
            "{project_str} : <b>{project}</b> <br>"
            "<b>{task}</b> |  {time_str} : <b>{time}</b>",
            date_str=localize("{date}"),
            project_str=_("Project"),
            project="{project_id}",
            time_str=_("Time Spent"),
            task="{task_id}",
            time="{time_spent}",
        ),
    }

    card_status_class = "status-{status}"

    card_status_indications = [
        (
            "in-progress--dot",
            _("In progress"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('in_Progress');
                $('#applyFilter').click();

            "
            """,
        ),
        (
            "completed--dot",
            _("Completed"),
            """
            onclick="
                $('#applyFilter').closest('form').find('[name=status]').val('completed');
                $('#applyFilter').click();

            "
            """,
        ),
    ]
    show_quick_date_filters = True
    quick_date_fields = ("date", "start_from", "end_till")

    card_attrs = """
                hx-get='{detail_view}?instance_ids={ordered_ids}'
                hx-target="#genericModalBody"
                data-target="#genericModal"
                data-toggle="oh-modal-toggle"
                """


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_timesheet"), name="dispatch"
)
class TimeSheetDetailView(RecordAccessMixin, HorillaDetailedView):
    """
    detail view of the page
    """

    record_rule = staticmethod(can_view_timesheet)

    model = TimeSheet
    title = _("Details")
    header = {
        "title": "employee_id",
        "subtitle": "project_id",
        "avatar": "employee_id__get_avatar",
    }
    action_method = "detail_actions"

    @cached_property
    def body(self):
        get_field = self.model()._meta.get_field
        return [
            (get_field("task_id").verbose_name, "task_id"),
            (get_field("date").verbose_name, "date"),
            (get_field("time_spent").verbose_name, "time_spent"),
            (get_field("status").verbose_name, "get_status_display"),
            (get_field("description").verbose_name, "description"),
        ]

    cols = {
        "description": 12,
    }
