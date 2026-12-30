"""What a person sees when a form or an upload is refused, and buttons of list rows."""

import re
import secrets
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.messages import get_messages
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms import PasswordInput
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from base.forms import DynamicMailConfForm
from biometric.forms import BiometricDeviceForm
from helpdesk.models import Attachment, Comment, Ticket, TicketType
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_c_files_uploads import TOO_LARGE, large, small
from horilla_ldap.forms import LDAPSettingsForm
from horilla_meet.form import GoogleCloudCredentialForm
from onboarding.models import OnboardingPortal
from recruitment.forms import LinkedInAccountForm
from whatsapp.forms import WhatsappForm

BASE = Path(settings.BASE_DIR)
SKIPPED = {"node_modules", "staticfiles", "venv", ".venv", ".git"}


def project_files(pattern):
    for path in BASE.rglob(pattern):
        if not SKIPPED.intersection(path.relative_to(BASE).parts):
            yield path


class RowTemplateTests(SimpleTestCase):
    """
    `render_template` fills `csrf_token` with a whole hidden input. Inside a script or
    an attribute that breaks the page; a script reads the cookie instead.
    """

    CALL = re.compile(r"\brender_template\(\s*(?:path=)?\s*f?[\"']([^\"']+\.html)[\"']")

    def test_no_script_of_a_row_uses_the_hidden_input_as_a_token(self):
        names = set()
        for path in project_files("*.py"):
            if "tests" not in path.parts:
                names.update(self.CALL.findall(path.read_text(errors="ignore")))
        self.assertGreater(len(names), 100)
        wrong = []
        for path in project_files("*.html"):
            name = path.as_posix().split("/templates/", 1)[-1]
            if name in names and re.search(r"\{\{\s*csrf_token", path.read_text()):
                wrong.append(str(path.relative_to(BASE)))
        self.assertEqual(wrong, [])


class SecretBoxTests(SecurityProofCase):
    def test_a_secret_has_the_same_box_as_the_other_fields(self):
        for form in (
            BiometricDeviceForm(),
            DynamicMailConfForm(),
            GoogleCloudCredentialForm(),
            LDAPSettingsForm(),
            LinkedInAccountForm(),
            WhatsappForm(),
        ):
            boxes = [
                field
                for field in form.fields.values()
                if isinstance(field.widget, PasswordInput)
            ]
            self.assertTrue(boxes, type(form).__name__)
            for field in boxes:
                with self.subTest(form=type(form).__name__, field=field.label):
                    self.assertIn("oh-input", field.widget.attrs.get("class", ""))


@override_settings(HORILLA_MAX_UPLOAD_MB=1, HORILLA_MAX_IMAGE_MB=1)
class RefusedFileTests(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        moved = mock.patch.multiple(
            default_storage, location=folder.name, base_location=folder.name
        )
        moved.start()
        self.addCleanup(moved.stop)
        kind = TicketType.objects.create(
            title="IT", type="service_request", prefix="IT"
        )
        self.ticket = Ticket.objects.create(
            title="Screen",
            employee_id=self.employee,
            ticket_type=kind,
            description="Broken",
            priority="low",
            assigning_type="individual",
            raised_on=str(self.employee.pk),
        )

    def said(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def documents(self, *files):
        return self.client_as("superuser").post(
            reverse("ticket-file-upload", args=[self.ticket.pk]),
            {"file": list(files)},
            **self.HTMX,
        )

    def test_a_document_of_a_ticket_above_the_limit(self):
        answer = self.documents(large())
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.said(answer), [f"large.pdf: {TOO_LARGE}"])
        self.assertFalse(Attachment.objects.exists())

    def test_the_other_documents_are_stored(self):
        answer = self.documents(large(), small())
        self.assertEqual(
            self.said(answer),
            [f"large.pdf: {TOO_LARGE}", "File(s) uploaded successfully."],
        )
        self.assertEqual(Attachment.objects.count(), 1)

    def test_a_comment_is_not_stored_without_its_file(self):
        address = reverse("comment-create", args=[self.ticket.pk])
        browser = self.client_as("superuser")
        answer = browser.post(
            address, {"comment": "See here", "file": [large()]}, **self.HTMX
        )
        self.assertLess(answer.status_code, 400)
        self.assertIn(TOO_LARGE, self.said(answer))
        self.assertFalse(Comment.objects.exists())
        browser.post(address, {"comment": "See here", "file": [small()]}, **self.HTMX)
        self.assertEqual(Comment.objects.count(), 1)
        self.assertEqual(Attachment.objects.count(), 1)

    def test_the_photo_step_of_the_onboarding_link(self):
        candidate = make_candidate(
            recruitment=make_recruitment(company=self.company_a),
            email="new@test.horilla",
            hired=True,
        )
        token = secrets.token_hex(15)
        portal = OnboardingPortal(candidate_id=candidate)
        portal.issue_token(token)
        portal.save()
        picture = (BASE / "static/images/ui/auth-logo.png").read_bytes()
        browser = self.client_as("anonymous")
        for name, body, stored in (
            ("me.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>', False),
            ("me.html", b"<p>me</p>", False),
            ("me.png", b"not a picture", False),
            ("me.png", picture, True),
        ):
            with self.subTest(name=name, stored=stored):
                answer = browser.post(
                    reverse("profile-view", args=[token]),
                    {"profile": SimpleUploadedFile(name, body)},
                )
                self.assertEqual(answer.status_code, 200)
                said = " ".join(self.said(answer))
                self.assertEqual("updated successfully" in said, stored, said)
                portal.refresh_from_db()
                candidate.refresh_from_db()
                self.assertEqual(bool(portal.profile), stored)
                self.assertEqual(bool(candidate.profile), stored)

    def test_a_refused_import_file_is_shown_as_an_error(self):
        answer = self.client_as("superuser").post(
            reverse("master-import-upload"),
            {
                "dataset": "employees",
                "file": SimpleUploadedFile("people.txt", b"a,b"),
            },
            follow=True,
        )
        page = answer.content.decode()
        self.assertRegex(
            page, r'<div class="mi__alert mi__alert--bad">Upload a CSV or Excel file'
        )
