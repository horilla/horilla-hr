"""
A contract may have no filing status. Nothing is then taxed, so the contract
form must let the blank choice be picked and the payslip must not carry an
Income Tax line.
"""

from django.template.loader import render_to_string
from django.test import TestCase

from horilla.testkit import make_company, make_employee
from payroll.forms.forms import ContractForm
from payroll.models.models import Contract, Payslip
from payroll.tests.factories_payroll import make_active_contract, make_filing_status


class BlankFilingStatusOptionTests(TestCase):
    def test_the_blank_choice_is_selectable(self):
        html = str(ContractForm()["filing_status"])
        blank = next(line for line in html.splitlines() if 'value=""' in line)
        self.assertNotIn("disabled", blank)

    def test_the_field_is_not_required(self):
        self.assertFalse(ContractForm().fields["filing_status"].required)


class PayslipIncomeTaxLineTests(TestCase):
    def setUp(self):
        self.company = make_company("Tax Line Co")
        self.employee = make_employee(company=self.company, email="tl@test.horilla")
        Contract.objects.filter(employee_id=self.employee).delete()

    def _payslip(self, federal_tax=0.0):
        data = {
            "paid_days": 31,
            "unpaid_days": 0,
            "total_calendar_days": 31,
            "basic_pay": 3000.0,
            "contract_wage": 3000.0,
            "taxable_gross_pay": 3000.0,
            "gross_pay": 3000.0,
            "net_pay": 3000.0 - federal_tax,
            "total_deductions": federal_tax,
            "federal_tax": federal_tax,
            "allowances": [],
            "pretax_deductions": [],
            "post_tax_deductions": [],
            "tax_deductions": [],
            "net_deductions": [],
            "start_date": "2026-08-01",
            "end_date": "2026-08-31",
        }
        return Payslip.objects.create(
            employee_id=self.employee,
            start_date="2026-08-01",
            end_date="2026-08-31",
            status="draft",
            basic_pay=3000.0,
            contract_wage=3000.0,
            gross_pay=3000.0,
            deduction=federal_tax,
            net_pay=3000.0 - federal_tax,
            pay_head_data=data,
        )

    def _render(self, template, payslip):
        data = dict(payslip.pay_head_data)
        data.update(
            employee=payslip.employee_id,
            instance=payslip,
            payslip=payslip,
            company=self.company,
            host="testserver",
            protocol="http",
        )
        return render_to_string(template, data)

    def _both(self, payslip):
        for template in (
            "payroll/payslip/individual_payslip_summery.html",
            "payroll/payslip/payslip_pdf.html",
        ):
            yield template, self._render(template, payslip)

    def test_no_filing_status_leaves_the_line_off(self):
        make_active_contract(self.employee, filing_status=None)
        for template, body in self._both(self._payslip()):
            with self.subTest(template=template):
                self.assertNotIn("Income Tax", body)

    def test_a_filing_status_keeps_the_line(self):
        make_active_contract(
            self.employee, filing_status=make_filing_status(brackets=[(0, None, 10)])
        )
        for template, body in self._both(self._payslip()):
            with self.subTest(template=template):
                self.assertIn("Income Tax", body)

    def test_a_tax_already_charged_is_never_hidden(self):
        make_active_contract(self.employee, filing_status=None)
        for template, body in self._both(self._payslip(federal_tax=300.0)):
            with self.subTest(template=template):
                self.assertIn("Income Tax", body)
