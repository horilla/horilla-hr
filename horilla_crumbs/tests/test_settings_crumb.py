"""
The first crumb of a Settings page is "Settings", not "Payroll Settings".
"""

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user


class SettingsCrumbTests(TestCase):
    def setUp(self):
        company = make_company("Crumb Co")
        self.admin = make_user("crumb_admin", is_superuser=True)
        make_employee(
            company=company, email="crumb_admin@test.horilla", user=self.admin
        )
        self.client.force_login(self.admin)

    def _names(self, url_name):
        response = self.client.get(reverse(url_name))
        self.assertEqual(response.status_code, 200)
        return [crumb["name"] for crumb in response.context["breadcrumbs"]]

    def test_first_load_of_a_settings_page_starts_with_settings(self):
        names = self._names("system-preferences-view")
        self.assertEqual(names[1], "Settings")

    def test_no_settings_page_is_labelled_payroll_settings(self):
        for url_name in (
            "system-preferences-view",
            "leave-rules-view",
            "audit-history-view",
        ):
            with self.subTest(url_name=url_name):
                self.assertNotIn("Payroll Settings", self._names(url_name))

    def test_page_name_follows_the_settings_crumb(self):
        names = self._names("system-preferences-view")
        self.assertGreater(len(names), 2)
        self.assertEqual(names[1], "Settings")


class EncashmentSettingsUnderPayrollTests(TestCase):
    def setUp(self):
        company = make_company("Encash Crumb Co")
        self.admin = make_user("encash_crumb_admin", is_superuser=True)
        make_employee(
            company=company, email="encash_crumb_admin@test.horilla", user=self.admin
        )
        self.client.force_login(self.admin)

    def test_url_is_under_payroll(self):
        self.assertEqual(
            reverse("encashment-settings-view"), "/payroll/encashment-settings-view/"
        )

    def test_old_settings_path_is_gone(self):
        response = self.client.get("/settings/encashment-settings-view/")
        self.assertEqual(response.status_code, 404)

    def test_page_loads_and_trail_does_not_start_with_settings(self):
        response = self.client.get(reverse("encashment-settings-view"))
        self.assertEqual(response.status_code, 200)
        names = [crumb["name"] for crumb in response.context["breadcrumbs"]]
        self.assertNotIn("Settings", names, names)
        self.assertNotIn("Payroll Settings", names, names)
        self.assertEqual(names[1:], ["Payroll", "encashment-settings-view"])
