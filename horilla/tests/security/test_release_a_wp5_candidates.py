"""Rating a candidate, asking one for documents and scheduling an interview are
for the people who work on that candidate, and none of it opens the resume."""

from datetime import date, timedelta

from django.urls import reverse
from rest_framework.test import APIClient

from horilla.testkit.factories import (
    make_candidate,
    make_job_position,
    make_recruitment,
    make_stage,
)
from horilla.tests.security.test_release_a_wp5_media import MediaCase, upload
from recruitment.models import (
    CandidateDocument,
    CandidateDocumentRequest,
    CandidateRating,
    InterviewSchedule,
)

DOCUMENT_REQUEST = reverse("candidate-document-request")


class CandidateCase(MediaCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # A second opening, run by somebody else in the same company.
        cls.second = make_recruitment(
            company=cls.company_a,
            title="Second",
            job_position=make_job_position(title="Second role"),
        )
        cls.second.recruitment_managers.add(cls.manager)
        cls.second_candidate = make_candidate(
            recruitment=cls.second,
            stage=make_stage(recruitment=cls.second),
            email="second@test.horilla",
            name="Second Candidate",
        )

    def setUp(self):
        super().setUp()
        self.candidate.resume.save("cv.pdf", upload("cv.pdf"))
        self.resume = self.candidate.resume.name


class RatingTests(CandidateCase):
    def rate(self, persona, name="create-candidate-rating", rating=4):
        return self.client_as(persona).post(
            reverse(name, args=[self.candidate.pk]), {"rating": rating}
        )

    def ratings(self):
        return list(
            CandidateRating.objects.filter(candidate_id=self.candidate).values_list(
                "rating", flat=True
            )
        )

    def test_uninvolved_people_cannot_rate_or_reach_the_resume(self):
        for persona in ("employee", "other_manager", "manager_of_one"):
            with self.subTest(persona=persona):
                self.assert_refused(persona, self.resume)
                self.rate(persona)
                self.assertEqual(self.ratings(), [])
                self.assert_refused(persona, self.resume)

    def test_uninvolved_people_cannot_change_an_earlier_rating(self):
        CandidateRating.objects.create(
            candidate_id=self.candidate, employee_id=self.employee, rating=1
        )
        self.rate("employee", "update-candidate-rating")
        self.assertEqual(self.ratings(), [1])
        # Nor does that rating open the file.
        self.assert_refused("employee", self.resume)

    def test_the_people_working_on_the_candidate_rate(self):
        for persona in ("recruiter", "stage_manager", "interviewer", "hr_manager"):
            with self.subTest(persona=persona):
                self.rate(persona, rating=4)
                self.assertEqual(self.ratings(), [4])
                self.rate(persona, "update-candidate-rating", rating=2)
                self.assertEqual(self.ratings(), [2])
                CandidateRating.objects.all().delete()

    def test_other_company_administrator_cannot_rate(self):
        self.rate("other_company_admin")
        self.assertEqual(self.ratings(), [])


class DocumentRequestTests(CandidateCase):
    def ask(self, persona, *candidates):
        return self.client_as(persona).post(
            DOCUMENT_REQUEST,
            {
                "title": "Identity",
                "format": "any",
                "candidate_id": [c.pk for c in candidates],
            },
            **self.HTMX,
        )

    def offered(self, persona):
        response = self.client_as(persona).get(DOCUMENT_REQUEST, **self.HTMX)
        return response, response.content.decode()

    def test_uninvolved_people_cannot_ask_or_see_the_candidates(self):
        for persona in ("employee", "other_manager"):
            with self.subTest(persona=persona):
                response, body = self.offered(persona)
                self.assertDenied(response)
                self.assertNotIn("Second Candidate", body)
                self.assertDenied(self.ask(persona, self.candidate))
                self.assertFalse(CandidateDocumentRequest.objects.exists())
                self.assertFalse(CandidateDocument.objects.exists())
                self.assert_refused(persona, self.resume)

    def test_a_recruiter_asks_only_own_candidates(self):
        for persona in ("recruiter", "stage_manager"):
            with self.subTest(persona=persona):
                _response, body = self.offered(persona)
                self.assertIn(self.candidate.name, body)
                self.assertNotIn("Second Candidate", body)
                self.ask(persona, self.candidate, self.second_candidate)
                self.assertFalse(CandidateDocumentRequest.objects.exists())
                self.ask(persona, self.candidate)
                self.assertEqual(
                    CandidateDocument.objects.get().candidate_id, self.candidate
                )
                CandidateDocument.objects.all().delete()
                CandidateDocumentRequest.objects.all().delete()

    def test_permission_holder_asks_any_candidate_of_the_company(self):
        self.ask("hr_manager", self.candidate, self.second_candidate)
        self.assertEqual(CandidateDocument.objects.count(), 2)

    def test_other_company_administrator_cannot_ask(self):
        self.ask("other_company_admin", self.candidate)
        self.assertFalse(CandidateDocumentRequest.objects.exists())

    def test_having_asked_does_not_open_the_answer(self):
        document = CandidateDocument.objects.create(
            title="Identity", candidate_id=self.candidate, document=upload()
        )
        CandidateDocument.objects.update(created_by=self.employee_user)
        self.assert_refused("employee", document.document.name)


class InterviewTests(CandidateCase):
    def form(self, candidate, *people):
        return {
            "candidate_id": candidate.pk,
            "employee_id": [person.pk for person in people],
            "interview_date": (date.today() + timedelta(days=3)).isoformat(),
            "interview_time": "10:00",
        }

    def schedule(self, persona, candidate, *people):
        return self.client_as(persona).post(
            reverse("create-interview-schedule"),
            self.form(candidate, *people),
            **self.HTMX,
        )

    def test_a_recruiter_schedules_only_own_candidates(self):
        before = InterviewSchedule.objects.count()
        # manager_of_one runs the second opening, not this candidate's.
        self.assertDenied(self.schedule("manager_of_one", self.candidate, self.manager))
        self.assertEqual(InterviewSchedule.objects.count(), before)
        self.assert_refused("manager_of_one", self.resume)
        self.schedule("manager_of_one", self.second_candidate, self.employee)
        self.assertEqual(InterviewSchedule.objects.count(), before + 1)

    def test_a_recruiter_cannot_join_the_interview_of_another_opening(self):
        interview = InterviewSchedule.objects.get(candidate_id=self.candidate)
        url = reverse("edit-interview", args=[interview.pk])
        for candidate in (self.candidate, self.second_candidate):
            self.client_as("manager_of_one").post(
                url, self.form(candidate, self.manager), **self.HTMX
            )
            interview.refresh_from_db()
            self.assertEqual(interview.candidate_id, self.candidate)
            self.assertEqual(list(interview.employee_id.all()), [self.interviewer])
        self.assert_refused("manager_of_one", self.resume)

    def test_recruiter_and_interviewer_can_change_the_interview(self):
        interview = InterviewSchedule.objects.get(candidate_id=self.candidate)
        url = reverse("edit-interview", args=[interview.pk])
        self.client_as("recruiter").post(
            url, self.form(self.candidate, self.interviewer, self.manager), **self.HTMX
        )
        self.assertEqual(interview.employee_id.count(), 2)
        # Now an interviewer here and a manager elsewhere.
        self.client_as("manager_of_one").post(
            url, self.form(self.candidate, self.manager), **self.HTMX
        )
        self.assertEqual(list(interview.employee_id.all()), [self.manager])
        self.assert_reads("manager_of_one", self.resume)

    def test_an_interview_arranged_for_oneself_does_not_open_the_resume(self):
        InterviewSchedule.objects.filter(candidate_id=self.candidate).update(
            created_by=self.users["interviewer"]
        )
        self.assert_refused("interviewer", self.resume)


class ApiTests(CandidateCase):
    RATING = "/api/v1/recruitment/candidate-rating/"
    REQUEST = "/api/v1/recruitment/candidate-document-request/"

    def api(self, persona):
        client = APIClient(raise_request_exception=False)
        login = client.post(
            "/api/v1/auth/login/", {"username": persona, "password": "pass"}
        )
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.json()['access']}")
        return client

    def rate(self, persona, url=None, method="post", **data):
        data = {
            "candidate_id_write": self.candidate.pk,
            "employee_id": self.employee.pk,
            "rating": 3,
            **data,
        }
        return getattr(self.api(persona), method)(url or self.RATING, data).status_code

    def test_rating_needs_the_permission_and_the_company(self):
        self.assertEqual(self.rate("employee"), 401)
        self.assertEqual(self.rate("other_company_admin"), 400)
        self.assertFalse(CandidateRating.objects.exists())
        self.assertEqual(self.rate("hr_manager"), 201)

        url = f"{self.RATING}{CandidateRating.objects.get().pk}/"
        self.assertEqual(self.rate("employee", url, "put", rating=5), 401)
        self.assertEqual(self.rate("other_company_admin", url, "put", rating=5), 404)
        self.assertEqual(CandidateRating.objects.get().rating, 3)
        self.assertEqual(self.rate("hr_manager", url, "put", rating=5), 200)
        self.assertEqual(CandidateRating.objects.get().rating, 5)

    def test_document_request_needs_the_permission_and_the_company(self):
        data = {
            "title": "Identity",
            "format": "any",
            "candidate_id_write": self.candidate.pk,
        }
        for persona, status in (("employee", 401), ("other_company_admin", 400)):
            response = self.api(persona).post(self.REQUEST, data)
            self.assertEqual(response.status_code, status, persona)
        self.assertFalse(CandidateDocument.objects.exists())
