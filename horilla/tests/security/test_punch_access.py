"""Punches, fix requests and bulk resolve: who may change whose, and that a request is answered once."""

import json
from datetime import datetime, time, timedelta

from django.contrib.auth.models import Group, Permission
from django.urls import reverse
from django.utils import timezone

from attendance.methods import bulk_resolve as engine
from attendance.methods import decisions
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
        changes = punch_fix.build_changes(employee, self.later(left), self.day)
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
            {"action": action, "version": fix.version, **data},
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
            reverse("punch-fix-bulk"),
            {
                "ids": json.dumps([fix.pk]),
                "versions": json.dumps({fix.pk: fix.version}),
            },
            **HTMX,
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
            lambda: punch_fix._approve(None, opened_twice, seen=opened_twice.version)[
                0
            ],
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
                {"action": "approve", "version": fix.version},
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


class OneDayTests(PunchAccessCase):
    """A request and an editor change the day they are opened on, and no other approved day."""

    def on(self, days, hour):
        day = self.day + timedelta(days=days)
        return timezone.make_aware(datetime.combine(day, time(hour)))

    def locked_next_day(self, employee):
        """The day after, approved with 9 to 17; a later punch came in once it was approved."""
        left = [
            PunchLog.record(employee, self.on(1, hour), code, source="biometric")
            for hour, code in ((9, PunchLog.IN), (17, PunchLog.OUT))
        ][1]
        pair_employee(employee, attendance=True)
        Attendance.objects.filter(
            employee_id=employee, attendance_date=self.day + timedelta(days=1)
        ).update(attendance_validated=True, punch_locked=True)
        PunchLog.record(employee, self.on(1, 20), PunchLog.OUT, source="biometric")
        return left

    def next_day(self, employee):
        return Attendance.objects.get(
            employee_id=employee, attendance_date=self.day + timedelta(days=1)
        )

    def ask(self, employee, ops):
        return self.client_as("report").post(
            reverse("punch-fix-request"),
            {
                "day": self.day.isoformat(),
                "reason": "Forgot",
                "ops": json.dumps(ops),
            },
            **HTMX,
        )

    def add(self, *moments):
        codes = (PunchLog.IN, PunchLog.OUT)
        return [
            {"op": "add", "code": codes[n % 2], "time": moment.strftime(FORMAT)}
            for n, moment in enumerate(moments)
        ]

    def test_a_request_adds_no_punch_to_a_day_far_from_its_own(self):
        for days in (-365, -2, 2):
            with self.subTest(days=days):
                self.ask(self.report, self.add(self.on(days, 9), self.on(days, 17)))
                self.assertFalse(PunchFixRequest.objects.exists())
        self.ask(self.report, self.add(self.on(0, 9), self.on(0, 17)))
        self.assertEqual(PunchFixRequest.objects.get().status, "requested")

    def test_a_request_changes_no_punch_of_another_day(self):
        self.punches(self.report)
        old = PunchLog.record(
            self.report, self.on(-10, 17), PunchLog.OUT, source="biometric"
        )
        for op in (
            {"op": "delete", "id": old.pk},
            {
                "op": "update",
                "id": old.pk,
                "code": PunchLog.OUT,
                "time": self.on(0, 18).strftime(FORMAT),
            },
        ):
            with self.subTest(op=op["op"]):
                self.ask(self.report, [op])
                self.assertFalse(PunchFixRequest.objects.exists())

    def test_an_approval_leaves_the_other_approved_days_as_they_are(self):
        fix, left = self.request_for(self.report)
        self.locked_next_day(self.report)
        before = self.next_day(self.report)
        self.answer("manager_of_one", fix)
        fix.refresh_from_db()
        self.assertEqual(fix.status, PunchFixRequest.APPROVED)
        self.assertEqual(self.hour(left), 18)
        after = self.next_day(self.report)
        self.assertTrue(after.attendance_validated)
        self.assertEqual(
            (after.attendance_worked_hour, after.attendance_clock_out),
            (before.attendance_worked_hour, before.attendance_clock_out),
        )

    def test_the_editor_of_one_day_does_not_change_an_approved_day(self):
        self.punches(self.report)
        left = self.locked_next_day(self.report)
        attendance = Attendance.objects.get(
            employee_id=self.report, attendance_date=self.day
        )
        Attendance.objects.filter(pk=attendance.pk).update(
            punch_locked=False, attendance_validated=False
        )
        for op in (
            {"op": "delete", "id": left.pk},
            {
                "op": "update",
                "id": left.pk,
                "code": PunchLog.OUT,
                "time": self.on(1, 19).strftime(FORMAT),
            },
        ):
            with self.subTest(op=op["op"]):
                self.client_as("manager_of_one").post(
                    reverse("attendance-regularize", args=[attendance.pk]),
                    {"action": "batch", "ops": json.dumps([op])},
                    **HTMX,
                )
                self.assertEqual(self.hour(left), 17)
                self.assertFalse(PunchLog.with_archived.get(pk=left.pk).is_archived)

    def test_a_punch_handed_to_an_approved_day_is_not_changed_on_its_date(self):
        _came, left = self.punches(self.colleague)
        self.locked_next_day(self.colleague)
        Attendance.objects.filter(
            employee_id=self.colleague, attendance_date=self.day
        ).update(punch_locked=False)
        PunchLog.objects.filter(pk=left.pk).update(
            assigned_day=self.day + timedelta(days=1)
        )
        for action in ("flip", "delete", "save"):
            with self.subTest(action=action):
                self.client_as("hr_manager").post(
                    reverse("punch-log-resolve", args=[left.pk]),
                    {
                        "action": action,
                        "punch_code": PunchLog.IN,
                        "punch_time": self.on(0, 16).strftime(FORMAT),
                    },
                    **HTMX,
                )
                self.assertEqual(self.hour(left), 17)
                self.assertEqual(left.punch_code, PunchLog.OUT)
                self.assertFalse(PunchLog.with_archived.get(pk=left.pk).is_archived)

    def test_a_request_changed_meanwhile_is_not_approved_as_it_was(self):
        fix, left = self.request_for(self.report)
        seen = PunchFixRequest.objects.get(pk=fix.pk)
        changes = [dict(fix.changes[0], time=self.at(22).strftime(FORMAT))]
        PunchFixRequest.objects.filter(pk=fix.pk).update(changes=changes)
        request = self.client_as("manager_of_one").get("/").wsgi_request
        done, _text = punch_fix._approve(request, seen, seen=seen.version)
        self.assertFalse(done)
        self.assertEqual(self.hour(left), 17)

    def test_the_figures_count_a_punch_handed_to_the_day(self):
        PunchLog.record(self.report, self.at(21), PunchLog.IN, source="biometric")
        out = PunchLog.record(
            self.report, self.on(1, 5), PunchLog.OUT, source="biometric"
        )
        ops = [{"op": "assign", "id": out.pk, "day": self.day.isoformat()}]
        punch_fix.build_changes(self.report, ops, self.day)
        figures = punch_fix.summarize(self.report, self.day, ops)
        self.assertEqual(figures["worked"], timedelta(hours=8))

    def test_the_year_of_a_change_is_shown(self):
        fix, _left = self.request_for(self.report)
        rows = punch_fix.describe(fix.changes)
        self.assertIn(str(self.day.year), rows[0][1])

    def test_an_edit_of_an_unknown_kind_is_refused(self):
        self.punches(self.report)
        left = self.locked_next_day(self.report)
        attendance = Attendance.objects.get(
            employee_id=self.report, attendance_date=self.day
        )
        Attendance.objects.filter(pk=attendance.pk).update(punch_locked=False)
        op = {"op": "x", "id": left.pk, "code": 1, "time": self.at(23).strftime(FORMAT)}
        self.client_as("manager_of_one").post(
            reverse("attendance-regularize", args=[attendance.pk]),
            {"action": "batch", "ops": json.dumps([op])},
            **HTMX,
        )
        self.assertEqual(self.hour(left), 17)

    def test_an_approval_from_the_list_is_for_the_version_on_it(self):
        fix, left = self.request_for(self.report)
        shown = fix.version
        fix.changes = [dict(fix.changes[0], time=self.at(22).strftime(FORMAT))]
        fix.save()
        for version in (shown, ""):
            self.answer("manager_of_one", fix, version=version)
        for versions in ({fix.pk: shown}, {}):
            self.client_as("manager_of_one").post(
                reverse("punch-fix-bulk"),
                {"ids": json.dumps([fix.pk]), "versions": json.dumps(versions)},
                **HTMX,
            )
        self.assertEqual(self.hour(left), 17)
        self.answer("manager_of_one", fix)
        self.assertEqual(self.hour(left), 22)

    def test_an_editor_takes_no_time_that_is_still_to_come(self):
        self.punches(self.report)
        attendance = Attendance.objects.get(
            employee_id=self.report, attendance_date=self.day
        )
        Attendance.objects.filter(pk=attendance.pk).update(punch_locked=False)
        self.client_as("manager_of_one").post(
            reverse("attendance-regularize", args=[attendance.pk]),
            {"action": "batch", "ops": json.dumps(self.add(self.on(30, 9)))},
            **HTMX,
        )
        self.assertEqual(PunchLog.objects.filter(employee_id=self.report).count(), 2)

    def test_edits_of_the_wrong_shape_are_refused(self):
        client = self.client_as("report")
        for data in (
            {"day": self.day.isoformat(), "reason": "x", "ops": "[1]"},
            {"day": self.day.isoformat(), "reason": "x", "ops": "{}"},
            {"days": json.dumps({self.day.isoformat(): 1}), "reason": "x"},
            {"day": self.day.isoformat(), "reason": "x", "employee": "\u00b2"},
        ):
            with self.subTest(data=data):
                page = client.post(reverse("punch-fix-request"), data, **HTMX)
                self.assertEqual(page.status_code, 200)
        self.assertFalse(PunchFixRequest.objects.exists())


class ClosedDayTests(PunchAccessCase):
    """A day a person validated is not changed by a punch, an old request or the undo of a run."""

    def attendance(self, employee):
        return Attendance.objects.get(employee_id=employee, attendance_date=self.day)

    def test_a_punch_does_not_undo_a_correction_typed_in(self):
        from attendance.forms import save_typed_in
        from horilla.horilla_middlewares import _thread_locals

        PunchLog.record(self.report, self.at(9), PunchLog.IN, source="biometric")
        pair_employee(self.report, attendance=True)
        record = self.attendance(self.report)
        record.attendance_clock_out_date = self.day
        record.attendance_clock_out = time(17)
        record.attendance_worked_hour = "08:00"
        record.attendance_validated = True
        before = getattr(_thread_locals, "request", None)
        _thread_locals.request = type("R", (), {"user": self.hr_user})()
        try:
            save_typed_in(record)
        finally:
            _thread_locals.request = before
        PunchLog.record(
            self.report,
            self.at(9) + timedelta(days=1),
            PunchLog.IN,
            source="biometric",
        )
        pair_employee(
            self.report, since=self.at(9) + timedelta(days=1), attendance=True
        )
        record = self.attendance(self.report)
        self.assertTrue(record.attendance_validated)
        self.assertEqual(record.attendance_worked_hour, "08:00")

    def test_approved_overtime_closes_the_day_one_by_one_and_in_bulk(self):
        for employee, approve in (
            (self.report, decisions.approve_overtime),
            (self.colleague, lambda by, day: decisions.approve_overtimes(by, [day])),
        ):
            self.punches(employee)
            Attendance.objects.filter(employee_id=employee).update(
                attendance_validated=True,
                attendance_overtime_approve=False,
                punch_locked=False,
            )
            approve(self.hr_user, self.attendance(employee))
            day = self.attendance(employee)
            self.assertTrue(day.attendance_overtime_approve and day.punch_locked)

    def test_the_upgrade_closes_the_days_already_validated(self):
        from importlib import import_module

        from django.apps import apps

        for employee, values in (
            (self.report, {"attendance_validated": True}),
            (
                self.colleague,
                {"attendance_validated": False, "attendance_overtime_approve": True},
            ),
            (self.employee, {"attendance_validated": False}),
        ):
            self.punches(employee)
            Attendance.objects.filter(employee_id=employee).update(
                punch_locked=False, **values
            )
        import_module("attendance.migrations.0018_lock_validated_days").lock(apps, None)
        self.assertEqual(
            [
                self.attendance(employee).punch_locked
                for employee in (self.report, self.colleague, self.employee)
            ],
            [True, True, False],
        )

    def test_typed_hours_that_wait_are_not_validated_with_a_punch_request(self):
        fix, left = self.request_for(self.report)
        Attendance.objects.filter(employee_id=self.report).update(
            attendance_worked_hour="16:00",
            attendance_validated=False,
            punch_locked=False,
            is_validate_request=True,
        )
        self.answer("manager_of_one", fix)
        fix.refresh_from_db()
        self.assertEqual(fix.status, PunchFixRequest.REQUESTED)
        self.assertFalse(self.attendance(self.report).attendance_validated)
        self.assertEqual(self.hour(left), 17)

    def test_an_imported_punch_needs_the_delete_permission(self):
        came, _left = self.punches(self.report)
        PunchLog.objects.filter(employee_id=self.report).update(source="import")
        Attendance.objects.filter(employee_id=self.report).update(punch_locked=False)
        self.client_as("manager_of_one").post(
            reverse("attendance-regularize", args=[self.attendance(self.report).pk]),
            {
                "action": "batch",
                "ops": json.dumps(
                    [{"op": "delete", "id": p.pk} for p in (came, _left)]
                ),
            },
            **HTMX,
        )
        self.assertEqual(PunchLog.objects.filter(employee_id=self.report).count(), 2)

    def test_bulk_delete_keeps_the_punches_of_a_closed_day(self):
        came, _left = self.punches(self.colleague)
        Attendance.objects.filter(employee_id=self.colleague).update(punch_locked=True)
        delete = lambda: self.client_as("hr_manager").post(  # noqa: E731
            reverse("punch-log-bulk-delete"), {"ids": json.dumps([came.pk])}, **HTMX
        )
        delete()
        self.assertFalse(PunchLog.with_archived.get(pk=came.pk).is_archived)
        Attendance.objects.filter(employee_id=self.colleague).update(punch_locked=False)
        delete()
        self.assertTrue(PunchLog.with_archived.get(pk=came.pk).is_archived)
        self.assertTrue(PunchChange.objects.filter(punch=came, kind="removed").exists())

    def test_the_admin_site_keeps_the_own_punches_for_somebody_else(self):
        from django.contrib import admin
        from django.test import RequestFactory

        page = admin.site._registry[PunchLog]
        request = RequestFactory().get("/")
        request.user = self.hr_user
        self.hr_user.is_staff = True
        own, _out = self.punches(self.hr)
        other, _out = self.punches(self.colleague)
        self.assertFalse(page.has_change_permission(request, own))
        self.assertTrue(page.has_change_permission(request, other))
        self.assertFalse(page.has_delete_permission(request, own))


class UndoTests(PunchAccessCase):
    """A bulk run is put back only where nobody decided since, and the page says how many."""

    def run_on(self, employee, days=1):
        """A run that gives the missed check out of one or more days in a row."""
        for later in range(days):
            came = self.at(9) + timedelta(days=later)
            PunchLog.record(employee, came, PunchLog.IN, source="biometric")
        pair_employee(employee, attendance=True)
        found = list(
            Attendance.objects.filter(employee_id=employee).order_by("attendance_date")
        )
        options = engine.Options(
            {
                "use_touched": "1",
                f"use_{engine.MISSED_OUT}": "1",
                f"strategy_{engine.MISSED_OUT}": "custom",
                f"custom_in_{engine.MISSED_OUT}": "09:00",
                f"custom_out_{engine.MISSED_OUT}": "17:00",
            }
        )
        prints = {day.pk: engine.plan(day, options)["fp"] for day in found}
        request = self.client_as("hr_manager").get("/").wsgi_request
        token, done, skipped = engine.run(request, found, set(prints), prints, options)
        self.assertEqual((len(done), skipped), (days, []))
        PunchBulkRun.objects.filter(token=token).update(created_by=self.hr_user)
        return token

    def undo(self, token):
        return self.client_as("hr_manager").post(
            reverse("bulk-resolve-attendance"), {"step": "undo", "token": token}, **HTMX
        )

    def outs(self, employee):
        return PunchLog.objects.filter(employee_id=employee, punch_code=PunchLog.OUT)

    def test_control_a_run_is_put_back_once(self):
        token = self.run_on(self.colleague)
        self.assertTrue(self.outs(self.colleague).exists())
        page = self.undo(token)
        self.assertEqual(page.status_code, 200)
        self.assertFalse(self.outs(self.colleague).exists())
        self.assertEqual(engine.undo(page.wsgi_request, token)[0], 0)

    def test_a_day_decided_since_the_run_stays(self):
        token = self.run_on(self.colleague)
        Attendance.objects.filter(employee_id=self.colleague).update(
            attendance_validated=True, attendance_overtime_approve=True
        )
        self.assertEqual(self.undo(token).status_code, 200)
        self.assertTrue(self.outs(self.colleague).exists())
        day = Attendance.objects.get(employee_id=self.colleague)
        self.assertTrue(day.attendance_validated and day.attendance_overtime_approve)

    def test_only_the_days_not_decided_since_are_put_back(self):
        token = self.run_on(self.colleague, days=2)
        later = self.day + timedelta(days=1)
        decided = Attendance.objects.filter(
            employee_id=self.colleague, attendance_date=later
        )
        decided.update(attendance_validated=True, attendance_overtime_approve=True)
        self.assertEqual(self.undo(token).status_code, 200)
        self.assertEqual(
            [
                timezone.localtime(out.punch_time).date()
                for out in self.outs(self.colleague)
            ],
            [later],
        )
        self.assertTrue(decided.get().attendance_validated)
