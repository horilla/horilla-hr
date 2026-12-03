"""A day still to come (day_has_happened) is Upcoming in every view, whatever is on it so far."""

import datetime

from django.test import SimpleTestCase, TestCase

from attendance.models import Attendance
from attendance.views import summary
from attendance.views.summary import day_has_happened
from employee.models import Employee
from horilla.testkit import make_company, make_employee
from horilla.testkit.factories import make_attendance

PAST = datetime.date(2026, 9, 2)  # a Wednesday


def next_wednesday_a_week_on():
    today = datetime.date.today()
    return today + datetime.timedelta(days=7 + (2 - today.weekday()) % 7)


class DayHasHappenedTests(SimpleTestCase):
    def test_today_and_before_have_happened(self):
        today = datetime.date.today()
        self.assertTrue(day_has_happened(today))
        self.assertTrue(day_has_happened(today - datetime.timedelta(days=1)))
        self.assertFalse(day_has_happened(today + datetime.timedelta(days=1)))


class StillToComeTests(TestCase):
    """10h worked (2h approved overtime) on a day that is also approved leave.

    Attendance.save() refuses a future date, so the record is saved on a past
    day and moved, as an import or bulk_create can leave one.
    """

    def setUp(self):
        company = make_company("Still To Come Co")
        self.employee = make_employee(company=company, email="stc@test.horilla")

    def record_on(self, day):
        from leave.models import LeaveRequest, LeaveType

        attendance = make_attendance(
            employee=self.employee, attendance_date=PAST, overtime_second=2 * 3600
        )
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_out_date=day,
        )
        LeaveRequest.objects.create(
            employee_id=self.employee,
            leave_type_id=LeaveType.objects.create(name="Full", payment="paid"),
            start_date=day,
            end_date=day,
            requested_days=1,
            description="Test",
            status="approved",
        )

    def calendar(self, day):
        context = summary._build_calendar_context(self.employee, day, day)
        cell = [
            c
            for m in context["months"]
            for w in m["weeks"]
            for c in w
            if c and c["date"] == day
        ][0]
        return cell, context["cal_summary"]

    def row(self, day):
        rows, _w, _t = summary.build_monthly_summary(
            day, day, Employee.objects.filter(pk=self.employee.pk)
        )
        return rows[0]

    @staticmethod
    def overtime(totals):
        return (
            totals["ot_regular_seconds"]
            + totals["ot_week_off_seconds"]
            + totals["ot_holiday_seconds"]
            + totals["ot_pending_seconds"]
        )

    def test_a_day_that_has_happened_counts_what_was_worked(self):
        self.record_on(PAST)
        row = self.row(PAST)
        self.assertEqual(row["worked_seconds"], 10 * 3600)
        self.assertEqual(self.overtime(row), 2 * 3600)
        self.assertEqual(row["conflict_days"], 1)
        cell, counts = self.calendar(PAST)
        self.assertEqual(counts["worked_label"], summary._secs_to_label(10 * 3600))
        self.assertEqual(self.overtime(counts), 2 * 3600)
        self.assertEqual(counts["conflict"], 1)
        self.assertEqual(counts["upcoming"], 0)

    def test_a_day_still_to_come_counts_nothing_worked(self):
        day = next_wednesday_a_week_on()
        self.record_on(day)
        row = self.row(day)
        self.assertEqual(row["worked_seconds"], 0)
        self.assertEqual(row["regular_seconds"], 0)
        self.assertEqual(self.overtime(row), 0)
        self.assertEqual(row["conflict_days"], 0)
        self.assertEqual(row["present"], 0)
        cell, counts = self.calendar(day)
        self.assertEqual(counts["worked_label"], summary._secs_to_label(0))
        self.assertEqual(counts["regular_label"], summary._secs_to_label(0))
        self.assertEqual(self.overtime(counts), 0)
        self.assertEqual(counts["conflict"], 0)
        # Upcoming, with no clash marked on it.
        self.assertEqual(cell["status"], "future")
        self.assertIsNone(cell["conflict_with"])
        self.assertFalse(cell["is_conflict"])

    def test_a_working_day_still_to_come_is_upcoming(self):
        day = next_wednesday_a_week_on()
        attendance = make_attendance(employee=self.employee, attendance_date=PAST)
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_out_date=day,
        )
        cell, counts = self.calendar(day)
        grid = summary.daily_cell(cell)
        row = self.row(day)
        self.assertEqual(cell["status"], "future")
        self.assertEqual(cell["detail"], "")
        self.assertIsNone(cell["ot_kind"])
        self.assertEqual(counts["upcoming"], 1)
        self.assertEqual(counts["absent"], 0)
        self.assertEqual((grid["status"], grid["code"]), ("future", ""))
        self.assertEqual(row["present"], 0)
        self.assertEqual(row["upcoming_days"], 1)
        self.assertEqual(row["worked_seconds"], 0)
