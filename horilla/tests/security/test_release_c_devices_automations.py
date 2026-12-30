"""A mail automation offers, compares and sends no field that holds a secret."""

import datetime
from unittest import mock

from django.http import QueryDict
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from base.models import HorillaMailTemplate
from horilla.tests.security.base import SecurityProofCase
from horilla_automations import signals
from horilla_automations.methods.methods import generate_choices, split_query_string
from horilla_automations.models import MODEL_CHOICES, MailAutomation
from horilla_meet.models import GoogleCredential

SECRET_NAMES = ("password", "token", "secret", "api_key", "hash", "session")


class AutomationFieldTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.credential = GoogleCredential.objects.create(
            employee_id=cls.colleague,
            token="MARK-access",
            refresh_token="MARK-refresh",
            token_uri="https://token.example",
            client_id="client",
            client_secret="MARK-client",
            scopes="calendar",
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
        cls.request = RequestFactory().post("/")
        cls.request.user = cls.hr_user

    def automation(self, model, details, condition=""):
        """A row as it lies in the database, whatever the form would say today."""
        HorillaMailTemplate.objects.all().delete()
        MailAutomation.objects.all().delete()
        template = HorillaMailTemplate.objects.bulk_create(
            [HorillaMailTemplate(title="Body", body="MARK-template")]
        )[0]
        return MailAutomation.objects.bulk_create(
            [
                MailAutomation(
                    title="Saved earlier",
                    model=model,
                    mail_to="['employee_id__get_email']",
                    mail_details=details,
                    trigger="on_create",
                    mail_template=template,
                    condition_querystring=condition,
                )
            ]
        )[0]

    def sent(self, call):
        mails = []
        with mock.patch.object(
            signals,
            "EmailMessage",
            side_effect=lambda **kw: mails.append(kw) or mock.MagicMock(),
        ), mock.patch.object(signals, "threading"):
            call()
        return mails

    def test_no_secret_is_offered_for_any_model(self):
        offered = 0
        for path, _name in sorted(set(MODEL_CHOICES)):
            _to, details, _model = generate_choices(path)
            offered += len(details)
            for value, _label in details:
                self.assertFalse(
                    [name for name in SECRET_NAMES if name in value], (path, value)
                )
        self.assertGreater(offered, 500)

    def test_the_mail_text_of_ordinary_records_is_still_offered(self):
        for model, field in (
            ("leave.models.LeaveRequest", "description"),
            ("recruitment.models.Candidate", "recruitment_id__description"),
            ("employee.models.Employee", "address"),
            ("horilla_meet.models.GoogleCredential", "employee_id__pk"),
        ):
            with self.subTest(model=model):
                self.assertIn(field, dict(generate_choices(model)[1]))

    def test_the_condition_fields_name_no_secret(self):
        response = self.client_as("superuser").get(
            reverse("get-to-mail-field"),
            {"model": "horilla_meet.models.GoogleCredential"},
            **self.HTMX,
        )
        data = response.json()
        names = [field["name"] for field in data["serialized_form"]]
        self.assertIn("automation_multiple_employee_id", names)
        for name in names:
            self.assertFalse([part for part in SECRET_NAMES if part in name], name)

    def test_a_saved_automation_with_a_secret_sends_nothing(self):
        for details in ("token", "refresh_token", "client_secret", "scopes"):
            with self.subTest(details=details):
                automation = self.automation(
                    "horilla_meet.models.GoogleCredential", details
                )
                with self.assertLogs("horilla_automations.signals", "ERROR") as log:
                    mails = self.sent(
                        lambda: signals.send_mail(
                            self.request, automation, self.credential
                        )
                    )
                self.assertEqual(mails, [])
                self.assertIn("Saved earlier", log.output[0])
                self.assertNotIn("MARK-", log.output[0])

    def test_the_mail_template_of_the_same_model_is_still_sent(self):
        automation = self.automation(
            "horilla_meet.models.GoogleCredential", "employee_id__pk"
        )
        mails = self.sent(
            lambda: signals.send_mail(self.request, automation, self.credential)
        )
        self.assertEqual([mail["body"] for mail in mails], ["MARK-template"])

    def test_a_condition_compares_fields_and_no_secret(self):
        def run(condition):
            automation = self.automation(
                "horilla_meet.models.GoogleCredential", "employee_id__pk", condition
            )
            return self.sent(
                lambda: signals.send_automated_mail(
                    self.request,
                    True,
                    automation,
                    split_query_string(condition),
                    self.credential,
                    None,
                )
            )

        def condition(field, value):
            query = QueryDict(mutable=True)
            query.setlist("condition", [field, "==", value])
            return query.urlencode()

        self.assertEqual(len(run(condition("client_id", "client"))), 1)
        for field, value in (
            ("refresh_token", "MARK-refresh"),
            ("to_google_credentials__refresh_token", "MARK-refresh"),
            ("__str__", "x"),
        ):
            with self.subTest(field=field), self.assertLogs(
                "horilla_automations.signals", "ERROR"
            ):
                self.assertEqual(run(condition(field, value)), [])
