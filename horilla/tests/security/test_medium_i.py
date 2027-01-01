"""Medium findings of the 2026-12 review, stream I (REST API, auth and config,
exports, business logic, denial of service).

Every ``test_<area>_<id>`` asserts the SECURE behaviour; a ``_positive`` twin
checks that the legitimate actor keeps access.
"""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from base.models import (
    Announcement,
    EmployeeShift,
    RotatingShift,
    RotatingShiftAssign,
    ShiftRequest,
    WorkType,
    WorkTypeRequest,
)
from employee.models import EmployeeWorkInformation
from horilla.testkit import make_employee, make_shift, make_user
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla.tests.security.test_records_and_api import api_client


def grant(user, *codenames):
    for codename in codenames:
        user.user_permissions.add(Permission.objects.get(codename=codename))


class RestApiScopingTests(SecurityProofCase):
    """API1-05 .. API1-09, API1-11, API2-06."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift_a = make_shift("Morning")
        cls.shift_b = make_shift("Evening")
        cls.rotating = RotatingShift.objects.create(
            name="Rota", shift1=cls.shift_a, shift2=cls.shift_b
        )
        cls.rotating.employee_id.set([])
        cls.assign_colleague = RotatingShiftAssign.objects.create(
            employee_id=cls.colleague,
            rotating_shift_id=cls.rotating,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            current_shift=cls.shift_a,
            next_shift=cls.shift_b,
            based_on="after",
            rotate_after_day=5,
        )
        cls.assign_employee = RotatingShiftAssign.objects.create(
            employee_id=cls.employee,
            rotating_shift_id=cls.rotating,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            current_shift=cls.shift_a,
            next_shift=cls.shift_b,
            based_on="after",
            rotate_after_day=5,
        )
        cls.work_type = WorkType.objects.create(work_type="Remote")
        cls.shift_request = ShiftRequest.objects.create(
            employee_id=cls.colleague,
            shift_id=cls.shift_b,
            previous_shift_id=cls.shift_a,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=2),
            description="private",
        )
        cls.wt_request = WorkTypeRequest.objects.create(
            employee_id=cls.colleague,
            work_type_id=cls.work_type,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=2),
            description="private",
        )

    # --- API1-05 -----------------------------------------------------------

    def test_api_API1_05_get_body_does_not_unlock_rotating_list(self):
        client = api_client(self.employee_user)
        response = client.generic(
            "GET",
            "/api/base/rotating-shift-assigns/",
            '{"employee_id": %d}' % self.employee.pk,
            content_type="application/json",
        )
        ids = {row["id"] for row in response.json().get("results", [])}
        self.assertNotIn(self.assign_colleague.pk, ids)

    def test_api_API1_05_positive_owner_sees_own_assignment(self):
        response = api_client(self.employee_user).get(
            "/api/base/rotating-shift-assigns/"
        )
        self.assertEqual(response.status_code, 200, response.content)
        ids = {row["id"] for row in response.json()["results"]}
        self.assertEqual(ids, {self.assign_employee.pk})

    def test_api_API1_05_positive_permission_holder_sees_all(self):
        grant(self.employee_user, "view_rotatingshiftassign")
        response = api_client(self.employee_user).get(
            "/api/base/rotating-shift-assigns/"
        )
        ids = {row["id"] for row in response.json()["results"]}
        self.assertEqual(ids, {self.assign_colleague.pk, self.assign_employee.pk})

    # --- API1-06 -----------------------------------------------------------

    def test_api_API1_06_assignee_cannot_edit_or_delete_rotating_assignment(self):
        client = api_client(self.employee_user)
        url = f"/api/base/rotating-shift-assigns/{self.assign_employee.pk}/"
        self.assertEqual(client.delete(url).status_code, 403)
        self.assertTrue(
            RotatingShiftAssign.objects.filter(pk=self.assign_employee.pk).exists()
        )

    def test_api_API1_06_document_owner_cannot_approve_own_document(self):
        from horilla_documents.models import Document, DocumentRequest

        doc_request = DocumentRequest.objects.create(title="ID", format="any")
        doc_request.employee_id.add(self.employee)
        document = Document.objects.create(
            title="ID",
            employee_id=self.employee,
            document_request_id=doc_request,
            status="rejected",
        )
        response = api_client(self.employee_user).put(
            f"/api/employee/documents/{document.pk}/",
            {
                "title": "ID",
                "employee_id": self.employee.pk,
                "document_request_id": doc_request.pk,
                "status": "approved",
            },
            format="json",
        )
        document.refresh_from_db()
        self.assertEqual(document.status, "rejected", response.content)

    # --- API1-07 -----------------------------------------------------------

    def test_api_API1_07_manager_of_one_cannot_create_for_anyone(self):
        before = RotatingShiftAssign.objects.count()
        response = api_client(self.manager_user).post(
            "/api/base/rotating-shift-assigns/",
            {
                "employee_id": self.colleague.pk,
                "rotating_shift_id": self.rotating.pk,
                "start_date": str(date.today()),
                "based_on": "after",
                "rotate_after_day": 5,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(RotatingShiftAssign.objects.count(), before)

    def test_api_API1_07_manager_cannot_create_work_info_naming_self_as_manager(self):
        newcomer_user = make_user("newcomer")
        newcomer = make_employee(
            company=self.company_a,
            email="newcomer@test.horilla",
            first_name="New",
            user=newcomer_user,
        )
        EmployeeWorkInformation.objects.filter(employee_id=newcomer).delete()
        response = api_client(self.manager_user).post(
            "/api/employee/employee-work-information/",
            {
                "employee_id": newcomer.pk,
                "reporting_manager_id": self.manager.pk,
                "company_id": self.company_a.pk,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertFalse(
            EmployeeWorkInformation.objects.filter(employee_id=newcomer).exists()
        )

    def test_api_API1_07_positive_manager_creates_for_own_report(self):
        response = api_client(self.manager_user).post(
            "/api/base/rotating-shift-assigns/",
            {
                "employee_id": self.report.pk,
                "rotating_shift_id": self.rotating.pk,
                "start_date": str(date.today()),
                "based_on": "after",
                "rotate_after_day": 5,
            },
            format="json",
        )
        self.assertIn(response.status_code, (200, 201), response.content)

    # --- API1-08 -----------------------------------------------------------

    def test_api_API1_08_attendance_request_for_a_colleague_is_refused(self):
        from attendance.models import Attendance

        before = Attendance.objects.count()
        response = api_client(self.employee_user).post(
            "/api/attendance/attendance-request/",
            {
                "employee_id": self.colleague.pk,
                "attendance_date": str(date.today()),
                "attendance_clock_in_date": str(date.today()),
                "attendance_clock_in": "09:00",
                "attendance_clock_out_date": str(date.today()),
                "attendance_clock_out": "18:00",
                "shift_id": self.shift_a.pk,
                "work_type_id": self.work_type.pk,
                "request_description": "x",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(Attendance.objects.count(), before)

    # --- API1-09 -----------------------------------------------------------

    def test_api_API1_09_detail_reads_are_scoped(self):
        client = api_client(self.employee_user)
        for url in (
            f"/api/base/worktype-requests/{self.wt_request.pk}/",
            f"/api/base/shift-requests/{self.shift_request.pk}/",
            f"/api/base/individual-shift-request/{self.shift_request.pk}"
            f"?employee_id={self.employee.pk}",
            f"/api/base/individual-rotating-shifts/{self.assign_colleague.pk}"
            f"?employee_id={self.employee.pk}",
        ):
            response = client.get(url)
            self.assertEqual(response.status_code, 404, (url, response.content))
            self.assertNotIn(b"private", response.content)

    def test_api_API1_09_positive_owner_and_manager_read_detail(self):
        mine = ShiftRequest.objects.create(
            employee_id=self.report,
            shift_id=self.shift_b,
            previous_shift_id=self.shift_a,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=1),
            description="mine",
        )
        for client in (api_client(self.report_user), api_client(self.manager_user)):
            self.assertEqual(
                client.get(f"/api/base/shift-requests/{mine.pk}/").status_code, 200
            )

    def test_api_API1_09_attendance_activity_and_late_come_are_scoped(self):
        from attendance.models import AttendanceActivity

        AttendanceActivity.objects.create(
            employee_id=self.colleague,
            attendance_date=date.today(),
            clock_in_date=date.today(),
            clock_in="09:00",
        )
        response = api_client(self.employee_user).get(
            "/api/attendance/attendance-activity/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["count"], 0)

    def test_api_API1_09_policies_hide_unpublished(self):
        from employee.models import Policy

        hidden = Policy.objects.create(
            title="Secret policy", body="x", is_visible_to_all=False
        )
        client = api_client(self.employee_user)
        self.assertEqual(
            client.get(f"/api/employee/policies/{hidden.pk}/").status_code, 404
        )
        titles = [
            row["title"]
            for row in client.get("/api/employee/policies/").json()["results"]
        ]
        self.assertNotIn("Secret policy", titles)

    # --- API1-11 -----------------------------------------------------------

    def test_api_API1_11_bulk_approve_only_pending_requests(self):
        from leave.models import LeaveRequest, LeaveType

        grant(self.manager_user, "change_leaverequest")
        leave_type = LeaveType.objects.create(name="Casual", count=10, payment="paid")
        statuses = {}
        for status in ("requested", "rejected", "cancel_requested"):
            statuses[status] = LeaveRequest.objects.create(
                employee_id=self.report,
                leave_type_id=leave_type,
                start_date=date.today() + timedelta(days=30),
                end_date=date.today() + timedelta(days=30),
                description="x",
                status=status,
            )
        client = api_client(self.manager_user)
        body = "&".join(f"leave_request_id={lr.pk}" for lr in statuses.values())
        response = client.put(
            "/api/leave/request-bulk-action/",
            body,
            content_type="application/x-www-form-urlencoded",
        )
        self.assertNotEqual(response.status_code, 500, response.content)
        for status in ("rejected", "cancel_requested"):
            statuses[status].refresh_from_db()
            self.assertEqual(statuses[status].status, status)

    # --- API2-06 -----------------------------------------------------------

    def test_api_API2_06_comment_edit_cannot_move_or_reattribute(self):
        from helpdesk.models import Comment, Ticket, TicketType

        ticket_type = TicketType.objects.create(title="IT", type="suggestion")
        own = Ticket.objects.create(
            employee_id=self.employee,
            title="own",
            description="d",
            ticket_type=ticket_type,
            priority="low",
            assigning_type="individual",
            raised_on=str(self.employee.pk),
            deadline=date.today() + timedelta(days=3),
        )
        victim = Ticket.objects.create(
            employee_id=self.colleague,
            title="victim",
            description="d",
            ticket_type=ticket_type,
            priority="low",
            assigning_type="individual",
            raised_on=str(self.colleague.pk),
            deadline=date.today() + timedelta(days=3),
        )
        comment = Comment.objects.create(
            ticket=own, employee_id=self.employee, comment="hello"
        )
        api_client(self.employee_user).put(
            f"/api/helpdesk/comment/{comment.pk}/",
            {
                "comment": "edited",
                "ticket_id": victim.pk,
                "employee_id_write": self.hr.pk,
            },
            format="json",
        )
        comment.refresh_from_db()
        self.assertEqual(comment.ticket_id, own.pk)
        self.assertEqual(comment.employee_id, self.employee)
        self.assertEqual(comment.comment, "edited")


class AuthAndConfigTests(SecurityProofCase):
    """API1-10, AUTH-04, AUTH-06, BASE-13, EMP-12."""

    # --- API1-10 / AUTH-04 --------------------------------------------------

    def test_auth_API1_10_api_login_refused_while_two_factor_is_on(self):
        with mock.patch(
            "horilla_api.api_views.auth.views.two_factor_is_enforced",
            return_value=True,
        ):
            response = self.client.post(
                "/api/auth/login/",
                {"username": "employee", "password": PASSWORD},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertNotIn(b"access", response.content)

    def test_auth_API1_10_positive_login_works_without_two_factor(self):
        response = self.client.post(
            "/api/auth/login/",
            {"username": "employee", "password": PASSWORD},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("access", response.json())

    def test_auth_API1_10_new_employee_login_is_flagged(self):
        self.employee_user.is_new_employee = True
        self.employee_user.save(update_fields=["is_new_employee"])
        response = self.client.post(
            "/api/auth/login/",
            {"username": "employee", "password": PASSWORD},
            content_type="application/json",
        )
        self.assertTrue(response.json().get("password_change_required"))

    def test_auth_AUTH_04_otp_miss_counter_is_shared_and_atomic(self):
        from base.views import _otp_locked, _otp_miss, _otp_reset

        cache.clear()
        for _ in range(5):
            _otp_miss(self.employee_user)
        self.assertTrue(_otp_locked(self.employee_user))
        _otp_reset(self.employee_user)
        self.assertFalse(_otp_locked(self.employee_user))

    def test_auth_AUTH_04_change_password_is_behind_the_second_factor(self):
        client = self.client_as("employee")
        with override_settings(TWO_FACTORS_AUTHENTICATION=True):
            with mock.patch(
                "base.middleware.two_factor_is_enforced", return_value=True
            ):
                response = client.get("/change-password/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("two-factor", response["Location"])

    def test_auth_AUTH_04_check_fails_closed(self):
        from base.middleware import two_factor_is_enforced

        with override_settings(TWO_FACTORS_AUTHENTICATION=True):
            with mock.patch(
                "base.middleware.ConfiguredEmailBackend", side_effect=RuntimeError
            ):
                self.assertTrue(two_factor_is_enforced())

    # --- AUTH-06 ------------------------------------------------------------

    def test_auth_AUTH_06_media_is_served_by_allowlist(self):
        import os
        import tempfile

        from django.test import override_settings as override

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "base/icon"))
            for name, body in (
                ("page.html", b"<script>1</script>"),
                ("note.txt", b"plain"),
                ("pic.png", b"\x89PNG\r\n"),
            ):
                with open(os.path.join(root, "base/icon", name), "wb") as handle:
                    handle.write(body)
            with override(MEDIA_ROOT=root):
                client = self.client_as("employee")
                html = client.get("/media/base/icon/page.html")
                text = client.get("/media/base/icon/note.txt")
                png = client.get("/media/base/icon/pic.png")
        self.assertIn("attachment", html.get("Content-Disposition", ""))
        self.assertIn("attachment", text.get("Content-Disposition", ""))
        self.assertNotIn("attachment", png.get("Content-Disposition", ""))
        for response in (html, text, png):
            self.assertIn("sandbox", response.get("Content-Security-Policy", ""))

    # --- BASE-13 ------------------------------------------------------------

    def test_base_BASE_13_mail_server_edit_is_superuser_only(self):
        grant(
            self.hr_user,
            "add_dynamicemailconfiguration",
            "change_dynamicemailconfiguration",
            "delete_dynamicemailconfiguration",
            "view_dynamicemailconfiguration",
        )
        client = self.client_as("hr_manager")
        response = client.get("/create-mail-server/", **self.HTMX)
        self.assertDenied(response)
        from base.models import DynamicEmailConfiguration

        primary = DynamicEmailConfiguration.objects.create(
            host="a.example", port=25, username="a", is_primary=True
        )
        other = DynamicEmailConfiguration.objects.create(
            host="b.example", port=25, username="b", company_id=self.company_b
        )
        client.post("/replace-primary-mail/", {"replace_mail": other.pk})
        self.assertTrue(
            DynamicEmailConfiguration.objects.filter(pk=primary.pk).exists()
        )
        other.refresh_from_db()
        self.assertFalse(other.is_primary)

    def test_base_BASE_13_positive_superuser_opens_the_form(self):
        response = self.client_as("superuser").get("/create-mail-server/", **self.HTMX)
        self.assertEqual(response.status_code, 200)

    def test_base_BASE_13_password_is_never_rendered(self):
        from base.forms import DynamicMailConfForm
        from base.models import DynamicEmailConfiguration

        config = DynamicEmailConfiguration.objects.create(
            host="smtp.example", port=25, username="u", password="TOPSECRET"
        )
        html = DynamicMailConfForm(instance=config).as_p()
        self.assertNotIn("TOPSECRET", str(html))

    # --- EMP-12 -------------------------------------------------------------

    def test_employee_EMP_12_profile_edit_switch_is_a_restriction(self):
        from accessibility.models import DefaultAccessibility
        from employee.models import ProfileEditFeature

        client = api_client(self.employee_user)
        url = f"/api/employee/employees/{self.employee.pk}/"
        # Default: not restricted, an employee may edit their own profile.
        self.assertEqual(
            client.put(url, {"phone": "5551110000"}, format="json").status_code, 200
        )
        # Restricted, and not granted: refused.
        ProfileEditFeature.objects.create(is_enabled=True)
        DefaultAccessibility.objects.create(
            feature="profile_edit", is_enabled=True, filter={}
        )
        self.assertEqual(
            client.put(url, {"phone": "5552220000"}, format="json").status_code, 403
        )
        # Restricted, and granted: allowed.
        DefaultAccessibility.objects.get(feature="profile_edit").employees.add(
            self.employee
        )
        cache.clear()
        self.assertEqual(
            client.put(url, {"phone": "5553330000"}, format="json").status_code, 200
        )


class ExportTests(SecurityProofCase):
    """EMP-08, EMP-09, FW-11, PMS-71."""

    def test_employee_EMP_09_employee_export_needs_view_permission(self):
        response = self.client_as("manager_of_one").get("/employee/employee-export/")
        self.assertNotIn("ms-excel", response.get("Content-Type", ""))

    def test_employee_EMP_09_positive_hr_exports(self):
        response = self.client_as("hr_manager").get("/employee/employee-export/")
        self.assertEqual(response.status_code, 200)

    def test_employee_EMP_08_work_info_export_drops_sensitive_columns(self):
        from employee.views import work_info_column_allowed

        for column in (
            "dob",
            "address",
            "emergency_contact",
            "employee_work_info__basic_salary",
            "employee_bank_details__account_number",
        ):
            self.assertFalse(
                work_info_column_allowed(self.manager_user, column), column
            )
            self.assertTrue(work_info_column_allowed(self.superuser_user_for(), column))
        self.assertTrue(work_info_column_allowed(self.manager_user, "badge_id"))
        self.assertTrue(
            work_info_column_allowed(self.manager_user, "employee_first_name")
        )

    def superuser_user_for(self):
        return self.super_user

    def test_employee_EMP_08_manager_export_has_no_personal_columns(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.report).update(
            reporting_manager_id=self.manager
        )
        self.report.dob = date(1990, 1, 2)
        self.report.save()
        response = self.client_as("manager_of_one").get(
            "/employee/work-info-export/",
            {"selected_fields": ["badge_id", "dob", "address"]},
        )
        body = response.content
        self.assertNotIn(b"1990", body)

    def test_fw_FW_11_csv_export_guards_formulas(self):
        from horilla_views.views import render_export_file

        request = mock.Mock()
        request.session = {}
        request.selected_company_instance = None
        response = render_export_file(
            request, "csv", "sheet", ["=1+1", "ok"], [["=cmd|' /C calc'!A0", "+5"]]
        )
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        flat = [cell for row in rows for cell in row]
        for cell in flat:
            self.assertFalse(cell.startswith(("=", "+", "-", "@")), cell)


class AnnouncementAndRequestTests(SecurityProofCase):
    """BASE-06, BASE-08."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift_a = make_shift("Morning")
        cls.shift_b = make_shift("Evening")

    def _announcement(self, **fields):
        announcement = Announcement.objects.create(
            title=fields.pop("title", "Notice"),
            description="body",
            expire_date=date.today() + timedelta(days=5),
            **fields,
        )
        return announcement

    def test_base_BASE_08_targeted_announcement_is_not_readable_by_others(self):
        announcement = self._announcement(title="Managers only")
        announcement.employees.add(self.hr)
        announcement.filtered_employees.add(self.hr)
        response = self.client_as("employee").get(
            f"/announcement-single-view/{announcement.pk}/", **self.HTMX
        )
        self.assertNotContains(response, "Managers only")

    def test_base_BASE_08_positive_audience_and_broadcast_can_read(self):
        targeted = self._announcement(title="For HR")
        targeted.employees.add(self.hr)
        targeted.filtered_employees.add(self.hr)
        broadcast = self._announcement(title="For all")
        hr = self.client_as("hr_manager")
        self.assertContains(
            hr.get(f"/announcement-single-view/{targeted.pk}/", **self.HTMX), "For HR"
        )
        self.assertContains(
            self.client_as("employee").get(
                f"/announcement-single-view/{broadcast.pk}/", **self.HTMX
            ),
            "For all",
        )

    def test_base_BASE_08_dashboard_feed_and_comments_follow_the_audience(self):
        targeted = self._announcement(title="HR eyes only")
        targeted.employees.add(self.hr)
        targeted.filtered_employees.add(self.hr)
        client = self.client_as("employee")
        feed = client.get("/dashboard/api/announcements/")
        self.assertNotContains(feed, "HR eyes only")
        from base.models import AnnouncementComment

        client.post(
            f"/announcement-add-comment/{targeted.pk}/", {"comment": "hi"}, **self.HTMX
        )
        self.assertFalse(
            AnnouncementComment.objects.filter(announcement_id=targeted).exists()
        )

    def test_base_BASE_08_comments_refused_when_disabled(self):
        from base.models import AnnouncementComment

        announcement = self._announcement(title="Quiet", disable_comments=True)
        self.client_as("employee").post(
            f"/announcement-add-comment/{announcement.pk}/",
            {"comment": "hi"},
            **self.HTMX,
        )
        self.assertFalse(
            AnnouncementComment.objects.filter(announcement_id=announcement).exists()
        )

    def test_base_BASE_06_owner_cannot_edit_an_approved_request(self):
        approved = ShiftRequest.objects.create(
            employee_id=self.employee,
            shift_id=self.shift_b,
            previous_shift_id=self.shift_a,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=1),
            description="orig",
            approved=True,
        )
        self.client_as("employee").post(
            f"/shift-request-update/{approved.pk}/",
            {
                "employee_id": self.employee.pk,
                "shift_id": self.shift_a.pk,
                "requested_date": str(date.today()),
                "requested_till": str(date.today() + timedelta(days=300)),
                "description": "changed",
            },
            **self.HTMX,
        )
        approved.refresh_from_db()
        self.assertEqual(approved.description, "orig")
        self.assertTrue(approved.approved)

    def test_base_BASE_06_positive_helper_lets_permission_holders_through(self):
        from base.methods import decided_request_locked

        approved = ShiftRequest.objects.create(
            employee_id=self.employee,
            shift_id=self.shift_b,
            previous_shift_id=self.shift_a,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=1),
            approved=True,
        )
        pending = ShiftRequest.objects.create(
            employee_id=self.employee,
            shift_id=self.shift_b,
            previous_shift_id=self.shift_a,
            requested_date=date.today(),
            requested_till=date.today() + timedelta(days=1),
        )
        perm = "base.change_shiftrequest"
        self.assertTrue(
            decided_request_locked(self.employee_user, ShiftRequest, approved.pk, perm)
        )
        self.assertFalse(
            decided_request_locked(self.employee_user, ShiftRequest, pending.pk, perm)
        )
        self.assertFalse(
            decided_request_locked(self.super_user, ShiftRequest, approved.pk, perm)
        )


class LeaveAndPmsLogicTests(SecurityProofCase):
    """LEAVE-08, LEAVE-11, LEAVE-12, PMS-07, PMS-71."""

    # --- LEAVE-12 -----------------------------------------------------------

    def _allocation(self, employee):
        from leave.models import LeaveAllocationRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Comp", count=5, payment="paid")
        return LeaveAllocationRequest.objects.create(
            leave_type_id=leave_type,
            employee_id=employee,
            requested_days=30,
            description="x",
        )

    def test_leave_LEAVE_12_requester_cannot_approve_own_allocation(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            reporting_manager_id=self.employee
        )
        allocation = self._allocation(self.employee)
        response = self.client_as("employee").post(
            f"/leave/leave-allocation-request-approve/{allocation.pk}/", **self.HTMX
        )
        self.assertNotEqual(response.status_code, 405)
        allocation.refresh_from_db()
        self.assertEqual(allocation.status, "requested")

    def test_leave_LEAVE_12_positive_reporting_manager_approves(self):
        allocation = self._allocation(self.report)
        self.client_as("manager_of_one").post(
            f"/leave/leave-allocation-request-approve/{allocation.pk}/", **self.HTMX
        )
        allocation.refresh_from_db()
        self.assertEqual(allocation.status, "approved")

    def test_leave_LEAVE_12_holder_cannot_bulk_approve_own(self):
        grant(self.hr_user, "change_leaveallocationrequest")
        allocation = self._allocation(self.hr)
        self.client_as("hr_manager").post(
            "/leave/leave-allocation-request-bulk-approve/",
            {"ids": f"[{allocation.pk}]"},
        )
        allocation.refresh_from_db()
        self.assertEqual(allocation.status, "requested")

    # --- LEAVE-08 -----------------------------------------------------------

    def test_leave_LEAVE_08_foreign_attendance_is_not_accepted(self):
        from django.test import RequestFactory

        from horilla import horilla_middlewares
        from horilla.testkit.factories import make_attendance
        from horilla.write_rules import declare_write_rule
        from leave.forms import CompensatoryLeaveForm

        attendance = make_attendance(
            employee=self.colleague, attendance_date=date.today()
        )
        request = RequestFactory().post("/")
        request.user = self.employee_user
        request.session = {}
        # the form is sent through the request view, which lets an employee
        # ask for themselves
        declare_write_rule(request, "EmployeeScopeMixin")
        horilla_middlewares._thread_locals.request = request
        form = CompensatoryLeaveForm(
            {
                "employee_id": self.employee.pk,
                "attendance_id": [attendance.pk],
                "description": "x",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("attendance_id", form.errors)

    # --- LEAVE-11 -----------------------------------------------------------

    def test_leave_LEAVE_11_posted_type_cannot_replace_the_url_type(self):
        from leave.models import AvailableLeave, LeaveRequest, LeaveType

        empty = LeaveType.objects.create(
            name="Empty", count=0, payment="paid", require_approval="no"
        )
        plenty = LeaveType.objects.create(name="Plenty", count=20, payment="paid")
        for leave_type, days in ((empty, 0), (plenty, 20)):
            AvailableLeave.objects.update_or_create(
                employee_id=self.employee,
                leave_type_id=leave_type,
                defaults={"available_days": days, "carryforward_days": 0},
            )
        start = date.today() + timedelta(days=40)
        self.client_as("employee").post(
            f"/leave/user-request/{empty.pk}/",
            {
                "employee_id": self.employee.pk,
                "leave_type_id": plenty.pk,
                "start_date": str(start),
                "end_date": str(start),
                "start_date_breakdown": "full_day",
                "end_date_breakdown": "full_day",
                "description": "x",
            },
            **self.HTMX,
        )
        self.assertFalse(
            LeaveRequest.objects.filter(
                employee_id=self.employee, leave_type_id=empty
            ).exists()
        )

    # --- PMS-07 -------------------------------------------------------------

    def test_pms_PMS_07_a_second_post_adds_no_second_answer(self):
        from pms.models import Answer, Feedback, Question, QuestionTemplate

        template = QuestionTemplate.objects.create(question_template="T")
        template.company_id.add(self.company_a)
        question = Question.objects.create(
            question="How?", question_type="1", template_id=template
        )
        today = date.today()
        feedback = Feedback.objects.create(
            question_template_id=template,
            review_cycle="C",
            employee_id=self.employee,
            manager_id=self.manager,
            start_date=today,
            end_date=today + timedelta(days=10),
        )
        client = self.client_as("employee")
        url = f"/pms/feedback-answer-post/{feedback.pk}/"
        client.post(url, {f"answer{question.pk}": "first"})
        client.post(url, {f"answer{question.pk}": "second"})
        self.assertEqual(
            Answer.objects.filter(
                feedback_id=feedback, employee_id=self.employee
            ).count(),
            1,
        )

    # --- PMS-71 -------------------------------------------------------------

    def test_pms_PMS_71_anonymous_response_keeps_only_the_day(self):
        from surveys.models import Survey, SurveyInvitation, SurveyResponse

        survey = Survey.objects.create(
            title="Pulse", is_anonymous=True, status=Survey.STATUS_OPEN
        )
        invitation = SurveyInvitation.objects.create(
            survey=survey,
            employee=self.employee,
            token=SurveyInvitation.new_token(),
        )
        from django.urls import reverse

        self.client.post(reverse("survey-answer", args=[invitation.token]), {})
        response = SurveyResponse.objects.filter(survey=survey).first()
        if response is not None and response.submitted_at:
            local = timezone.localtime(response.submitted_at)
            self.assertEqual((local.hour, local.minute, local.second), (0, 0, 0))

    def test_pms_PMS_71_anonymous_export_has_no_row_numbers_or_times(self):
        from surveys.models import Survey, SurveyQuestion, SurveyResponse

        survey = Survey.objects.create(
            title="Pulse", is_anonymous=True, status=Survey.STATUS_OPEN
        )
        SurveyQuestion.objects.create(survey=survey, type="text", question="Note?")
        for _ in range(3):
            SurveyResponse.objects.create(
                survey=survey,
                is_draft=False,
                is_released=True,
                submitted_at=timezone.now(),
            )
        response = self.client_as("superuser").get(
            __import__("django.urls", fromlist=["reverse"]).reverse(
                "survey-export", args=[survey.pk]
            )
        )
        lines = response.content.decode("utf-8-sig").splitlines()
        self.assertEqual(len(lines), 4)
        self.assertNotIn("#", lines[0])
        for line in lines[1:]:
            self.assertNotRegex(line, r"\d\d:\d\d")


class DenialOfServiceTests(SecurityProofCase):
    """ATT-S04, BASE-11, FW-13."""

    def test_base_BASE_11_clamp_date_range(self):
        from horilla.date_range import clamp_date_range, range_too_wide

        start, end = clamp_date_range(date(1, 1, 1), date(9999, 12, 30))
        self.assertLessEqual((end - start).days, 366)
        self.assertTrue(range_too_wide(date(1, 1, 1), date(9999, 12, 30)))
        short = (date(2026, 1, 1), date(2026, 1, 31))
        self.assertEqual(clamp_date_range(*short), short)

    def test_base_BASE_11_ess_summary_with_ancient_start_is_bounded(self):
        with mock.patch("attendance.views.summary._build_calendar_context") as build:
            build.return_value = {}
            self.client_as("employee").get(
                "/my-dashboard/api/monthly-summary/?from_date=0001-01-01"
            )
        if build.called:
            _emp, start, end = build.call_args.args[:3]
            self.assertLessEqual((end - start).days, 62)

    def test_att_ATT_S04_dashboard_period_is_bounded(self):
        from django.test import RequestFactory

        from attendance.dashboard import _parse_period

        request = RequestFactory().get(
            "/", {"from_date": "0001-01-02", "to_date": "9999-12-30"}
        )
        start, end = _parse_period(request)
        self.assertLessEqual((end - start).days, 366)

    def test_att_ATT_S04_bulk_override_rejects_a_century(self):
        response = self.client_as("superuser").post(
            "/attendance/monthly-summary/bulk-override/",
            {
                "employee_ids": [self.employee.pk],
                "from_date": "0001-01-01",
                "to_date": "9999-12-30",
                "resolution": "absent",
            },
        )
        self.assertIn(response.status_code, (400, 404))
        self.assertNotEqual(response.status_code, 200)

    def test_fw_FW_13_bulk_ids_are_intersected_with_the_view_queryset(self):
        from horilla_views.generic.cbv.views import HorillaListView

        class View(HorillaListView):
            model = EmployeeShift

        view = View.__new__(View)
        view.request = mock.Mock()
        view.queryset = None
        view.kwargs = {}
        shift = make_shift("Only")
        with mock.patch.object(
            View, "get_queryset", return_value=EmployeeShift.objects.none()
        ):
            self.assertEqual(view.bulk_scoped_ids([shift.pk]), [])
        with mock.patch.object(
            View, "get_queryset", return_value=EmployeeShift.objects.all()
        ):
            self.assertEqual(view.bulk_scoped_ids([shift.pk]), [shift.pk])
