"""An old attendance activity left without a check out must not block a new web check in (horilla-hr issue 1487)."""

from datetime import date, time, timedelta

from django.urls import reverse

from attendance.models import Attendance, AttendanceActivity
from attendance.templatetags.attendancefilters import is_clocked_in
from geofencing.tests.test_legacy_contract import LegacyBase
from base.models import EmployeeShiftDay


class StaleOpenActivityTests(LegacyBase):
    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        old = date.today() - timedelta(days=7)
        self.stale = AttendanceActivity.objects.create(
            employee_id=self.employee,
            attendance_date=old,
            shift_day=EmployeeShiftDay.objects.get_or_create(
                day=old.strftime("%A").lower()
            )[0],
            clock_in_date=old,
            clock_in=time(9, 0),
        )

    def post(self, name):
        return self.client.post(reverse(name), HTTP_HX_REQUEST="true")

    def test_the_button_offers_check_in_and_the_click_makes_one(self):
        self.assertFalse(is_clocked_in(self.user))
        self.post("clock-in")
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.employee).count(), 2
        )
        self.assertTrue(is_clocked_in(self.user))

    def test_a_check_out_closes_todays_activity_and_leaves_the_old_one(self):
        self.post("clock-in")
        self.post("clock-out")
        self.stale.refresh_from_db()
        self.assertIsNone(self.stale.clock_out)
        today = AttendanceActivity.objects.exclude(pk=self.stale.pk).get()
        self.assertIsNotNone(today.clock_out)

    def test_a_check_out_with_only_an_old_open_activity_does_not_close_it(self):
        self.post("clock-out")
        self.stale.refresh_from_db()
        self.assertIsNone(self.stale.clock_out)

    def test_a_second_click_while_open_is_still_recorded_once(self):
        self.post("clock-in")
        self.post("clock-in")
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.employee).count(), 2
        )

    def test_an_overnight_activity_from_yesterday_still_blocks_a_second_check_in_and_is_closed_by_the_check_out(
        self,
    ):
        yesterday = date.today() - timedelta(days=1)
        shift_day = EmployeeShiftDay.objects.get_or_create(
            day=yesterday.strftime("%A").lower()
        )[0]
        Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=yesterday,
            attendance_day=shift_day,
            attendance_clock_in=time(22, 0),
            attendance_clock_in_date=yesterday,
            minimum_hour="08:00",
        )
        night = AttendanceActivity.objects.create(
            employee_id=self.employee,
            attendance_date=yesterday,
            shift_day=shift_day,
            clock_in_date=yesterday,
            clock_in=time(22, 0),
        )
        self.post("clock-in")
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.employee).count(), 2
        )  # no new one
        self.post("clock-out")
        night.refresh_from_db()
        self.assertIsNotNone(night.clock_out)
