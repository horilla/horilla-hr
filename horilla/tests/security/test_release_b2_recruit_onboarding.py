"""Managing the onboarding of one recruitment opens that onboarding, not the
next one."""

import json
import re

from django.urls import reverse

from horilla.testkit.factories import make_stage
from horilla.tests.security.test_release_b2_recruit_candidates import (
    NAME,
    OTHER_NAME,
    RecruitCase,
)
from onboarding.models import (
    CandidateStage,
    CandidateTask,
    OnboardingStage,
    OnboardingTask,
)
from recruitment.models import Candidate, Recruitment


class OnboardingCase(RecruitCase):
    """In the first opening ``colleague`` manages the onboarding stage and
    ``interviewer`` its task; ``manager_of_one`` runs the second opening."""

    team = ("recruiter", "colleague", "interviewer", "hr_manager")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Recruitment.objects.filter(pk=cls.recruitment.pk).update(title="First opening")
        Recruitment.objects.filter(pk=cls.second.pk).update(title="Next opening")
        Candidate.objects.filter(
            pk__in=[cls.candidate.pk, cls.second_candidate.pk]
        ).update(hired=True, start_onboard=True)
        cls.papers, cls.papers_task, cls.papers_row = cls.onboard(
            cls.recruitment, cls.candidate, "Papers"
        )
        cls.other_papers, cls.other_task, cls.other_row = cls.onboard(
            cls.second, cls.second_candidate, "Other papers"
        )
        cls.papers.employee_id.add(cls.colleague)
        cls.papers_task.employee_id.add(cls.interviewer)

    def setUp(self):
        super().setUp()  # saves the candidate, which sets these from the stage
        Candidate.objects.filter(pk=self.candidate.pk).update(
            hired=True, start_onboard=True
        )

    @classmethod
    def onboard(cls, recruitment, candidate, title):
        stage = OnboardingStage.objects.create(
            stage_title=title, recruitment_id=recruitment
        )
        CandidateStage.objects.update_or_create(
            candidate_id=candidate, defaults={"onboarding_stage_id": stage}
        )
        task = OnboardingTask.objects.create(task_title=f"{title} sign", stage_id=stage)
        task.candidates.add(candidate)
        row = CandidateTask.objects.create(
            candidate_id=candidate, stage_id=stage, onboarding_task_id=task
        )
        return stage, task, row


class PipelineTests(OnboardingCase):
    def test_the_board_of_one_recruitment(self):
        for name in (
            "onboarding-pipeline-shell",
            "onboarding-pipeline-tab-nav",
            "get-stages-onboarding",
            "candidate-card-cbv-onboarding",
        ):
            for persona in self.outsiders:
                with self.subTest(route=name, persona=persona):
                    response = self.get(persona, name, self.recruitment.pk)
                    self.assertDenied(response)
                    self.assertNotLeaked(response, NAME, "First opening")
            for persona in self.team:
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, self.recruitment.pk)

    def test_the_tabs(self):
        name = "cbv-pipeline-tab-onboarding"
        body = self.assert_opens("manager_of_one", name, contains="Next opening")
        self.assertNotIn("First opening", body)
        body = self.assert_opens("colleague", name, contains="First opening")
        self.assertNotIn("Next opening", body)
        body = self.assert_opens("hr_manager", name, contains="First opening")
        self.assertIn("Next opening", body)

    def test_the_candidates_of_a_stage(self):
        query = {
            "onboarding_stage_id": self.papers.pk,
            "recruitment_id": self.recruitment.pk,
        }
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                response = self.get(
                    persona, "candidate-lists-cbv-onboarding", query=query
                )
                self.assertNotLeaked(response, NAME, "Papers sign")
        for persona in self.team:
            with self.subTest(persona=persona):
                self.assert_opens(
                    persona,
                    "candidate-lists-cbv-onboarding",
                    query=query,
                    contains=NAME,
                )

    def test_selecting_all_candidates(self):
        def ids(persona):
            return self.get(persona, "candidate-select-onboarding").json()[
                "employee_ids"
            ]

        first, second = str(self.candidate.pk), str(self.second_candidate.pk)
        self.assertEqual(ids("employee"), [])
        self.assertEqual(ids("manager_of_one"), [second])
        self.assertEqual(ids("recruiter"), [first])
        self.assertEqual(sorted(ids("hr_manager")), sorted([first, second]))

    def test_the_chart(self):
        def titles(persona):
            return self.get(persona, "onboard-candidate-chart").json()["labels"]

        self.assertNotIn("First opening", str(titles("manager_of_one")))
        self.assertIn("Next opening", str(titles("manager_of_one")))
        self.assertIn("First opening", str(titles("colleague")))
        self.assertIn("First opening", str(titles("hr_manager")))


class OnboardingTaskTests(OnboardingCase):
    def create(self, persona, stage, posted_stage=None, candidates=(), name=None):
        """Titles of the tasks the post created."""
        posted_stage = posted_stage or stage
        data = {
            "stage_id": posted_stage.pk,
            "task_title": f"By {persona}",
            "managers": [self.hr.pk],
            "candidates": [candidate.pk for candidate in candidates],
        }
        if name == "class":
            self.client_as(persona).post(
                reverse("task-creation", args=[stage.pk]), data, **self.HTMX
            )
        else:
            self.client_as(persona).post(
                f"{reverse('task-creation')}?stage_id={stage.pk}", data, **self.HTMX
            )
        task = OnboardingTask.objects.filter(task_title=f"By {persona}").first()
        if task is None:
            return None
        found = (
            task.stage_id,
            {
                row.candidate_id
                for row in CandidateTask.objects.filter(onboarding_task_id=task)
            },
        )
        CandidateTask.objects.filter(onboarding_task_id=task).delete()
        task.delete()
        return found

    def test_adding_a_task(self):
        for kind in ("function", "class"):
            for persona in ("manager_of_one", "employee", "interviewer"):
                with self.subTest(kind=kind, persona=persona):
                    self.assertIsNone(
                        self.create(
                            persona, self.papers, candidates=[self.candidate], name=kind
                        )
                    )
            for persona in ("recruiter", "colleague", "hr_manager"):
                with self.subTest(kind=kind, persona=persona):
                    self.assertEqual(
                        self.create(
                            persona, self.papers, candidates=[self.candidate], name=kind
                        ),
                        (self.papers, {self.candidate}),
                    )

    def test_the_posted_stage_and_candidates_belong_to_the_caller(self):
        for kind in ("function", "class"):
            with self.subTest(kind=kind):
                self.assertIsNone(
                    self.create(
                        "manager_of_one",
                        self.other_papers,
                        posted_stage=self.papers,
                        candidates=[self.candidate],
                        name=kind,
                    )
                )
                self.assertEqual(
                    self.create(
                        "manager_of_one",
                        self.other_papers,
                        candidates=[self.candidate, self.second_candidate],
                        name=kind,
                    ),
                    (self.other_papers, {self.second_candidate}),
                )

    def test_the_status_of_a_task(self):
        def change(persona, status):
            self.client_as(persona).post(
                f"{reverse('change-task-status')}?task_id={self.papers_row.pk}",
                {"task_status": status, "status": status},
                **self.HTMX,
            )
            self.papers_row.refresh_from_db()
            return self.papers_row.status

        CandidateTask.objects.filter(pk=self.papers_row.pk).update(status="todo")
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertEqual(change(persona, "done"), "todo")
        for persona, status in (
            ("interviewer", "ongoing"),
            ("colleague", "stuck"),
            ("recruiter", "scheduled"),
            ("hr_manager", "done"),
        ):
            with self.subTest(persona=persona):
                self.assertEqual(change(persona, status), status)

    def test_reading_the_status(self):
        def read(persona, candidate, row_of):
            return self.get(
                persona,
                "get-status",
                self.papers_task.pk,
                query={
                    "cand_id": candidate.pk,
                    "cand_stage": CandidateStage.objects.get(candidate_id=row_of).pk,
                },
            )

        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(read(persona, self.candidate, self.candidate))
                # Naming the stage row of the own candidate does not help.
                self.assertDenied(read(persona, self.candidate, self.second_candidate))
        for persona in self.team:
            with self.subTest(persona=persona):
                self.assertEqual(
                    read(persona, self.candidate, self.candidate).status_code, 200
                )


class StageMoveTests(OnboardingCase):
    def test_the_answer_holds_the_own_recruitment_only(self):
        """The table that comes back is that of the candidate moved."""
        response = self.client_as("manager_of_one").post(
            reverse("candidate-stage-bulk-update"),
            {
                "ids": "[]",
                "recruitment": self.recruitment.pk,
                "stage": self.papers.pk,
            },
            **self.HTMX,
        )
        self.assertDenied(response)
        self.assertNotLeaked(response, NAME)
        response = self.client_as("manager_of_one").post(
            reverse(
                "candidate-stage-update",
                args=[self.second_candidate.pk, self.recruitment.pk],
            ),
            {"stage": self.other_papers.pk},
            **self.HTMX,
        )
        self.assertNotLeaked(response, NAME)

    def test_the_own_candidate_moves(self):
        later = OnboardingStage.objects.create(
            stage_title="Later", recruitment_id=self.second
        )
        response = self.client_as("manager_of_one").post(
            reverse("candidate-stage-bulk-update"),
            {
                "ids": f"[{self.second_candidate.pk}, {self.candidate.pk}]",
                "recruitment": self.second.pk,
                "stage": later.pk,
            },
            **self.HTMX,
        )
        self.assertContains(response, OTHER_NAME)
        self.assertEqual(
            CandidateStage.objects.get(
                candidate_id=self.second_candidate
            ).onboarding_stage_id,
            later,
        )
        self.assertEqual(
            CandidateStage.objects.get(candidate_id=self.candidate).onboarding_stage_id,
            self.papers,
        )


class BulkStageTests(OnboardingCase):
    """A bulk update moves the candidates to the stage that was checked, in
    their own recruitment."""

    def bulk(self, persona, name, args, query, records, **data):
        page = self.client_as("hr_manager").get(
            reverse(name, args=args) + query, **self.HTMX
        )
        token = re.search(r"get-bulk-update-([^/\"]+)/", page.content.decode()).group(1)
        return self.client_as(persona).post(
            f"/post-bulk-update-{token}/{query}",
            {"instance_ids": json.dumps([record.pk for record in records]), **data},
            **self.HTMX,
        )

    def test_onboarding_stays_in_the_recruitment(self):
        next_stage = OnboardingStage.objects.create(
            stage_title="Contract", recruitment_id=self.recruitment
        )
        entry = CandidateStage.objects.get(candidate_id=self.candidate)
        status = {f"bulk_task_status_{self.papers_task.pk}": "done"}

        def move(value, **data):
            self.bulk(
                "colleague",
                "candidate-lists-cbv-onboarding",
                [],
                f"?onboarding_stage_id={self.papers.pk}"
                f"&recruitment_id={self.recruitment.pk}",
                [entry],
                onboarding_stage_id=value,
                **data,
            )
            entry.refresh_from_db()
            return entry.onboarding_stage_id

        foreign = self.other_papers.pk
        for value in (
            foreign,
            f" {foreign}",
            f"+{foreign}",
            [foreign, next_stage.pk],
            "x",
        ):
            with self.subTest(value=value):
                self.assertEqual(move(value, **status), self.papers)
                self.papers_row.refresh_from_db()
                self.assertEqual(self.papers_row.status, "todo")
        self.assertEqual(move(f" {next_stage.pk}"), next_stage)

    def test_recruitment_writes_the_stage_it_checked(self):
        foreign = self.second_candidate.stage_id
        current = self.candidate.stage_id
        next_stage = make_stage(recruitment=self.recruitment, stage="Trial")

        def move(value):
            self.bulk(
                "recruiter",
                "candidate-lists-cbv",
                [current.pk, self.recruitment.pk],
                "",
                [self.candidate],
                stage_id=value,
            )
            return Candidate.objects.get(pk=self.candidate.pk).stage_id

        for value in (
            foreign.pk,
            f"+{foreign.pk}",
            [foreign.pk, next_stage.pk],
            [foreign.pk, ""],
            "x",
        ):
            with self.subTest(value=value):
                self.assertEqual(move(value), current)
        self.assertEqual(move(f"+{next_stage.pk}"), next_stage)
