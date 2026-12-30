"""
The recruitment dashboard's Acceptance Rate: offers accepted / offers made.

A candidate who joins has accepted the offer, so moving from "accepted" to
"joined" must not lower the rate, and a candidate who was never sent an offer
must not count either way.
"""

from datetime import date, datetime, timezone
from types import SimpleNamespace

from django.test import TestCase
from django.urls import reverse

from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import (
    make_candidate,
    make_job_position,
    make_recruitment,
)
from recruitment.models import Candidate

PERIOD = {"from_date": "2026-03-01", "to_date": "2026-03-31"}
IN_PERIOD = datetime(2026, 3, 15, 12, tzinfo=timezone.utc)
BEFORE_PERIOD = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)


class AcceptanceRateTests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.addCleanup(set_selected_company, None)
        self.company = make_company("Offer Co")
        self.recruitment = make_recruitment(company=self.company)
        self.user = make_user("offer-admin", is_superuser=True)
        make_employee(
            company=self.company, email="offer-admin@test.horilla", user=self.user
        )
        self.client.force_login(self.user)
        self.select_company("all")

    def select_company(self, company):
        session = self.client.session
        session["selected_company"] = company
        session.save()

    def recruit(self, title, company):
        return make_recruitment(
            company=company, title=title, job_position=make_job_position(title=title)
        )

    def add(self, status, count=1, *, recruitment=None, **fields):
        """Add ``count`` candidates whose offer letter has ``status``."""
        values = {"offer_letter_status": status, "created_at": IN_PERIOD, **fields}
        added = []
        for _number in range(count):
            candidate = make_candidate(
                recruitment=recruitment or self.recruitment,
                email=f"candidate{Candidate.objects.count()}@example.com",
            )
            Candidate.objects.filter(pk=candidate.pk).update(**values)
            added.append(candidate)
        return added

    def kpi(self):
        response = self.client.get(reverse("recruitment-dashboard-kpi"), PERIOD)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def assertRate(self, rate, accepted, offers):
        data = self.kpi()
        self.assertEqual(
            (data["acceptance_rate"], data["accepted_count"], data.get("offers_count")),
            (rate, accepted, offers),
        )

    def test_joining_does_not_lower_the_rate(self):
        candidate = self.add("accepted", 2, hired=True)[0]
        self.assertEqual(self.kpi()["acceptance_rate"], 100.0)
        self.client.post(
            f"{reverse('update-offer-letter-status')}?candidate_id={candidate.pk}",
            {"status": "joined"},
        )
        candidate.refresh_from_db()
        self.assertEqual(candidate.offer_letter_status, "joined")
        self.assertRate(100.0, accepted=2, offers=2)

    def test_shortlisted_without_an_offer_is_not_counted(self):
        self.add("accepted", hired=True)
        self.add("not_sent", 3, hired=True)
        self.assertRate(100.0, accepted=1, offers=1)

    def test_rate_stays_within_100_when_accepted_are_not_shortlisted(self):
        self.add("accepted", 2)
        self.add("rejected", hired=True)
        # 2 of 3
        self.assertRate(66.7, accepted=2, offers=3)

    def test_every_offer_made_counts_including_unanswered_ones(self):
        self.add("accepted", 3)
        self.add("joined", 2)
        self.add("rejected")
        self.add("sent")
        self.add("not_sent", 4)
        # (3 + 2) of (3 + 2 + 1 + 1)
        self.assertRate(71.4, accepted=5, offers=7)

    def test_no_offers_is_not_zero_percent(self):
        self.add("not_sent", 2, hired=True)
        self.assertRate(None, accepted=0, offers=0)

    def test_all_offers_rejected_is_zero_percent(self):
        self.add("rejected", 2)
        self.assertRate(0.0, accepted=0, offers=2)

    def test_archived_and_out_of_period_candidates_are_left_out(self):
        self.add("accepted")
        self.add("rejected", is_active=False)
        self.add("rejected", created_at=BEFORE_PERIOD)
        self.assertRate(100.0, accepted=1, offers=1)

    def test_closed_and_archived_recruitments_still_count(self):
        self.add("accepted")
        closed = self.recruit("Closed", self.company)
        self.add("rejected", recruitment=closed)
        archived = self.recruit("Archived", self.company)
        self.add("rejected", recruitment=archived)
        type(closed).objects.filter(pk=closed.pk).update(closed=True)
        type(archived).objects.filter(pk=archived.pk).update(is_active=False)
        # 1 of 3
        self.assertRate(33.3, accepted=1, offers=3)

    def test_only_the_selected_companys_offers_count(self):
        other = self.recruit("Other", make_company("Other Co"))
        self.add("accepted")
        self.add("rejected", 3, recruitment=other)
        self.assertRate(25.0, accepted=1, offers=4)
        self.select_company(str(self.company.pk))
        self.assertRate(100.0, accepted=1, offers=1)

    def test_user_without_access_gets_no_numbers(self):
        self.add("accepted")
        user = make_user("offer-nobody")
        make_employee(
            company=self.company, email="offer-nobody@test.horilla", user=user
        )
        self.client.force_login(user)
        self.assertEqual(self.kpi(), {"no_permission": True})

    def test_shortlisted_and_conversion_rate_are_unchanged(self):
        self.add("accepted", hired=True)
        self.add("joined")
        self.add("not_sent", 2, hired=True)
        self.add("sent")
        data = self.kpi()
        self.assertEqual(data["total_hired"], 3)
        self.assertEqual(data["total_candidates"], 5)
        self.assertEqual(data["conversion_rate"], 60.0)

    def test_agrees_with_the_offer_and_acceptance_report(self):
        from report.metrics.talent import offer_acceptance

        for status, count in (("accepted", 3), ("joined", 2), ("sent", 2)):
            self.add(status, count)
        filters = SimpleNamespace(
            from_date=date(2026, 3, 1),
            to_date=date(2026, 3, 31),
            recruitment_id=None,
            gender=None,
            source=None,
            offer_letter_status=None,
            job_position_id=None,
            department_id=None,
            company_id=None,
        )
        reported = [kpi["value"] for kpi in offer_acceptance(filters)["kpis"]]
        data = self.kpi()
        self.assertEqual(reported[0], data["offers_count"])
        self.assertEqual(reported[1], data["accepted_count"])
        self.assertEqual(reported[3], f"{data['acceptance_rate']}%")

    def test_card_shows_the_offers_made(self):
        response = self.client.get(reverse("recruitment-dashboard"))
        self.assertContains(response, "${escHtml(data.offers_count)}")
        self.assertContains(response, "data.acceptance_rate === null")
