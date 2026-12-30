"""Old log entries, the sign-in settings, mails about claims and the Drive backup."""

from importlib import import_module
from types import SimpleNamespace
from unittest import mock

from auditlog.models import LogEntry
from django.apps import apps
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from base.models import HorillaMailTemplate
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser
from horilla_automations.models import MailAutomation
from horilla_backup import scheduler as drive
from horilla_backup.models import GoogleDriveBackup
from horilla_sso.models import GoogleSSOSettings, MicrosoftSSOSettings

SECRET = "Zq7!Xv9#Kw3"


class OldLogEntryTests(SecurityProofCase):
    """The migration that masks the secrets of entries written before the upgrade."""

    def entry(self, app_label, model, **values):
        content_type, _new = ContentType.objects.get_or_create(
            app_label=app_label, model=model
        )
        return LogEntry.objects.create(
            content_type=content_type,
            object_pk="1",
            object_repr="record",
            action=LogEntry.Action.UPDATE,
            **values,
        )

    def mask(self):
        migration = import_module("horilla_audit.migrations.0005_mask_old_secrets")
        migration.mask(apps, SimpleNamespace(connection=connection))

    def test_a_secret_is_masked_and_the_rest_stays(self):
        old = self.entry(
            "base",
            "dynamicemailconfiguration",
            changes={
                "password": [SECRET, "Bn2&Gh8*Tm4"],
                "host": ["mail.example.test", "smtp.example.test"],
            },
            changes_text='{"password": ["None", "%s"], "port": ["25", "587"]}' % SECRET,
            serialized_data={
                "model": "base.dynamicemailconfiguration",
                "pk": 1,
                "fields": {"password": SECRET, "host": "smtp.example.test"},
            },
        )
        for _run in range(2):
            self.mask()
            old.refresh_from_db()
            self.assertEqual(
                old.changes,
                {
                    "password": ["********", "********"],
                    "host": ["mail.example.test", "smtp.example.test"],
                },
            )
            self.assertEqual(
                old.changes_text,
                '{"password": ["None", "********"], "port": ["25", "587"]}',
            )
            self.assertEqual(
                old.serialized_data["fields"],
                {"password": "********", "host": "smtp.example.test"},
            )

    def test_a_field_or_a_model_that_is_gone(self):
        removed_field = self.entry(
            "base",
            "dynamicemailconfiguration",
            changes={"former_api_key": [SECRET, "None"], "note": ["a", "b"]},
        )
        removed_model = self.entry(
            "former_app",
            "connector",
            changes={"access_token": [None, SECRET], "name": ["a", "b"]},
            serialized_data={"fields": {"access_token": {"value": SECRET}}},
        )
        self.mask()
        removed_field.refresh_from_db()
        removed_model.refresh_from_db()
        self.assertEqual(
            removed_field.changes,
            {"former_api_key": ["********", "None"], "note": ["a", "b"]},
        )
        self.assertEqual(
            removed_model.changes,
            {"access_token": [None, "********"], "name": ["a", "b"]},
        )
        self.assertNotIn(SECRET, str(removed_model.serialized_data))

    def test_an_entry_without_a_secret_is_not_written(self):
        """Also a field that only sounds like one, and entries with odd contents."""
        self.entry(
            "facedetection",
            "employeefacepolicy",
            changes={"bypass_face_detection": ["False", "True"]},
        )
        for values in (
            {"changes": None},
            {"changes": ["password"]},
            {
                "changes": {"password": ["None", ""]},
                "changes_text": "not json",
                "serialized_data": {"fields": None},
            },
        ):
            self.entry("base", "dynamicemailconfiguration", **values)
        before = list(LogEntry.objects.order_by("pk").values())
        with CaptureQueriesContext(connection) as queries:
            self.mask()
        self.assertEqual(list(LogEntry.objects.order_by("pk").values()), before)
        self.assertFalse([q for q in queries if q["sql"].startswith("UPDATE")])

    def test_more_entries_than_one_round_reads(self):
        module = import_module("horilla_audit.old_secrets")
        before = LogEntry.objects.count()
        for _number in range(5):
            self.entry(
                "recruitment",
                "linkedinaccount",
                changes={"api_token": ["None", SECRET]},
            )
        with mock.patch.object(module, "ROUND", 2):
            self.mask()
        self.assertNotIn(SECRET, str(list(LogEntry.objects.values("changes"))))
        self.assertEqual(LogEntry.objects.count(), before + 5)


class SignInSettingsTests(SecurityProofCase):
    def test_the_saved_secret_is_not_sent_to_the_browser(self):
        for model, name in (
            (MicrosoftSSOSettings, "microsoft-sso-settings"),
            (GoogleSSOSettings, "google-sso-settings"),
        ):
            with self.subTest(name=name):
                config = model(client_id="client")
                config.client_secret = SECRET
                config.save()
                client = self.client_as("superuser")
                page = client.get(reverse(name))
                self.assertContains(page, "Leave blank to keep the saved value.")
                self.assertContains(page, 'placeholder="********"')
                self.assertNotContains(page, SECRET)
                # Neither what was typed, when the form comes back with an error.
                page = client.post(
                    reverse(name), {"client_id": "?", "client_secret": "Typed-Value-1"}
                )
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "Typed-Value-1")
                self.assertNotContains(page, SECRET)
                config.refresh_from_db()
                self.assertEqual(config.client_secret, SECRET)

    def test_a_secret_that_cannot_be_read_is_asked_for(self):
        GoogleSSOSettings.objects.create(client_secret_encrypted="not-a-valid-token")
        page = self.client_as("superuser").get(reverse("google-sso-settings"))
        self.assertContains(page, "The saved value can no longer be read")


class ClaimMailTests(SecurityProofCase):
    """A mail about a claim shows its amount, so its author needs the right to see it."""

    def save_as(self, user):
        template, _new = HorillaMailTemplate.objects.get_or_create(
            title="Claim", defaults={"body": "{{ model_instance.amount }}"}
        )
        automation = MailAutomation(
            title="Claims",
            model="payroll.models.models.Reimbursement",
            mail_to="['employee_id__get_email']",
            mail_details="employee_id__pk",
            trigger="on_create",
            mail_template=template,
            condition_querystring="",
        )
        _thread_locals.request = mock.Mock(user=HorillaUser.objects.get(pk=user.pk))
        self.addCleanup(setattr, _thread_locals, "request", None)
        automation.clean()

    def test_the_author_may_view_claims(self):
        self.colleague_user.user_permissions.add(
            Permission.objects.get(codename="add_mailautomation")
        )
        with self.assertRaises(ValidationError) as refused:
            self.save_as(self.colleague_user)
        self.assertEqual(list(refused.exception.message_dict), ["model"])
        self.colleague_user.user_permissions.add(
            Permission.objects.get(codename="view_reimbursement")
        )
        self.save_as(self.colleague_user)
        self.save_as(self.super_user)


class DriveBackupTests(SecurityProofCase):
    """It cannot run, so nobody is offered it; a set-up that exists can be removed."""

    def setUp(self):
        super().setUp()
        self.postgresql = mock.patch("horilla_backup.views.connection")
        self.postgresql.start().vendor = "postgresql"
        self.addCleanup(self.postgresql.stop)

    def menu(self):
        return (
            reverse("gdrive")
            in self.client_as("superuser")
            .get(reverse("system-preferences-view"))
            .content.decode()
        )

    def test_it_is_not_offered(self):
        self.assertFalse(self.menu())
        client = self.client_as("superuser")
        page = client.get(reverse("gdrive"))
        self.assertContains(page, "is not available in this version")
        self.assertNotContains(page, 'name="gdrive_folder_id"')
        client.post(
            reverse("gdrive"),
            {
                "gdrive_folder_id": "f",
                "backup_db": "on",
                "interval": "on",
                "seconds": 9,
            },
        )
        self.assertFalse(GoogleDriveBackup.objects.exists())

    def test_a_set_up_that_exists_never_starts_and_can_be_removed(self):
        GoogleDriveBackup.objects.create(
            gdrive_folder_id="f", backup_db=True, interval=True, seconds=60
        )
        self.assertTrue(self.menu())
        client = self.client_as("superuser")
        page = client.get(reverse("gdrive"))
        self.assertContains(page, "No copy is made")
        self.assertContains(page, reverse("gdrive_delete"))
        self.assertNotContains(page, reverse("gdrive_start_stop"))
        with mock.patch.object(drive, "scheduler") as jobs:
            answer = client.post(reverse("gdrive_start_stop"))
        jobs.add_job.assert_not_called()
        self.assertFalse(GoogleDriveBackup.objects.get().active)
        said = " ".join(str(message) for message in get_messages(answer.wsgi_request))
        self.assertIn("is not available in this version", said)
        client.post(reverse("gdrive_delete"))
        self.assertFalse(GoogleDriveBackup.objects.exists())
