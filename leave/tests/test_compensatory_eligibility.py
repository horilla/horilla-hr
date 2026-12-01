"""Tests for get_leave_day_attendance: which attendances can be converted to compensatory leave."""

from datetime import date, time

from django.test import TestCase

from attendance.models import Attendance
from base.models import Holidays
from base.tests.test_shift_resolver import make_row, make_shift
from horilla.testkit import make_company, make_employee
from leave.methods import get_leave_day_attendance
from leave.models import CompensatoryLeaveRequest, LeaveType

MON, TUE, WED, THU, FRI, SAT = (date(2026, 11, d) for d in (2, 3, 4, 5, 6, 7))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


class CompensatoryEligibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Compensatory Co")
        cls.shift = make_shift("Day", WEEKDAYS)
        cls.employee = make_employee(
            company=cls.company, email="comp1@test.horilla", shift=cls.shift
        )
        cls.other = make_employee(
            company=cls.company, email="comp2@test.horilla", shift=cls.shift
        )
        cls.leave_type = LeaveType.objects.create(
            name="Comp Type", payment="paid", is_compensatory_leave=True
        )

    def attend(self, day, employee=None, validated=True):
        return Attendance.objects.create(
            employee_id=employee or self.employee,
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_in=time(9, 0),
            attendance_worked_hour="08:00",
            minimum_hour="08:00",
            attendance_validated=validated,
        )

    def eligible(self, comp_id=None):
        return set(
            get_leave_day_attendance(self.employee, comp_id).values_list(
                "attendance_date", flat=True
            )
        )

    def request_for(self, attendance, status="requested"):
        comp = CompensatoryLeaveRequest.objects.create(
            leave_type_id=self.leave_type,
            employee_id=self.employee,
            description="Worked on a day off",
            status=status,
        )
        comp.attendance_id.add(attendance)
        return comp

    def test_a_working_day_is_not_eligible(self):
        self.attend(MON)
        self.assertEqual(self.eligible(), set())

    def test_a_weekday_the_default_shift_has_no_schedule_is_eligible(self):
        self.attend(SAT)
        self.assertEqual(self.eligible(), {SAT})

    def test_a_published_roster_off_day_is_eligible(self):
        make_row(self.employee, TUE, is_off=True)
        self.attend(TUE)
        self.assertEqual(self.eligible(), {TUE})

    def test_a_draft_roster_off_day_is_not(self):
        make_row(self.employee, TUE, is_off=True, published=False)
        self.attend(TUE)
        self.assertEqual(self.eligible(), set())

    def test_a_holiday_is_eligible(self):
        Holidays.objects.create(name="Comp Holiday", start_date=WED, end_date=WED)
        self.attend(WED)
        self.assertEqual(self.eligible(), {WED})

    def test_a_manual_working_row_on_a_holiday_is_not_eligible(self):
        Holidays.objects.create(name="Comp Holiday", start_date=THU, end_date=THU)
        make_row(self.employee, THU, self.shift)
        self.attend(THU)
        self.assertEqual(self.eligible(), set())

    def test_the_roster_is_read_when_asked_not_when_the_attendance_was_saved(self):
        self.attend(MON)
        self.assertEqual(self.eligible(), set())
        make_row(self.employee, MON, is_off=True)
        self.assertEqual(self.eligible(), {MON})

    def test_an_unvalidated_attendance_is_not_eligible(self):
        self.attend(SAT, validated=False)
        self.assertEqual(self.eligible(), set())

    def test_another_employees_attendance_is_not_listed(self):
        self.attend(SAT, employee=self.other)
        self.assertEqual(self.eligible(), set())

    def test_an_attendance_in_a_live_request_is_left_out(self):
        self.request_for(self.attend(SAT))
        self.assertEqual(self.eligible(), set())

    def test_a_rejected_request_frees_the_attendance(self):
        self.request_for(self.attend(SAT), status="rejected")
        self.assertEqual(self.eligible(), {SAT})

    def test_the_request_being_edited_keeps_its_own_attendance(self):
        comp = self.request_for(self.attend(SAT))
        self.assertEqual(self.eligible(comp_id=comp.pk), {SAT})

    def test_an_employee_without_attendance_gets_an_empty_queryset(self):
        self.assertFalse(get_leave_day_attendance(self.employee).exists())
