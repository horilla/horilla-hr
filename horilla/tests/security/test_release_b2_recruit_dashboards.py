"""The figures and names on the recruitment and onboarding dashboards are those
of the recruitments the reader works on."""

from datetime import date, timedelta


from horilla.testkit.factories import make_candidate, make_stage
from horilla.tests.security.test_release_b2_recruit_candidates import RecruitCase
from onboarding.models import CandidateStage, OnboardingStage, OnboardingTask
from recruitment.models import (
    Candidate,
    InterviewSchedule,
    Recruitment,
    RejectedCandidate,
    RejectReason,
    SkillZone,
    SkillZoneCandidate,
)

PERIOD = {
    "from_date": (date.today() - timedelta(days=40)).isoformat(),
    "to_date": (date.today() + timedelta(days=40)).isoformat(),
}


class DashboardCase(RecruitCase):
    """The first opening holds one hired and one rejected candidate, the second
    opening (``manager_of_one``) one plain candidate."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Recruitment.objects.filter(pk=cls.recruitment.pk).update(
            title="Hidden opening", vacancy=7, is_event_based=False
        )
        Recruitment.objects.filter(pk=cls.second.pk).update(
            title="Own opening", vacancy=2, is_event_based=False
        )
        hired = make_stage(
            recruitment=cls.recruitment, stage="Done", stage_type="shortlisted"
        )
        Candidate.objects.filter(pk=cls.candidate.pk).update(
            stage_id=hired,
            hired=True,
            start_onboard=True,
            joining_date=date.today(),
            offer_letter_status="accepted",
            referral_source="linkedin",
        )
        InterviewSchedule.objects.filter(pk=cls.interview.pk).update(
            interview_date=date.today() + timedelta(days=2)
        )
        turned_down = make_candidate(
            recruitment=cls.recruitment,
            stage=cls.stage,
            email="down@test.horilla",
            name="Turned Down",
        )
        rejected = RejectedCandidate.objects.create(
            candidate_id=turned_down, description="-"
        )
        rejected.reject_reason_id.add(RejectReason.objects.create(title="Too junior"))
        Candidate.objects.filter(pk=turned_down.pk).update(canceled=True)
        cls.candidate = Candidate.objects.get(pk=cls.candidate.pk)
        cls.pool = SkillZone.objects.create(title="Pool", description="-")
        SkillZoneCandidate.objects.create(
            skill_zone_id=cls.pool, candidate_id=cls.candidate, reason="-"
        )

    def json(self, persona, name, **query):
        response = self.get(persona, name, query=query)
        self.assertEqual(response.status_code, 200, name)
        return response.json()


class RecruitmentDashboardTests(DashboardCase):
    def test_the_summary(self):
        own = self.json("manager_of_one", "recruitment-dashboard-kpi", **PERIOD)
        self.assertEqual(own["ongoing_recruitments"], 1)
        self.assertEqual(own["total_vacancy"], 2)
        self.assertEqual(own["total_candidates"], 1)
        self.assertEqual(own["total_hired"], 0)
        everything = self.json("hr_manager", "recruitment-dashboard-kpi", **PERIOD)
        self.assertEqual(everything["ongoing_recruitments"], 2)
        self.assertEqual(everything["total_vacancy"], 9)
        self.assertEqual(everything["total_candidates"], 3)
        self.assertEqual(everything["total_hired"], 1)
        recruiter = self.json("stage_manager", "recruitment-dashboard-kpi", **PERIOD)
        self.assertEqual(recruiter["total_vacancy"], 7)
        self.assertEqual(recruiter["total_hired"], 1)

    def test_the_charts_name_own_recruitments_only(self):
        for name in (
            "recruitment-dashboard-pipeline",
            "recruitment-dashboard-source-quality",
            "recruitment-dashboard-vacancy-hired",
            "recruitment-dashboard-managers",
            "recruitment-dashboard-time-to-hire",
            "recruitment-dashboard-interviews",
            "recruitment-dashboard-rejection-reasons",
            "recruitment-dashboard-talent-pool",
            "recruitment-dashboard-source",
            "recruitment-dashboard-source-conv",
        ):
            with self.subTest(route=name):
                foreign = str(self.json("manager_of_one", name, **PERIOD))
                for secret in (
                    "Hidden opening",
                    "Priya",
                    "Too junior",
                    "Pool",
                    "linkedin",
                ):
                    self.assertNotIn(secret, foreign)
                for persona in ("recruiter", "hr_manager"):
                    seen = str(self.json(persona, name, **PERIOD))
                    self.assertTrue(
                        any(
                            word in seen
                            for word in (
                                "Hidden opening",
                                "Priya",
                                "Too junior",
                                "Pool",
                                "linkedin",
                                "software",
                                "not_set",
                            )
                        ),
                        f"{persona}: {seen}",
                    )

    def test_the_counts(self):
        def offers(persona):
            data = self.json(persona, "recruitment-dashboard-offer-status")
            return dict(zip(data["statuses"], data["data"]))["accepted"]

        def shortlisted(persona, name, key):
            rows = self.json(persona, name)[key]
            return next(row["count"] for row in rows if row["type"] == "shortlisted")

        def joinings(persona):
            return sum(
                self.json(persona, "recruitment-dashboard-joinings", **PERIOD)["data"]
            )

        for persona, expected in (
            ("manager_of_one", 0),
            ("recruiter", 1),
            ("hr_manager", 1),
        ):
            with self.subTest(persona=persona):
                self.assertEqual(offers(persona), expected)
                self.assertEqual(joinings(persona), expected)
                self.assertEqual(
                    shortlisted(
                        persona, "recruitment-dashboard-stage-summary", "stages"
                    ),
                    expected,
                )
                self.assertEqual(
                    shortlisted(
                        persona, "recruitment-dashboard-conversion", "conversions"
                    ),
                    expected,
                )

    def test_the_older_charts(self):
        for name in ("recruitment-pipeline", "hired-candidate-chart"):
            with self.subTest(route=name):
                Recruitment.objects.update(start_date=date.today())
                self.assertNotIn(
                    "Hidden opening", str(self.json("manager_of_one", name))
                )
                self.assertIn("Hidden opening", str(self.json("recruiter", name)))
                self.assertIn("Hidden opening", str(self.json("hr_manager", name)))
        self.assertEqual(
            sum(self.json("manager_of_one", "dashboard-hiring")["dataSet"][0]["data"]),
            0,
        )
        self.assertEqual(
            sum(self.json("recruiter", "dashboard-hiring")["dataSet"][0]["data"]), 1
        )
        for persona, expected in (("manager_of_one", 2), ("hr_manager", 9)):
            data = self.json(persona, "dashboard-vacancy")["dataSet"][0]["data"]
            self.assertEqual(sum(row[0] for row in data), expected)
        for persona, expected in (("manager_of_one", 0), ("recruiter", 1)):
            rows = self.json(persona, "candidate-status")["dataSet"]
            self.assertEqual(sum(row["data"] for row in rows[1:]), expected)

    def test_the_lists(self):
        for name, secret in (
            ("candidate-on-onboard-dashboard", "Priya"),
            ("ongoing-recruitment-dashboard", "Hidden opening"),
            ("skill-zone-status-dashboard", "1 Candidate"),
        ):
            with self.subTest(route=name):
                response = self.get("manager_of_one", name)
                self.assertEqual(response.status_code, 200)
                self.assertNotLeaked(response, secret)
                for persona in ("recruiter", "hr_manager"):
                    self.assert_opens(persona, name, contains=secret)

    def test_the_hiring_table_counts_own_candidates(self):
        def hired(persona):
            from recruitment.cbv.dashboard import CurrentHiringList

            response = self.get(persona, "current-hiring-pipeline-dashboard")
            self.assertEqual(response.status_code, 200)
            self.assertIsNotNone(CurrentHiringList)
            return sum(row.hired_count for row in response.context["queryset"])

        self.assertEqual(hired("manager_of_one"), 0)
        self.assertEqual(hired("recruiter"), 1)
        self.assertEqual(hired("hr_manager"), 1)


class OnboardingDashboardTests(DashboardCase):
    """``colleague`` runs a task of the first opening, ``manager_of_one`` a stage
    of the second one."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.first_stage = OnboardingStage.objects.create(
            stage_title="Hidden papers",
            recruitment_id=cls.recruitment,
            is_final_stage=True,
        )
        cls.own_stage = OnboardingStage.objects.create(
            stage_title="Own papers", recruitment_id=cls.second
        )
        cls.own_stage.employee_id.add(cls.manager)
        CandidateStage.objects.create(
            candidate_id=cls.candidate, onboarding_stage_id=cls.first_stage
        )
        cls.task = OnboardingTask.objects.create(
            task_title="Badge", stage_id=cls.first_stage
        )
        cls.task.employee_id.add(cls.colleague)
        for opening in (cls.recruitment, cls.second):
            opening.open_positions.add(opening.job_position_id)

    def test_the_summary(self):
        for persona, expected in (
            ("manager_of_one", 0),
            ("colleague", 1),
            ("hr_manager", 1),
        ):
            with self.subTest(persona=persona):
                data = self.json(persona, "onboarding-dashboard-kpi")
                self.assertEqual(data["total_candidates"], expected)
                self.assertEqual(data["completed_all_time"], expected)
        self.assertEqual(
            self.json("employee", "onboarding-dashboard-kpi"), {"no_permission": True}
        )

    def test_the_positions(self):
        hidden = self.recruitment.job_position_id.job_position
        for name in (
            "onboarding-dashboard-position",
            "onboarding-dashboard-completion-trend",
        ):
            with self.subTest(route=name):
                rows = self.json("manager_of_one", name)["positions"]
                self.assertNotIn(hidden, [row["position"] for row in rows])
                for persona in ("colleague", "hr_manager"):
                    rows = self.json(persona, name)["positions"]
                    self.assertIn(
                        (hidden, 1), [(row["position"], row["count"]) for row in rows]
                    )
