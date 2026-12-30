"""Resumes: a PDF of a usual size, read a limited number of times, with a clear answer when it is not."""

import os
import subprocess
import tempfile
import zlib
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
from recruitment.resume_pdf import read_resume

MB = 1024 * 1024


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


def packed_page(megabytes):
    """A file of a few hundred bytes with one page that unpacks to so many MB."""
    unit = b"(abcdefgh) Tj\n"
    page = b"BT /F1 12 Tf 10 10 Td\n" + unit * (megabytes * MB // len(unit)) + b"ET"
    for _layer in range(2):
        page = zlib.compress(page, 9)
    font = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents 4 0 R"
        b"/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d/Filter[/FlateDecode/FlateDecode]>>stream\n%b\nendstream"
        % (len(page), page),
        font,
    ]
    content = b"%PDF-1.4\n"
    for number, value in enumerate(objects, 1):
        content += b"%d 0 obj\n%b\nendobj\n" % (number, value)
    return content + b"trailer<</Size 6/Root 1 0 R>>\n%%EOF"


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


class StoredResumeCase(ResumeCase):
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


class BulkResumeTests(StoredResumeCase):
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


class LimitedReadingTests(StoredResumeCase):
    """The PDF is opened in a process of its own that ends at a limit."""

    def ranked(self):
        return self.browser.get(
            reverse("matching-resumes", args=[self.recruitment.pk]), **self.HTMX
        )

    @override_settings(HORILLA_RESUME_SECONDS=0.05)
    def test_a_page_that_takes_too_long_gets_a_clear_answer(self):
        content = packed_page(2)
        self.assertLess(len(content), 1000)
        response = self.fill(content)
        self.assertEqual(response.status_code, 400)
        self.assertIn("too long", response.json()["error"])
        with override_settings(HORILLA_RESUME_SECONDS=30):
            self.assertEqual(self.fill(content).status_code, 200)

    def test_the_process_gets_no_settings_and_opens_no_file(self):
        with (
            patch.dict(os.environ, SYNTHETIC_SECRET="value"),
            patch.object(subprocess, "run", wraps=subprocess.run) as run,
        ):
            self.assertEqual(self.fill(pdf("a")).status_code, 200)
        self.assertEqual(run.call_args.args[0][1:3], ["-I", "-S"])
        self.assertLessEqual(set(run.call_args.kwargs["env"]), {"SYSTEMROOT"})
        self.assertNotIn(b"SYNTHETIC", run.call_args.kwargs["input"])

    def test_the_text_and_the_font_sizes_are_those_of_the_file(self):
        document = pymupdf.open()
        for page_number in range(2):
            page = document.new_page()
            page.insert_text((72, 72), f"JANE Sample {page_number}", fontsize=18.5)
            page.insert_text((72, 120), "caf\u00e9 \u20ac naive", fontsize=9)
        content = document.tobytes()
        whole = []
        flags = pymupdf.TEXTFLAGS_TEXT
        with pymupdf.open(stream=content, filetype="pdf") as opened:
            text = "\n".join(page.get_text() for page in opened)
            for page in opened:
                for block in page.get_text("dict", flags=flags)["blocks"]:
                    for line in block["lines"]:
                        whole += [[s["text"], s["size"]] for s in line["spans"]]
        self.assertEqual(read_resume(upload(content), fonts=True), whole)
        self.assertEqual(read_resume(upload(content)), text)
        self.assertGreater(len(whole), 3)

    def test_a_list_has_a_time_for_all_and_goes_on_at_the_next_visit(self):
        for _index in range(3):
            self.store(pdf("Python developer"))
        clock = [0, 0, 100, 100]  # the start, then one for each resume
        with patch("recruitment.resume_pdf.time") as time:
            time.monotonic.side_effect = clock
            response = self.ranked()
        self.assertContains(response, "2 resumes were not read yet")
        with patch("recruitment.resume_pdf.read_resume", return_value="python") as read:
            response = self.ranked()
        self.assertEqual(read.call_count, 2)
        self.assertNotContains(response, "not read yet")

    def test_a_slow_resume_costs_its_time_once(self):
        self.store(packed_page(2), "slow.pdf")
        with override_settings(HORILLA_RESUME_SECONDS=0.05):
            self.assertContains(self.ranked(), "warning-outline")
        cache.delete(f"matching_resumes_{self.recruitment.pk}")
        with patch("recruitment.resume_pdf.read_resume") as read:
            self.assertContains(self.ranked(), "warning-outline")
        read.assert_not_called()
