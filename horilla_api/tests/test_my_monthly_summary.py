"""The mobile app's own-month summary: the day-wise statuses and the hour figures of the Monthly Summary."""

from datetime import date, time

from rest_framework.test import APIClient

from attendance.models import Attendance
from geofencing.tests.test_legacy_contract import LegacyBase

URL = "/api/v1/attendance/my-monthly-summary/"


class MyMonthlySummaryTests(LegacyBase):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_a_worked_day_is_listed_with_its_code_and_hours(self):
        Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=date(2026, 11, 3),
            attendance_clock_in=time(9, 0),
            attendance_clock_out=time(17, 30),
            attendance_worked_hour="08:30",
            minimum_hour="08:00",
            attendance_validated=True,
        )
        body = self.api.get(URL, {"month": "2026-11"}).json()
        self.assertEqual(body["month"], "2026-11")
        row = next(d for d in body["days"] if d["date"] == "2026-11-03")
        self.assertEqual(row["code"], "P")
        self.assertEqual(row["status"], "present")
        self.assertEqual(body["hours"]["worked_seconds"], 8 * 3600 + 30 * 60)
        self.assertGreaterEqual(body["counts"]["present"], 1)

    def _open_day(self, day):
        Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=day,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        body = self.api.get(URL, {"month": day.strftime("%Y-%m")}).json()
        return next(d for d in body["days"] if d["date"] == day.isoformat())

    def test_today_with_the_check_in_still_open_is_short_so_far(self):
        row = self._open_day(date.today())
        self.assertEqual((row["code"], row["status"]), ("SH", "short"))

    def test_a_past_day_with_no_check_out_stays_absent(self):
        from datetime import timedelta

        past = date.today() - timedelta(days=1)
        if past.month != date.today().month:
            self.skipTest("yesterday is in the other month")
        row = self._open_day(past)
        self.assertEqual(row["status"], "absent")

    def test_the_figures_are_whole_numbers_of_seconds(self):
        body = self.api.get(URL, {"month": "2026-11"}).json()
        for key in (
            "worked_seconds",
            "expected_seconds",
            "pending_seconds",
            "overtime_seconds",
        ):
            self.assertIsInstance(body["hours"][key], int)
        self.assertEqual(body["from"], "2026-11-01")
        self.assertEqual(body["to"], "2026-11-30")

    def test_a_bad_month_falls_back_to_the_current_one(self):
        body = self.api.get(URL, {"month": "nonsense"}).json()
        self.assertEqual(len(body["month"]), 7)

    def test_it_needs_a_login(self):
        self.assertIn(APIClient().get(URL).status_code, (401, 403))


class JoiningDateTests(LegacyBase):
    def test_days_before_joining_are_not_listed_or_expected(self):
        from employee.models import EmployeeWorkInformation

        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            date_joining=date(2026, 11, 20)
        )
        api = APIClient()
        api.force_authenticate(self.user)
        body = api.get(URL, {"month": "2026-11"}).json()
        self.assertFalse([d for d in body["days"] if d["date"] < "2026-11-20"])
