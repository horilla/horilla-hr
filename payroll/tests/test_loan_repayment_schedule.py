"""The repayment schedule lists installments by due date, and each column can be sorted."""

import re
from datetime import date

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_payslip
from payroll.models.models import LoanAccount

# Created in this order, so primary key order differs from due date order.
SCRAMBLED = [date(2026, 8, 1), date(2026, 6, 1), date(2026, 9, 1), date(2026, 7, 1)]
SORTED = sorted(SCRAMBLED)


class RepaymentScheduleTests(TestCase):
    def setUp(self):
        user = make_user("loanadmin", is_superuser=True)
        company = make_company("Loan Co")
        make_employee(company=company, email="loanadmin@test.horilla", user=user)
        self.client.force_login(user)
        self.employee = make_employee(company=company, email="borrower@test.horilla")
        self.loan = LoanAccount.objects.create(
            employee_id=self.employee,
            title="Loan",
            loan_amount=12000,
            provided_date=date(2026, 4, 1),
            installments=4,
            installment_start_date=date(2026, 5, 1),
            type="loan",
        )
        for deduction, due in zip(self.loan.deduction_ids.order_by("pk"), SCRAMBLED):
            deduction.one_time_date = due
            deduction.save()

    def _detail(self):
        url = reverse("loan-detail-view", args=[self.loan.pk])
        return self.client.get(url, HTTP_HX_REQUEST="true")

    def _installments_page(self):
        url = f"{reverse('view-installments')}?loan_id={self.loan.pk}"
        return self.client.get(url, HTTP_HX_REQUEST="true")

    @staticmethod
    def _row_attrs(html, attr):
        return re.findall(rf'<tr[^>]*data-installment[^>]*{attr}="([^"]*)"', html)

    def test_the_detail_modal_lists_installments_by_due_date(self):
        due = [d.one_time_date for d in self._detail().context["installments"]]
        self.assertEqual(due, SORTED)

    def test_the_installments_page_lists_them_by_due_date(self):
        due = [
            d.one_time_date for d in self._installments_page().context["installments"]
        ]
        self.assertEqual(due, SORTED)

    def test_a_paid_row_carries_the_payslip_period_it_was_taken_in(self):
        first = self.loan.deduction_ids.order_by("one_time_date").first()
        payslip = make_payslip(
            employee=self.employee,
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
        )
        payslip.installment_ids.add(first)

        html = self._detail().content.decode()

        self.assertEqual(self._row_attrs(html, "data-sort-status")[0], "paid")
        self.assertEqual(self._row_attrs(html, "data-sort-payslip")[0], "2026-06-30")
