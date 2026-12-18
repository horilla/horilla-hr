"""The harness itself: the personas exist and are wired as documented."""

from employee.models import EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase


class HarnessSmoke(SecurityProofCase):
    def test_personas(self):
        self.assertEqual(
            set(self.users),
            {
                "employee",
                "colleague",
                "report",
                "manager_of_one",
                "hr_manager",
                "payroll_manager",
                "superuser",
                "other_company_employee",
            },
        )
        self.assertTrue(self.super_user.is_superuser)
        self.assertFalse(self.employee_user.is_superuser)

    def test_manager_of_one_manages_exactly_one(self):
        reports = EmployeeWorkInformation.objects.filter(
            reporting_manager_id=self.manager
        )
        self.assertEqual([w.employee_id for w in reports], [self.report])

    def test_hr_and_payroll_permissions(self):
        self.assertTrue(self.hr_user.has_perm("employee.change_employee"))
        self.assertFalse(self.employee_user.has_perm("employee.change_employee"))
        self.assertTrue(self.payroll_user.has_perm("payroll.add_loanaccount"))
        self.assertFalse(self.payroll_user.has_perm("employee.change_employee"))

    def test_clients_log_in(self):
        r = self.client_as("employee").get("/")
        self.assertIn(r.status_code, (200, 302))
        r = self.client_as("anonymous").get("/employee/employee-view/")
        self.assertEqual(r.status_code, 302)
