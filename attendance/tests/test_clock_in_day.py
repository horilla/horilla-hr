"""Tests for clock_in_day: the attendance day, shift and schedule a punch belongs to."""

from datetime import date, time
from unittest.mock import Mock, patch

from django.test import TestCase

from attendance.methods.utils import clock_in_day, resolved_schedule
from attendance.models import Attendance
from attendance.views.clock_in_out import late_come
from base.methods import resolve_days
from base.models import Holidays
from base.tests.test_shift_resolver import make_row, make_shift
from horilla.testkit import make_company, make_employee

MON = date(2026, 11, 2)
TUE = date(2026, 11, 3)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


class ClockInDayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Clock In Day Co")
        cls.day_shift = make_shift("Day", WEEKDAYS)
        cls.night_shift = make_shift(
            "Night", ("monday",), start=time(22, 0), end=time(6, 0)
        )
        cls.employee = make_employee(
            company=cls.company, email="cid1@test.horilla", shift=cls.day_shift
        )
        cls.unshifted = make_employee(company=cls.company, email="cid2@test.horilla")

    def punch(self, day, at, employee=None):
        employee = employee or self.employee
        return clock_in_day(employee, employee.employee_work_info, day, at)

    def open_attendance(self, day, clock_out=None):
        return Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_in=time(22, 0),
            attendance_clock_out=clock_out,
            attendance_worked_hour="00:00",
            minimum_hour="08:00",
        )

    def test_a_working_day_uses_the_schedule_of_the_day(self):
        result = self.punch(MON, "09:05")
        self.assertEqual(result["attendance_date"], MON)
        self.assertEqual(result["day"].day, "monday")
        self.assertEqual(result["shift"], self.day_shift)
        self.assertEqual(
            (result["minimum_hour"], result["start_time_sec"], result["end_time_sec"]),
            ("08:00", 9 * 3600, 18 * 3600),
        )

    def test_a_roster_row_replaces_the_default_shift(self):
        make_row(self.employee, MON, self.night_shift)
        result = self.punch(MON, "22:30")
        self.assertEqual(result["shift"], self.night_shift)
        self.assertEqual(
            (result["start_time_sec"], result["end_time_sec"]), (22 * 3600, 6 * 3600)
        )

    def test_an_early_punch_closes_into_an_open_night_shift_of_yesterday(self):
        make_row(self.employee, MON, self.night_shift)
        self.open_attendance(MON)
        result = self.punch(TUE, "07:30")
        self.assertEqual(result["attendance_date"], MON)
        self.assertEqual(result["shift"], self.night_shift)

    def test_a_punch_before_the_night_shift_ends_belongs_to_yesterday(self):
        make_row(self.employee, MON, self.night_shift)
        self.assertEqual(self.punch(TUE, "05:00")["attendance_date"], MON)

    def test_a_punch_after_a_closed_night_shift_belongs_to_today(self):
        make_row(self.employee, MON, self.night_shift)
        self.open_attendance(MON, clock_out=time(6, 0))
        result = self.punch(TUE, "07:30")
        self.assertEqual(result["attendance_date"], TUE)
        self.assertEqual(result["shift"], self.day_shift)

    def test_an_afternoon_punch_belongs_to_today(self):
        make_row(self.employee, MON, self.night_shift)
        self.assertEqual(self.punch(MON, "22:00")["attendance_date"], MON)

    def test_a_holiday_has_no_schedule_and_keeps_the_default_shift(self):
        Holidays.objects.create(name="Clock Holiday", start_date=MON, end_date=MON)
        result = self.punch(MON, "10:00")
        self.assertEqual(
            (result["minimum_hour"], result["start_time_sec"], result["end_time_sec"]),
            ("00:00", 0, 0),
        )
        self.assertEqual(result["shift"], self.day_shift)

    def test_an_employee_without_a_shift_gets_no_shift_and_no_times(self):
        result = self.punch(MON, "10:00", employee=self.unshifted)
        self.assertIsNone(result["shift"])
        self.assertEqual(
            (result["minimum_hour"], result["start_time_sec"], result["end_time_sec"]),
            ("00:00", 0, 0),
        )

    def test_resolved_schedule_of_a_working_day_without_times_is_zero(self):
        resolved = resolve_days([self.unshifted], MON, MON).day(self.unshifted, MON)
        self.assertEqual(resolved_schedule(resolved), ("00:00", 0, 0))

    def test_a_day_without_a_schedule_is_never_late(self):
        with patch("attendance.views.clock_in_out.late_come_create") as create:
            self.assertIsNone(late_come(Mock(), 0, 0, self.day_shift))
        create.assert_not_called()
