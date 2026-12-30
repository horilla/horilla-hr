"""The change log never holds a secret, whatever kind of field keeps it."""

from types import SimpleNamespace

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.db import models

from base.models import DynamicEmailConfiguration
from facedetection.models import EmployeeFacePolicy
from horilla.encrypted_fields import secret_field_names
from horilla.tests.security.base import SecurityProofCase
from horilla_audit import registry
from recruitment.models import LinkedInAccount


class PlainSecretTests(SecurityProofCase):
    def assert_masked(self, model, secret, ordinary, **values):
        registry._register(model, [])
        try:
            row = model(**{secret: "Zq7!Xv9#Kw3", ordinary: "ordinary-1"}, **values)
            row.save()
            setattr(row, secret, "Bn2&Gh8*Tm4")
            setattr(row, ordinary, "ordinary-2")
            row.save()
            entries = LogEntry.objects.get_for_model(model).filter(
                object_pk=str(row.pk)
            )
            self.assertEqual(entries.count(), 2)
            for entry in entries:
                with self.subTest(model=model._meta.label, action=entry.action):
                    text = (
                        f"{entry.changes} {entry.changes_text} {entry.serialized_data}"
                    )
                    self.assertNotIn("Zq7", text)
                    self.assertNotIn("Kw3", text)
                    self.assertNotIn("Bn2", text)
                    self.assertNotIn("Tm4", text)
                    self.assertIn(secret, entry.changes)
                    self.assertIn("ordinary-", str(entry.changes[ordinary]))
        finally:
            auditlog.unregister(model)

    def test_the_password_of_the_mail_server(self):
        self.assert_masked(
            DynamicEmailConfiguration,
            "password",
            "display_name",
            host="mail.example.test",
            port=25,
            from_email="hr@example.test",
            username="hr",
        )

    def test_the_token_of_a_linkedin_account(self):
        self.assert_masked(
            LinkedInAccount, "api_token", "username", email="li@example.test"
        )

    def test_a_token_that_is_not_text_stays_out_of_the_copy_of_the_record(self):
        token = models.JSONField()
        token.name = "token"
        name = models.CharField()
        name.name = "name"
        record = SimpleNamespace(
            _meta=SimpleNamespace(concrete_fields=[token, name], many_to_many=[])
        )
        self.assertEqual(secret_field_names(record), ["token"])
        self.assertEqual(registry._copied_fields(record, ["token"]), ["name"])

    def test_who_may_skip_the_face_check_stays_readable(self):
        self.assertEqual(secret_field_names(EmployeeFacePolicy), [])
