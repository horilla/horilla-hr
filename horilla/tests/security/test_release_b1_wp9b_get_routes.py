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
        for record in (cls.empty_category, cls.lot):
            record.company_id.add(cls.company_a)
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
        state = lambda: AssetAssignment.objects.get(
            pk=self.assignment.pk
        ).return_request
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
        state = lambda: AssetCategory.objects.filter(pk=self.empty_category.pk).exists()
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
        cls.grace.company_id.add(cls.company_a)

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
        state = (
            lambda: AttendanceAllowedIP.objects.entire().get(pk=row.pk).additional_data
        )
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


class LeaveRoutes(GetChangesNothingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from leave.models import (
            LeaveAllocationRequest,
            LeaveallocationrequestComment,
            LeaverequestComment,
            RestrictLeave,
        )

        cls.leave_type = F.make_leave_type(name="Annual B1")
        cls.unused_type = F.make_leave_type(name="Unused B1")
        cls.unused_type.company_id = cls.company_a
        cls.unused_type.save()
        cls.balance = F.make_available_leave(
            employee=cls.colleague, leave_type=cls.leave_type
        )
        cls.own_balance = F.make_available_leave(
            employee=cls.employee, leave_type=cls.leave_type
        )
        start = datetime.date.today() + datetime.timedelta(days=14)

        def request_row(employee, offset):
            day = start + datetime.timedelta(days=offset)
            return F.make_leave_request(
                employee=employee,
                leave_type=cls.leave_type,
                start_date=day,
                end_date=day,
                status="requested",
            )

        cls.to_approve = request_row(cls.colleague, 0)
        cls.to_reject = request_row(cls.colleague, 1)
        cls.to_delete = request_row(cls.colleague, 2)
        cls.own_request = request_row(cls.employee, 3)
        cls.comment = LeaverequestComment.objects.create(
            request_id=cls.to_approve, employee_id=cls.hr, comment="note"
        )
        cls.allocation = LeaveAllocationRequest.objects.create(
            leave_type_id=cls.leave_type,
            employee_id=cls.colleague,
            requested_days=2,
            description="more days",
            status="requested",
        )
        cls.allocation_to_delete = LeaveAllocationRequest.objects.create(
            leave_type_id=cls.leave_type,
            employee_id=cls.colleague,
            requested_days=1,
            description="one day",
            status="requested",
        )
        cls.allocation_comment = LeaveallocationrequestComment.objects.create(
            request_id=cls.allocation, employee_id=cls.hr, comment="note"
        )
        cls.restrict = RestrictLeave.objects.create(
            title="Freeze B1",
            start_date=datetime.date(2027, 6, 1),
            end_date=datetime.date(2027, 6, 2),
            description="freeze",
            company_id=cls.company_a,
        )

    def status(self, row):
        from leave.models import LeaveRequest

        return lambda: LeaveRequest.objects.get(pk=row.pk).status

    def exists(self, row):
        return lambda: type(row).objects.filter(pk=row.pk).exists()

    def test_approve(self):
        url = reverse("request-approve", args=[self.to_approve.pk])
        state = self.status(self.to_approve)
        self.assertGetRefused("hr_manager", url, state)
        self.assertGetRefused("hr_manager", url + "?confirm=1", state)
        self.post("hr_manager", url)
        self.assertEqual(state(), "approved")

    def test_approve_summary_page_does_not_approve(self):
        url = reverse("request-approve", args=[self.to_approve.pk]) + "?summary=1"
        state = self.status(self.to_approve)
        for headers in ({}, self.HTMX):
            self.client_as("hr_manager").get(url, **headers)
            self.assertEqual(state(), "requested")

    def test_approve_from_employee_page(self):
        url = reverse("request-approve", args=[self.to_approve.pk, self.colleague.pk])
        state = self.status(self.to_approve)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url, htmx=False)
        self.assertEqual(state(), "approved")

    def test_reject(self):
        url = reverse("request-cancel", args=[self.to_reject.pk])
        state = self.status(self.to_reject)
        self.client_as("hr_manager").get(url, **self.HTMX)
        self.assertEqual(state(), "requested")
        self.post("hr_manager", url, {"reason": "no cover"})
        self.assertEqual(state(), "rejected")

    def test_delete(self):
        url = reverse("request-delete", args=[self.to_delete.pk])
        state = self.exists(self.to_delete)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_owner_delete(self):
        url = reverse("user-request-delete", args=[self.own_request.pk])
        state = self.exists(self.own_request)
        self.assertGetRefused("employee", url, state)
        self.post("employee", url)
        self.assertFalse(state())

    def test_comment_delete(self):
        url = reverse("leave-request-delete-comment", args=[self.comment.pk])
        state = self.exists(self.comment)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_allocation_approve(self):
        from leave.models import LeaveAllocationRequest

        url = reverse("leave-allocation-request-approve", args=[self.allocation.pk])
        state = lambda: LeaveAllocationRequest.objects.get(pk=self.allocation.pk).status
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url, htmx=False)
        self.assertEqual(state(), "approved")

    def test_allocation_delete(self):
        url = reverse(
            "leave-allocation-request-delete", args=[self.allocation_to_delete.pk]
        )
        state = self.exists(self.allocation_to_delete)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_allocation_comment_delete(self):
        url = reverse(
            "allocation-request-delete-comment", args=[self.allocation_comment.pk]
        )
        state = self.exists(self.allocation_comment)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_assigned_leave_delete(self):
        url = reverse("assign-delete", args=[self.own_balance.pk])
        state = self.exists(self.own_balance)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_type_delete(self):
        url = reverse("type-delete", args=[self.unused_type.pk])
        state = self.exists(self.unused_type)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_restricted_days_delete(self):
        url = reverse("restrict-delete", args=[self.restrict.pk])
        state = self.exists(self.restrict)
        self.assertGetRefused("hr_manager", url, state)
        self.post("hr_manager", url)
        self.assertFalse(state())

    def test_file_routes_refuse_get(self):
        for name in (
            "delete-leave-comment-file",
            "delete-allocation-comment-file",
        ):
            self.assertGetRefused("superuser", reverse(name), lambda: None)


class PayrollRoutes(GetChangesNothingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from django.core.files.uploadedfile import SimpleUploadedFile

        from payroll.models.models import Allowance, Deduction, Reimbursement
        from payroll.models.tax_models import FilingStatus, TaxBracket

        cls.payslip = F.make_payslip(
            employee=cls.colleague,
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 11, 30),
            status="draft",
        )
        cls.payslip_to_delete = F.make_payslip(
            employee=cls.report,
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 11, 30),
            status="draft",
        )
        cls.contract = F.make_contract(
            employee=cls.colleague, start_date=datetime.date(2026, 1, 1)
        )
        cls.allowance = Allowance.objects.create(
            title="Allowance B1", is_fixed=True, amount=1, company_id=cls.company_a
        )
        cls.deduction = Deduction.objects.create(
            title="Deduction B1", is_fixed=True, amount=1, company_id=cls.company_a
        )

        def claim(title):
            return Reimbursement.objects.create(
                title=title,
                type="reimbursement",
                employee_id=cls.colleague,
                allowance_on=datetime.date(2026, 12, 1),
                amount=10,
                attachment=SimpleUploadedFile(f"{title}.txt", b"bill"),
            )

        cls.claim_to_approve = claim("approve")
        cls.claim_to_reject = claim("reject")
        cls.claim_to_delete = claim("delete")
        cls.filing = FilingStatus.objects.create(
            filing_status="Status B1", company_id=cls.company_a
        )
        cls.bracket = TaxBracket.objects.create(
            filing_status_id=cls.filing, min_income=0, max_income=100, tax_rate=1
        )

    def exists(self, row):
        return lambda: type(row).objects.filter(pk=row.pk).exists()

    def field(self, row, name):
        return lambda: getattr(type(row).objects.get(pk=row.pk), name)

    def test_payslip_status(self):
        url = reverse("payslip-status-update", args=[self.payslip.pk])
        state = self.field(self.payslip, "status")
        self.assertGetRefused("payroll_manager", url, state)
        self.assertGetRefused("payroll_manager", url + "?status=paid", state)
        self.post("payroll_manager", url, {"status": "confirmed", "view": "table"})
        self.assertEqual(state(), "confirmed")

    def test_payslip_delete(self):
        url = reverse("delete-payslip", args=[self.payslip_to_delete.pk])
        state = self.exists(self.payslip_to_delete)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url, htmx=False)
        self.assertFalse(state())

    def test_contract_delete(self):
        url = reverse("delete-contract", args=[self.contract.pk])
        state = self.exists(self.contract)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())

    def test_allowance_delete(self):
        url = reverse("delete-allowance", args=[self.allowance.pk])
        state = self.exists(self.allowance)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())

    def test_deduction_delete(self):
        url = reverse("delete-deduction", args=[self.deduction.pk])
        state = self.exists(self.deduction)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())

    def test_claim_approve(self):
        url = reverse("approve-reimbursements")
        query = f"?ids={self.claim_to_approve.pk}&status=approved"
        state = self.field(self.claim_to_approve, "status")
        self.assertGetRefused("payroll_manager", url + query, state)
        self.post("payroll_manager", url + query)
        self.assertEqual(state(), "approved")

    def test_claim_reject_from_a_form(self):
        url = reverse("approve-reimbursements")
        state = self.field(self.claim_to_reject, "status")
        self.post(
            "payroll_manager",
            url,
            {"ids": self.claim_to_reject.pk, "status": "canceled"},
            htmx=False,
        )
        self.assertEqual(state(), "rejected")

    def test_claim_delete(self):
        url = reverse("delete-reimbursement") + f"?ids={self.claim_to_delete.pk}"
        state = self.exists(self.claim_to_delete)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())

    def test_tax_bracket_and_filing_status_delete(self):
        url = reverse("tax-bracket-delete", args=[self.bracket.pk])
        state = self.exists(self.bracket)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())
        url = reverse("filing-status-delete", args=[self.filing.pk])
        state = self.exists(self.filing)
        self.assertGetRefused("payroll_manager", url, state)
        self.post("payroll_manager", url)
        self.assertFalse(state())

    def test_notice_period(self):
        from payroll.models.models import PayrollGeneralSetting

        url = reverse("initial-notice-period")
        state = lambda: list(
            PayrollGeneralSetting.objects.values_list("notice_period", flat=True)
        )
        self.assertGetRefused("payroll_manager", url + "?notice_period=45", state)
        self.post("payroll_manager", url, {"notice_period": "45"})
        self.assertEqual(state(), [45])

    def test_other_routes_refuse_get(self):
        for name, args in (
            ("send-slip", []),
            ("delete-loan", []),
            ("delete-reimbursement-comment-file", []),
            ("edit-installment-amount", []),
            ("update-batch-group-name", []),
            ("payslip-bulk-delete", []),
            ("contract-bulk-delete", []),
            ("bulk-update-contract-status", []),
            ("delete-attachments", [self.claim_to_approve.pk]),
            ("delete-auto-payslip", [1]),
            ("payroll-request-delete-comment", [1]),
            ("payroll-batch-generate", [1]),
            ("payroll-batch-set-status", [1]),
            ("remove-structure-allowance", [1, self.allowance.pk]),
            ("remove-structure-deduction", [1, self.deduction.pk]),
        ):
            self.assertGetRefused("superuser", reverse(name, args=args), lambda: None)


class BiometricRoutes(GetChangesNothingCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import BiometricAttendance, Company
        from biometric.models import BiometricDevices

        # The device pages work only where biometric attendance is switched on.
        for company in [None, *Company.objects.all()]:
            BiometricAttendance.objects.update_or_create(
                company_id=company, defaults={"is_installed": True}
            )

        def device(name):
            return BiometricDevices.objects.create(
                name=name, machine_type="zk", machine_ip="192.0.2.10", port=4370
            )

        cls.device = device("Door B1")
        cls.device_to_delete = device("Gate B1")
        BiometricDevices.objects.filter(pk=cls.device.pk).update(
            is_scheduler=True, scheduler_duration="00:10"
        )

    def field(self, name):
        from biometric.models import BiometricDevices

        return lambda: getattr(
            BiometricDevices.objects.entire().get(pk=self.device.pk), name
        )

    def test_archive(self):
        url = reverse("biometric-device-archive", args=[self.device.pk])
        state = self.field("is_active")
        self.assertGetRefused("superuser", url, state)
        self.post("superuser", url)
        self.assertFalse(state())

    def test_unschedule(self):
        url = reverse("biometric-device-unschedule", args=[self.device.pk])
        state = self.field("is_scheduler")
        self.assertGetRefused("superuser", url, state)
        self.post("superuser", url)
        self.assertFalse(state())

    def test_delete(self):
        from biometric.models import BiometricDevices

        url = reverse("biometric-device-delete", args=[self.device_to_delete.pk])
        state = (
            lambda: BiometricDevices.objects.entire()
            .filter(pk=self.device_to_delete.pk)
            .exists()
        )
        self.assertGetRefused("superuser", url, state)
        self.post("superuser", url)
        self.assertFalse(state())

    def test_device_actions_refuse_get(self):
        pk = self.device.pk
        for name, args, query in (
            ("biometric-device-live-capture", [], f"?deviceId={pk}&is_live=on"),
            ("biometric-device-fetch-logs", [pk], ""),
            ("biometric-device-bulk-fetch-logs", [], f"?selected_device_ids={pk}"),
            ("delete-biometric-user", [1, pk], ""),
            ("delete-cosec-user", ["1", pk], ""),
            ("enable-cosec-face-recognition", ["1", pk], ""),
            ("biometric-users-bulk-delete", [], ""),
            ("cosec-users-bulk-delete", [], ""),
        ):
            self.assertGetRefused(
                "superuser",
                reverse(name, args=args) + query,
                lambda: (self.field("is_live")(), self.field("last_fetch_date")()),
            )
