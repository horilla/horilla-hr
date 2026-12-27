"""Skills, survey templates, talent pools and the LinkedIn account: what a
manager of one recruitment reads and changes there."""

from unittest import mock

from django.contrib.auth.models import Permission
from django.urls import reverse

from horilla.tests.security.test_release_b2_recruit_candidates import (
    NAME,
    OTHER_NAME,
    RecruitCase,
)
from recruitment.models import (
    LinkedInAccount,
    Recruitment,
    RecruitmentSurvey,
    Skill,
    SkillZone,
    SkillZoneCandidate,
    SurveyTemplate,
)


class SkillTests(RecruitCase):
    def test_the_skill_page_and_deleting(self):
        skill = Skill.objects.create(title="Rare skill")
        for persona in ("employee", "colleague"):
            with self.subTest(persona=persona):
                response = self.get(persona, "skills-view")
                self.assertDenied(response)
                self.assertNotLeaked(response, "Rare skill")
        for persona in ("employee", "colleague", "manager_of_one"):
            with self.subTest(persona=persona):
                self.post(persona, "delete-skills", query=f"?ids={skill.pk}")
                self.assertTrue(Skill.objects.filter(pk=skill.pk).exists())
        self.assert_opens("hr_manager", "skills-view", contains="skills-nav-view")
        self.post("hr_manager", "delete-skills", query=f"?ids={skill.pk}")
        self.assertFalse(Skill.objects.filter(pk=skill.pk).exists())


class LinkedInTests(RecruitCase):
    def test_checking_the_connection(self):
        account = LinkedInAccount.objects.create(
            username="Company page",
            email="page@test.horilla",
            api_token="token",
            sub_id="1",
            company_id=self.company_a,
        )
        with mock.patch("recruitment.views.linkedin.requests.get") as call:
            call.return_value.status_code = 200
            for persona in ("employee", "manager_of_one", "recruiter"):
                with self.subTest(persona=persona):
                    self.assertDenied(self.get(persona, "val-linkedin", account.pk))
            call.assert_not_called()
            self.assertEqual(
                self.get("hr_manager", "val-linkedin", account.pk).status_code, 200
            )
            call.assert_called_once()


class SurveyTests(RecruitCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.template, cls.question = cls.survey(cls.recruitment, "First survey")
        cls.other_template, cls.other_question = cls.survey(cls.second, "Next survey")

    @staticmethod
    def survey(recruitment, title):
        template = SurveyTemplate.objects.create(title=title, description="-")
        question = RecruitmentSurvey.objects.create(
            question=f"{title} question", type="text"
        )
        question.template_id.add(template)
        recruitment.survey_templates.add(template)
        return template, question

    def test_templates_and_questions(self):
        for name in (
            "list-survey-templates",
            "list-survey-questions",
            "survey-template-tab-list",
            "survey-question-tab-list",
        ):
            with self.subTest(route=name):
                response = self.get("manager_of_one", name)
                self.assertNotLeaked(response, "First survey")
                response = self.get("employee", name)
                self.assertNotLeaked(response, "First survey", "Next survey")
                self.assert_opens("recruiter", name, contains="First survey")
                self.assert_opens("hr_manager", name, contains="First survey")

    def test_one_question_and_one_form(self):
        cases = (
            ("survey-template-preview", (), {"title": "First survey"}, "First survey"),
            (
                "recruitment-application-survey",
                (),
                {"recId": self.recruitment.pk},
                "First survey",
            ),
            ("single-survey-view", (self.question.pk,), None, "First survey"),
        )
        for name, args, query, text in cases:
            for persona in ("manager_of_one", "employee"):
                with self.subTest(route=name, persona=persona):
                    response = self.get(persona, name, *args, query=query)
                    self.assertDenied(response)
                    self.assertNotLeaked(response, text)
            for persona in ("recruiter", "hr_manager"):
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, *args, query=query, contains=text)


class TalentPoolTests(RecruitCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.pool = SkillZone.objects.create(title="Shared pool", description="-")
        cls.entry = SkillZoneCandidate.objects.create(
            skill_zone_id=cls.pool, candidate_id=cls.candidate, reason="First reason"
        )
        cls.own_entry = SkillZoneCandidate.objects.create(
            skill_zone_id=cls.pool,
            candidate_id=cls.second_candidate,
            reason="Next reason",
        )

    def test_the_entries_are_those_of_the_visible_candidates(self):
        for name, view in (
            ("skill-zone-view", {}),
            ("skill-zone-filter", {"view": "list"}),
        ):
            with self.subTest(route=name, view=view):
                response = self.get("manager_of_one", name, query=view)
                self.assertNotLeaked(response, NAME, "First reason")
                self.assert_opens("hr_manager", name, query=view, contains=NAME)
                self.assert_opens("recruiter", name, query=view, contains=NAME)

    def test_the_entries_alone(self):
        def entries(persona):
            response = self.get(persona, "skill-zone-cand-filter")
            return {entry.pk for entry in response.context["candidates"]}

        self.assertEqual(entries("manager_of_one"), {self.own_entry.pk})
        self.assertEqual(entries("recruiter"), {self.entry.pk})
        self.assertEqual(entries("hr_manager"), {self.entry.pk, self.own_entry.pk})

    def test_the_permission_of_the_entries_shows_them(self):
        """Reading the pools is not reading who is in them."""
        self.users["colleague"].user_permissions.add(
            Permission.objects.get(
                content_type__app_label="recruitment", codename="view_skillzone"
            )
        )
        body = self.assert_opens("colleague", "skill-zone-view")
        self.assertNotIn(NAME, body)
        self.users["colleague"].user_permissions.add(
            Permission.objects.get(
                content_type__app_label="recruitment",
                codename="view_skillzonecandidate",
            )
        )
        self.assert_opens("colleague", "skill-zone-view", contains=NAME)

    def test_changing_an_entry(self):
        for name in ("skill-zone-cand-archive", "skill-zone-cand-delete"):
            with self.subTest(route=name):
                self.assertDenied(self.post("manager_of_one", name, self.entry.pk))
                self.entry.refresh_from_db()
                self.assertTrue(self.entry.is_active)
        self.assertDenied(
            self.get("manager_of_one", "skill-zone-cand-edit", self.entry.pk)
        )
        self.assert_opens("recruiter", "skill-zone-cand-edit", self.entry.pk)
        self.post("recruiter", "skill-zone-cand-delete", self.entry.pk)
        self.assertFalse(SkillZoneCandidate.objects.filter(pk=self.entry.pk).exists())

    def test_a_pool_with_candidates_of_somebody_else(self):
        self.assertDenied(self.get("manager_of_one", "skill-zone-update", self.pool.pk))
        self.assertDenied(
            self.post("manager_of_one", "skill-zone-archive", self.pool.pk)
        )
        self.assertDenied(
            self.post("manager_of_one", "skill-zone-delete", self.pool.pk)
        )
        self.assertTrue(
            SkillZone.objects.filter(pk=self.pool.pk, is_active=True).exists()
        )
        # Once only the own candidate is left, an archived one included, it is theirs.
        self.entry.delete()
        type(self.second_candidate).objects.filter(pk=self.second_candidate.pk).update(
            is_active=False
        )
        self.assert_opens("manager_of_one", "skill-zone-update", self.pool.pk)
        self.post("hr_manager", "skill-zone-archive", self.pool.pk)
        self.assertFalse(SkillZone.objects.get(pk=self.pool.pk).is_active)

    def test_adding_a_candidate_of_somebody_else(self):
        def add(candidate):
            self.client_as("manager_of_one").post(
                reverse("skill-zone-cand-create", args=[self.pool.pk]),
                {
                    "skill_zone_id": self.pool.pk,
                    "candidate_id": [candidate.pk],
                    "reason": "Added",
                },
                **self.HTMX,
            )
            return SkillZoneCandidate.objects.filter(
                candidate_id=candidate, reason="Added"
            ).exists()

        SkillZoneCandidate.objects.all().delete()
        self.assertFalse(add(self.candidate))
        self.assertTrue(add(self.second_candidate))
        self.assertNotIn(
            NAME,
            self.assert_opens(
                "manager_of_one",
                "skill-zone-cand-create",
                self.pool.pk,
                contains=OTHER_NAME,
            ),
        )


class OtherCompanyBoardTests(RecruitCase):
    """The permission to view recruitments covers the own company's boards."""

    def test_the_board_of_another_company(self):
        from horilla.testkit.factories import make_job_position, make_recruitment
        from horilla.tests.security.base import grant_app_permissions

        grant_app_permissions(self.other_user, ["recruitment", "onboarding"])
        own = make_recruitment(
            company=self.company_b,
            title="Own board",
            job_position=make_job_position(title="Own role"),
        )
        Recruitment.objects.entire().filter(pk=self.recruitment.pk).update(
            title="Far board"
        )
        for name in (
            "recruitment-pipeline-shell",
            "recruitment-pipeline-tab-nav",
            "get-stages-recruitment",
            "candidate-card-cbv",
            "onboarding-pipeline-shell",
            "onboarding-pipeline-tab-nav",
            "get-stages-onboarding",
            "candidate-card-cbv-onboarding",
        ):
            with self.subTest(route=name):
                response = self.get("other_company_employee", name, self.recruitment.pk)
                self.assertNotLeaked(response, "Far board", NAME, self.stage.stage)
                self.assert_opens("other_company_employee", name, own.pk)
