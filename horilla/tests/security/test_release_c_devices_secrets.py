"""The secrets of devices and connected services are encrypted in the database."""

import copy
import datetime
from types import SimpleNamespace

from django.apps import apps
from django.core import serializers
from django.core.exceptions import FieldError
from django.db import connection
from django.test import RequestFactory, override_settings
from django.utils import timezone

from biometric.forms import BiometricDeviceForm
from biometric.models import BiometricDevices
from horilla.tests.security.base import SecurityProofCase
from horilla_backup.models import GoogleDriveBackup
from horilla_ldap.forms import LDAPSettingsForm
from horilla_ldap.models import LDAPSettings
from horilla_meet.models import GoogleCloudCredential, GoogleCredential
from whatsapp.models import WhatsappCredientials

SECRET = "MARK-secret"


def stored(record, field):
    """What the database holds, past the model."""
    table = connection.ops.quote_name(record._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {connection.ops.quote_name(field)} FROM {table} WHERE id = %s",
            [record._meta.pk.get_db_prep_value(record.pk, connection)],
        )
        return cursor.fetchone()[0]


def store(record, field, text):
    table = connection.ops.quote_name(record._meta.db_table)
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {table} SET {connection.ops.quote_name(field)} = %s WHERE id = %s",
            [text, record._meta.pk.get_db_prep_value(record.pk, connection)],
        )


class StoredSecretTests(SecurityProofCase):
    def records(self):
        return {
            LDAPSettings.objects.create(bind_password=SECRET): ["bind_password"],
            BiometricDevices.objects.create(
                name="Door",
                machine_type="cosec",
                machine_ip="10.0.0.5",
                port=80,
                zk_password=SECRET,
                bio_username="admin",
                bio_password=SECRET,
                api_key=SECRET,
                api_secret=SECRET,
                api_token=SECRET,
            ): ["zk_password", "bio_password", "api_key", "api_secret", "api_token"],
            GoogleCloudCredential.objects.create(
                client_id="id", client_secret=SECRET, redirect_uris="https://a.example"
            ): ["client_secret"],
            GoogleCredential.objects.create(
                employee_id=self.colleague,
                token=SECRET,
                refresh_token=SECRET,
                token_uri="https://token.example",
                client_id="id",
                client_secret=SECRET,
                scopes="calendar",
                expires_at=timezone.now() + datetime.timedelta(hours=1),
            ): ["token", "refresh_token", "client_secret"],
            GoogleDriveBackup.objects.create(
                gdrive_folder_id="folder", access_token=SECRET, refresh_token=SECRET
            ): ["access_token", "refresh_token"],
            WhatsappCredientials.objects.create(
                meta_token=SECRET,
                meta_business_id="1",
                meta_phone_number_id="2",
                meta_phone_number="3",
                meta_webhook_token=SECRET,
                meta_app_secret=SECRET,
            ): ["meta_token", "meta_webhook_token", "meta_app_secret"],
        }

    def test_the_database_holds_no_plain_secret(self):
        for record, fields in self.records().items():
            for field in fields:
                with self.subTest(model=record._meta.label, field=field):
                    self.assertNotIn(SECRET, stored(record, field))
                    again = type(record)._base_manager.get(pk=record.pk)
                    self.assertEqual(getattr(again, field), SECRET)

    def test_a_row_from_before_the_upgrade_still_works_and_is_encrypted_once(self):
        from horilla.encrypted_fields import (
            decrypt_stored_values,
            encrypt_stored_values,
        )

        editor = SimpleNamespace(connection=connection)
        for record, fields in self.records().items():
            label = (record._meta.app_label, record._meta.object_name)
            for field in fields:
                store(record, field, SECRET)
            again = type(record)._base_manager.get(pk=record.pk)
            encrypt_stored_values(apps, editor, *label, *fields)
            first = [stored(record, field) for field in fields]
            encrypt_stored_values(apps, editor, *label, *fields)
            for field, value in zip(fields, first):
                with self.subTest(model=label, field=field):
                    self.assertEqual(getattr(again, field), SECRET)
                    self.assertNotIn(SECRET, value)
                    self.assertEqual(stored(record, field), value)
            decrypt_stored_values(apps, editor, *label, *fields)
            self.assertEqual({stored(record, field) for field in fields}, {SECRET})
            # Undoing the migration changes the columns next, in the same transaction.
            if connection.vendor == "postgresql":
                table, column = record._meta.db_table, fields[0]
                with connection.cursor() as cursor:
                    cursor.execute(
                        f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE text'
                    )

    def test_empty_values_stay_as_they_are(self):
        device = BiometricDevices.objects.create(
            name="Door", api_key="", api_token=None
        )
        self.assertEqual(stored(device, "api_key"), "")
        self.assertIsNone(stored(device, "api_token"))
        self.assertTrue(BiometricDevices.objects.filter(api_key="").exists())
        self.assertTrue(BiometricDevices.objects.filter(api_token=None).exists())
        with self.assertRaises(FieldError):
            BiometricDevices.objects.filter(api_key__icontains="a").exists()

    def test_a_serialized_record_is_encrypted_and_loads_again(self):
        settings_row = LDAPSettings.objects.create(bind_password=SECRET)
        text = serializers.serialize("json", [settings_row])
        self.assertNotIn(SECRET, text)
        settings_row.delete()
        for item in serializers.deserialize("json", text):
            item.save()
        self.assertEqual(LDAPSettings.objects.get().bind_password, SECRET)

    def test_the_audit_log_tells_nothing_of_an_encrypted_field(self):
        from auditlog.models import LogEntry
        from auditlog.registry import auditlog

        from horilla_audit import registry

        def assert_clean(entry, *secrets):
            text = f"{entry.changes} {entry.serialized_data}"
            parts = {"enc1:"} | {
                secret[start : start + 4]
                for secret in secrets
                for start in range(len(secret) - 3)
            }
            self.assertFalse(
                any(part in text for part in parts), "a part of a secret is logged"
            )

        old, new = "Zq7!Xv9#Kw3$Jy5%", "Bn2&Gh8*Tm4(Rd6)Ls1="
        for record, fields in list(self.records().items()):
            model = type(record)
            ordinary = next(
                field.name
                for field in model._meta.concrete_fields
                if field.name in ("base_dn", "name", "client_id", "gdrive_folder_id")
                or field.name == "meta_business_id"
            )
            registry._register(model, [])
            try:
                row = copy.copy(record)
                # some of these tables hold one row only
                model._base_manager.filter(pk=record.pk).delete()
                row.pk = None
                row._state.adding = True
                for field in fields:
                    setattr(row, field, old)
                setattr(row, ordinary, "ordinary-1")
                if model is GoogleCredential:
                    row.employee_id = self.manager
                row.save()
                for field in fields:
                    setattr(row, field, new)
                setattr(row, ordinary, "ordinary-2")
                row.save()
                key = row.pk
                row.delete()
                row.pk = key
                entries = LogEntry.objects.get_for_model(model).filter(
                    object_pk=str(key)
                )
                self.assertEqual(
                    sorted(entries.values_list("action", flat=True)), [0, 1, 2]
                )
                for entry in entries:
                    with self.subTest(model=model._meta.label, action=entry.action):
                        assert_clean(entry, old, new)
                        # The change itself, and every ordinary field, is recorded.
                        self.assertTrue(set(fields) <= set(entry.changes))
                        self.assertIn("ordinary-", str(entry.changes[ordinary]))
                        self.assertIn(
                            "ordinary-", entry.serialized_data["fields"][ordinary]
                        )
            finally:
                auditlog.unregister(model)

    def test_the_audit_log_shows_that_a_secret_was_set_or_removed(self):
        from horilla.encrypted_fields import masked

        self.assertEqual((masked("None"), masked("")), ("None", ""))
        self.assertEqual({masked("a"), masked("b" * 90)}, {"********"})


class UnreadableAndMovedTests(SecurityProofCase):
    """A secret that cannot be read follows the same rule as one that can."""

    OTHER_KEY = override_settings(SECRET_KEY="another-key-of-this-installation")

    def setUp(self):
        self.device = BiometricDevices.objects.create(
            name="Door",
            machine_type="cosec",
            machine_ip="10.0.0.5",
            port=80,
            bio_username="admin",
            bio_password=SECRET,
            api_key=SECRET,
        )
        self.kept_key = stored(self.device, "api_key")

    def posted(self, **data):
        return {
            "name": "Door",
            "machine_type": "cosec",
            "machine_ip": "10.0.0.5",
            "port": 80,
            "bio_username": "admin",
            "device_direction": "system",
            "company_id": self.company_a.pk,
            **data,
        }

    def form(self, **data):
        device = BiometricDevices.objects.get(pk=self.device.pk)
        return BiometricDeviceForm(self.posted(**data), instance=device)

    def admin_form(self, **data):
        from django.contrib import admin

        request = RequestFactory().get("/")
        request.user = self.super_user
        device = BiometricDevices.objects.get(pk=self.device.pk)
        page = admin.site._registry[BiometricDevices]
        form = page.get_form(request, device, change=True)
        # shown by this page only
        data["scheduler_duration"] = "01:00"
        return form(self.posted(**data), instance=device)

    def check(self, make):
        with self.OTHER_KEY:
            form = make(name="Front door", bio_password="typed")
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertEqual(stored(self.device, "api_key"), self.kept_key)

            form = make(machine_ip="10.0.0.9")
            self.assertFalse(form.is_valid())
            self.assertEqual(set(form.errors), {"bio_password"})
            self.assertIn("The address changed", str(form.errors))

            form = make(machine_ip="10.0.0.9", bio_password="typed-again")
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertFalse(stored(self.device, "api_key"), "still stored")
        # with the former key back, nothing old goes to the new address
        device = BiometricDevices.objects.get(pk=self.device.pk)
        self.assertFalse(device.bio_password or device.api_key, "still stored")

    def test_the_form(self):
        self.check(self.form)

    def test_the_admin_page(self):
        self.check(self.admin_form)


class ChangedKeyTests(SecurityProofCase):
    """SECRET_KEY changed: a clear message, nothing is lost, and no error page."""

    def setUp(self):
        self.row = LDAPSettings.objects.create(bind_password=SECRET)
        self.kept = stored(self.row, "bind_password")

    def test_a_save_keeps_what_cannot_be_read(self):
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            row = LDAPSettings.objects.get()
            self.assertEqual(row.bind_password, "")
            row.base_dn = "ou=staff"
            copy.deepcopy(row).save()
            self.assertEqual(stored(row, "bind_password"), self.kept)
        self.assertEqual(LDAPSettings.objects.get().bind_password, SECRET)

    def test_the_form_asks_for_the_value_again(self):
        data = {"ldap_server": "ldap://a", "bind_dn": "cn=a", "base_dn": "ou=a"}
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            row = LDAPSettings.objects.get()
            page = str(LDAPSettingsForm(instance=row))
            self.assertIn("can no longer be read", page)
            self.assertFalse(LDAPSettingsForm(data, instance=row).is_valid())
            row = LDAPSettings.objects.get()
            form = LDAPSettingsForm({**data, "bind_password": "new"}, instance=row)
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertEqual(LDAPSettings.objects.get().bind_password, "new")

    def test_an_unrelated_field_of_a_device_keeps_its_value(self):
        device = BiometricDevices.objects.create(
            name="Door",
            machine_type="zk",
            machine_ip="10.0.0.5",
            port=4370,
            zk_password="123",
            api_key=SECRET,
        )
        kept = stored(device, "api_key")
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            device = BiometricDevices.objects.get(pk=device.pk)
            form = BiometricDeviceForm(
                {
                    "name": "Front door",
                    "machine_type": "zk",
                    "machine_ip": "10.0.0.5",
                    "port": 4370,
                    "zk_password": "456",
                    "device_direction": "system",
                    "company_id": self.company_a.pk,
                },
                instance=device,
            )
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertEqual(stored(device, "api_key"), kept)
            device = BiometricDevices.objects.get(pk=device.pk)
            self.assertEqual((device.name, device.zk_password), ("Front door", "456"))

    def test_the_forms_never_show_a_saved_secret(self):
        page = str(LDAPSettingsForm(instance=LDAPSettings.objects.get()))
        self.assertNotIn(SECRET, page)
        self.assertNotIn(self.kept, page)
