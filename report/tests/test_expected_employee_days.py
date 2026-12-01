"""Tests for count_expected_employee_days: the roster for employees with a shift."""

from base.models import Holidays
from base.tests.test_shift_resolver import MON, SUN, TUE, WED, ResolverFixture, make_row
from employee.models import Employee
from report.metrics._calendar import count_expected_employee_days


class ExpectedEmployeeDaysTests(ResolverFixture):
    def expected(self, *employees, start=MON, end=SUN):
        queryset = Employee.objects.filter(pk__in=[e.pk for e in employees])
        return count_expected_employee_days(queryset, start, end)

    def test_a_weekday_shift_is_expected_five_days_a_week(self):
        self.assertEqual(self.expected(self.employee), 5)

    def test_every_employee_adds_their_own_days(self):
        self.assertEqual(self.expected(self.employee, self.other), 10)

    def test_a_published_day_off_takes_a_day_away(self):
        make_row(self.employee, WED, is_off=True)
        self.assertEqual(self.expected(self.employee, self.other), 9)

    def test_a_draft_day_off_changes_nothing(self):
        make_row(self.employee, WED, is_off=True, published=False)
        self.assertEqual(self.expected(self.employee, self.other), 10)

    def test_a_working_row_on_a_week_off_adds_a_day(self):
        make_row(self.employee, SUN, shift=self.day_shift)
        self.assertEqual(self.expected(self.employee), 6)

    def test_a_holiday_takes_a_day_from_everyone(self):
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        self.assertEqual(self.expected(self.employee, self.other), 8)

    def test_a_shift_that_only_runs_on_saturday_is_expected_one_day(self):
        weekender = self.employee
        weekender.employee_work_info.shift_id = self.weekend_shift
        weekender.employee_work_info.save()
        self.assertEqual(self.expected(weekender), 1)

    def test_an_employee_without_a_shift_keeps_the_weekday_default(self):
        self.assertEqual(self.expected(self.unshifted), 5)

    def test_shifted_and_unshifted_employees_are_added_together(self):
        self.assertEqual(self.expected(self.employee, self.unshifted), 10)

    def test_a_range_that_ends_before_it_starts_is_empty(self):
        self.assertEqual(self.expected(self.employee, start=SUN, end=MON), 0)

    def test_no_employees_is_zero(self):
        self.assertEqual(self.expected(), 0)
