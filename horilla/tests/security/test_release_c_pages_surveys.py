"""
An anonymous survey keeps nothing that names the person who answered, and its results
appear only when enough people have answered.
"""

import datetime
from unittest import mock

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from horilla.testkit import make_employee
from horilla.testkit.company import clear_selected_company
from horilla.tests.security.base import SecurityProofCase
from surveys.models import (
    Questionnaire,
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


class OtherCompanySelectedTests(SurveyCase):
    """The link decides which survey is answered, not the company chosen on the site."""

    def setUp(self):
        super().setUp()
        self.survey = self.make_survey()
        self.invitation = SurveyInvitation.objects.create(
            survey=self.survey,
            employee=self.superuser,
            token=SurveyInvitation.new_token(),
        )
        self.url = reverse("survey-answer", args=[self.invitation.token])
        self.person = self.client_as("superuser")
        session = self.person.session
        session["selected_company"] = str(self.company_b.pk)
        session.save()

    def values(self, note="words"):
        return {f"q{self.note.pk}": note, f"q{self.years.pk}": "40"}

    def test_the_questions_and_the_saved_answers_are_shown(self):
        self.assertContains(self.person.get(self.url), "Note?")
        self.person.post(self.url + "?autosave=1", self.values("half done"))
        self.assertContains(self.person.get(self.url), "half done")

    def test_a_submitted_answer_is_complete_and_names_nobody(self):
        self.person.post(self.url + "?autosave=1", self.values("half done"))
        self.assertContains(
            self.person.post(self.url, self.values()), "your answers are in"
        )
        clear_selected_company()
        row = SurveyResponse._base_manager.get()
        self.assertFalse(row.is_draft)
        self.assertIsNone(row.invitation_id)
        self.assertIsNone(row.created_by_id)
        self.assertIsNone(row.modified_by_id)
        self.assertEqual(
            set(SurveyAnswer._base_manager.values_list("value", flat=True)),
            {"words", 40},
        )
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.submitted())

    def test_a_submitted_answer_has_no_number_of_its_draft(self):
        self.person.post(self.url + "?autosave=1", self.values("half done"))
        clear_selected_company()
        draft = SurveyResponse._base_manager.get().pk
        numbers = set(SurveyAnswer._base_manager.values_list("pk", flat=True))
        self.person.post(self.url, self.values())
        clear_selected_company()
        self.assertNotEqual(SurveyResponse._base_manager.get().pk, draft)
        answers = SurveyAnswer._base_manager.all()
        self.assertEqual(set(answers.values_list("value", flat=True)), {"words", 40})
        self.assertFalse(numbers & set(answers.values_list("pk", flat=True)))

    def test_nothing_is_submitted_when_the_answer_cannot_be_closed(self):
        self.person.post(self.url + "?autosave=1", self.values("half done"))
        with mock.patch("surveys.public._close_response", return_value=0):
            with self.assertLogs("django.request", "ERROR"):
                response = self.person.post(self.url, self.values("final"))
        self.assertEqual(response.status_code, 500)
        clear_selected_company()
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status, SurveyInvitation.STATUS_STARTED)
        self.assertTrue(SurveyResponse._base_manager.get().is_draft)
        self.assertIn(
            "half done", SurveyAnswer._base_manager.values_list("value", flat=True)
        )


class ReleasedInGroupsTests(SurveyCase):
    """Results before and after one more answer do not differ by that answer."""

    def people(self, count, start=0):
        return [
            make_employee(company=self.company_a, email=f"g{i}@survey.horilla")
            for i in range(start, start + count)
        ]

    def seen(self, survey):
        """What the results page and the export show."""
        page = self.results(survey)
        results = page.context["results"]
        texts = sorted(results[0]["texts"]) if results else []
        export = self.export(survey).content.decode("utf-8-sig")
        self.assertEqual(
            sorted(w for w in texts if w in export), texts, "page and export differ"
        )
        return page.context["total"], texts, export

    def test_answers_join_in_groups(self):
        survey = self.make_survey()
        shown = []
        for index, person in enumerate(self.people(7), start=1):
            self.answer(survey, person, f"words {index}")
            total, texts, export = self.seen(survey)
            shown.append(total)
            self.assertEqual(texts, [f"words {i}" for i in range(1, total + 1)])
            for hidden in range(total + 1, index + 1):
                self.assertNotIn(f"words {hidden}", export)
        self.assertEqual(shown, [0, 0, 3, 3, 3, 6, 6])

    def test_the_page_says_how_many_wait(self):
        survey = self.make_survey()
        people = self.people(4)
        self.answer(survey, people[0], "words 1")
        self.assertContains(self.results(survey), "1 answer is waiting")
        self.answer(survey, people[1], "words 2")
        self.assertContains(self.results(survey), "2 answers are waiting")
        client = self.client_as("superuser")
        client.get(reverse("survey-export", args=[survey.pk]))
        self.assertIn(
            "2 answers are waiting",
            client.get(reverse("surveys-dashboard")).content.decode(),
        )
        self.answer(survey, people[2], "words 3")
        self.assertNotContains(self.results(survey), "waiting")
        self.answer(survey, people[3], "words 4")
        self.assertContains(self.results(survey), "1 answer is waiting")

    def test_closing_and_opening_again_releases_nothing(self):
        survey = self.make_survey()
        for index, person in enumerate(self.people(4), start=1):
            self.answer(survey, person, f"words {index}")
        client = self.client_as("superuser")
        for name in ("survey-close", "survey-open"):
            client.post(reverse(name, args=[survey.pk]))
            self.assertEqual(self.seen(survey)[0], 3, name)

    def test_the_order_of_starting_does_not_change_the_group(self):
        survey = self.make_survey()
        people = self.people(4)
        late = SurveyInvitation.objects.create(
            survey=survey, employee=people[0], token=SurveyInvitation.new_token()
        )
        url = reverse("survey-answer", args=[late.token])
        self.client_as(None).post(url + "?autosave=1", {f"q{self.note.pk}": "early"})
        for index, person in enumerate(people[1:], start=1):
            self.answer(survey, person, f"words {index}")
        self.answer(survey, people[0], "early")
        self.assertEqual(self.seen(survey)[1], ["words 1", "words 2", "words 3"])

    def test_the_export_gives_no_day_for_an_anonymous_answer(self):
        day = timezone.localtime().strftime("%Y-%m-%d")
        for anonymous in (True, False):
            survey = self.make_survey(anonymous=anonymous)
            for person in (self.employee, self.colleague, self.report):
                self.answer(survey, person, "words")
            text = self.export(survey).content.decode("utf-8-sig")
            self.assertIn("words", text)
            self.assertEqual(day in text, not anonymous)

    def test_a_named_survey_shows_each_answer_at_once(self):
        survey = self.make_survey(anonymous=False)
        for index, person in enumerate(self.people(4), start=1):
            self.answer(survey, person, f"words {index}")
            self.assertEqual(self.seen(survey)[0], index)
            self.assertNotContains(self.results(survey), "waiting")


class FixedQuestionsTests(SurveyCase):
    def add(self, survey, text="Added later?"):
        return self.client_as("superuser").post(
            reverse("survey-question-add") + f"?survey={survey.pk}",
            {"question": text, "type": "text"},
            **self.HTMX,
        )

    def started(self, survey, submit):
        invitation = SurveyInvitation.objects.create(
            survey=survey, employee=self.employee, token=SurveyInvitation.new_token()
        )
        self.client_as(None).post(
            reverse("survey-answer", args=[invitation.token])
            + ("" if submit else "?autosave=1"),
            {f"q{self.note.pk}": "words"},
        )

    def test_no_question_joins_after_the_first_answer(self):
        for submit in (False, True):
            survey = self.make_survey()
            self.add(survey, "Before?")
            self.assertEqual(survey.questions.count(), 3)
            self.started(survey, submit)
            self.add(survey)
            self.assertEqual(survey.questions.count(), 3, submit)
            page = self.client_as("superuser").get(
                reverse("survey-questions-tab", args=[survey.pk])
            )
            self.assertNotContains(page, reverse("survey-question-add"))
            self.assertContains(page, "questions can no longer be changed")

    def test_the_form_says_why(self):
        survey = self.make_survey()
        self.started(survey, True)
        client = self.client_as("superuser")
        client.get(reverse("survey-question-add") + f"?survey={survey.pk}", **self.HTMX)
        page = client.get(reverse("surveys-dashboard"))
        self.assertContains(page, "questions can no longer be changed")

    def test_the_library_adds_none_either(self):
        survey = self.make_survey()
        library = Questionnaire.objects.create(
            title="Kept",
            questions=[{"type": "text", "question": "From the library?"}],
        )
        library.copy_questions_to(survey)
        self.assertEqual(survey.questions.count(), 3)
        self.started(survey, False)
        with self.assertRaises(ValidationError):
            library.copy_questions_to(survey)
        self.assertEqual(survey.questions.count(), 3)

    def edit(self, row, **changes):
        data = {"question": row.question, "type": row.type, **changes}
        return self.client_as("superuser").post(
            reverse("survey-question-edit", args=[row.pk]), data, **self.HTMX
        )

    @staticmethod
    def stored(question):
        return SurveyQuestion.objects.values(
            "question", "type", "options", "is_required", "sequence", "survey"
        ).get(pk=question.pk)

    CHANGES = (
        {"question": "Another text?"},
        {"type": "textarea"},
        {"type": "choice", "options_text": "One\nTwo"},
        {"is_required": "on"},
    )

    def test_no_question_changes_after_the_first_answer(self):
        for submit in (False, True):
            survey = self.make_survey()
            self.started(survey, submit)
            for question in (self.note, self.years):
                before = self.stored(question)
                for change in self.CHANGES:
                    self.edit(question, **change)
                    self.assertEqual(self.stored(question), before, (submit, change))
            page = self.client_as("superuser").get(
                reverse("survey-questions-tab", args=[survey.pk])
            )
            self.assertNotContains(
                page, reverse("survey-question-edit", args=[self.note.pk])
            )
            self.assertContains(
                page, reverse("survey-question-delete", args=[self.years.pk])
            )

    def test_questions_change_as_before_without_an_answer_or_with_names(self):
        for anonymous in (True, False):
            survey = self.make_survey(anonymous=anonymous)
            if not anonymous:
                self.started(survey, True)
            for change in self.CHANGES:
                self.edit(self.note, **change)
                stored = self.stored(self.note)
                for name, value in change.items():
                    if name == "options_text":
                        name, value = "options", value.split("\n")
                    if name == "is_required":
                        value = True
                    self.assertEqual(stored[name], value, (anonymous, change))
            self.assertContains(
                self.client_as("superuser").get(
                    reverse("survey-questions-tab", args=[survey.pk])
                ),
                reverse("survey-question-edit", args=[self.note.pk]),
            )

    def test_a_form_that_was_open_when_the_first_answer_came_is_refused(self):
        """The rule is asked again when the question is stored, not only at the start."""
        from surveys.cbv import surveys as pages

        checked = pages.SurveyQuestionForm.is_valid
        survey = self.make_survey()

        def answered_meanwhile(form):
            valid = checked(form)
            if not SurveyResponse.objects.filter(survey=survey).exists():
                self.started(survey, False)
            return valid

        before = self.stored(self.note)
        with mock.patch.object(
            pages.SurveyQuestionForm, "is_valid", answered_meanwhile
        ):
            self.edit(self.note, question="Another text?")
        self.assertTrue(SurveyResponse.objects.filter(survey=survey).exists())
        self.assertEqual(self.stored(self.note), before)

    def test_code_that_stores_a_question_meets_the_same_rule(self):
        survey = self.make_survey()
        self.started(survey, False)
        self.note.question = "Another text?"
        with self.assertRaises(ValidationError):
            self.note.save()
        with self.assertRaises(ValidationError):
            SurveyQuestion.objects.create(survey=survey, type="text", question="New?")

    def test_the_order_still_changes_and_an_unanswered_question_can_go(self):
        survey = self.make_survey()
        self.started(survey, False)
        client = self.client_as("superuser")
        client.post(
            reverse("survey-reorder", args=[survey.pk]),
            {"order": f"[{self.years.pk}, {self.note.pk}]"},
        )
        self.assertEqual(self.stored(self.years)["sequence"], 1)
        client.post(reverse("survey-question-delete", args=[self.note.pk]))
        self.assertTrue(SurveyQuestion.objects.filter(pk=self.note.pk).exists())
        client.post(reverse("survey-question-delete", args=[self.years.pk]))
        self.assertFalse(SurveyQuestion.objects.filter(pk=self.years.pk).exists())
        self.add(survey, "Age?")
        self.assertEqual(survey.questions.count(), 1)

    def test_a_named_survey_takes_questions_as_before(self):
        survey = self.make_survey(anonymous=False)
        self.started(survey, True)
        self.add(survey)
        self.assertEqual(survey.questions.count(), 3)


class OtherPagesTests(SurveyCase):
    """Pages beside the results do not show single answers either."""

    def test_the_notification_administration_hides_the_personal_link(self):
        from notifications.models import Notification

        token = SurveyInvitation.new_token()
        link = f"https://hr.example.test/surveys/s/{token}/"
        row = Notification.objects.create(
            recipient=self.employee.employee_user_id,
            actor=self.superuser,
            verb="You are invited",
            description=f"Open {link}",
            data={"redirect": link, "icon": "clipboard"},
        )
        client = self.client_as("superuser")
        url = reverse("admin:notifications_notification_change", args=[row.pk])
        page = client.get(url)
        self.assertContains(page, "clipboard")
        self.assertNotContains(page, token)
        own = self.superuser.employee_user_id
        client.post(url, {"level": "info", "recipient": own.pk, "verb": "x"})
        row.refresh_from_db()
        self.assertEqual(row.recipient, self.employee.employee_user_id)
        self.assertEqual(row.data["redirect"], link)
        self.assertEqual(row.verb, "You are invited")
        page = client.get(reverse("admin:notifications_notification_add"))
        self.assertContains(page, 'name="verb"')

    def test_the_delete_dialog_shows_no_answer(self):
        survey = self.make_survey()
        self.answer(survey, self.employee, "first words")
        client = self.client_as("superuser")
        url = reverse(
            "generic-delete-related",
            args=["surveys.Survey", survey.pk, "surveys.SurveyAnswer"],
        )
        for query in ("", "?search=first", "?field=value"):
            page = client.get(url + query, **self.HTMX)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "first words")
        self.assertNotIn("first words", str(SurveyAnswer.objects.first()))

    def test_answers_are_never_in_the_change_history(self):
        from auditlog.registry import auditlog

        from horilla_audit.forms import model_choices
        from horilla_audit.models import AuditModelConfig
        from horilla_audit.registry import apply_audit_configuration

        self.addCleanup(apply_audit_configuration)
        self.addCleanup(AuditModelConfig.objects.all().delete)
        offered = {path.lower() for path, _label in model_choices()}
        self.assertIn("surveys.survey", offered)
        self.assertNotIn("surveys.surveyresponse", offered)
        for name in ("Survey", "SurveyResponse", "SurveyAnswer"):
            AuditModelConfig.objects.create(
                app_label="surveys", model_name=name, is_enabled=True
            )
        apply_audit_configuration()
        self.assertTrue(auditlog.contains(Survey))
        self.assertFalse(auditlog.contains(SurveyResponse))
        self.assertFalse(auditlog.contains(SurveyAnswer))

    def test_an_opened_survey_does_not_become_a_draft_again(self):
        """Nor does it lose its anonymity by a form that was sent before the opening."""
        survey = self.make_survey(status=Survey.STATUS_DRAFT)
        from surveys.cbv import surveys as pages

        checked = pages.SurveyForm.is_valid

        def opened_meanwhile(form):
            answer = checked(form)
            Survey.objects.filter(pk=survey.pk).update(status=Survey.STATUS_OPEN)
            return answer

        with mock.patch.object(pages.SurveyForm, "is_valid", opened_meanwhile):
            self.client_as("superuser").post(
                reverse("survey-edit", args=[survey.pk]),
                {"title": "Pulse 2", "audience": "all", "status": "draft"},
                **self.HTMX,
            )
        survey.refresh_from_db()
        self.assertEqual(survey.title, "Pulse 2")
        self.assertEqual(survey.status, Survey.STATUS_OPEN)
        self.assertTrue(survey.is_anonymous)

    def test_a_draft_is_shown_to_the_holder_of_the_link_only(self):
        survey = self.make_survey()
        for person in (self.colleague, self.report, self.manager):
            self.answer(survey, person, "sent")
        invitation = SurveyInvitation.objects.create(
            survey=survey, employee=self.employee, token=SurveyInvitation.new_token()
        )
        self.client_as(None).post(
            reverse("survey-answer", args=[invitation.token]) + "?autosave=1",
            {f"q{self.note.pk}": "not sent yet"},
        )
        client = self.client_as("superuser")
        for page in (
            self.results(survey),
            self.export(survey),
            client.get(reverse("survey-invitations", args=[survey.pk]), **self.HTMX),
            client.get(reverse("surveys-dashboard-data")),
        ):
            self.assertNotContains(page, "not sent yet")
            self.assertNotContains(page, invitation.token)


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

    def test_earlier_answers_are_released_from_the_minimum_on(self):
        import importlib

        from django.apps import apps

        step = importlib.import_module(
            "surveys.migrations.0003_anonymous_answers_keep_no_trace"
        )
        for count, released in ((2, 0), (3, 3), (4, 4)):
            survey = self.make_survey()
            for _ in range(count):
                SurveyResponse.objects.create(survey=survey, is_draft=False)
            SurveyResponse.objects.create(survey=survey)
            for _ in range(2):
                step.release_answers(apps, None)
            rows = SurveyResponse.objects.filter(survey=survey)
            self.assertEqual(rows.filter(is_released=True).count(), released, count)
            self.assertFalse(rows.get(is_draft=True).is_released)
