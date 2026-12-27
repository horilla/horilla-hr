"""Assets: who sees which asset records, and what the request form accepts.

A person sees the assets and requests of themselves and of the people who
report to them; the stock itself (value, status, lots) belongs to the view
permission. Every refusal has a control.
"""

import datetime

from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from asset.forms import AssetRequestForm
from asset.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetItem,
    AssetLot,
    AssetRequest,
    AssetServiceRequest,
)
from base.models import Department
from employee.models import EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


class AssetCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.department = Department.objects.create(department="Shared Dept")
        cls.department.company_id.add(cls.company_a)
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.report, cls.colleague]
        ).update(department_id=cls.department)
        cls.category = AssetCategory.objects.create(
            asset_category_name="Laptops", asset_category_description="secret supplier"
        )
        cls.lot = AssetLot.objects.create(lot_number="LOT-SECRET")
        cls.assets, cls.given, cls.asked = {}, {}, {}
        for person in (cls.report, cls.colleague):
            name = person.employee_first_name
            asset = Asset.objects.create(
                asset_name=f"Laptop of {name}",
                asset_tracking_id=f"TRACK-{name}",
                asset_purchase_date=TODAY - datetime.timedelta(days=30),
                asset_purchase_cost=1234,
                asset_category_id=cls.category,
                asset_status="In use",
                expiry_date=TODAY + datetime.timedelta(days=5),
            )
            cls.assets[person.pk] = asset
            cls.given[person.pk] = AssetAssignment.objects.create(
                asset_id=asset,
                assigned_to_employee_id=person,
                assigned_by_employee_id=cls.hr,
            )
            cls.asked[person.pk] = AssetRequest.objects.create(
                requested_employee_id=person, asset_category_id=cls.category
            )
            AssetServiceRequest.objects.create(
                assignment_id=cls.given[person.pk],
                requested_employee_id=person,
                issue_description="broken",
            )

        # The items made with an asset set its status; here both are in use.
        Asset.objects.update(asset_status="In use")

    def api(self, persona):
        client = APIClient()
        client.force_authenticate(user=self.users[persona])
        return client

    def page(self, persona, url, **params):
        return self.client_as(persona).get(url, params, **self.HTMX)

    def grant(self, persona, *codenames):
        self.users[persona].user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="asset", codename__in=codenames
            )
        )


class AssetDashboardTests(AssetCase):
    url = "/asset/dashboard/api/"

    def data(self, persona, name):
        response = self.client_as(persona).get(f"{self.url}{name}/")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_the_stock_needs_the_asset_permission(self):
        for persona in ("employee", "manager_of_one"):
            kpi = self.data(persona, "kpi")
            for key in (
                "total_assets",
                "in_use",
                "available",
                "not_available",
                "expiring_soon",
            ):
                self.assertEqual(kpi[key], 0, (persona, key))
            statuses = self.data(persona, "status")["statuses"]
            self.assertEqual([row["count"] for row in statuses], [0, 0, 0])
            self.assertEqual(self.data(persona, "category")["categories"], [])
            self.assertEqual(self.data(persona, "value")["categories"], [])
            self.assertEqual(self.data(persona, "expiring")["assets"], [])
            self.assertEqual(self.data(persona, "age")["brackets"], [])

    def test_hr_sees_the_stock(self):
        kpi = self.data("hr_manager", "kpi")
        self.assertEqual((kpi["total_assets"], kpi["in_use"]), (2, 2))
        self.assertEqual(kpi["expiring_soon"], 2)
        value = self.data("hr_manager", "value")["categories"][0]["value"]
        self.assertEqual(value, 2468)
        self.assertEqual(
            self.data("hr_manager", "category")["categories"][0]["total"], 2
        )
        self.assertEqual(self.data("hr_manager", "expiring")["total"], 2)
        self.assertEqual(self.data("hr_manager", "age")["brackets"][0]["count"], 2)

    def counts(self, persona):
        kpi = self.data(persona, "kpi")
        requested = self.data(persona, "requests")["statuses"][0]["count"]
        given = self.data(persona, "allocations")
        departments = self.data(persona, "department")["departments"]
        return (
            kpi["pending_requests"],
            kpi["service_requests"],
            requested,
            given["total"],
            len(given["allocations"]),
            sum(row["count"] for row in departments),
        )

    def test_requests_and_allocations_follow_the_people_in_scope(self):
        self.assertEqual(self.counts("employee"), (0,) * 6)
        self.assertEqual(self.counts("colleague"), (1,) * 6)
        self.assertEqual(self.counts("manager_of_one"), (1,) * 6)
        self.assertEqual(self.counts("hr_manager"), (2,) * 6)
        name = self.data("manager_of_one", "allocations")["allocations"][0]["employee"]
        self.assertIn("Report", name)


class AllocationListTests(AssetCase):
    def test_the_shared_parent_list_is_limited(self):
        def people(persona):
            rows = self.page(persona, "/asset/list-asset-request-allocation/").context
            return {row.assigned_to_employee_id_id for row in rows["queryset"]}

        report, colleague = self.report.pk, self.colleague.pk
        self.assertEqual(people("employee"), set())
        self.assertEqual(people("colleague"), {colleague})
        self.assertEqual(people("manager_of_one"), {report})
        self.assertEqual(people("hr_manager"), {report, colleague})


class AssetRequestFormTests(AssetCase):
    def send(self, persona, url="/asset/asset-request-creation/", **data):
        data.setdefault("requested_employee_id", self.users[persona].employee_get.pk)
        data.setdefault("asset_category_id", self.category.pk)
        data.setdefault("description", "needed")
        return self.client_as(persona).post(url, data, **self.HTMX)

    def test_the_form_has_only_what_a_person_asks_for(self):
        self.assertEqual(
            list(AssetRequestForm.base_fields),
            ["requested_employee_id", "asset_category_id", "description"],
        )

    def test_a_new_request_is_always_waiting(self):
        self.send("employee", asset_request_status="Approved")
        row = AssetRequest.objects.get(requested_employee_id=self.employee)
        self.assertEqual(row.asset_request_status, "Requested")
        self.assertEqual(row.description, "needed")

    def test_an_edit_keeps_the_status_and_the_decision_of_the_office(self):
        row = self.asked[self.colleague.pk]
        url = f"/asset/asset-request-update/{row.pk}/"
        self.send("colleague", url, asset_request_status="Approved", description="new")
        row.refresh_from_db()
        self.assertEqual(row.asset_request_status, "Requested")
        self.assertEqual(row.description, "new")
        AssetRequest.objects.filter(pk=row.pk).update(asset_request_status="Rejected")
        self.send("hr_manager", url, requested_employee_id=self.colleague.pk)
        row.refresh_from_db()
        self.assertEqual(row.asset_request_status, "Rejected")

    def test_the_form_names_only_people_it_offers(self):
        def offered(persona, employee):
            url = "/asset/asset-request-creation/"
            form = self.page(persona, url, pk=employee.pk).context["form"]
            return set(
                form.fields["requested_employee_id"].queryset.values_list(
                    "pk", flat=True
                )
            )

        self.assertNotIn(self.colleague.pk, offered("employee", self.colleague))
        self.assertEqual(offered("hr_manager", self.colleague), {self.colleague.pk})
        self.assertEqual(offered("employee", self.employee), {self.employee.pk})


class AssetApiReadTests(AssetCase):
    def get(self, persona, path, prefix="/api/"):
        return self.api(persona).get(f"{prefix}asset/{path}")

    def test_everybody_gets_the_name_of_a_category_for_the_request_form(self):
        row = self.get("employee", "asset-categories/").json()["results"][0]
        self.assertEqual(
            row, {"id": self.category.pk, "asset_category_name": "Laptops"}
        )
        detail = self.get("employee", f"asset-categories/{self.category.pk}").json()
        self.assertEqual(set(detail), {"id", "asset_category_name"})
        full = self.get("hr_manager", "asset-categories/").json()["results"][0]
        self.assertEqual(full["asset_category_description"], "secret supplier")
        self.assertEqual(full["asset_count"], 2)

    def test_assets_and_lots_need_the_view_permission(self):
        asset = self.assets[self.colleague.pk]
        for path in (
            "assets/",
            f"assets/{asset.pk}",
            "asset-lots/",
            f"asset-lots/{self.lot.pk}",
        ):
            for persona in ("employee", "manager_of_one"):
                self.assertEqual(self.get(persona, path).status_code, 403, path)
            self.assertEqual(self.get("employee", path, "/api/v1/").status_code, 403)
            self.assertEqual(self.get("hr_manager", path).status_code, 200, path)

    def test_whoever_hands_out_assets_picks_from_the_list(self):
        self.grant("employee", "add_assetassignment")
        self.assertEqual(self.get("employee", "assets/").status_code, 200)
        asset = self.assets[self.colleague.pk]
        self.assertEqual(self.get("employee", f"assets/{asset.pk}").status_code, 403)

    def test_allocations_follow_the_people_in_scope(self):
        def seen(persona):
            rows = self.get(persona, "asset-allocations/").json()["results"]
            return {row["allocated_user"]["id"] for row in rows}

        def status(persona, employee):
            path = f"asset-allocations/{self.given[employee.pk].pk}"
            return self.get(persona, path).status_code

        report, colleague = self.report.pk, self.colleague.pk
        self.assertEqual(seen("employee"), set())
        self.assertEqual(seen("colleague"), {colleague})
        self.assertEqual(seen("manager_of_one"), {report})
        self.assertEqual(seen("hr_manager"), {report, colleague})
        self.assertEqual(status("employee", self.colleague), 404)
        self.assertEqual(status("manager_of_one", self.colleague), 404)
        self.assertEqual(status("colleague", self.colleague), 200)
        self.assertEqual(status("manager_of_one", self.report), 200)
        self.assertEqual(status("hr_manager", self.colleague), 200)


class AssetReturnApiTests(AssetCase):
    def ask(self, persona, employee, prefix="/api/"):
        given = self.given[employee.pk]
        url = f"{prefix}asset/asset-return/{given.pk}"
        status = self.api(persona).put(url, {}, format="json").status_code
        given.refresh_from_db()
        return status, given.return_request

    def test_only_the_holder_or_their_manager_asks_for_a_return(self):
        self.assertEqual(self.ask("employee", self.colleague), (403, False))
        self.assertEqual(self.ask("employee", self.colleague, "/api/v1/"), (403, False))
        self.assertEqual(self.ask("manager_of_one", self.colleague), (403, False))
        self.assertEqual(self.ask("colleague", self.colleague), (200, True))
        self.assertEqual(self.ask("manager_of_one", self.report), (200, True))


class AssetHelperRouteTests(AssetCase):
    def test_the_items_of_an_asset_are_for_those_who_hand_them_out(self):
        asset = self.assets[self.colleague.pk]
        for number in (1, 2):
            AssetItem.objects.create(
                asset_id=asset, tracking_id=f"ITEM-{number}", status="Available"
            )

        def shown(persona):
            page = self.page(persona, "/asset/get-asset-items-hx/", asset_id=asset.pk)
            return b"ITEM-2" in page.content

        self.assertFalse(shown("employee"))
        self.assertFalse(shown("manager_of_one"))
        self.assertTrue(shown("hr_manager"))

    def test_the_number_of_assets_needs_the_category_permission(self):
        def count(persona):
            return (
                self.client_as(persona)
                .post(
                    "/asset/asset-count-update/",
                    {"asset_category_id": self.category.pk},
                    **self.HTMX,
                )
                .content
            )

        self.assertNotEqual(count("employee"), b"2")
        self.assertEqual(count("hr_manager"), b"2")

    def test_the_asset_tab_needs_the_permission_of_the_records_in_it(self):
        url = f"/asset/asset-tab/{self.colleague.pk}/"

        def shown(persona):
            return b"Laptop of Colleague" in self.page(persona, url).content

        self.grant("employee", "view_asset")
        self.assertFalse(shown("employee"))
        self.grant("employee", "view_assetassignment", "view_assetrequest")
        self.assertTrue(shown("employee"))
        self.assertTrue(shown("colleague"))

    def test_the_asset_rule_page_opens_for_those_who_have_it_in_the_menu(self):
        def opened(persona):
            page = self.client_as(persona).get("/asset/asset-rule-view/")
            return bool((page.context or {}).get("asset_general_setting"))

        self.assertFalse(opened("employee"))
        self.assertTrue(opened("hr_manager"))
