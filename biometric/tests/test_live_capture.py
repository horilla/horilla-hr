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
        with mock.patch("biometric.views.anviz_client") as client:
            client.return_value.get_token.return_value = ("t", None)
            client.return_value.get_attendance_records.return_value = rows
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


class LiveWorkerTests(FetchBase):
    """The worker is started once, by itself, and its health is read from the device row."""

    def live(self, **fields):
        BiometricDevices.objects.filter(pk=self.entry.pk).update(is_live=True, **fields)
        return BiometricDevices.objects.get(pk=self.entry.pk)

    def test_switching_live_on_starts_one_worker_even_when_asked_twice(self):
        from biometric import live_worker

        self.live()
        with mock.patch.object(live_worker, "_spawn") as spawn, mock.patch.object(
            live_worker, "host_alive", return_value=False
        ):
            self.assertTrue(live_worker.ensure_worker(self.entry.pk))
            self.assertFalse(live_worker.ensure_worker(self.entry.pk))
        spawn.assert_called_once()

    def test_one_process_listens_to_a_live_device_and_lets_go_when_it_is_switched_off(
        self,
    ):
        import os
        import threading
        import time

        from biometric import live_worker

        self.live()
        seen = {}

        def listen(device_id, stop):
            seen["thread"] = threading.current_thread().name
            stop.wait(5)

        real_sleep = time.sleep

        def sleep(_seconds):
            real_sleep(0.3)
            if "slept" not in seen:
                seen["slept"] = True
                seen["pid"] = BiometricDevices.objects.get(
                    pk=self.entry.pk
                ).live_pid  # claimed by this process
                BiometricDevices.objects.filter(pk=self.entry.pk).update(is_live=False)

        with mock.patch.object(live_worker, "_listen", listen), mock.patch.object(
            live_worker.time, "sleep", sleep
        ), mock.patch.object(live_worker, "IDLE_EXIT", -1), mock.patch.object(
            live_worker, "BEAT", live_worker.BEAT + ".test"
        ), mock.patch.object(
            live_worker, "close_old_connections"
        ):
            live_worker.run_host()
        self.assertEqual(
            (seen["pid"], seen["thread"]), (os.getpid(), f"live-{self.entry.pk}")
        )
        self.assertFalse(os.path.exists(live_worker.BEAT + ".test"))

    def test_a_worker_that_stopped_beating_is_started_again(self):
        from datetime import timedelta

        from django.utils import timezone

        from biometric import live_worker

        self.live(live_pid=123, live_heartbeat=timezone.now() - timedelta(seconds=60))
        with mock.patch.object(live_worker, "_spawn") as spawn, mock.patch.object(
            live_worker, "host_alive", return_value=False
        ):
            self.assertTrue(live_worker.ensure_worker(self.entry.pk))
        spawn.assert_called_once()

    def test_a_device_that_is_not_live_gets_no_worker(self):
        from biometric import live_worker

        with mock.patch.object(live_worker, "_spawn") as spawn:
            self.assertFalse(live_worker.ensure_worker(self.entry.pk))
        spawn.assert_not_called()

    def test_a_second_worker_cannot_take_a_device_a_live_one_holds(self):
        from django.utils import timezone

        from biometric import live_worker

        self.live(live_pid=999999, live_heartbeat=timezone.now())
        self.assertFalse(live_worker._claim(self.entry.pk))

    def test_the_health_shows_running_stalled_and_off(self):
        from datetime import timedelta

        from django.utils import timezone

        from biometric.live_worker import worker_info

        self.assertEqual(
            worker_info(BiometricDevices.objects.get(pk=self.entry.pk))["state"], "off"
        )
        running = self.live(
            live_pid=1,
            live_heartbeat=timezone.now(),
            live_state="listening",
            live_started_at=timezone.now(),
        )
        self.assertEqual(worker_info(running)["state"], "running")
        stalled = self.live(
            live_pid=1,
            live_heartbeat=timezone.now() - timedelta(minutes=2),
            live_state="listening",
        )
        self.assertEqual(worker_info(stalled)["state"], "stalled")


class ScheduledFetchTests(FetchBase):
    """A scheduled device is fetched once per interval, never together with live capture, and the interval survives a restart."""

    def schedule(self, device=None, duration="00:05", **fields):
        device = device or self.entry
        BiometricDevices.objects.filter(pk=device.pk).update(
            is_scheduler=True, scheduler_duration=duration, **fields
        )
        return BiometricDevices.objects.get(pk=device.pk)

    def test_a_scheduled_device_is_due_at_once_then_after_its_interval(self):
        from datetime import timedelta

        from django.utils import timezone

        from biometric.fetch_scheduler import claim_due

        self.schedule()
        self.assertEqual([d.pk for d in claim_due()], [self.entry.pk])
        self.assertEqual(
            claim_due(), []
        )  # claimed: another scheduler running now gets nothing
        BiometricDevices.objects.filter(pk=self.entry.pk).update(
            schedule_claimed_at=timezone.now() - timedelta(minutes=6)
        )
        self.assertEqual([d.pk for d in claim_due()], [self.entry.pk])

    def test_a_live_device_is_never_scheduled(self):
        from biometric.fetch_scheduler import claim_due

        self.schedule(is_live=True)
        self.assertEqual(claim_due(), [])

    def test_a_device_that_is_not_scheduled_is_left_alone(self):
        from biometric.fetch_scheduler import claim_due

        self.assertEqual(claim_due(), [])

    def test_run_due_fetches_each_due_device_once(self):
        from biometric import views
        from biometric.fetch_scheduler import run_due

        self.schedule()
        self.schedule(self.exit)
        with mock.patch.dict(
            views._BIOMETRIC_SCHEDULERS, {"zk": mock.Mock()}
        ) as handlers:
            self.assertEqual(run_due(), (2, 0))
            self.assertEqual(run_due(), (0, 0))
            self.assertEqual(handlers["zk"].call_count, 2)


class HealthPopoverTests(FetchBase):
    """The popovers show the memory of the process, and the schedule popover shows the interval and the next fetch."""

    def test_memory_of_this_process_is_read(self):
        from biometric.memory import label, rss_kb

        self.assertGreater(rss_kb(), 0)
        self.assertEqual(label(2048), "2.0 MB")
        self.assertEqual(label(0), "Unknown")

    def test_live_popover_shows_memory_only_while_the_worker_is_alive(self):
        from django.utils import timezone

        from biometric.live_worker import worker_info

        BiometricDevices.objects.filter(pk=self.entry.pk).update(
            is_live=True,
            live_pid=1,
            live_heartbeat=timezone.now(),
            live_state="listening",
            live_memory_kb=51200,
        )
        rows = dict(worker_info(BiometricDevices.objects.get(pk=self.entry.pk))["rows"])
        self.assertEqual(rows["Memory (Shared)"], "50.0 MB")

    def test_schedule_popover_shows_interval_and_next_fetch(self):
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        from biometric.fetch_scheduler import schedule_info

        BiometricDevices.objects.filter(pk=self.entry.pk).update(
            is_scheduler=True,
            scheduler_duration="00:05",
            schedule_claimed_at=timezone.now() - timedelta(minutes=1),
        )
        device = BiometricDevices.objects.get(pk=self.entry.pk)
        state = {
            "pid": 1,
            "memory_kb": 30720,
            "started": timezone.now().timestamp(),
            "fetched": 3,
            "failed": 1,
        }
        with mock.patch(
            "biometric.fetch_scheduler.scheduler_alive", return_value=True
        ), mock.patch("biometric.fetch_scheduler._state", return_value=state):
            info = schedule_info(device)
        rows = dict(info["rows"])
        self.assertEqual(
            (info["state"], rows["Memory"], rows["Interval"], rows["Failed Fetches"]),
            ("running", "30.0 MB", "00:05", "1"),
        )
        self.assertTrue(rows["Next Fetch"].startswith("In "))
        with mock.patch(
            "biometric.fetch_scheduler.scheduler_alive", return_value=False
        ):
            self.assertEqual(schedule_info(device)["state"], "stalled")
        BiometricDevices.objects.filter(pk=self.entry.pk).update(is_live=True)
        self.assertEqual(
            schedule_info(BiometricDevices.objects.get(pk=self.entry.pk))["state"],
            "off",
        )
