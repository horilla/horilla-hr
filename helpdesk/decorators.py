from django.contrib import messages
from django.shortcuts import render
from django.utils.translation import gettext as _

from base.methods import check_manager
from helpdesk.models import Ticket
from horilla.company_scope import holds_permission_on
from horilla.http.response import HorillaRedirect
from horilla.http.values import request_values
from horilla.write_rules import rule_passed

decorator_with_arguments = (
    lambda decorator: lambda *args, **kwargs: lambda func: decorator(
        rule_passed(func, decorator, args, kwargs), *args, **kwargs
    )
)


@decorator_with_arguments
def ticket_owner_can_enter(function, perm: str, model: object, manager_access=False):
    from employee.models import Employee, EmployeeWorkInformation

    """
    Only the users with permission, or the owner, or employees manager can enter,
    If manager_access:True then all the managers can enter
    """

    def _function(request, *args, **kwargs):
        if kwargs:
            instance_id = kwargs[list(kwargs.keys())[0]]
        else:
            # Some routes (e.g. comment-edit/) carry no URL kwargs and name the
            # instance as <model>_id. Read it the way the view reads it, so
            # that the check and the action are about the same record.
            instance_id = request_values(request).get(f"{model.__name__.lower()}_id")
        ticket = None
        if model == Employee:
            employee = Employee.objects.get(id=instance_id)
        else:
            try:
                instance = model.objects.get(id=instance_id)
                employee = instance.employee_id
            except:
                messages.error(request, _("Sorry, something went wrong!"))
                return HorillaRedirect(request)
            # The assignee and creator rules are about a ticket: the instance
            # itself, or the ticket a comment or claim belongs to. ``instance_id``
            # is only a ticket id when the instance is a ticket.
            if isinstance(instance, Ticket):
                ticket = instance
            else:
                ticket = getattr(instance, "ticket", None) or getattr(
                    instance, "ticket_id", None
                )
                if not isinstance(ticket, Ticket):
                    ticket = None
        can_enter = (
            request.user.employee_get == employee
            or holds_permission_on(request.user, perm, employee)
            or check_manager(request.user.employee_get, employee)
            or (
                EmployeeWorkInformation.objects.filter(
                    reporting_manager_id__employee_user_id=request.user
                ).exists()
                if manager_access
                else False
            )
            or (
                ticket is not None
                and (
                    ticket.assigned_to.filter(id=request.user.employee_get.id).exists()
                    or ticket.created_by == request.user
                )
            )
        )
        if can_enter:
            return function(request, *args, **kwargs)
        return render(request, "no_perm.html")

    return _function
