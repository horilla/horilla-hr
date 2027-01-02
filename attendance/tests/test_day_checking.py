"""Tests for attendance_day_checking() holiday handling."""

from django.test import TestCase

from attendance.methods.utils import attendance_day_checking
from attendance.tests.fixtures import HolidayFixtureMixin


class TestAttendanceDayChecking(HolidayFixtureMixin, TestCase):
    """
    attendance_day_checking() must return '00:00' only for holidays
    that apply to the given employee.
    """

    def test_specific_holiday_no_employee_does_not_reset(self):
        """No employee context: specific holiday is excluded, hour unchanged."""
        result = attendance_day_checking(str(self.specific_date), "08:00")
        self.assertEqual(result, "08:00")

    def test_specific_holiday_with_assigned_emp_a_resets(self):
        """emp_a is assigned to the specific holiday — hour must become 00:00."""
        result = attendance_day_checking(
            str(self.specific_date), "08:00", employee=self.emp_a
        )
        self.assertEqual(result, "00:00")

    def test_specific_holiday_with_unassigned_emp_b_unchanged(self):
        """emp_b is NOT in the specific holiday — hour must stay unchanged."""
        result = attendance_day_checking(
            str(self.specific_date), "08:00", employee=self.emp_b
        )
        self.assertEqual(result, "08:00")
