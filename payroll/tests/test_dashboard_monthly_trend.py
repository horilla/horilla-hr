"""The payroll cost trend shows the six calendar months up to the selected period."""

from datetime import date

from django.test import Client, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_payslip


class DashboardMonthlyTrendTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Trend Co")
        cls.user = make_user("trend_admin", password="secret123", is_superuser=True)
        cls.employee = make_employee(
            company=company, email="trend_admin@test.horilla", user=cls.user
        )

    def trend(self, to_date):
        client = Client()
        client.force_login(type(self.user).objects.get(pk=self.user.pk))
        response = client.get(
            reverse("payroll-dashboard-trend"), {"to_date": to_date.isoformat()}
        )
        self.assertEqual(response.status_code, 200)
        return response.json()["months"]

    def test_every_month_appears_once(self):
        months = [date(2026, month, 1) for month in range(1, 13)]
        months += [date(2027, month, 1) for month in range(1, 13)]
        for end in range(5, len(months)):
            to_date = months[end].replace(day=15)
            with self.subTest(to_date=to_date):
                self.assertEqual(
                    [month["month"] for month in self.trend(to_date)],
                    [m.strftime("%b %Y") for m in months[end - 5 : end + 1]],
                )

    def test_february_is_included_in_march(self):
        make_payslip(
            employee=self.employee,
            start_date=date(2027, 2, 1),
            end_date=date(2027, 2, 28),
            net_pay=4000,
        )
        net = {month["month"]: month["net"] for month in self.trend(date(2027, 3, 31))}
        self.assertEqual(net["Feb 2027"], 4000)
