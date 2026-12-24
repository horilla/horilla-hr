"""
List the accounts whose login address needs attention.

Password reset links and sign-in codes go to the login address. Without one the
account cannot get either, and an address that several accounts share does not
identify any of them: they have to give their username to reset a password.
"""

from collections import defaultdict

from django.core.management.base import BaseCommand

from horilla_auth.models import HorillaUser


class Command(BaseCommand):
    help = "Lists accounts without a login address, or with one that is shared"

    def handle(self, *args, **options):
        missing, by_address = [], defaultdict(list)
        for user in HorillaUser.objects.filter(is_active=True).select_related(
            "employee_get"
        ):
            address = user.email.strip().lower()
            if address:
                by_address[address].append(user)
            elif hasattr(user, "employee_get"):
                missing.append(user)

        self.stdout.write(f"Accounts without a login address: {len(missing)}")
        for user in missing:
            self._write_account(user)
        shared = {a: users for a, users in by_address.items() if len(users) > 1}
        self.stdout.write(f"Login addresses shared by several accounts: {len(shared)}")
        for address, users in sorted(shared.items()):
            self.stdout.write(f" {address}")
            for user in users:
                self._write_account(user)
        if missing or shared:
            self.stdout.write(
                "Set the login email on the Personal Info tab of the employee's edit "
                "page."
            )

    def _write_account(self, user):
        employee = getattr(user, "employee_get", None)
        self.stdout.write(f"  {user.username} ({employee or 'no employee'})")
