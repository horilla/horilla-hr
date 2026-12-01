"""Tests for the roster demo scenarios."""

from datetime import date, time, timedelta

from django.test import TestCase
from django.utils import timezone

from attendance.models import Attendance, AttendanceActivity
from base.demo_data.modules.roster_scenarios import DEMO_NOTE, backfill_roster_scenarios
from base.methods import resolve_days
from base.models import CompanyLeaves, Department, Holidays, Roster, RosterPublishLog
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee
from leave.methods import get_leave_day_attendance

ANCHOR = date(2026, 3, 18)
HOLIDAY = date(2026, 3, 10)
NEXT_WEEK = date(2026, 3, 23)
LAST_WEEK = date(2026, 3, 9)
YESTERDAY = ANCHOR - timedelta(days=1)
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

    def test_about_one_employee_in_three_gets_planned_changes(self):
        planned = Roster.objects.filter(notes__startswith=DEMO_NOTE + "planned")
        employees = {row.employee_id for row in planned}
        self.assertEqual(len(employees), EMPLOYEE_COUNT // 3)
        self.assertTrue(planned.filter(is_off=True).exists())
        self.assertTrue(planned.filter(is_off=False).exists())

    def test_default_working_days_get_a_published_row_on_the_own_shift(self):
        filled = Roster.objects.filter(notes=DEMO_NOTE + "published roster")
        self.assertGreater(filled.count(), 0)
        for row in filled.select_related("employee__employee_work_info")[:30]:
            self.assertTrue(row.is_published and not row.is_off)
            self.assertEqual(row.shift_id, row.employee.employee_work_info.shift_id_id)

    def test_filled_days_keep_their_default_kind(self):
        filled = Roster.objects.filter(notes=DEMO_NOTE + "published roster")
        for row in filled[:30]:
            self.assertEqual(resolve(row.employee, row.date).kind, "working")

    def test_seeding_again_adds_no_filled_rows(self):
        filled = Roster.objects.filter(notes=DEMO_NOTE + "published roster")
        before = filled.count()
        backfill_roster_scenarios(ANCHOR)
        self.assertEqual(filled.count(), before)

    def test_planned_changes_are_future_published_days(self):
        planned = Roster.objects.filter(notes__startswith=DEMO_NOTE + "planned")
        self.assertTrue(all(row.date > ANCHOR and row.is_published for row in planned))

    def test_the_payroll_demo_employee_is_left_alone(self):
        self.assertFalse(Roster.objects.filter(employee=self.excluded).exists())
        self.assertFalse(Attendance.objects.filter(employee_id=self.excluded).exists())

    def test_a_shift_swap_covers_the_working_week(self):
        rows = self.rows("shift swap for the week")
        self.assertEqual(rows.count(), 5)
        employee = rows.first().employee
        for row in rows:
            self.assertEqual(resolve(employee, row.date).shift, self.other)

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

    def test_the_overnight_shift_ends_after_midnight(self):
        row = self.rows("overnight shift").get()
        today = resolve(row.employee, row.date)
        self.assertTrue(today.is_night)
        self.assertEqual((today.start, today.end), (time(22, 0), time(6, 0)))

    def test_a_half_day_carries_its_own_minimum(self):
        row = self.rows("half day").get()
        today = resolve(row.employee, row.date)
        self.assertEqual((today.min_hours, today.end), ("04:00", time(13, 0)))

    def test_a_working_row_beats_a_holiday(self):
        row = self.rows("working on a holiday").get()
        self.assertEqual(row.date, HOLIDAY)
        self.assertTrue(resolve(row.employee, HOLIDAY).is_working)

    def test_an_off_row_on_a_holiday_is_a_manual_day_off(self):
        row = self.rows("day off on a holiday").get()
        today = resolve(row.employee, row.date)
        self.assertEqual((today.kind, today.source), ("week_off", "manual"))

    def test_a_working_row_beats_a_company_leave(self):
        row = self.rows("working on a company leave day").get()
        self.assertEqual(row.date.weekday(), 6)
        self.assertTrue(resolve(row.employee, row.date).is_working)

    def test_a_long_leave_block_is_seven_days_in_a_row(self):
        rows = list(self.rows("long leave block"))
        self.assertEqual(len(rows), 7)
        self.assertTrue(all(row.is_off for row in rows))
        self.assertEqual(rows[-1].date - rows[0].date, timedelta(days=6))

    def test_request_and_rotation_rows_keep_their_source(self):
        self.assertEqual(
            set(self.rows("approved shift request").values_list("source", flat=True)),
            {"request"},
        )
        self.assertEqual(
            set(self.rows("rotating shift").values_list("source", flat=True)),
            {"rotation"},
        )

    def test_early_rows_run_across_the_month_end(self):
        dates = list(
            self.rows("early shift across the month end").values_list("date", flat=True)
        )
        self.assertEqual(
            dates,
            [date(2026, 3, 30), date(2026, 3, 31), date(2026, 4, 1), date(2026, 4, 2)],
        )

    def test_a_department_day_off_covers_everyone_in_it(self):
        day = NEXT_WEEK + timedelta(days=11)
        off = Roster.objects.filter(date=day, is_off=True)
        self.assertEqual(off.count(), EMPLOYEE_COUNT)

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

    def test_the_overnight_shift_closes_after_midnight(self):
        row = self.rows("overnight shift, closed after midnight").get()
        attendance = Attendance.objects.get(
            employee_id=row.employee, attendance_date=YESTERDAY
        )
        self.assertEqual(attendance.attendance_clock_out_date, ANCHOR)
        self.assertEqual(attendance.attendance_clock_out, time(6, 5))

    def test_the_overnight_shift_can_be_left_open(self):
        row = self.rows("overnight shift, not clocked out").get()
        attendance = Attendance.objects.get(
            employee_id=row.employee, attendance_date=YESTERDAY
        )
        self.assertIsNone(attendance.attendance_clock_out)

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

    def test_the_closed_overnight_activity_ends_after_midnight(self):
        row = self.rows("overnight shift, closed after midnight").get()
        activity = AttendanceActivity.objects.get(
            employee_id=row.employee, attendance_date=YESTERDAY
        )
        self.assertEqual(timezone.localtime(activity.in_datetime).date(), YESTERDAY)
        self.assertEqual(timezone.localtime(activity.out_datetime).date(), ANCHOR)

    def test_the_open_overnight_activity_has_no_clock_out(self):
        row = self.rows("overnight shift, not clocked out").get()
        activity = AttendanceActivity.objects.get(
            employee_id=row.employee, attendance_date=YESTERDAY
        )
        self.assertIsNone(activity.clock_out)
        self.assertIsNone(activity.out_datetime)

    def test_running_again_adds_no_activities(self):
        before = AttendanceActivity.objects.count()
        backfill_roster_scenarios(ANCHOR)
        self.assertEqual(AttendanceActivity.objects.count(), before)

    def test_a_publish_log_is_written_for_the_department(self):
        log = RosterPublishLog.objects.get(department=self.department)
        self.assertEqual(log.from_date, NEXT_WEEK)
        self.assertGreater(log.total_employees, 0)

    def test_running_again_creates_nothing(self):
        again = backfill_roster_scenarios(ANCHOR)
        self.assertEqual(
            (again["rows"], again["attendance"], again["publish_logs"]), (0, 0, 0)
        )
