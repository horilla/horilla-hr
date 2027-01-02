"""
The filing status page saying what each status does.

It was an accordion of names. A filing status is a mode flag, a slab table and
four adjustment fields, so the name answers none of the questions the screen
raises -- which of these charges what, which are configured at all, and who is
being taxed under them.

The figure that was nowhere is the one that matters most: contracts with no
filing status. The engine computes zero tax for them, correctly and silently,
which looks exactly like a low earner until somebody reconciles a return.
"""

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from payroll.models.models import Contract, FilingStatus
from payroll.models.tax_models import TaxBracket
from payroll.tests.factories_payroll import make_active_contract


class Fixture(TestCase):
    def setUp(self):
        self.user = make_user("taxadmin", is_superuser=True)
        self.company = make_company("Tax Co")
        admin = make_employee(
            company=self.company, email="taxadmin@test.horilla", user=self.user
        )
        # An Employee gets a contract on save, and the admin's would count as
        # one more contract with no filing status -- which is what the page
        # reports. Correct of the page, noise in these tests.
        Contract.objects.filter(employee_id=admin).delete()
        self.client.force_login(self.user)

    def employee(self, name, **contract):
        person = make_employee(
            company=self.company,
            email=f"{name.lower()}@tax.horilla",
            first_name=name,
        )
        Contract.objects.filter(employee_id=person).delete()
        make_active_contract(person, wage=30000.0, **contract)
        return person

    def status(self, name="Single", slabs=(), **fields):
        status = FilingStatus.objects.create(filing_status=name, **fields)
        for low, high, rate in slabs:
            TaxBracket.objects.create(
                filing_status_id=status,
                min_income=low,
                max_income=high,
                tax_rate=rate,
            )
        return status

    def page(self):
        return self.client.get(reverse("filing-status-view"))


class WhatEachStatusDoesTests(Fixture):
    def test_the_adjustments_carry_their_figures_above_the_slabs(self):
        """
        They are applied around whichever mode computes the tax, so a slab
        table read on its own is only part of the answer. Naming them twice
        would be repetition; the figures are the setting.
        """
        self.status(
            "India",
            slabs=[(0, None, 10)],
            standard_deduction=75000,
            rebate_income_limit=1200000,
            rebate_max_amount=60000,
            cess_percent=4,
        )
        body = self.page().content.decode()

        self.assertIn("Standard deduction", body)
        self.assertIn("Cess", body)
        self.assertIn("<b>75,000</b>", body)
        self.assertIn("<b>60,000 below 1,200,000</b>", body)
        self.assertIn("<b>4%</b>", body)


class WhatIsWrongTests(Fixture):
    def test_contracts_with_no_filing_status_are_counted(self):
        """The whole reason the page needed rebuilding."""
        self.employee("Ann")
        self.employee("Ben")

        response = self.page()
        self.assertEqual(response.context["unassigned"], 2)
        self.assertContains(response, "no income tax is worked out")

    def test_an_assigned_contract_is_not_counted_as_missing(self):
        status = self.status("Single", slabs=[(0, None, 10)])
        self.employee("Ann", filing_status=status)

        self.assertEqual(self.page().context["unassigned"], 0)

    def test_a_status_with_nothing_configured_is_flagged(self):
        """
        No slabs and no formula charges nothing to everyone on it -- the same
        silent nothing as having no status at all.
        """
        self.status("Empty")
        response = self.page()

        self.assertEqual(response.context["unconfigured"], 1)
        self.assertContains(response, "Nothing configured")

    def test_a_configured_status_is_not_flagged(self):
        self.status("Single", slabs=[(0, None, 10)])
        self.assertEqual(self.page().context["unconfigured"], 0)

    def test_a_formula_with_no_code_is_flagged(self):
        """use_py on its own computes nothing."""
        self.status("Coded", use_py=True, python_code="")
        self.assertEqual(self.page().context["unconfigured"], 1)


class SlabPresentationTests(Fixture):
    def test_it_is_hidden_without_permission_to_change(self):
        viewer = make_user("viewer")
        make_employee(company=self.company, email="viewer@test.horilla", user=viewer)
        from django.contrib.auth.models import Permission

        viewer.user_permissions.add(
            Permission.objects.get(codename="view_filingstatus")
        )
        single = self.status("Single", slabs=[(0, None, 10)])
        self.client.force_login(viewer)

        self.assertNotContains(self.page(), single.get_rules_url())


class PageTests(Fixture):

    def test_it_needs_permission(self):
        stranger = make_user("nosy")
        make_employee(company=self.company, email="nosy@test.horilla", user=stranger)
        self.client.force_login(stranger)

        self.assertNotEqual(self.page().status_code, 200)
