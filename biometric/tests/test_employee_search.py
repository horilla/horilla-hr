"""The ZK employee list searches its own device and reads it once per page load."""

from io import BytesIO
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook, load_workbook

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


class DeviceBase(LegacyBase):
    """Two users on a device, each linked to an employee, and the device answered by FakeZK."""

    def setUp(self):
        from base.models import BiometricAttendance

        super().setUp()
        cache.clear()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        FakeZK.read.reset_mock()
        patch = mock.patch("biometric.connections.ZK", FakeZK)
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


class DeviceEmployeeSearchTests(DeviceBase):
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
            f"/biometric/biometric-device-employees/{self.device.pk}/",
            {"group": "none"},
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
                {"device": str(self.device.pk), "status": status, "group": "none"},
                HTTP_HX_REQUEST="true",
            )
            rows = page.context["employees"]
            self.assertEqual([row.user_id for row in rows], expected)
            self.assertEqual(rows.status_counts, {"all": 2, "mapped": 1, "unmapped": 1})

    def grouped(self, **params):
        return self.client.get(
            "/biometric/search-employee-in-device/",
            {"device": str(self.device.pk), **params},
            HTTP_HX_REQUEST="true",
        )

    def test_the_list_is_grouped_by_mapping_status_and_shows_every_group_at_once(self):
        BiometricEmployees.objects.filter(
            device_id=self.device, user_id="1002"
        ).delete()
        page = self.grouped()
        tree = page.context["employees"].tree
        self.assertEqual(
            [(n.label, n.count) for n in tree], [("Mapped", 1), ("Not Mapped", 1)]
        )
        self.assertEqual(
            [row.user_id for row in page.context["employees"]], ["1001", "1002"]
        )
        self.assertContains(page, 'id="bio-node-0"')
        self.assertContains(page, 'id="bio-node-1"')

    def test_groups_nest_and_each_level_can_be_changed_or_removed(self):
        page = self.grouped(group=["status", "fingerprint"])
        mapped = page.context["employees"].tree[0]
        self.assertEqual(
            [(c.path, c.label) for c in mapped.children], [("0-0", "Not Enrolled")]
        )
        self.assertContains(page, 'id="bio-node-0-0"')
        self.assertContains(page, 'name="group" value="fingerprint"')
        flat = self.grouped(group="none")
        self.assertNotContains(flat, 'id="bio-node-0"')
        self.assertEqual(flat.context["employees"].levels, [])

    def test_every_group_is_paged_on_its_own(self):
        with mock.patch("biometric.views.USERS_PER_GROUP", 1):
            first = self.grouped()
            second = self.grouped(page_0="2")
        node = first.context["employees"].tree[0]
        self.assertEqual(
            (node.count, node.list.paginator.num_pages, node.list.number), (2, 2, 1)
        )
        self.assertEqual(second.context["employees"].tree[0].list.number, 2)
        self.assertContains(first, 'name="page_0"')

    def test_a_device_card_has_a_test_connection_button_before_fetch(self):
        from django.template.loader import render_to_string

        html = render_to_string("biometric/actions_html.html", {"device": self.device})
        test_at, fetch_at = html.index("fa-plug"), html.index("Fetch")
        self.assertLess(test_at, fetch_at)
        self.assertIn(reverse("biometric-device-test", args=[self.device.pk]), html)

    def test_the_devices_list_shows_ten_a_page(self):
        from biometric.views import DEVICES_PER_PAGE

        self.assertEqual(DEVICES_PER_PAGE, 10)
        for number in range(12):
            BiometricDevices.objects.create(
                name=f"Extra {number}",
                machine_type="zk",
                machine_ip="192.0.2.151",
                port=14370,
                zk_password=0,
                is_active=True,
                company_id=self.acme,
            )
        page = self.client.get("/biometric/view-biometric-devices/")
        self.assertEqual(len(page.context["devices"]), 10)

    def test_a_badge_matching_user_links_itself_unless_it_was_unlinked_on_purpose(self):
        from biometric.models import BiometricUnlinkedUser
        from biometric.resolve import choices, release

        mine = BiometricEmployees.objects.filter(device_id=self.device)
        people = {m.user_id: m.employee_id for m in mine}
        mine.delete()
        for user_id, employee in people.items():
            type(employee).objects.filter(pk=employee.pk).update(badge_id=user_id)
        url = f"/biometric/biometric-device-employees/{self.device.pk}/"
        self.client.get(url)
        self.assertEqual(set(mine.values_list("user_id", flat=True)), {"1001", "1002"})
        release(
            [self.device],
            choices(
                [
                    {
                        "employee": people["1002"].pk,
                        "device": str(self.device.pk),
                        "user_id": "1002",
                    }
                ]
            ),
        )
        self.assertTrue(
            BiometricUnlinkedUser.objects.filter(
                device_id=self.device, user_id="1002"
            ).exists()
        )
        self.client.get(url)
        self.assertEqual(
            set(mine.values_list("user_id", flat=True)), {"1001"}
        )  # kept unlinked
        BiometricEmployees.objects.create(
            uid=2, user_id="1002", employee_id=people["1002"], device_id=self.device
        )
        self.client.get(url)  # linked by hand since: the mark goes
        self.assertFalse(
            BiometricUnlinkedUser.objects.filter(device_id=self.device).exists()
        )

    def test_the_employee_filter_keeps_the_users_of_the_employees_it_matches(self):
        mine = BiometricEmployees.objects.filter(device_id=self.device)
        type(self.employee).objects.filter(
            pk=mine.get(user_id="1001").employee_id_id
        ).update(badge_id="BADGE-A")
        BiometricEmployees.objects.filter(
            device_id=self.device, user_id="1002"
        ).delete()  # an unmapped user
        page = self.client.get(
            "/biometric/search-employee-in-device/",
            {"device": str(self.device.pk), "name_or_badge": "BADGE-A"},
            HTTP_HX_REQUEST="true",
        )
        rows = page.context["employees"]
        self.assertEqual(
            [row.user_id for row in rows], ["1001"]
        )  # a user with no employee never matches it
        self.assertEqual(rows.filter_count, 1)
        none = self.client.get(
            "/biometric/search-employee-in-device/",
            {"device": str(self.device.pk), "name_or_badge": "nobody-has-this"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(list(none.context["employees"]), [])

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

        self.client.post(f"/biometric/delete-biometric-user/2/{self.device.pk}/")
        self.assertEqual(mine.count(), 2)

        new = make_employee(
            company=self.acme, email="new@test.horilla", user=make_user("new-one")
        )
        self.client.post(add, {"employee_ids": [new.pk]}, HTTP_HX_REQUEST="true")
        created = mine.get(employee_id=new)
        self.assertTrue(created.added_from_horilla)
        self.client.post(
            f"/biometric/delete-biometric-user/{created.uid}/{self.device.pk}/"
        )
        self.assertEqual(mine.count(), 2)

    def test_add_form_uses_the_employee_picker(self):
        response = self.client.get(
            f"/biometric/add-biometric-user/{self.device.pk}/", HTTP_HX_REQUEST="true"
        )
        self.assertTemplateUsed(response, "horilla_widgets/employee_picker/widget.html")


class MapUsersFromExcelTests(DeviceBase):
    """The Actions menu imports the links between device users and employees from an Excel sheet."""

    def setUp(self):
        super().setUp()
        self.mine = BiometricEmployees.objects.filter(device_id=self.device)
        self.people = {m.user_id: m.employee_id for m in self.mine}
        self.mine.delete()
        for user_id, badge in (("1001", "B1"), ("1002", "B2")):
            type(self.employee).objects.filter(pk=self.people[user_id].pk).update(
                badge_id=badge
            )

    def sheet(self, rows, header=("User ID", "Name", "Badge ID")):
        book = Workbook()
        book.active.append(list(header))
        for row in rows:
            book.active.append(row)
        out = BytesIO()
        book.save(out)
        return SimpleUploadedFile("map.xlsx", out.getvalue())

    def upload(self, file):
        return self.client.post(
            f"/biometric/map-users-import/{self.device.pk}/",
            {"file": file},
            HTTP_HX_REQUEST="true",
        )

    def test_the_template_lists_the_unlinked_users_with_an_empty_badge_id(self):
        BiometricEmployees.objects.create(
            uid=2,
            user_id="1002",
            employee_id=self.people["1002"],
            device_id=self.device,
        )
        response = self.client.get(f"/biometric/map-users-template/{self.device.pk}/")
        rows = list(
            load_workbook(BytesIO(response.content)).active.iter_rows(values_only=True)
        )
        self.assertEqual(rows[0], ("User ID", "Name", "Badge ID"))
        self.assertEqual([(r[0], r[2]) for r in rows[1:]], [("1001", None)])

    def test_the_sheet_links_users_by_badge_id_and_says_why_a_row_was_not(self):
        page = self.upload(
            self.sheet(
                [
                    [1001, "", "B1"],  # a number typed into Excel
                    ["1002", "", "NOBODY"],
                    ["7777", "", "B2"],
                    ["1003", "", None],
                ]
            )
        )
        self.assertEqual((page.context["linked"], page.context["empty"]), (1, 1))
        self.assertEqual(
            [number for number, _reason in page.context["refused"]], [3, 4]
        )
        mapping = self.mine.get()
        self.assertEqual(
            (mapping.uid, mapping.user_id, mapping.employee_id),
            (1, "1001", self.people["1001"]),
        )

    def test_an_employee_gets_one_user_of_the_device(self):
        page = self.upload(self.sheet([["1001", "", "B1"], ["1002", "", "B1"]]))
        self.assertEqual(
            (page.context["linked"], page.context["refused"]),
            (1, [(3, "Employee Already Has A User On This Device")]),
        )
        self.assertEqual(self.mine.filter(employee_id=self.people["1001"]).count(), 1)

    def test_a_file_that_is_not_the_template_is_refused(self):
        for file in (
            SimpleUploadedFile("map.xlsx", b"not a sheet"),
            self.sheet([["1001", "", "B1"]], header=("Code", "Name", "Badge")),
        ):
            page = self.upload(file)
            self.assertIn("error", page.context)
        self.assertEqual(self.mine.count(), 0)
        self.assertIn(
            "error",
            self.client.post(
                f"/biometric/map-users-import/{self.device.pk}/",
                {},
                HTTP_HX_REQUEST="true",
            ).context,
        )

    def test_the_actions_menu_offers_the_import(self):
        page = self.client.get(
            f"/biometric/biometric-device-employees/{self.device.pk}/"
        )
        self.assertContains(page, f"/biometric/map-users-import/{self.device.pk}/")


class ResolveUsersTests(DeviceBase):
    """Link Users: employees against devices, one user for an employee on each device."""

    def setUp(self):
        super().setUp()
        self.mine = BiometricEmployees.objects.filter(device_id=self.device)
        self.people = {m.user_id: m.employee_id for m in self.mine}
        self.mine.delete()
        self.other = self.device.__class__.objects.exclude(pk=self.device.pk).get()
        self.url = f"/biometric/map-users-resolve/{self.device.pk}/"
        self.everyone = "/biometric/map-users-resolve/"

    def users(self, *pairs):
        return [
            SimpleNamespace(
                uid=uid,
                user_id=user_id,
                name=name,
                privilege=0,
                password="",
                group_id="",
                card=0,
            )
            for uid, user_id, name in pairs
        ]

    def device_users(self, *pairs):
        return mock.patch.object(
            FakeZK, "read", mock.Mock(side_effect=lambda: self.users(*pairs))
        )

    def payload(self, url=None):
        page = self.client.get(
            url or self.everyone, {"load": "1"}, HTTP_HX_REQUEST="true"
        )
        return page, page.context["payload"]

    def test_the_page_opens_with_a_progress_bar_and_reads_the_devices_next(self):
        with self.device_users((1, "1001", "")):
            shell = self.client.get(
                self.everyone,
                {"linked": "2"},
                HTTP_HX_REQUEST="true",
                HTTP_HX_TARGET="BiometricDeviceFormTarget",
            )
        self.assertTemplateUsed(shell, "biometric/resolve_map_zk_users_loading.html")
        self.assertEqual(FakeZK.read.call_count, 0)  # nothing is read from a device yet
        self.assertContains(shell, f'hx-get="{self.everyone}?linked=2&amp;load=1"')
        self.assertContains(shell, 'hx-target="#BiometricDeviceFormTarget"')

    def row(self, payload, employee):
        return next(r for r in payload["employees"] if r["id"] == employee.pk)

    def link(self, links, url=None, unlinks=()):
        import json as jsonlib

        return self.client.post(
            url or self.everyone,
            jsonlib.dumps({"links": links, "unlinks": list(unlinks)}),
            content_type="application/json",
            HTTP_HX_REQUEST="true",
        )

    def test_an_employee_linked_on_the_device_is_not_offered_a_second_user(self):
        BiometricEmployees.objects.create(
            uid=1,
            user_id="1001",
            employee_id=self.people["1001"],
            device_id=self.device,
        )
        form = self.client.get(
            f"/biometric/map-biometric-users/{self.device.pk}/",
            {"user_id": "1002"},
            HTTP_HX_REQUEST="true",
        )
        self.assertNotContains(form, f'value="{self.people["1001"].pk}"')

    def test_the_grid_has_a_column_per_device_and_a_row_per_active_employee(self):
        with self.device_users((1, "1001", ""), (2, "1002", "")):
            page, payload = self.payload()
        self.assertEqual(
            {d["id"] for d in payload["devices"]},
            {str(self.device.pk), str(self.other.pk)},
        )
        self.assertTrue(
            {p.pk for p in self.people.values()}
            <= {r["id"] for r in payload["employees"]}
        )
        self.assertContains(page, 'id="rzData"')

    def test_users_are_suggested_by_badge_then_the_same_user_id_elsewhere_then_the_name(
        self,
    ):
        vyshnavi = self.people["1001"]
        sinan_out = type(vyshnavi).objects.get(email="SinanOut@test.horilla")
        type(vyshnavi).objects.filter(pk=self.people["1002"].pk).update(badge_id="1003")
        here = str(self.device.pk)
        with self.device_users(
            (1, "1001", "Someone"),
            (2, "1002", vyshnavi.get_full_name()),
            (3, "1003", "Nobody"),
        ):
            _page, payload = self.payload()
        self.assertEqual(
            self.row(payload, sinan_out)["sug"][here][:2], ["1001", "user_id"]
        )  # linked to them on the Out device
        self.assertIn("Out", self.row(payload, sinan_out)["sug"][here][2])
        self.assertEqual(self.row(payload, vyshnavi)["sug"][here][:2], ["1002", "name"])
        self.assertEqual(
            self.row(payload, self.people["1002"])["sug"][here][:2], ["1003", "badge"]
        )

    def test_a_user_that_more_than_one_employee_could_be_is_not_guessed(self):
        with self.device_users((3, "1003", "Sinan")):  # two employees are called Sinan
            _page, payload = self.payload(self.url)
        self.assertTrue(all(not r["sug"] for r in payload["employees"]))

    def test_what_is_linked_already_shows_in_its_cell_and_is_not_offered_again(self):
        BiometricEmployees.objects.create(
            uid=1,
            user_id="1001",
            employee_id=self.people["1001"],
            device_id=self.device,
        )
        with self.device_users((1, "1001", "A"), (2, "1002", "B")):
            _page, payload = self.payload(self.url)
        self.assertEqual(
            self.row(payload, self.people["1001"])["links"][str(self.device.pk)],
            [["1001", "A"]],
        )
        self.assertEqual(payload["devices"][0]["users"], [["1002", "B"]])
        self.assertEqual(
            payload["devices"][0]["taken"],
            [["1001", "A", self.people["1001"].get_full_name()]],
        )

    def test_the_chosen_users_are_linked_and_what_cannot_be_is_left_out(self):
        here = str(self.device.pk)
        inactive = self.people["1002"]
        type(inactive).objects.filter(pk=inactive.pk).update(is_active=False)
        with self.device_users((1, "1001", ""), (2, "1002", ""), (3, "1003", "")):
            done = self.link(
                [
                    {
                        "employee": self.people["1001"].pk,
                        "device": here,
                        "user_id": "1001",
                    },
                    {
                        "employee": self.people["1001"].pk,
                        "device": here,
                        "user_id": "1003",
                    },  # a second user, same person
                    {
                        "employee": self.people["1001"].pk,
                        "device": here,
                        "user_id": "1001",
                    },  # twice
                    {
                        "employee": self.people["1001"].pk,
                        "device": here,
                        "user_id": "9999",
                    },  # not on the device
                    {
                        "employee": inactive.pk,
                        "device": here,
                        "user_id": "1002",
                    },  # not active
                    {
                        "employee": self.people["1001"].pk,
                        "device": "not-a-device",
                        "user_id": "1002",
                    },
                ]
            )
        self.assertEqual(
            done.json(), {"linked": 1, "unlinked": 0, "left_out": 5}
        )  # an employee has one user on a device
        self.assertEqual(
            list(
                self.mine.filter(employee_id=self.people["1001"]).values_list(
                    "user_id", "uid"
                )
            ),
            [("1001", 1)],
        )

    def test_an_employee_with_a_user_on_the_device_is_not_suggested_another_but_a_lost_one_is_replaced(
        self,
    ):
        mapping = BiometricEmployees.objects.create(
            uid=1,
            user_id="1001",
            employee_id=self.people["1001"],
            device_id=self.device,
        )
        type(mapping.employee_id).objects.filter(pk=mapping.employee_id.pk).update(
            badge_id="1003"
        )
        with self.device_users((1, "1001", ""), (3, "1003", "")):
            _page, payload = self.payload(self.url)
        self.assertEqual(self.row(payload, self.people["1001"])["sug"], {})
        cache.clear()  # the device users are kept for a few minutes
        with self.device_users((3, "1003", "")):  # 1001 is gone from the device
            _page, payload = self.payload(self.url)
        self.assertEqual(
            self.row(payload, self.people["1001"])["sug"][str(self.device.pk)][0],
            "1003",
        )

    def test_a_user_linked_in_the_meantime_is_not_linked_again(self):
        BiometricEmployees.objects.create(
            uid=2,
            user_id="1002",
            employee_id=self.people["1002"],
            device_id=self.device,
        )
        with self.device_users((2, "1002", "")):
            done = self.link(
                [
                    {
                        "employee": self.people["1001"].pk,
                        "device": str(self.device.pk),
                        "user_id": "1002",
                    }
                ]
            )
        self.assertEqual(done.json()["linked"], 0)

    def test_a_user_can_be_moved_to_another_employee_by_unlinking_it_first(self):
        BiometricEmployees.objects.create(
            uid=1,
            user_id="1001",
            employee_id=self.people["1001"],
            device_id=self.device,
        )
        here = str(self.device.pk)
        with self.device_users((1, "1001", "A")):
            done = self.link(
                [
                    {
                        "employee": self.people["1002"].pk,
                        "device": here,
                        "user_id": "1001",
                    }
                ],
                unlinks=[
                    {
                        "employee": self.people["1001"].pk,
                        "device": here,
                        "user_id": "1001",
                    }
                ],
            )
        self.assertEqual(done.json(), {"linked": 1, "unlinked": 1, "left_out": 0})
        self.assertEqual(
            list(self.mine.values_list("employee_id", "user_id")),
            [(self.people["1002"].pk, "1001")],
        )

    def test_an_employee_without_a_last_name_is_not_named_none(self):
        person = self.people["1002"]
        type(person).objects.filter(pk=person.pk).update(employee_last_name=None)
        with self.device_users((1, "1001", "A")):
            _page, payload = self.payload(self.url)
        self.assertTrue(all("None" not in r["name"] for r in payload["employees"]))
        self.assertTrue(payload["can_unlink"])

    def test_the_actions_menus_offer_resolve_users(self):
        page = self.client.get(
            f"/biometric/biometric-device-employees/{self.device.pk}/"
        )
        self.assertContains(page, self.url)
        bar = self.client.get(reverse("biometric-navbar"), HTTP_HX_REQUEST="true")
        self.assertContains(bar, "/biometric/map-users-resolve/")

    def one(self, person, user_id="1001"):
        return {
            "employee": self.people[person].pk,
            "device": str(self.device.pk),
            "user_id": user_id,
        }

    def linked_to(self, person, user_id="1001"):
        return BiometricEmployees.objects.create(
            uid=1,
            user_id=user_id,
            employee_id=self.people[person],
            device_id=self.device,
        )

    def test_a_link_is_kept_when_the_device_cannot_be_read(self):
        self.linked_to("1001")
        cache.clear()
        broken = mock.patch.object(FakeZK, "read", mock.Mock(side_effect=OSError))
        with broken:
            done = self.link([self.one("1002")], unlinks=[self.one("1001")])
        self.assertEqual(done.json(), {"linked": 0, "unlinked": 0, "left_out": 1})
        self.assertEqual(self.mine.get().employee_id, self.people["1001"])

    def test_something_else_than_the_choices_of_the_page_is_refused(self):
        with self.device_users((1, "1001", "")):
            for links in ("x", {"a": 1}, ["x", None, 3], [{"employee": "²"}]):
                with self.subTest(links=links):
                    done = self.link(links)
                    self.assertEqual(
                        (done.status_code, done.json()["linked"]), (200, 0)
                    )
            for body in ("[]", "{", '"x"'):
                with self.subTest(body=body):
                    answer = self.client.post(
                        self.url,
                        body,
                        content_type="application/json",
                        HTTP_HX_REQUEST="true",
                    )
                    self.assertEqual(answer.status_code, 400)

    def sheet(self, *rows):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        data = BytesIO()
        book.save(data)
        return SimpleUploadedFile("users.xlsx", data.getvalue())

    def send(self, upload):
        return self.client.post(
            f"/biometric/map-users-import/{self.device.pk}/",
            {"file": upload},
            HTTP_HX_REQUEST="true",
        )

    def test_a_name_on_the_device_is_no_formula_in_the_template(self):
        with self.device_users((1, "=1+1", "=HYPERLINK(1)"), (2, "1002", "B")):
            page = self.client.get(f"/biometric/map-users-template/{self.device.pk}/")
            cells = list(load_workbook(BytesIO(page.content)).active.iter_rows())
            self.assertNotIn("f", [cell.data_type for row in cells for cell in row])
            person = self.people["1001"]
            type(person).objects.filter(pk=person.pk).update(badge_id="B-1")
            written = [[cell.value for cell in row] for row in cells]
            written[1][2] = "B-1"
            done = self.send(self.sheet(*written))
        self.assertEqual(done.context["linked"], 1)
        self.assertEqual(self.mine.get().user_id, "=1+1")

    def test_the_sheet_has_the_limits_of_the_other_imports(self):
        with self.device_users((1, "1001", "")), self.settings(
            HORILLA_MAX_SHEET_ROWS=2
        ):
            done = self.send(self.sheet(["User ID", "Badge ID"], *[["1001", "X"]] * 5))
        self.assertTrue(done.context["error"])
        self.assertFalse(self.mine.exists())
        for content in (b"PK\x03\x04broken", b"User ID,Badge ID"):
            done = self.send(SimpleUploadedFile("users.xlsx", content))
            self.assertTrue(done.context["error"])

    def test_job_titles_are_read_with_the_users(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from base.models import Department, JobPosition

        def queries():
            with CaptureQueriesContext(connection) as found:
                self.client.get(
                    "/biometric/search-employee-in-device/",
                    {"device": str(self.device.pk), "group": "job_position"},
                    HTTP_HX_REQUEST="true",
                )
            return len(found)

        for person in self.people.values():
            info = person.employee_work_info
            info.department_id = Department.objects.create(department=f"D{person.pk}")
            info.job_position_id = JobPosition.objects.create(
                job_position=f"J{person.pk}", department_id=info.department_id
            )
            info.save()
        self.linked_to("1001")
        with self.device_users((1, "1001", ""), (2, "1002", "")):
            queries()  # fills the caches
            one = queries()
            self.linked_to("1002", "1002")
            two = queries()
        self.assertLessEqual(two - one, 1)

    def as_user_with(self, *codenames):
        from django.contrib.auth.models import Permission

        user = make_user("link-user")
        make_employee(company=self.acme, email="linkuser@test.horilla", user=user)
        user.user_permissions.set(Permission.objects.filter(codename__in=codenames))
        self.client.force_login(type(user).objects.get(pk=user.pk))
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()

    def test_linking_needs_its_permission(self):
        self.linked_to("1001")
        self.as_user_with("view_biometricdevices", "view_biometricemployees")
        with self.device_users((1, "1001", ""), (2, "1002", "")):
            self.link([self.one("1002", "1002")], unlinks=[self.one("1001")])
            self.send(self.sheet(["User ID", "Badge ID"], ["1002", "B"]))
            page = self.client.get(f"/biometric/map-users-template/{self.device.pk}/")
        self.assertNotIn("attachment", page.get("Content-Disposition", ""))
        self.assertEqual(self.mine.get().employee_id, self.people["1001"])

    def test_unlinking_needs_the_delete_permission(self):
        self.linked_to("1001")
        self.as_user_with("add_biometricemployees")
        with self.device_users((1, "1001", ""), (2, "1002", "")):
            done = self.link(
                [self.one("1002", "1002")],
                url=self.url,
                unlinks=[self.one("1001")],
            )
            _page, payload = self.payload(self.url)
        self.assertEqual(done.json(), {"linked": 1, "unlinked": 0, "left_out": 0})
        self.assertFalse(payload["can_unlink"])
        self.assertTrue(self.mine.filter(user_id="1001").exists())
