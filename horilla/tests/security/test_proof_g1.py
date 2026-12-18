"""Proof tests, group 1: C2, C4, C5, H5, H6, H7.

Each test asserts the secure behaviour, so it fails on unfixed code.
"""

import datetime
import json

from django.core import mail
from rest_framework.test import APIClient

from attendance.models import Attendance
from employee.forms import EmployeeWorkInformationUpdateForm
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_attendance, make_payslip, make_shift
from horilla.tests.security.base import SecurityProofCase
from payroll.models.models import LoanAccount, Payslip

# Comment token splits `{{`, so the lexer sees TEXT/COMMENT/TEXT; the
# sanitizer drops the comment and glues a firstof tag back together.
COMMENT_PAYLOAD = "{{# x #}% firstof instance.employee_user_id.password %}"
# An allowed `now` tag survives pass 1; pass 2 deletes it and leaves firstof.
NOW_PAYLOAD = '{{% now "Y" %}% firstof instance.employee_user_id.password %}'


def form_post_data(form):
    """POST payload equal to what an unbound form would submit as-is."""
    data = {}
    for name, field in form.fields.items():
        value = form[name].value()
        if value is None:
            continue
        if isinstance(value, bool):
            if value:
                data[name] = "on"
            continue
        if isinstance(value, (list, tuple)):
            data[name] = [getattr(v, "pk", v) for v in value]
            continue
        if hasattr(value, "all") and callable(value.all):
            data[name] = [v.pk for v in value.all()]
            continue
        data[name] = getattr(value, "pk", value)
    return data


class ProofGroup1(SecurityProofCase):

    # ---- C2 ------------------------------------------------------------
    def _preview(self, payload):
        victim_hash = self.super_user.password
        self.assertTrue(victim_hash)
        r = self.client_as("employee").post(
            f"/employee/get-employee-mail-preview/?emp_id={self.superuser.pk}",
            {"body": payload},
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        self.assertNotLeaked(r, victim_hash)

    def test_exploit_C2(self):
        """Employee renders a forged firstof (now-tag bypass) in the mail preview to read the superuser's password hash."""
        self._preview(NOW_PAYLOAD)

    def test_exploit_C2_comment_payload(self):
        """NOT REPRODUCED: the comment-bypass payload is stripped by the preview's second (placeholder) pass; it works on the offline-mail API (see test_exploit_C2_api_offline_mail)."""
        self._preview(COMMENT_PAYLOAD)

    def test_exploit_C2_api_offline_mail(self):
        """Employee mails themself a forged-firstof body via the offline-mail API and receives their own password hash."""
        own_hash = self.employee_user.password
        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            email="employee-work@test.horilla"
        )
        api = APIClient()
        api.force_authenticate(user=self.employee_user)
        mail.outbox = []
        r = api.post(
            "/api/attendance/offline-employee-mail-send",
            {"employee_id": self.employee.pk, "subject": "s", "body": COMMENT_PAYLOAD},
            format="multipart",
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        self.assertNotLeaked(r, own_hash)
        for message in mail.outbox:
            self.assertNotIn(own_hash, message.body, "password hash was mailed out")

    # ---- C4 ------------------------------------------------------------
    def test_exploit_C4(self):
        """Employee with no payroll permission creates a settled loan for themself via create-loan/."""
        today = datetime.date.today().isoformat()
        before = LoanAccount.objects.count()
        r = self.client_as("employee").post(
            "/payroll/create-loan/",
            {
                "title": "proof-loan",
                "employee_id": self.employee.pk,
                "type": "loan",
                "loan_amount": "100000",
                "provided_date": today,
                "description": "x",
                "installments": "1",
                "installment_amount": "100000",
                "installment_start_date": today,
                "settled": "on",
            },
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        self.assertFalse(
            LoanAccount.objects.filter(title="proof-loan").exists(),
            f"loan was created (status {r.status_code})",
        )
        self.assertEqual(LoanAccount.objects.count(), before)

    # ---- C5 ------------------------------------------------------------
    def test_exploit_C5(self):
        """Manager of one rewrites the HR manager's work info (salary, reporting manager) via update-emp-workinfo/<pk>/."""
        target = EmployeeWorkInformation.objects.get(employee_id=self.hr)
        original_manager = target.reporting_manager_id_id
        original_salary = target.basic_salary
        data = form_post_data(EmployeeWorkInformationUpdateForm(instance=target))
        data["reporting_manager_id"] = self.manager.pk
        data["basic_salary"] = 1
        check = EmployeeWorkInformationUpdateForm(
            data, instance=EmployeeWorkInformation.objects.get(pk=target.pk)
        )
        self.assertTrue(check.is_valid(), check.errors)
        r = self.client_as("manager_of_one").post(
            f"/update-emp-workinfo/{target.pk}/", data, **self.HTMX
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        target.refresh_from_db()
        self.assertEqual(
            target.reporting_manager_id_id,
            original_manager,
            "manager-of-one became the HR manager's reporting manager",
        )
        self.assertEqual(target.basic_salary, original_salary, "salary was rewritten")

    # ---- H5 ------------------------------------------------------------
    def test_exploit_H5(self):
        """Employee marks a colleague's draft payslip as paid via payslip-status-update-no-id/."""
        today = datetime.date.today()
        slip = make_payslip(
            employee=self.colleague,
            start_date=today.replace(day=1),
            end_date=today,
            status="draft",
        )
        r = self.client_as("employee").post(
            "/payroll/payslip-status-update-no-id/",
            {"ids": json.dumps([slip.pk]), "status": "paid"},
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        slip = Payslip.objects.get(pk=slip.pk)
        self.assertEqual(slip.status, "draft", "payslip status was changed")

    # ---- H6 ------------------------------------------------------------
    def test_exploit_H6(self):
        """Manager of one creates a validated, overtime-approved attendance for an employee they do not manage via the API."""
        day = datetime.date.today() - datetime.timedelta(days=3)
        api = APIClient()
        api.force_authenticate(user=self.manager_user)
        r = api.post(
            "/api/attendance/attendance/",
            {
                "employee_id": self.colleague.pk,
                "attendance_date": day.isoformat(),
                "attendance_clock_in_date": day.isoformat(),
                "attendance_clock_in": "08:00",
                "attendance_clock_out_date": day.isoformat(),
                "attendance_clock_out": "20:00",
                "attendance_worked_hour": "12:00",
                "minimum_hour": "08:00",
                "attendance_validated": True,
                "attendance_overtime_approve": True,
            },
            format="json",
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        self.assertFalse(
            Attendance.objects.filter(
                employee_id=self.colleague, attendance_date=day
            ).exists(),
            f"attendance was created for a non-report (status {r.status_code})",
        )

    # ---- H7 ------------------------------------------------------------
    def test_exploit_H7(self):
        """Manager of one edits a non-report's attendance (hours, overtime approval) via attendance-update/<pk>/."""
        from attendance.forms import AttendanceUpdateForm

        day = datetime.date.today() - datetime.timedelta(days=3)
        att = make_attendance(
            employee=self.colleague, attendance_date=day, validated=False
        )
        Attendance.objects.filter(pk=att.pk).update(shift_id=make_shift("Proof Day"))
        att.refresh_from_db()
        original = (
            att.attendance_worked_hour,
            att.attendance_clock_out,
            att.attendance_overtime_approve,
            att.employee_id_id,
        )
        data = form_post_data(AttendanceUpdateForm(instance=att))
        data["attendance_clock_out"] = "23:00"
        data["attendance_worked_hour"] = "14:00"
        data["attendance_overtime_approve"] = "on"
        data["attendance_validated"] = "on"
        # The payload itself is valid, so only an access check can stop it.
        check = AttendanceUpdateForm(data, instance=Attendance.objects.get(pk=att.pk))
        self.assertTrue(check.is_valid(), check.errors)
        r = self.client_as("manager_of_one").post(
            f"/attendance/attendance-update/{att.pk}/", data, **self.HTMX
        )
        self.assertNotEqual(r.status_code, 500, r.content[:500])
        att.refresh_from_db()
        self.assertEqual(
            (
                att.attendance_worked_hour,
                att.attendance_clock_out,
                att.attendance_overtime_approve,
                att.employee_id_id,
            ),
            original,
            "attendance of a non-report was edited",
        )
