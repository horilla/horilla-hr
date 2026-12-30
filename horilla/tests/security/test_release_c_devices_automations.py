"""A mail automation offers, compares and sends no field that holds a secret."""

import datetime
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.http import QueryDict
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from base.models import HorillaMailTemplate
from employee.models import EmployeeBankDetails, EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase
from horilla_automations import signals
from horilla_automations.methods.methods import generate_choices, split_query_string
from horilla_automations.models import MODEL_CHOICES, MailAutomation
from horilla_meet.models import GoogleCredential

SECRET_NAMES = ("password", "token", "secret", "api_key", "hash", "session")


class AutomationCase(SecurityProofCase):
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


class AutomationFieldTests(AutomationCase):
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
        self.assertIn("automation_multiple_employee_id__email", names)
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

        address = self.colleague.email
        self.assertEqual(len(run(condition("employee_id__email", address))), 1)
        for field, value in (
            ("client_id", "client"),
            ("refresh_token", "MARK-refresh"),
            ("to_google_credentials__refresh_token", "MARK-refresh"),
            ("__str__", "x"),
        ):
            with self.subTest(field=field), self.assertLogs(
                "horilla_automations.signals", "ERROR"
            ):
                self.assertEqual(run(condition(field, value)), [])


BANK = "employee.models.EmployeeBankDetails"
WORK = "employee.models.EmployeeWorkInformation"


def comparison(field, value):
    """The condition as the page posts it."""
    query = QueryDict(mutable=True)
    query.setlist(
        "automation_multiple_condition", [f"automation_multiple_{field}", value]
    )
    name, value = query.urlencode().split("&")
    return f"{name}&condition=%3D%3D&{value}"


class AutomationAuthorTests(AutomationCase):
    """The author learns whether a compared value matched, so the rights count."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.colleague_user.user_permissions.set(cls.permissions("mailautomation"))
        cls.bank = EmployeeBankDetails.objects.create(
            employee_id=cls.report, bank_name="Bank", account_number="4711"
        )
        MailAutomation.objects.all().delete()
        cls.template = HorillaMailTemplate.objects.bulk_create(
            [HorillaMailTemplate(title="Page", body="MARK-page")]
        )[0]
        cls.work = EmployeeWorkInformation.objects.get(employee_id=cls.report)
        cls.work.basic_salary = 900
        cls.work.save()

    @staticmethod
    def permissions(*parts):
        return [
            permission
            for part in parts
            for permission in Permission.objects.filter(codename__endswith=part)
        ]

    def data(self, model, condition, **changes):
        return {
            "title": "New one",
            "model": model,
            "mail_to": ["employee_id__get_email"],
            "mail_details": "employee_id__pk",
            "trigger": "on_create",
            "mail_template": self.template.pk,
            "delivery_channel": "email",
            "condition": "x",
            "condition_html": "<table></table>",
            "condition_querystring": condition,
            "is_active": "on",
            **changes,
        }

    def post(self, persona, data):
        """Save an automation on the page; returns the page."""
        return self.client_as(persona).post(
            reverse("create-automation"), data, **self.HTMX
        )

    def test_a_pay_or_bank_condition_is_not_saved_without_the_permission(self):
        for model, field in (
            (BANK, "account_number"),
            (BANK, "branch"),
            (WORK, "basic_salary"),
            (WORK, "salary_hour"),
            ("horilla_meet.models.GoogleCredential", "client_id"),
        ):
            with self.subTest(field=field):
                page = self.post(
                    "colleague", self.data(model, comparison(field, "4711"))
                )
                self.assertEqual(MailAutomation.objects.count(), 0)
                self.assertContains(page, "not available to you in automations")

    def test_an_ordinary_condition_and_a_pay_condition_with_the_permission(self):
        self.post(
            "colleague",
            self.data("leave.models.LeaveRequest", comparison("status", "approved")),
        )
        self.assertEqual(MailAutomation.objects.count(), 1)
        self.post("colleague", self.data(WORK, comparison("department_id", "1")))
        self.assertEqual(MailAutomation.objects.count(), 1)
        self.colleague_user.user_permissions.add(
            *self.permissions("view_employeeworkinformation")
        )
        self.post("colleague", self.data(WORK, comparison("basic_salary", "900")))
        self.assertEqual(MailAutomation.objects.count(), 1)

    def test_an_edit_is_checked_too(self):
        self.post("colleague", self.data(WORK, comparison("department_id", "1")))
        saved = MailAutomation.objects.get()
        data = self.data(WORK, comparison("basic_salary", "900"))
        saved.save()
        self.client_as("colleague").post(
            reverse("update-automation", args=[saved.pk]), data, **self.HTMX
        )
        saved.refresh_from_db()
        self.assertNotIn("basic_salary", saved.condition_querystring)

    def test_every_other_way_to_save_is_checked(self):
        from horilla.horilla_middlewares import _thread_locals

        request = RequestFactory().post("/")
        request.user = self.colleague_user
        row = {
            "title": "Direct",
            "model": WORK,
            "mail_to": "['employee_id__get_email']",
            "mail_details": "employee_id__pk",
            "trigger": "on_create",
            "condition_querystring": comparison("department_id", "1"),
        }
        _thread_locals.request = request
        try:
            for changes in (
                {"condition_querystring": comparison("basic_salary", "900")},
                {"mail_details": "basic_salary"},
                {"mail_to": "['employee_id__employee_user_id__password']"},
                {"mail_to": "['basic_salary']"},
            ):
                with self.subTest(changes=changes):
                    with self.assertRaises(ValidationError):
                        MailAutomation(**{**row, **changes}).save()
            MailAutomation(**row).save()
        finally:
            _thread_locals.request = None
        self.assertEqual(MailAutomation.objects.filter(title="Direct").count(), 1)

    def test_the_page_offers_what_may_be_saved(self):
        def names(persona, model):
            response = self.client_as(persona).get(
                reverse("get-to-mail-field"), {"model": model}, **self.HTMX
            )
            return {
                field["name"].removeprefix("automation_multiple_")
                for field in response.json()["serialized_form"]
            }

        offered = names("colleague", WORK)
        self.assertIn("department_id", offered)
        self.assertNotIn("basic_salary", offered)
        self.assertIn("basic_salary", names("superuser", WORK))
        self.assertNotIn("account_number", names("superuser", BANK))

    def run_saved(self, model, field, value, record, author=None):
        condition = comparison(field, value)
        automation = self.automation(model, "employee_id__pk", condition)
        MailAutomation.objects.filter(pk=automation.pk).update(modified_by=author)
        automation.refresh_from_db()
        from horilla_automations.methods.methods import split_condition

        return self.sent(
            lambda: signals.send_automated_mail(
                self.request, True, automation, split_condition(condition), record, None
            )
        )

    def test_a_saved_pay_condition_keeps_running_and_is_reported_once(self):
        signals.REPORTED_FIELDS.clear()
        logger = "horilla_automations.signals"
        for model, field, value, record in (
            (BANK, "account_number", "4711", self.bank),
            (WORK, "basic_salary", 900, self.work),
        ):
            for author in (None, self.colleague_user):
                with self.subTest(field=field, author=author):
                    signals.REPORTED_FIELDS.clear()
                    with self.assertLogs(logger, "WARNING") as log:
                        self.run_saved(model, field, value, record, author)
                    self.assertEqual(len(log.output), 1)
                    self.assertIn(field, log.output[0])
                    self.assertNotIn("4711", log.output[0])
        signals.REPORTED_FIELDS.clear()
        with self.assertNoLogs(logger, "WARNING"):
            mails = self.run_saved(
                BANK, "account_number", "4711", self.bank, self.super_user
            )
        self.assertEqual(len(mails), 1)

    def test_a_saved_recipient_that_is_no_address_is_skipped(self):
        automation = self.automation(WORK, "employee_id__pk")
        automation.mail_to = "['employee_id__get_email', 'basic_salary']"
        with self.assertLogs("horilla_automations.signals", "ERROR"):
            mails = self.sent(
                lambda: signals.send_mail(self.request, automation, self.work)
            )
        self.assertEqual(mails[0]["to"], [self.report.get_email()])
