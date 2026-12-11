"""Attendance routes scoped to the record's employee: legitimate use still works.

The proof tests (test_proof_g1 H6/H7, test_proof_g3 AttendanceFamilyProof)
show the refusals. These cover the other side: HR with the permission, the
target's real reporting manager, and the employee's own self-service.
"""

import datetime
import json

from rest_framework.test import APIClient

from attendance.models import Attendance
from horilla.testkit.factories import make_attendance, make_shift
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_proof_g1 import form_post_data


class ScopedAttendanceLegitimateUse(SecurityProofCase):
    def _day(self, days_ago=3):
        return datetime.date.today() - datetime.timedelta(days=days_ago)

    def _pending(self, employee, days_ago=2):
        att = make_attendance(
            employee=employee, attendance_date=self._day(days_ago), validated=False
        )
        Attendance.objects.filter(pk=att.pk).update(
            is_validate_request=True,
            is_validate_request_approved=False,
            attendance_validated=False,
            request_description="please validate",
        )
        att.refresh_from_db()
        return att

    def test_manager_edits_report_attendance(self):
        from attendance.forms import AttendanceUpdateForm

        att = make_attendance(
            employee=self.report, attendance_date=self._day(), validated=False
        )
        Attendance.objects.filter(pk=att.pk).update(shift_id=make_shift("Scope Day"))
        att.refresh_from_db()
        data = form_post_data(AttendanceUpdateForm(instance=att))
        data["attendance_clock_out"] = "19:00"
        r = self.client_as("manager_of_one").post(
            f"/attendance/attendance-update/{att.pk}/", data, **self.HTMX
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        att.refresh_from_db()
        self.assertEqual(att.attendance_clock_out.strftime("%H:%M"), "19:00")

    def test_manager_cannot_move_report_attendance_to_non_report(self):
        from attendance.forms import AttendanceUpdateForm

        att = make_attendance(
            employee=self.report, attendance_date=self._day(), validated=False
        )
        Attendance.objects.filter(pk=att.pk).update(shift_id=make_shift("Scope Move"))
        att.refresh_from_db()
        data = form_post_data(AttendanceUpdateForm(instance=att))
        data["employee_id"] = self.colleague.pk
        self.client_as("manager_of_one").post(
            f"/attendance/attendance-update/{att.pk}/", data, **self.HTMX
        )
        att.refresh_from_db()
        self.assertEqual(att.employee_id_id, self.report.pk)

    def test_manager_approves_report_request(self):
        att = self._pending(self.report)
        self.client_as("manager_of_one").post(
            f"/attendance/approve-validate-attendance-request/{att.pk}/", **self.HTMX
        )
        att.refresh_from_db()
        self.assertTrue(att.attendance_validated)

    def test_bulk_approve_only_in_scope(self):
        mine = self._pending(self.report)
        other = self._pending(self.colleague)
        self.client_as("manager_of_one").post(
            "/attendance/bulk-approve-attendance-request/",
            {"ids": json.dumps([mine.pk, other.pk])},
            **self.HTMX,
        )
        mine.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(mine.attendance_validated)
        self.assertFalse(other.attendance_validated)

    def test_cancel_request_owner_yes_unrelated_manager_no(self):
        own = self._pending(self.report)
        foreign = self._pending(self.colleague)
        self.client_as("report").post(
            f"/attendance/cancel-validate-attendance-request/{own.pk}/", **self.HTMX
        )
        self.client_as("manager_of_one").post(
            f"/attendance/cancel-validate-attendance-request/{foreign.pk}/",
            **self.HTMX,
        )
        own.refresh_from_db()
        foreign.refresh_from_db()
        self.assertFalse(own.is_validate_request)
        self.assertTrue(foreign.is_validate_request)

    def test_update_request_form_owner_yes_other_employee_no(self):
        att = make_attendance(employee=self.colleague, attendance_date=self._day())
        ok = self.client_as("colleague").get(
            f"/attendance/update-attendance-request/{att.pk}/", **self.HTMX
        )
        self.assertNotEqual(ok.status_code, 500, ok.content[:500])
        self.assertNotIn(b"oh-404__title", ok.content)
        denied = self.client_as("employee").get(
            f"/attendance/update-attendance-request/{att.pk}/", **self.HTMX
        )
        self.assertDenied(denied)

    def _api_create(self, user, employee):
        day = self._day(5)
        api = APIClient()
        api.force_authenticate(user=user)
        r = api.post(
            "/api/attendance/attendance/",
            {
                "employee_id": employee.pk,
                "attendance_date": day.isoformat(),
                "attendance_clock_in_date": day.isoformat(),
                "attendance_clock_in": "09:00",
                "attendance_clock_out_date": day.isoformat(),
                "attendance_clock_out": "18:00",
                "attendance_worked_hour": "09:00",
                "minimum_hour": "08:00",
                "attendance_validated": True,
                "attendance_overtime_approve": True,
            },
            format="json",
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        return Attendance.objects.filter(employee_id=employee, attendance_date=day)

    def test_api_manager_creates_for_report_unvalidated(self):
        rows = self._api_create(self.manager_user, self.report)
        self.assertTrue(rows.exists())
        self.assertFalse(rows.first().attendance_validated)
        self.assertFalse(rows.first().attendance_overtime_approve)

    def test_api_manager_cannot_create_for_self(self):
        self.assertFalse(self._api_create(self.manager_user, self.manager).exists())

    def test_api_hr_creates_validated(self):
        rows = self._api_create(self.hr_user, self.colleague)
        self.assertTrue(rows.exists())
        self.assertTrue(rows.first().attendance_validated)


class HoursBalanceRepointTest(SecurityProofCase):
    """A manager cannot re-point a report's hours balance to a non-report."""

    def test_manager_cannot_repoint_balance_to_non_report(self):
        from attendance.models import AttendanceOverTime

        row = AttendanceOverTime.objects.create(
            employee_id=self.report,
            month="january",
            year="2026",
            worked_hours="08:00",
            overtime="00:00",
        )
        api = APIClient()
        api.force_authenticate(user=self.manager_user)
        api.put(
            f"/api/attendance/attendance-hour-account/{row.pk}/",
            data={
                "employee_id": self.colleague.pk,
                "month": "january",
                "year": "2026",
                "worked_hours": "08:00",
                "overtime": "00:00",
            },
            format="json",
        )
        row.refresh_from_db()
        self.assertEqual(row.employee_id, self.report)
