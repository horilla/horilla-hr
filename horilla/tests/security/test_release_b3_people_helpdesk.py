"""Ticket statuses follow one rule on the pages, the boards and the API, and a claim is
decided once."""

import json

from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.tests.security.test_release_b2_work_helpdesk import TicketCase

API = "/api/helpdesk/"


class HelpdeskCase(TicketCase):
    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_class(), method)(
            API + path,
            json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def ticket_is(self, status):
        type(self.ticket).objects.filter(pk=self.ticket.pk).update(status=status)

    def now(self):
        self.ticket.refresh_from_db()
        return self.ticket.status


class TicketStatusTests(HelpdeskCase):
    def board(self, persona, status):
        name = "my-tickets-card" if persona == "report" else "all-tickets-card"
        return self.client_as(persona).post(
            reverse(name),
            {
                "kanban_action": "move-item",
                "groupId": status,
                "order": json.dumps([self.ticket.pk]),
            },
            **self.HTMX,
        )

    def ways(self):
        ticket = self.ticket.pk
        return {
            "detail page": lambda who, status: self.post(
                who, "change-ticket-status", {"status": status}, ticket_id=ticket
            ),
            "list": lambda who, status: self.post(
                who, "ticket-status-change", {"status": status}, ticket_id=ticket
            ),
            "api": lambda who, status: self.api(
                who, "put", f"ticket/{ticket}/status/", {"status": status}
            ),
        }

    def check(self, persona, before, wanted, allowed, ways):
        for label, way in ways.items():
            with self.subTest(way=label, persona=persona, before=before, to=wanted):
                self.ticket_is(before)
                way(persona, wanted)
                self.assertEqual(self.now(), wanted if allowed else before)

    def test_a_closed_ticket_is_reopened_by_the_people_who_run_the_helpdesk(self):
        for before in ("resolved", "canceled"):
            for persona in ("report", "colleague"):
                self.check(persona, before, "in_progress", False, self.ways())
            for persona in ("payroll_manager", "hr_manager"):
                self.check(persona, before, "in_progress", True, self.ways())

    def test_the_owner_resolves_or_cancels_an_open_ticket(self):
        ways = {**self.ways(), "board": self.board}
        for status in ("resolved", "canceled"):
            self.check("report", "new", status, True, ways)
        for status in ("in_progress", "on_hold"):
            self.check("report", "new", status, False, ways)
        self.check("report", "resolved", "new", False, ways)

    def test_the_assignee_works_on_an_open_ticket(self):
        for status in ("in_progress", "on_hold", "resolved"):
            self.check("colleague", "new", status, True, self.ways())

    def test_only_the_statuses_that_can_be_set_are_offered(self):
        self.ticket_is("resolved")
        page = self.client_as("report").get(
            reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk})
        )
        self.assertNotContains(page, 'value="in_progress"')
        self.ticket_is("new")
        page = self.client_as("report").get(
            reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk})
        )
        self.assertContains(page, 'value="resolved"')


class ClaimDecisionTests(HelpdeskCase):
    def setUp(self):
        super().setUp()
        from helpdesk.models import ClaimRequest

        self.claim = ClaimRequest.objects.create(
            ticket_id=self.ticket, employee_id=self.employee
        )

    def web(self, approve):
        return self.post(
            "hr_manager",
            "approve-claim-request",
            {"approve": str(approve)},
            req_id=self.claim.pk,
        )

    def by_api(self, approve):
        action = "approve" if approve else "reject"
        return self.api("hr_manager", "put", f"claim-request/{self.claim.pk}/{action}/")

    def assigned(self):
        return self.employee in self.ticket.assigned_to.all()

    def test_a_rejected_claim_is_not_approved_later(self):
        for label, decide in (("web", self.web), ("api", self.by_api)):
            with self.subTest(way=label):
                type(self.claim).objects.filter(pk=self.claim.pk).update(
                    is_approved=False, is_rejected=True
                )
                decide(True)
                self.claim.refresh_from_db()
                self.assertTrue(self.claim.is_rejected)
                self.assertFalse(self.claim.is_approved)
                self.assertFalse(self.assigned())

    def test_a_waiting_claim_is_approved_and_the_approval_taken_back(self):
        for label, decide in (("web", self.web), ("api", self.by_api)):
            with self.subTest(way=label):
                type(self.claim).objects.filter(pk=self.claim.pk).update(
                    is_approved=False, is_rejected=False
                )
                decide(True)
                self.assertTrue(self.assigned())
                decide(False)
                self.assertFalse(self.assigned())
                self.claim.refresh_from_db()
                self.assertTrue(self.claim.is_rejected)
