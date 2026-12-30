"""
/media/ gives the same answer for a file that is there and one that is not, and the rule
of a file decides wherever the files are kept: on this computer or in a bucket.
"""

import os
from unittest import mock

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import SimpleTestCase, override_settings

from horilla.tests.security import test_release_a_wp5_media as local_files
from horilla.tests.security.bucket import BUCKET, BUCKET_STORAGES

BODY = local_files.BODY


class ExistenceTests(local_files.MediaCase):
    def answers(self, persona, *paths):
        client = self.client_as(persona)
        found = []
        for path in paths:
            response = client.get(f"/media/{path}")
            found.append((response.status_code, response.get("Location")))
        return found

    def test_without_a_login_a_missing_file_answers_as_an_existing_one(self):
        there = self.write("face_reference/12.jpg")
        existing, missing, folder = self.answers(
            "anonymous", there, "face_reference/13.jpg", "face_reference"
        )
        self.assertEqual(existing[0], 302)
        self.assertIn("login", existing[1])
        self.assertEqual(missing, existing)
        self.assertEqual(folder, existing)

    def test_an_invalid_token_learns_nothing_either(self):
        there = self.write("face_reference/12.jpg")
        for path in (there, "face_reference/13.jpg"):
            status, _body = self.read(
                "anonymous", path, HTTP_AUTHORIZATION="Bearer nonsense"
            )
            self.assertEqual(status, 302)

    def test_signed_in_a_missing_file_answers_as_a_refused_one(self):
        there = self.write("face_reference/12.jpg")
        existing, missing = self.answers("employee", there, "face_reference/13.jpg")
        self.assertEqual(existing, (404, None))
        self.assertEqual(missing, existing)

    def test_public_and_hidden_files_as_before(self):
        self.write("base/company/icon/logo.png")
        self.assertEqual(
            [
                s
                for s, _l in self.answers(
                    "anonymous",
                    "base/company/icon/logo.png",
                    "base/company/icon/no.png",
                    ".generated_secret_key",
                    "base/icon/.hidden/x.png",
                )
            ],
            [200, 404, 404, 404],
        )


class BucketMixin:
    """The files are in the bucket and nothing is on this computer."""

    def setUp(self):
        super().setUp()
        override = override_settings(STORAGES=BUCKET_STORAGES)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(lambda: self.assertEqual(os.listdir(self.media), []))

    def write(self, path):
        return default_storage.save(path, ContentFile(BODY))


class BucketFileFieldTests(BucketMixin, local_files.EveryFileFieldTests):
    pass


class BucketFilesWithoutARecordTests(BucketMixin, local_files.FilesWithoutARecordTests):
    pass


class BucketSurveyUploadTests(BucketMixin, local_files.SurveyUploadTests):
    pass


class BucketAnswerTests(BucketMixin, local_files.MediaCase):
    def get(self, name, content=BODY, persona="superuser"):
        path = default_storage.save(name, ContentFile(content))
        return self.client_as(persona).get(f"/media/{path}")

    def test_a_page_is_a_download(self):
        for name in ("exports/a.html", "exports/a.svg", "exports/a.xml", "exports/a"):
            response = self.get(name)
            self.assertEqual(response.status_code, 200, name)
            self.assertIn("attachment", response["Content-Disposition"], name)
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertIn("default-src 'none'", response["Content-Security-Policy"])

    def test_a_picture_opens_in_the_browser(self):
        response = self.get("exports/a.png")
        self.assertNotIn("attachment", response["Content-Disposition"])
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["Content-Length"], str(len(BODY)))
        self.assertEqual(b"".join(response.streaming_content), BODY)

    def test_a_backslash_does_not_lead_out_of_an_open_folder(self):
        self.get("payroll/pay.png")
        for persona in ("anonymous", "employee"):
            for path in (
                "base/company/icon/..\\..\\..\\payroll/pay.png",
                "base/company/icon/../../../payroll/pay.png",
            ):
                response = self.client_as(persona).get(f"/media/{path}")
                self.assertIn(response.status_code, (302, 404), path)

    def test_a_missing_file_and_a_path_outside(self):
        client = self.client_as("superuser")
        for path in ("exports/none.png", "../horilla/urls.py", "exports", "a\\b", ""):
            self.assertEqual(client.get(f"/media/{path}").status_code, 404, path)
        anonymous = self.client_as("anonymous")
        self.get("exports/there.png")
        for path in ("exports/none.png", "exports/there.png"):
            self.assertEqual(anonymous.get(f"/media/{path}").status_code, 302, path)

    def test_pages_and_the_api_link_to_the_site_and_not_to_the_bucket(self):
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        name = document.document.name
        self.assertEqual(document.document.url, f"/media/{name}")
        self.assertEqual(self.read("report", name), (200, BODY))
        self.assertEqual(self.read("employee", name)[0], 404)
        # The link of the bucket is still there for code that asks the storage.
        self.assertTrue(default_storage.url(name).startswith(BUCKET))

    def test_a_name_with_special_characters_opens(self):
        type(self.report).objects.filter(pk=self.report.pk).update(
            employee_profile=default_storage.save(
                "employee/employee/employee_profile/r\u00e9 #1?.png", ContentFile(BODY)
            )
        )
        self.report.refresh_from_db()
        response = self.client_as("employee").get(self.report.employee_profile.url)
        self.assertEqual(response.status_code, 200)

    def test_an_empty_field_as_before(self):
        self.assertIn("404", self.report.employee_profile.url)


class LocalLinkTests(local_files.MediaCase):
    def test_the_link_of_a_file_on_this_computer_is_unchanged(self):
        name = self.write("employee/employee/employee_profile/a b.png")
        type(self.report).objects.filter(pk=self.report.pk).update(
            employee_profile=name
        )
        self.report.refresh_from_db()
        field = self.report.employee_profile
        self.assertEqual(field.url, default_storage.url(field.name))
        self.assertEqual(self.read("employee", field.name), (200, BODY))


class StorageSettingsTests(SimpleTestCase):
    def problems(self, **values):
        from base.checks import check_google_storage

        environment = {k: v for k, v in values.items() if v}
        with mock.patch.dict(os.environ, environment):
            for name in ("AWS_ACCESS_KEY_ID", "GS_BUCKET_NAME"):
                if name not in environment:
                    os.environ.pop(name, None)
            return [problem.id for problem in check_google_storage(None)]

    def test_a_google_bucket_that_is_not_used_is_reported(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(
            self.problems(GS_BUCKET_NAME="files"), ["horilla.storage.W001"]
        )
        with override_settings(STORAGES=BUCKET_STORAGES):
            self.assertEqual(self.problems(GS_BUCKET_NAME="files"), [])
