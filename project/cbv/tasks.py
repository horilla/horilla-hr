"""
This page handles the cbv methods for task page
"""

import logging
from typing import Any

from django import forms
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from base.methods import get_subordinates
from employee.models import Employee
from horilla.company_scope import holds_everywhere, holds_permission_on, rows_or_own
from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import RecordAccessMixin, login_required
from horilla_views.generic.cbv.kanban import HorillaKanbanView
from horilla_views.generic.cbv.views import (
    HorillaDetailedView,
    HorillaFormView,
    HorillaListView,
    HorillaNavView,
    TemplateView,
)
from project.cbv.cbv_decorators import is_projectmanager_or_member_or_perms
from project.cbv.project_stage import StageDynamicCreateForm
from project.cbv.projects import DynamicProjectCreationFormView
from project.filters import TaskAllFilter
from project.forms import TaskAllForm
from project.methods import (
    can_change_task,
    can_manage_project_content,
    can_view_task,
    employees_for_project,
)
from project.models import Project, ProjectStage, Task
from project.templatetags.taskfilters import task_crud_perm

logger = logging.getLogger(__name__)


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms(perm="project.view_task"), name="dispatch"
)
class TasksTemplateView(TemplateView):
    """
    view page of the task page
    """

    template_name = "cbv/tasks/task_template_view.html"


@method_decorator(login_required, name="dispatch")
class TaskListView(HorillaListView):
    """
    list view of the page
    """

    model = Task
    filter_class = TaskAllFilter
    action_method = "actions"

    header_attrs = {
        "action": """style="width:150px !important;" """,
    }

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "task-list-container"
        self.search_url = reverse("tasks-list-view")

    def get_queryset(self):
        queryset = super().get_queryset()
        active = (
            True
            if self.request.GET.get("is_active", True)
            in ["unknown", "True", "true", True]
            else False
        )
        queryset = queryset.filter(is_active=active)
        everything = queryset
        if not holds_everywhere(self.request.user, "project.view_task"):
            employee_id = self.request.user.employee_get
            subordinates = get_subordinates(self.request)
            subordinate_ids = [subordinate.id for subordinate in subordinates]
            project = queryset.filter(
                Q(project__managers=employee_id)
                | Q(project__managers__in=subordinate_ids)
            )
            queryset = (
                queryset.filter(
                    Q(task_members=employee_id)
                    | Q(task_managers=employee_id)
                    | Q(task_members__in=subordinate_ids)
                    | Q(task_managers__in=subordinate_ids)
                )
                | project
            )
            queryset = rows_or_own(
                self.request.user, everything, queryset, "project.view_task"
            )
        return queryset.distinct()

    @cached_property
    def columns(self):
        get_field = self.model()._meta.get_field
        return [
            (get_field("title").verbose_name, "title"),
            (get_field("project").verbose_name, "project"),
            (get_field("stage").verbose_name, "stage"),
            (get_field("task_managers").verbose_name, "get_managers"),
            (get_field("task_members").verbose_name, "get_members"),
            (get_field("end_date").verbose_name, "end_date"),
            (get_field("status").verbose_name, "get_status_display"),
            (get_field("description").verbose_name, "get_description"),
        ]

    @cached_property
    def sortby_mapping(self):
        get_field = self.model()._meta.get_field
        return [
            (get_field("title").verbose_name, "title"),
            (get_field("project").verbose_name, "project__title"),
            (get_field("stage").verbose_name, "stage"),
            (get_field("end_date").verbose_name, "end_date"),
            (get_field("status").verbose_name, "status"),
        ]

    row_status_class = "status-{status}"

    row_attrs = """
        hx-get='{task_detail_view}?instance_ids={ordered_ids}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """

    nested_group_by_fields = [
        "project",
        "stage",
        "status",
        "is_active",
        "start_date",
        "end_date",
    ]

    row_status_indications = [
        (
            "todo--dot",
            _("To Do"),
            """
                onclick="
                    $('#applyFilter').closest('form').find('[name=status]').val('to_do');
                    $('#applyFilter').click();
                "
            """,
        ),
        (
            "in-progress--dot",
            _("In progress"),
            """
                onclick="
                    $('#applyFilter').closest('form').find('[name=status]').val('in_progress');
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
        (
            "expired--dot",
            _("Expired"),
            """
                onclick="
                    $('#applyFilter').closest('form').find('[name=status]').val('expired');
                    $('#applyFilter').click();
                "
            """,
        ),
    ]
    show_quick_date_filters = True
    quick_date_fields = ("end_date", "end_from", "end_till")


@method_decorator(login_required, name="dispatch")
class TasksNavBar(HorillaNavView):
    """
    navbar of teh page
    """

    group_by_fields = [
        "project",
        "stage",
        "status",
    ]
    default_group_by = "status"

    nested_group_by_fields = [
        "project",
        "stage",
        "status",
        "is_active",
        "start_date",
        "end_date",
    ]
    filter_form_context_name = "form"
    filter_instance = TaskAllFilter()
    search_swap_target = "#listContainer"
    filter_body_template = "cbv/tasks/task_filter.html"
    modern_filter = True

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("tasks-card-view")
        self.view_types = [
            {
                "type": "card",
                "icon": "grid-outline",
                "url": reverse("tasks-card-view"),
                "attrs": f"""
                    title ='{_("Card")}'
                """,
            },
            {
                "type": "list",
                "icon": "list-outline",
                "url": reverse("tasks-list-view"),
                "attrs": f"""
                    title ='{_("List")}'
                """,
            },
        ]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        employee = self.request.user.employee_get
        projects = Project.objects.all()
        managers = [
            manager for project in projects for manager in project.managers.all()
        ]
        if employee in managers or self.request.user.has_perm("project.add_task"):
            self.create_attrs = f"""
                onclick = "event.stopPropagation();"
                data-toggle="oh-modal-toggle"
                data-target="#genericModal"
                hx-target="#genericModalBody"
                hx-get="{reverse('create-task-all')}"
            """

        if self.request.user.has_perm("project.view_task"):
            self.actions = [
                {
                    "action": _("Archive"),
                    "attrs": """
                        id="archiveTask",
                        style="cursor: pointer;"
                    """,
                },
                {
                    "action": _("Un-Archive"),
                    "attrs": """
                        id="unArchiveTask",
                        style="cursor: pointer;"
                    """,
                },
                {
                    "action": _("Delete"),
                    "attrs": """
                        class="oh-dropdown__link--danger"
                        data-action = "delete"
                        id="deleteTask"
                        style="cursor: pointer; color:red !important"
                    """,
                },
            ]
        context["actions"] = self.actions
        context["create_attrs"] = self.create_attrs
        return context


@method_decorator(login_required, name="dispatch")
class TaskCreateForm(HorillaFormView):
    """
    Form view for create and update tasks
    """

    # post(): the permission, or a manager of the project or of the task.
    write_rule = "manager of the project or task"
    model = Task
    form_class = TaskAllForm
    template_name = "cbv/tasks/task_form.html"
    new_display_title = _("Create") + " " + model._meta.verbose_name

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if self.request.user.has_perm("project.view_task"):
            self.dynamic_create_fields = [
                ("project", DynamicProjectCreationFormView),
                ("stage", StageDynamicCreateForm, ["project"]),
            ]

    def _may_write(self, request, pk):
        """The rule ``get`` applies to opening the form, applied to saving it.

        The check used to be only in ``get``; the inherited ``post`` saved for
        anyone, so any employee could rewrite a task and appoint themselves its
        manager. What is saved follows the posted project, so that is the project
        the user has to manage (not only the one in the URL).
        """
        user = request.user
        if user.is_superuser:
            return True
        employee = user.employee_get
        posted_project = Project.objects.filter(
            pk=request.POST.get("project") or 0
        ).first()
        posted_stage = ProjectStage.objects.filter(
            pk=request.POST.get("stage") or 0
        ).first()
        if (
            posted_stage
            and posted_project
            and posted_stage.project_id != posted_project.pk
        ):
            return False  # a stage of some other project
        if pk:
            task = Task.objects.filter(pk=pk).first()
            if task is None:
                return False
            if not (
                holds_permission_on(user, "project.change_task", task)
                or task.project.managers.filter(pk=employee.pk).exists()
                or task.task_managers.filter(pk=employee.pk).exists()
            ):
                return False
            if posted_project and posted_project.pk != task.project_id:
                # moving a task into another project needs standing there
                return bool(
                    holds_permission_on(user, "project.add_task", posted_project)
                    or posted_project.managers.filter(pk=employee.pk).exists()
                )
            return True
        project = posted_project
        if project is None and self.kwargs.get("project_id"):
            project = Project.objects.filter(pk=self.kwargs["project_id"]).first()
        if project is None and self.kwargs.get("stage_id"):
            stage = ProjectStage.objects.filter(pk=self.kwargs["stage_id"]).first()
            project = stage.project if stage else None
        if project is None:
            return user.has_perm("project.add_task")
        return bool(
            holds_permission_on(user, "project.add_task", project)
            or project.managers.filter(pk=employee.pk).exists()
        )

    def _may_list(self, request, pk):
        """The stages and people of the project named in the request are shown
        to those who may add tasks to it, or who edit a task it already holds."""
        for key in ("dynamic_project", "project_id"):
            value = request.GET.get(key)
            if not value or value == "dynamic_create":
                continue
            if not (value.isascii() and value.isdecimal()):
                return False
            project = Project.objects.filter(pk=value).first()
            if project is None or can_manage_project_content(
                request.user, project, "project.add_task"
            ):
                continue
            task = Task.objects.filter(pk=pk or 0).first()
            if task is None or task.project_id != project.pk:
                return False
        return True

    def post(self, request, *args, pk=None, **kwargs):
        if not self._may_list(request, pk or self.kwargs.get("pk")):
            return handle_no_permission(request)
        if not self._may_write(request, pk or self.kwargs.get("pk")):
            return handle_no_permission(request)
        return super().post(request, *args, pk=pk, **kwargs)

    def get(self, request, *args, pk=None, **kwargs):
        project_id = self.kwargs.get("project_id")
        stage_id = self.kwargs.get("stage_id")
        task_id = self.kwargs.get("pk")
        if not task_id and not Project.objects.exists():
            messages.error(request, _("Please create a project first."))
            return HorillaRedirect(request)
        if not self._may_list(request, task_id):
            return handle_no_permission(request)

        if project_id:
            project = Project.objects.filter(id=project_id).first()
            if not project:
                messages.error(request, _("Project not found."))
                return HorillaRedirect(request)
        elif stage_id:
            stage = ProjectStage.objects.filter(id=stage_id).first()
            if not stage:
                messages.error(request, _("Stage not found."))
                return HorillaRedirect(request)
            project = stage.project
        elif task_id:
            task = Task.objects.filter(id=task_id).first()
            if not task:
                messages.error(request, _("Task not found."))
                return HorillaRedirect(request)
            project = task.project
        elif not task_id:
            return super().get(request, *args, pk=pk, **kwargs)
        if (
            request.user.employee_get in project.managers.all()
            or request.user.is_superuser
            or holds_permission_on(request.user, "project.add_task", project)
        ):
            self.dynamic_create_fields = [
                ("project", DynamicProjectCreationFormView),
                ("stage", StageDynamicCreateForm),
            ]
            return super().get(request, *args, pk=pk, **kwargs)
        if task_id and can_change_task(request.user, task):
            return super().get(request, *args, pk=pk, **kwargs)
        return handle_no_permission(request)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        project_id = self.kwargs.get("project_id")
        stage_id = self.kwargs.get("stage_id")
        task_id = self.kwargs.get("pk")
        project = None

        dynamic_project_id = self.request.GET.get("dynamic_project")

        if dynamic_project_id and dynamic_project_id != "dynamic_create":
            stages = ProjectStage.objects.filter(project=dynamic_project_id)
            attrs = self.form.fields["stage"].widget.attrs
            attrs["style"] = "width:100% !important;"
            self.form.fields["stage"].choices = (
                [("", _("Select Stage"))]
                + [(stage.pk, stage) for stage in stages]
                + [("dynamic_create", _("Create %(label)s") % {"label": _("Stage")})]
            )
            dynamic_project = Project.objects.filter(id=dynamic_project_id).first()
            employees = employees_for_project(dynamic_project)
            self.form.fields["task_managers"].queryset = employees
            self.form.fields["task_members"].queryset = employees

        if task_id and not dynamic_project_id:
            task = self.form.instance
            stages = task.project.project_stages.all()
            self.form.fields["stage"].choices = (
                [("", _("Select Stage"))]
                + [(stage.pk, stage) for stage in stages]
                + [("dynamic_create", _("Create %(label)s") % {"label": _("Stage")})]
            )

        if stage_id:
            stage = ProjectStage.objects.filter(id=stage_id).first()
            if stage:
                project = stage.project
                self.form.fields["stage"].initial = stage
                self.form.fields["stage"].choices = [(stage.id, stage.title)]
                self.form.fields["stage"].widget = forms.HiddenInput()
                self.form.fields["project"].initial = project
                self.form.fields["project"].choices = [(project.id, project.title)]
                self.form.fields["project"].widget = forms.HiddenInput()
                self.form.initial["project"] = project.pk
                self.form.initial["stage"] = stage.pk
                employees = employees_for_project(project)
                self.form.fields["task_managers"].queryset = employees
                self.form.fields["task_members"].queryset = employees
        elif project_id:
            project = Project.objects.get(id=project_id)
            self.form.fields["project"].initial = project
            self.form.fields["project"].choices = [(project.id, project.title)]
            stages = ProjectStage.objects.filter(project=project)
            self.form.fields["stage"].choices = [
                (stage.id, stage.title) for stage in stages
            ]
            employees = employees_for_project(project)
            self.form.fields["task_managers"].queryset = employees
            self.form.fields["task_members"].queryset = employees
        elif self.form.instance.pk:
            self.form_class.verbose_name = _("Update Task")
            if self.request.GET.get("project_task"):
                self.form.fields["project"].widget = forms.HiddenInput()
                self.form.fields["stage"].widget = forms.HiddenInput()
        else:
            if self.request.user.is_superuser:
                self.dynamic_create_fields = [
                    ("project", DynamicProjectCreationFormView),
                    ("stage", StageDynamicCreateForm, ["project"]),
                ]

        if project:
            if (
                self.request.user.employee_get in project.managers.all()
                or self.request.user.is_superuser
            ):

                self.form.fields["project"].choices.append(
                    (
                        "dynamic_create",
                        _("Create %(label)s") % {"label": _("Project")},
                    )
                )
                self.form.fields["stage"].choices.append(
                    (
                        "dynamic_create",
                        _("Create %(label)s") % {"label": _("Stage")},
                    )
                )

        return context

    def form_valid(self, form: TaskAllForm) -> HttpResponse:
        stage_id = self.kwargs.get("stage_id")
        if form.is_valid():
            if form.instance.pk:
                message = _(f"{self.form.instance} Updated")
            else:
                message = _("New Task created")
            form.save()
            messages.success(self.request, _(message))
            if stage_id or self.request.GET.get("project_task"):
                return HorillaRedirect(self.request)
            return self.HttpResponse("<script>$('#applyFilter').click();</script>")
        return super().form_valid(form)


class DynamicTaskCreateFormView(TaskCreateForm):

    is_dynamic_create_view = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if self.request.GET:
            project_id = self.request.GET.get("project_id")
            if project_id:
                project = Project.objects.get(id=project_id)
                stages = ProjectStage.objects.filter(project__id=project_id)
                self.form.fields["project"].initial = project
                self.form.fields["project"].choices = [(project.id, project.title)]
                self.form.fields["stage"].queryset = stages
                employees = employees_for_project(project)
                self.form.fields["task_managers"].queryset = employees
                self.form.fields["task_members"].queryset = employees
                # self.form.fields["project"].widget = forms.HiddenInput()
        return context


@method_decorator(login_required, name="dispatch")
class TaskDetailView(RecordAccessMixin, HorillaDetailedView):
    """
    detail view of the task page
    """

    record_rule = staticmethod(can_view_task)

    model = Task
    title = _("Task Details")
    action_method = "detail_view_actions"
    header = {"title": "title", "subtitle": "project", "avatar": "get_avatar"}

    @cached_property
    def body(self):
        get_field = self.model()._meta.get_field
        return [
            (get_field("project").verbose_name, "project"),
            (get_field("stage").verbose_name, "stage"),
            (get_field("task_managers").verbose_name, "get_managers"),
            (get_field("task_members").verbose_name, "get_members"),
            (get_field("status").verbose_name, "get_status_display"),
            (get_field("end_date").verbose_name, "end_date"),
            (get_field("allocated_hours").verbose_name, "allocated_hours"),
            ("", "timesheet_progress_col", True),
            (get_field("document").verbose_name, "document_col", True),
            (get_field("description").verbose_name, "description"),
        ]

    cols = {
        "get_managers": 12,
        "get_members": 12,
        "timesheet_progress_col": 12,
        "description": 12,
    }


@method_decorator(login_required, name="dispatch")
class TaskCardView(HorillaKanbanView):
    """
    kanban card view of the page, with tasks arranged into columns by status
    """

    model = Task
    filter_class = TaskAllFilter
    disable_group_by = True
    filter_keys_to_remove = ["field"]
    group_key = "status"
    show_kanban_confirmation = False
    custom_card_content_template = "cbv/tasks/task_card_extra.html"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.view_id = "task-card"
        self.search_url = reverse("tasks-card-view")
        self.actions = [
            {
                "action": _("Edit"),
                "accessibility": "project.cbv.accessibility.task_crud_accessibility",
                "attrs": """
                    data-toggle = "oh-modal-toggle"
                    data-target = "#genericModal"
                    hx-target="#genericModalBody"
                    hx-get ='{get_update_url}'
                    class="oh-dropdown__link"
                    style="cursor: pointer;"
                """,
            },
            {
                "action": _("archive_status"),
                "accessibility": "project.cbv.accessibility.task_crud_accessibility",
                "attrs": """
                    hx-post="{get_archive_url}"
                    hx-target="#listContainer"
                    hx-swap="innerHTML"
                    hx-confirm="Do you want to {archive_status} this task?"
                    onclick="event.stopPropagation()"
                    class="oh-dropdown__link"
                """,
            },
            {
                "action": _("Delete"),
                "accessibility": "project.cbv.accessibility.task_crud_accessibility",
                "attrs": """
                    hx-post="{get_delete_url}"
                    hx-target="#listContainer"
                    hx-swap="innerHTML"
                    hx-confirm="Do you want Delete this Task ?"
                    onclick="event.stopPropagation()"
                    class="oh-dropdown__link oh-dropdown__link--danger"
                """,
            },
        ]

    show_quick_date_filters = True
    quick_date_fields = ("end_date", "end_from", "end_till")

    def has_kanban_change_permission(self):
        # Same rule as drag_and_drop_task, applied per task below.
        return True

    def get_kanban_writable_queryset(self):
        """Tasks the user holds change_task / change_project for, or manages or
        is a member of (directly or through the project)."""
        queryset = self.get_queryset()
        user = self.request.user
        if user.has_perm("project.change_task") or user.has_perm(
            "project.change_project"
        ):
            return queryset
        employee = user.employee_get
        return queryset.filter(
            Q(task_managers=employee)
            | Q(task_members=employee)
            | Q(project__managers=employee)
        ).distinct()

    def get_queryset(self):
        self.queryset = super().get_queryset()
        active = (
            True
            if self.request.GET.get("is_active", True)
            in ["unknown", "True", "true", True]
            else False
        )
        self.queryset = self.queryset.filter(is_active=active)
        everything = self.queryset
        if not holds_everywhere(self.request.user, "project.view_task"):
            employee_id = self.request.user.employee_get
            subordinates = get_subordinates(self.request)
            subordinate_ids = [subordinate.id for subordinate in subordinates]
            project = self.queryset.filter(
                Q(project__managers=employee_id)
                | Q(project__managers__in=subordinate_ids)
            )
            self.queryset = (
                self.queryset.filter(
                    Q(task_members=employee_id)
                    | Q(task_managers=employee_id)
                    | Q(task_members__in=subordinate_ids)
                    | Q(task_managers__in=subordinate_ids)
                )
                | project
            )
            self.queryset = rows_or_own(
                self.request.user, everything, self.queryset, "project.view_task"
            )
        self.queryset = self.queryset.distinct()
        return self.queryset

    details = {
        "image_src": "{get_avatar}",
        "title": "{title}",
        "Project": "{if_project}",
        "Stage": "{stage}",
    }

    kanban_attrs = """
        hx-get='{task_detail_view}?instance_ids={ordered_ids}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """


@method_decorator(login_required, name="dispatch")
class TasksInIndividualView(TaskListView):

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        employee_id = self.request.GET.get("employee_id")
        self.row_attrs = f"""
            hx-get='{{task_detail_view}}?instance_ids={{ordered_ids}}&employee_id={employee_id}'
            hx-target="#genericModalBody"
            data-target="#genericModal"
            data-toggle="oh-modal-toggle"
        """

    def get_queryset(self):
        queryset = super().get_queryset()
        employee_id = self.request.GET.get("employee_id")
        project_id = self.request.GET.get("project_id")
        queryset = queryset.filter(
            Q(task_members=employee_id) | Q(task_managers=employee_id)
        )
        queryset = queryset.filter(project=project_id).distinct()
        return queryset

    sortby_mapping = []
    header_attrs = {
        "title": """ style="width: 150px !important;" """,
    }

    show_filter_tags = False
    row_status_indications = None
    show_quick_date_filters = False
    bulk_select_option = False
    action_method = None
    custom_empty_template = "cbv/projects/compact_empty.html"
