"""
Quick-export column paths let a client name any attribute walk. Contract
wage/CTC, work-info basic salary, and loan amounts are financial data in the
same way bank details and payslip aggregates are (see
test_export_and_search_scope.py) and must go through the same
``_export_part_allowed`` permission gate before an export can read them.

These assertions describe the fix, not the current behaviour: they fail
until the sensitive-field map in ``horilla_views/views.py`` is extended to
cover these parts too.
"""

import json
from datetime import date

from django.test import Client, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_contract
from horilla_views.views import _export_part_allowed

WAGE = 123456
BASIC_SALARY = 54321
LOAN_AMOUNT = 99999


class ExportSalaryFieldScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Salary Scope Co")
        cls.user = make_user("salary_scope_user", password="secret123")
        cls.person = make_employee(
            company=company,
            email="salary.scope@test.horilla",
            first_name="Salary",
            last_name="Person",
            user=cls.user,
        )
        cls.contract = make_contract(
            employee=cls.person, start_date=date(2026, 1, 1), wage=WAGE
        )
        cls.person.employee_work_info.basic_salary = BASIC_SALARY
        cls.person.employee_work_info.save(update_fields=["basic_salary"])

        from payroll.models.models import LoanAccount

        cls.loan = LoanAccount.objects.create(
            title="Test Loan",
            employee_id=cls.person,
            loan_amount=LOAN_AMOUNT,
            provided_date=date(2026, 1, 1),
            installments=10,
            installment_start_date=date(2026, 2, 1),
        )

    def _export_text(self, model_path, columns, pk):
        # Without a list view's signed scope the quick export serves only
        # holders of the model's view permission. For Employee that permission
        # does not open the salary columns, so grant it and the row is exported
        # with the column blanked. (view_contract / view_loanaccount open the
        # wage columns by design, so those rows are refused outright here.)
        if model_path == "employee.Employee":
            from django.contrib.auth.models import Permission

            self.user.user_permissions.add(
                Permission.objects.get(codename="view_employee")
            )
        client = Client()
        client.force_login(self.user)
        response = client.post(
            reverse("export-list", args=["salary"]) + f"?model={model_path}",
            {
                "ids": json.dumps([pk]),
                "columns": json.dumps(columns),
                "format": "csv",
            },
        )
        self.assertEqual(response.status_code, 200)
        return response.content.decode("utf-8", errors="ignore")

    def test_part_rules_cover_salary_and_loan_fields(self):
        user = type(self.user).objects.get(pk=self.user.pk)
        for part in (
            "wage",
            "monthly_ctc",
            "hourly_wage",
            "pay_rate",
            "basic_salary",
            "salary_hour",
            "loan_amount",
            "installment_amount",
        ):
            self.assertFalse(_export_part_allowed(user, part), part)

    def test_export_blanks_contract_wage_without_permission(self):
        text = self._export_text(
            "payroll.Contract",
            [["Name", "contract_name"], ["Wage", "wage"]],
            self.contract.pk,
        )
        self.assertNotIn(str(WAGE), text)

    def test_export_blanks_basic_salary_without_permission(self):
        text = self._export_text(
            "employee.Employee",
            [
                ["Name", "employee_first_name"],
                ["Basic", "employee_work_info__basic_salary"],
            ],
            self.person.pk,
        )
        self.assertNotIn(str(BASIC_SALARY), text)

    def test_export_blanks_loan_amount_without_permission(self):
        text = self._export_text(
            "payroll.LoanAccount",
            [["Title", "title"], ["Amount", "loan_amount"]],
            self.loan.pk,
        )
        self.assertNotIn(str(LOAN_AMOUNT), text)
