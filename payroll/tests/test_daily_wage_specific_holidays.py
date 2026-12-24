"""daily_computation counts only the holidays that apply to the employee being paid."""

from datetime import date

from django.test import TestCase

from base.models import CompanyLeaves, Holidays
from horilla.testkit import make_company, make_employee
from payroll.methods.methods import daily_computation
from payroll.models.models import Contract


class DailyWageSpecificHolidayTests(TestCase):
    def setUp(self):
        CompanyLeaves.objects.all().delete()
        for weekday in ("5", "6"):  # Saturday, Sunday
            CompanyLeaves.objects.create(based_on_week=None, based_on_week_day=weekday)
        company = make_company("Daily Co")
        self.employee = make_employee(company=company, email="daily@test.horilla")
        self.other = make_employee(company=company, email="other@test.horilla")
        Contract.objects.filter(employee_id=self.employee).delete()
        Contract.objects.create(
            contract_name="Daily",
            employee_id=self.employee,
            contract_start_date=date(2024, 1, 1),
            wage_type="daily",
            wage=100.0,
            contract_status="active",
        )
        self.start, self.end = date(2024, 3, 4), date(2024, 3, 8)  # Mon-Fri

    def _specific_holiday(self, employee):
        holiday = Holidays.objects.create(
            name="Specific",
            start_date=date(2024, 3, 6),
            end_date=date(2024, 3, 6),
            is_specific=True,
        )
        holiday.employees.add(employee)

    def test_holiday_for_someone_else_is_a_working_day(self):
        self._specific_holiday(self.other)
        self.assertEqual(
            daily_computation(self.employee, 100.0, self.start, self.end)["basic_pay"],
            500.0,
        )

    def test_own_specific_holiday_is_not_a_working_day(self):
        self._specific_holiday(self.employee)
        self.assertEqual(
            daily_computation(self.employee, 100.0, self.start, self.end)["basic_pay"],
            400.0,
        )
