"""A check in left open on an earlier day must not block a new punch or be closed by it, with punches paired live."""

from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.methods.punch_pairing import pair_employee
from attendance.models import Attendance, AttendanceActivity, PunchLog
from attendance.templatetags.attendancefilters import is_clocked_in
from geofencing.tests.test_legacy_contract import LegacyBase


@override_settings(PAIR_PUNCHES=False)
class StaleOpenPunchTests(LegacyBase):
    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.old = timezone.now() - timedelta(days=7)
        PunchLog.record(self.employee, self.old, PunchLog.IN, source="web")
        pair_employee(
            self.employee, attendance=True
        )  # a week later the check in is still open: a conflict

    def web(self, name):
        return self.client.post(reverse(name), HTTP_HX_REQUEST="true")

    def api(self, name):
        client = APIClient()
        client.force_authenticate(self.user)
        return client.post(reverse(name))

    def today(self):
        return PunchLog.objects.filter(
            punch_time__gte=timezone.now() - timedelta(hours=1)
        ).order_by("punch_time", "id")

    def test_the_old_check_in_no_longer_counts_as_open(self):
        self.assertFalse(is_clocked_in(self.user))

    def test_a_web_check_in_is_recorded_and_paired_with_the_next_check_out(self):
        self.web("clock-in")
        self.assertTrue(is_clocked_in(self.user))
        self.assertEqual([p.pair_status for p in self.today()], ["open"])
        self.assertEqual(
            PunchLog.objects.get(punch_time=self.old).pair_status, "conflict"
        )
        PunchLog.objects.filter(pk__in=[p.pk for p in self.today()]).update(
            punch_time=timezone.now() - timedelta(minutes=5)
        )
        self.web("clock-out")
        self.assertEqual([p.pair_status for p in self.today()], ["paired", "paired"])
        self.assertEqual(
            PunchLog.objects.get(punch_time=self.old).pair_status, "conflict"
        )
        self.assertFalse(is_clocked_in(self.user))
        self.assertIsNotNone(
            Attendance.objects.order_by("attendance_date").last().attendance_clock_out
        )

    def test_a_check_out_with_only_the_old_check_in_does_not_close_it(self):
        self.web("clock-out")
        self.assertEqual([p.pair_status for p in self.today()], ["unpaired"])
        self.assertEqual(
            PunchLog.objects.get(punch_time=self.old).pair_status, "conflict"
        )
        self.assertFalse(
            AttendanceActivity.objects.filter(
                clock_out__isnull=False, attendance_date=self.old.date()
            ).exists()
        )

    def test_a_double_click_is_recorded_once(self):
        self.web("clock-in")
        self.web("clock-in")
        self.assertEqual(self.today().count(), 1)

    def test_the_mobile_endpoints_check_in_and_out_the_same_way(self):
        self.assertEqual(self.api("api-check-in").status_code, 200)
        self.assertTrue(is_clocked_in(self.user))
        self.assertEqual([p.pair_status for p in self.today()], ["open"])
        self.assertEqual(self.today().first().source, "api")
        PunchLog.objects.filter(pk__in=[p.pk for p in self.today()]).update(
            punch_time=timezone.now() - timedelta(minutes=5)
        )
        self.assertEqual(self.api("api-check-out").status_code, 200)
        self.assertEqual([p.pair_status for p in self.today()], ["paired", "paired"])
        self.assertFalse(is_clocked_in(self.user))
        self.assertEqual(
            PunchLog.objects.get(punch_time=self.old).pair_status, "conflict"
        )
        self.assertIsNotNone(
            Attendance.objects.order_by("attendance_date").last().attendance_clock_out
        )

    def test_a_mobile_check_in_while_one_is_open_is_refused(self):
        self.api("api-check-in")
        self.assertEqual(self.api("api-check-in").status_code, 400)
        self.assertEqual(self.today().count(), 1)
