"""Tests for the attendance dashboard's expected work days."""

from datetime import date

from attendance.dashboard import _expected_work_days
from base.models import Holidays
from base.tests.test_shift_resolver import MON, SUN, TUE, WED, ResolverFixture, make_row
from employee.models import Employee
from leave.models import LeaveRequest, LeaveType

THU = date(2026, 11, 5)
FRI = date(2026, 11, 6)
WORKING_WEEK = [MON, TUE, WED, THU, FRI]


class ExpectedWorkDaysTests(ResolverFixture):
    def expected(self, employee, start=MON, end=SUN):
        employees = Employee.objects.filter(pk__in=[employee.pk])
        return _expected_work_days(employees, start, end)[employee.pk]

    def leave(self, employee, first, last, days):
        leave_type = LeaveType.objects.create(name="Casual", payment="paid")
        return LeaveRequest.objects.create(
            employee_id=employee,
            leave_type_id=leave_type,
            start_date=first,
            end_date=last,
            requested_days=days,
            description="Test",
            status="approved",
        )

    def test_a_shifted_employee_is_expected_on_the_scheduled_weekdays(self):
        self.assertEqual(self.expected(self.employee), WORKING_WEEK)

    def test_a_published_day_off_is_not_expected(self):
        make_row(self.employee, WED, is_off=True)
        self.assertEqual(self.expected(self.employee), [MON, TUE, THU, FRI])

    def test_a_draft_day_off_is_still_expected(self):
        make_row(self.employee, WED, is_off=True, published=False)
        self.assertEqual(self.expected(self.employee), WORKING_WEEK)

    def test_a_working_row_on_a_week_off_is_expected(self):
        make_row(self.employee, SUN, shift=self.day_shift)
        self.assertEqual(self.expected(self.employee), WORKING_WEEK + [SUN])

    def test_a_holiday_is_not_expected_for_a_shifted_employee(self):
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        self.assertEqual(self.expected(self.employee), [MON, WED, THU, FRI])

    def test_an_employee_without_a_shift_keeps_the_weekday_default(self):
        self.assertEqual(self.expected(self.unshifted), WORKING_WEEK)

    def test_a_holiday_is_not_expected_for_an_employee_without_a_shift(self):
        Holidays.objects.create(name="Founders", start_date=TUE, end_date=TUE)
        self.assertEqual(self.expected(self.unshifted), [MON, WED, THU, FRI])

    def test_approved_leave_is_not_expected(self):
        self.leave(self.employee, WED, THU, 2)
        self.assertEqual(self.expected(self.employee), [MON, TUE, FRI])

    def test_leave_that_spills_past_the_range_only_removes_the_days_inside_it(self):
        self.leave(self.employee, FRI, date(2026, 11, 10), 3)
        self.assertEqual(self.expected(self.employee), [MON, TUE, WED, THU])

    def test_days_before_joining_are_not_expected(self):
        work_info = self.employee.employee_work_info
        work_info.date_joining = WED
        work_info.save()
        self.assertEqual(self.expected(self.employee), [WED, THU, FRI])

    def test_every_employee_gets_their_own_days(self):
        make_row(self.other, THU, is_off=True)
        employees = Employee.objects.filter(pk__in=[self.employee.pk, self.other.pk])
        result = _expected_work_days(employees, MON, SUN)
        self.assertEqual(result[self.employee.pk], WORKING_WEEK)
        self.assertEqual(result[self.other.pk], [MON, TUE, WED, FRI])
