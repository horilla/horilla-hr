"""Managing one recruitment opens that recruitment: its candidates, notes,
interviews, documents and resumes, and nothing of the next one."""

from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from horilla.testkit.factories import make_stage
from horilla.tests.security.test_release_a_wp5_candidates import CandidateCase
from horilla.tests.security.test_release_a_wp5_media import upload
from horilla.tests.security.test_release_a_wp6_onboarding import PIXEL
from recruitment.cbv.candidate_profile import CandidateProfileView
from recruitment.models import (
    Candidate,
    CandidateDocument,
    InterviewSchedule,
    RecruitmentSurveyAnswer,
    Resume,
    StageNote,
)

NAME = "Priya Firstline"
OTHER_NAME = "Second Candidate"


class RecruitCase(CandidateCase):
    """``recruiter`` and ``stage_manager`` work on the first opening,
    ``manager_of_one`` runs the second one in the same company."""

    outsiders = ("manager_of_one", "employee")
    insiders = ("recruiter", "stage_manager", "hr_manager")

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        Candidate.objects.filter(pk=cls.candidate.pk).update(name=NAME)
        cls.candidate = Candidate.objects.get(pk=cls.candidate.pk)
        cls.interview = InterviewSchedule.objects.get(candidate_id=cls.candidate)
        cls.recruitment.is_published = True
        cls.recruitment.save()

    def get(self, persona, name, *args, query=None, **extra):
        return self.client_as(persona).get(
            reverse(name, args=args), query or {}, **{**self.HTMX, **extra}
        )

    def post(self, persona, name, *args, data=None, query=""):
        return self.client_as(persona).post(
            reverse(name, args=args) + query, data or {}, **self.HTMX
        )

    def assert_opens(self, persona, name, *args, contains=None, query=None):
        response = self.get(persona, name, *args, query=query)
        self.assertEqual(response.status_code, 200, f"{persona}: {name}")
        body = response.content.decode()
        self.assertNotIn("You don&#x27;t have permission", body, f"{persona}: {name}")
        self.assertNotIn("decorator_404", body)
        if contains is not None:
            self.assertIn(str(contains), body, f"{persona}: {name}")
        return body


class CandidateEditTests(RecruitCase):
    def test_the_edit_form_is_for_the_managers_of_the_candidate(self):
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                response = self.get(persona, "rec-candidate-update", self.candidate.pk)
                self.assertDenied(response)
                self.assertNotLeaked(response, NAME, self.candidate.email)
        for persona in self.insiders:
            with self.subTest(persona=persona):
                self.assert_opens(
                    persona, "rec-candidate-update", self.candidate.pk, contains=NAME
                )

    def save(self, persona, candidate, **changes):
        data = {
            "name": candidate.name,
            "email": candidate.email,
            "mobile": "12345",
            "recruitment_id": candidate.recruitment_id_id,
            "job_position_id": candidate.job_position_id_id,
            "stage_id": candidate.stage_id_id,
            "gender": "female",
            "profile": SimpleUploadedFile("face.gif", PIXEL),
            "is_active": "on",
            **changes,
        }
        return self.post(persona, "rec-candidate-update", candidate.pk, data=data)

    def test_saving(self):
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(self.save(persona, self.candidate, name="Changed"))
                self.candidate.refresh_from_db()
                self.assertEqual(self.candidate.name, NAME)
        for persona in ("recruiter", "stage_manager", "hr_manager"):
            with self.subTest(persona=persona):
                self.save(persona, self.candidate, name=f"By {persona}")
                self.candidate.refresh_from_db()
                self.assertEqual(self.candidate.name, f"By {persona}")

    def test_a_candidate_is_not_moved_into_a_recruitment_of_somebody_else(self):
        moved = {
            "recruitment_id": self.second.pk,
            "job_position_id": self.second.job_position_id_id,
            "stage_id": self.second_candidate.stage_id_id,
        }
        self.save("recruiter", self.candidate, **moved)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.recruitment_id, self.recruitment)
        # Somebody who may change every candidate still may.
        self.save("hr_manager", self.candidate, **moved)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.recruitment_id, self.second)

    def test_the_onboarding_manager_keeps_the_edit_form(self):
        from onboarding.models import CandidateStage, OnboardingStage

        stage = OnboardingStage.objects.filter(recruitment_id=self.recruitment).first()
        stage = stage or OnboardingStage.objects.create(
            stage_title="Papers", recruitment_id=self.recruitment
        )
        CandidateStage.objects.create(
            candidate_id=self.candidate, onboarding_stage_id=stage
        )
        self.users["colleague"].user_permissions.add(
            *self.permissions("onboarding.change_onboardingcandidate")
        )
        self.assert_opens(
            "colleague", "rec-candidate-update", self.candidate.pk, contains=NAME
        )

    @staticmethod
    def permissions(*names):
        from django.contrib.auth.models import Permission

        for name in names:
            app, codename = name.split(".")
            yield from Permission.objects.filter(
                content_type__app_label=app, codename=codename
            )

    def test_the_picture(self):
        self.candidate.profile.save("face.png", upload("face.png"))
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.post(persona, "delete-profile-image", self.candidate.pk)
                )
                self.candidate.refresh_from_db()
                self.assertTrue(self.candidate.profile)
        self.post("recruiter", "delete-profile-image", self.candidate.pk)
        self.candidate.refresh_from_db()
        self.assertFalse(self.candidate.profile)

    def test_the_invitation(self):
        from django.core import mail

        from recruitment.models import RecruitmentGeneralSetting

        RecruitmentGeneralSetting.objects.create(
            candidate_self_tracking=True, company_id=self.company_a
        )
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.post(persona, "candidate-send-invitation", self.candidate.pk)
                )
        self.assertEqual(mail.outbox, [])
        response = self.post(
            "recruiter", "candidate-send-invitation", self.candidate.pk
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("reloadMessagesButton", response.content.decode())


class NoteTests(RecruitCase):
    def setUp(self):
        super().setUp()
        self.note = self.make_note()

    def make_note(self):
        return StageNote.objects.create(
            candidate_id=self.candidate,
            stage_id=self.stage,
            description="Confidential remark",
            updated_by=self.recruiter,
        )

    def test_reading_and_editing_by_address(self):
        routes = [
            ("add-note", self.candidate.pk),
            ("create-note", self.candidate.pk),
            ("note-update", self.note.pk),
            ("note-update-individual", self.note.pk),
        ]
        for name, pk in routes:
            for persona in self.outsiders:
                with self.subTest(route=name, persona=persona):
                    response = self.get(persona, name, pk)
                    self.assertDenied(response)
                    self.assertNotLeaked(response, "Confidential remark", NAME)
            for persona in self.insiders:
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, pk)

    def test_changing_somebody_elses_note(self):
        def text(name):
            return lambda who: self.post(
                who,
                name,
                self.note.pk,
                data={
                    "description": "Rewritten",
                    "candidate_id": self.candidate.pk,
                    "stage_id": self.stage.pk,
                },
            )

        def action(name):
            return lambda who: self.post(who, name, self.note.pk)

        def state():
            note = StageNote.objects.filter(pk=self.note.pk).first()
            return note and (note.description, note.candidate_can_view)

        for name, send in (
            ("note-update", text("note-update")),
            ("note-update-individual", text("note-update-individual")),
            ("candidate-can-view-note", action("candidate-can-view-note")),
            ("note-delete", action("note-delete")),
            ("note-delete-individual", action("note-delete-individual")),
        ):
            for persona in self.outsiders + self.insiders:
                with self.subTest(route=name, persona=persona):
                    self.note = self.make_note()
                    before = state()
                    response = send(persona)
                    if persona in self.outsiders:
                        self.assertDenied(response)
                        self.assertEqual(state(), before)
                    else:
                        self.assertNotEqual(state(), before)

    def test_writing_a_note(self):
        for name in ("add-note", "create-note"):
            for persona in self.outsiders:
                with self.subTest(route=name, persona=persona):
                    response = self.post(
                        persona,
                        name,
                        self.candidate.pk,
                        data={"description": "Planted"},
                    )
                    self.assertDenied(response)
                    self.assertNotLeaked(response, "Confidential remark")
            self.assertFalse(StageNote.objects.filter(description="Planted").exists())
            for persona in self.insiders:
                with self.subTest(route=name, persona=persona):
                    self.post(
                        persona,
                        name,
                        self.candidate.pk,
                        data={"description": f"{name} {persona}"},
                    )
                    self.assertTrue(
                        StageNote.objects.filter(
                            description=f"{name} {persona}",
                            candidate_id=self.candidate,
                        ).exists()
                    )

    def test_a_note_stays_with_its_candidate(self):
        self.post(
            "recruiter",
            "note-update",
            self.note.pk,
            data={
                "description": "Moved",
                "candidate_id": self.second_candidate.pk,
            },
        )
        self.note.refresh_from_db()
        self.assertEqual(self.note.description, "Moved")
        self.assertEqual(self.note.candidate_id, self.candidate)

    def test_the_author_keeps_their_own_note(self):
        """Somebody moved off the recruitment may still correct what they wrote."""
        own = StageNote.objects.create(
            candidate_id=self.candidate,
            stage_id=self.stage,
            description="Mine",
            updated_by=self.manager,
        )
        self.assert_opens("manager_of_one", "note-update", own.pk, contains="Mine")
        self.post(
            "manager_of_one",
            "note-update",
            own.pk,
            data={"description": "Mine too", "candidate_id": self.candidate.pk},
        )
        own.refresh_from_db()
        self.assertEqual(own.description, "Mine too")
        self.post("manager_of_one", "note-delete", own.pk)
        self.assertFalse(StageNote.objects.filter(pk=own.pk).exists())


class ProfileTabTests(RecruitCase):
    def test_every_tab_belongs_to_the_managers_of_the_candidate(self):
        RecruitmentSurveyAnswer.objects.create(
            candidate_id=self.candidate,
            recruitment_id=self.recruitment,
            answer_json='{"Expected pay": ["Secret figure"]}',
        )
        StageNote.objects.create(
            candidate_id=self.candidate,
            stage_id=self.stage,
            description="Confidential remark",
            updated_by=self.recruiter,
        )
        tabs = list(CandidateProfileView.tabs)
        self.assertGreater(len(tabs), 6)
        for tab in tabs:
            url = str(tab["url"]).format(pk=self.candidate.pk)
            with self.subTest(tab=str(tab["title"])):
                response = self.client_as("manager_of_one").get(url, **self.HTMX)
                self.assertNotEqual(response.status_code, 500)
                self.assertNotLeaked(
                    response,
                    NAME,
                    self.candidate.email,
                    "Secret figure",
                    "Confidential remark",
                )
                allowed = self.client_as("hr_manager").get(url, **self.HTMX)
                self.assertEqual(allowed.status_code, 200)

    def test_the_recruiter_keeps_the_tabs(self):
        for tab in CandidateProfileView.tabs:
            url = str(tab["url"]).format(pk=self.candidate.pk)
            with self.subTest(tab=str(tab["title"])):
                response = self.client_as("recruiter").get(url, **self.HTMX)
                self.assertEqual(response.status_code, 200)

    def test_the_onboarding_tasks_by_their_own_address(self):
        response = self.get("manager_of_one", "get-cand-task", self.candidate.pk)
        self.assertDenied(response)
        for persona in ("recruiter", "hr_manager"):
            with self.subTest(persona=persona):
                self.assert_opens(persona, "get-cand-task", self.candidate.pk)


class InterviewTests(RecruitCase):
    def test_reading_an_interview(self):
        for name in ("interview-detail-view", "edit-interview"):
            with self.subTest(route=name):
                response = self.get("manager_of_one", name, self.interview.pk)
                self.assertDenied(response)
                self.assertNotLeaked(response, NAME)
            for persona in ("recruiter", "hr_manager"):
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, self.interview.pk, contains=NAME)
        self.assert_opens(
            "stage_manager", "edit-interview", self.interview.pk, contains=NAME
        )
        self.assertDenied(
            self.get("employee", "interview-detail-view", self.interview.pk)
        )

    def test_an_interviewer_opens_the_interview_they_hold(self):
        self.interview.employee_id.add(self.manager)
        self.assert_opens(
            "manager_of_one", "interview-detail-view", self.interview.pk, contains=NAME
        )

    def test_the_form_to_plan_one_names_no_foreign_candidate(self):
        response = self.get("manager_of_one", "interview-schedule", self.candidate.pk)
        self.assertDenied(response)
        self.assertNotLeaked(response, NAME)
        self.assert_opens(
            "recruiter", "interview-schedule", self.candidate.pk, contains=NAME
        )

    def test_removing_an_interviewer(self):
        args = (self.interview.pk, self.interviewer.pk)
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.post(persona, "interview-employee-remove", *args)
                )
                self.assertTrue(
                    self.interview.employee_id.filter(pk=self.interviewer.pk).exists()
                )
        self.post("recruiter", "interview-employee-remove", *args)
        self.assertFalse(
            self.interview.employee_id.filter(pk=self.interviewer.pk).exists()
        )

    def test_deleting(self):
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.post(persona, "delete-interview", self.interview.pk)
                )
                self.assertTrue(
                    InterviewSchedule.objects.filter(pk=self.interview.pk).exists()
                )
        self.post("recruiter", "delete-interview", self.interview.pk)
        self.assertFalse(
            InterviewSchedule.objects.filter(pk=self.interview.pk).exists()
        )

    def test_interviewers_of_a_foreign_interview_are_not_listed(self):
        self.interview.employee_id.set([self.recruiter])
        query = {"candidate_id": self.second_candidate.pk, "pk": self.interview.pk}
        response = self.get("manager_of_one", "get-interview-managers", query=query)
        self.assertNotLeaked(response, f'value="{self.recruiter.pk}" selected')


class DocumentTests(RecruitCase):
    def setUp(self):
        super().setUp()
        self.document = CandidateDocument.objects.create(
            title="Passport",
            candidate_id=self.candidate,
            document=upload("passport.pdf"),
            status="requested",
        )

    def status(self):
        self.document.refresh_from_db()
        return self.document.status

    def test_reviewing(self):
        for name, data in (
            ("candidate-document-approve", {}),
            ("candidate-document-reject", {"reject_reason": "Blurred"}),
        ):
            for persona in self.outsiders:
                with self.subTest(route=name, persona=persona):
                    self.assertDenied(
                        self.post(persona, name, self.document.pk, data=data)
                    )
                    self.assertEqual(self.status(), "requested")
        self.post("recruiter", "candidate-document-approve", self.document.pk)
        self.assertEqual(self.status(), "approved")
        self.post(
            "recruiter",
            "candidate-document-reject",
            self.document.pk,
            data={"reject_reason": "Blurred"},
        )
        self.assertEqual(self.status(), "rejected")


class ResumeTests(RecruitCase):
    def setUp(self):
        super().setUp()
        self.uploaded = Resume.objects.create(
            file=upload("secret_person.pdf"), recruitment_id=self.recruitment
        )
        self.query = f"?rec_id={self.recruitment.pk}"

    def test_reading_and_using_uploaded_resumes(self):
        response = self.get(
            "manager_of_one", "view-bulk-resume", query={"rec_id": self.recruitment.pk}
        )
        self.assertNotLeaked(response, "resume uploaded")
        self.assertDenied(response)
        self.assert_opens(
            "recruiter",
            "view-bulk-resume",
            query={"rec_id": self.recruitment.pk},
            contains="1 resume uploaded",
        )
        wanted = {
            "recruitmentId": self.recruitment.pk,
            "resumeId": self.uploaded.pk,
        }
        response = self.get("manager_of_one", "resume-application-form", query=wanted)
        self.assertNotLeaked(response, "secret_person")
        self.assertDenied(response)
        self.assert_opens(
            "recruiter",
            "resume-application-form",
            query=wanted,
            contains="secret_person",
        )

    def test_adding_and_deleting(self):
        for persona in self.outsiders:
            with self.subTest(persona=persona):
                self.assertDenied(
                    self.post(
                        persona,
                        "add-bulk-resume",
                        query=self.query,
                        data={"files": upload("new.pdf")},
                    )
                )
                self.assertDenied(
                    self.post(
                        persona,
                        "delete-resume-file",
                        query=f"{self.query}&ids={self.uploaded.pk}",
                    )
                )
                self.assertEqual(
                    list(Resume.objects.values_list("pk", flat=True)),
                    [self.uploaded.pk],
                )
        self.post(
            "recruiter",
            "delete-resume-file",
            query=f"{self.query}&ids={self.uploaded.pk}",
        )
        self.assertFalse(Resume.objects.exists())


class PipelineTests(RecruitCase):
    def test_the_board_of_a_foreign_recruitment(self):
        self.recruitment.title = "Hidden opening"
        self.recruitment.save()
        make_stage(recruitment=self.recruitment, stage="Hidden stage")
        routes = [
            ("get-stages-recruitment", self.recruitment.pk),
            ("candidate-card-cbv", self.recruitment.pk),
            ("recruitment-pipeline-shell", self.recruitment.pk),
            ("recruitment-pipeline-tab-nav", self.recruitment.pk),
            ("recruitment-pipeline-vacancy", self.recruitment.pk),
        ]
        for name, pk in routes:
            with self.subTest(route=name):
                response = self.get("manager_of_one", name, pk)
                self.assertDenied(response)
                self.assertNotLeaked(response, NAME, "Hidden stage", "Hidden opening")
            for persona in self.insiders:
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, pk)

    def test_the_older_board_routes(self):
        make_stage(recruitment=self.recruitment, stage="Hidden stage")
        cases = [
            ("pipeline-stages-component", ("list",), {"rec_id": self.recruitment.pk}),
            ("candidate-stage-component", (), {"stage_id": self.stage.pk}),
            ("get-stage-count", (), {"stage_id": self.stage.pk}),
        ]
        for name, args, query in cases:
            with self.subTest(route=name):
                response = self.get("manager_of_one", name, *args, query=query)
                self.assertNotLeaked(response, NAME, "Hidden stage")
                if name == "get-stage-count":
                    self.assertEqual(response.content, b"0")
                    self.assertEqual(
                        self.get("recruiter", name, query=query).content, b"1"
                    )
        self.assert_opens(
            "recruiter",
            "pipeline-stages-component",
            "list",
            query={"rec_id": self.recruitment.pk},
            contains="Hidden stage",
        )

    def test_the_candidates_of_the_search_are_the_visible_ones(self):
        client = self.client_as("manager_of_one")
        client.get(reverse("pipeline-search"), **self.HTMX)
        response = client.get(
            reverse("candidate-stage-component"),
            {"stage_id": self.stage.pk},
            **self.HTMX,
        )
        self.assertNotLeaked(response, NAME)
        response = client.get(
            reverse("candidate-stage-component"),
            {"stage_id": self.second_candidate.stage_id_id},
            **self.HTMX,
        )
        self.assertIn(OTHER_NAME, response.content.decode())

    def test_own_tracking_page_only(self):
        from recruitment.models import RecruitmentGeneralSetting

        RecruitmentGeneralSetting.objects.create(
            candidate_self_tracking=True, company_id=self.company_a
        )
        for name, args in (
            ("candidate-self-status-tracking", (self.candidate.pk,)),
            ("candidate-tracking-items", (self.candidate.pk, "notes")),
            ("candidate-add-notes", (self.candidate.pk,)),
        ):
            with self.subTest(route=name):
                response = self.get("manager_of_one", name, *args)
                self.assertNotLeaked(response, NAME)
        self.assert_opens(
            "recruiter",
            "candidate-self-status-tracking",
            self.candidate.pk,
            contains=NAME,
        )

    def test_every_search_option_of_the_pipeline_finds_the_candidate(self):
        manager = self.recruitment.recruitment_managers.first()
        found = {
            "title": self.recruitment.title,
            "candidate": NAME,
            "stage": self.candidate.stage_id.stage,
            "job_position_id": self.candidate.job_position_id.job_position,
            "company_id": self.company_a.company,
            "recruitment_managers": manager.employee_first_name,
        }
        page = self.get("hr_manager", "cbv-pipeline-nav").context_data
        self.assertEqual({name for name, _label in page["search_in"]}, set(found))
        for option, text in found.items():
            # These two choose the recruitment, not its candidates.
            other = option in ("title", "company_id")
            for search, shown in ((text, True), ("Nothing like it", other)):
                query = {"search": search.lower(), "search_field": option}
                with self.subTest(option=option, search=search):
                    rows = self.get(
                        "hr_manager",
                        "candidate-lists-cbv",
                        self.candidate.stage_id_id,
                        self.recruitment.pk,
                        query=query,
                    ).content.decode()
                    self.assertEqual(NAME in rows, shown)


class PublicFlowTests(RecruitCase):
    """Applicants have no account; their pages stay open to them."""

    def test_the_candidate_reads_the_own_page_and_writes_a_note(self):
        from recruitment.models import RecruitmentGeneralSetting

        RecruitmentGeneralSetting.objects.create(
            candidate_self_tracking=True, company_id=self.company_a
        )
        self.candidate.issue_portal_password("portal-pass-1")
        client = self.client_as("anonymous")
        client.post(
            reverse("candidate-login"),
            {"email": self.candidate.email, "password": "portal-pass-1"},
        )
        page = client.get(reverse("candidate-self-status-tracking"))
        self.assertEqual(page.status_code, 200)
        self.assertIn(NAME, page.content.decode())
        client.post(
            reverse("candidate-add-notes", args=[self.candidate.pk]),
            {"description": "Available from May"},
        )
        self.assertTrue(
            StageNote.objects.filter(
                candidate_id=self.candidate, description="Available from May"
            ).exists()
        )
        client.post(
            reverse("candidate-add-notes", args=[self.second_candidate.pk]),
            {"description": "Planted"},
        )
        self.assertFalse(StageNote.objects.filter(description="Planted").exists())

    def application(self, **changes):
        return {
            "name": "New Applicant",
            "email": "applicant@test.horilla",
            "mobile": "5551234",
            "recruitment_id": self.recruitment.pk,
            "job_position_id": self.recruitment.job_position_id_id,
            "gender": "female",
            "referral_source": self.referral_source(),
            "resume": SimpleUploadedFile("cv.pdf", b"%PDF-1.7 synthetic"),
            **changes,
        }

    @staticmethod
    def referral_source():
        field = Candidate._meta.get_field("referral_source")
        return next(
            key
            for key, _label in field.choices
            if key not in ("other", "resume_shortlisting")
        )

    def setUp(self):
        super().setUp()
        type(self.recruitment).objects.filter(pk=self.recruitment.pk).update(
            optional_profile_image=True, optional_resume=True
        )

    def apply(self, client=None, **changes):
        client = client or self.client_as("anonymous")
        return client.post(
            f"{reverse('application-form')}?recruitmentId={self.recruitment.pk}",
            self.application(**changes),
        )

    def test_applying(self):
        page = self.client_as("anonymous").get(
            reverse("application-form"), {"recruitmentId": self.recruitment.pk}
        )
        self.assertEqual(page.status_code, 200)
        self.apply()
        self.assertTrue(
            Candidate.objects.filter(email="applicant@test.horilla").exists()
        )

    def test_a_closed_opening_takes_no_application(self):
        for change in ({"closed": True}, {"is_active": False}):
            with self.subTest(**change):
                type(self.recruitment).objects.filter(pk=self.recruitment.pk).update(
                    **change
                )
                page = self.client_as("anonymous").get(
                    reverse("application-form"), {"recruitmentId": self.recruitment.pk}
                )
                self.assertRedirects(
                    page, reverse("open-recruitments"), fetch_redirect_response=False
                )
                self.apply()
                self.assertFalse(
                    Candidate.objects.filter(email="applicant@test.horilla").exists()
                )
                type(self.recruitment).objects.filter(pk=self.recruitment.pk).update(
                    closed=False, is_active=True
                )

    def test_the_number_of_applications_from_one_address_is_limited(self):
        from django.core.cache import cache

        from recruitment.views import surveys

        cache.clear()
        self.addCleanup(cache.clear)
        with mock.patch.object(surveys, "APPLICATION_ADDRESS_LIMIT", 3):
            codes = [
                self.apply(email=f"flood{n}@test.horilla").status_code for n in range(5)
            ]
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        self.assertEqual(Candidate.objects.filter(email__startswith="flood").count(), 3)
