"""Proof tests, group 3: leave / attendance / shift findings.

Each test asserts the SECURE behaviour. On unfixed code a failing test is the
proof that the finding is real.
"""

import json
from datetime import date, timedelta

from django.apps import apps

from base.models import (
    EmployeeShiftSchedule,
    PenaltyAccounts,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    WorkType,
)
from horilla.testkit import make_shift
from horilla.testkit.factories import (
    make_attendance,
    make_available_leave,
    make_leave_request,
    make_leave_type,
)
from horilla.tests.security.base import SecurityProofCase
from leave.models import AvailableLeave, LeaveGeneralSetting, LeaveRequest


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
        self.client_as("manager_of_one").get(
            f"/leave/approve-compensatory-leave/{comp.pk}/", **self.HTMX
        )
        comp.refresh_from_db()
        self.assertEqual(comp.status, "requested")
        bal = AvailableLeave.objects.get(
            employee_id=self.manager, leave_type_id=comp_type
        )
        self.assertEqual(bal.available_days, 0)

    def test_exploit_H9_unscoped(self):
        """Manager of one approves a non-report colleague's compensatory leave."""
        comp, comp_type = self._comp_setup(self.colleague, days=3)
        self.client_as("manager_of_one").get(
            f"/leave/approve-compensatory-leave/{comp.pk}/", **self.HTMX
        )
        comp.refresh_from_db()
        self.assertEqual(comp.status, "requested")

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
