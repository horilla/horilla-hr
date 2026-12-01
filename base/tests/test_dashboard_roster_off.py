"""
Main dashboard: who is expected today follows the roster. An employee the roster
has off today is on week off, not absent, and the card list agrees with the tile.
"""

from datetime import date, time

from django.test import TestCase
from django.urls import reverse

from attendance.filters import get_expected_to_check_in
from attendance.models import Attendance
from base.models import (
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    Holidays,
    Roster,
)
from base.tests.test_shift_resolver import WEEKDAYS
from employee.models import Employee
from horilla.testkit.factories import make_company, make_employee, make_user

EVERY_DAY = WEEKDAYS + ("saturday", "sunday")


def clock_in(employee):
    Attendance.objects.create(
        employee_id=employee,
        attendance_date=date.today(),
        attendance_clock_in_date=date.today(),
        attendance_clock_in=time(8, 0),
        attendance_worked_hour="00:00",
        minimum_hour="08:00",
    )


def day_off(employee, published=True):
    return Roster.objects.create(
        employee=employee,
        date=date.today(),
        is_off=True,
        is_published=published,
        source="manual",
    )


class RosterOffTodayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Roster Off Ltd")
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
        cls.first, cls.second, cls.third = (
            make_employee(
                company=company, email=f"{name}@off.test", first_name=name, shift=shift
            )
            for name in ("first", "second", "third")
        )
        cls.boss = make_user("offboss", is_superuser=True)
        make_employee(company=company, email="offboss@off.test", user=cls.boss)

    def get(self, name):
        self.client.force_login(self.boss)
        return self.client.get(reverse(name)).json()

    def test_everyone_with_a_shift_is_expected_when_nobody_is_off(self):
        data = self.get("dashboard-kpi-data")
        self.assertEqual((data["expected_today"], data["not_checked_in"]), (3, 3))
        self.assertEqual((data["week_off_count"], data["week_off_today"]), (0, False))

    def test_an_employee_on_a_day_off_is_week_off_not_absent(self):
        day_off(self.first)
        data = self.get("dashboard-kpi-data")
        self.assertEqual((data["expected_today"], data["not_checked_in"]), (2, 2))
        self.assertEqual((data["week_off_count"], data["week_off_today"]), (1, True))

    def test_the_rate_is_taken_over_the_people_who_are_expected(self):
        day_off(self.first)
        clock_in(self.second)
        data = self.get("dashboard-kpi-data")
        self.assertEqual(data["attendance_rate"], 50.0)

    def test_an_employee_on_a_day_off_who_checks_in_anyway_is_present(self):
        day_off(self.first)
        clock_in(self.first)
        data = self.get("dashboard-kpi-data")
        self.assertEqual(data["present_today"], 1)
        self.assertEqual(data["expected_today"], 3)
        self.assertEqual(data["week_off_count"], 0)

    def test_a_draft_day_off_changes_nothing(self):
        day_off(self.first, published=False)
        data = self.get("dashboard-kpi-data")
        self.assertEqual((data["expected_today"], data["week_off_count"]), (3, 0))

    def test_a_holiday_puts_everyone_on_week_off(self):
        Holidays.objects.create(
            name="Founders", start_date=date.today(), end_date=date.today()
        )
        data = self.get("dashboard-kpi-data")
        self.assertEqual((data["expected_today"], data["not_checked_in"]), (0, 0))
        self.assertEqual((data["week_off_count"], data["week_off_today"]), (3, True))

    def test_the_card_list_leaves_out_the_employee_on_a_day_off(self):
        day_off(self.first)
        expected = get_expected_to_check_in(Employee.objects.all(), None, date.today())
        self.assertEqual({e.pk for e in expected}, {self.second.pk, self.third.pk})

    def test_the_card_list_is_empty_on_a_holiday(self):
        Holidays.objects.create(
            name="Founders", start_date=date.today(), end_date=date.today()
        )
        expected = get_expected_to_check_in(Employee.objects.all(), None, date.today())
        self.assertEqual(list(expected), [])

    def test_the_tile_and_the_card_list_agree(self):
        day_off(self.first)
        clock_in(self.second)
        data = self.get("dashboard-kpi-data")
        expected = get_expected_to_check_in(Employee.objects.all(), None, date.today())
        self.assertEqual(data["not_checked_in"], expected.count())
        self.assertEqual(data["expected_to_check_in"], expected.count())

    def test_the_attendance_dashboard_counts_the_same_people(self):
        day_off(self.first)
        main = self.get("dashboard-kpi-data")
        attendance = self.get("attendance-dashboard-kpi")
        self.assertEqual(
            main["expected_to_check_in"], attendance["expected_to_check_in"]
        )
