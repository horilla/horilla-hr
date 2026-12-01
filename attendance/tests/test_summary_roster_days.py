"""
Monthly summary: working days follow the employee's roster, and days still to come
are upcoming, not absent.
"""

from datetime import date, time, timedelta

from django.test import TestCase

from attendance.forms import get_date_list
from attendance.views.summary import build_monthly_summary
from base.models import EmployeeShift, EmployeeShiftDay, EmployeeShiftSchedule, Roster
from base.tests.test_shift_resolver import WEEKDAYS
from employee.models import Employee
from horilla.testkit.factories import make_company, make_employee

EVERY_DAY = WEEKDAYS + ("saturday", "sunday")
FIRST, LAST = date(2026, 10, 5), date(2026, 10, 9)
DAY_OFF = date(2026, 10, 7)


class SummaryRosterDaysTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Summary Roster Ltd")
        shift = EmployeeShift.objects.create(employee_shift="Every Day")
        shift.company_id.add(company)
        for name in EVERY_DAY:
            EmployeeShiftSchedule.objects.create(
                shift_id=shift,
                day=EmployeeShiftDay.objects.get(day=name),
                start_time=time(8, 0),
                end_time=time(16, 0),
                minimum_working_hour="08:00",
            )
        cls.employee = make_employee(
            company=company, email="rows@summary.test", first_name="Rows", shift=shift
        )
        cls.other = make_employee(
            company=company, email="other@summary.test", first_name="Other", shift=shift
        )
        Roster.objects.create(
            employee=cls.employee,
            date=DAY_OFF,
            is_off=True,
            is_published=True,
            source="manual",
        )

    def rows(self, start, end):
        rows, header, _totals = build_monthly_summary(
            start,
            end,
            Employee.objects.filter(pk__in=[self.employee.pk, self.other.pk]),
        )
        return {row["employee"].pk: row for row in rows}, header

    def test_a_row_counts_the_working_days_of_its_own_employee(self):
        rows, _header = self.rows(FIRST, LAST)
        self.assertEqual(rows[self.employee.pk]["total_working"], 4)
        self.assertEqual(rows[self.other.pk]["total_working"], 5)

    def test_the_day_off_is_a_week_off_not_an_absence(self):
        rows, _header = self.rows(FIRST, LAST)
        self.assertEqual(rows[self.employee.pk]["week_off"], 1)
        self.assertEqual(rows[self.employee.pk]["absent"], 4)
        self.assertEqual(rows[self.other.pk]["absent"], 5)

    def test_days_still_to_come_are_upcoming_and_not_absent(self):
        today = date.today()
        rows, _header = self.rows(today + timedelta(days=1), today + timedelta(days=7))
        row = rows[self.other.pk]
        self.assertEqual((row["absent"], row["upcoming_days"]), (0, 7))
        self.assertEqual(row["total_working"], 7)

    def test_a_range_across_today_splits_the_past_from_the_future(self):
        today = date.today()
        rows, _header = self.rows(today - timedelta(days=2), today + timedelta(days=2))
        row = rows[self.other.pk]
        self.assertEqual((row["absent"], row["upcoming_days"]), (3, 2))

    def test_a_request_cannot_be_made_for_the_employees_day_off(self):
        self.assertEqual(get_date_list(self.employee, DAY_OFF, DAY_OFF), [])
