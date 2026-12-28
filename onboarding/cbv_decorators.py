from employee.models import Employee
from horilla.company_scope import holds_permission_on
from horilla.horilla_middlewares import _thread_locals
from horilla.methods import handle_no_permission
from horilla_views.cbv_methods import decorator_with_arguments
from onboarding.models import OnboardingStage, OnboardingTask
from recruitment.models import Recruitment


@decorator_with_arguments
def recruitment_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = Recruitment.objects.filter(recruitment_managers=employee).exists()
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


@decorator_with_arguments
def stage_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = (
            OnboardingStage.objects.filter(employee_id=employee)
            or Recruitment.objects.filter(recruitment_managers=employee).exists()
        )
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


@decorator_with_arguments
def all_manager_can_enter(function, perm):
    """
    This method is used to check permission of employee for enter to the function
    """

    def _function(self, *args, **kwargs):
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        employee = Employee.objects.filter(employee_user_id=user).first()
        is_manager = (
            OnboardingTask.objects.filter(employee_id=employee).exists()
            or OnboardingStage.objects.filter(employee_id=employee)
            or Recruitment.objects.filter(recruitment_managers=employee).exists()
        )
        if user.has_perm(perm) or is_manager:
            return function(self, *args, **kwargs)

        return handle_no_permission(request)

    return _function


def can_view_onboarding_candidate(user, candidate):
    """The view permission, or a manager of the candidate's recruitment, of the
    onboarding stage they are in, or of one of their onboarding tasks."""
    if holds_permission_on(
        user, "recruitment.view_recruitment", candidate
    ) or holds_permission_on(user, "recruitment.view_candidate", candidate):
        return True
    employee = Employee.objects.filter(employee_user_id=user).first()
    if employee is None:
        return False
    return (
        Recruitment.objects.filter(
            pk=candidate.recruitment_id_id, recruitment_managers=employee
        ).exists()
        or OnboardingStage.objects.filter(
            employee_id=employee, candidate__candidate_id=candidate
        ).exists()
        or OnboardingTask.objects.filter(
            employee_id=employee, candidatetask__candidate_id=candidate
        ).exists()
    )
