"""
What the mobile app now relies on from the API: the attachment rule on leave types, file uploads on leave and
reimbursement requests, the permanent flag on shift and work type requests, and the fields its lists order and
title by.
"""

import datetime
import shutil
import tempfile

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from base.models import EmployeeShift, ShiftRequest, WorkType, WorkTypeRequest
from employee.models import Employee
from horilla.testkit import make_company, make_employee, make_user
from leave.models import AvailableLeave, LeaveRequest, LeaveType
from payroll.models.models import Payslip, Reimbursement

MEDIA = tempfile.mkdtemp(prefix="horilla-test-media-")


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def next_weekday(days_ahead=30):
    day = datetime.date.today() + datetime.timedelta(days=days_ahead)
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return day


def rows(response):
    body = response.json()
    return body["results"] if isinstance(body, dict) else body


@override_settings(MEDIA_ROOT=MEDIA)
class MobileApiBase(TestCase):
    def setUp(self):
        self.company = make_company("Mobile Findings Co")
        self.user = make_user("mobile_findings", password="secret123")
        self.employee = make_employee(
            company=self.company, email="mobile_findings@test.horilla", user=self.user
        )
        self.api = APIClient()
        self.api.force_authenticate(self.user)


class LeaveAttachmentTests(MobileApiBase):
    def setUp(self):
        super().setUp()
        self.medical = LeaveType.objects.create(
            name="Medical",
            payment="paid",
            total_days=10,
            company_id=self.company,
            require_attachment="yes",
        )
        self.casual = LeaveType.objects.create(
            name="Casual",
            payment="paid",
            total_days=10,
            company_id=self.company,
            require_attachment="no",
        )
        for leave_type in (self.medical, self.casual):
            AvailableLeave.objects.get_or_create(
                employee_id=self.employee,
                leave_type_id=leave_type,
                defaults={"available_days": 10},
            )
        self.day = next_weekday()

    def payload(self, leave_type, **extra):
        return {
            "leave_type_id": leave_type.pk,
            "start_date": self.day.isoformat(),
            "end_date": self.day.isoformat(),
            "start_date_breakdown": "full_day",
            "end_date_breakdown": "full_day",
            "description": "Not well",
            **extra,
        }

    def test_the_balances_say_which_leave_types_need_a_file(self):
        response = self.api.get("/api/v1/leave/available-leave/")
        self.assertEqual(response.status_code, 200)
        needs = {
            row["leave_type_id"]["name"]: row["leave_type_id"]["require_attachment"]
            for row in rows(response)
        }
        self.assertEqual(needs, {"Medical": "yes", "Casual": "no"})

    def test_a_leave_that_needs_a_file_is_refused_without_one(self):
        response = self.api.post(
            "/api/v1/leave/user-request/",
            self.payload(self.medical),
            format="multipart",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("attachment", response.json())
        self.assertFalse(LeaveRequest.objects.exists())

    def test_the_same_leave_is_accepted_with_a_file_sent_as_a_form(self):
        certificate = SimpleUploadedFile(
            "certificate.pdf", b"%PDF-1.4 test", content_type="application/pdf"
        )
        response = self.api.post(
            "/api/v1/leave/user-request/",
            self.payload(self.medical, attachment=certificate),
            format="multipart",
        )
        self.assertEqual(response.status_code, 201, response.content)
        saved = LeaveRequest.objects.get()
        self.assertTrue(saved.attachment.name.endswith(".pdf"))

    def test_a_leave_that_needs_no_file_still_takes_a_plain_json_body(self):
        response = self.api.post(
            "/api/v1/leave/user-request/", self.payload(self.casual), format="json"
        )
        self.assertEqual(response.status_code, 201, response.content)


class ReimbursementAttachmentTests(MobileApiBase):
    def claim(self, **extra):
        return {
            "title": "Taxi",
            "amount": "250",
            "allowance_on": datetime.date.today().isoformat(),
            "type": "reimbursement",
            "badge_id": "-",
            "employee_full_name": "-",
            **extra,
        }

    def test_a_receipt_sent_with_the_claim_is_stored_on_it(self):
        receipt = SimpleUploadedFile(
            "receipt.png", b"\x89PNG\r\n\x1a\n", content_type="image/png"
        )
        response = self.api.post(
            "/api/v1/payroll/reimbusement/",
            self.claim(attachment=receipt),
            format="multipart",
        )
        self.assertEqual(response.status_code, 200, response.content)
        saved = Reimbursement.objects.get()
        self.assertEqual(saved.employee_id, self.employee)
        self.assertTrue(saved.attachment.name.endswith(".png"))

    def test_a_claim_without_a_receipt_is_still_valid(self):
        response = self.api.post(
            "/api/v1/payroll/reimbusement/", self.claim(), format="multipart"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Reimbursement.objects.get().attachment)


class PermanentChangeTests(MobileApiBase):
    def setUp(self):
        super().setUp()
        self.day = next_weekday(3)
        self.remote = WorkType.objects.create(work_type="Remote")
        self.night = EmployeeShift.objects.create(employee_shift="Night")

    def work_type(self, **extra):
        return {
            "employee_id": self.employee.pk,
            "work_type_id": self.remote.pk,
            "requested_date": self.day.isoformat(),
            "description": "Moving out of town",
            **extra,
        }

    def shift(self, **extra):
        return {
            "employee_id": self.employee.pk,
            "shift_id": self.night.pk,
            "requested_date": self.day.isoformat(),
            "description": "Night classes",
            **extra,
        }

    def test_a_permanent_work_type_change_needs_no_end_date(self):
        response = self.api.post(
            "/api/v1/base/worktype-requests/",
            self.work_type(is_permanent_work_type=True),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        saved = WorkTypeRequest.objects.get()
        self.assertTrue(saved.is_permanent_work_type)
        self.assertIsNone(saved.requested_till)

    def test_without_the_flag_the_end_date_is_still_required(self):
        response = self.api.post(
            "/api/v1/base/worktype-requests/", self.work_type(), format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("requested_till", response.json())

    def test_a_permanent_shift_change_needs_no_end_date(self):
        response = self.api.post(
            "/api/v1/base/shift-requests/",
            self.shift(is_permanent_shift=True),
            format="json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertTrue(ShiftRequest.objects.get().is_permanent_shift)

    def test_the_lists_carry_the_description_and_the_creation_time(self):
        self.api.post(
            "/api/v1/base/worktype-requests/",
            self.work_type(is_permanent_work_type=True),
            format="json",
        )
        self.api.post(
            "/api/v1/base/shift-requests/",
            self.shift(is_permanent_shift=True),
            format="json",
        )
        for path in ("worktype-requests", "shift-requests"):
            row = rows(self.api.get(f"/api/v1/base/{path}/"))[0]
            self.assertTrue(row["description"], path)
            self.assertTrue(row["created_at"], path)


class PayslipListTests(MobileApiBase):
    def test_an_employee_sees_their_own_payslip_whatever_its_status(self):
        year = datetime.date.today().year - 1
        for month, status in enumerate(
            ("draft", "review_ongoing", "confirmed", "paid"), start=1
        ):
            Payslip.objects.create(
                employee_id=self.employee,
                start_date=datetime.date(year, month, 1),
                end_date=datetime.date(year, month, 28),
                status=status,
                gross_pay=100,
                net_pay=90,
                deduction=10,
                pay_head_data={},
            )
        response = self.api.get("/api/v1/payroll/payslip/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            sorted(row["status"] for row in rows(response)),
            ["confirmed", "draft", "paid", "review_ongoing"],
        )


class PayslipPagingTests(MobileApiBase):
    """The payslip list as the app pages through and searches it."""

    def setUp(self):
        super().setUp()
        self.colleague_user = make_user("colleague_payslips", password="secret123")
        self.colleague = make_employee(
            company=self.company,
            email="colleague_payslips@test.horilla",
            first_name="Priya",
            last_name="Raman",
            user=self.colleague_user,
        )
        Employee.objects.filter(pk=self.colleague.pk).update(badge_id="PEP900")
        # Created out of date order on purpose: the API, not insertion order, must put the newest first.
        for month in (3, 1, 5, 2, 4):
            self.payslip(self.employee, month)
        for month in (6, 2):
            self.payslip(self.colleague, month)

    def payslip(self, employee, month):
        return Payslip.objects.create(
            employee_id=employee,
            start_date=datetime.date(2025, month, 1),
            end_date=datetime.date(2025, month, 28),
            status="paid",
            gross_pay=100,
            net_pay=90,
            deduction=10,
            pay_head_data={},
        )

    def as_payroll_admin(self):
        permission = Permission.objects.get(
            codename="view_payslip", content_type__app_label="payroll"
        )
        self.user.user_permissions.add(permission)
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.api.force_authenticate(self.user)

    def test_the_newest_period_comes_first_whatever_the_creation_order(self):
        months = [
            row["end_date"] for row in rows(self.api.get("/api/v1/payroll/payslip/"))
        ]
        self.assertEqual(months, sorted(months, reverse=True))
        self.assertEqual(months[0], "2025-05-28")

    def test_each_page_continues_where_the_last_stopped(self):
        first = self.api.get("/api/v1/payroll/payslip/?page_size=2&page=1").json()
        second = self.api.get("/api/v1/payroll/payslip/?page_size=2&page=2").json()
        third = self.api.get("/api/v1/payroll/payslip/?page_size=2&page=3").json()
        seen = [
            row["end_date"]
            for page in (first, second, third)
            for row in page["results"]
        ]
        self.assertEqual(
            seen, ["2025-05-28", "2025-04-28", "2025-03-28", "2025-02-28", "2025-01-28"]
        )
        self.assertIsNotNone(first["next"])
        self.assertIsNone(third["next"])

    def test_an_employee_only_ever_sees_their_own_payslips(self):
        owners = {
            row["employee_id"] for row in rows(self.api.get("/api/v1/payroll/payslip/"))
        }
        self.assertEqual(owners, {self.employee.id})

    def test_payroll_staff_see_everyone_and_each_row_names_its_employee(self):
        self.as_payroll_admin()
        result = rows(self.api.get("/api/v1/payroll/payslip/?page_size=50"))
        self.assertEqual(len(result), 7)
        colleague_rows = [
            row for row in result if row["employee_id"] == self.colleague.id
        ]
        self.assertEqual(len(colleague_rows), 2)
        self.assertEqual(colleague_rows[0]["employee_first_name"], "Priya")
        self.assertEqual(colleague_rows[0]["employee_last_name"], "Raman")
        self.assertEqual(colleague_rows[0]["badge_id"], "PEP900")

    def test_search_finds_a_payslip_by_badge_id(self):
        self.as_payroll_admin()
        result = rows(self.api.get("/api/v1/payroll/payslip/?search=PEP900"))
        self.assertEqual({row["employee_id"] for row in result}, {self.colleague.id})

    def test_search_finds_a_payslip_by_the_employee_name(self):
        self.as_payroll_admin()
        result = rows(self.api.get("/api/v1/payroll/payslip/?search=Priya"))
        self.assertEqual({row["employee_id"] for row in result}, {self.colleague.id})
        self.assertEqual(
            [row["end_date"] for row in result], ["2025-06-28", "2025-02-28"]
        )

    def test_search_cannot_reach_another_employees_payslips_without_the_permission(
        self,
    ):
        result = rows(self.api.get("/api/v1/payroll/payslip/?search=Priya"))
        self.assertEqual(result, [])
