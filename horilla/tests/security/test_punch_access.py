"""Punches, fix requests and bulk resolve: who may change whose, and that a request is answered once."""

import json
from datetime import datetime, time, timedelta

from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from attendance.methods import bulk_resolve as engine
from attendance.methods.punch_pairing import pair_employee
from attendance.models import (
    Attendance,
    PunchBulkRun,
    PunchChange,
    PunchFixRequest,
    PunchLog,
)
from attendance.views import punch_fix
from horilla.tests.security.base import SecurityProofCase

FORMAT = "%Y-%m-%dT%H:%M:%S"
HTMX = {"HTTP_HX_REQUEST": "true"}


class PunchAccessCase(SecurityProofCase):
    def setUp(self):
        self.day = timezone.localdate() - timedelta(days=3)

    def at(self, hour):
        return timezone.make_aware(datetime.combine(self.day, time(hour)))

    def punches(self, employee):
        """A day of one check in and one check out, paired."""
        made = [
            PunchLog.record(employee, self.at(9), PunchLog.IN, source="biometric"),
            PunchLog.record(employee, self.at(17), PunchLog.OUT, source="biometric"),
        ]
        pair_employee(employee, attendance=True)
        return made

    def later(self, punch):
        return [
            {
                "op": "update",
                "id": punch.pk,
                "code": PunchLog.OUT,
                "time": self.at(18).strftime(FORMAT),
            }
        ]

    def request_for(self, employee):
        _came, left = self.punches(employee)
        changes = punch_fix.build_changes(employee, self.later(left))
        fix = PunchFixRequest.objects.create(
            employee_id=employee, day=self.day, reason="Forgot", changes=changes
        )
        return fix, left

    def hour(self, punch):
        punch.refresh_from_db()
        return timezone.localtime(punch.punch_time).hour

    def answer(self, persona, fix, action="approve", **data):
        return self.client_as(persona).post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": action, **data},
            **HTMX,
        )

    def give_role(self, user, company, *codenames):
        """A role in one company, and nothing in the others."""
        from base.models import CompanyGroupAssignment

        group = Group.objects.create(name=f"{user.pk} in {company.pk}")
        group.permissions.set(
            Permission.objects.filter(
                content_type__app_label="attendance", codename__in=codenames
            )
        )
        CompanyGroupAssignment.objects.create(user=user, company=company, group=group)
        return group


class FixRequestTests(PunchAccessCase):
    def test_nobody_answers_the_own_request(self):
        fix, left = self.request_for(self.hr)
        self.answer("hr_manager", fix)
        self.client_as("hr_manager").post(
            reverse("punch-fix-bulk"), {"ids": json.dumps([fix.pk])}, **HTMX
        )
        fix.refresh_from_db()
        self.assertEqual(fix.status, PunchFixRequest.REQUESTED)
        self.assertEqual(self.hour(left), 17)

    def test_control_hr_and_the_reporting_manager_answer(self):
        for persona, employee in (
            ("hr_manager", self.colleague),
            ("manager_of_one", self.report),
        ):
            with self.subTest(persona=persona):
                fix, left = self.request_for(employee)
                self.answer(persona, fix)
                fix.refresh_from_db()
                self.assertEqual(fix.status, PunchFixRequest.APPROVED)
                self.assertEqual(self.hour(left), 18)

    def test_others_neither_see_nor_answer_a_request(self):
        fix, left = self.request_for(self.colleague)
        for persona in ("employee", "manager_of_one", "other_company_employee"):
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.client_as(persona).get(
                        reverse("punch-fix-review", args=[fix.pk]), **HTMX
                    )
                )
                self.assertDenied(self.answer(persona, fix))
        self.assertEqual(self.hour(left), 17)

    def test_the_own_decision_of_a_superuser_is_recorded(self):
        from auditlog.models import LogEntry

        fix, left = self.request_for(self.superuser)
        self.answer("superuser", fix)
        self.assertEqual(self.hour(left), 18)
        entries = LogEntry.objects.get_for_object(fix)
        self.assertTrue(
            any("Decision on the own request" in (e.changes or {}) for e in entries)
        )

    def test_a_request_is_answered_once(self):
        """The second of two answers that were opened at the same time is refused."""
        fix, _left = self.request_for(self.colleague)
        opened_twice = PunchFixRequest.objects.get(pk=fix.pk)
        self.answer("hr_manager", fix, "reject", note="No")
        for late in (
            lambda: punch_fix.change_waiting(
                opened_twice, status=PunchFixRequest.CANCELLED
            ),
            lambda: punch_fix.reject(self.super_user, opened_twice, "x"),
            lambda: punch_fix._approve(None, opened_twice)[0],
        ):
            self.assertFalse(late())
        fix.refresh_from_db()
        self.assertEqual(fix.status, PunchFixRequest.REJECTED)

    def test_a_role_counts_in_its_own_company_only(self):
        """With "All my companies" selected, the role of company B answers nobody of company A."""
        self.hr_user.user_permissions.clear()
        self.give_role(
            self.hr_user, self.company_b, "change_attendance", "view_attendance"
        )
        self.give_role(self.hr_user, self.company_a, "view_attendance")
        mine, _left = self.request_for(self.other)
        theirs, left = self.request_for(self.colleague)
        client = self.client_as("hr_manager")
        client.get("/")
        session = client.session
        session["selected_company"] = "all"
        session.save()
        for fix in (mine, theirs):
            client.post(
                reverse("punch-fix-review", args=[fix.pk]),
                {"action": "approve"},
                **HTMX,
            )
            fix.refresh_from_db()
        self.assertEqual(theirs.status, PunchFixRequest.REQUESTED)
        self.assertEqual(mine.status, PunchFixRequest.APPROVED)
        self.assertEqual(self.hour(left), 17)


class EditorTests(PunchAccessCase):
    def test_the_own_punches_are_not_edited_directly(self):
        _came, left = self.punches(self.hr)
        address = reverse("punch-log-resolve", args=[left.pk])
        client = self.client_as("hr_manager")
        for data in (
            {"action": "batch", "ops": json.dumps(self.later(left))},
            {"action": "save", "punch_time": self.at(18).strftime(FORMAT)},
            {"action": "flip"},
            {"action": "delete"},
        ):
            client.post(address, data, **HTMX)
        client.post(
            reverse("punch-log-bulk-delete"), {"ids": json.dumps([left.pk])}, **HTMX
        )
        attendance = Attendance.objects.get(employee_id=self.hr)
        client.post(
            reverse("attendance-regularize", args=[attendance.pk]),
            {"action": "batch", "ops": json.dumps(self.later(left))},
            **HTMX,
        )
        self.assertEqual(self.hour(left), 17)
        self.assertEqual(left.punch_code, PunchLog.OUT)
        self.assertIsNone(left.archived_at)
        self.assertFalse(PunchChange.objects.exists())

    def test_control_hr_edits_the_punches_of_others(self):
        _came, left = self.punches(self.colleague)
        client = self.client_as("hr_manager")
        client.post(
            reverse("punch-log-resolve", args=[left.pk]),
            {"action": "batch", "ops": json.dumps(self.later(left))},
            **HTMX,
        )
        self.assertEqual(self.hour(left), 18)
        client.post(
            reverse("punch-log-bulk-delete"), {"ids": json.dumps([left.pk])}, **HTMX
        )
        left = PunchLog.with_archived.get(pk=left.pk)
        self.assertIsNotNone(left.archived_at)

    def test_a_manager_opens_only_the_days_of_the_own_team(self):
        self.punches(self.report)
        self.punches(self.colleague)
        client = self.client_as("manager_of_one")
        for employee, allowed in ((self.report, True), (self.colleague, False)):
            attendance = Attendance.objects.get(employee_id=employee)
            page = client.get(
                reverse("attendance-regularize", args=[attendance.pk]), **HTMX
            )
            days = client.get(
                reverse("attendance-regularize-days", args=[employee.pk]),
                {"end": self.day.isoformat(), "current": self.day.isoformat()},
                **HTMX,
            )
            with self.subTest(employee=str(employee)):
                self.assertEqual(b'id="pr-data"' in page.content, allowed)
                self.assertEqual(days.status_code, 200 if allowed else 403)


class BulkResolveTests(PunchAccessCase):
    def test_a_run_is_shown_to_and_undone_by_the_one_who_started_it(self):
        self.punches(self.colleague)
        run = PunchBulkRun.objects.create(
            token="a" * 32,
            rows=[{"employee": self.colleague.pk, "day": self.day.isoformat()}],
            created_by=self.hr_user,
        )
        Attendance.objects.filter(employee_id=self.colleague).update(punch_locked=True)
        self.assertEqual(engine.run_of(self.hr_user, run.token), run)
        self.assertEqual(engine.run_of(self.super_user, run.token), run)
        self.assertIsNone(engine.run_of(self.manager_user, run.token))
        self.client_as("manager_of_one").post(
            reverse("bulk-resolve-attendance"),
            {"step": "undo", "token": run.token},
            **HTMX,
        )
        run.refresh_from_db()
        self.assertFalse(run.undone)
        self.assertTrue(Attendance.objects.get(employee_id=self.colleague).punch_locked)

    def test_the_own_days_are_left_out(self):
        PunchLog.record(self.hr, self.at(9), PunchLog.IN, source="biometric")
        pair_employee(self.hr, attendance=True)
        attendance = Attendance.objects.get(employee_id=self.hr)
        page = self.client_as("hr_manager").post(
            reverse("bulk-resolve-attendance"),
            {"step": "review", "ids": json.dumps([attendance.pk])},
            **HTMX,
        )
        self.assertEqual(
            [str(why) for _a, why in page.context["refused"]], ["Your Own Attendance"]
        )


class DayDecisionTests(PunchAccessCase):
    def test_an_open_or_conflicting_day_is_not_validated(self):
        from attendance.methods import decisions

        PunchLog.record(self.colleague, self.at(9), PunchLog.IN, source="biometric")
        pair_employee(self.colleague, attendance=True)
        attendance = Attendance.objects.get(employee_id=self.colleague)
        with self.assertRaises(decisions.Refused):
            decisions.validate(self.hr_user, attendance)
        PunchLog.record(self.colleague, self.at(17), PunchLog.OUT, source="biometric")
        pair_employee(self.colleague, attendance=True)
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_validated=False, punch_locked=False
        )
        attendance = decisions.validate(self.hr_user, attendance)
        self.assertTrue(attendance.attendance_validated)
        self.assertTrue(attendance.punch_locked)
