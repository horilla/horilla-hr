"""
Payroll pages show pay figures, contracts and loans to the people who may
view them.

Each refusal has a control: the holder of the right permission, or the owner
of the record, still gets the data.
"""

import datetime

from django.urls import reverse

from horilla.testkit.factories import make_contract, make_payslip
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_b1_wp8b_reports import grant
from horilla.tests.security.test_release_b1_wp8b_reports import refused as turned_away
from horilla.tests.security.test_release_b1_wp8b_reports import text

TODAY = datetime.date.today()
FIRST = TODAY.replace(day=1)

OWN_ALLOWANCE = "B2PAY own allowance"
OTHER_ALLOWANCE = "B2PAY colleague allowance"
OWN_DEDUCTION = "B2PAY own deduction"
OTHER_DEDUCTION = "B2PAY colleague deduction"
CONTRACT = "B2PAY-fixed-term"
LOAN = "B2PAY-medical-advance"
CLAIM = "B2PAY-therapy-claim"
WAGE = 61234.0


def refused(response):
    """Refused: an error, a redirect, or the no-permission fragment for HTMX."""
    return turned_away(response) or any(
        template.name == "decorator_404.html" for template in response.templates
    )


class PayrollDataCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from payroll.models.models import (
            Allowance,
            Contract,
            Deduction,
            LoanAccount,
            Payslip,
            Reimbursement,
            SalaryStructure,
        )

        def component(model, title, amount):
            model.objects.bulk_create(
                [
                    model(
                        title=title,
                        is_fixed=True,
                        amount=amount,
                        include_active_employees=False,
                    )
                ]
            )
            return model.objects.entire().get(title=title)

        cls.own_allowance = component(Allowance, OWN_ALLOWANCE, 111)
        cls.other_allowance = component(Allowance, OTHER_ALLOWANCE, 222)
        cls.own_deduction = component(Deduction, OWN_DEDUCTION, 33)
        cls.other_deduction = component(Deduction, OTHER_DEDUCTION, 44)

        def payslip(employee, allowance, deduction, net):
            slip = make_payslip(
                employee=employee,
                start_date=FIRST,
                end_date=TODAY,
                gross_pay=net + 100,
                net_pay=net,
            )
            Payslip.objects.entire().filter(pk=slip.pk).update(
                pay_head_data={
                    "federal_tax": 0,
                    "basic_pay_deductions": [],
                    "gross_pay_deductions": [],
                    "pretax_deductions": [],
                    "tax_deductions": [],
                    "net_deductions": [],
                    "allowances": [
                        {
                            "allowance_id": allowance.pk,
                            "title": allowance.title,
                            "amount": allowance.amount,
                        }
                    ],
                    "post_tax_deductions": [
                        {
                            "deduction_id": deduction.pk,
                            "title": deduction.title,
                            "amount": deduction.amount,
                        }
                    ],
                }
            )
            return slip

        cls.own_payslip = payslip(
            cls.employee, cls.own_allowance, cls.own_deduction, 3011.25
        )
        cls.other_payslip = payslip(
            cls.colleague, cls.other_allowance, cls.other_deduction, 4099.75
        )

        cls.structure = SalaryStructure.objects.create(title="B2PAY structure")
        contract = make_contract(
            employee=cls.colleague,
            start_date=TODAY - datetime.timedelta(days=300),
            name=CONTRACT,
            wage=WAGE,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        Contract.objects.entire().filter(pk=contract.pk).update(
            contract_status="active", salary_structure_id=cls.structure
        )
        LoanAccount.objects.bulk_create(
            [
                LoanAccount(
                    title=LOAN,
                    employee_id=cls.colleague,
                    type="loan",
                    loan_amount=43210,
                    provided_date=TODAY,
                    installments=10,
                    installment_amount=4321,
                    installment_start_date=TODAY + datetime.timedelta(days=20),
                )
            ]
        )
        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title=CLAIM,
                    employee_id=cls.colleague,
                    type="reimbursement",
                    allowance_on=TODAY,
                    amount=765.5,
                    status="requested",
                )
            ]
        )

    period = {"from_date": FIRST.isoformat(), "to_date": TODAY.isoformat()}


class ComponentDetailTests(PayrollDataCase):
    """The details of one allowance or deduction."""

    def page(self, persona, component):
        name = f"{component._meta.model_name}-detail-view"
        return self.client_as(persona).get(
            reverse(name, args=[component.pk]), **self.HTMX
        )

    def test_a_component_of_somebody_else_is_refused(self):
        for persona in ("employee", "manager_of_one", "other_company_employee"):
            for component in (self.other_allowance, self.other_deduction):
                with self.subTest(persona=persona, component=component.title):
                    response = self.page(persona, component)
                    self.assertTrue(refused(response), response.status_code)
                    self.assertNotLeaked(response, component.title)

    def test_the_components_of_the_own_payslip_open(self):
        for component in (self.own_allowance, self.own_deduction):
            with self.subTest(component=component.title):
                response = self.page("employee", component)
                self.assertEqual(response.status_code, 200)
                self.assertIn(component.title, text(response))

    def test_a_component_given_to_the_employee_by_name_opens(self):
        self.other_allowance.specific_employees.add(self.report)
        self.other_deduction.specific_employees.add(self.report)
        for component in (self.other_allowance, self.other_deduction):
            with self.subTest(component=component.title):
                self.assertEqual(self.page("report", component).status_code, 200)

    def test_the_view_permission_is_the_one_of_the_component(self):
        grant(self.manager_user, "payroll.view_allowance")
        self.assertEqual(
            self.page("manager_of_one", self.other_allowance).status_code, 200
        )
        self.assertTrue(refused(self.page("manager_of_one", self.other_deduction)))
        grant(self.colleague_user, "payroll.view_deduction")
        self.assertEqual(self.page("colleague", self.own_deduction).status_code, 200)
        self.assertTrue(refused(self.page("colleague", self.own_allowance)))


class SalaryStructureEmployeesTests(PayrollDataCase):
    """The people on a salary structure, and their contract figures."""

    def page(self, persona):
        return self.client_as(persona).get(
            reverse("salary-structure-employees", args=[self.structure.pk]),
            **self.HTMX,
        )

    def test_without_the_contract_permission_only_the_names_are_listed(self):
        grant(self.employee_user, "payroll.view_salarystructure")
        response = self.page("employee")
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.colleague.get_full_name(), text(response))
        self.assertNotLeaked(
            response, "61234", "data-pay", "data-basic", "Basic pay", "Income tax"
        )

    def test_with_the_contract_permission_the_figures_are_shown(self):
        grant(
            self.employee_user, "payroll.view_salarystructure", "payroll.view_contract"
        )
        body = text(self.page("employee"))
        self.assertIn("61234", body)
        self.assertIn("Income tax", body)

    def test_without_the_structure_permission_it_is_refused(self):
        self.assertTrue(refused(self.page("employee")))


class PayrollDashboardTests(PayrollDataCase):
    """The payroll dashboard asks for the permission of each figure."""

    def data(self, name, persona="employee"):
        return self.client_as(persona).get(reverse(name), self.period)

    def setUp(self):
        super().setUp()
        grant(self.employee_user, "payroll.view_payslip")

    def test_ending_contracts_need_the_contract_permission(self):
        response = self.data("payroll-dashboard-contracts")
        self.assertTrue(refused(response))
        self.assertNotLeaked(response, CONTRACT)
        grant(self.employee_user, "payroll.view_contract")
        self.assertIn(CONTRACT, text(self.data("payroll-dashboard-contracts")))

    def test_loans_need_the_loan_permission(self):
        response = self.data("payroll-dashboard-loans")
        self.assertTrue(refused(response))
        self.assertNotLeaked(response, LOAN)
        grant(self.employee_user, "payroll.view_loanaccount")
        self.assertIn(LOAN, text(self.data("payroll-dashboard-loans")))

    def test_the_cards_leave_out_what_the_caller_may_not_see(self):
        figures = self.data("payroll-dashboard-kpi").json()
        self.assertEqual(figures["total_payslips"], 2)
        for key in ("active_loans", "loan_amount", "pending_reimbursements"):
            self.assertIsNone(figures[key], key)
        grant(
            self.employee_user,
            "payroll.view_loanaccount",
            "payroll.view_reimbursement",
        )
        figures = self.data("payroll-dashboard-kpi").json()
        self.assertEqual(figures["active_loans"], 1)
        self.assertEqual(figures["loan_amount"], 43210)
        self.assertEqual(figures["pending_reimbursements"], 1)

    def test_claim_totals_need_the_reimbursement_permission(self):
        names = (
            "payroll-dashboard-reimbursement",
            "payroll-dashboard-pending-requests",
        )
        for name in names:
            with self.subTest(route=name):
                self.assertTrue(refused(self.data(name)))
        grant(self.employee_user, "payroll.view_reimbursement")
        for name in names:
            with self.subTest(route=name, permitted=True):
                self.assertIn("765", text(self.data(name)))

    def test_the_page_asks_only_for_the_data_the_caller_may_see(self):
        routes = {
            "payroll-dashboard-contracts": "payroll.view_contract",
            "payroll-dashboard-loans": "payroll.view_loanaccount",
            "payroll-dashboard-reimbursement": "payroll.view_reimbursement",
            "payroll-dashboard-pending-requests": "payroll.view_reimbursement",
        }
        page = text(self.client_as("employee").get(reverse("view-payroll-dashboard")))
        self.assertIn(reverse("payroll-dashboard-kpi"), page)
        for name in routes:
            self.assertNotIn(reverse(name), page, name)
        for panel in ("pd-contracts", "pd-loans", "chart-reimbursement"):
            self.assertNotIn(panel, page)
        grant(self.employee_user, *routes.values())
        page = text(self.client_as("employee").get(reverse("view-payroll-dashboard")))
        for name in routes:
            self.assertIn(reverse(name), page, name)

    def test_the_dashboard_export_names_contracts_only_with_the_permission(self):
        import io

        from openpyxl import load_workbook

        def cells():
            response = self.client_as("employee").post(
                reverse("dashboard-export"),
                {
                    "start_date": FIRST.isoformat(),
                    "end_date": (TODAY + datetime.timedelta(days=60)).isoformat(),
                    "contributions": [self.report.pk],
                },
            )
            self.assertEqual(response.status_code, 200)
            sheet = load_workbook(io.BytesIO(response.content)).active
            return " ".join(
                str(cell)
                for row in sheet.iter_rows(values_only=True)
                for cell in row
                if cell is not None
            )

        # The pay dates of the last row are the window for the contracts, so
        # let this one end inside it.
        from payroll.models.models import Contract

        Contract.objects.entire().filter(contract_name=CONTRACT).update(
            contract_end_date=TODAY
        )
        exported = cells()
        self.assertIn("Net Pay", exported)
        self.assertNotIn(CONTRACT, exported)
        grant(self.employee_user, "payroll.view_contract")
        self.assertIn(CONTRACT, cells())


class PayslipPageTests(PayrollDataCase):
    """The payslip page and its list."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.colleague_badge = "B2PAYBADGE"
        type(cls.colleague).objects.entire().filter(pk=cls.colleague.pk).update(
            badge_id=cls.colleague_badge
        )

    def test_the_employee_list_of_the_create_forms_needs_the_add_permission(self):
        page = self.client_as("employee").get(reverse("view-payslip"))
        self.assertEqual(page.status_code, 200)
        self.assertNotLeaked(page, self.colleague.get_full_name())
        grant(self.employee_user, "payroll.add_payslip")
        page = self.client_as("employee").get(reverse("view-payslip"))
        self.assertIn(self.colleague.get_full_name(), text(page))

    def test_the_filtered_list_holds_own_payslips_only(self):
        client = self.client_as("employee")
        colleague_pay = "4,099"
        for query in ({}, {"employee_id": self.colleague.pk}, {"employee_id": "x"}):
            with self.subTest(query=query):
                response = client.get(reverse("filter-payslip"), query, **self.HTMX)
                self.assertEqual(response.status_code, 200)
                self.assertNotLeaked(response, "4099", colleague_pay)
        self.assertIn(
            self.employee.get_full_name(),
            text(client.get(reverse("filter-payslip"), **self.HTMX)),
        )
        grant(self.employee_user, "payroll.view_payslip")
        self.assertIn(
            self.colleague.get_full_name(),
            text(
                self.client_as("employee").get(reverse("filter-payslip"), **self.HTMX)
            ),
        )


class PayrollSettingsTests(PayrollDataCase):
    """Each tab of the payroll settings asks for its view permission."""

    TABS = {
        "payroll-settings-salary-structure-tab": "payroll.view_salarystructure",
        "payroll-settings-allowance-tab": "payroll.view_allowance",
        "payroll-settings-deduction-tab": "payroll.view_deduction",
        "payroll-settings-always-applied-tab": "payroll.view_allowance",
        "payroll-settings-pay-adjustment-tab": "payroll.view_payadjustment",
        "payroll-settings-auto-payslip-tab": "payroll.view_payslipautogenerate",
    }

    def get(self, name, persona="employee"):
        return self.client_as(persona).get(reverse(name), **self.HTMX)

    def test_every_tab_needs_its_permission(self):
        for name in (*self.TABS, "payroll-settings-view", "payroll-settings-tab-view"):
            with self.subTest(route=name):
                self.assertTrue(refused(self.get(name)))
        for name, perm in self.TABS.items():
            with self.subTest(route=name, permitted=True):
                self.employee_user.user_permissions.clear()
                grant(self.employee_user, perm)
                self.assertEqual(self.get(name).status_code, 200)

    def test_the_tab_bar_holds_the_tabs_the_caller_may_open(self):
        grant(self.employee_user, "payroll.view_payslipautogenerate")
        self.assertEqual(self.get("payroll-settings-view").status_code, 200)
        bar = text(self.get("payroll-settings-tab-view"))
        self.assertIn(reverse("payroll-settings-auto-payslip-tab"), bar)
        for name in list(self.TABS)[:-1]:
            self.assertNotIn(reverse(name), bar)
        bar = text(self.get("payroll-settings-tab-view", "payroll_manager"))
        for name in self.TABS:
            self.assertIn(reverse(name), bar)
