"""
The shared delete dialog follows the rules of the dedicated delete routes.

It takes any model name and used to ask only for the model's delete permission.
The dedicated routes ask for more: an account with more privileges than the
caller's is not deleted, the last superuser stays, and mail servers and role
assignments are removed by a superuser only.
"""

from django.contrib.auth.models import Group, Permission

from base.models import CompanyGroupAssignment, DynamicEmailConfiguration
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser

CONFIRM = {"action": "on", "revert": "on", "confirm": "on"}


def _perm(name):
    app_label, codename = name.split(".")
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


class GenericDeleteRuleTests(SecurityProofCase):
    def _delete(self, persona, model, pk):
        client = self.client_as(persona)
        url = f"/generic-delete/?model={model}&pk={pk}"
        shown = client.get(url, **self.HTMX)
        client.post(url, CONFIRM, **self.HTMX)
        return shown

    def _may_delete_people(self, persona):
        self.users[persona].user_permissions.add(
            _perm("employee.delete_employee"), _perm("payroll.delete_contract")
        )

    def _contracts(self, employee):
        from payroll.models.models import Contract

        return Contract._base_manager.filter(employee_id=employee)

    def test_a_superuser_is_not_deleted_by_somebody_with_fewer_rights(self):
        self._may_delete_people("employee")
        owner = self.users["superuser"]
        record = owner.employee_get
        contracts = self._contracts(record).count()
        shown = self._delete("employee", "employee.Employee", record.pk)
        self.assertTrue(HorillaUser.objects.filter(pk=owner.pk).exists())
        self.assertTrue(Employee._base_manager.filter(pk=record.pk).exists())
        self.assertNotContains(shown, "deleteConfirmationBody")
        # the contract protects the record, so it stays with it
        self.assertEqual(self._contracts(record).count(), contracts)

    def test_an_account_with_more_rights_is_not_deleted(self):
        self._may_delete_people("employee")
        target = self.users["hr_manager"]
        self._delete("employee", "employee.Employee", target.employee_get.pk)
        self.assertTrue(HorillaUser.objects.filter(pk=target.pk).exists())

    def test_the_last_superuser_stays_even_for_a_superuser(self):
        owner = self.users["superuser"]
        self.assertEqual(HorillaUser.objects.filter(is_superuser=True).count(), 1)
        for contract in self._contracts(owner.employee_get):
            self._delete("superuser", "payroll.Contract", contract.pk)
        self._delete("superuser", "employee.Employee", owner.employee_get.pk)
        self.assertTrue(HorillaUser.objects.filter(pk=owner.pk).exists())

    def test_an_ordinary_colleague_can_still_be_deleted(self):
        self._may_delete_people("employee")
        target = self.users["colleague"]
        record = target.employee_get
        for contract in self._contracts(record):
            self._delete("employee", "payroll.Contract", contract.pk)
        self._delete("employee", "employee.Employee", record.pk)
        self.assertFalse(Employee._base_manager.filter(pk=record.pk).exists())
        self.assertFalse(HorillaUser.objects.filter(pk=target.pk).exists())

    def test_a_login_account_is_deleted_by_a_superuser_only(self):
        actor = self.users["employee"]
        actor.user_permissions.add(_perm("horilla_auth.delete_horillauser"))
        target = self.users["colleague"]
        self._delete("employee", "horilla_auth.HorillaUser", target.pk)
        self.assertTrue(HorillaUser.objects.filter(pk=target.pk).exists())

    def test_a_role_assignment_is_removed_by_a_superuser_only(self):
        group = Group.objects.create(name="Delete rule role")
        row = CompanyGroupAssignment._base_manager.create(
            user=self.users["colleague"], company=self.company_a, group=group
        )
        self.users["hr_manager"].user_permissions.add(
            _perm("base.delete_companygroupassignment")
        )
        self._delete("hr_manager", "base.CompanyGroupAssignment", row.pk)
        self.assertTrue(CompanyGroupAssignment._base_manager.filter(pk=row.pk).exists())
        self._delete("superuser", "base.CompanyGroupAssignment", row.pk)
        self.assertFalse(
            CompanyGroupAssignment._base_manager.filter(pk=row.pk).exists()
        )

    def test_a_group_is_removed_by_a_superuser_only(self):
        group = Group.objects.create(name="Delete rule group")
        self.users["hr_manager"].user_permissions.add(_perm("auth.delete_group"))
        self._delete("hr_manager", "auth.Group", group.pk)
        self.assertTrue(Group.objects.filter(pk=group.pk).exists())

    def test_the_mail_server_is_removed_by_a_superuser_only_and_never_the_last(self):
        def server(name, primary, company=None):
            # one configuration per company: a second one for the same company
            # replaces the first
            return DynamicEmailConfiguration._base_manager.create(
                company_id=company,
                host=f"{name}.test.horilla",
                port=587,
                from_email=f"{name}@test.horilla",
                username=f"{name}@test.horilla",
                password="x",
                is_primary=primary,
            )

        first, second = server("one", True, self.company_a), server(
            "two", False, self.company_b
        )
        self.assertEqual(DynamicEmailConfiguration._base_manager.count(), 2)
        self.users["hr_manager"].user_permissions.add(
            _perm("base.delete_dynamicemailconfiguration")
        )
        self._delete("hr_manager", "base.DynamicEmailConfiguration", second.pk)
        self.assertEqual(DynamicEmailConfiguration._base_manager.count(), 2)
        self._delete("superuser", "base.DynamicEmailConfiguration", first.pk)
        self.assertEqual(DynamicEmailConfiguration._base_manager.count(), 2)
        self._delete("superuser", "base.DynamicEmailConfiguration", second.pk)
        self.assertEqual(DynamicEmailConfiguration._base_manager.count(), 1)
        self._delete("superuser", "base.DynamicEmailConfiguration", first.pk)
        self.assertEqual(DynamicEmailConfiguration._base_manager.count(), 1)
