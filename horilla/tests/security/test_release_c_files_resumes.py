"""Resumes: a PDF of a usual size, read a limited number of times, with a clear answer when it is not."""

import tempfile
from unittest.mock import patch

import pymupdf
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase
from recruitment.models import Recruitment, Resume, Skill


def pdf(*pages, password=None):
    document = pymupdf.open()
    for text in pages:
        document.new_page().insert_text((72, 72), text)
    options = {}
    if password:
        options = {
            "encryption": pymupdf.PDF_ENCRYPT_AES_256,
            "user_pw": password,
            "owner_pw": password,
        }
    return document.tobytes(**options)


def upload(content, name="cv.pdf"):
    return SimpleUploadedFile(name, content, content_type="application/pdf")


class ResumeCase(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Resume._meta.get_field("file").storage
        moved = patch.multiple(storage, location=folder.name, base_location=folder.name)
        moved.start()
        self.addCleanup(moved.stop)

    def fill(self, content, persona="employee"):
        return self.client_as(persona).post(
            reverse("resume-completion"), {"resume": upload(content)}
        )


class CompletionTests(ResumeCase):
    def test_a_resume_fills_the_form(self):
        response = self.fill(pdf("Jane Sample\njane.sample@example.com"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["email_id"], "jane.sample@example.com")
        empty = self.client_as("employee").post(reverse("resume-completion"))
        self.assertEqual(empty.json()["email_id"], "")

    @override_settings(HORILLA_MAX_RESUME_PAGES=2, HORILLA_MAX_RESUME_MB=1)
    def test_what_is_not_read(self):
        with patch("recruitment.views.views._resume_nlp") as language:
            for content, reason in (
                (pdf("a", "b", "c"), "too many pages"),
                (pdf("a") + b"\0" * 1024 * 1024, "too large"),
                (b"<html></html>", "must be a PDF"),
                (b"%PDF-1.7 and nothing else", "could not be read"),
                (pdf("a", password="synthetic"), "protected"),
            ):
                with self.subTest(reason=reason):
                    response = self.fill(content)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(reason, response.json()["error"])
        language.assert_not_called()
        self.assertEqual(self.fill(pdf("a", "b")).status_code, 200)

    @override_settings(HORILLA_RESUME_READS_PER_MINUTE=2)
    def test_a_person_reads_a_number_of_resumes_in_a_minute(self):
        content = pdf("Jane Sample")
        answers = [self.fill(content).status_code for _index in range(3)]
        self.assertEqual(answers, [200, 200, 429])
        self.assertEqual(self.fill(content, "colleague").status_code, 200)

    def test_only_the_first_part_of_a_long_text_is_used(self):
        content = pdf("word " * 20, "word " * 20, "late@example.com")
        with patch("recruitment.views.views.MOST_TEXT", 150):
            self.assertEqual(self.fill(content).json()["email_id"], "")
        self.assertEqual(self.fill(content).json()["email_id"], "late@example.com")


class BulkResumeTests(ResumeCase):
    def setUp(self):
        super().setUp()
        self.recruitment = Recruitment.objects.create(
            title="Synthetic role",
            company_id=self.company_a,
            vacancy=1,
            start_date="2026-01-01",
        )
        self.recruitment.skills.add(Skill.objects.create(title="Python"))
        self.browser = self.client_as("superuser")

    def store(self, content, name="stored.pdf"):
        """A file of an earlier version, which was not checked."""
        resume = Resume(recruitment_id=self.recruitment)
        resume.file.save(name, ContentFile(content), save=False)
        resume.save()
        return resume

    @override_settings(HORILLA_MAX_RESUME_MB=1)
    def test_each_file_of_an_upload_is_checked(self):
        address = reverse("add-bulk-resume") + f"?rec_id={self.recruitment.pk}"
        response = self.browser.post(
            address,
            {
                "files": [
                    upload(pdf("good"), "good.pdf"),
                    upload(b"no pdf", "text.pdf"),
                    upload(pdf("good"), "page.html"),
                    upload(pdf("a") + b"\0" * 1024 * 1024, "large.pdf"),
                ]
            },
            **self.HTMX,
        )
        self.assertEqual(response.status_code, 302)
        said = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertEqual(
            said,
            [
                "text.pdf: File must be a PDF.",
                "page.html: File must be a PDF.",
                "large.pdf: The file is too large. The limit is 1 MB.",
            ],
        )
        self.assertEqual(Resume.objects.count(), 1)
        self.assertEqual(self.browser.get(address, **self.HTMX).status_code, 302)

    def test_a_resume_that_cannot_be_read_does_not_stop_the_list(self):
        good = self.store(pdf("Python developer"))
        bad = self.store(b"%PDF-1.7 damaged", "bad.pdf")
        response = self.browser.get(
            reverse("matching-resumes", args=[self.recruitment.pk]), **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        rows = {row["resume"].pk: row for row in response.context["matched_resumes"]}
        self.assertEqual(rows[good.pk]["matching_skills_count"], 1)
        self.assertTrue(rows[bad.pk]["image_pdf"])
        answer = self.browser.get(
            reverse("matching-resume-completion"), {"resume_id": bad.pk}
        )
        self.assertEqual(answer.status_code, 400)

    def test_a_stored_file_is_not_opened_when_the_record_is_checked(self):
        resume = Resume.objects.get(pk=self.store(b"older file").pk)
        with patch("recruitment.models.check_pdf") as check:
            resume.full_clean()
        check.assert_not_called()
        with self.assertRaises(ValidationError):
            Resume(
                recruitment_id=self.recruitment, file=upload(b"older file")
            ).full_clean()
