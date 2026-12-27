"""The record rule of a profile page decides for the page and for each of its tabs."""

from __future__ import annotations

from django.contrib.messages.storage.cookie import CookieStorage
from django.http import HttpResponse
from django.test import RequestFactory

from horilla.testkit import factories
from horilla.tests.security.base import SecurityProofCase
from horilla_views.cbv_methods import employee_record_rule
from horilla_views.generic.cbv.views import HorillaProfileView, dispatch_profile_tab

DENIED = "oh-404__title"


class CandidateTabRuleTests(SecurityProofCase):
    """``manager_of_one`` manages the first recruitment, not the second."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.own, cls.foreign = [
            factories.make_recruitment(
                company=cls.company_a,
                title=title,
                job_position=factories.make_job_position(title=f"Job {title}"),
            )
            for title in ("Own", "Foreign")
        ]
        cls.own.recruitment_managers.add(cls.manager)
        cls.candidates = {
            recruitment.title: factories.make_candidate(
                recruitment=recruitment,
                stage=recruitment.stage_set.first(),
                email=f"{recruitment.title}@test.horilla",
                name=f"Candidate {recruitment.title}",
            )
            for recruitment in (cls.own, cls.foreign)
        }

    def refused_tabs(self, persona, candidate):
        """Title of each candidate tab, with whether the caller is refused."""
        client = self.client_as(persona)
        prefix = "candidateprofileview-"
        answers = {}
        for key in HorillaProfileView._tab_view_registry:
            if key.startswith(prefix):
                response = client.get(f"/hzp-tab/{key}/{candidate.pk}/", **self.HTMX)
                answers[key[len(prefix) :]] = (
                    response.status_code in (403, 404)
                    or DENIED in response.content.decode(errors="ignore")
                )
        self.assertGreaterEqual(len(answers), 5)
        return answers

    def test_tabs_follow_the_rule_of_the_profile(self):
        answers = self.refused_tabs("manager_of_one", self.candidates["Foreign"])
        self.assertEqual([tab for tab, refused in answers.items() if not refused], [])

    def test_control_own_recruitment_and_permission_holder(self):
        for persona, title in (("manager_of_one", "Own"), ("hr_manager", "Foreign")):
            answers = self.refused_tabs(persona, self.candidates[title])
            for tab in ("About", "Resume", "History"):
                self.assertFalse(answers[tab], (persona, tab))


class ProfileRuleHookTests(SecurityProofCase):
    """A profile class that only declares ``record_rule``."""

    def setUp(self):
        super().setUp()
        from employee.models import Employee

        def everybody(request, instance, perms):
            return True

        class RuleProfile(HorillaProfileView):
            model = Employee
            record_rule = employee_record_rule("employee.view_employee")
            tabs = [
                {
                    "title": "Facts",
                    "view": lambda request, pk: HttpResponse("facts"),
                    "accessibility": everybody,
                }
            ]

            def render_to_response(self, context, **kwargs):
                return HttpResponse("profile")

            def get_context_data(self, **kwargs):
                return {}

        self.profile = RuleProfile
        self.key = "ruleprofile-Facts"
        self.addCleanup(HorillaProfileView._tab_view_registry.pop, self.key)
        self.addCleanup(HorillaProfileView._tab_meta_registry.pop, self.key)

    def answers(self, persona):
        from horilla.horilla_middlewares import _thread_locals

        request = RequestFactory().get("/", **self.HTMX)
        request.user = self.users[persona]
        request.session = self.client_as(persona).session
        request._messages = CookieStorage(request)
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)
        page = self.profile.as_view()(request, pk=self.report.pk)
        tab = dispatch_profile_tab(request, self.key, self.report.pk)
        return [response.content.decode() for response in (page, tab)]

    def test_page_and_tab_are_refused(self):
        for persona in ("employee", "colleague"):
            page, tab = self.answers(persona)
            self.assertNotEqual(page, "profile", persona)
            self.assertNotEqual(tab, "facts", persona)

    def test_control_owner_manager_and_permission_holder(self):
        for persona in ("report", "manager_of_one", "hr_manager", "superuser"):
            self.assertEqual(self.answers(persona), ["profile", "facts"], persona)
