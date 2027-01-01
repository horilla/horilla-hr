"""An employee asks for a punch fix in the timeline editor; a manager or admin approves it, and only then the punches change."""

import json
from datetime import date, datetime, time, timedelta

from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from attendance.models import PunchFixRequest, PunchLog
from geofencing.tests.test_legacy_contract import LegacyBase
from horilla.testkit import make_employee, make_user

# two days back: the shift of yesterday may still be running when the tests run at night
DAY = date.today() - timedelta(days=2)
FORMAT = "%Y-%m-%dT%H:%M:%S"


def at(hour, minute=0):
    return timezone.make_aware(datetime.combine(DAY, time(hour, minute)))


def iso(hour, minute=0):
    return at(hour, minute).strftime(FORMAT)


class PunchFixBase(LegacyBase):
    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.worker_user = make_user("fix-worker")
        self.worker = make_employee(
            company=self.acme, email="fixworker@test.horilla", user=self.worker_user
        )
        self.manager_user = make_user("fix-manager")
        self.manager = make_employee(
            company=self.acme, email="fixmanager@test.horilla", user=self.manager_user
        )
        info = self.worker.employee_work_info
        info.reporting_manager_id = self.manager
        info.save()
        self.stranger_user = make_user("fix-stranger")
        make_employee(
            company=self.acme, email="fixstranger@test.horilla", user=self.stranger_user
        )
        self.came = PunchLog.record(self.worker, at(9), PunchLog.IN, source="biometric")
        self.left = PunchLog.record(
            self.worker, at(17), PunchLog.OUT, source="biometric"
        )

    def login(self, user):
        self.client.force_login(type(user).objects.get(pk=user.pk))
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()

    def submit(self, ops, reason="Forgot to punch"):
        return self.client.post(
            reverse("punch-fix-request"),
            {
                "action": "submit",
                "day": DAY.isoformat(),
                "ops": json.dumps(ops),
                "reason": reason,
            },
            HTTP_HX_REQUEST="true",
        )

    def later_out(self):
        return [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(18)}
        ]


class RequestTests(PunchFixBase):
    def test_the_editor_opens_in_request_mode_for_your_own_day(self):
        self.login(self.worker_user)
        page = self.client.get(
            reverse("punch-fix-request"),
            {"date": DAY.isoformat()},
            HTTP_HX_REQUEST="true",
        )
        data = page.context["data"]
        self.assertEqual(
            (data["mode"], data["url"], data["validate"]),
            ("request", reverse("punch-fix-request"), ""),
        )
        self.assertEqual(len(data["punches"]), 2)
        self.assertContains(page, "Submit Request")
        for stat in (
            "prx-worked",
            "prx-break",
            "prx-pending",
        ):  # total worked, time away, and what is left of the shift
            self.assertContains(page, f'id="{stat}"')
        self.assertNotContains(page, 'id="prx-validate"')

    def test_an_employee_can_ask_and_nothing_changes_yet(self):
        self.login(self.worker_user)
        self.submit(self.later_out())
        fix = PunchFixRequest.objects.get()
        self.assertEqual(
            (fix.employee_id, fix.status, fix.day), (self.worker, "requested", DAY)
        )
        self.assertEqual(fix.changes[0]["old_time"], iso(17))
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 17)

    def test_a_reason_is_needed_and_so_is_a_real_change(self):
        self.login(self.worker_user)
        self.submit(self.later_out(), reason="  ")
        self.submit([])
        self.submit(
            [
                {
                    "op": "add",
                    "code": PunchLog.IN,
                    "time": (timezone.localtime() + timedelta(days=2)).strftime(FORMAT),
                }
            ]
        )
        self.assertEqual(PunchFixRequest.objects.count(), 0)

    def test_only_your_own_punches_can_be_edited_by_a_request(self):
        other = PunchLog.record(self.manager, at(9), PunchLog.IN, source="web")
        self.login(self.worker_user)
        self.submit([{"op": "delete", "id": other.pk}])
        self.assertEqual(PunchFixRequest.objects.count(), 0)

    def test_the_manager_is_told(self):
        from notifications.models import Notification

        self.login(self.worker_user)
        self.submit(self.later_out())
        self.assertTrue(
            Notification.objects.filter(recipient=self.manager_user).exists()
        )


class SaveDirectTests(PunchFixBase):
    def direct(self, ops):
        return self.client.post(
            reverse("punch-fix-request") + f"?employee={self.worker.pk}",
            {"action": "direct", "day": DAY.isoformat(), "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )

    def open_editor(self):
        return self.client.get(
            reverse("punch-fix-request"),
            {"date": DAY.isoformat(), "employee": self.worker.pk},
            HTTP_HX_REQUEST="true",
        )

    def test_the_button_is_offered_to_whoever_may_answer_and_not_to_the_employee(self):
        self.login(self.worker_user)
        self.assertNotContains(self.open_editor(), 'id="prx-direct"')
        self.login(self.manager_user)
        page = self.open_editor()
        self.assertContains(page, 'id="prx-direct"')
        self.assertContains(page, "Submit Request")

    def test_the_manager_saves_straight_to_the_punches(self):
        self.login(self.manager_user)
        self.direct(self.later_out())
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 18)
        self.assertEqual(PunchFixRequest.objects.count(), 0)

    def test_an_employee_cannot_save_directly(self):
        self.login(self.worker_user)
        self.assertEqual(self.direct(self.later_out()).status_code, 403)
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 17)

    def test_a_stranger_cannot_save_directly(self):
        self.login(self.stranger_user)
        self.assertEqual(self.direct(self.later_out()).status_code, 403)
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 17)

    def hour(self):
        self.left.refresh_from_db()
        return timezone.localtime(self.left.punch_time).hour

    def attendance_on(self, day, **values):
        from attendance.models import Attendance

        Attendance.objects.filter(employee_id=self.worker, attendance_date=day).delete()
        return Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=day,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
            **values,
        )

    def test_an_approved_day_is_saved_and_stays_locked(self):
        record = self.attendance_on(DAY, attendance_validated=True, punch_locked=True)
        self.login(self.manager_user)
        self.direct(self.later_out())
        self.assertEqual(self.hour(), 18)
        record.refresh_from_db()
        self.assertTrue(record.punch_locked)
        self.assertEqual(record.attendance_clock_out, time(18, 0))

    def test_another_approved_day_is_left_alone(self):
        before = DAY - timedelta(days=1)
        self.attendance_on(before, attendance_validated=True, punch_locked=True)
        self.login(self.manager_user)
        page = self.direct(
            [{"op": "assign", "id": self.came.pk, "day": before.isoformat()}]
        )
        self.came.refresh_from_db()
        self.assertIsNone(self.came.assigned_day)
        self.assertEqual(page["HX-Reswap"], "beforeend")  # the editor stays open

    def test_a_waiting_fix_request_is_answered_first(self):
        self.login(self.worker_user)
        self.submit(self.later_out())
        self.login(self.manager_user)
        self.direct(self.later_out())
        self.assertEqual(self.hour(), 17)
        self.assertEqual(PunchFixRequest.objects.get().status, "requested")

    def test_a_waiting_attendance_request_is_answered_first(self):
        self.attendance_on(DAY, is_validate_request=True)
        self.login(self.manager_user)
        self.direct(self.later_out())
        self.assertEqual(self.hour(), 17)

    def test_edits_of_another_employee_or_of_a_wrong_shape_are_refused(self):
        foreign = PunchLog.record(self.manager, at(9), PunchLog.IN, source="biometric")
        self.login(self.manager_user)
        for ops in (
            [{"op": "delete", "id": foreign.pk}],
            ["delete"],
            {"op": "delete"},
            [],
        ):
            with self.subTest(ops=ops):
                self.assertEqual(self.direct(ops).status_code, 200)
                self.assertTrue(PunchLog.objects.filter(pk=foreign.pk).exists())
                self.assertEqual(self.hour(), 17)

    def test_the_change_is_written_down(self):
        from attendance.models import PunchChange

        self.login(self.manager_user)
        self.direct(self.later_out())
        note = PunchChange.objects.get(punch=self.left)
        self.assertEqual((note.via, note.created_by), ("editor", self.manager_user))

    def test_a_superuser_who_changes_the_own_day_is_recorded(self):
        from auditlog.models import LogEntry

        type(self.worker_user).objects.filter(pk=self.worker_user.pk).update(
            is_superuser=True
        )
        self.login(self.worker_user)
        before = LogEntry.objects.count()
        self.direct(self.later_out())
        self.assertEqual(self.hour(), 18)
        self.assertTrue(
            LogEntry.objects.filter(
                changes__has_key="Decision on the own request"
            ).exists()
        )
        self.assertGreater(LogEntry.objects.count(), before)


class ReviewTests(PunchFixBase):
    def ask(self, ops=None):
        self.login(self.worker_user)
        self.submit(ops or self.later_out())
        return PunchFixRequest.objects.get()

    def decide(self, fix, action, note=""):
        return self.client.post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": action, "note": note, "version": fix.version},
            HTTP_HX_REQUEST="true",
        )

    def test_the_manager_sees_the_changes_and_approves(self):
        fix = self.ask()
        self.login(self.manager_user)
        page = self.client.get(
            reverse("punch-fix-review", args=[fix.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "Forgot to punch")
        self.assertContains(page, "Approve")
        self.decide(fix, "approve")
        fix.refresh_from_db()
        self.assertEqual((fix.status, fix.reviewed_by), ("approved", self.manager))
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 18)

    def test_an_approved_removal_takes_a_device_punch_out(self):
        fix = self.ask([{"op": "delete", "id": self.left.pk}])
        self.login(self.manager_user)
        self.decide(fix, "approve")
        self.assertFalse(PunchLog.objects.filter(pk=self.left.pk).exists())

    def test_an_approved_addition_is_written_as_a_new_punch(self):
        fix = self.ask(
            [
                {"op": "add", "code": PunchLog.OUT, "time": iso(12)},
                {"op": "add", "code": PunchLog.IN, "time": iso(13)},
            ]
        )
        self.login(self.manager_user)
        self.decide(fix, "approve")
        self.assertTrue(
            PunchLog.objects.filter(
                employee_id=self.worker, punch_code=PunchLog.IN, punch_time=at(13)
            ).exists()
        )

    def test_a_rejection_needs_a_note_and_changes_nothing(self):
        fix = self.ask()
        self.login(self.manager_user)
        self.decide(fix, "reject")
        fix.refresh_from_db()
        self.assertEqual(fix.status, "requested")
        self.decide(fix, "reject", "Not worked")
        fix.refresh_from_db()
        self.assertEqual((fix.status, fix.review_note), ("rejected", "Not worked"))
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).hour, 17)

    def test_an_employee_cannot_approve_their_own_request(self):
        fix = self.ask()
        response = self.decide(fix, "approve")
        self.assertEqual(response.status_code, 403)
        fix.refresh_from_db()
        self.assertEqual(fix.status, "requested")

    def test_someone_who_is_not_the_manager_cannot_approve_or_even_see_it(self):
        fix = self.ask()
        self.login(self.stranger_user)
        self.assertEqual(
            self.client.get(
                reverse("punch-fix-review", args=[fix.pk]), HTTP_HX_REQUEST="true"
            ).status_code,
            404,
        )
        self.assertEqual(self.decide(fix, "approve").status_code, 404)

    def test_an_admin_with_the_permission_can_approve(self):
        fix = self.ask()
        self.stranger_user.user_permissions.add(
            Permission.objects.get(codename="change_attendance")
        )
        self.login(self.stranger_user)
        self.decide(fix, "approve")
        fix.refresh_from_db()
        self.assertEqual(fix.status, "approved")

    def test_the_employee_can_cancel_while_it_waits_but_not_after(self):
        fix = self.ask()
        self.decide(fix, "cancel")
        fix.refresh_from_db()
        self.assertEqual(fix.status, "cancelled")
        self.login(self.manager_user)
        self.decide(fix, "approve")
        fix.refresh_from_db()
        self.assertEqual(fix.status, "cancelled")

    def test_the_fix_requests_tab_lists_what_you_may_see(self):
        fix = self.ask()
        page = self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Forgot to punch")
        self.login(self.stranger_user)
        self.assertNotContains(
            self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true"),
            "Forgot to punch",
        )

    def test_the_requested_tab_lists_old_requests_and_fix_requests_by_date(self):
        from attendance.models import Attendance

        old = Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=DAY - timedelta(days=3),
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
            is_validate_request=True,
        )
        fix = self.ask()
        page = self.client.get(
            reverse("attendance-requested-merged"), HTTP_HX_REQUEST="true"
        )
        rows = page.context["rows"]
        self.assertEqual([r["pk"] for r in rows if "fix" in r], [fix.pk])
        self.assertEqual([r["pk"] for r in rows if "old" in r], [old.pk])
        self.assertEqual(rows[0]["pk"], fix.pk)
        self.assertEqual(page.context["total"], 2)
        from attendance.cbv.attendance_request import (
            attendance_request_tabs_badge_counts,
        )

        self.assertEqual(attendance_request_tabs_badge_counts(page.wsgi_request)[0], 2)
        only = self.client.get(
            reverse("attendance-requested-merged"),
            {"pill": "rejected"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(only.context["rows"], [])
        only = self.client.get(
            reverse("attendance-requested-merged"),
            {"pill": "requested"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(len(only.context["rows"]), 2)

    def test_the_merged_list_can_reload_itself_and_keeps_its_filter(self):
        """An answered request redraws the list through its reload button, on the same status filter."""
        self.ask()
        page = self.client.get(
            reverse("attendance-requested-merged"),
            {"pill": "requested"},
            HTTP_HX_REQUEST="true",
        )
        html = page.content.decode()
        self.assertIn("reload-record", html)
        self.assertIn(
            "pill=requested", html.split("reload-record", 1)[1].split("</button>", 1)[0]
        )

    def test_the_multi_date_editor_shows_only_the_range_and_sends_each_day(self):
        self.login(self.worker_user)
        first = DAY - timedelta(days=5)
        last = first + timedelta(days=2)
        page = self.client.get(
            reverse("punch-fix-request"),
            {
                "date": first.isoformat(),
                "from": first.isoformat(),
                "till": last.isoformat(),
            },
            HTTP_HX_REQUEST="true",
        )
        data = page.context["data"]
        self.assertEqual(len(data["multi"]["days"]), 3)
        self.assertEqual(
            [d["date"] for d in data["ribbon"]["days"]], data["multi"]["days"]
        )
        stamp = lambda d, h: datetime.combine(d, time(h, 0)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )  # noqa: E731
        own = [
            {"op": "add", "code": PunchLog.IN, "time": stamp(first, 9)},
            {"op": "add", "code": PunchLog.OUT, "time": stamp(first, 17)},
        ]
        alone = [
            {"op": "add", "code": PunchLog.IN, "time": stamp(last, 10)},
            {"op": "add", "code": PunchLog.OUT, "time": stamp(last, 18)},
        ]
        days = {
            first.isoformat(): {"ops": own, "all": True, "at": 1},
            last.isoformat(): {"ops": alone, "all": False, "at": 2},
            (first + timedelta(days=1)).isoformat(): {"ops": [], "all": True, "at": 0},
        }
        self.client.post(
            reverse("punch-fix-request"),
            {"days": json.dumps(days), "reason": "Away"},
            HTTP_HX_REQUEST="true",
        )
        made = {f.day: f for f in PunchFixRequest.objects.filter(reason="Away")}
        self.assertEqual(sorted(made), [first, first + timedelta(days=1), last])
        self.assertTrue(
            made[first + timedelta(days=1)]
            .changes[0]["time"]
            .startswith((first + timedelta(days=1)).isoformat())
        )
        self.assertIn("T10:00", made[last].changes[0]["time"])

    def test_days_nobody_opened_still_get_a_request_from_the_span(self):
        self.login(self.worker_user)
        first = DAY - timedelta(days=8)
        stamp = lambda d, h: datetime.combine(d, time(h, 0)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )  # noqa: E731
        ops = [
            {"op": "add", "code": PunchLog.IN, "time": stamp(first, 9)},
            {"op": "add", "code": PunchLog.OUT, "time": stamp(first, 17)},
        ]
        span = [(first + timedelta(days=i)).isoformat() for i in range(4)]
        sent = {
            "days": json.dumps({first.isoformat(): {"ops": ops, "all": True, "at": 1}}),
            "span": json.dumps(span),
            "reason": "Away",
        }
        self.client.post(reverse("punch-fix-request"), sent, HTTP_HX_REQUEST="true")
        self.assertEqual(
            sorted(
                f.day.isoformat() for f in PunchFixRequest.objects.filter(reason="Away")
            ),
            span,
        )

    def test_the_create_form_offers_other_people_only_to_those_who_can_answer_for_them(
        self,
    ):
        self.login(self.worker_user)
        form = self.client.get(reverse("punch-fix-multiple"), HTTP_HX_REQUEST="true")
        self.assertFalse(form.context["can_choose"])
        self.assertNotIn("<select", form.content.decode())
        self.login(self.manager_user)
        form = self.client.get(
            reverse("punch-fix-multiple"), {"mode": "multiple"}, HTTP_HX_REQUEST="true"
        )
        self.assertTrue(form.context["can_choose"])
        self.assertEqual(form.context["mode"], "multiple")

    def test_a_day_with_punches_is_left_alone_unless_the_copy_may_override(self):
        self.login(self.worker_user)
        source = DAY - timedelta(days=2)
        stamp = lambda d, h: datetime.combine(d, time(h, 0)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )  # noqa: E731
        ops = [
            {"op": "add", "code": PunchLog.IN, "time": stamp(source, 10)},
            {"op": "add", "code": PunchLog.OUT, "time": stamp(source, 18)},
        ]
        days = {
            source.isoformat(): {"ops": ops, "all": True, "at": 1},
            DAY.isoformat(): {"ops": [], "all": True, "at": 0},
        }
        self.client.post(
            reverse("punch-fix-request"),
            {"days": json.dumps(days), "reason": "Away"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(
            list(
                PunchFixRequest.objects.filter(reason="Away").values_list(
                    "day", flat=True
                )
            ),
            [source],
        )
        self.client.post(
            reverse("punch-fix-request"),
            {"days": json.dumps(days), "reason": "Again", "override": "1"},
            HTTP_HX_REQUEST="true",
        )
        again = PunchFixRequest.objects.get(reason="Again", day=DAY)
        self.assertEqual(
            sorted(c["op"] for c in again.changes), ["add", "add", "delete", "delete"]
        )

    def test_a_manager_can_request_for_a_team_member_but_not_a_stranger(self):
        self.login(self.manager_user)
        form = self.client.get(reverse("punch-fix-multiple"), HTTP_HX_REQUEST="true")
        self.assertIn(self.worker, list(form.context["people"]))
        first = DAY - timedelta(days=5)
        page = self.client.get(
            reverse("punch-fix-request"),
            {
                "date": first.isoformat(),
                "from": first.isoformat(),
                "till": first.isoformat(),
                "employee": self.worker.pk,
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.context["employee"], self.worker)
        self.assertIn(f"employee={self.worker.pk}", page.context["data"]["url"])
        stranger = self.client.get(
            reverse("punch-fix-request"),
            {"date": first.isoformat(), "employee": self.stranger_user.employee_get.pk},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(stranger.context["employee"], self.manager)

    def test_the_edit_of_your_own_attendance_opens_the_request_editor(self):
        from attendance.models import Attendance

        own = Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=DAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        self.assertEqual(
            own.change_attendance(), reverse("punch-fix-attendance", args=[own.pk])
        )
        self.login(self.worker_user)
        page = self.client.get(own.change_attendance(), HTTP_HX_REQUEST="true")
        self.assertEqual(page.context["data"]["mode"], "request")

    def test_one_request_is_active_for_a_day_and_a_new_one_replaces_it(self):
        first = self.ask()
        page = self.client.get(
            reverse("punch-fix-request"),
            {"date": DAY.isoformat()},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.context["data"]["fix"]["id"], first.pk)
        self.submit([{"op": "delete", "id": self.left.pk}])
        first.refresh_from_db()
        self.assertEqual(first.status, "cancelled")
        self.assertEqual(PunchFixRequest.objects.filter(status="requested").count(), 1)

    def test_a_request_that_leaves_a_conflict_cannot_be_approved(self):
        fix = self.ask()
        self.login(self.manager_user)
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.IN, "time": iso(17)}
        ]
        self.client.post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": "approve", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )
        fix.refresh_from_db()
        self.assertEqual(fix.status, "requested")
        self.left.refresh_from_db()
        self.assertEqual(self.left.punch_code, PunchLog.OUT)

    def test_a_request_with_a_conflict_is_not_accepted(self):
        self.login(self.worker_user)
        self.submit(
            [{"op": "update", "id": self.left.pk, "code": PunchLog.IN, "time": iso(17)}]
        )
        self.assertFalse(PunchFixRequest.objects.exists())

    def test_the_manager_approves_the_ticked_requests_in_one_go(self):
        first = self.ask()
        self.login(self.worker_user)
        self.submit(
            [{"op": "update", "id": self.left.pk, "code": PunchLog.IN, "time": iso(17)}]
        )  # refused: conflict
        self.login(self.manager_user)
        self.client.post(
            reverse("punch-fix-bulk"),
            {
                "ids": json.dumps([first.pk]),
                "versions": json.dumps({first.pk: first.version}),
            },
            HTTP_HX_REQUEST="true",
        )
        first.refresh_from_db()
        self.assertEqual(first.status, "approved")
        self.left.refresh_from_db()
        self.assertEqual(self.left.pair_status, "paired")
        from attendance.models import Attendance

        record = Attendance.objects.filter(
            employee_id=self.worker, attendance_date=DAY
        ).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.attendance_clock_out.hour, 18)

    def test_a_superuser_sees_the_actions_column(self):
        self.ask()
        admin = make_user("fix-root")
        admin.is_superuser = admin.is_staff = True
        admin.save()
        make_employee(company=self.acme, email="fixroot@test.horilla", user=admin)
        self.login(admin)
        page = self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "punchFixAnswer")
        self.assertContains(page, "min-width:110px")

    def test_the_actions_column_stays_with_the_buttons_off_when_not_possible(self):
        fix = self.ask()
        page = self.client.get(
            reverse("punch-fix-search"), HTTP_HX_REQUEST="true"
        )  # the employee: may not answer
        self.assertContains(page, "Only A Manager Or Admin Can Answer")
        self.login(self.manager_user)
        self.decide(fix, "approve")
        page = self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Already Answered")

    def test_the_attendance_detail_opens_the_editor_instead_of_listing_punches(self):
        from attendance.models import Attendance

        own = Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=DAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        self.login(self.worker_user)
        page = self.client.get(
            reverse("attendances-tab-detail-view", args=[own.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, reverse("punch-fix-attendance", args=[own.pk]))
        self.assertContains(page, "atd-cards")
        self.assertContains(page, 'id="atd-box"')
        self.assertNotContains(
            page, "Check In Date"
        )  # a same-day attendance has no use for them
        own.attendance_clock_in_date, own.attendance_clock_out_date = (
            DAY,
            DAY + timedelta(days=1),
        )
        own.save()
        self.assertContains(
            self.client.get(
                reverse("attendances-tab-detail-view", args=[own.pk]),
                HTTP_HX_REQUEST="true",
            ),
            "Check Out Date",
        )

    def test_an_attendance_with_no_activity_logs_explains_it_and_disables_the_editor(
        self,
    ):
        from attendance.models import Attendance

        bare = Attendance.objects.create(
            employee_id=self.manager,
            attendance_date=DAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )  # the manager has no activity and no punch on DAY, like an attendance from before activity logs were kept
        self.assertFalse(bare.has_activity_logs())
        self.login(self.manager_user)
        page = self.client.get(
            reverse("attendances-tab-detail-view", args=[bare.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "No Activity Logs Stored")
        self.assertContains(page, "disabled")
        self.assertNotContains(page, reverse("punch-fix-attendance", args=[bare.pk]))
        self.assertNotContains(
            page, 'id="atd-box"'
        )  # no empty timeline either (the class name is in the CSS)
        own = Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=DAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        self.assertTrue(own.has_activity_logs())  # the worker has punches on DAY

    def test_the_status_pills_filter_the_list(self):
        self.ask()
        page = self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "fix-approved--dot")

    def test_the_actions_column_offers_approve_only_to_whoever_may_answer(self):
        self.ask()
        self.assertNotContains(
            self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true"),
            "punchFixAnswer",
        )
        self.login(self.manager_user)
        self.assertContains(
            self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true"),
            "punchFixAnswer",
        )

    def test_the_list_shows_the_day_the_request_adds_up_to(self):
        fix = self.ask()
        figures = fix.figures()
        self.assertEqual(
            (fix.first_in(), fix.last_out(), figures["conflicts"]),
            ("09:00:00", "18:00:00", 0),
        )
        self.assertEqual(fix.worked_time(), "09:00:00")
        page = self.client.get(reverse("punch-fix-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "09:00:00")

    def test_the_reviewer_opens_the_editor_with_the_requested_changes_drawn(self):
        fix = self.ask()
        self.login(self.manager_user)
        page = self.client.get(
            reverse("punch-fix-review", args=[fix.pk]), HTTP_HX_REQUEST="true"
        )
        data = page.context["data"]
        self.assertEqual(
            (data["mode"], data["url"]),
            ("review", reverse("punch-fix-review", args=[fix.pk])),
        )
        self.assertEqual(data["staged"], fix.changes)
        self.assertEqual(len(data["punches"]), 2)
        self.assertContains(page, 'id="prx-reject"')

    def test_the_reviewer_approves_the_punches_as_adjusted_in_the_editor(self):
        fix = self.ask()
        self.login(self.manager_user)
        ops = [
            {
                "op": "update",
                "id": self.left.pk,
                "code": PunchLog.OUT,
                "time": iso(18, 30),
            }
        ]
        self.client.post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": "approve", "ops": json.dumps(ops), "note": "ok"},
            HTTP_HX_REQUEST="true",
        )
        fix.refresh_from_db()
        self.assertEqual((fix.status, fix.review_note), ("approved", "ok"))
        self.assertEqual(fix.changes[0]["time"], iso(18, 30))
        self.left.refresh_from_db()
        self.assertEqual(timezone.localtime(self.left.punch_time).minute, 30)

    def test_the_employee_reopens_the_request_and_edits_it_until_it_is_answered(self):
        fix = self.ask()
        url = reverse("punch-fix-review", args=[fix.pk])
        page = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertEqual(
            (page.context["data"]["mode"], page.context["data"]["fix"]["reason"]),
            ("request", fix.reason),
        )
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(19)}
        ]
        self.client.post(
            url,
            {"action": "update", "ops": json.dumps(ops), "reason": "Meeting ran late"},
            HTTP_HX_REQUEST="true",
        )
        fix.refresh_from_db()
        self.assertEqual(
            (fix.status, fix.reason, fix.changes[0]["time"]),
            ("requested", "Meeting ran late", iso(19)),
        )
        self.login(self.manager_user)
        self.decide(fix, "approve")
        self.login(self.worker_user)
        self.client.post(
            url,
            {"action": "update", "ops": json.dumps(ops), "reason": "Again"},
            HTTP_HX_REQUEST="true",
        )
        fix.refresh_from_db()
        self.assertEqual(fix.reason, "Meeting ran late")
        self.assertContains(
            self.client.get(url, HTTP_HX_REQUEST="true"), "Meeting ran late"
        )

    def test_the_requests_show_in_the_requested_attendance_tab_of_the_profile(self):
        fix = self.ask()
        self.login(self.manager_user)
        page = self.client.get(
            reverse("attendance-request-individual-tab", args=[self.worker.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "Forgot to punch")
        self.assertContains(page, reverse("punch-fix-review", args=[fix.pk]))
