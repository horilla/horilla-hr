"""The login page on a database with no payroll settings: nobody is logged in and no company is selected."""

from django.test import TestCase

from payroll.models.tax_models import PayrollSettings


class FreshLoginPageTests(TestCase):
    def setUp(self):
        PayrollSettings.objects.entire().delete()

    def test_the_login_page_opens_and_creates_the_global_currency_row(self):
        response = self.client.get("/login/?next=/")
        self.assertEqual(response.status_code, 200)
        row = PayrollSettings.objects.entire().get()
        self.assertIsNone(row.company_id)
        self.assertEqual(row.currency_symbol, "$")

    def test_a_second_visit_reuses_that_row(self):
        self.client.get("/login/")
        self.client.get("/login/")
        self.assertEqual(PayrollSettings.objects.entire().count(), 1)
