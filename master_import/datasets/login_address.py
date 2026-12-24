"""The one place where an import changes the sign-in address of an existing account."""

from django.core.exceptions import PermissionDenied

from employee.models import Employee, EmployeeWorkInformation
from horilla.privilege import can_modify_account
from horilla_auth.models import HorillaUser


def change_login_address(actor, employee, address):
    """Give ``employee`` a new e-mail address, which is also the sign-in name.

    A superuser may do this, or a holder of ``employee.change_employee`` for an
    account that has no more privileges than their own.
    """
    account = employee.employee_user_id
    if not (
        actor is not None
        and actor.has_perm("employee.change_employee")
        and can_modify_account(actor, account)
    ):
        raise PermissionDenied("You may not change the sign-in address of this person.")
    Employee.objects.entire().filter(pk=employee.pk).update(email=address)
    if account is not None:
        HorillaUser.objects.filter(pk=account.pk).update(
            username=address, email=address
        )
    EmployeeWorkInformation.objects.entire().filter(employee_id=employee).update(
        email=address
    )
