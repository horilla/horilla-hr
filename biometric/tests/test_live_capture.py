"""Live capture keeps a punch the way a fetch does: once, with a forward-only last-fetched marker."""

from datetime import time
from unittest import mock

from attendance.models import PunchLog
from attendance.tests.test_shift_window import MON
from biometric.models import BiometricDevices
from biometric.tests.test_device_fetch import FetchBase, tap
from biometric.views import ZKBioAttendance


class LiveCaptureTests(FetchBase):
    def keep(self, user, hour, minute=0, second=0):
        device = BiometricDevices.objects.get(pk=self.entry.pk)
        employee = ZKBioAttendance.employee_map(device).get(user)
        ZKBioAttendance.keep(device, employee, tap(user, MON, hour, minute, second))

    def test_a_punch_read_twice_is_kept_once(self):
        self.keep("11", 9)
        self.keep("11", 9)
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)

    def test_a_second_tap_within_a_minute_is_not_a_new_punch(self):
        self.keep("11", 9, 0, 0)
        self.keep("11", 9, 0, 30)
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)

    def test_a_fetch_after_live_capture_adds_nothing(self):
        self.keep("11", 9)
        self.fetch(entry_taps=[tap("11", MON, 9)])
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)

    def test_the_marker_only_moves_forward(self):
        self.keep("11", 10)
        self.keep("11", 8)
        device = BiometricDevices.objects.get(pk=self.entry.pk)
        self.assertEqual(
            (device.last_fetch_time.hour, device.last_fetch_time.minute), (10, 0)
        )

    def test_an_unknown_device_user_is_ignored(self):
        self.keep("99", 9)
        self.assertFalse(PunchLog.objects.exists())


class OtherDeviceFetchTests(FetchBase):
    """Anviz, COSEC, Dahua and eTimeOffice hand punches over one by one: they are kept like a ZKTeco fetch keeps them."""

    def device(self):
        return BiometricDevices.objects.create(
            name="Cloud",
            machine_type="anviz",
            device_direction="in",
            company_id=self.company,
            api_url="https://example.invalid",
            api_key="k",
            api_secret="s",
            anviz_request_id="r",
        )

    def fetch_anviz(self, device, *clock_times):
        from datetime import datetime, timezone

        from biometric.views import anviz_biometric_attendance_logs

        self.one.badge_id = "B1"
        self.one.save()
        rows = {
            "list": [
                {
                    "employee": {"workno": "B1"},
                    "checktype": 0,
                    "checktime": datetime.combine(MON, t, tzinfo=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S%z"
                    ),
                }
                for t in clock_times
            ]
        }
        with mock.patch("biometric.views.CrossChexCloudAPI") as api:
            api.return_value.get_attendance_records.return_value = rows
            return anviz_biometric_attendance_logs(device)

    def test_the_same_punch_fetched_twice_is_kept_once(self):
        device = self.device()
        self.fetch_anviz(device, time(9, 0))
        self.fetch_anviz(device, time(9, 0))
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)

    def test_a_second_tap_within_a_minute_is_not_a_new_punch(self):
        self.fetch_anviz(self.device(), time(9, 0, 0), time(9, 0, 30))
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)


class DeviceRecordIdTests(FetchBase):
    """A device that numbers its records gives each an id: a record is kept once per id, even if its time reads differently."""

    def write(self, when, record, device=None):
        from django.utils import timezone

        return PunchLog.record_batch(
            [
                (
                    self.one.pk,
                    timezone.make_aware(when),
                    PunchLog.IN,
                    device or self.entry,
                    None,
                    record,
                )
            ]
        )

    def test_a_record_id_seen_before_is_not_kept_again(self):
        from datetime import datetime

        self.assertEqual(len(self.write(datetime(2026, 12, 21, 9, 0), "1-77")), 1)
        self.assertEqual(
            len(self.write(datetime(2026, 12, 21, 11, 30), "1-77")), 0
        )  # same record, time read differently
        self.assertEqual(PunchLog.objects.filter(employee_id=self.one).count(), 1)

    def test_the_same_id_on_another_device_is_a_different_record(self):
        from datetime import datetime

        self.write(datetime(2026, 12, 21, 9, 0), "1-77")
        self.assertEqual(
            len(self.write(datetime(2026, 12, 21, 13, 0), "1-77", self.exit)), 1
        )

    def test_a_punch_with_no_id_is_kept_by_its_time_as_before(self):
        from datetime import datetime

        self.write(datetime(2026, 12, 21, 9, 0), "")
        self.assertEqual(len(self.write(datetime(2026, 12, 21, 9, 0), "")), 0)
