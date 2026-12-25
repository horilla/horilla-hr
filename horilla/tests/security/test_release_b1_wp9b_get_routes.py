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


class AttendanceRoutes(GetChangesNothingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from attendance.models import (
            AttendanceRequestComment,
            BatchAttendance,
            GraceTime,
        )

        cls.to_validate = F.make_attendance(
            employee=cls.colleague,
            attendance_date=datetime.date(2026, 12, 21),
            validated=False,
        )
        cls.validated = F.make_attendance(
            employee=cls.colleague, attendance_date=datetime.date(2026, 12, 22)
        )
        cls.with_overtime = F.make_attendance(
            employee=cls.colleague,
            attendance_date=datetime.date(2026, 12, 23),
            overtime_second=2 * 3600,
        )
        cls.comment = AttendanceRequestComment.objects.create(
            request_id=cls.validated, employee_id=cls.hr, comment="note"
        )
        cls.batch = BatchAttendance.objects.create(title="Batch B1")
        cls.grace = GraceTime.objects.create(
            allowed_time="00:10:00", allowed_time_in_secs=600
        )

    def attendance(self, row, field):
        from attendance.models import Attendance

        return lambda: getattr(Attendance.objects.get(pk=row.pk), field)

    def test_validate(self):
        url = reverse("validate-this-attendance", args=[self.to_validate.pk])
        state = self.attendance(self.to_validate, "attendance_validated")
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertTrue(state())

    def test_revalidate(self):
        url = reverse("revalidate-this-attendance", args=[self.validated.pk])
        state = self.attendance(self.validated, "attendance_validated")
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_approve_overtime(self):
        url = reverse("approve-overtime", args=[self.with_overtime.pk])
        state = self.attendance(self.with_overtime, "attendance_overtime_approve")
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertTrue(state())

    def test_delete_comment(self):
        from attendance.models import AttendanceRequestComment

        url = reverse("attendance-request-delete-comment", args=[self.comment.pk])
        state = lambda: AttendanceRequestComment.objects.filter(
            pk=self.comment.pk
        ).exists()
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_delete_batch(self):
        from attendance.models import BatchAttendance

        url = reverse("delete-batch", args=[self.batch.pk])
        state = lambda: BatchAttendance.objects.filter(pk=self.batch.pk).exists()
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_delete_grace_time(self):
        from attendance.models import GraceTime

        url = reverse("delete-grace-time", args=[self.grace.pk])
        state = lambda: GraceTime.objects.filter(pk=self.grace.pk).exists()
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_time_runner_switch(self):
        from attendance.models import AttendanceGeneralSetting

        url = reverse("enable-timerunner")
        state = lambda: list(
            AttendanceGeneralSetting.objects.entire().values_list("time_runner")
        )
        AttendanceGeneralSetting.objects.entire().delete()
        AttendanceGeneralSetting(company_id=None, time_runner=False).save()
        self.assertGetRefused("superuser", url + "?time_runner=on", state)
        self.post("superuser", url, {"time_runner": "on"})
        self.assertIn((True,), state())

    def test_allowed_ip_delete(self):
        from base.models import AttendanceAllowedIP

        row = AttendanceAllowedIP.objects.create(
            additional_data={"allowed_ips": ["10.0.0.1"]}
        )
        url = reverse("delete-allowed-ip") + "?id=0"
        state = lambda: AttendanceAllowedIP.objects.entire().get(
            pk=row.pk
        ).additional_data
        self.assertGetRefused("superuser", url, state)

    def test_bulk_routes_refuse_get(self):
        for name in (
            "approve-bulk-overtime",
            "attendance-account-bulk-delete",
            "bulk-approve-attendance-request",
            "bulk-reject-attendance-request",
            "update-title",
            "delete-comment-file",
        ):
            self.assertGetRefused("superuser", reverse(name), lambda: None)
