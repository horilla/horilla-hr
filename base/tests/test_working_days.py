"""Tests for get_working_days: roster-based for an employee, company-wide without one."""

from datetime import date

from base.methods import get_working_days
from base.models import Holidays
from base.tests.test_shift_resolver import (
    MON,
    SAT,
    SUN,
    TUE,
    WED,
    ResolverFixture,
    make_row,
)

WEEKDAYS_OF_THE_WEEK = [date(2026, 11, day) for day in range(2, 7)]


class EmployeeWorkingDaysTests(ResolverFixture):
    def days(self, employee=None, start=MON, end=SUN):
        return get_working_days(start, end, employee or self.employee)

    def test_a_weekday_shift_counts_its_five_days(self):
        result = self.days()
        self.assertEqual(result["total_working_days"], 5)
        self.assertEqual(sorted(result["working_days_on"]), WEEKDAYS_OF_THE_WEEK)
        self.assertEqual(sorted(result["company_leave_dates"]), [SAT, SUN])

    def test_a_published_day_off_is_not_a_working_day(self):
        make_row(self.employee, WED, is_off=True)
        result = self.days()
        self.assertEqual(result["total_working_days"], 4)
        self.assertNotIn(WED, result["working_days_on"])
        self.assertIn(WED, result["company_leave_dates"])

    def test_a_draft_day_off_is_ignored(self):
        make_row(self.employee, WED, is_off=True, published=False)
        self.assertEqual(self.days()["total_working_days"], 5)

    def test_a_working_row_on_a_week_off_counts(self):
        make_row(self.employee, SAT, shift=self.weekend_shift)
        result = self.days()
        self.assertEqual(result["total_working_days"], 6)
        self.assertIn(SAT, result["working_days_on"])
        self.assertNotIn(SAT, result["company_leave_dates"])

    def test_a_holiday_is_not_a_working_day(self):
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        result = self.days()
        self.assertEqual(result["total_working_days"], 4)
        self.assertIn(TUE, result["company_leave_dates"])

    def test_an_employee_without_a_shift_works_every_day(self):
        self.assertEqual(self.days(self.unshifted)["total_working_days"], 7)

    def test_an_employee_without_a_shift_still_gets_holidays_off(self):
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        self.assertEqual(self.days(self.unshifted)["total_working_days"], 6)

    def test_a_company_leave_takes_a_day_off_an_employee_without_a_shift(self):
        self.make_saturday_off()
        self.assertEqual(self.days(self.unshifted)["total_working_days"], 6)
        self.assertEqual(self.days()["total_working_days"], 5)

    def test_a_range_that_ends_before_it_starts_has_no_days(self):
        result = self.days(start=SUN, end=MON)
        self.assertEqual(result["total_working_days"], 0)
        self.assertEqual(result["working_days_on"], [])
        self.assertEqual(result["company_leave_dates"], [])

    def test_the_answer_is_kept_but_handed_out_as_a_copy(self):
        first = self.days()
        first["working_days_on"].append(SUN)
        again = self.days()
        self.assertEqual(sorted(again["working_days_on"]), WEEKDAYS_OF_THE_WEEK)


class CompanyWideWorkingDaysTests(ResolverFixture):
    def test_every_day_counts_without_an_employee(self):
        self.assertEqual(get_working_days(MON, SUN)["total_working_days"], 7)

    def test_a_company_leave_and_a_holiday_are_taken_off(self):
        self.make_saturday_off()
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        result = get_working_days(MON, SUN)
        self.assertEqual(result["total_working_days"], 5)
        self.assertEqual(sorted(result["company_leave_dates"]), [TUE, SAT])
