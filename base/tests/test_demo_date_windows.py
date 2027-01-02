"""Demo date-window helpers and date-policy clamp."""

from datetime import date, timedelta

from django.test import SimpleTestCase, TestCase

from base.demo_data.dates import FIXTURE_AS_OF, shift_fixture_dates_text
from base.models import EmployeeShift
from horilla.testkit import make_company, make_employee


class DemoDateWindowTests(SimpleTestCase):
    def test_fixture_shift_maps_snapshot_day_to_load_day(self):
        today = date(2026, 8, 20)
        text = (
            '{"attendance_date": "2025-07-31", "clock": "2025-07-30T18:00:00Z",'
            ' "dob": "1968-04-12"}'
        )
        shifted = shift_fixture_dates_text(text, today)
        self.assertIsNotNone(shifted)
        self.assertIn('"2026-08-20"', shifted)
        self.assertIn("2026-08-19T18:00:00Z", shifted)
        self.assertIn("1968-04-12", shifted)
        self.assertIsNone(shift_fixture_dates_text(text, FIXTURE_AS_OF))


class DemoDatePolicyDBTests(TestCase):
    """Clamp / request-window behaviour with injected `today`."""

    @classmethod
    def setUpTestData(cls):
        cls.today = date.today()
        cls.company = make_company("Demo Clamp Co")
        cls.employee = make_employee(company=cls.company, email="clamp@test.horilla")
        cls.shift = EmployeeShift.objects.create(employee_shift="Clamp Day")

    def test_a_class_activity_dates_not_after_today(self):
        from datetime import time

        from attendance.models import AttendanceActivity
        from base.demo_data.modules.date_clamp import clamp_demo_dates

        future = self.today + timedelta(days=12)
        act = AttendanceActivity._base_manager.create(
            employee_id=self.employee,
            attendance_date=self.today,
            clock_in_date=self.today,
            clock_in=time(9, 0),
        )
        AttendanceActivity._base_manager.filter(pk=act.pk).update(
            attendance_date=future, clock_in_date=future
        )
        clamp_demo_dates(self.today)
        act.refresh_from_db()
        self.assertLessEqual(act.attendance_date, self.today)
        self.assertLessEqual(act.clock_in_date, self.today)

    def test_pending_shift_request_till_is_in_the_future(self):
        from base.demo_data.modules.request_windows import backfill_request_windows
        from base.models import ShiftRequest

        req = ShiftRequest._base_manager.create(
            employee_id=self.employee,
            shift_id=self.shift,
            requested_date=self.today - timedelta(days=40),
            requested_till=self.today - timedelta(days=10),
            approved=False,
            canceled=False,
        )
        backfill_request_windows(self.today)
        req.refresh_from_db()
        self.assertGreater(req.requested_till, self.today)

    def test_holidays_reanchor_to_current_year(self):
        from base.demo_data.modules.date_clamp import clamp_demo_dates
        from base.models import Holidays

        holiday = Holidays._base_manager.create(
            name="Clamp Christmas",
            start_date=date(2025, 12, 25),
            end_date=date(2025, 12, 26),
        )
        clamp_demo_dates(self.today)
        holiday.refresh_from_db()
        self.assertEqual(holiday.start_date.year, self.today.year)
        self.assertEqual(holiday.start_date.month, 12)
        self.assertEqual(holiday.start_date.day, 25)
        self.assertEqual((holiday.end_date - holiday.start_date).days, 1)
        self.assertTrue(
            Holidays._base_manager.filter(start_date__year=self.today.year).exists()
        )
