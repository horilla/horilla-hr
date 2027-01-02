"""Tests for the roster demo scenarios."""

from datetime import date, time, timedelta

from django.test import TestCase

from attendance.models import Attendance, AttendanceActivity
from base.demo_data.modules.roster_scenarios import DEMO_NOTE, backfill_roster_scenarios
from base.methods import resolve_days
from base.models import CompanyLeaves, Department, Holidays, Roster
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee
from leave.methods import get_leave_day_attendance

ANCHOR = date(2026, 3, 18)
HOLIDAY = date(2026, 3, 10)
LAST_WEEK = date(2026, 3, 9)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
SIX_DAYS = WEEKDAYS + ("saturday",)
PRECISE_EMAIL = "someone@precise-payroll-demo.horilla"
EMPLOYEE_COUNT = 21


def resolve(employee, day, include_drafts=False):
    return resolve_days([employee], day, day, include_drafts).day(employee, day)


class RosterScenarioTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Roster Demo Co")
        cls.own = make_shift("Weekdays", WEEKDAYS)
        cls.other = make_shift("Six Days", SIX_DAYS, start=time(7, 0), end=time(15, 0))
        cls.department = Department.objects.create(department="Planning")
        Holidays.objects.create(name="Demo Day", start_date=HOLIDAY, end_date=HOLIDAY)
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="6")
        cls.excluded = make_employee(
            company=cls.company,
            email=PRECISE_EMAIL,
            shift=cls.own,
            department=cls.department,
        )
        cls.employees = [
            make_employee(
                company=cls.company,
                email=f"demo{index}@test.horilla",
                shift=cls.other if 1 <= index <= 5 else cls.own,
                department=cls.department,
            )
            for index in range(EMPLOYEE_COUNT)
        ]
        cls.result = backfill_roster_scenarios(ANCHOR)

    def rows(self, note):
        return Roster.objects.filter(notes=DEMO_NOTE + note).order_by("date")

    def employee_of(self, note):
        return self.rows(note).first().employee

    def test_every_scenario_finds_an_employee_and_a_day(self):
        self.assertEqual(self.result["skipped"], [])

    def test_seeding_again_adds_no_filled_rows(self):
        filled = Roster.objects.filter(notes=DEMO_NOTE + "published roster")
        before = filled.count()
        backfill_roster_scenarios(ANCHOR)
        self.assertEqual(filled.count(), before)

    def test_a_week_off_can_be_worked_with_custom_times(self):
        row = self.rows("working on a week off").get()
        self.assertEqual(row.date.weekday(), 5)
        today = resolve(row.employee, row.date)
        self.assertTrue(today.is_working)
        self.assertEqual((today.start, today.end), (time(9, 0), time(17, 0)))

    def test_a_manual_day_off_beats_the_schedule(self):
        row = self.rows("day off on a working day").get()
        today = resolve(row.employee, row.date)
        self.assertEqual((today.kind, today.source), ("week_off", "manual"))

    def test_drafts_are_ignored_until_they_are_published(self):
        rows = self.rows("draft day off, ignored until published")
        row = rows.get()
        self.assertFalse(row.is_published)
        self.assertTrue(resolve(row.employee, row.date).is_working)
        self.assertFalse(
            resolve(row.employee, row.date, include_drafts=True).is_working
        )

    def test_an_off_row_on_a_holiday_is_a_manual_day_off(self):
        row = self.rows("day off on a holiday").get()
        today = resolve(row.employee, row.date)
        self.assertEqual((today.kind, today.source), ("week_off", "manual"))

    def test_working_on_a_week_off_is_eligible_for_compensatory_leave(self):
        saturday = LAST_WEEK + timedelta(days=5)
        employee = Attendance.objects.filter(
            attendance_date=saturday, employee_id__in=self.employees
        )
        eligible = [
            attendance
            for attendance in employee
            if attendance in get_leave_day_attendance(attendance.employee_id)
        ]
        self.assertEqual(len(eligible), 1)

    def test_working_on_a_manual_day_off_is_eligible(self):
        row = self.rows("day off, worked anyway").get()
        attendance = Attendance.objects.get(
            employee_id=row.employee, attendance_date=row.date
        )
        self.assertIn(attendance, get_leave_day_attendance(row.employee))

    def test_working_on_a_rostered_week_off_is_not_eligible(self):
        row = self.rows("working row on a week off, worked").get()
        attendance = Attendance.objects.get(
            employee_id=row.employee, attendance_date=row.date
        )
        self.assertNotIn(attendance, get_leave_day_attendance(row.employee))

    def test_every_demo_attendance_has_a_matching_activity(self):
        seeded = Attendance.objects.filter(employee_id__in=self.employees)
        self.assertTrue(seeded.exists())
        for attendance in seeded:
            activity = AttendanceActivity.objects.get(
                employee_id=attendance.employee_id,
                attendance_date=attendance.attendance_date,
            )
            self.assertEqual(activity.clock_in, attendance.attendance_clock_in)
            self.assertEqual(activity.clock_out, attendance.attendance_clock_out)
            self.assertEqual(
                activity.clock_out_date, attendance.attendance_clock_out_date
            )

    def test_running_again_adds_no_activities(self):
        before = AttendanceActivity.objects.count()
        backfill_roster_scenarios(ANCHOR)
        self.assertEqual(AttendanceActivity.objects.count(), before)

    def test_running_again_creates_nothing(self):
        again = backfill_roster_scenarios(ANCHOR)
        self.assertEqual(
            (again["rows"], again["attendance"], again["publish_logs"]), (0, 0, 0)
        )
