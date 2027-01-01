"""The ZK employee list searches its own device and reads it once per page load."""

from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache

from biometric.models import BiometricDevices, BiometricEmployees
from geofencing.tests.test_legacy_contract import LegacyBase
from horilla.testkit import make_employee, make_user


class FakeZK:
    """A device that holds two users; ``read`` counts how often the list is read from it."""

    read = mock.Mock(
        side_effect=lambda: [
            SimpleNamespace(
                uid=1,
                user_id="1001",
                name="",
                privilege=0,
                password="",
                group_id="",
                card=0,
            ),
            SimpleNamespace(
                uid=2,
                user_id="1002",
                name="",
                privilege=0,
                password="",
                group_id="",
                card=0,
            ),
        ]
    )

    def __init__(self, *args, **kwargs):
        pass

    def connect(self):
        return self

    def get_users(self):
        return self.read()

    def get_templates(self):
        return []

    def __getattr__(
        self, name
    ):  # enable_device, disconnect, refresh_data ... all do nothing
        return lambda *args, **kwargs: None


class DeviceEmployeeSearchTests(LegacyBase):
    def setUp(self):
        from base.models import BiometricAttendance

        super().setUp()
        cache.clear()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        FakeZK.read.reset_mock()
        for target in ("biometric.views.ZK", "biometric.cbv.biometric.ZK"):
            patch = mock.patch(target, FakeZK)
            patch.start()
            self.addCleanup(patch.stop)
        BiometricAttendance.objects.update_or_create(
            company_id=self.acme, defaults={"is_installed": True}
        )
        self.device, other = [
            BiometricDevices.objects.create(
                name=name,
                machine_type="zk",
                machine_ip="192.0.2.150",
                port=14370,
                zk_password=0,
                is_active=True,
                company_id=self.acme,
            )
            for name in ("In", "Out")
        ]
        for uid, name, device in (
            (1, "Vyshnavi", self.device),
            (2, "Sinan", self.device),
            (1, "Sinan", other),  # same slot number as Vyshnavi, on another device
        ):
            employee = make_employee(
                company=self.acme,
                email=f"{name}{device.name}@test.horilla",
                user=make_user(f"{name}{device.name}"),
            )
            employee.employee_first_name = name
            employee.save()
            BiometricEmployees.objects.create(
                uid=uid, user_id=str(1000 + uid), employee_id=employee, device_id=device
            )

    def names(self, response):
        return [
            row.employee.employee_first_name for row in response.context["employees"]
        ]

    def search(self, text):
        return self.client.get(
            "/biometric/search-employee-in-device/",
            {"device": str(self.device.pk), "search": text},
            HTTP_HX_REQUEST="true",
        )

    def test_search_stays_on_its_device_and_does_not_read_it_again(self):
        page = self.client.get(
            f"/biometric/biometric-device-employees/{self.device.pk}/"
        )
        self.assertEqual(self.names(page), ["Vyshnavi", "Sinan"])
        self.assertEqual(self.names(self.search("sinan")), ["Sinan"])
        self.assertEqual(FakeZK.read.call_count, 1)

    def test_unmapped_users_connect_by_badge_or_are_mapped_by_hand(self):
        mine = BiometricEmployees.objects.filter(device_id=self.device)
        employees = {m.user_id: m.employee_id for m in mine}
        mine.delete()
        type(self.employee).objects.filter(pk=employees["1001"].pk).update(
            badge_id="1001"
        )

        page = self.client.get(
            f"/biometric/biometric-device-employees/{self.device.pk}/"
        )
        rows = page.context["employees"]
        self.assertEqual([row.user_id for row in rows], ["1002", "1001"])
        self.assertIsNone(rows[0].employee)
        self.assertEqual(rows[1].employee.pk, employees["1001"].pk)

        url = f"/biometric/map-biometric-users/{self.device.pk}/"
        form = self.client.get(url, {"user_id": "1002"}, HTTP_HX_REQUEST="true")
        self.assertContains(form, 'name="user_id" value="1002"')
        self.client.post(
            url,
            {"user_id": "1002", "employee_id": employees["1002"].pk},
            HTTP_HX_REQUEST="true",
        )
        mapping = mine.get(user_id="1002")
        self.assertEqual((mapping.uid, mapping.employee_id), (2, employees["1002"]))

    def test_quick_filter_splits_mapped_and_unmapped(self):
        BiometricEmployees.objects.filter(
            device_id=self.device, user_id="1002"
        ).delete()
        for status, expected in (
            ("", ["1002", "1001"]),
            ("mapped", ["1001"]),
            ("unmapped", ["1002"]),
        ):
            page = self.client.get(
                "/biometric/search-employee-in-device/",
                {"device": str(self.device.pk), "status": status},
                HTTP_HX_REQUEST="true",
            )
            rows = page.context["employees"]
            self.assertEqual([row.user_id for row in rows], expected)
            self.assertEqual(rows.status_counts, {"all": 2, "mapped": 1, "unmapped": 1})

    def test_add_refuses_duplicates_and_only_its_users_can_be_deleted(self):
        mine = BiometricEmployees.objects.filter(device_id=self.device)
        mapped = mine.get(user_id="1002").employee_id
        add = f"/biometric/add-biometric-user/{self.device.pk}/"
        response = self.client.post(
            add, {"employee_ids": [mapped.pk]}, HTTP_HX_REQUEST="true"
        )
        self.assertContains(response, "already mapped to device user ID 1002")
        self.assertContains(response, 'removeClass("oh-modal--show")')
        self.assertEqual(mine.count(), 2)

        self.client.get(f"/biometric/delete-biometric-user/2/{self.device.pk}/")
        self.assertEqual(mine.count(), 2)

        new = make_employee(
            company=self.acme, email="new@test.horilla", user=make_user("new-one")
        )
        self.client.post(add, {"employee_ids": [new.pk]}, HTTP_HX_REQUEST="true")
        created = mine.get(employee_id=new)
        self.assertTrue(created.added_from_horilla)
        self.client.get(
            f"/biometric/delete-biometric-user/{created.uid}/{self.device.pk}/"
        )
        self.assertEqual(mine.count(), 2)

    def test_add_form_uses_the_employee_picker(self):
        response = self.client.get(
            f"/biometric/add-biometric-user/{self.device.pk}/", HTTP_HX_REQUEST="true"
        )
        self.assertTemplateUsed(response, "horilla_widgets/employee_picker/widget.html")
