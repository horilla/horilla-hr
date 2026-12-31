"""The fix requests through the REST API the newer app uses; the older attendance request routes are left as they were."""

from datetime import timedelta

from django.urls import reverse
from rest_framework.test import APIClient

from attendance.models import PunchFixRequest, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, iso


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
        done = self.api(self.manager_user).post(
            reverse("api-punch-fix-detail", args=[pk]),
            {"action": "approve"},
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
