"""Privileges are compared in every company, whichever one is selected."""

import json

from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from rest_framework.test import APIClient

from base.models import CompanyGroupAssignment
from employee.models import Employee
from horilla.privilege import can_modify_account
from horilla.testkit import make_employee, make_user
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser


class RolesInOtherCompaniesTests(SecurityProofCase):
    def role(self, name, *app_labels):
        group = Group.objects.create(name=name)
        group.permissions.add(
            *Permission.objects.filter(content_type__app_label__in=app_labels)
        )
        return group

    def assign(self, user, company, group):
        CompanyGroupAssignment.objects.create(user=user, company=company, group=group)

    def hr_client(self):
        client = self.client_as("hr_manager")
        session = client.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        return client

    def account(self, user):
        return HorillaUser.objects.get(pk=user.pk)

    def setUp(self):
        from payroll.models.models import Contract

        Contract.objects.filter(
            employee_id__in=[self.colleague.pk, self.report.pk]
        ).delete()

    def test_an_account_with_a_role_elsewhere_is_left_alone(self):
        self.assign(
            self.colleague_user, self.company_b, self.role("Payroll B", "payroll")
        )
        ids = {"ids": json.dumps([self.colleague.pk])}
        client = self.hr_client()
        for name, args, data in (
            ("employee-reset-password-admin", [self.colleague.pk], {}),
            ("employee-bulk-reset-password-admin", [], ids),
            ("employee-send-invitation", [self.colleague.pk], {}),
            ("employee-archive", [self.colleague.pk], {}),
            ("employee-bulk-archive", [], ids),
            ("employee-delete", [self.colleague.pk], {}),
            ("employee-bulk-delete", [], ids),
        ):
            with self.subTest(route=name):
                client.post(reverse(name, args=args), data, **self.HTMX)
                self.assertTrue(self.account(self.colleague_user).is_active)
                self.assertTrue(
                    self.account(self.colleague_user).check_password(PASSWORD)
                )
                self.assertFalse(self.account(self.colleague_user).is_new_employee)
                self.assertTrue(Employee.objects.get(pk=self.colleague.pk).is_active)
        client.post(reverse("employee-account-block-unblock", args=[self.colleague.pk]))
        self.assertTrue(self.account(self.colleague_user).is_active)

    def test_the_api_deletes_only_accounts_the_caller_may_change(self):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.hr_user)
        self.assign(
            self.colleague_user, self.company_b, self.role("Payroll B", "payroll")
        )
        for prefix in ("/api/v1", "/api"):
            with self.subTest(prefix=prefix):
                url = f"{prefix}/employee/employees/{self.colleague.pk}/"
                self.assertEqual(client.delete(url).status_code, 403)
                self.assertTrue(Employee.objects.filter(pk=self.colleague.pk).exists())
        CompanyGroupAssignment.objects.filter(user=self.colleague_user).delete()
        self.assertEqual(client.delete(url).status_code, 204)

    def test_an_ordinary_employee_can_still_be_managed(self):
        client = self.hr_client()
        client.post(reverse("employee-reset-password-admin", args=[self.colleague.pk]))
        self.assertFalse(self.account(self.colleague_user).check_password(PASSWORD))
        client.post(reverse("employee-archive", args=[self.colleague.pk]), **self.HTMX)
        self.assertFalse(Employee.objects.get(pk=self.colleague.pk).is_active)

    def test_the_same_role_must_be_held_in_the_same_company(self):
        payroll = self.role("Payroll", "payroll")
        actor = make_user("role_holder")
        make_employee(company=self.company_a, email="rh@test.horilla", user=actor)
        self.assign(actor, self.company_a, payroll)
        self.assign(self.colleague_user, self.company_a, payroll)
        self.assertTrue(can_modify_account(actor, self.colleague_user))
        self.assign(self.colleague_user, self.company_b, payroll)
        self.assertFalse(can_modify_account(actor, self.colleague_user))
        self.assign(actor, self.company_b, payroll)
        self.assertTrue(can_modify_account(actor, self.colleague_user))

    def test_a_direct_permission_counts_where_the_account_works(self):
        def may():
            return can_modify_account(
                self.account(self.hr_user), self.account(self.colleague_user)
            )

        payroll = self.role("Payroll", "payroll")
        permission = Permission.objects.get(codename="view_payslip")
        self.colleague_user.user_permissions.add(permission)
        self.assertFalse(may())
        self.assign(self.hr_user, self.company_b, payroll)
        self.assertFalse(may())
        self.assign(self.hr_user, self.company_a, payroll)
        self.assertTrue(may())

    def test_a_blocked_account_keeps_its_protection(self):
        HorillaUser.objects.filter(pk=self.payroll_user.pk).update(is_active=False)
        self.assertFalse(
            can_modify_account(self.hr_user, self.account(self.payroll_user))
        )

    def test_without_company_roles_the_groups_count_everywhere(self):
        self.colleague_user.groups.add(self.role("Payroll", "payroll"))
        with self.settings(COMPANY_SCOPED_PERMISSIONS=False):
            self.assertFalse(can_modify_account(self.hr_user, self.colleague_user))
            self.assertTrue(can_modify_account(self.hr_user, self.report_user))
