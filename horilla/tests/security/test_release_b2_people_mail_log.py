"""
The mail log: a personal link is not kept in it, and a row belongs to the person
it was sent to, not to whoever carries the address later.

``manager_of_one`` manages ``report``.
"""

from importlib import import_module
from io import StringIO
from unittest import mock

from django.apps import apps
from django.core.mail import EmailMessage
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse

from base.backends import ConfiguredEmailBackend
from base.email_redaction import REDACTED, redact_credential_body
from base.models import DynamicEmailConfiguration, EmailLog
from employee.models import Employee, EmployeeWorkInformation
from horilla.tests.security.test_release_b2_people_records import PeopleCase
from surveys.models import Survey, SurveyInvitation, SurveyQuestion

SMTP = "django.core.mail.backends.smtp.EmailBackend.send_messages"


class MailLogCase(PeopleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        DynamicEmailConfiguration.objects.create(
            host="mail.invalid",
            port=25,
            from_email="hr@test.horilla",
            username="u",
            password="p",
            display_name="HR",
            is_primary=True,
        )

    def deliver(self, action):
        """Run ``action`` with the SMTP step replaced; the messages handed to it."""
        sent = []

        def send(_backend, email_messages):
            sent.extend(email_messages)
            return len(email_messages)

        with mock.patch(SMTP, send):
            action()
        return sent

    def write(self, to, body="BOARDPACK", **values):
        return EmailLog.objects.create(
            subject="Board pack",
            from_email="ceo@test.horilla",
            to=to,
            body=body,
            status="sent",
            **values,
        )

    def reads(self, persona, employee, log):
        """(subject in the list of the employee, body on the detail page)"""
        client = self.client_as(persona)
        rows = self.body(
            client, reverse("individual-email-log-list", args=[employee.pk])
        )
        page = self.body(client, reverse("individual-mail-log-detail", args=[log.pk]))
        return "Board pack" in rows, "BOARDPACK" in page


@override_settings(EMAIL_BACKEND="base.backends.ConfiguredEmailBackend")
class PersonalLinkTests(MailLogCase):
    def test_an_invitation_and_a_reminder_leave_no_link_in_the_log(self):
        survey = Survey.objects.create(title="Pulse", company_id=self.company_a)
        SurveyQuestion.objects.create(
            survey=survey, sequence=1, type=SurveyQuestion.TYPE_TEXT, question="Mood?"
        )
        self.give("hr_manager", "surveys.view_survey", "surveys.change_survey")
        for route in ("survey-open", "survey-remind"):
            with self.subTest(route=route):
                EmailLog.objects.all().delete()
                sent = self.deliver(
                    lambda route=route: self.client_as("hr_manager").post(
                        reverse(route, args=[survey.pk])
                    )
                )
                token = SurveyInvitation._base_manager.get(
                    survey=survey, employee=self.report
                ).token
                log = EmailLog.objects.get(to=self.report.get_mail())
                self.assertEqual(log.body, REDACTED)
                self.assertEqual(log.employee, self.report)
                mail = next(m for m in sent if m.to == [self.report.get_mail()])
                self.assertIn(token, mail.body)

    def test_a_marked_message_is_not_stored(self):
        from base.email_redaction import mark_personal_link

        message = EmailMessage(
            "Hello", "see http://x.test/open/SECRETPART", to=["a@b.c"]
        )
        plain = EmailMessage("Hello", "nothing personal here", to=["a@b.c"])
        self.deliver(
            lambda: ConfiguredEmailBackend().send_messages(
                [mark_personal_link(message), plain]
            )
        )
        self.assertEqual(
            list(EmailLog.objects.order_by("pk").values_list("body", flat=True)),
            [REDACTED, "nothing personal here"],
        )

    def test_a_survey_link_in_any_other_mail_is_taken_out(self):
        text = redact_credential_body(
            "Hello", "Answer here: https://hr.test/surveys/s/abc-DEF_123/ Thank you"
        )
        self.assertNotIn("abc-DEF_123", text)
        self.assertIn("Thank you", text)

    def test_older_rows_are_cleaned(self):
        old = [
            self.write("a@b.c", body=f"Answer: https://hr.test/surveys/s/tok-{n}_X/ .")
            for n in range(3)
        ]
        other = self.write("a@b.c", body="Leave approved")
        migration = import_module("base.migrations.0030_emaillog_survey_links")
        with mock.patch.object(migration, "BATCH", 2):
            for _again in range(2):
                migration.take_out_links(apps, mock.Mock(connection=connection))
        for row in old:
            row.refresh_from_db()
            self.assertEqual(
                row.body, f"Answer: https://hr.test/surveys/s/{REDACTED}/ ."
            )
        other.refresh_from_db()
        self.assertEqual(other.body, "Leave approved")


class RecipientTests(MailLogCase):
    def test_a_row_names_its_recipient(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            email="colleague.work@test.horilla"
        )
        self.assertEqual(self.write(self.report.email).employee, self.report)
        self.assertEqual(self.write(self.report.email.upper()).employee, self.report)
        self.assertEqual(
            self.write("colleague.work@test.horilla").employee, self.colleague
        )
        self.assertIsNone(self.write("nobody@test.horilla").employee)
        Employee.objects.filter(pk=self.report.pk).update(
            email="colleague.work@test.horilla"
        )
        self.assertIsNone(self.write("colleague.work@test.horilla").employee)

    def test_owner_manager_and_hr_read_the_log(self):
        log = self.write(self.report.email)
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertEqual(self.reads(persona, self.report, log), (True, True))
        self.assertEqual(self.reads("employee", self.report, log), (False, False))

    def test_the_log_stays_with_the_person_when_the_address_moves(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            email="shared@test.horilla"
        )
        log = self.write("shared@test.horilla")
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            email="other@test.horilla"
        )
        Employee.objects.filter(pk=self.report.pk).update(email="shared@test.horilla")
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                in_list, _body = self.reads(persona, self.report, log)
                self.assertFalse(in_list)
        self.assertEqual(self.reads("manager_of_one", self.report, log), (False, False))
        self.assertEqual(self.reads("report", self.report, log), (False, False))
        self.assertEqual(self.reads("colleague", self.colleague, log), (True, True))

    def test_a_row_without_a_recipient_is_for_the_view_permission(self):
        log = self.write(self.report.email)
        EmailLog.objects.filter(pk=log.pk).update(employee=None)
        self.assertEqual(self.reads("hr_manager", self.report, log), (True, True))
        for persona in ("report", "manager_of_one"):
            with self.subTest(persona=persona):
                self.assertEqual(self.reads(persona, self.report, log), (False, False))
        # The address belongs to two people now: it names nobody.
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            email=self.report.email
        )
        self.assertEqual(self.reads("hr_manager", self.report, log), (False, False))

    def test_an_older_row_split_by_address_names_nobody(self):
        def split(addressee):
            EmailLog.objects.all().delete()
            log = self.write(str(["first@test.horilla", self.report.email]))
            EmailLog.objects.filter(pk=log.pk).update(employee=addressee)
            call_command("backfill_email_log_recipients", "--apply", stdout=StringIO())
            return EmailLog.objects.get(pk=log.pk), EmailLog.objects.exclude(
                pk=log.pk
            ).get(to=self.report.email)

        first, second = split(None)
        self.assertEqual(first.to, "first@test.horilla")
        self.assertIsNone(first.employee)
        self.assertIsNone(second.employee)
        self.assertEqual(second.created_at, first.created_at)
        for persona in ("report", "manager_of_one"):
            with self.subTest(persona=persona):
                self.assertEqual(
                    self.reads(persona, self.report, second), (False, False)
                )
        self.assertEqual(self.reads("hr_manager", self.report, second), (True, True))

        first, second = split(self.colleague)
        self.assertEqual(first.employee, self.colleague)
        self.assertIsNone(second.employee)

    def test_mail_to_somebody_who_is_no_employee(self):
        log = self.write("candidate@test.horilla")
        page = reverse("individual-mail-log-detail", args=[log.pk])
        self.assertNotIn("BOARDPACK", self.body(self.client_as("hr_manager"), page))

    def test_the_older_tab_lists_by_person_too(self):
        url = reverse("employee-get-mail-log", args=[self.report.pk])
        own = self.write(self.report.email)
        self.assertIn("Board pack", self.body(self.client_as("manager_of_one"), url))
        EmailLog.objects.filter(pk=own.pk).update(employee=self.colleague)
        self.assertNotIn("Board pack", self.body(self.client_as("manager_of_one"), url))
        self.assertNotIn("Board pack", self.body(self.client_as("hr_manager"), url))

    def test_the_log_of_an_archived_employee_stays_readable(self):
        log = self.write(self.report.email)
        Employee.objects.filter(pk=self.report.pk).update(is_active=False)
        self.assertEqual(self.reads("hr_manager", self.report, log), (True, True))
