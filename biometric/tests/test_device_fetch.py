"""Fetching a ZKTeco device keeps every punch once, pairs them into activity and attendance, and is safe to repeat."""

from datetime import datetime, time
from unittest import mock

from django.test import TestCase, override_settings
from zk.attendance import Attendance as DevicePunch

from attendance.models import Attendance, AttendanceActivity, PunchLog
from attendance.tests.test_shift_window import EVERY_DAY, MON, at, freeze
from base.tests.test_shift_resolver import make_shift
from biometric.models import BiometricDevices, BiometricEmployees
from biometric.views import zk_biometric_attendance_logs
from horilla.testkit import make_company, make_employee


class FakeDevice:
    """Answers like a pyzk client with a fixed punch list."""

    punches = []

    def __init__(self, *args, **kwargs):
        pass

    def connect(self):
        return self

    def enable_device(self):
        return True

    def disconnect(self):
        return True

    def get_attendance(self):
        return list(self.punches)


def tap(user_id, day, hour, minute=0, second=0):
    return DevicePunch(
        user_id, datetime.combine(day, time(hour, minute, second)), 1, 0, 0
    )


class FetchBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Fetch Co")
        shift = make_shift("Day", EVERY_DAY)
        cls.one = make_employee(
            company=cls.company, email="f1@test.horilla", shift=shift
        )
        cls.two = make_employee(
            company=cls.company, email="f2@test.horilla", shift=shift
        )
        cls.entry = BiometricDevices.objects.create(
            name="In",
            machine_type="zk",
            machine_ip="10.1.1.1",
            port=4370,
            zk_password=0,
            device_direction="in",
            location="Front Door",
            company_id=cls.company,
        )
        cls.exit = BiometricDevices.objects.create(
            name="Out",
            machine_type="zk",
            machine_ip="10.1.1.2",
            port=4370,
            zk_password=0,
            device_direction="out",
            company_id=cls.company,
        )
        for device in (cls.entry, cls.exit):
            BiometricEmployees.objects.create(
                user_id="11", employee_id=cls.one, device_id=device
            )
            BiometricEmployees.objects.create(
                user_id="22", employee_id=cls.two, device_id=device
            )

    def setUp(self):
        freeze(self, at(MON, 22))
        patcher = mock.patch("biometric.connections.ZK", FakeDevice)
        patcher.start()
        self.addCleanup(patcher.stop)
        # the punches of these tests have a fixed date, which gets older every day
        days = override_settings(BIOMETRIC_PUNCH_MAX_DAYS=36500)
        days.enable()
        self.addCleanup(days.disable)

    def fetch(self, entry_taps=(), exit_taps=()):
        """One fetch of both devices; a device answers with its own list of taps."""
        taps = {"10.1.1.1": list(entry_taps), "10.1.1.2": list(exit_taps)}

        class Device(FakeDevice):
            def __init__(self, ip, *args, **kwargs):
                self.punches = taps[ip]

        with mock.patch("biometric.connections.ZK", Device):
            return zk_biometric_attendance_logs(
                list(BiometricDevices.objects.order_by("name"))
            )


class DeviceFetchTests(FetchBase):
    def test_punches_are_kept_paired_and_become_an_attendance(self):
        read, error = self.fetch([tap("11", MON, 9, 0)], [tap("11", MON, 17, 30)])
        self.assertEqual((read, error), (2, None))
        self.assertEqual(
            list(
                PunchLog.objects.order_by("punch_time").values_list(
                    "punch_code", "pair_status", "source"
                )
            ),
            [
                (PunchLog.IN, "paired", "biometric"),
                (PunchLog.OUT, "paired", "biometric"),
            ],
        )
        attendance = Attendance.objects.get()
        self.assertEqual(
            (
                attendance.employee_id,
                attendance.attendance_clock_in,
                attendance.attendance_clock_out,
                attendance.attendance_worked_hour,
            ),
            (self.one, time(9, 0), time(17, 30), "08:30"),
        )
        self.assertEqual(AttendanceActivity.objects.count(), 1)

    def test_the_device_decides_the_direction_and_a_place_is_kept(self):
        self.fetch([tap("11", MON, 9)], [])
        punch = PunchLog.objects.get()
        self.assertEqual(
            (punch.punch_code, punch.device, punch.location),
            (PunchLog.IN, self.entry, "Front Door"),
        )

    def test_fetching_again_changes_nothing(self):
        taps = ([tap("11", MON, 9)], [tap("11", MON, 17)])
        self.fetch(*taps)
        before = sorted(
            PunchLog.objects.values_list("pk", "pair_status", "activity_id")
        )
        self.fetch(*taps)
        self.assertEqual(
            sorted(PunchLog.objects.values_list("pk", "pair_status", "activity_id")),
            before,
        )
        self.assertEqual(Attendance.objects.count(), 1)

    def test_a_double_tap_is_one_punch_not_a_conflict(self):
        self.fetch(
            [tap("11", MON, 9, 0, 0), tap("11", MON, 9, 0, 3)],
            [tap("11", MON, 17, 0, 0), tap("11", MON, 17, 0, 1)],
        )
        self.assertEqual(PunchLog.objects.count(), 2)
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {"paired"}
        )

    def test_a_person_the_device_knows_but_horilla_does_not_is_left_out(self):
        read, _error = self.fetch([tap("99", MON, 9), tap("11", MON, 9)], [])
        self.assertEqual(read, 2)
        self.assertEqual(PunchLog.objects.count(), 1)

    def test_a_new_punch_pairs_with_the_ones_fetched_before(self):
        self.fetch([tap("11", MON, 9)], [])
        self.assertEqual(
            PunchLog.objects.get().pair_status, "open"
        )  # 22:00: the shift window is still running
        self.fetch([], [tap("11", MON, 17, 45)])
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {"paired"}
        )
        self.assertEqual(Attendance.objects.get().attendance_clock_out, time(17, 45))

    def test_a_missed_check_out_marks_the_day_for_review(self):
        self.fetch([tap("22", MON, 9)], [])
        attendance = Attendance.objects.get(employee_id=self.two)
        self.assertIsNone(attendance.attendance_clock_out)
        self.assertFalse(attendance.attendance_validated)


class LastFetchTests(FetchBase):
    """The card says when the device was last read."""

    def test_a_device_never_read_says_never_and_a_fetch_stamps_it(self):
        self.assertEqual(str(self.entry.last_fetch_label), "Never")
        self.fetch([tap("11", MON, 9)], [])
        self.entry.refresh_from_db()
        self.exit.refresh_from_db()
        self.assertIsNotNone(self.entry.last_fetched_at)
        self.assertIsNotNone(
            self.exit.last_fetched_at
        )  # read too, though it had nothing new
        self.assertRegex(
            self.entry.last_fetch_label, r"^\d{2} \w{3} \d{4}, \d{2}:\d{2} [AP]M$"
        )

    def test_the_card_shows_the_last_fetch(self):
        self.assertIn("Last Fetch", str(self.entry.get_card_details()))
        self.assertIn("Never", str(self.entry.get_card_details()))

    def test_a_device_that_cannot_be_read_is_not_stamped(self):
        class Down(FakeDevice):
            def connect(self):
                raise OSError("unreachable")

        with mock.patch("biometric.connections.ZK", Down):
            _read, error = zk_biometric_attendance_logs([self.entry])
        self.assertIn("unreachable", error)
        self.entry.refresh_from_db()
        self.assertIsNone(self.entry.last_fetched_at)


class StaleAttendanceFetchTests(FetchBase):
    """A fetch removes an attendance left on a day its punches no longer belong to, even with no new punch."""

    def make_stale(self):
        """Punches paired into Monday, plus an attendance of Tuesday built from the same punches by an older run."""
        self.fetch([tap("11", MON, 9, 0, 0)], [tap("11", MON, 17, 30, 0)])
        from datetime import timedelta

        return Attendance.objects.create(
            employee_id=self.one,
            attendance_date=MON + timedelta(days=1),
            attendance_clock_in_date=MON,
            attendance_clock_in=time(9, 0),
            attendance_clock_out_date=MON,
            attendance_clock_out=time(17, 30),
        )

    def test_a_fetch_with_nothing_new_still_removes_it(self):
        stale = self.make_stale()
        self.fetch([tap("11", MON, 9, 0, 0)], [tap("11", MON, 17, 30, 0)])
        self.assertFalse(Attendance.objects.filter(pk=stale.pk).exists())
        self.assertEqual(Attendance.objects.get().attendance_date, MON)

    def test_compute_activity_removes_it_and_says_so(self):
        from attendance.methods.punch_pairing import compute_activity

        stale = self.make_stale()
        self.assertEqual(compute_activity([self.one.pk])["stale"], 1)
        self.assertFalse(Attendance.objects.filter(pk=stale.pk).exists())

    def test_an_attendance_made_by_hand_survives_a_compute(self):
        from attendance.methods.punch_pairing import compute_activity

        self.make_stale()
        by_hand = Attendance.objects.create(
            employee_id=self.two,
            attendance_date=MON,
            attendance_clock_in_date=MON,
            attendance_clock_in=time(10, 0),
        )
        compute_activity([self.one.pk, self.two.pk])
        self.assertTrue(Attendance.objects.filter(pk=by_hand.pk).exists())


class ReviewBeforeKeepingTests(FetchBase):
    """The fetch pages show a summary first; the punches are kept only when it is confirmed."""

    def setUp(self):
        super().setUp()
        from base.models import BiometricAttendance
        from horilla.testkit import make_user

        BiometricAttendance.objects.update_or_create(
            company_id=self.company, defaults={"is_installed": True}
        )
        user = make_user("fetch-reviewer", is_superuser=True)
        make_employee(
            company=self.company, email="fetch-reviewer@test.horilla", user=user
        )
        self.client.force_login(type(user).objects.get(pk=user.pk))
        session = self.client.session
        session["selected_company"] = str(self.company.pk)
        session.save()
        self.url = f"/biometric/biometric-device-fetch-logs/{self.entry.pk}/"

    def start(self, taps):
        class Device(FakeDevice):
            punches = taps

        with mock.patch("biometric.connections.ZK", Device):
            return self.client.post(self.url, HTTP_HX_REQUEST="true")

    def test_the_first_answer_is_a_summary_and_nothing_is_kept(self):
        page = self.start([tap("11", MON, 9, 0)])
        self.assertContains(page, "Review Before Keeping The Logs")
        self.assertContains(page, "Confirm And Keep")
        self.assertEqual(PunchLog.objects.count(), 0)
        self.assertEqual(Attendance.objects.count(), 0)
        self.entry.refresh_from_db()
        self.assertIsNone(self.entry.last_fetch_date)

    def test_confirming_keeps_the_punches_and_stamps_the_device(self):
        self.start([tap("11", MON, 9, 0)])
        token = self.client.session["biometric_fetch_preview"]["token"]
        page = self.client.post(
            "/biometric/biometric-device-fetch-confirm/",
            {"token": token},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "Logs Fetched Successfully")
        self.assertEqual(PunchLog.objects.count(), 1)
        self.assertEqual(Attendance.objects.count(), 1)
        self.entry.refresh_from_db()
        self.assertIsNotNone(self.entry.last_fetched_at)

    def test_a_wrong_token_keeps_nothing(self):
        self.start([tap("11", MON, 9, 0)])
        page = self.client.post(
            "/biometric/biometric-device-fetch-confirm/",
            {"token": "nope"},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "Summary Expired")
        self.assertEqual(PunchLog.objects.count(), 0)

    def test_a_confirmation_can_be_used_once(self):
        self.start([tap("11", MON, 9, 0)])
        token = self.client.session["biometric_fetch_preview"]["token"]
        self.client.post(
            "/biometric/biometric-device-fetch-confirm/",
            {"token": token},
            HTTP_HX_REQUEST="true",
        )
        again = self.client.post(
            "/biometric/biometric-device-fetch-confirm/",
            {"token": token},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(again, "Summary Expired")

    def test_a_fetch_with_nothing_to_change_is_kept_at_once(self):
        self.start([tap("11", MON, 9, 0)])
        token = self.client.session["biometric_fetch_preview"]["token"]
        self.client.post(
            "/biometric/biometric-device-fetch-confirm/",
            {"token": token},
            HTTP_HX_REQUEST="true",
        )
        page = self.start([tap("11", MON, 9, 0)])
        self.assertContains(page, "Logs Fetched Successfully")
        self.assertNotContains(page, "Review Before Keeping The Logs")

    def test_an_unreachable_device_says_so_instead_of_asking_for_a_review(self):
        class Down(FakeDevice):
            def connect(self):
                raise OSError("timed out")

        with mock.patch("biometric.connections.ZK", Down):
            page = self.client.post(self.url, HTTP_HX_REQUEST="true")
        self.assertContains(page, "Connection Unsuccessful")
        self.assertNotContains(page, "Review Before Keeping The Logs")
