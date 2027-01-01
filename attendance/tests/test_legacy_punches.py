"""Activity recorded before punches were kept is brought into Punch Logs, so a check out after the update works."""

from datetime import timedelta

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.methods.legacy_punches import adopt_legacy_activities
from attendance.methods.punch_fix_summary import day_punches
from attendance.models import Attendance, AttendanceActivity, PunchLog
from attendance.templatetags.attendancefilters import is_clocked_in
from geofencing.tests.test_legacy_contract import LegacyBase


def legacy_activity(employee, came, went=None):
    """An activity and its attendance as the version before Punch Logs wrote them: no punch behind it."""
    came = timezone.localtime(came)
    attendance = Attendance.objects.create(
        employee_id=employee,
        attendance_date=came.date(),
        attendance_clock_in=came.time(),
        attendance_clock_in_date=came.date(),
        minimum_hour="08:00",
    )
    activity = AttendanceActivity.objects.create(
        employee_id=employee,
        attendance_date=came.date(),
        clock_in_date=came.date(),
        clock_in=came.time(),
        in_datetime=came,
    )
    if went is not None:
        went = timezone.localtime(went)
        AttendanceActivity.objects.filter(pk=activity.pk).update(
            clock_out_date=went.date(), clock_out=went.time(), out_datetime=went
        )
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_clock_out=went.time(), attendance_clock_out_date=went.date()
        )
    return attendance, AttendanceActivity.objects.get(pk=activity.pk)


@override_settings(PAIR_PUNCHES=False)
class LegacyPunchTests(LegacyBase):
    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.came = timezone.now().replace(microsecond=0) - timedelta(minutes=30)

    def web(self, name):
        return self.client.post(reverse(name), HTTP_HX_REQUEST="true")

    def api(self, name):
        client = APIClient()
        client.force_authenticate(self.user)
        return client.post(reverse(name))

    def punches(self):
        return list(
            PunchLog.objects.filter(employee_id=self.employee).order_by(
                "punch_time", "id"
            )
        )

    def test_an_open_check_in_from_before_counts_as_open(self):
        legacy_activity(self.employee, self.came)
        self.assertTrue(is_clocked_in(self.user))
        self.assertEqual(
            [(p.punch_code, p.pair_status) for p in self.punches()],
            [(PunchLog.IN, "open")],
        )

    def test_a_web_check_out_closes_it_and_keeps_the_original_check_in(self):
        attendance, activity = legacy_activity(self.employee, self.came)
        self.web("clock-out")
        self.assertFalse(is_clocked_in(self.user))
        self.assertEqual(
            [(p.punch_code, p.pair_status) for p in self.punches()],
            [(0, "paired"), (1, "paired")],
        )
        self.assertFalse(
            AttendanceActivity.objects.filter(clock_out__isnull=True).exists()
        )
        self.assertFalse(
            AttendanceActivity.objects.filter(pk=activity.pk).exists()
        )  # the old open one is replaced
        attendance.refresh_from_db()
        self.assertEqual(
            attendance.attendance_clock_in, timezone.localtime(self.came).time()
        )
        self.assertIsNotNone(attendance.attendance_clock_out)

    def test_a_mobile_check_out_closes_it_too(self):
        attendance, _ = legacy_activity(self.employee, self.came)
        self.assertEqual(self.api("api-check-out").status_code, 200)
        self.assertFalse(is_clocked_in(self.user))
        self.assertEqual([p.pair_status for p in self.punches()], ["paired", "paired"])
        attendance.refresh_from_db()
        self.assertEqual(
            attendance.attendance_clock_in, timezone.localtime(self.came).time()
        )
        self.assertIsNotNone(attendance.attendance_clock_out)

    def test_a_mobile_check_in_is_refused_while_the_old_one_is_open(self):
        legacy_activity(self.employee, self.came)
        self.assertEqual(self.api("api-check-in").status_code, 400)
        self.assertEqual(len(self.punches()), 1)

    def test_a_day_that_was_closed_shows_its_punches(self):
        attendance, _ = legacy_activity(
            self.employee,
            self.came - timedelta(days=3),
            self.came - timedelta(days=3) + timedelta(hours=8),
        )
        found = day_punches(self.employee, attendance.attendance_date)
        self.assertEqual(
            [(p.punch_code, p.pair_status) for p in found],
            [(0, "paired"), (1, "paired")],
        )

    def test_an_old_check_in_nobody_closed_does_not_block_a_new_one(self):
        legacy_activity(self.employee, self.came - timedelta(days=3))
        self.assertFalse(is_clocked_in(self.user))
        self.assertEqual(self.api("api-check-in").status_code, 200)
        self.assertTrue(is_clocked_in(self.user))

    def test_bringing_it_across_is_done_once(self):
        legacy_activity(self.employee, self.came)
        self.assertEqual(adopt_legacy_activities([self.employee]), 1)
        self.assertEqual(adopt_legacy_activities([self.employee]), 0)
        self.assertEqual(len(self.punches()), 1)

    def test_a_punch_removed_by_hand_is_not_brought_back(self):
        legacy_activity(self.employee, self.came)
        adopt_legacy_activities([self.employee])
        self.punches()[0].archive()
        self.assertEqual(adopt_legacy_activities([self.employee]), 0)
        self.assertEqual(self.punches(), [])

    def test_activity_that_already_has_its_punches_is_left_alone(self):
        self.web("clock-in")
        self.assertEqual(adopt_legacy_activities([self.employee]), 0)
        self.assertEqual(len(self.punches()), 1)

    def test_nothing_is_brought_across_while_punches_are_paired_the_old_way(self):
        legacy_activity(self.employee, self.came)
        with override_settings(PAIR_PUNCHES=True):
            self.assertEqual(adopt_legacy_activities([self.employee]), 0)
        self.assertEqual(self.punches(), [])

    def test_an_activity_with_its_location_keeps_it_on_the_punch(self):
        _, activity = legacy_activity(self.employee, self.came)
        AttendanceActivity.objects.filter(pk=activity.pk).update(
            check_in_latitude=12.5, check_in_longitude=77.5
        )
        adopt_legacy_activities([self.employee])
        self.assertEqual(
            (self.punches()[0].latitude, self.punches()[0].longitude), (12.5, 77.5)
        )
