"""Assets: who decides on a request or a return, once, and on the right asset."""

import datetime

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient

from asset.models import Asset, AssetAssignment, AssetCategory, AssetRequest
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


class AssetCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.category = AssetCategory.objects.create(asset_category_name="Laptops")
        # Numbers of assets and of assignments must not run in step.
        cls.spare = [cls.asset(f"Spare {n}") for n in range(3)]

    @classmethod
    def asset(cls, name, quantity=1):
        return Asset.objects.create(
            asset_name=name,
            asset_tracking_id=name.replace(" ", "-"),
            asset_purchase_date=TODAY,
            asset_purchase_cost=10,
            asset_category_id=cls.category,
            quantity=quantity,
        )

    def ask(self, person):
        return AssetRequest.objects.create(
            requested_employee_id=person, asset_category_id=self.category
        )

    def give(self, asset, person):
        """The asset in the hands of ``person``, as an allocation leaves it."""
        item = asset.asset_items.filter(status="Available").first()
        given = AssetAssignment.objects.create(
            asset_id=asset,
            asset_item_id=item,
            assigned_to_employee_id=person,
            assigned_by_employee_id=self.superuser,
        )
        item.status = "In use"
        item.save()
        return given

    def status(self, asset):
        return Asset.objects.get(pk=asset.pk).asset_status

    def request_status(self, request):
        return AssetRequest.objects.get(pk=request.pk).asset_request_status

    def api(self, persona):
        client = APIClient()
        client.force_authenticate(user=self.users[persona])
        return client

    @staticmethod
    def photo(name="photo.png"):
        # The smallest valid picture.
        return SimpleUploadedFile(
            name,
            bytes.fromhex(
                "89504e470d0a1a0a0000000d4948445200000001000000010804000000b51c0c02"
                "0000000b4944415478da6364f80f00010501012718e3660000000049454e44ae426082"
            ),
            content_type="image/png",
        )


class ReturnTests(AssetCase):
    def api_return(self, persona, given, status="Healthy"):
        return self.api(persona).put(
            f"/api/asset/asset-return/{given.pk}",
            {
                "return_status": status,
                "return_condition": "fine",
                "image": self.photo(),
            },
            format="multipart",
        )

    def web_return(self, persona, given, status="Healthy"):
        return self.client_as(persona).post(
            reverse("asset-allocate-return", args=[given.pk]),
            {
                "return_status": status,
                "return_condition": "fine",
                "return_date": TODAY,
                "return_images": self.photo(),
            },
            **self.HTMX,
        )

    def test_the_api_changes_the_asset_of_the_assignment(self):
        for status, expected in (
            ("Healthy", "Available"),
            ("Major damage", "Not-Available"),
        ):
            with self.subTest(status):
                laptop = self.asset(f"Laptop {status}")
                given = self.give(laptop, self.report)
                self.assertNotEqual(given.pk, laptop.pk)
                self.assertEqual(self.status(laptop), "In use")
                self.assertEqual(
                    self.api_return("hr_manager", given, status).status_code, 200
                )
                self.assertEqual(self.status(laptop), expected)
                given.refresh_from_db()
                self.assertEqual(given.return_status, status)
                self.assertIsNotNone(given.return_date)

    def test_the_api_leaves_the_asset_with_the_same_number_alone(self):
        laptop = self.asset("Laptop")
        given = self.give(laptop, self.report)
        namesake = Asset.objects.filter(pk=given.pk).first()
        if namesake is None:
            namesake = Asset(
                pk=given.pk,
                asset_name="Namesake",
                asset_tracking_id="Namesake",
                asset_purchase_date=TODAY,
                asset_purchase_cost=10,
                asset_category_id=self.category,
            )
            namesake.save(force_insert=True)
        self.assertNotEqual(namesake.pk, laptop.pk)
        self.assertEqual(self.status(namesake), "Available")
        self.assertEqual(
            self.api_return("hr_manager", given, "Major damage").status_code, 200
        )
        self.assertEqual(self.status(namesake), "Available")

    def test_an_asset_is_returned_once(self):
        for send in (self.api_return, self.web_return):
            with self.subTest(send.__name__):
                pool = self.asset(f"Pool {send.__name__}", quantity=3)
                given = self.give(pool, self.report)
                send("hr_manager", given, "Major damage")
                pool.refresh_from_db()
                self.assertEqual(pool.quantity, 2)
                send("hr_manager", given, "Major damage")
                pool.refresh_from_db()
                self.assertEqual(pool.quantity, 2)
                send("hr_manager", given, "Healthy")
                given.refresh_from_db()
                self.assertEqual(given.return_status, "Major damage")

    def test_the_holder_does_not_take_the_own_return(self):
        for send in (self.api_return, self.web_return):
            with self.subTest(send.__name__):
                mine = self.give(self.asset(f"Mine {send.__name__}"), self.hr)
                send("hr_manager", mine)
                mine.refresh_from_db()
                self.assertIsNone(mine.return_date)
                send("superuser", mine)
                mine.refresh_from_db()
                self.assertEqual(mine.return_date, TODAY)

    def test_the_own_return_is_not_entered_through_the_record(self):
        mine = self.give(self.asset("Mine"), self.hr)
        url = f"/api/asset/asset-allocations/{mine.pk}"
        data = {
            "asset_id": mine.asset_id_id,
            "assigned_to_employee_id": self.hr.pk,
            "assigned_by_employee_id": self.superuser.pk,
            "return_date": TODAY.isoformat(),
            "return_status": "Healthy",
        }
        self.assertEqual(
            self.api("hr_manager").put(url, data, format="json").status_code, 403
        )
        mine.refresh_from_db()
        self.assertIsNone(mine.return_date)

    def test_the_holder_still_asks_for_the_return(self):
        given = self.give(self.asset("Held"), self.employee)
        answer = self.api("employee").put(f"/api/asset/asset-return/{given.pk}")
        self.assertEqual(answer.status_code, 200)
        given.refresh_from_db()
        self.assertTrue(given.return_request)
        self.assertIsNone(given.return_date)

    def test_the_profile_page_returns_the_asset_it_shows(self):
        laptop = self.asset("Profile laptop")
        given = self.give(laptop, self.report)
        self.assertNotEqual(given.pk, laptop.pk)
        self.client_as("hr_manager").post(
            reverse("allocation-return-asset", args=[laptop.pk]),
            {
                "return_status": "Healthy",
                "return_condition": "fine",
                "return_date": TODAY,
                "return_images": self.photo(),
            },
            **self.HTMX,
        )
        given.refresh_from_db()
        self.assertEqual(given.return_date, TODAY)
        self.assertEqual(self.status(laptop), "Available")


class RequestTests(AssetCase):
    def api_approve(self, persona, asked, asset):
        return self.api(persona).put(
            f"/api/asset/asset-approve/{asked.pk}",
            {"asset_id": asset.pk},
            format="json",
        )

    def page_approve(self, persona, asked, asset, to=None, url="asset-request-approve"):
        return self.client_as(persona).post(
            reverse(url, args=[asked.pk]),
            {
                "asset_id": asset.pk,
                "assigned_to_employee_id": (to or asked.requested_employee_id).pk,
                "assigned_by_employee_id": self.superuser.pk,
            },
            **self.HTMX,
        )

    def form_approve(self, persona, asked, asset, to=None):
        return self.page_approve(
            persona, asked, asset, to, url="asset-request-approve-form"
        )

    def api_reject(self, persona, asked):
        return self.api(persona).put(f"/api/asset/asset-reject/{asked.pk}")

    def page_reject(self, persona, asked):
        return self.client_as(persona).post(
            reverse("asset-request-reject", args=[asked.pk])
        )

    @property
    def approvals(self):
        return (self.api_approve, self.page_approve, self.form_approve)

    def given(self, person):
        return AssetAssignment.objects.filter(assigned_to_employee_id=person)

    def test_nobody_approves_the_own_request(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                asset = self.asset(f"For {approve.__name__}")
                asked = self.ask(self.hr)
                approve("hr_manager", asked, asset)
                self.assertEqual(self.request_status(asked), "Requested")
                self.assertFalse(self.given(self.hr).exists())
                self.assertEqual(self.status(asset), "Available")

    def test_a_second_person_approves_it(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                asset = self.asset(f"For {approve.__name__}")
                asked = self.ask(self.report)
                approve("hr_manager", asked, asset)
                self.assertEqual(self.request_status(asked), "Approved")
                given = self.given(self.report).get(asset_id=asset)
                self.assertEqual(given.asset_item_id.status, "In use")
                self.assertEqual(self.status(asset), "In use")

    def test_a_superuser_decides_on_the_own_request_and_it_is_recorded(self):
        from auditlog.models import LogEntry

        asked = self.ask(self.superuser)
        self.form_approve("superuser", asked, self.asset("Own"))
        self.assertEqual(self.request_status(asked), "Approved")
        notes = [
            entry.changes_dict
            for entry in LogEntry.objects.get_for_object(asked)
            if "Decision on the own request" in entry.changes_dict
        ]
        self.assertEqual(len(notes), 1)

    def test_the_asset_goes_to_the_person_who_asked(self):
        asset = self.asset("For the report")
        asked = self.ask(self.report)
        self.form_approve("hr_manager", asked, asset, to=self.colleague)
        self.assertFalse(self.given(self.colleague).exists())
        self.assertEqual(self.given(self.report).count(), 1)

    def test_one_approval_gives_one_asset(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                asked = self.ask(self.colleague)
                before = self.given(self.colleague).count()
                approve("hr_manager", asked, self.asset(f"A {approve.__name__}"))
                approve("hr_manager", asked, self.asset(f"B {approve.__name__}"))
                self.assertEqual(self.given(self.colleague).count(), before + 1)

    def test_the_last_unit_is_given_once(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                asset = self.asset(f"Last {approve.__name__}")
                first, second = self.ask(self.report), self.ask(self.colleague)
                approve("hr_manager", first, asset)
                approve("hr_manager", second, asset)
                self.assertEqual(
                    AssetAssignment.objects.filter(asset_id=asset).count(), 1
                )
                self.assertEqual(self.request_status(second), "Requested")

    def test_nobody_rejects_the_own_request_and_a_decided_one_stays(self):
        for reject in (self.api_reject, self.page_reject):
            with self.subTest(reject.__name__):
                mine = self.ask(self.hr)
                reject("hr_manager", mine)
                self.assertEqual(self.request_status(mine), "Requested")
                asked = self.ask(self.report)
                self.api_approve(
                    "hr_manager", asked, self.asset(f"Kept {reject.__name__}")
                )
                reject("hr_manager", asked)
                self.assertEqual(self.request_status(asked), "Approved")
                waiting = self.ask(self.report)
                reject("hr_manager", waiting)
                self.assertEqual(self.request_status(waiting), "Rejected")

    def test_a_stale_copy_does_not_decide_again(self):
        from asset import decisions

        asked = self.ask(self.report)
        copies = [AssetRequest.objects.get(pk=asked.pk) for _n in range(2)]
        decisions.reject_request(self.hr_user, copies[0])
        with self.assertRaises(decisions.Refused):
            decisions.approve_request(self.hr_user, copies[1], self.asset("Stale"))
        self.assertEqual(self.request_status(asked), "Rejected")
        self.assertFalse(self.given(self.report).exists())

    def test_an_approved_request_is_not_changed_any_more(self):
        other = AssetCategory.objects.create(asset_category_name="Cars")
        asked = self.ask(self.employee)
        data = {
            "requested_employee_id": self.employee.pk,
            "asset_category_id": other.pk,
            "description": "changed",
        }
        url = reverse("asset-request-update", args=[asked.pk])
        for state, expected in (("Requested", other), ("Approved", self.category)):
            AssetRequest.objects.filter(pk=asked.pk).update(
                asset_request_status=state, asset_category_id=self.category
            )
            self.client_as("employee").post(url, data, **self.HTMX)
            asked.refresh_from_db()
            self.assertEqual(asked.asset_category_id, expected, state)

    def test_the_buttons_follow_the_rule(self):
        mine, asked = self.ask(self.hr), self.ask(self.report)
        page = self.client_as("hr_manager").get(
            reverse("list-asset-request"), **self.HTMX
        )
        body = page.content.decode()
        self.assertNotIn(reverse("asset-request-reject", args=[mine.pk]), body)
        self.assertIn(reverse("asset-request-reject", args=[asked.pk]), body)

    def test_a_direct_allocation_takes_a_free_unit(self):
        asset = self.asset("Direct")
        url = reverse("asset-allocate-creation")
        data = {
            "asset_id": asset.pk,
            "assigned_to_employee_id": self.report.pk,
            "assigned_by_employee_id": self.hr.pk,
        }
        for _attempt in range(2):
            self.client_as("hr_manager").post(url, data, **self.HTMX)
        self.assertEqual(AssetAssignment.objects.filter(asset_id=asset).count(), 1)
        self.assertEqual(self.status(asset), "In use")
