"""An import that is not finished does not keep the uploaded sheet."""

import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from horilla import scheduling
from horilla.tests.security.base import SecurityProofCase
from master_import.models import ImportJob


class ImportCase(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = ImportJob._meta.get_field("file").storage
        moved = patch.multiple(storage, location=folder.name, base_location=folder.name)
        moved.start()
        self.addCleanup(moved.stop)

    def job(self, hours, status=ImportJob.MAPPED):
        job = ImportJob(
            dataset="employees",
            original_name="people.csv",
            status=status,
            created_by=self.super_user,
            company_id=self.company_a,
            columns=["Badge ID"],
            mapping={"Badge ID": "Badge ID"},
            edits={"2": {"Password": "typed-by-hand"}},
        )
        job.file.save("people.csv", SimpleUploadedFile("p.csv", b"Badge ID\nE-1\n"))
        ImportJob.objects.filter(pk=job.pk).update(
            created_at=timezone.now() - timedelta(hours=hours)
        )
        return job


class UnfinishedImportTests(ImportCase):
    def clean(self):
        from master_import.scheduler import delete_unfinished_import_files

        delete_unfinished_import_files()

    def test_the_sheet_and_the_corrections_go_after_a_day(self):
        storage = ImportJob._meta.get_field("file").storage
        for status in (ImportJob.UPLOADED, ImportJob.MAPPED, ImportJob.FAILED):
            with self.subTest(status=status):
                old, recent = self.job(25, status), self.job(23, status)
                name = old.file.name
                self.clean()
                old.refresh_from_db()
                recent.refresh_from_db()
                self.assertFalse(old.file)
                self.assertFalse(storage.exists(name))
                self.assertEqual(old.edits, {})
                self.assertTrue(storage.exists(recent.file.name))
                self.assertTrue(recent.edits)

    def test_the_time_is_a_setting(self):
        job = self.job(25)
        with override_settings(HORILLA_IMPORT_KEEP_HOURS=48):
            self.clean()
        job.refresh_from_db()
        self.assertTrue(job.file)

    def test_a_page_opened_later_asks_for_the_file_again(self):
        job = self.job(25)
        self.clean()
        api = self.client_as("superuser")
        response = api.get(reverse("master-import-map", args=[job.pk]), follow=True)
        self.assertContains(response, "Upload it again")
        for name in ("check", "run"):
            response = api.post(
                reverse(f"master-import-{name}", args=[job.pk]), follow=True
            )
            self.assertLess(response.status_code, 500)

    def test_the_scheduler_runs_it(self):
        from master_import.scheduler import delete_unfinished_import_files

        self.assertIn(
            delete_unfinished_import_files,
            [job.func for job in scheduling._REGISTRY.values()],
        )


class FailedImportTests(ImportCase):
    """The person reads that it failed; the details are in the log."""

    def test_the_page_names_no_inner_detail(self):
        job = self.job(1)
        detail = "relation secret_table at /srv/app/file.py"
        browser = self.client_as("superuser")
        with patch(
            "master_import.views._split", side_effect=RuntimeError(detail)
        ), self.assertLogs("master_import.views", "ERROR") as log:
            response = browser.post(
                reverse("master-import-run", args=[job.pk]), follow=True
            )
        self.assertContains(response, "The import failed and nothing was saved.")
        self.assertNotContains(response, "secret_table")
        self.assertIn("secret_table", "".join(log.output))
        job.refresh_from_db()
        self.assertNotIn("secret_table", str(job.summary))
        self.assertTrue(job.file)
