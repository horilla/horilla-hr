"""The Allowances and Deductions lists in Configuration leave out the standard, always applied items."""

import re

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from payroll.models.models import Allowance, Deduction

HX = {"HTTP_HX_REQUEST": "true"}


class ConfigurationListsTests(TestCase):
    def setUp(self):
        user = make_user("listsadmin", is_superuser=True)
        make_employee(
            company=make_company("Lists Co"), email="lists@test.horilla", user=user
        )
        self.client.force_login(user)
        Allowance.objects.create(title="Plain Allowance Row", is_fixed=True, amount=10)
        Deduction.objects.create(title="Plain Deduction Row", is_fixed=True, amount=10)
        self.standard_allowance = (
            Allowance.objects.entire().filter(is_system=True).first()
        )
        self.standard_deduction = (
            Deduction.objects.entire().filter(is_system=True).first()
        )

    def _body(self, name):
        return self.client.get(reverse(name), **HX).content.decode()

    @staticmethod
    def _shown(body, title):
        """Whether a cell of the list reads exactly ``title``."""
        return re.search(r">\s*" + re.escape(title) + r"\s*<", body) is not None

    def test_the_allowance_lists_hide_the_standard_items_and_keep_the_rest(self):
        for name in ("allowances-list-view", "allowances-card-view"):
            body = self._body(name)
            self.assertTrue(self._shown(body, "Plain Allowance Row"), name)
            self.assertFalse(self._shown(body, self.standard_allowance.title), name)

    def test_the_deduction_lists_hide_the_standard_items_and_keep_the_rest(self):
        for name in ("deduction-view-list", "deduction-view-card"):
            body = self._body(name)
            self.assertTrue(self._shown(body, "Plain Deduction Row"), name)
            self.assertFalse(self._shown(body, self.standard_deduction.title), name)

    def test_every_standard_item_is_hidden_not_just_one(self):
        body = self._body("allowances-list-view")
        for item in Allowance.objects.entire().filter(is_system=True):
            self.assertFalse(self._shown(body, item.title), item.title)
        body = self._body("deduction-view-list")
        for item in Deduction.objects.entire().filter(is_system=True):
            self.assertFalse(self._shown(body, item.title), item.title)


class AlwaysAppliedTabTests(TestCase):
    """The System Defaults tab lists the standard earnings and deductions together."""

    def setUp(self):
        user = make_user("aaadmin", is_superuser=True)
        make_employee(
            company=make_company("Always Co"), email="always@test.horilla", user=user
        )
        self.client.force_login(user)

    def _get(self, name):
        return self.client.get(reverse(name), **HX).content.decode()

    def test_the_tab_lists_every_standard_earning_and_deduction_in_one_table(self):
        html = self._get("payroll-settings-always-applied-tab")
        self.assertIn('data-always-applied="all"', html)
        for item in Allowance.objects.entire().filter(is_system=True):
            self.assertIn(f">{item.title}</span>", html)
        for item in Deduction.objects.entire().filter(is_system=True):
            self.assertIn(f">{item.title}</span>", html)
        self.assertIn('data-always-applied-kind="allowance"', html)
        self.assertIn('data-always-applied-kind="deduction"', html)
        self.assertIn("Earning", html)
        self.assertIn("Pre-Tax Deduction", html)

    def test_an_ordinary_component_is_not_in_the_tab(self):
        Allowance.objects.create(title="Ordinary Pay Row", is_fixed=True, amount=10)
        Deduction.objects.create(
            title="Ordinary Deduction Row", is_fixed=True, amount=10
        )
        html = self._get("payroll-settings-always-applied-tab")
        self.assertNotIn(">Ordinary Pay Row</span>", html)
        self.assertNotIn(">Ordinary Deduction Row</span>", html)


class ListColumnTests(TestCase):
    """The Allowances and Deductions lists read the way the components are now configured."""

    def setUp(self):
        user = make_user("colsadmin", is_superuser=True)
        make_employee(
            company=make_company("Cols Co"), email="cols@test.horilla", user=user
        )
        self.client.force_login(user)

    def _body(self, name):
        return self.client.get(reverse(name), **HX).content.decode()

    def test_applied_to_names_who_it_reaches(self):
        company = make_company("Applied Co")
        adam = make_employee(company=company, email="adam-applied@test.horilla")
        everyone = Allowance.objects.create(
            title="Cols Everyone",
            is_fixed=True,
            amount=1,
            include_active_employees=True,
        )
        picked = Allowance.objects.create(title="Cols Picked", is_fixed=True, amount=1)
        picked.specific_employees.add(adam)
        nobody = Allowance.objects.create(title="Cols Nobody", is_fixed=True, amount=1)
        self.assertEqual(everyone.get_applied_to_col(), "Everyone")
        everyone.exclude_employees.add(adam)
        self.assertEqual(everyone.get_applied_to_col(), "Everyone Except 1")
        self.assertEqual(picked.get_applied_to_col(), "1 Employee")
        self.assertEqual(nobody.get_applied_to_col(), "—")

    def test_applied_to_names_the_group_it_is_limited_to(self):
        from base.models import Department

        sales, _ = Department.objects.get_or_create(department="Cols Sales")
        rule = Deduction.objects.create(
            title="Cols Group", is_fixed=True, amount=1, apply_by="department"
        )
        rule.apply_departments.add(sales)
        self.assertEqual(rule.get_applied_to_col(), "Department: Cols Sales")
