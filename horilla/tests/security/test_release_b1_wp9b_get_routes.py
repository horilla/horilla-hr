"""A page request (GET) changes no data in attendance, leave, payroll, asset and biometric.

Each converted route is asked with GET, plain and with the htmx header, by a
user who may do the action: the answer is 405 and the row is as before. The
same user then does the action with POST, and it works.
"""

import datetime

from django.urls import reverse

from horilla.testkit import factories as F
from horilla.tests.security.base import SecurityProofCase


class GetChangesNothingCase(SecurityProofCase):
    """Helpers shared by the route tests."""

    def assertGetRefused(self, persona, url, state):
        """``state`` is a callable that returns what must not change."""
        before = state()
        for headers in ({}, self.HTMX):
            response = self.client_as(persona).get(url, **headers)
            self.assertEqual(
                response.status_code, 405, f"GET {url} {headers} was not refused"
            )
            self.assertEqual(state(), before, f"GET {url} {headers} changed data")

    def post(self, persona, url, data=None, htmx=True):
        headers = self.HTMX if htmx else {}
        response = self.client_as(persona).post(url, data or {}, **headers)
        self.assertLess(response.status_code, 400, f"POST {url} failed")
        return response


class AssetRoutes(GetChangesNothingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from asset.models import (
            Asset,
            AssetAssignment,
            AssetCategory,
            AssetLot,
            AssetRequest,
        )

        cls.category = AssetCategory.objects.create(asset_category_name="Laptops B1")
        cls.empty_category = AssetCategory.objects.create(
            asset_category_name="Empty B1"
        )
        cls.lot = AssetLot.objects.create(lot_number="LOT-B1")
        cls.asset = Asset.objects.create(
            asset_name="Laptop B1",
            asset_tracking_id="TRK-B1",
            asset_purchase_date=datetime.date(2026, 1, 5),
            asset_purchase_cost=100,
            asset_category_id=cls.category,
            asset_status="In use",
        )
        cls.assignment = AssetAssignment.objects.create(
            asset_id=cls.asset,
            assigned_to_employee_id=cls.employee,
            assigned_by_employee_id=cls.hr,
        )
        cls.request_row = AssetRequest.objects.create(
            requested_employee_id=cls.colleague,
            asset_category_id=cls.category,
            asset_request_status="Requested",
        )

    def test_return_request(self):
        from asset.models import AssetAssignment

        url = reverse("asset-allocate-return-request", args=[self.assignment.pk])
        state = lambda: AssetAssignment.objects.get(pk=self.assignment.pk).return_request
        self.assertGetRefused("employee", url, state)
        self.post("employee", url, htmx=False)
        self.assertTrue(state())

    def test_request_reject(self):
        from asset.models import AssetRequest

        url = reverse("asset-request-reject", args=[self.request_row.pk])
        state = lambda: AssetRequest.objects.get(
            pk=self.request_row.pk
        ).asset_request_status
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertEqual(state(), "Rejected")

    def test_batch_number_delete(self):
        from asset.models import AssetLot

        url = reverse("asset-batch-number-delete", args=[self.lot.pk])
        state = lambda: AssetLot.objects.filter(pk=self.lot.pk).exists()
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_category_delete(self):
        from asset.models import AssetCategory

        url = reverse("asset-category-delete", args=[self.empty_category.pk])
        state = lambda: AssetCategory.objects.filter(
            pk=self.empty_category.pk
        ).exists()
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())
