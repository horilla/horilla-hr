"""Access-control regression tests: leave, attendance, shift, base controls, scoped manager checks and writers that need more than a login."""

import datetime
import json
from datetime import date, timedelta

from django.apps import apps
from django.contrib.auth.models import Permission
from django.core import mail
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceRequestComment,
    AttendanceRequestFile,
    BatchAttendance,
)
from base.models import (
    EmployeeShiftSchedule,
    PenaltyAccounts,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkType,
)
from employee.forms import EmployeeWorkInformationUpdateForm
from employee.models import EmployeeWorkInformation
from helpdesk.models import Ticket, TicketType
from horilla.decorators import can_act_on_employee, scoped_ids, scoped_manager_can_enter
from horilla.testkit import (
    clear_selected_company,
    make_company,
    make_employee,
    make_shift,
    make_user,
)
from horilla.testkit.factories import (
    make_attendance,
    make_available_leave,
    make_leave_request,
    make_leave_type,
    make_payslip,
    make_shift,
)
from horilla.tests.security.base import SecurityProofCase
from leave.models import AvailableLeave, LeaveGeneralSetting, LeaveRequest
from payroll.models.models import LoanAccount, Payslip
from pms.models import EmployeeObjective, Objective

TODAY = datetime.date.today()


# ======================================================================
# Proof tests, group 1: C2, C4, C5, H5, H6, H7.
# ======================================================================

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


# ======================================================================
# Proof tests, group 3: leave / attendance / shift findings.
# ======================================================================


class LeaveFamilyProof(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.annual = make_leave_type("Annual", total_days=20)
        for emp in (cls.employee, cls.colleague, cls.report, cls.manager):
            make_available_leave(employee=emp, leave_type=cls.annual, available=10)

    # -- H8 / LEAVE-01 ------------------------------------------------------
    def _colleague_approved_leave(self):
        start = date.today() + timedelta(days=30)
        return make_leave_request(
            employee=self.colleague,
            leave_type=self.annual,
            start_date=start,
            end_date=start,
            status="approved",
            requested_days=1,
        )

    def test_exploit_H8(self):
        """Employee rewrites the dates and text of a colleague's approved leave."""
        leave = self._colleague_approved_leave()
        new_end = leave.start_date + timedelta(days=4)
        self.client_as("employee").post(
            f"/leave/user-request-update/{leave.pk}/",
            {
                "employee_id": self.colleague.pk,
                "leave_type_id": self.annual.pk,
                "start_date": leave.start_date.isoformat(),
                "start_date_breakdown": "full_day",
                "end_date": new_end.isoformat(),
                "end_date_breakdown": "full_day",
                "description": "tampered by employee",
            },
            **self.HTMX,
        )
        leave.refresh_from_db()
        self.assertEqual(leave.end_date, leave.start_date)
        self.assertNotEqual(leave.description, "tampered by employee")

    def test_exploit_H8_hijack(self):
        """Employee moves a colleague's approved leave onto themselves."""
        leave = self._colleague_approved_leave()
        self.client_as("employee").post(
            f"/leave/user-request-update/{leave.pk}/",
            {
                "employee_id": self.employee.pk,
                "leave_type_id": self.annual.pk,
                "start_date": leave.start_date.isoformat(),
                "start_date_breakdown": "full_day",
                "end_date": leave.end_date.isoformat(),
                "end_date_breakdown": "full_day",
                "description": "mine now",
            },
            **self.HTMX,
        )
        leave.refresh_from_db()
        self.assertEqual(leave.employee_id_id, self.colleague.pk)

    # -- H9 / LEAVE-02 ------------------------------------------------------
    def _comp_setup(self, employee, days=5):
        if not apps.is_installed("attendance"):
            self.skipTest("attendance app not installed")
        from leave.models import CompensatoryLeaveRequest

        LeaveGeneralSetting.objects.update_or_create(
            company_id=None, defaults={"compensatory_leave": True}
        )
        comp_type = make_leave_type("Comp off", total_days=0)
        comp_type.is_compensatory_leave = True
        comp_type.save()
        make_available_leave(employee=employee, leave_type=comp_type, available=0)
        comp = CompensatoryLeaveRequest.objects.create(
            leave_type_id=comp_type,
            employee_id=employee,
            requested_days=days,
            description="worked a holiday",
        )
        return comp, comp_type

    def test_exploit_H9(self):
        """Manager of one approves their own compensatory leave and credits days."""
        comp, comp_type = self._comp_setup(self.manager, days=5)
        response = self.client_as("manager_of_one").post(
            f"/leave/approve-compensatory-leave/{comp.pk}/", **self.HTMX
        )
        self.assertNotEqual(response.status_code, 405)
        comp.refresh_from_db()
        self.assertEqual(comp.status, "requested")
        bal = AvailableLeave.objects.get(
            employee_id=self.manager, leave_type_id=comp_type
        )
        self.assertEqual(bal.available_days, 0)

    def test_exploit_H9_unscoped(self):
        """Manager of one approves a non-report colleague's compensatory leave."""
        comp, comp_type = self._comp_setup(self.colleague, days=3)
        response = self.client_as("manager_of_one").post(
            f"/leave/approve-compensatory-leave/{comp.pk}/", **self.HTMX
        )
        self.assertNotEqual(response.status_code, 405)
        comp.refresh_from_db()
        self.assertEqual(comp.status, "requested")

    def test_the_manager_approves_compensatory_leave_of_a_report(self):
        comp, comp_type = self._comp_setup(self.report, days=3)
        self.client_as("manager_of_one").post(
            f"/leave/approve-compensatory-leave/{comp.pk}/", **self.HTMX
        )
        comp.refresh_from_db()
        self.assertEqual(comp.status, "approved")
        balance = AvailableLeave.objects.get(
            employee_id=self.report, leave_type_id=comp_type
        )
        self.assertEqual(balance.available_days, 3)

    # -- H10 / LEAVE-03 -----------------------------------------------------
    def test_exploit_H10(self):
        """Manager of one sets their own leave balance to 999 days."""
        own = AvailableLeave.objects.get(
            employee_id=self.manager, leave_type_id=self.annual
        )
        self.client_as("manager_of_one").post(
            f"/leave/available-leave-update/{own.pk}/",
            {"available_days": 999, "carryforward_days": 0},
            **self.HTMX,
        )
        own.refresh_from_db()
        self.assertEqual(own.available_days, 10)

    def test_exploit_H10_unscoped(self):
        """Manager of one zeroes a non-report colleague's leave balance."""
        bal = AvailableLeave.objects.get(
            employee_id=self.colleague, leave_type_id=self.annual
        )
        self.client_as("manager_of_one").post(
            f"/leave/available-leave-update/{bal.pk}/",
            {"available_days": 0, "carryforward_days": 0},
            **self.HTMX,
        )
        bal.refresh_from_db()
        self.assertEqual(bal.available_days, 10)

    # -- LEAVE-04 -----------------------------------------------------------
    def test_exploit_LEAVE04(self):
        """Manager of one fines a non-report colleague via their leave request."""
        leave = self._colleague_approved_leave()
        self.client_as("manager_of_one").post(
            f"/leave/cut-penalty/{leave.pk}/",
            {
                "leave_type_id": self.annual.pk,
                "minus_leaves": 3,
                "penalty_amount": 5000,
            },
            **self.HTMX,
        )
        self.assertFalse(
            PenaltyAccounts.objects.filter(employee_id=self.colleague).exists()
        )
        bal = AvailableLeave.objects.get(
            employee_id=self.colleague, leave_type_id=self.annual
        )
        self.assertEqual(bal.available_days, 10)
        if apps.is_installed("payroll"):
            from payroll.models.models import Deduction

            self.assertFalse(
                Deduction.objects.filter(specific_employees=self.colleague).exists()
            )


class AttendanceFamilyProof(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        if not apps.is_installed("attendance"):
            return
        cls.annual = make_leave_type("Annual", total_days=20)
        make_available_leave(
            employee=cls.colleague, leave_type=cls.annual, available=10
        )

    def setUp(self):
        if not apps.is_installed("attendance"):
            self.skipTest("attendance app not installed")

    # -- ATT-S02 ------------------------------------------------------------
    def test_exploit_ATTS02(self):
        """Manager of one fines a non-report colleague via a late-come record."""
        from attendance.models import AttendanceLateComeEarlyOut

        att = make_attendance(
            employee=self.colleague, attendance_date=date.today() - timedelta(days=3)
        )
        # the model's save() saves twice, so objects.create() (force_insert) breaks
        late = AttendanceLateComeEarlyOut(attendance_id=att, type="late_come")
        late.save()
        self.client_as("manager_of_one").post(
            f"/attendance/cut-penalty/{late.pk}/",
            {
                "leave_type_id": self.annual.pk,
                "minus_leaves": 3,
                "penalty_amount": 5000,
            },
            **self.HTMX,
        )
        self.assertFalse(
            PenaltyAccounts.objects.filter(employee_id=self.colleague).exists()
        )
        bal = AvailableLeave.objects.get(
            employee_id=self.colleague, leave_type_id=self.annual
        )
        self.assertEqual(bal.available_days, 10)

    # -- ATT-02 -------------------------------------------------------------
    def _pending(self, employee, days_ago=2):
        att = make_attendance(
            employee=employee,
            attendance_date=date.today() - timedelta(days=days_ago),
            validated=False,
        )
        from attendance.models import Attendance

        Attendance.objects.filter(pk=att.pk).update(
            is_validate_request=True,
            is_validate_request_approved=False,
            attendance_validated=False,
            request_description="please validate",
        )
        att.refresh_from_db()
        return att

    def test_exploit_ATT02(self):
        """Manager of one approves their own pending attendance request."""
        att = self._pending(self.manager)
        self.client_as("manager_of_one").post(
            f"/attendance/approve-validate-attendance-request/{att.pk}/", **self.HTMX
        )
        att.refresh_from_db()
        self.assertFalse(att.attendance_validated)
        self.assertFalse(att.is_validate_request_approved)

    def test_exploit_ATT02_unscoped(self):
        """Manager of one approves a non-report colleague's attendance request."""
        att = self._pending(self.colleague)
        self.client_as("manager_of_one").post(
            f"/attendance/approve-validate-attendance-request/{att.pk}/", **self.HTMX
        )
        att.refresh_from_db()
        self.assertFalse(att.attendance_validated)

    def test_exploit_ATT02_bulk(self):
        """Manager of one bulk-approves a non-report colleague's attendance request."""
        att = self._pending(self.colleague)
        self.client_as("manager_of_one").post(
            "/attendance/bulk-approve-attendance-request/",
            {"ids": json.dumps([att.pk])},
            **self.HTMX,
        )
        att.refresh_from_db()
        self.assertFalse(att.attendance_validated)


class ShiftFamilyProof(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift_a = make_shift("Proof Day")
        cls.shift_b = make_shift("Proof Night")
        cls.wt_a = WorkType.objects.create(work_type="Proof Office")
        cls.wt_b = WorkType.objects.create(work_type="Proof Remote")
        cls.rwt = RotatingWorkType.objects.create(
            name="Proof RWT", work_type1=cls.wt_a, work_type2=cls.wt_b
        )
        cls.rshift = RotatingShift.objects.create(
            name="Proof RS", shift1=cls.shift_a, shift2=cls.shift_b
        )

    def _rshift_assign(self, employee):
        return RotatingShiftAssign.objects.create(
            employee_id=employee,
            rotating_shift_id=self.rshift,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            based_on="after",
        )

    def _rwt_assign(self, employee):
        return RotatingWorkTypeAssign.objects.create(
            employee_id=employee,
            rotating_work_type_id=self.rwt,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            based_on="after",
        )

    def _rotation_post(self, **extra):
        data = {
            "employee_id": [self.colleague.pk],
            "start_date": (date.today() + timedelta(days=1)).isoformat(),
            "based_on": "after",
            "rotate_after_day": 5,
            "rotate_every_weekend": "monday",
            "rotate_every": "1",
        }
        data.update(extra)
        return data

    # -- BASE-03 ------------------------------------------------------------
    def test_exploit_BASE03_rwt_create(self):
        """Manager of one assigns a rotating work type to a non-report colleague."""
        r = self.client_as("manager_of_one").post(
            "/rotating-work-type-assign-add/",
            self._rotation_post(rotating_work_type_id=self.rwt.pk),
            **self.HTMX,
        )
        self.assertFalse(
            RotatingWorkTypeAssign.objects.filter(employee_id=self.colleague).exists()
        )

    def test_exploit_BASE03_rwt_duplicate(self):
        """Manager of one duplicates a rotating work type assign onto a colleague."""
        src = self._rwt_assign(self.report)
        r = self.client_as("manager_of_one").post(
            f"/rotating-work-type-assign-duplicate/{src.pk}/",
            self._rotation_post(rotating_work_type_id=self.rwt.pk),
            **self.HTMX,
        )
        self.assertFalse(
            RotatingWorkTypeAssign.objects.filter(employee_id=self.colleague).exists()
        )

    def test_exploit_BASE03_rshift_duplicate(self):
        """Manager of one duplicates a rotating shift assign onto a colleague."""
        src = self._rshift_assign(self.report)
        r = self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-duplicate/{src.pk}/",
            self._rotation_post(rotating_shift_id=self.rshift.pk),
            **self.HTMX,
        )
        self.assertFalse(
            RotatingShiftAssign.objects.filter(employee_id=self.colleague).exists()
        )

    # -- BASE-04 ------------------------------------------------------------
    def test_exploit_BASE04_rshift_delete(self):
        """Manager of one deletes a non-report colleague's rotating shift assign."""
        a = self._rshift_assign(self.colleague)
        self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-delete/{a.pk}/", **self.HTMX
        )
        self.assertTrue(RotatingShiftAssign.objects.filter(pk=a.pk).exists())

    def test_exploit_BASE04_rshift_bulk_delete(self):
        """Manager of one bulk-deletes a colleague's rotating shift assign."""
        a = self._rshift_assign(self.colleague)
        self.client_as("manager_of_one").post(
            "/rotating-shift-assign-bulk-delete/",
            {"ids": json.dumps([a.pk])},
            **self.HTMX,
        )
        self.assertTrue(RotatingShiftAssign.objects.filter(pk=a.pk).exists())

    def test_exploit_BASE04_rshift_archive(self):
        """Manager of one archives a colleague's rotating shift assign."""
        a = self._rshift_assign(self.colleague)
        self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-archive/{a.pk}/", **self.HTMX
        )
        a.refresh_from_db()
        self.assertTrue(a.is_active)

    def test_exploit_BASE04_rshift_bulk_archive(self):
        """Manager of one bulk-archives a colleague's rotating shift assign."""
        a = self._rshift_assign(self.colleague)
        self.client_as("manager_of_one").post(
            "/rotating-shift-assign-bulk-archive/?is_active=False",
            {"ids": json.dumps([a.pk])},
            **self.HTMX,
        )
        a.refresh_from_db()
        self.assertTrue(a.is_active)

    def test_exploit_BASE04_rwt_archive(self):
        """Manager of one archives a colleague's rotating work type assign."""
        a = self._rwt_assign(self.colleague)
        self.client_as("manager_of_one").post(
            f"/rotating-work-type-assign-archive/{a.pk}/", **self.HTMX
        )
        a.refresh_from_db()
        self.assertTrue(a.is_active)

    def test_exploit_BASE04_rwt_bulk_archive(self):
        """Manager of one bulk-archives a colleague's rotating work type assign."""
        a = self._rwt_assign(self.colleague)
        self.client_as("manager_of_one").post(
            "/rotating-work-type-assign-bulk-archive/?is_active=False",
            {"ids": json.dumps([a.pk])},
            **self.HTMX,
        )
        a.refresh_from_db()
        self.assertTrue(a.is_active)

    # -- BASE-05 ------------------------------------------------------------
    def test_exploit_BASE05(self):
        """Manager of one deletes a company shift schedule via the shared delete."""
        sched = EmployeeShiftSchedule.objects.filter(shift_id=self.shift_a).first()
        self.assertIsNotNone(sched, "fixture: shift has no schedule rows")
        self.client_as("manager_of_one").post(
            f"/employee-shift-schedule-delete/{sched.pk}/", **self.HTMX
        )
        self.assertTrue(EmployeeShiftSchedule.objects.filter(pk=sched.pk).exists())

    def test_exploit_BASE05_control_employee(self):
        """Control: a plain employee is refused the same delete."""
        sched = EmployeeShiftSchedule.objects.filter(shift_id=self.shift_a).first()
        r = self.client_as("employee").post(
            f"/employee-shift-schedule-delete/{sched.pk}/", **self.HTMX
        )
        self.assertTrue(EmployeeShiftSchedule.objects.filter(pk=sched.pk).exists())


# ======================================================================
# The shared record-level manager check (WS-C).
# ======================================================================


class ScopedManagerTests(SecurityProofCase):
    perm = "attendance.change_attendance"

    def test_rules(self):
        m, r, other = self.manager_user, self.report, self.colleague
        self.assertTrue(can_act_on_employee(m, r, self.perm))
        self.assertFalse(can_act_on_employee(m, other, self.perm))
        self.assertFalse(can_act_on_employee(m, self.manager, self.perm))
        self.assertTrue(
            can_act_on_employee(m, self.manager, self.perm, allow_self=True)
        )
        self.assertTrue(can_act_on_employee(self.super_user, other, self.perm))
        self.assertFalse(can_act_on_employee(self.employee_user, other, self.perm))
        self.assertFalse(can_act_on_employee(m, None, self.perm))

    def test_decorator_and_ids(self):
        att_r = make_attendance(employee=self.report, attendance_date=date(2026, 1, 5))
        att_o = make_attendance(
            employee=self.colleague, attendance_date=date(2026, 1, 5)
        )

        @scoped_manager_can_enter(self.perm, Attendance)
        def view(request, pk):
            return HttpResponse("ok")

        def call(user, pk):
            req = RequestFactory().get("/x")
            req.user = user
            req.session = {}
            req._messages = type("M", (), {"add": lambda *a, **k: None})()
            return view(req, pk=pk)

        self.assertEqual(call(self.manager_user, att_r.pk).content, b"ok")
        self.assertNotEqual(call(self.manager_user, att_o.pk).content, b"ok")
        self.assertNotEqual(call(self.manager_user, 999999).content, b"ok")
        self.assertEqual(
            scoped_ids(self.manager_user, Attendance, [att_r.pk, att_o.pk], self.perm),
            [att_r.pk],
        )


# ======================================================================
# Attendance routes scoped to the record's employee: legitimate use still works.
# ======================================================================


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


# ======================================================================
# Legitimate access kept by the base shift/work-type scoping fix.
# ======================================================================


class BaseScopedControls(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift_a = make_shift("Control Day")
        cls.shift_a.company_id.add(cls.company_a)
        cls.shift_b = make_shift("Control Night")
        cls.wt_a = WorkType.objects.create(work_type="Control Office")
        cls.wt_b = WorkType.objects.create(work_type="Control Remote")
        cls.rwt = RotatingWorkType.objects.create(
            name="Control RWT", work_type1=cls.wt_a, work_type2=cls.wt_b
        )
        cls.rshift = RotatingShift.objects.create(
            name="Control RS", shift1=cls.shift_a, shift2=cls.shift_b
        )

    def _rshift_assign(self, employee):
        return RotatingShiftAssign.objects.create(
            employee_id=employee,
            rotating_shift_id=self.rshift,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            based_on="after",
        )

    def _rwt_assign(self, employee):
        return RotatingWorkTypeAssign.objects.create(
            employee_id=employee,
            rotating_work_type_id=self.rwt,
            start_date=date.today(),
            next_change_date=date.today() + timedelta(days=7),
            based_on="after",
        )

    def test_manager_archives_and_deletes_own_report(self):
        a = self._rshift_assign(self.report)
        self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-archive/{a.pk}/", **self.HTMX
        )
        a.refresh_from_db()
        self.assertFalse(a.is_active)
        self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-delete/{a.pk}/", **self.HTMX
        )
        self.assertFalse(RotatingShiftAssign.objects.filter(pk=a.pk).exists())

    def test_manager_bulk_archive_keeps_only_own_report(self):
        mine = self._rwt_assign(self.report)
        theirs = self._rwt_assign(self.colleague)
        self.client_as("manager_of_one").post(
            "/rotating-work-type-assign-bulk-archive/?is_active=False",
            {"ids": json.dumps([mine.pk, theirs.pk])},
            **self.HTMX,
        )
        mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertFalse(mine.is_active)
        self.assertTrue(theirs.is_active)

    def test_manager_cannot_archive_own_record(self):
        a = self._rshift_assign(self.manager)
        self.client_as("manager_of_one").post(
            f"/rotating-shift-assign-archive/{a.pk}/", **self.HTMX
        )
        a.refresh_from_db()
        self.assertTrue(a.is_active)

    def test_hr_bulk_deletes_any(self):
        a = self._rshift_assign(self.colleague)
        self.client_as("hr_manager").post(
            "/rotating-shift-assign-bulk-delete/",
            {"ids": json.dumps([a.pk])},
            **self.HTMX,
        )
        self.assertFalse(RotatingShiftAssign.objects.filter(pk=a.pk).exists())

    def test_hr_deletes_shift_schedule(self):
        sched = EmployeeShiftSchedule.objects.filter(shift_id=self.shift_a).first()
        self.client_as("hr_manager").post(
            f"/employee-shift-schedule-delete/{sched.pk}/", **self.HTMX
        )
        self.assertFalse(EmployeeShiftSchedule.objects.filter(pk=sched.pk).exists())

    def test_manager_assigns_rotating_work_type_to_own_report(self):
        self.client_as("manager_of_one").post(
            "/rotating-work-type-assign-add/",
            {
                "employee_id": [self.report.pk],
                "rotating_work_type_id": self.rwt.pk,
                "start_date": (date.today() + timedelta(days=1)).isoformat(),
                "based_on": "after",
                "rotate_after_day": 5,
                "rotate_every_weekend": "monday",
                "rotate_every": "1",
            },
            **self.HTMX,
        )
        self.assertTrue(
            RotatingWorkTypeAssign.objects.filter(employee_id=self.report).exists()
        )


# ======================================================================
# Views that change data must check more than a login.
# ======================================================================

HX = {"HTTP_HX_REQUEST": "true"}


def grant(user, *codenames):
    for codename in codenames:
        app_label, code = codename.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=code)
        )


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Writers Co")
        cls.attacker_user = make_user("wr_attacker")
        cls.attacker = make_employee(
            company=cls.company, email="wr_a@test.horilla", user=cls.attacker_user
        )
        cls.victim_user = make_user("wr_victim")
        cls.victim = make_employee(
            company=cls.company, email="wr_v@test.horilla", user=cls.victim_user
        )
        cls.hr_user = make_user("wr_hr")
        cls.hr = make_employee(
            company=cls.company, email="wr_h@test.horilla", user=cls.hr_user
        )

    def setUp(self):
        clear_selected_company()

    def as_user(self, user):
        self.client.force_login(user)
        return self.client


class LoanTests(Base):
    def test_a_plain_employee_cannot_open_the_loan_form(self):
        response = self.as_user(self.attacker_user).get(reverse("create-loan"), **HX)
        self.assertTemplateNotUsed(response, "payroll/loan/form.html")

    def test_a_plain_employee_cannot_create_a_loan(self):
        start = date.today()
        data = {
            "title": "Free money",
            "employee_id": self.attacker.pk,
            "type": "loan",
            "loan_amount": 100000,
            "provided_date": start,
            "installments": 1,
            "installment_start_date": start,
            "description": "x",
        }
        self.as_user(self.attacker_user).post(reverse("create-loan"), data, **HX)
        self.assertFalse(LoanAccount.objects.filter(title="Free money").exists())
        # the control: the same request from HR works, so the form data is valid
        grant(self.hr_user, "payroll.add_loanaccount")
        self.as_user(self.hr_user).post(reverse("create-loan"), data, **HX)
        self.assertTrue(LoanAccount.objects.filter(title="Free money").exists())

    def test_hr_with_the_permission_gets_the_form(self):
        grant(self.hr_user, "payroll.add_loanaccount")
        response = self.as_user(self.hr_user).get(reverse("create-loan"), **HX)
        self.assertTemplateUsed(response, "payroll/loan/form.html")

    def test_editing_needs_the_change_permission(self):
        loan = LoanAccount.objects.create(
            title="Original",
            employee_id=self.victim,
            loan_amount=10,
            provided_date=date.today(),
            installments=1,
            installment_start_date=date.today(),
        )
        grant(self.hr_user, "payroll.add_loanaccount")  # add is not change
        url = reverse("create-loan") + f"?instance_id={loan.pk}"
        for user, expect_form in (
            (self.attacker_user, False),
            (self.hr_user, False),
        ):
            response = self.as_user(user).get(url, **HX)
            self.assertEqual(
                "payroll/loan/form.html" in [t.name for t in response.templates],
                expect_form,
            )
        grant(self.hr_user, "payroll.change_loanaccount")
        response = self.as_user(self.hr_user).get(url, **HX)
        self.assertTemplateUsed(response, "payroll/loan/form.html")


class PayslipStatusTests(Base):
    def _slip(self):
        return make_payslip(
            employee=self.victim,
            start_date=date.today() - timedelta(days=30),
            end_date=date.today(),
            status="draft",
        )

    def _post(self, user, slip, status):
        return self.as_user(user).post(
            reverse("payslip-status-update-no-id"),
            {"ids": json.dumps([slip.pk]), "status": status},
            **HX,
        )

    def test_a_plain_employee_cannot_set_a_payslip_status(self):
        slip = self._slip()
        self._post(self.attacker_user, slip, "paid")
        self.assertEqual(Payslip.objects.get(pk=slip.pk).status, "draft")

    def test_someone_with_the_permission_can(self):
        slip = self._slip()
        grant(self.hr_user, "payroll.change_payslip")
        self._post(self.hr_user, slip, "confirmed")
        self.assertEqual(Payslip.objects.get(pk=slip.pk).status, "confirmed")


class TicketClaimTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Department

        cls.dept = Department.objects.create(department="Support")
        cls.other_dept = Department.objects.create(department="Elsewhere")
        cls.attacker.employee_work_info.department_id = cls.other_dept
        cls.attacker.employee_work_info.save()
        cls.hr.employee_work_info.department_id = cls.dept
        cls.hr.employee_work_info.save()
        kind = TicketType.objects.create(title="IT", type="suggestion", prefix="IT")
        cls.ticket = Ticket.objects.create(
            title="Printer",
            employee_id=cls.victim,
            ticket_type=kind,
            description="broken",
            assigning_type="department",
            raised_on=str(cls.dept.pk),
        )

    def test_an_employee_the_ticket_was_not_raised_on_cannot_claim_it(self):
        response = self.as_user(self.attacker_user).post(
            reverse("claim-ticket", kwargs={"id": self.ticket.pk})
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertFalse(self.ticket.assigned_to.filter(pk=self.attacker.pk).exists())

    def test_an_employee_in_the_department_it_was_raised_on_can(self):
        self.as_user(self.hr_user).post(
            reverse("claim-ticket", kwargs={"id": self.ticket.pk})
        )
        self.assertTrue(self.ticket.assigned_to.filter(pk=self.hr.pk).exists())


class LeaveRequestEditTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = make_leave_type("Casual", 10)
        start = date.today() + timedelta(days=10)
        cls.pending = make_leave_request(
            employee=cls.victim,
            leave_type=cls.leave_type,
            start_date=start,
            end_date=start,
            status="requested",
        )
        cls.approved = make_leave_request(
            employee=cls.victim,
            leave_type=cls.leave_type,
            start_date=start + timedelta(days=5),
            end_date=start + timedelta(days=5),
            status="approved",
        )

    def _get(self, user, request):
        return self.as_user(user).get(
            reverse("user-request-update", kwargs={"pk": request.pk}), **HX
        )

    def test_another_employee_cannot_open_or_change_the_request(self):
        response = self._get(self.attacker_user, self.pending)
        self.assertNotIn(b"<form", response.content)
        self.as_user(self.attacker_user).post(
            reverse("user-request-update", kwargs={"pk": self.pending.pk}),
            {"description": "tampered", "employee_id": self.victim.pk},
            **HX,
        )
        self.assertEqual(
            LeaveRequest.objects.get(pk=self.pending.pk).description, "Test leave"
        )

    def test_the_owner_can_open_a_pending_request(self):
        response = self._get(self.victim_user, self.pending)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<form", response.content)

    def test_even_the_owner_cannot_reopen_an_approved_request(self):
        response = self._get(self.victim_user, self.approved)
        self.assertNotIn(b"<form", response.content)


class ObjectiveTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.manager_user = make_user("wr_manager")
        cls.manager = make_employee(
            company=cls.company, email="wr_m@test.horilla", user=cls.manager_user
        )
        cls.objective = Objective.objects.create(title="Grow", description="x")
        cls.objective.managers.add(cls.manager)
        today = date.today()
        cls.emp_objective = EmployeeObjective.objects.create(
            objective_id=cls.objective,
            employee_id=cls.victim,
            start_date=today,
            end_date=today + timedelta(days=30),
        )

    def _has_form(self, user, name, **kwargs):
        response = self.as_user(user).get(reverse(name, kwargs=kwargs), **HX)
        return response.status_code == 200 and b"<form" in response.content

    def test_a_plain_employee_gets_none_of_the_objective_forms(self):
        for name, kwargs in [
            ("objective-update", {"pk": self.objective.pk}),
            ("objective-creation", {}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
            ("create-employee-objective", {}),
        ]:
            with self.subTest(view=name):
                self.assertFalse(self._has_form(self.attacker_user, name, **kwargs))

    def test_an_objective_manager_can_change_their_own_objective(self):
        for name, kwargs in [
            ("objective-update", {"pk": self.objective.pk}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
        ]:
            with self.subTest(view=name):
                self.assertTrue(self._has_form(self.manager_user, name, **kwargs))

    def test_a_manager_of_one_objective_cannot_change_another(self):
        other = Objective.objects.create(title="Other", description="x")
        self.assertFalse(
            self._has_form(self.manager_user, "objective-update", pk=other.pk)
        )
        self.assertFalse(
            self._has_form(self.manager_user, "add-assignees", pk=other.pk)
        )

    def test_the_permission_holder_can_create_and_change(self):
        grant(
            self.hr_user,
            "pms.add_objective",
            "pms.change_objective",
            "pms.add_employeeobjective",
            "pms.change_employeeobjective",
        )
        for name, kwargs in [
            ("objective-creation", {}),
            ("objective-update", {"pk": self.objective.pk}),
            ("add-assignees", {"pk": self.objective.pk}),
            ("create-employee-objective", {}),
            ("update-employee-objective", {"pk": self.emp_objective.pk}),
        ]:
            with self.subTest(view=name):
                self.assertTrue(self._has_form(self.hr_user, name, **kwargs))


# ======================================================================
# Shift request, attendance comment/batch/activity and leave detail routes
# ======================================================================


class ShiftRequestScoping(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = make_shift("WSC2 Night")

    def _request(self, employee, reallocate_to=None):
        return ShiftRequest.objects.create(
            employee_id=employee,
            shift_id=self.shift,
            requested_date=TODAY,
            requested_till=TODAY,
            description="wsc2",
            reallocate_to=reallocate_to,
        )

    # BASE-14
    def test_base14_delete_denied_for_unrelated_employee(self):
        req = self._request(self.colleague)
        self.client_as("employee").post(f"/shift-request-delete/{req.pk}/", **self.HTMX)
        self.assertTrue(ShiftRequest.objects.filter(pk=req.pk).exists())

    def test_base14_unrelated_manager_cannot_delete(self):
        req = self._request(self.colleague)
        self.client_as("manager_of_one").post(
            f"/shift-request-delete/{req.pk}/", **self.HTMX
        )
        self.assertTrue(ShiftRequest.objects.filter(pk=req.pk).exists())

    def test_base14_owner_manager_and_hr_can_delete(self):
        own = self._request(self.report)
        self.client_as("report").post(f"/shift-request-delete/{own.pk}/", **self.HTMX)
        self.assertFalse(ShiftRequest.objects.filter(pk=own.pk).exists())
        managed = self._request(self.report)
        self.client_as("manager_of_one").post(
            f"/shift-request-delete/{managed.pk}/", **self.HTMX
        )
        self.assertFalse(ShiftRequest.objects.filter(pk=managed.pk).exists())
        other = self._request(self.colleague)
        self.client_as("hr_manager").post(
            f"/shift-request-delete/{other.pk}/", **self.HTMX
        )
        self.assertFalse(ShiftRequest.objects.filter(pk=other.pk).exists())

    # BASE-15
    def test_base15_unrelated_employee_cannot_approve_or_cancel(self):
        req = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("employee").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        self.client_as("employee").post(
            f"/shift-allocation-request-cancel/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)
        self.assertFalse(req.reallocate_canceled)

    def test_base15_requester_cannot_approve_own_request(self):
        req = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("colleague").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)

    def test_base15_requester_with_permission_cannot_approve_own_request(self):
        req = self._request(self.hr, reallocate_to=self.report)
        self.client_as("hr_manager").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)

    def test_base15_target_manager_and_hr_keep_access(self):
        mine = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("report").post(
            f"/shift-allocation-request-approve/{mine.pk}/", **self.HTMX
        )
        mine.refresh_from_db()
        self.assertTrue(mine.reallocate_approved)

        managed = self._request(self.report, reallocate_to=self.colleague)
        self.client_as("manager_of_one").post(
            f"/shift-allocation-request-approve/{managed.pk}/", **self.HTMX
        )
        managed.refresh_from_db()
        self.assertTrue(managed.reallocate_approved)

        declined = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("report").post(
            f"/shift-allocation-request-cancel/{declined.pk}/", **self.HTMX
        )
        declined.refresh_from_db()
        self.assertTrue(declined.reallocate_canceled)

        hr_req = self._request(self.colleague, reallocate_to=self.employee)
        self.client_as("hr_manager").post(
            f"/shift-allocation-request-approve/{hr_req.pk}/", **self.HTMX
        )
        hr_req.refresh_from_db()
        self.assertTrue(hr_req.reallocate_approved)


class AttendanceCommentBatchActivity(SecurityProofCase):
    def _att(self, employee, days_ago=2):
        return make_attendance(
            employee=employee,
            attendance_date=TODAY - datetime.timedelta(days=days_ago),
            validated=False,
        )

    def _comment(self, att, employee, text="private words"):
        return AttendanceRequestComment.objects.create(
            request_id=att, employee_id=employee, comment=text
        )

    # comments
    def test_comment_create_denied_on_another_employees_request(self):
        att = self._att(self.colleague)
        self.client_as("employee").post(
            f"/attendance/attendance-request-add-comment/{att.pk}/",
            {"comment": "intruder"},
            **self.HTMX,
        )
        self.assertFalse(
            AttendanceRequestComment.objects.filter(request_id=att).exists()
        )

    def test_comment_create_by_owner_manager_and_hr(self):
        own = self._att(self.report)
        for persona in ("report", "manager_of_one"):
            self.client_as(persona).post(
                f"/attendance/attendance-request-add-comment/{own.pk}/",
                {"comment": f"from {persona}"},
                **self.HTMX,
            )
        self.assertEqual(
            AttendanceRequestComment.objects.filter(request_id=own).count(), 2
        )
        other = self._att(self.colleague)
        self.client_as("hr_manager").post(
            f"/attendance/attendance-request-add-comment/{other.pk}/",
            {"comment": "from hr"},
            **self.HTMX,
        )
        self.assertTrue(
            AttendanceRequestComment.objects.filter(request_id=other).exists()
        )

    def test_comment_view_denied_on_another_employees_request(self):
        att = self._att(self.colleague)
        self._comment(att, self.colleague, "secret remark")
        r = self.client_as("employee").get(
            f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
        )
        self.assertNotLeaked(r, "secret remark")

    def test_comment_view_allowed_for_owner_and_manager(self):
        att = self._att(self.report)
        self._comment(att, self.report, "visible remark")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self.client_as(persona).get(
                f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
            )
            self.assertIn("visible remark", r.content.decode(), persona)

    def test_comment_file_upload_only_on_own_requests_comment(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        mine = self._att(self.report)
        theirs = self._att(self.colleague)
        foreign_comment = self._comment(theirs, self.colleague)
        self.client_as("report").post(
            f"/attendance/attendance-request-view-comment/{mine.pk}/"
            f"?comment_id={foreign_comment.pk}",
            {"files": SimpleUploadedFile("a.txt", b"x")},
            **self.HTMX,
        )
        self.assertEqual(foreign_comment.files.count(), 0)

    def test_comment_file_upload_on_own_comment_still_works(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        mine = self._att(self.report)
        comment = self._comment(mine, self.report)
        self.client_as("report").post(
            f"/attendance/attendance-request-view-comment/{mine.pk}/"
            f"?comment_id={comment.pk}",
            {"files": SimpleUploadedFile("a.txt", b"x")},
            **self.HTMX,
        )
        self.assertEqual(comment.files.count(), 1)

    def test_comment_delete_denied_for_unrelated_employee(self):
        att = self._att(self.colleague)
        comment = self._comment(att, self.colleague)
        response = self.client_as("employee").post(
            f"/attendance/attendance-request-delete-comment/{comment.pk}/",
            **self.HTMX,
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertTrue(AttendanceRequestComment.objects.filter(pk=comment.pk).exists())

    def test_comment_file_delete_scoped(self):
        att = self._att(self.colleague)
        comment = self._comment(att, self.colleague)
        f = AttendanceRequestFile.objects.create(file="x.txt")
        comment.files.add(f)
        self.client_as("employee").post(
            f"/attendance/delete-comment-file/?ids={f.pk}&request_id={att.pk}",
            **self.HTMX,
        )
        self.assertTrue(AttendanceRequestFile.objects.filter(pk=f.pk).exists())
        self.client_as("hr_manager").post(
            f"/attendance/delete-comment-file/?ids={f.pk}&request_id={att.pk}",
            **self.HTMX,
        )
        self.assertFalse(AttendanceRequestFile.objects.filter(pk=f.pk).exists())

    # add to batch
    def test_add_to_batch_only_in_scope(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch")
        mine = self._att(self.report)
        other = self._att(self.colleague)
        self.client_as("manager_of_one").post(
            f"/attendance/attendance-add-to-batch/?ids=[{mine.pk},{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        mine.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(mine.batch_attendance_id_id, batch.pk)
        self.assertIsNone(other.batch_attendance_id_id)

    def test_add_to_batch_employee_cannot_touch_others(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch two")
        other = self._att(self.colleague)
        self.client_as("employee").post(
            f"/attendance/attendance-add-to-batch/?ids=[{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        other.refresh_from_db()
        self.assertIsNone(other.batch_attendance_id_id)

    def test_add_to_batch_hr_can(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch three")
        other = self._att(self.colleague)
        self.client_as("hr_manager").post(
            f"/attendance/attendance-add-to-batch/?ids=[{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        other.refresh_from_db()
        self.assertEqual(other.batch_attendance_id_id, batch.pk)

    # activity
    def _activity(self, employee):
        from base.models import EmployeeShiftDay

        day, _created = EmployeeShiftDay.objects.get_or_create(day="monday")
        return AttendanceActivity.objects.create(
            employee_id=employee,
            shift_day=day,
            attendance_date=TODAY - datetime.timedelta(days=1),
            clock_in_date=TODAY - datetime.timedelta(days=1),
            clock_in=datetime.time(9, 0),
            clock_out_date=TODAY - datetime.timedelta(days=1),
            clock_out=datetime.time(17, 0),
        )

    def test_activity_detail_denied_for_other_employee(self):
        act = self._activity(self.colleague)
        r = self.client_as("employee").get(
            f"/attendance/attendance-activity-single-view/{act.pk}/", **self.HTMX
        )
        self.assertNotLeaked(r, "Colleague Proof")

    def test_activity_detail_allowed_for_owner_manager_hr(self):
        act = self._activity(self.report)
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self.client_as(persona).get(
                f"/attendance/attendance-activity-single-view/{act.pk}/", **self.HTMX
            )
            self.assertIn("Report Proof", r.content.decode(), persona)

    def test_activity_select_ids_scoped(self):
        mine = self._activity(self.employee)
        other = self._activity(self.colleague)
        r = self.client_as("employee").get(
            "/attendance/activity-attendance-select/?page=all", **self.HTMX
        )
        ids = r.json()["employee_ids"]
        self.assertIn(str(mine.pk), ids)
        self.assertNotIn(str(other.pk), ids)
        # Without page=all the id list used to carry every employee's rows.
        r = self.client_as("employee").get(
            "/attendance/activity-attendance-select/", **self.HTMX
        )
        self.assertNotIn(str(other.pk), r.json()["employee_ids"])


class LeaveDetailScoping(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = make_leave_type("WSC2 Annual")

    def _leave(self, employee, text):
        req = make_leave_request(
            employee=employee,
            leave_type=self.leave_type,
            start_date=TODAY + datetime.timedelta(days=30),
            end_date=TODAY + datetime.timedelta(days=30),
            status="requested",
        )
        type(req).objects.filter(pk=req.pk).update(description=text)
        return req

    def _detail(self, persona, url):
        return self.client_as(persona).get(url, **self.HTMX)

    def test_my_leave_detail_denied_for_other_employee(self):
        req = self._leave(self.colleague, "medical reason alpha")
        r = self._detail("employee", f"/leave/my-leave-request-detail-view/{req.pk}/")
        self.assertNotLeaked(r, "medical reason alpha")

    def test_my_leave_detail_allowed_for_owner_manager_hr(self):
        req = self._leave(self.report, "medical reason beta")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/my-leave-request-detail-view/{req.pk}/")
            self.assertIn("medical reason beta", r.content.decode(), persona)

    def test_leave_requests_detail_denied_for_unrelated_manager(self):
        req = self._leave(self.colleague, "medical reason gamma")
        r = self._detail(
            "manager_of_one", f"/leave/leave-requests-detail-view/{req.pk}/"
        )
        self.assertNotLeaked(r, "medical reason gamma")

    def test_leave_requests_detail_allowed_for_manager_and_hr(self):
        req = self._leave(self.report, "medical reason delta")
        for persona in ("manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/leave-requests-detail-view/{req.pk}/")
            self.assertIn("medical reason delta", r.content.decode(), persona)

    def test_assigned_leave_detail_scoped(self):
        from leave.models import AvailableLeave

        mine = make_available_leave(employee=self.report, leave_type=self.leave_type)
        other = make_available_leave(
            employee=self.colleague, leave_type=self.leave_type
        )
        r = self._detail(
            "manager_of_one", f"/leave/available-leave-single-view/{other.pk}/"
        )
        self.assertNotLeaked(r, "Colleague Proof")
        r = self._detail(
            "manager_of_one", f"/leave/available-leave-single-view/{mine.pk}/"
        )
        self.assertIn("Report Proof", r.content.decode())
        r = self._detail(
            "hr_manager", f"/leave/available-leave-single-view/{other.pk}/"
        )
        self.assertIn("Colleague Proof", r.content.decode())
        self.assertTrue(AvailableLeave.objects.filter(pk=other.pk).exists())

    def _allocation(self, employee, text):
        from leave.models import LeaveAllocationRequest

        return LeaveAllocationRequest.objects.create(
            leave_type_id=self.leave_type,
            employee_id=employee,
            requested_days=2,
            description=text,
        )

    def test_allocation_detail_denied_for_other_employee(self):
        req = self._allocation(self.colleague, "allocation note one")
        for url in (
            f"/leave/detail-leave-allocation-request/{req.pk}/",
            f"/leave/leave-allocation-request-detail-view/{req.pk}/",
            f"/leave/leave-allocation-request-single-view/{req.pk}/",
        ):
            r = self._detail("employee", url)
            self.assertNotLeaked(r, "allocation note one")

    def test_allocation_detail_allowed_for_owner_manager_hr(self):
        req = self._allocation(self.report, "allocation note two")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(
                persona, f"/leave/leave-allocation-request-detail-view/{req.pk}/"
            )
            self.assertIn("allocation note two", r.content.decode(), persona)

    def _comp(self, employee, text):
        from leave.models import (
            CompensatoryLeaveRequest,
            LeaveGeneralSetting,
            LeaveType,
        )

        LeaveType.objects.get_or_create(
            name="WSC2 Comp", total_days=0, is_compensatory_leave=True
        )
        LeaveGeneralSetting.objects.all().delete()
        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        return CompensatoryLeaveRequest.objects.create(
            leave_type_id=self.leave_type,
            employee_id=employee,
            requested_days=1,
            description=text,
        )

    def test_comp_off_detail_denied_for_other_employee(self):
        req = self._comp(self.colleague, "comp note one")
        for url in (
            f"/leave/my-compensatory-detail-view/{req.pk}/",
            f"/leave/compensatory-detail-view/{req.pk}/",
        ):
            r = self._detail("employee", url)
            self.assertNotLeaked(r, "comp note one")

    def test_comp_off_detail_allowed_for_owner_manager_hr(self):
        req = self._comp(self.report, "comp note two")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/compensatory-detail-view/{req.pk}/")
            self.assertIn("comp note two", r.content.decode(), persona)
