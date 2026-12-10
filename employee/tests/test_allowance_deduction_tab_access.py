"""
The employee-side allowance and deduction tab must keep payroll data private.

``allowances-deductions-tab/<pk>/`` was gated by ``owner_can_enter`` alone, which
admits the employee's reporting manager and anyone holding
``employee.view_employee``. The payroll-side twin already required the employee
themselves, or both ``payroll.view_allowance`` and ``payroll.view_deduction``;
the employee-side view now applies the same rule.
"""

from django.contrib.auth.models import Permission
from django.test import TestCase

from employee.models import EmployeeWorkInformation
from horilla.testkit import make_company, make_employee, make_user
from payroll.models.models import Contract
from payroll.tests.factories_payroll import make_allowance

HX = {"HTTP_HX_REQUEST": "true"}
DENIED = "decorator_404.html"
MARKER = "ZZ Confidential Allowance"


def _grant(user, *dotted):
    for perm in dotted:
        app_label, codename = perm.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )


class AllowanceDeductionTabAccessTests(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        company = make_company("Tab Co")
        self.manager_user = make_user("tabmanager")
        self.manager = make_employee(
            company=company, email="tabmanager@test.horilla", user=self.manager_user
        )
        self.owner_user = make_user("tabowner")
        self.owner = make_employee(
            company=company, email="tabowner@test.horilla", user=self.owner_user
        )
        EmployeeWorkInformation.objects.filter(employee_id=self.owner).update(
            reporting_manager_id=self.manager
        )
        Contract.objects.filter(
            employee_id=self.owner, contract_status="active"
        ).update(wage=30000.0)
        make_allowance(self.owner, MARKER)
        self.url = f"/employee/allowances-deductions-tab/{self.owner.pk}/"

    def _get(self, user):
        self.client.force_login(user)
        return self.client.get(self.url, **HX)

    def assertDenied(self, response):
        names = [t.name for t in response.templates]
        self.assertTrue(
            response.status_code == 403 or DENIED in names,
            f"expected a refusal, got {response.status_code} {names}",
        )
        self.assertNotIn(MARKER, response.content.decode())

    def assertShown(self, response):
        names = [t.name for t in response.templates]
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(DENIED, names)
        self.assertIn(MARKER, response.content.decode())

    def test_a_reporting_manager_without_payroll_permissions_is_refused(self):
        self.assertDenied(self._get(self.manager_user))

    def test_a_view_employee_holder_without_payroll_permissions_is_refused(self):
        _grant(self.manager_user, "employee.view_employee")
        self.assertDenied(self._get(self.manager_user))

    def test_one_of_the_two_payroll_permissions_is_not_enough(self):
        _grant(self.manager_user, "payroll.view_allowance")
        self.assertDenied(self._get(self.manager_user))

    def test_the_employee_sees_their_own_components(self):
        self.assertShown(self._get(self.owner_user))

    def test_a_holder_of_both_payroll_permissions_sees_them(self):
        _grant(
            self.manager_user,
            "employee.view_employee",
            "payroll.view_allowance",
            "payroll.view_deduction",
        )
        self.assertShown(self._get(self.manager_user))

    def test_a_reporting_manager_holding_both_payroll_permissions_sees_them(self):
        _grant(self.manager_user, "payroll.view_allowance", "payroll.view_deduction")
        self.assertShown(self._get(self.manager_user))
