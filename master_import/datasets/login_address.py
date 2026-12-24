"""The one place where an import changes the sign-in address of an existing account."""

from django.core.exceptions import PermissionDenied

from employee.models import Employee, EmployeeWorkInformation
from horilla.login_address import change_login_address
from horilla_auth.models import HorillaUser


def change_person_address(actor, employee, address):
    """Give ``employee`` a new e-mail address, which is also the sign-in name.

    Takes ``employee.change_employee``. Whether the login address may follow is
    decided by horilla/login_address.py, which also tells the old address.
    """
    if actor is None or not actor.has_perm("employee.change_employee"):
        raise PermissionDenied("You may not change the sign-in address of this person.")
    account = employee.employee_user_id
    if account is not None:
        change_login_address(actor, account, address)
        HorillaUser.objects.filter(pk=account.pk).update(username=address)
    Employee.objects.entire().filter(pk=employee.pk).update(email=address)
    EmployeeWorkInformation.objects.entire().filter(employee_id=employee).update(
        email=address
    )
