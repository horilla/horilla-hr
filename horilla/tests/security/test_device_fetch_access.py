"""Fetching writes punches: it needs the change permission of the devices, seeing them is not enough."""

from unittest import mock

from django.contrib.auth.models import Permission
from django.urls import reverse

from base.models import BiometricAttendance
from biometric.models import BiometricDevices
from horilla.tests.security.base import SecurityProofCase

HTMX = {"HTTP_HX_REQUEST": "true"}


class DeviceFetchAccessTests(SecurityProofCase):
    def setUp(self):
        for company in (None, self.company_a):
            BiometricAttendance.objects.update_or_create(
                company_id=company, defaults={"is_installed": True}
            )
        self.device = BiometricDevices.objects.create(
            name="Our Door",
            machine_type="zk",
            machine_ip="10.0.0.5",
            port=4370,
            company_id=self.company_a,
        )
        self.allow("view_biometricdevices")

    def allow(self, codename):
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename=codename)
        )

    def answers(self):
        """Whether each of the four ways to fetch refuses, with a device that has no punches."""
        one, picked = [self.device.pk], {"selected_device_ids": [str(self.device.pk)]}
        client = self.client_as("employee")
        with mock.patch("biometric.connections.ZK") as machine:
            machine.return_value.connect.return_value.get_attendance.return_value = []
            pages = [
                client.get(reverse("biometric-device-fetch-range", args=one), **HTMX),
                client.post(reverse("biometric-device-fetch-logs", args=one), **HTMX),
                client.post(
                    reverse("biometric-device-bulk-fetch-logs"), picked, **HTMX
                ),
                client.post(
                    reverse("biometric-device-fetch-confirm"), {"token": "x"}, **HTMX
                ),
            ]
            return [self.refused(page) for page in pages], machine

    @staticmethod
    def refused(page):
        return page.status_code in (302, 403) or b"permission" in page.content.lower()

    def test_seeing_the_devices_does_not_fetch(self):
        answers, machine = self.answers()
        self.assertEqual(answers, [True] * 4)
        machine.assert_not_called()

    def test_control_the_change_permission_does(self):
        self.allow("change_biometricdevices")
        answers, machine = self.answers()
        self.assertEqual(answers, [False] * 4)
        machine.assert_called()

    def test_the_menu_offers_it_only_to_who_may(self):
        client = self.client_as("employee")
        pages = ("biometric-card-view", "biometric-navbar")
        for shown in (False, True):
            if shown:
                self.allow("change_biometricdevices")
                client = self.client_as("employee")
            for name in pages:
                page = client.get(reverse(name), **HTMX)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(
                    b"biometric-device-fetch" in page.content, shown, (name, shown)
                )
