"""A device with a fixed direction is taken as it is, and a day edited by hand says so in the editor."""

from django.urls import reverse

from attendance.models import PunchFixRequest, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at, iso
from biometric.models import BiometricDevices


class DeviceDirectionTests(PunchFixBase):
    def setUp(self):
        super().setUp()
        kw = {
            "machine_type": "zk",
            "port": 4370,
            "zk_password": 0,
            "company_id": self.acme,
        }
        self.entry = BiometricDevices.objects.create(
            name="In", machine_ip="10.9.9.1", device_direction="in", **kw
        )
        self.exit = BiometricDevices.objects.create(
            name="Out", machine_ip="10.9.9.2", device_direction="out", **kw
        )
        self.free = BiometricDevices.objects.create(
            name="Any", machine_ip="10.9.9.3", device_direction="system", **kw
        )

    def test_an_out_device_never_gives_a_check_in(self):
        rows = PunchLog.record_batch(
            [(self.worker.pk, at(10, 5), PunchLog.IN, self.exit, None)]
        )
        self.assertEqual(rows[0].punch_code, PunchLog.OUT)

    def test_an_in_device_never_gives_a_check_out(self):
        rows = PunchLog.record_batch(
            [(self.worker.pk, at(10, 6), PunchLog.OUT, self.entry, None)]
        )
        self.assertEqual(rows[0].punch_code, PunchLog.IN)
        one = PunchLog.record(
            self.worker, at(10, 7), PunchLog.OUT, source="biometric", device=self.entry
        )
        self.assertEqual(one.punch_code, PunchLog.IN)

    def test_a_device_without_a_fixed_direction_keeps_the_code_it_was_given(self):
        rows = PunchLog.record_batch(
            [(self.worker.pk, at(10, 8), PunchLog.OUT, self.free, None)]
        )
        self.assertEqual(rows[0].punch_code, PunchLog.OUT)

    def test_the_direction_is_read_fresh_not_from_the_device_instance_held(self):
        BiometricDevices.objects.filter(pk=self.free.pk).update(device_direction="in")
        rows = PunchLog.record_batch(
            [(self.worker.pk, at(10, 9), PunchLog.OUT, self.free, None)]
        )
        self.assertEqual(rows[0].punch_code, PunchLog.IN)


class ManualOverrideTests(PunchFixBase):
    def open_editor(self):
        self.login(self.manager_user)
        self.manager_user.is_superuser = True
        self.manager_user.save()
        self.login(self.manager_user)
        return self.client.get(
            reverse("punch-fix-request"),
            {"date": DAY.isoformat(), "employee": self.worker.pk},
            HTTP_HX_REQUEST="true",
        )

    def test_a_day_as_the_devices_gave_it_shows_no_override(self):
        page = self.open_editor()
        self.assertFalse(page.context["data"]["override"]["any"])

    def test_an_approved_request_and_a_hand_added_punch_are_shown(self):
        PunchLog.record(self.worker, at(12), PunchLog.IN, source="import")
        PunchFixRequest.objects.create(
            employee_id=self.worker,
            day=DAY,
            reason="Forgot",
            status=PunchFixRequest.APPROVED,
            reviewed_by=self.manager,
            changes=[
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ],
        )
        data = self.open_editor().context["data"]
        self.assertTrue(data["override"]["any"])
        self.assertEqual(data["override"]["added"], 1)
        self.assertEqual(data["override"]["requests"][0]["reason"], "Forgot")
        self.assertTrue(any(p["manual"] for p in data["punches"]))
        kinds = {i["kind"] for i in data["override"]["items"]}
        self.assertIn("added", kinds)
