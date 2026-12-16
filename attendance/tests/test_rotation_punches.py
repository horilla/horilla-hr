"""A punch from the browser, the mobile API or a biometric device lands on the rotating shift, not the default."""

from datetime import date, datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.methods.utils import Request
from attendance.models import Attendance, AttendanceActivity
from attendance.views.clock_in_out import clock_in, clock_out
from base.models import Roster, RotatingShift, RotatingShiftAssign
from base.tests.test_shift_resolver import make_shift
from geofencing.tests.test_legacy_contract import LegacyBase

EVERY_DAY = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
TODAY = date.today()


class RotationPunchTests(LegacyBase):
    def setUp(self):
        super().setUp()
        self.default = make_shift(
            "General", EVERY_DAY, time(9, 0), time(18, 0), "08:00"
        )
        self.rotating = make_shift(
            "Rotating Early", EVERY_DAY, time(0, 5), time(23, 55), "07:00"
        )
        self.other = make_shift(
            "Rotating Other", EVERY_DAY, time(1, 0), time(23, 0), "06:00"
        )
        work_info = self.employee.employee_work_info
        work_info.shift_id = self.default
        work_info.save()
        self.cycle = RotatingShift.objects.create(
            name="Punch Cycle", shift1=self.rotating, shift2=self.other
        )
        RotatingShiftAssign.objects.create(
            employee_id=self.employee,
            rotating_shift_id=self.cycle,
            start_date=TODAY,
            valid_from=TODAY,
            next_change_date=TODAY,
            based_on="after",
            rotate_after_day=7,
            from_start=True,
        )

    def attendance(self):
        return Attendance.objects.get(employee_id=self.employee)

    def clear(self):
        AttendanceActivity.objects.all().delete()
        Attendance.objects.all().delete()

    def assert_on_the_rotation(self):
        attendance = self.attendance()
        self.assertEqual(attendance.shift_id, self.rotating)
        self.assertEqual(attendance.minimum_hour, "07:00")
        self.assertEqual(attendance.attendance_date, TODAY)

    def test_the_browser_clock_in_uses_the_rotating_shift(self):
        _messages, recorded = self.punch()
        self.assertTrue(recorded)
        self.assert_on_the_rotation()

    def test_the_mobile_api_clock_in_uses_the_rotating_shift(self):
        api = APIClient()
        api.force_authenticate(self.user)
        response = api.post("/api/v1/attendance/clock-in/", {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assert_on_the_rotation()

    def test_a_biometric_punch_uses_the_rotating_shift(self):
        # the device sync hands clock_in a Request carrying the punch's own date and time
        punched = datetime.combine(TODAY, time(10, 30))
        clock_in(
            Request(
                user=self.user,
                date=TODAY,
                time=punched.time(),
                datetime=timezone.make_aware(punched),
            )
        )
        self.assert_on_the_rotation()
        self.assertEqual(self.attendance().attendance_clock_in, time(10, 30))

    def test_the_default_shift_is_used_again_once_the_rotation_has_ended(self):
        RotatingShiftAssign.objects.update(valid_to=TODAY - timedelta(days=1))
        self.punch()
        self.assertEqual(self.attendance().shift_id, self.default)
        self.assertEqual(self.attendance().minimum_hour, "08:00")

    def test_an_open_punch_is_closed_against_the_rotating_shift(self):
        self.punch()
        self.client.post(reverse("clock-out"), HTTP_HX_REQUEST="true")
        attendance = self.attendance()
        self.assertEqual(attendance.shift_id, self.rotating)
        self.assertIsNotNone(attendance.attendance_clock_out)

    def test_a_biometric_clock_out_closes_the_rotating_shift_day(self):
        punched = datetime.combine(TODAY, time(10, 30))
        clock_in(
            Request(
                user=self.user,
                date=TODAY,
                time=punched.time(),
                datetime=timezone.make_aware(punched),
            )
        )
        left = datetime.combine(TODAY, time(17, 0))
        clock_out(
            Request(
                user=self.user,
                date=TODAY,
                time=left.time(),
                datetime=timezone.make_aware(left),
            )
        )
        attendance = self.attendance()
        self.assertEqual(attendance.shift_id, self.rotating)
        self.assertEqual(attendance.attendance_clock_out, time(17, 0))

    def test_a_published_manual_roster_day_wins_over_the_rotation(self):
        Roster.objects.create(
            employee=self.employee,
            date=TODAY,
            shift=self.other,
            source="manual",
            is_published=True,
        )
        self.punch()
        self.assertEqual(self.attendance().shift_id, self.other)
        self.assertEqual(self.attendance().minimum_hour, "06:00")

    def test_a_draft_roster_day_is_ignored_by_the_punch(self):
        Roster.objects.create(
            employee=self.employee,
            date=TODAY,
            shift=self.other,
            source="manual",
            is_published=False,
        )
        self.punch()
        self.assert_on_the_rotation()

    def test_the_request_form_suggests_the_shift_the_roster_gives_for_the_date(self):
        self.client.force_login(self.user)
        url = reverse("get-employee-shift")
        dated = self.client.get(
            url, {"employee_id": self.employee.pk, "date": TODAY.isoformat()}
        )
        self.assertEqual(dated.json()["shift_id"], self.rotating.pk)
        undated = self.client.get(url, {"employee_id": self.employee.pk})
        self.assertEqual(undated.json()["shift_id"], self.default.pk)
