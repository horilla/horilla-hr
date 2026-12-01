"""Tests for the day checks that follow the roster: minimum hour, night shift, company leave."""

from datetime import date, time

from django.test import TestCase

from attendance.methods.utils import attendance_day_checking
from attendance.models import Attendance
from base.methods import get_company_leave_dates, is_company_leave
from base.models import CompanyLeaves, Holidays
from base.tests.test_shift_resolver import make_row, make_shift
from horilla.testkit import make_company, make_employee

MON = date(2026, 11, 2)
SAT = date(2026, 11, 7)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


class RosterDayCheckTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Day Checks Co")
        cls.day_shift = make_shift("Day", WEEKDAYS)
        cls.night_shift = make_shift(
            "Night", ("monday",), start=time(22, 0), end=time(6, 0)
        )
        cls.employee = make_employee(
            company=cls.company, email="dc1@test.horilla", shift=cls.day_shift
        )

    def attendance(self, day, minimum_hour="08:00"):
        return Attendance(
            employee_id=self.employee,
            attendance_date=day,
            shift_id=self.day_shift,
            minimum_hour=minimum_hour,
            attendance_clock_in_date=day,
        )

    def test_a_working_day_keeps_its_minimum_hour(self):
        attendance = self.attendance(MON)
        attendance.is_holiday = True
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "08:00")
        self.assertFalse(attendance.is_holiday)

    def test_a_published_roster_off_day_zeroes_the_minimum_hour(self):
        make_row(self.employee, MON, is_off=True)
        attendance = self.attendance(MON)
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "00:00")
        self.assertTrue(attendance.is_holiday)

    def test_a_draft_roster_off_day_is_ignored(self):
        make_row(self.employee, MON, is_off=True, published=False)
        attendance = self.attendance(MON)
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "08:00")
        self.assertFalse(attendance.is_holiday)

    def test_a_weekday_the_default_shift_has_no_schedule_is_a_week_off(self):
        attendance = self.attendance(SAT)
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "00:00")
        self.assertTrue(attendance.is_holiday)

    def test_a_manual_working_row_on_a_holiday_is_a_normal_day(self):
        Holidays.objects.create(name="Check Holiday", start_date=MON, end_date=MON)
        make_row(self.employee, MON, self.day_shift)
        attendance = self.attendance(MON)
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "08:00")
        self.assertFalse(attendance.is_holiday)

    def test_a_holiday_zeroes_the_minimum_hour(self):
        Holidays.objects.create(name="Check Holiday", start_date=MON, end_date=MON)
        attendance = self.attendance(MON)
        attendance.adjust_minimum_hour()
        self.assertEqual(attendance.minimum_hour, "00:00")
        self.assertTrue(attendance.is_holiday)

    def test_night_shift_follows_the_roster_row(self):
        attendance = self.attendance(MON)
        self.assertFalse(attendance.is_night_shift())
        make_row(self.employee, MON, self.night_shift)
        self.assertTrue(self.attendance(MON).is_night_shift())

    def test_day_checking_follows_the_roster_for_an_employee(self):
        self.assertEqual(
            attendance_day_checking(str(MON), "08:00", self.employee), "08:00"
        )
        make_row(self.employee, MON, is_off=True)
        self.assertEqual(
            attendance_day_checking(str(MON), "08:00", self.employee), "00:00"
        )

    def test_day_checking_without_an_employee_ignores_the_roster(self):
        make_row(self.employee, MON, is_off=True)
        self.assertEqual(attendance_day_checking(str(MON), "08:00"), "08:00")

    def test_company_leave_agrees_with_the_dates_function(self):
        CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="4")
        dates = get_company_leave_dates(2026)
        self.assertIn(date(2026, 9, 11), dates)
        self.assertIs(is_company_leave(date(2026, 9, 11)), True)
        self.assertIs(is_company_leave(date(2026, 9, 18)), False)
