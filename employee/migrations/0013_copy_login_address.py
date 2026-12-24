"""
Password reset links and sign-in codes are now sent to the login address of the
account instead of an address on the employee record. Copy the address they went to
until now, the work email or else the personal email, so nobody's mail moves.
"""

import logging

from django.conf import settings
from django.db import migrations
from django.db.models import Count, Q
from django.db.models.functions import Lower

logger = logging.getLogger("employee.migrations")


def copy_login_addresses(apps, schema_editor):
    Employee = apps.get_model("employee", "Employee")
    User = apps.get_model(settings.AUTH_USER_MODEL)

    changed, replaced = [], set()
    rows = Employee._base_manager.filter(employee_user_id__isnull=False).values_list(
        "employee_user_id",
        "employee_user_id__email",
        "employee_work_info__email",
        "email",
    )
    for user_id, login_address, work_email, email in rows:
        address = (work_email or "").strip() or (email or "").strip()
        if address and address != login_address:
            changed.append(User(pk=user_id, email=address))
            if login_address and login_address.lower() != address.lower():
                replaced.add(user_id)
    User._base_manager.bulk_update(changed, ["email"], batch_size=500)

    accounts = User._base_manager.filter(employee_get__isnull=False)
    missing = accounts.filter(email="").count()
    shared = (
        User._base_manager.exclude(email="")
        .annotate(address=Lower("email"))
        .values("address")
        .annotate(accounts=Count("pk"))
        .filter(accounts__gt=1)
        .count()
    )
    administrators = [
        username
        for pk, username in User._base_manager.filter(
            Q(is_superuser=True) | Q(is_staff=True)
        ).values_list("pk", "username")
        if pk in replaced
    ]
    if administrators:
        logger.warning(
            "The login address of these administrator accounts was replaced by the "
            "address on their employee record. Check that it is theirs: %s",
            ", ".join(administrators),
        )
    if missing or shared:
        logger.warning(
            "%s account(s) have no login address and %s address(es) are shared by "
            "several accounts. Run 'manage.py list_login_address_conflicts' to see "
            "them.",
            missing,
            shared,
        )


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("employee", "0012_employee_email_optional"),
    ]

    operations = [
        # The addresses that were there before are not kept, so nothing to undo
        migrations.RunPython(copy_login_addresses, migrations.RunPython.noop),
    ]
