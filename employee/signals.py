"""
signals.py

Keeps the login address in step with the addresses on the employee record.

Every form, serializer and bulk update saves through these two models, so the rule
is applied here once instead of in each of them. horilla/login_address.py decides
whether the signed-in user may move the login address; work without a signed-in
user (a command, a scheduled job) never moves it from here.
"""

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from employee.models import Employee, EmployeeWorkInformation
from horilla.horilla_middlewares import _thread_locals
from horilla.login_address import follow_contact_address, same_address


def _signed_in_user():
    request = getattr(_thread_locals, "request", None)
    user = getattr(request, "user", None)
    return user if user is not None and user.is_authenticated else None


@receiver(pre_save, sender=Employee)
@receiver(pre_save, sender=EmployeeWorkInformation)
def remember_stored_email(sender, instance, raw=False, **_kwargs):
    """Note the address in the database before it is overwritten."""
    instance.__dict__.pop("_stored_email", None)
    if raw or _signed_in_user() is None:
        return
    instance._stored_email = (
        sender._base_manager.filter(pk=instance.pk)
        .values_list("email", flat=True)
        .first()
    )


@receiver(post_save, sender=Employee)
@receiver(post_save, sender=EmployeeWorkInformation)
def move_login_address(sender, instance, **_kwargs):
    """The login address follows an edit of the address it was the same as."""
    if "_stored_email" not in instance.__dict__:
        return
    stored = instance.__dict__.pop("_stored_email")
    if same_address(stored, instance.email):
        return
    employee = instance if sender is Employee else instance.employee_id
    user = employee.employee_user_id if employee else None
    if user is None:
        return
    if sender is Employee:
        work_email = (
            EmployeeWorkInformation._base_manager.filter(employee_id=employee)
            .values_list("email", flat=True)
            .first()
        )
        # The work email comes first, as it does for all other mail
        still_in_use = same_address(work_email, stored)
    else:
        still_in_use = not instance.email and same_address(employee.email, stored)
        # The first work email replaces the personal one, for the same reason
        stored = stored or employee.email
    if stored and still_in_use:
        return
    follow_contact_address(_signed_in_user(), user, stored, instance.email)
