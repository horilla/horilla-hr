"""The demo attendance backfills follow the roster."""

from datetime import date, time, timedelta

from django.test import TestCase

from attendance.models import Attendance, AttendanceLateComeEarlyOut
from base.demo_data.modules.attendance_trend import (
    backfill_attendance_density,
    reconcile_attendance_with_roster,
)
from base.methods import resolve_days
from base.models import Holidays
from base.tests.test_shift_resolver import make_row, make_shift
from horilla.testkit import make_company, make_employee

ANCHOR = date(2026, 3, 18)
HOLIDAY = date(2026, 3, 10)
DAY_OFF = date(2026, 3, 12)
SATURDAY = date(2026, 3, 14)
YESTERDAY = ANCHOR - timedelta(days=1)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
PRECISE_EMAIL = "someone@precise-payroll-demo.horilla"


def punch(employee, day, shift):
    return Attendance.objects.create(
        employee_id=employee,
        shift_id=shift,
        attendance_date=day,
        attendance_clock_in_date=day,
        attendance_clock_in=time(9, 0),
        attendance_clock_out_date=day,
        attendance_clock_out=time(17, 0),
        attendance_worked_hour="08:00",
        minimum_hour="08:00",
    )


class RosterFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Demo Attendance Co")
        cls.own = make_shift("Weekdays", WEEKDAYS)
        cls.other = make_shift("Late", WEEKDAYS, start=time(13, 0), end=time(21, 0))
        Holidays.objects.create(name="Demo Day", start_date=HOLIDAY, end_date=HOLIDAY)
        cls.worker = make_employee(
            company=cls.company, email="worker@demo-attendance.test", shift=cls.own
        )
        make_row(cls.worker, DAY_OFF, is_off=True)
        make_row(cls.worker, YESTERDAY, shift=cls.other)
        make_row(cls.worker, SATURDAY, shift=cls.other)


class DensityTests(RosterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.created = backfill_attendance_density(ANCHOR)

    def dates(self):
        return set(
            Attendance.objects.filter(employee_id=self.worker).values_list(
                "attendance_date", flat=True
            )
        )

    def test_nothing_lands_on_a_holiday_or_a_roster_day_off(self):
        dates = self.dates()
        self.assertNotIn(HOLIDAY, dates)
        self.assertNotIn(DAY_OFF, dates)

    def test_every_day_is_one_the_roster_calls_working(self):
        dates = sorted(self.dates())
        resolved = resolve_days([self.worker], dates[0], dates[-1])
        self.assertTrue(all(resolved.day(self.worker, day).is_working for day in dates))


class ReconcileTests(RosterFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.precise = make_employee(
            company=cls.company, email=PRECISE_EMAIL, shift=cls.own
        )
        cls.regular_day = date(2026, 3, 11)
        for day in (HOLIDAY, DAY_OFF, cls.regular_day, SATURDAY):
            punch(cls.worker, day, cls.own)
        AttendanceLateComeEarlyOut(
            attendance_id=Attendance.objects.get(
                employee_id=cls.worker, attendance_date=HOLIDAY
            ),
            type="late_come",
        ).save()
        punch(cls.precise, HOLIDAY, cls.own)
        cls.removed = reconcile_attendance_with_roster(ANCHOR)

    def kept(self, employee):
        return set(
            Attendance.objects.filter(employee_id=employee).values_list(
                "attendance_date", flat=True
            )
        )

    def test_days_the_roster_calls_off_lose_their_attendance(self):
        self.assertEqual(self.removed, 2)
        self.assertNotIn(HOLIDAY, self.kept(self.worker))
        self.assertNotIn(DAY_OFF, self.kept(self.worker))

    def test_working_days_keep_theirs(self):
        self.assertEqual(self.kept(self.worker), {self.regular_day, SATURDAY})

    def test_the_precise_payroll_employee_is_left_alone(self):
        self.assertEqual(self.kept(self.precise), {HOLIDAY})
