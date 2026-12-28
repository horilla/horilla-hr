"""
This page handles the cbv methods for project stages
"""

import logging
from typing import Any

from django.contrib import messages
from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _

from horilla.http import HorillaRedirect
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import login_required
from horilla_views.generic.cbv.views import HorillaFormView

# from project.decorator import project_delete_permission
from project.forms import ProjectStageForm
from project.methods import can_manage_project_content, manageable_projects
from project.models import Project, ProjectStage

logger = logging.getLogger(__name__)


@method_decorator(login_required, name="dispatch")
# @method_decorator(project_delete_permission, name="dispatch")
class ProjectStageCreateForm(HorillaFormView):
    """
    form view fro create and edit stages
    """

    # post(): the permission or a manager of the project.
    write_rule = "manager of the project"
    form_class = ProjectStageForm
    model = ProjectStage
    new_display_title = _("Create Project Stage")

    def post(self, request, *args, pk=None, **kwargs):
        # The check below used to guard only opening the form: any employee could
        # create stages in, rename or move the stages of any project. Saving needs
        # standing in the project the stage is in now AND the one it is posted to.
        pk = pk or self.kwargs.get("pk")
        projects = []
        if pk:
            stage = ProjectStage.objects.filter(pk=pk).first()
            if stage is None:
                return handle_no_permission(request)
            projects.append(stage.project)
        posted = Project.objects.filter(pk=request.POST.get("project") or 0).first()
        if posted is None and self.kwargs.get("project_id"):
            posted = Project.objects.filter(pk=self.kwargs["project_id"]).first()
        if posted is not None:
            projects.append(posted)
        perm = "project.change_projectstage" if pk else "project.add_projectstage"
        if not projects or not all(
            can_manage_project_content(request.user, project, perm)
            for project in projects
        ):
            return handle_no_permission(request)
        return super().post(request, *args, pk=pk, **kwargs)

    def get(self, request, *args, pk=None, **kwargs):
        # Opening the form follows the rule of saving it, for every project the
        # request names: the one of the stage and the one the form is opened for.
        stage_id = pk or self.kwargs.get("pk")
        project_ids = [
            value
            for value in (
                request.GET.get("project_id"),
                request.GET.get("project"),
                self.kwargs.get("project_id"),
            )
            if value
        ]
        if not all(
            str(value).isascii() and str(value).isdecimal() for value in project_ids
        ):
            return HorillaRedirect(request, message=_("Something went wrong!"))
        projects = list(Project.objects.filter(id__in=project_ids))
        if len(projects) != len({str(value) for value in project_ids}):
            return HorillaRedirect(request, message=_("Something went wrong!"))
        if stage_id:
            stage = ProjectStage.objects.filter(id=stage_id).first()
            if stage is None:
                return HorillaRedirect(request, message=_("Something went wrong!"))
            projects.append(stage.project)
        perm = "project.change_projectstage" if stage_id else "project.add_projectstage"
        if not all(
            can_manage_project_content(request.user, project, perm)
            for project in projects
        ):
            return handle_no_permission(request)
        return super().get(request, *args, pk=pk, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        project_id = self.kwargs.get("project_id")
        if project_id:
            project = Project.objects.get(id=project_id)
            self.form.fields["project"].initial = project
        if self.form.instance.pk:
            self.form_class.verbose_name = _("Update Project Stage")
        return context

    def form_valid(self, form: ProjectStageForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                project_id = self.form.cleaned_data["project"].id
                message = _(f"{self.form.instance} Updated")
            else:
                project_id = self.kwargs.get("project_id")
                message = _("New project stage created")
            form.save()
            messages.success(self.request, message)
            return self.HttpResponse(
                f"<span hx-get='/project/task-filter/{project_id}' hx-trigger='load' hx-target='#viewContainer'></span>"
            )
        return super().form_valid(form)


from django import forms


@method_decorator(login_required, name="dispatch")
class StageDynamicCreateForm(ProjectStageCreateForm):
    """
    dynamic create form for stage
    """

    is_dynamic_create_view = True
    template_name = HorillaFormView.template_name

    def get_initial(self):
        initial = super().get_initial()
        project = self.request.GET.get("project")
        initial["project"] = project
        return initial

    def init_form(self, *args, data, files, instance=None, **kwargs):
        initial = self.get_initial()
        form = super().init_form(
            *args, data=data, files=files, instance=instance, initial=initial, **kwargs
        )
        if not initial.get("project"):
            form.fields["project"].widget = forms.Select(
                attrs={"class": "oh-select oh-select-2 w-100 oh-select2"}
            )
            form.fields["project"].queryset = manageable_projects(
                self.request.user, "project.add_projectstage"
            )

        return form

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        project_id = self.request.GET.get("project_id")
        if not project_id:
            project_id = self.request.GET.get("project")
        if project_id:
            project = Project.objects.get(id=project_id)
            self.form.fields["project"].initial = project
            self.form.fields["project"].choices = [(project.id, project.title)]
        return context

    def form_valid(self, form: ProjectStageForm) -> HttpResponse:
        if form.is_valid():
            if form.instance.pk:
                message = _(f"{self.form.instance} Updated")
            else:
                message = _("New project stage created")
            form.save()
            messages.success(self.request, _(message))
            return self.HttpResponse()
        return super().form_valid(form)
