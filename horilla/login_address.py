"""The login address of an account.

Password reset links, invitations and sign-in codes are mailed to
``HorillaUser.email``, and single sign-on finds a person by it. It is therefore
part of the login, unlike the two addresses on the employee record, which are
contact details that a reporting manager may edit.

This module is the only code that changes it:

* ``change_login_address`` sets it, for an actor who may;
* ``follow_contact_address`` lets it follow an edit of the employee's address, so
  an administrator who corrects the address someone signs in with does it once.
"""

import logging
from threading import Thread

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db import connections, transaction
from django.utils.translation import gettext as _

from horilla.privilege import can_modify_account, holds_permission_over

logger = logging.getLogger(__name__)

# The actor of work no signed-in person does, such as a directory import started
# from the command line. Never pass it for something a request asked for.
SYSTEM = object()


def same_address(first, second):
    """Whether two addresses are equal, ignoring case and blanks."""
    return (first or "").strip().lower() == (second or "").strip().lower()


def _stored_address(user):
    """The address in the database; the copy at hand may be out of date."""
    accounts = get_user_model()._base_manager.filter(pk=user.pk)
    return accounts.values_list("email", flat=True).first()


def _is_taken(user, address):
    """Whether another account has this login address."""
    accounts = get_user_model()._base_manager.exclude(pk=user.pk)
    return accounts.filter(email__iexact=address).exists()


def may_change_login_address(actor, user):
    """
    The owner of the account may, and so may an administrator who holds
    ``employee.change_employee`` in the employee's company and passes
    ``can_modify_account``. Being the employee's reporting manager is not enough.
    An account without an employee is for superusers only.
    """
    from employee.models import Employee

    if actor is SYSTEM:
        return True
    if actor is None or not actor.is_authenticated:
        return False
    if actor.pk == user.pk:
        return True
    employee = Employee._base_manager.filter(employee_user_id=user).first()
    return can_modify_account(actor, user) and holds_permission_over(
        actor, "employee.change_employee", employee
    )


def change_login_address(actor, user, new_address):
    """
    Set the login address of ``user`` and tell the old address.

    Raises PermissionDenied when ``actor`` may not, ValidationError when the
    address is not valid, or when people give their own account an address that
    another account signs in with. An administrator may let accounts share one.
    Returns whether it changed.
    """
    if not may_change_login_address(actor, user):
        raise PermissionDenied(_("You can't change the login address of this account."))
    new_address = (new_address or "").strip()
    if new_address:
        validate_email(new_address)
        if actor is not SYSTEM and actor.pk == user.pk and _is_taken(user, new_address):
            raise ValidationError(_("Another account already uses this address."))
    old_address = _stored_address(user)
    # Other copies of the account in this request may be saved later on
    for copy in (user, actor):
        if copy is not SYSTEM and copy.pk == user.pk:
            copy.email = new_address
    if new_address == old_address:
        return False
    user.save(update_fields=["email"])
    if old_address and not same_address(old_address, new_address):
        username = user.get_username()
        transaction.on_commit(
            lambda: _tell_old_address(old_address, username), robust=True
        )
    return True


def follow_contact_address(actor, user, old_contact, new_contact):
    """
    An address on the employee record changed from ``old_contact`` to
    ``new_contact``: change the login address too when it was that address, or
    when the account had none. An actor who may not leaves it as it is, and so
    does removing the contact address: without a login address the account could
    get no sign-in code.
    """
    if not (new_contact or "").strip():
        return False
    login_address = _stored_address(user)
    if login_address and not same_address(login_address, old_contact):
        return False
    if same_address(login_address, new_contact):
        return False
    if not may_change_login_address(actor, user):
        return False
    try:
        return change_login_address(actor, user, new_contact)
    except ValidationError:
        return False


def find_directory_employee(username, address):
    """
    The employee an entry of a company directory belongs to: by username, else by
    login address. None when it is nobody's.

    Raises ValueError when only a contact address matches, or several accounts do.
    A reporting manager may edit contact addresses, so they do not say whose
    account it is.
    """
    from employee.models import Employee

    if username:
        employee = Employee.objects.filter(employee_user_id__username=username).first()
        if employee:
            return employee
    if not address:
        return None
    matches = list(Employee.objects.filter(employee_user_id__email__iexact=address)[:2])
    if len(matches) == 1:
        return matches[0]
    if matches or Employee.objects.filter(email__iexact=address).exists():
        raise ValueError(
            f"no single account signs in with '{address}'. Set the username or the "
            "login email of the right employee first."
        )
    return None


def _tell_old_address(address, username):
    """Mail a short notice to the address that is no longer used."""
    from base.backends import ConfiguredEmailBackend

    backend = ConfiguredEmailBackend()
    if (
        settings.EMAIL_BACKEND == "base.backends.ConfiguredEmailBackend"
        and not backend.configuration
    ):
        return
    message = EmailMessage(
        subject=_("Your login address was changed"),
        body=_(
            "Password reset links and sign-in codes for the account %(username)s "
            "are no longer sent to this address. If you did not expect this, "
            "contact your administrator."
        )
        % {"username": username},
        from_email=backend.dynamic_from_email_with_display_name,
        to=[address],
    )
    Thread(target=_send_quietly, args=(message,), daemon=True).start()


def _send_quietly(message):
    """Send in the background; a mail server that is down never matters here."""
    try:
        message.send()
    except Exception:
        logger.warning("The login address notice could not be sent", exc_info=True)
    finally:
        # Mail is logged in the database; the thread has its own connection
        connections.close_all()
