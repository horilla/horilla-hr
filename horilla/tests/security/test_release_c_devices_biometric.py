"""Attendance devices: where the server connects to, and which punches it saves."""

import datetime
import threading
from types import SimpleNamespace
from unittest import mock

from django.contrib.messages import get_messages
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from attendance.models import Attendance, AttendanceActivity, PunchLog
from biometric import connections, health, live_worker, punches, views
from biometric.connections import DeviceConnectionError
from biometric.cosec import COSECBiometric
from biometric.dahua import DahuaAPI
from biometric.forms import BiometricDeviceForm
from biometric.models import (
    BiometricDevices,
    BiometricEmployees,
    COSECAttendanceArguments,
)
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase

SEND = "requests.adapters.HTTPAdapter.send"


def names(**table):
    """A name server: ``host -> address``; an address is its own."""

    def lookup(host, *args, **kwargs):
        address = table.get(host.replace(".", "_").replace("-", "_"), host)
        if not address[0].isdigit() and ":" not in address:
            raise OSError("unknown name")
        return [(2, 1, 6, "", (address, 0))]

    return mock.patch("biometric.connections.socket.getaddrinfo", lookup)


class DeviceAddressTests(SimpleTestCase):
    REFUSED = (
        "127.0.0.1",
        "127.8.8.8",
        "0.0.0.0",
        "169.254.169.254",
        "100.100.100.200",
        "224.0.0.1",
        "255.255.255.255",
        "::1",
        "::ffff:127.0.0.1",
        "fe80::1",
        "fd00:ec2::254",
        "fd00:ec2::23",
        "192.0.0.192",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "inside.example",
    )
    ACCEPTED = ("192.168.1.20", "10.0.0.5", "172.16.3.4", "93.184.216.34", "door.lan")

    def setUp(self):
        for patch in (
            names(inside_example="127.0.0.1", door_lan="192.168.1.30"),
            mock.patch("biometric.connections._is_this_server", return_value=False),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_addresses_of_this_server_and_of_the_network_are_refused(self):
        for address in self.REFUSED:
            with self.subTest(address=address):
                with self.assertRaises(DeviceConnectionError):
                    connections.check_device_address(address)
                shown = f"[{address}]" if ":" in address else address
                with self.assertRaises(DeviceConnectionError):
                    connections.check_service_url(f"https://{shown}/api")

    def test_control_office_and_public_addresses_are_accepted(self):
        for address in self.ACCEPTED:
            with self.subTest(address=address):
                connections.check_device_address(address)
                connections.check_device_address(f"http://{address}:8080", http=True)
                connections.check_service_url(f"https://{address}/api/v1?x=1")

    def test_an_address_is_an_address_and_nothing_else(self):
        for address in (
            "10.0.0.5/path?x=1#",
            "user:pass@10.0.0.5",
            "ftp://10.0.0.5",
            "10.0.0.5 80",
            "http://",
        ):
            with self.subTest(address=address):
                with self.assertRaises(DeviceConnectionError):
                    connections.check_device_address(address, http=True)

    def test_the_services_of_the_installation_are_refused(self):
        with override_settings(REDIS_URL="redis://:x@10.0.0.7:6379/0"):
            with self.assertRaises(DeviceConnectionError):
                connections.check_device_address("10.0.0.7")
            connections.check_device_address("10.0.0.8")
        with mock.patch("biometric.connections._is_this_server", return_value=True):
            with self.assertRaises(DeviceConnectionError):
                connections.check_device_address("10.0.0.8")

    def test_the_settings(self):
        with override_settings(BIOMETRIC_BLOCK_PRIVATE_ADDRESSES=True):
            with self.assertRaises(DeviceConnectionError):
                connections.check_device_address("192.168.1.20")
            connections.check_device_address("93.184.216.34")
        for entry in ("127.0.0.1", "127.0.0.0/8", "inside.example"):
            with override_settings(BIOMETRIC_ALLOWED_HOSTS=[entry]):
                connections.check_device_address("inside.example")

    def test_the_address_is_checked_again_at_each_request(self):
        session = connections.DeviceSession()
        with mock.patch(SEND) as send:
            with self.assertRaises(DeviceConnectionError):
                session.get("http://inside.example/device.cgi")
            self.assertEqual(send.call_count, 0)

    def test_where_the_connection_ended_is_checked_before_sending(self):
        connection = mock.Mock()
        connection.getpeername.return_value = ("127.0.0.1", 80)
        with mock.patch(
            "urllib3.connection.HTTPConnection._new_conn", return_value=connection
        ):
            with self.assertRaises(DeviceConnectionError):
                connections.DeviceSession().get("http://door.lan/device.cgi")
        self.assertEqual(connection.sendall.call_count, 0)
        self.assertTrue(connection.close.called)


def http_answer(status=200, body=b"", **headers):
    import requests

    response = requests.Response()
    response.status_code = status
    response._content = body
    response.headers.update(headers)
    response.request = mock.Mock(headers={}, url="http://10.0.0.5/")
    response.raw = mock.Mock()
    response.connection = mock.Mock()
    return response


class DeviceTransportTests(SimpleTestCase):
    XML = b"<Device>\n<app>1</app></Device>"

    def setUp(self):
        patch = mock.patch("biometric.connections._is_this_server", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def requests_of(self, address, answers, **options):
        """What a COSEC client sends: ``[(url, Authorization, options)]``."""
        sent = []

        def send(_adapter, request, **kwargs):
            sent.append((request.url, request.headers.get("Authorization"), kwargs))
            return answers[min(len(sent), len(answers)) - 1]

        with mock.patch(SEND, send):
            client = COSECBiometric(address, 80, "admin", "pw", timeout=7)
            result = client.basic_config()
        return result, sent

    def test_https_is_used_when_the_address_says_so_and_is_verified(self):
        ok = http_answer(body=self.XML, **{"Content-Type": "text/xml"})
        for address, start in (
            ("https://10.0.0.5", "https://10.0.0.5/device.cgi"),
            ("https://10.0.0.5:8443/", "https://10.0.0.5:8443/device.cgi"),
            ("10.0.0.5", "http://10.0.0.5/device.cgi"),
        ):
            with self.subTest(address=address):
                result, sent = self.requests_of(address, [ok])
                self.assertEqual(result, {"app": "1"})
                for url, _auth, options in sent:
                    self.assertTrue(url.startswith(start), url)
                    self.assertIs(options["verify"], True)
                    self.assertEqual(options["timeout"], 7)
        with override_settings(BIOMETRIC_UNVERIFIED_TLS_HOSTS=["10.0.0.5"]):
            _result, sent = self.requests_of("https://10.0.0.5", [ok])
            self.assertIs(sent[-1][2]["verify"], False)
            _result, sent = self.requests_of("https://10.0.0.6", [ok])
            self.assertIs(sent[-1][2]["verify"], True)

    def test_the_password_is_sent_readable_only_to_a_device_without_digest(self):
        ok = http_answer(body=self.XML, **{"Content-Type": "text/xml"})
        digest = http_answer(
            401, **{"WWW-Authenticate": 'Digest realm="d", nonce="n", qop="auth"'}
        )
        basic = http_answer(401, **{"WWW-Authenticate": 'Basic realm="d"'})
        _result, sent = self.requests_of("10.0.0.5", [digest, ok])
        self.assertFalse([auth for _u, auth, _o in sent if auth and "Basic" in auth])
        for first in (basic, ok):
            result, sent = self.requests_of("10.0.0.5", [first, ok])
            self.assertIsNone(sent[0][1])
            self.assertTrue(sent[1][1].startswith("Basic "))
            self.assertEqual(result, {"app": "1"})

    def test_dahua_has_a_time_limit_and_follows_no_redirect(self):
        moved = http_answer(302, Location="http://10.0.0.9/")
        with mock.patch(SEND, return_value=moved) as send:
            for address in ("http://10.0.0.5", "10.0.0.5"):
                answer = DahuaAPI(address, "admin", "pw").get_system_info()
                self.assertEqual(answer["status_code"], 302)
                request = send.call_args.args[-1]
                self.assertTrue(request.url.startswith("http://10.0.0.5/cgi-bin/"))
                self.assertTrue(send.call_args.kwargs["timeout"])
        self.assertEqual(send.call_count, 2)


class DeviceCase(SecurityProofCase):
    def setUp(self):
        punches._reported.clear()
        for patch in (
            mock.patch("biometric.connections._is_this_server", return_value=False),
            # the processes that read scheduled and live devices are not started here
            mock.patch("biometric.live_worker._spawn"),
            mock.patch("biometric.views.ensure_scheduler"),
            # the job runs in the transaction of the test
            mock.patch("biometric.fetch_scheduler.close_old_connections"),
            mock.patch("biometric.connections.ZK"),
        ):
            started = patch.start()
            self.addCleanup(patch.stop)
        self.zk = started
        self.now = timezone.localtime().replace(microsecond=0)

    def new_device(self, kind="zk", **values):
        return BiometricDevices.objects.create(
            **{
                "name": f"{kind} door",
                "machine_type": kind,
                "machine_ip": "10.0.0.5",
                "port": 80,
                "zk_password": "0",
                "bio_username": "admin",
                "bio_password": "pw",
                "api_url": "https://93.184.216.34/api",
                "api_key": "k",
                "api_secret": "s",
                "api_token": "t",
                "api_expires": "2099-01-01T00:00:00+00:00",
                "anviz_request_id": "r",
                "scheduler_duration": "00:30",
                "company_id": self.company_a,
                **values,
            }
        )

    def link(self, device, employee, **values):
        return BiometricEmployees.objects.create(
            device_id=device, employee_id=employee, **{"user_id": "1000", **values}
        )

    def times(self, employee):
        """The punches that were saved for an employee."""
        return sorted(
            timezone.localtime(value).replace(microsecond=0)
            for value in PunchLog.objects.filter(employee_id=employee).values_list(
                "punch_time", flat=True
            )
        )

    # one line of the list of each type of device, at the time ``when``
    def zk_logs(self, device, *whens, user_id="1000"):
        connection = self.zk.return_value.connect.return_value
        connection.get_attendance.return_value = [
            SimpleNamespace(
                user_id=user_id, punch=0, timestamp=timezone.make_naive(when)
            )
            for when in whens
        ]
        return views.zk_biometric_attendance_logs(device)

    def anviz_logs(self, device, *whens, user_id="1000"):
        rows = [
            {
                "employee": {"workno": user_id},
                "checktype": 0,
                "checktime": when.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            for when in whens
        ]
        with mock.patch(
            "biometric.anviz.CrossChexCloudAPI.get_attendance_records",
            return_value={"list": rows},
        ):
            return views.anviz_biometric_attendance_logs(device)

    def cosec_logs(self, device, *whens, user_id="100"):
        rows = [
            {
                "detail-1": user_id,
                "detail-2": "1",
                "date": when.strftime("%d/%m/%Y"),
                "time": when.strftime("%H:%M:%S"),
                "seq-No": str(number),
                "roll-over-count": "0",
            }
            for number, when in enumerate(whens, 2)
        ]
        with mock.patch(
            "biometric.cosec.COSECBiometric.get_attendance_events", return_value=rows
        ):
            return views.cosec_biometric_attendance_logs(device)

    def dahua_logs(self, device, *whens, user_id="1000"):
        rows = [
            {"user_id": user_id, "create_time": timezone.make_naive(when)}
            for when in whens
        ]
        with mock.patch(
            "biometric.dahua.DahuaAPI.get_control_card_rec",
            return_value={"status_code": 200, "records": rows},
        ):
            return views.dahua_biometric_attendance_logs(device)

    def etimeoffice_logs(self, device, *whens, user_id="1000"):
        rows = [
            {"Empcode": user_id, "PunchDate": timezone.make_naive(when)}
            for when in whens
        ]
        with mock.patch(
            "biometric.etimeoffice.ETimeOfficeAPI.download_punch_data",
            return_value={"Msg": "Success", "PunchData": rows},
        ):
            return views.etimeoffice_biometric_attendance_logs(device)


KINDS = ("zk", "anviz", "cosec", "dahua", "etimeoffice")


class PunchTimeTests(DeviceCase):
    def ready(self, kind, **values):
        PunchLog.objects.all().delete()
        AttendanceActivity.objects.all().delete()
        Attendance.objects.all().delete()
        BiometricDevices.objects.all().delete()
        Employee.objects.filter(pk=self.colleague.pk).update(badge_id="1000")
        device = self.new_device(kind, **values)
        self.link(device, self.colleague, ref_user_id=100)
        return device, getattr(self, f"{kind}_logs")

    def test_a_punch_in_the_future_is_logged_and_not_saved(self):
        for kind in KINDS:
            with self.subTest(type=kind):
                device, fetch = self.ready(kind)
                later = self.now + datetime.timedelta(days=30)
                with self.assertLogs("biometric.punches", "WARNING") as logs:
                    fetch(device, later)
                self.assertEqual(self.times(self.colleague), [])
                self.assertIn("in the future", logs.output[0])
                self.assertIn(str(later.year), logs.output[0])
                device.refresh_from_db()
                mark = device.last_fetch_date
                self.assertTrue(mark is None or mark <= timezone.now().date())

    def test_a_punch_from_before_the_last_fetch_is_not_saved(self):
        week = self.now - datetime.timedelta(days=7)
        for kind in KINDS[1:]:
            with self.subTest(type=kind):
                device, fetch = self.ready(
                    kind,
                    last_fetch_date=(self.now - datetime.timedelta(days=3)).date(),
                    last_fetch_time=datetime.time(12, 0),
                )
                with self.assertLogs("biometric.punches", "WARNING") as logs:
                    fetch(device, week)
                self.assertEqual(self.times(self.colleague), [])
                self.assertIn("already read", logs.output[0])

    def test_a_very_old_punch_is_not_saved(self):
        for kind in KINDS:
            with self.subTest(type=kind):
                device, fetch = self.ready(kind)
                with self.assertLogs("biometric.punches", "WARNING"):
                    fetch(device, self.now - datetime.timedelta(days=400))
                self.assertEqual(self.times(self.colleague), [])

    def test_control_a_punch_of_now_and_a_fast_clock_are_saved(self):
        for kind in KINDS:
            for when in (
                self.now - datetime.timedelta(minutes=2),
                self.now + datetime.timedelta(minutes=3),
            ):
                with self.subTest(type=kind, when=when):
                    device, fetch = self.ready(kind)
                    fetch(device, when)
                    self.assertEqual(self.times(self.colleague), [when])
                    device.refresh_from_db()
                    self.assertIsNotNone(device.last_fetch_date)

    def test_a_punch_in_the_future_does_not_hide_the_next_ones(self):
        device, fetch = self.ready("zk")
        first = self.now - datetime.timedelta(hours=1)
        month = self.now + datetime.timedelta(days=30)
        fetch(device, first, month)
        device.refresh_from_db()
        second = self.now - datetime.timedelta(minutes=1)
        fetch(device, first, second, month)
        self.assertEqual(self.times(self.colleague), [first, second])

    def test_a_mark_in_the_future_is_set_back(self):
        device, fetch = self.ready(
            "zk",
            last_fetch_date=(self.now + datetime.timedelta(days=30)).date(),
            last_fetch_time=datetime.time(12, 0),
        )
        fetch(device, self.now - datetime.timedelta(hours=1))
        device.refresh_from_db()
        self.assertLessEqual(device.last_fetch_date, timezone.localdate())
        soon = self.now + datetime.timedelta(minutes=1)
        fetch(device, soon)
        self.assertEqual(self.times(self.colleague), [soon])

    def test_one_failing_punch_does_not_stop_the_others(self):
        device, fetch = self.ready("dahua")
        keep = PunchLog.record_batch
        with mock.patch.object(
            PunchLog, "record_batch", side_effect=[ValueError("x"), mock.DEFAULT]
        ) as record, self.assertLogs("biometric.punches", "ERROR"):
            record.return_value = []
            fetch(device, self.now - datetime.timedelta(minutes=2), self.now)
        self.assertEqual(record.call_count, 2)
        self.assertEqual(PunchLog.record_batch, keep)

    def test_a_device_without_directions_alternates_within_one_fetch(self):
        """Check in and check out read together are not both a check in."""
        for kind in ("dahua", "etimeoffice", "anviz"):
            with self.subTest(type=kind):
                device, fetch = self.ready(kind, device_direction="alternate")
                hours = [self.now - datetime.timedelta(hours=h) for h in (3, 2, 1)]
                fetch(device, *hours)
                codes = PunchLog.objects.filter(employee_id=self.colleague)
                self.assertEqual(
                    list(
                        codes.order_by("punch_time").values_list(
                            "punch_code", flat=True
                        )
                    ),
                    [PunchLog.IN, PunchLog.OUT, PunchLog.IN],
                )
                # a second tap within a minute is the same punch again
                fetch(device, hours[-1] + datetime.timedelta(seconds=30))
                self.assertEqual(codes.count(), 3)


class PunchPersonTests(DeviceCase):
    def test_a_cosec_number_counts_on_its_own_device_only(self):
        one, two = self.new_device("cosec"), self.new_device("cosec")
        self.link(one, self.colleague, ref_user_id=100)
        with self.assertLogs("biometric.punches", "WARNING") as logs:
            self.cosec_logs(two, self.now)
        self.assertEqual(self.times(self.colleague), [])
        self.assertIn("no employee", logs.output[0])
        self.link(two, self.employee, ref_user_id=100)
        COSECAttendanceArguments.objects.all().delete()
        self.cosec_logs(two, self.now)
        self.assertEqual(self.times(self.colleague), [])
        self.assertEqual(self.times(self.employee), [self.now])

    def test_an_anviz_badge_counts_in_the_company_of_the_device(self):
        Employee.objects.filter(pk=self.other.pk).update(badge_id="B-9")
        self.anviz_logs(self.new_device("anviz"), self.now, user_id="B-9")
        self.assertEqual(self.times(self.other), [])
        device = self.new_device("anviz", company_id=self.company_b)
        self.anviz_logs(device, self.now, user_id="B-9")
        self.assertEqual(self.times(self.other), [self.now])


class ScheduleAndLiveTests(DeviceCase):
    def post(self, name, device, **data):
        return self.client_as("superuser").post(
            reverse(name, args=[device.pk]), data, HTTP_HX_REQUEST="true"
        )

    def test_scheduling_starts_no_scheduler_of_its_own(self):
        with mock.patch(
            "apscheduler.schedulers.background.BackgroundScheduler.start"
        ) as start:
            for kind in KINDS:
                device = self.new_device(kind, zk_password="4711")
                self.post(
                    "biometric-device-schedule", device, scheduler_duration="00:30"
                )
                device.refresh_from_db()
                self.assertTrue(device.is_scheduler, kind)
                self.assertEqual(device.scheduler_duration, "00:30")
        self.assertEqual(start.call_count, 0)
        # the test of the ZKTeco device uses its own password
        self.assertEqual(self.zk.call_args.kwargs["password"], 4711)

    def test_the_poll_job_reads_a_scheduled_device(self):
        device = self.new_device("dahua", is_scheduler=True, scheduler_duration="00:30")
        handler = mock.Mock()
        with mock.patch.dict(views._BIOMETRIC_SCHEDULERS, {"dahua": handler}):
            views.poll_biometric_devices()
            views.poll_biometric_devices()
        handler.assert_called_once_with(device.pk)

    def test_a_refused_address_is_told_and_nothing_is_scheduled(self):
        device = self.new_device("zk", machine_ip="127.0.0.1")
        page = self.post(
            "biometric-device-schedule", device, scheduler_duration="00:30"
        )
        self.assertContains(page, "BIOMETRIC_ALLOWED_HOSTS")
        device.refresh_from_db()
        self.assertFalse(device.is_scheduler)
        self.assertEqual(self.zk.call_count, 0)

    def live(self, device, on=True):
        return self.client_as("superuser").post(
            reverse("biometric-device-live-capture") + f"?deviceId={device.pk}",
            {"is_live": "on"} if on else {},
            HTTP_HX_REQUEST="true",
        )

    def test_live_capture_is_switched_in_the_row_of_the_device(self):
        """The worker process follows the row; the web server holds no thread."""
        before = threading.active_count()
        with mock.patch(
            "biometric.cosec.COSECBiometric.basic_config", return_value={"app": "1"}
        ), mock.patch.object(live_worker, "host_alive", return_value=False):
            for kind in ("zk", "cosec"):
                with self.subTest(type=kind):
                    device = self.new_device(kind, is_scheduler=True)
                    live_worker._spawn.reset_mock()
                    self.live(device)
                    self.live(device)
                    device.refresh_from_db()
                    self.assertTrue(device.is_live)
                    self.assertFalse(device.is_scheduler)
                    self.assertEqual(live_worker._spawn.call_count, 1)
                    self.live(device, on=False)
                    device.refresh_from_db()
                    self.assertFalse(device.is_live)
        self.assertEqual(threading.active_count(), before)

    def test_live_capture_of_a_refused_address_is_told_and_not_started(self):
        device = self.new_device("zk", machine_ip="127.0.0.1")
        answer = self.live(device)
        told = [str(message) for message in get_messages(answer.wsgi_request)]
        self.assertIn("BIOMETRIC_ALLOWED_HOSTS", " ".join(told))
        device.refresh_from_db()
        self.assertFalse(device.is_live)
        self.assertEqual((live_worker._spawn.call_count, self.zk.call_count), (0, 0))

    def test_the_worker_connects_to_no_refused_address(self):
        """The address of a live device can be changed after it was switched on."""
        device = self.new_device("zk", machine_ip="127.0.0.1", is_live=True)
        stop = mock.Mock()
        stop.is_set.side_effect = [False, True]
        with self.assertLogs("biometric.live_worker", "WARNING"):
            live_worker._run_zk(device.pk, stop)
        device.refresh_from_db()
        self.assertEqual(self.zk.call_count, 0)
        self.assertEqual(device.live_state, "reconnecting")

    def test_the_health_check_connects_to_no_refused_address(self):
        device = self.new_device("zk", machine_ip="127.0.0.1")
        with mock.patch("biometric.health.socket.create_connection") as connect:
            found = health.devices_health([device], refresh=True)
            self.assertEqual(connect.call_count, 0)
            device.machine_ip = "10.0.0.5"
            health.devices_health([device], refresh=True)
            self.assertEqual(connect.call_args.args[0], ("10.0.0.5", 80))
        self.assertEqual(found[str(device.pk)]["status"], "offline")

    def host(self, change):
        """One run of the worker process; ``change`` happens after its first look."""
        started, turns = [], []

        def listen(device_id, stop):
            started.append((device_id, stop))
            stop.wait(5)

        def sleep(_seconds):
            turns.append(1)
            if len(turns) == 1:
                change()
            elif len(turns) > 3:
                raise KeyboardInterrupt
            else:
                for thread in threading.enumerate():
                    if thread.name.startswith("live-") and started[0][1].is_set():
                        thread.join(0.2)

        with mock.patch.object(live_worker, "_listen", listen), mock.patch.object(
            live_worker.time, "sleep", sleep
        ), mock.patch.object(
            live_worker, "BEAT", f"{live_worker.BEAT}.{self.id()}"
        ), mock.patch.object(
            live_worker, "close_old_connections"
        ):
            with self.assertRaises(KeyboardInterrupt):
                live_worker.run_host()
        return started

    def test_listening_ends_with_the_switch_the_type_or_the_device(self):
        for change in ("switch", "type", "delete"):
            device = self.new_device("zk", is_live=True)
            rows = BiometricDevices.objects.filter(pk=device.pk)
            with self.subTest(change=change):
                started = self.host(
                    {
                        "switch": lambda rows=rows: rows.update(is_live=False),
                        "type": lambda rows=rows: rows.update(machine_type="dahua"),
                        "delete": rows.delete,
                    }[change]
                )
                self.assertEqual([pk for pk, _stop in started], [device.pk])
                self.assertTrue(started[0][1].is_set())

    def test_listening_starts_again_at_a_new_address(self):
        device = self.new_device("zk", is_live=True)
        rows = BiometricDevices.objects.filter(pk=device.pk)
        started = self.host(lambda: rows.update(machine_ip="10.0.0.6"))
        self.assertEqual([pk for pk, _stop in started], [device.pk] * 2)

    def test_a_name_that_is_not_known_is_not_given_to_the_library(self):
        device = self.new_device("zk", machine_ip="door.example")
        with mock.patch("biometric.connections._lookup", return_value=[]):
            with self.assertRaises(connections.DeviceConnectionError):
                connections.zk_client(device)
        self.assertEqual(self.zk.call_count, 0)

    def test_an_unknown_punch_code_is_logged(self):
        device = self.new_device("zk")
        self.link(device, self.colleague)
        connection = self.zk.return_value.connect.return_value
        connection.get_attendance.return_value = [
            SimpleNamespace(
                user_id="1000", punch=255, timestamp=timezone.make_naive(self.now)
            )
        ]
        with self.assertLogs("biometric.punches", "WARNING") as logs:
            views.zk_biometric_attendance_logs(device)
        self.assertIn("255", logs.output[0])

    def test_the_worker_saves_possible_punches_of_its_device(self):
        device = self.new_device("zk", is_live=True)
        self.link(device, self.colleague)
        stop = threading.Event()

        def punch(when):
            return SimpleNamespace(
                user_id="1000", punch=0, timestamp=timezone.make_naive(when)
            )

        def capture():
            yield None
            yield punch(self.now + datetime.timedelta(days=30))
            yield punch(self.now)
            stop.set()
            yield None

        # The device answers again after an attempt; one punch was made meanwhile.
        missed = self.now - datetime.timedelta(minutes=30)
        read = mock.Mock()
        read.get_attendance.return_value = [punch(missed)]
        good = mock.Mock()
        good.live_capture.side_effect = capture
        self.zk.return_value.connect.side_effect = [OSError(), good, read]
        with mock.patch.object(stop, "wait", side_effect=lambda _s: stop.is_set()):
            live_worker._run_zk(device.pk, stop)
        self.assertEqual(self.times(self.colleague), [missed, self.now])
        self.assertTrue(good.disconnect.called)
        self.assertTrue(good.end_live_capture)
        device.refresh_from_db()
        self.assertEqual((device.live_punches, device.live_restarts), (1, 1))

    def test_the_pages_tell_why_a_connection_was_not_made(self):
        for kind in ("zk", "cosec", "dahua"):
            device = self.new_device(kind, machine_ip="169.254.169.254")
            with self.subTest(type=kind), mock.patch(SEND) as send:
                page = self.client_as("superuser").get(
                    reverse("biometric-device-test", args=[device.pk]),
                    HTTP_HX_REQUEST="true",
                )
                self.assertContains(page, "BIOMETRIC_ALLOWED_HOSTS")
                self.assertEqual((send.call_count, self.zk.call_count), (0, 0))

    def test_a_password_that_cannot_be_read_is_told(self):
        device = self.new_device("zk", zk_password="4711")
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            device = BiometricDevices.objects.get(pk=device.pk)
            for client in (connections.zk_client, connections.cosec_client):
                with self.assertRaisesMessage(DeviceConnectionError, "SECRET_KEY"):
                    client(device)


class DeviceTypeTests(DeviceCase):
    def test_a_job_leaves_a_device_of_another_type_alone(self):
        for kind in KINDS:
            job = getattr(views, f"{kind}_biometric_attendance_scheduler")
            with mock.patch.object(views, f"{kind}_biometric_attendance_logs") as fetch:
                for other in KINDS:
                    job(self.new_device(other, is_scheduler=True).pk)
                with self.subTest(type=kind):
                    kinds = [call.args[0].machine_type for call in fetch.mock_calls]
                    self.assertEqual(kinds, [kind])
                fetch.reset_mock()
                job(self.new_device(kind).pk)  # not scheduled
                self.assertEqual(fetch.call_count, 0)


class DeviceFormTests(DeviceCase):
    def form(self, **data):
        return BiometricDeviceForm(
            {
                "name": "Door",
                "machine_type": "zk",
                "machine_ip": "10.0.0.5",
                "port": 4370,
                "zk_password": "0",
                "bio_username": "admin",
                "bio_password": "pw",
                "anviz_request_id": "r",
                "api_key": "k",
                "api_secret": "s",
                "device_direction": "system",
                "company_id": self.company_a.pk,
                **data,
            }
        )

    def test_the_form_refuses_an_address_of_this_server(self):
        for kind in ("zk", "cosec", "dahua"):
            for address in ("127.0.0.1", "169.254.169.254"):
                form = self.form(machine_type=kind, machine_ip=address)
                self.assertFalse(form.is_valid())
                self.assertEqual(set(form.errors), {"machine_ip"})
            form = self.form(machine_type=kind)
            self.assertTrue(form.is_valid(), form.errors)

    def test_an_anviz_address_is_checked_before_the_sign_in(self):
        with mock.patch(SEND) as send:
            for url in ("http://127.0.0.1:6379/", "ftp://10.0.0.5", "10.0.0.5"):
                form = self.form(machine_type="anviz", api_url=url)
                self.assertFalse(form.is_valid())
                self.assertEqual(set(form.errors), {"api_url"})
        self.assertEqual(send.call_count, 0)
