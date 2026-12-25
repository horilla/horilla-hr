from django.contrib import messages
from django.utils.translation import gettext as _

from horilla.horilla_middlewares import _thread_locals
from horilla.write_rules import rule_passed
from horilla.http import HorillaRedirect
from project.methods import (
    any_project_manager,
    any_task_manager,
    any_task_member,
    has_subordinates,
)

# from project.sidebar import has_subordinates


decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator.__name__, args, kwargs), *args, **kwargs
    )
)


@decorator_with_arguments
def is_projectmanager_or_member_or_perms(function, perm):
    def _function(self, *args, **kwargs):
        """
        This method is used to check the employee is project manager or not
        """
        request = getattr(_thread_locals, "request")
        if not getattr(self, "request", None):
            self.request = request
        user = request.user
        if (
            user.has_perm(perm)
            or any_project_manager(user)
            or any_task_manager(user)
            or any_task_member(user)
        ):
            return function(self, *args, **kwargs)
        messages.info(request, _("You don't have permission."))
        return HorillaRedirect(request)

    return _function
