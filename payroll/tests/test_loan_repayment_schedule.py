"""The repayment schedule lists installments by due date, and each column can be sorted."""

import re
from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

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

    def test_rows_are_numbered_in_due_date_order(self):
        html = self._detail().content.decode()
        self.assertEqual(
            self._row_attrs(html, "data-sort-number"), ["1", "2", "3", "4"]
        )
        self.assertEqual(
            self._row_attrs(html, "data-sort-due"), [d.isoformat() for d in SORTED]
        )

    def test_every_column_can_be_sorted(self):
        html = self._detail().content.decode()
        for key in ("number", "due", "amount", "status", "payslip"):
            self.assertIn(f'data-sort-key="{key}"', html, key)

    def test_the_schedule_starts_sorted_by_due_date(self):
        html = self._detail().content.decode()
        self.assertRegex(html, r'<th[^>]*data-sort-key="due"[^>]*aria-sort="ascending"')
        self.assertEqual(len(re.findall(r'<th[^>]*aria-sort="ascending"', html)), 1)
        self.assertEqual(len(re.findall(r'<th[^>]*aria-sort="none"', html)), 4)

    def test_a_row_carries_the_values_its_columns_sort_on(self):
        html = self._detail().content.decode()
        self.assertEqual(self._row_attrs(html, "data-sort-amount")[0], "3000.00")
        self.assertEqual(self._row_attrs(html, "data-sort-status")[0], "pending")
        self.assertEqual(self._row_attrs(html, "data-sort-payslip")[0], "")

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

    def test_the_settled_row_stays_out_of_the_sort(self):
        # Settling drops the installments nobody has paid, so pay one first.
        first = self.loan.deduction_ids.order_by("one_time_date").first()
        make_payslip(
            employee=self.employee,
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
        ).installment_ids.add(first)
        self.loan.settled = True
        self.loan.settled_date = timezone.now()
        self.loan.save()

        html = self._detail().content.decode()

        self.assertEqual(len(re.findall(r"<tr[^>]*data-sort-fixed", html)), 1)
        self.assertEqual(self._row_attrs(html, "data-sort-number"), ["1"])

    def test_editing_an_amount_hands_back_the_rows_in_due_date_order(self):
        first = self.loan.deduction_ids.order_by("one_time_date").first()
        url = f"{reverse('edit-installment-amount')}?loan_id={self.loan.pk}&ded_id={first.pk}"

        response = self.client.post(url, {"amount": "1000"}, HTTP_HX_REQUEST="true")

        self.assertEqual(
            [d.one_time_date for d in response.context["installments"]], SORTED
        )
        self.assertEqual(
            self._row_attrs(response.content.decode(), "data-sort-due"),
            [d.isoformat() for d in SORTED],
        )
