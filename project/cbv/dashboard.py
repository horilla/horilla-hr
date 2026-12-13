"""
Dashbord of project
"""

import calendar
import datetime
from typing import Any

from django.db.models import Count, Q
from django.db.models.query import QuerySet
from django.urls import resolve, reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from horilla_views.cbv_methods import RecordAccessMixin, login_required
from horilla_views.generic.cbv.views import HorillaDetailedView, HorillaListView
from project.cbv.cbv_decorators import is_projectmanager_or_member_or_perms
from project.filters import ProjectFilter
from project.methods import can_view_project
from project.models import Project


@method_decorator(login_required, name="dispatch")
@method_decorator(
    is_projectmanager_or_member_or_perms("project.view_project"), name="dispatch"
)
class ProjectsDueInMonth(HorillaListView):

    model = Project
    filter_class = ProjectFilter
    bulk_select_option = False
    columns = [(_("Project"), "title", "get_avatar")]
    show_filter_tags = False
    show_toggle_form = False

    def get_queryset(self):
        queryset = super().get_queryset()
        if not self.request.user.has_perm("project.view_project"):
            employee = self.request.user.employee_get
            task_filter = queryset.filter(
                Q(task__task_members=employee) | Q(task__task_manager=employee)
            )
            project_filter = queryset.filter(Q(manager=employee))
            queryset = task_filter | project_filter
            today = datetime.date.today()
            first_day = today.replace(day=1)
            last_day = calendar.monthrange(today.year, today.month)[1]
            last_day_of_month = today.replace(day=last_day)
            queryset = queryset.filter(
                Q(end_date__gte=first_day) & Q(end_date__lte=last_day_of_month)
            ).exclude(status="expired")
        return queryset

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.search_url = reverse("projects-due-in-this-month")

    row_attrs = """
        hx-get='{get_detail_url}?instance_ids={ordered_ids}'
        hx-target="#genericModalBody"
        data-target="#genericModal"
        data-toggle="oh-modal-toggle"
    """


@method_decorator(login_required, name="dispatch")
class ProjectDetailView(RecordAccessMixin, HorillaDetailedView):
    """
    detail view of the projects
    """

    record_rule = staticmethod(can_view_project)

    model = Project
    title = _("Details")
    header = {"title": "title", "subtitle": "", "avatar": "get_avatar"}

    cols = {
        "get_managers": 12,
        "description": 12,
    }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        instance_id = resolve(self.request.path_info).kwargs.get("pk")
        employee = self.request.user.employee_get
        project = Project.objects.filter(id=instance_id).first()
        if not project:
            return context
        if (
            employee in project.managers.all()
            or any(
                employee in task.task_managers.all() for task in project.task_set.all()
            )
            or any(
                employee in task.task_members.all() for task in project.task_set.all()
            )
            or self.request.user.has_perm("project.view_project")
        ):
            self.actions = [
                {
                    "action": _("View Project"),
                    "icon": "create-outline",
                    "attrs": """
                    class = "oh-btn oh-btn--light-bkg w-100"
                    {redirect}
                """,
                }
            ]
        context["actions"] = self.actions
        return context

    def get_queryset(self) -> QuerySet[Any]:
        queryset = super().get_queryset()
        queryset = queryset.annotate(task_count=Count("task"))
        return queryset

    @cached_property
    def body(self):
        get_field = self.model()._meta.get_field
        return [
            (get_field("managers").verbose_name, "get_managers"),
            (get_field("status").verbose_name, "get_status_display"),
            (_("No of Tasks"), "task_count"),
            (get_field("start_date").verbose_name, "start_date"),
            (get_field("end_date").verbose_name, "end_date"),
            (get_field("document").verbose_name, "get_document_html"),
            (get_field("description").verbose_name, "description"),
        ]
