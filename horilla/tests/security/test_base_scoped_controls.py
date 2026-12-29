"""Legitimate access kept by the base shift/work-type scoping fix.

Controls for ShiftFamilyProof (test_proof_g3): the real reporting manager and
HR with the permission can still act; nobody else can.
"""

import json
from datetime import date, timedelta

from base.models import (
    EmployeeShiftSchedule,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    WorkType,
)
from horilla.testkit import make_shift
from horilla.tests.security.base import SecurityProofCase


class BaseScopedControls(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift_a = make_shift("Control Day")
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
        # Without a company it would belong to every company.
        self.shift_a.company_id.set([self.company_a])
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
