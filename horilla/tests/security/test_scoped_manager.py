"""The shared record-level manager check (WS-C)."""

from datetime import date

from django.http import HttpResponse
from django.test import RequestFactory

from attendance.models import Attendance
from horilla.decorators import can_act_on_employee, scoped_ids, scoped_manager_can_enter
from horilla.testkit.factories import make_attendance
from horilla.tests.security.base import SecurityProofCase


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
