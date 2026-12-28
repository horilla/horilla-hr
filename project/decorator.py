from django.utils.translation import gettext_lazy as _

from horilla.company_scope import holds_permission_on
from horilla.http import HorillaRedirect
from horilla.write_rules import rule_passed
from project.methods import any_project_manager, any_task_manager, any_task_member

from .models import Project, ProjectStage, Task

decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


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


@decorator_with_arguments
def project_update_permission(function=None, *args, **kwargs):
    def check_project_member(
        request,
        project_id=None,
        *args,
        **kwargs,
    ):
        """
        This method is used to check the employee is project member or not
        """
        project = Project.objects.filter(id=project_id).first()
        if not project:
            return HorillaRedirect(request, message=_("Project not found"))
        employee = request.user.employee_get
        if (
            holds_permission_on(request.user, "project.change_project", project)
            or employee in project.managers.all()
            or any(
                employee in task.task_managers.all() for task in project.task_set.all()
            )
            or any(
                employee in task.task_members.all() for task in project.task_set.all()
            )
        ):
            return function(request, *args, project_id=project_id, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))
        # return function(request, *args, **kwargs)

    return check_project_member


@decorator_with_arguments
def project_delete_permission(function=None, *args, **kwargs):
    def is_project_manager(
        request,
        project_id=None,
        *args,
        **kwargs,
    ):
        """
        This method is used to check the employee is project manager or not
        """
        project = Project.find(project_id)
        if not project:
            return HorillaRedirect(request, message=_("Project not found"))
        if (
            request.user.employee_get in project.managers.all()
            or request.user.is_superuser
        ):
            return function(request, *args, project_id=project_id, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))

    return is_project_manager


@decorator_with_arguments
def project_stage_update_permission(function=None, *args, **kwargs):
    def check_project_member(
        request,
        stage_id=None,
        *args,
        **kwargs,
    ):
        """
        This method is used to check the employee is project stage member or not
        """
        stage = ProjectStage.objects.filter(id=stage_id).first()
        if not stage:
            return HorillaRedirect(request, message=_("Project stage not found"))
        project = stage.project
        if (
            holds_permission_on(request.user, "project.change_project", project)
            or holds_permission_on(request.user, "project.change_task", project)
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
            return function(request, *args, stage_id=stage_id, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))
        # return function(request, *args, **kwargs)

    return check_project_member


@decorator_with_arguments
def project_stage_delete_permission(function=None, *args, **kwargs):
    def is_project_manager(
        request,
        stage_id=None,
        *args,
        **kwargs,
    ):
        """
        This method is used to check the employee is project stage manager or not
        """
        stage = ProjectStage.objects.filter(id=stage_id).first()
        if not stage:
            return HorillaRedirect(request, message=_("Project stage not found"))
        project = stage.project
        if (
            request.user.employee_get in project.managers.all()
            or request.user.is_superuser
        ):
            return function(request, *args, stage_id=stage_id, **kwargs)
        return HorillaRedirect(request, message=_("You don't have permission."))

    return is_project_manager


@decorator_with_arguments
def task_update_permission(function=None, *args, **kwargs):
    def is_task_member(request, task_id):
        """
        This method is used to check the employee is task member or not
        """
        task = Task.find(task_id)
        if not task:
            return HorillaRedirect(request, message=_("Task not found"))
        project = task.project

        if (
            holds_permission_on(request.user, "project.change_task", project)
            or holds_permission_on(request.user, "project.change_project", project)
            or request.user.employee_get in task.task_managers.all()
            or request.user.employee_get in task.task_members.all()
            or request.user.employee_get in project.managers.all()
        ):
            return function(request, *args, task_id=task_id, **kwargs)

        return HorillaRedirect(request, message=_("You don't have permission."))

    return is_task_member


@decorator_with_arguments
def task_delete_permission(function=None, *args, **kwargs):
    def is_task_manager(request, task_id):
        """
        This method is used to check the employee is task manager or not
        """
        task = Task.find(task_id)
        if not task:
            return HorillaRedirect(request, message=_("Task not found"))
        project = task.project

        if (
            request.user.is_superuser
            or request.user.employee_get in task.task_managers.all()
            or request.user.employee_get in project.managers.all()
        ):
            return function(request, task_id=task_id)

        return HorillaRedirect(request, message=_("You don't have permission."))

    return is_task_manager
