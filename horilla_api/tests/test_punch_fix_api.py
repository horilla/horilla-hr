"""The fix requests through the REST API the newer app uses; the older attendance request routes are left as they were."""

from datetime import timedelta

from django.urls import reverse
from rest_framework.test import APIClient

from attendance.models import PunchFixRequest, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at, iso


class PunchFixApiTests(PunchFixBase):
    def api(self, user):
        client = APIClient()
        client.force_authenticate(user=type(user).objects.get(pk=user.pk))
        return client

    def ask(self, user, ops, reason="Forgot to punch"):
        return self.api(user).post(
            reverse("api-punch-fix-requests"),
            {"day": DAY.isoformat(), "ops": ops, "reason": reason},
            format="json",
        )

    def test_the_day_lists_its_punches_and_figures(self):
        page = self.api(self.worker_user).get(
            reverse("api-punch-fix-day"), {"date": DAY.isoformat()}
        )
        self.assertEqual(page.status_code, 200)
        self.assertEqual(len(page.json()["punches"]), 2)
        self.assertEqual(page.json()["figures"]["worked"], "08:00:00")

    def test_the_preview_names_the_punches_in_conflict(self):
        ops = [{"op": "add", "code": PunchLog.IN, "time": iso(12)}]
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-preview"),
            {"day": DAY.isoformat(), "ops": ops},
            format="json",
        )
        self.assertEqual(page.json()["conflicts"], 1)
        self.assertEqual(page.json()["stray"], [iso(9)])

    def test_the_preview_adds_up_the_staged_edits(self):
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(18)}
        ]
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-preview"),
            {"day": DAY.isoformat(), "ops": ops},
            format="json",
        )
        self.assertEqual(page.json()["worked"], "09:00:00")

    def test_a_request_is_made_listed_and_approved_by_the_manager(self):
        made = self.ask(
            self.worker_user,
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ],
        )
        self.assertEqual(made.status_code, 201)
        pk = made.json()["id"]
        mine = (
            self.api(self.worker_user)
            .get(reverse("api-punch-fix-requests"), {"scope": "mine"})
            .json()
        )
        self.assertEqual([r["id"] for r in mine["results"]], [pk])
        self.assertFalse(mine["results"][0]["can_review"])
        theirs = (
            self.api(self.manager_user)
            .get(reverse("api-punch-fix-requests"), {"status": "requested"})
            .json()
        )
        self.assertTrue(theirs["results"][0]["can_review"])
        unseen = self.api(self.manager_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "approve"},
            format="json",
        )
        self.assertEqual(unseen.status_code, 400)
        left = self.api(self.manager_user).post(
            reverse("api-punch-fix-bulk"), {"ids": [pk]}, format="json"
        )
        self.assertEqual(left.json(), {"approved": [], "left": [pk]})
        done = self.api(self.manager_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "approve", "version": theirs["results"][0]["version"]},
            format="json",
        )
        self.assertEqual(done.status_code, 200, done.content)
        self.assertEqual(done.json()["status"], "approved")
        self.left.refresh_from_db()
        self.assertEqual(self.left.punch_time.astimezone().strftime("%H"), "18")

    def test_the_employee_cannot_approve_and_a_reject_needs_a_note(self):
        pk = self.ask(
            self.worker_user,
            [
                {"op": "add", "code": PunchLog.IN, "time": iso(20)},
                {"op": "add", "code": PunchLog.OUT, "time": iso(21)},
            ],
        ).json()["id"]
        own = self.api(self.worker_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "approve"},
            format="json",
        )
        self.assertEqual(own.status_code, 403)
        bare = self.api(self.manager_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "reject"},
            format="json",
        )
        self.assertEqual(bare.status_code, 400)
        done = self.api(self.manager_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "reject", "note": "No"},
            format="json",
        )
        self.assertEqual(done.json()["status"], "rejected")

    def test_the_list_can_be_searched_by_person_badge_or_reason(self):
        self.ask(
            self.worker_user,
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ],
            reason="Forgot the card",
        )
        ask = (
            lambda **q: self.api(self.manager_user)
            .get(reverse("api-punch-fix-requests"), q)
            .json()["count"]
        )  # noqa: E731
        first = self.worker.employee_first_name
        self.assertEqual(
            [
                ask(),
                ask(search=first),
                ask(search=first.upper()),
                ask(search="card"),
                ask(search=f"{first} card"),
            ],
            [1, 1, 1, 1, 1],
        )
        self.assertEqual(
            [ask(search="nobodyhere"), ask(search=f"{first} nothing")], [0, 0]
        )

    def test_a_stranger_does_not_see_the_request(self):
        pk = self.ask(
            self.worker_user,
            [
                {
                    "op": "update",
                    "id": self.left.pk,
                    "code": PunchLog.OUT,
                    "time": iso(18),
                }
            ],
        ).json()["id"]
        page = self.api(self.stranger_user).get(
            reverse("api-punch-fix-detail", args=[pk])
        )
        self.assertEqual(page.status_code, 404)

    def test_many_days_make_one_request_each(self):
        first = DAY - timedelta(days=4)
        ops = [
            {"op": "add", "code": PunchLog.IN, "time": f"{first.isoformat()}T09:00:00"},
            {
                "op": "add",
                "code": PunchLog.OUT,
                "time": f"{first.isoformat()}T17:00:00",
            },
        ]
        days = {
            first.isoformat(): {"ops": ops, "all": True, "at": 1},
            (first + timedelta(days=1)).isoformat(): {"ops": [], "all": True, "at": 0},
        }
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {"days": days, "reason": "Away"},
            format="json",
        )
        self.assertEqual(page.status_code, 201, page.content)
        self.assertEqual(len(page.json()["created"]), 2)
        self.assertEqual(PunchFixRequest.objects.filter(reason="Away").count(), 2)

    def test_days_nobody_opened_still_get_a_request_from_the_span(self):
        first = DAY - timedelta(days=6)
        ops = [
            {"op": "add", "code": PunchLog.IN, "time": f"{first.isoformat()}T09:00:00"},
            {
                "op": "add",
                "code": PunchLog.OUT,
                "time": f"{first.isoformat()}T17:00:00",
            },
        ]
        span = [(first + timedelta(days=i)).isoformat() for i in range(4)]
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {
                "days": {first.isoformat(): {"ops": ops, "all": True, "at": 1}},
                "span": span,
                "reason": "Away",
            },
            format="json",
        )
        self.assertEqual(page.status_code, 201, page.content)
        self.assertEqual(page.json()["created"], span)
        self.assertEqual(PunchFixRequest.objects.filter(reason="Away").count(), 4)

    def _changed_day(self):
        """The day's check out moved to 18:00 and meant for all: the day before it has no punches of its own."""
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(18)}
        ]
        final = [
            {"code": PunchLog.IN, "time": iso(9)},
            {"code": PunchLog.OUT, "time": iso(18)},
        ]
        before = DAY - timedelta(days=1)
        span = [before.isoformat(), DAY.isoformat()]
        return (
            {DAY.isoformat(): {"ops": ops, "final": final, "all": True, "at": 1}},
            span,
            before,
        )

    def test_a_changed_punch_is_copied_to_the_days_without_punches(self):
        days, span, before = self._changed_day()
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {"days": days, "span": span, "reason": "Away"},
            format="json",
        )
        self.assertEqual(page.status_code, 201, page.content)
        copy = PunchFixRequest.objects.get(reason="Away", day=before)
        self.assertEqual(
            [(c["op"], c["time"][-8:]) for c in copy.changes],
            [("add", "09:00:00"), ("add", "18:00:00")],
        )
        self.assertTrue(
            all(c["time"].startswith(before.isoformat()) for c in copy.changes)
        )

    def test_a_day_with_punches_is_kept_unless_override_replaces_them(self):
        days, span, before = self._changed_day()
        own = PunchLog.record(
            self.worker, at(11) - timedelta(days=1), PunchLog.IN, source="biometric"
        )
        kept = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {"days": days, "span": span, "reason": "Away"},
            format="json",
        )
        self.assertEqual(kept.json()["kept"], [before.isoformat()])
        over = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {"days": days, "span": span, "reason": "Again", "override": True},
            format="json",
        )
        self.assertEqual(over.status_code, 201, over.content)
        replaced = PunchFixRequest.objects.get(reason="Again", day=before)
        self.assertEqual([c["op"] for c in replaced.changes], ["delete", "add", "add"])
        self.assertEqual(replaced.changes[0]["id"], own.pk)

    def test_an_edit_without_the_final_punches_does_not_wipe_the_other_days_on_override(
        self,
    ):
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(18)}
        ]
        before = DAY - timedelta(days=1)
        PunchLog.record(
            self.worker, at(11) - timedelta(days=1), PunchLog.IN, source="biometric"
        )
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {
                "days": {DAY.isoformat(): {"ops": ops, "all": True, "at": 1}},
                "span": [before.isoformat(), DAY.isoformat()],
                "override": True,
                "reason": "Away",
            },
            format="json",
        )
        self.assertEqual(page.json()["created"], [DAY.isoformat()])
        self.assertFalse(
            PunchFixRequest.objects.filter(reason="Away", day=before).exists()
        )

    def test_the_figures_name_the_cell_the_day_wise_summary_draws(self):
        from datetime import time
        from unittest import mock

        shift = ("Day", time(9), time(18), "08:00")
        with mock.patch(
            "attendance.methods.punch_fix_summary.shift_of", return_value=shift
        ):
            cells = {}
            for name, ops in {
                "full": [],
                "short": [
                    {
                        "op": "update",
                        "id": self.left.pk,
                        "code": PunchLog.OUT,
                        "time": iso(11),
                    }
                ],
                "half": [
                    {
                        "op": "update",
                        "id": self.left.pk,
                        "code": PunchLog.OUT,
                        "time": iso(13),
                    }
                ],
                "none": [
                    {"op": "delete", "id": self.left.pk},
                    {"op": "delete", "id": self.came.pk},
                ],
            }.items():
                page = self.api(self.worker_user).post(
                    reverse("api-punch-fix-preview"),
                    {"day": DAY.isoformat(), "ops": ops},
                    format="json",
                )
                cells[name] = page.json()["cell"]
        self.assertEqual(cells, {"full": "P", "short": "SH", "half": "HD", "none": "A"})

    def test_the_ribbon_says_what_each_day_holds(self):
        page = self.api(self.worker_user).get(
            reverse("api-punch-fix-days"),
            {"from": (DAY - timedelta(days=1)).isoformat(), "till": DAY.isoformat()},
        )
        self.assertEqual(page.status_code, 200, page.content)
        states = {d["date"]: d["state"] for d in page.json()["days"]}
        self.assertEqual(states[(DAY - timedelta(days=1)).isoformat()], "empty")
        self.assertNotEqual(states[DAY.isoformat()], "empty")
        far = self.api(self.worker_user).get(
            reverse("api-punch-fix-days"),
            {"from": (DAY - timedelta(days=40)).isoformat(), "till": DAY.isoformat()},
        )
        self.assertEqual(far.status_code, 400)

    def test_a_span_of_more_than_a_month_is_refused(self):
        span = [(DAY - timedelta(days=i)).isoformat() for i in range(40)]
        page = self.api(self.worker_user).post(
            reverse("api-punch-fix-requests"),
            {"span": span, "reason": "Away"},
            format="json",
        )
        self.assertEqual(page.status_code, 400)

    def test_a_manager_asks_for_a_team_member(self):
        page = self.api(self.manager_user).post(
            reverse("api-punch-fix-requests"),
            {
                "employee_id": self.worker.pk,
                "day": DAY.isoformat(),
                "reason": "For them",
                "ops": [
                    {
                        "op": "update",
                        "id": self.left.pk,
                        "code": PunchLog.OUT,
                        "time": iso(18),
                    }
                ],
            },
            format="json",
        )
        self.assertEqual(page.status_code, 201, page.content)
        self.assertEqual(PunchFixRequest.objects.get().employee_id, self.worker)
