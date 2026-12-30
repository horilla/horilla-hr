"""
An anonymous survey keeps nothing that names the person who answered, and its results
appear only when enough people have answered.
"""

import datetime
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from horilla.testkit import make_employee
from horilla.tests.security.base import SecurityProofCase
from surveys.models import (
    Survey,
    SurveyAnswer,
    SurveyInvitation,
    SurveyQuestion,
    SurveyResponse,
)


class SurveyCase(SecurityProofCase):
    def setUp(self):
        cache.clear()

    def make_survey(self, anonymous=True, status=Survey.STATUS_OPEN):
        survey = Survey.objects.create(
            title="Pulse",
            status=status,
            is_anonymous=anonymous,
            company_id=self.company_a,
        )
        self.note = SurveyQuestion.objects.create(
            survey=survey, sequence=1, type=SurveyQuestion.TYPE_TEXT, question="Note?"
        )
        self.years = SurveyQuestion.objects.create(
            survey=survey, sequence=2, type=SurveyQuestion.TYPE_NUMBER, question="Age?"
        )
        return survey

    def answer(self, survey, employee, note, persona=None):
        invitation, _new = SurveyInvitation.objects.get_or_create(
            survey=survey,
            employee=employee,
            defaults={"token": SurveyInvitation.new_token()},
        )
        response = self.client_as(persona).post(
            reverse("survey-answer", args=[invitation.token]),
            {f"q{self.note.pk}": note, f"q{self.years.pk}": "40"},
        )
        self.assertContains(response, "your answers are in")
        invitation.refresh_from_db()
        return invitation

    def results(self, survey):
        return self.client_as("superuser").get(
            reverse("survey-results-tab", args=[survey.pk])
        )

    def export(self, survey):
        return self.client_as("superuser").get(
            reverse("survey-export", args=[survey.pk])
        )


class AnonymousTraceTests(SurveyCase):
    def test_a_signed_in_answer_names_nobody_and_no_moment(self):
        invitation = self.answer(self.make_survey(), self.employee, "x", "employee")
        row = SurveyResponse.objects.get()
        self.assertIsNone(row.created_by)
        self.assertIsNone(row.modified_by)
        self.assertIsNone(row.invitation)
        for moment in (row.created_at, row.started_at, row.submitted_at):
            self.assertEqual(
                timezone.localtime(moment).time(), datetime.time(0), moment
            )
        self.assertTrue(invitation.submitted())
        self.assertIsNone(invitation.submitted_at)

    def test_a_named_survey_keeps_who_and_when(self):
        survey = self.make_survey(anonymous=False)
        invitation = self.answer(survey, self.employee, "x", "employee")
        row = SurveyResponse.objects.get()
        self.assertEqual(row.created_by, self.employee_user)
        self.assertEqual(row.invitation, invitation)
        self.assertIsNotNone(invitation.submitted_at)

    def test_an_answer_that_arrives_after_the_submission_is_not_kept(self):
        """A save that was already on its way when the person submitted."""
        survey = self.make_survey()
        invitation = SurveyInvitation.objects.create(
            survey=survey, employee=self.employee, token=SurveyInvitation.new_token()
        )
        url = reverse("survey-answer", args=[invitation.token])
        from surveys import public

        found = public.find_invitation

        def submitted_meanwhile(request, token):
            result = found(request, token)
            SurveyInvitation.objects.filter(pk=invitation.pk).update(
                status=SurveyInvitation.STATUS_SUBMITTED
            )
            return result

        with mock.patch.object(public, "find_invitation", submitted_meanwhile):
            self.client_as("employee").post(
                url + "?autosave=1", {f"q{self.note.pk}": "late"}
            )
        self.assertFalse(SurveyResponse.objects.exists())

    def test_anonymity_is_fixed_once_the_survey_was_opened(self):
        for status, stays in (
            (Survey.STATUS_DRAFT, False),
            (Survey.STATUS_OPEN, True),
            (Survey.STATUS_CLOSED, True),
        ):
            survey = self.make_survey(status=status)
            response = self.client_as("superuser").post(
                reverse("survey-edit", args=[survey.pk]),
                {"title": "Pulse 2", "audience": "all"},
                **self.HTMX,
            )
            self.assertEqual(response.status_code, 200)
            survey.refresh_from_db()
            self.assertEqual(survey.title, "Pulse 2")
            self.assertEqual(survey.is_anonymous, stays, status)

    def test_a_named_survey_does_not_become_anonymous_after_opening(self):
        survey = self.make_survey(anonymous=False)
        self.client_as("superuser").post(
            reverse("survey-edit", args=[survey.pk]),
            {"title": "Pulse", "audience": "all", "is_anonymous": "on"},
            **self.HTMX,
        )
        survey.refresh_from_db()
        self.assertFalse(survey.is_anonymous)

    def test_the_audience_list_shows_no_time_for_an_anonymous_survey(self):
        for anonymous in (True, False):
            survey = self.make_survey(anonymous=anonymous)
            self.answer(survey, self.employee, "x")
            page = self.client_as("superuser").get(
                reverse("survey-invitations", args=[survey.pk]), **self.HTMX
            )
            self.assertContains(page, "Submitted")
            today = timezone.localtime().strftime("%d.%m.%Y")
            self.assertEqual(today in page.content.decode(), not anonymous)


class AnonymousResultsTests(SurveyCase):
    def test_nothing_before_the_third_answer(self):
        survey = self.make_survey()
        self.answer(survey, self.employee, "first words")
        self.answer(survey, self.colleague, "second words")
        page = self.results(survey)
        self.assertNotContains(page, "first words")
        self.assertNotContains(page, "second words")
        self.assertContains(page, "3")
        self.assertNotIn(b"words", self.export(survey).content)

        self.answer(survey, self.report, "third words")
        page = self.results(survey)
        for words in ("first words", "second words", "third words"):
            self.assertContains(page, words)
            self.assertIn(words, self.export(survey).content.decode("utf-8-sig"))

    @override_settings(HORILLA_SURVEY_MIN_ANONYMOUS_ANSWERS=1)
    def test_the_number_is_a_setting(self):
        survey = self.make_survey()
        self.answer(survey, self.employee, "first words")
        self.assertContains(self.results(survey), "first words")

    def test_a_named_survey_shows_from_the_first_answer(self):
        survey = self.make_survey(anonymous=False)
        self.answer(survey, self.employee, "first words")
        self.assertContains(self.results(survey), "first words")
        self.assertIn(b"first words", self.export(survey).content)

    def test_the_texts_are_not_in_the_order_of_submission(self):
        survey = self.make_survey()
        written = []
        for index in range(12):
            person = make_employee(
                company=self.company_a, email=f"p{index}@survey.horilla"
            )
            written.append(f"words {index:02}")
            self.answer(survey, person, written[-1])
        shown = [self.results(survey).context["results"][0]["texts"] for _ in range(3)]
        for texts in shown:
            self.assertCountEqual(texts, written)
        self.assertTrue(any(texts != written for texts in shown))

    def test_a_department_does_not_split_an_anonymous_survey(self):
        survey = self.make_survey()
        for person in (self.employee, self.colleague, self.report):
            self.answer(survey, person, "words")
        url = reverse("survey-results-tab", args=[survey.pk])
        page = self.client_as("superuser").get(url + "?department=1")
        self.assertEqual(page.context["total"], 3)


class ExistingAnswersTests(SurveyCase):
    """The step that brings the answers of earlier versions to the same rule."""

    def test_earlier_anonymous_answers_lose_the_traces_and_stay(self):
        import importlib

        from django.apps import apps

        step = importlib.import_module(
            "surveys.migrations.0003_anonymous_answers_keep_no_trace"
        )
        moment = timezone.now().replace(minute=17, second=23, microsecond=5)
        for anonymous in (True, False):
            survey = self.make_survey(anonymous=anonymous)
            invitation = SurveyInvitation.objects.create(
                survey=survey,
                employee=self.employee,
                token=SurveyInvitation.new_token(),
                status=SurveyInvitation.STATUS_SUBMITTED,
                submitted_at=moment,
            )
            row = SurveyResponse.objects.create(
                survey=survey,
                invitation=None if anonymous else invitation,
                is_draft=False,
                submitted_at=moment,
            )
            SurveyResponse.objects.filter(pk=row.pk).update(
                created_by=self.employee_user, modified_by=self.employee_user
            )
            SurveyAnswer.objects.create(response=row, question=self.note, value="kept")
            for _ in range(2):  # it can run twice
                step.forget_who_answered(apps, None)
            row.refresh_from_db()
            invitation.refresh_from_db()
            self.assertEqual(row.answers.get().value, "kept")
            self.assertEqual(row.created_by is None, anonymous)
            self.assertEqual(row.modified_by is None, anonymous)
            self.assertEqual(invitation.submitted_at is None, anonymous)
            self.assertEqual(row.submitted_at == moment, not anonymous)
            self.assertEqual(
                timezone.localtime(row.submitted_at).date(),
                timezone.localtime(moment).date(),
            )
            if anonymous:
                self.assertEqual(row.created_at, row.submitted_at)
                self.assertEqual(row.started_at, row.submitted_at)
