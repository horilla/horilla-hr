"""Files of a storage that has no folder on this computer, for example a bucket."""

import io

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import override_settings
from django.urls import reverse
from PIL import Image

from helpdesk.models import Attachment, Ticket, TicketType
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.bucket import BUCKET_STORAGES
from recruitment.models import CandidateDocument, Stage


def file(name="page.pdf"):
    return ContentFile(b"%PDF-1.7 synthetic", name=name)


def photo():
    stream = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(stream, "PNG")
    return ContentFile(stream.getvalue(), name="photo.png")


@override_settings(STORAGES=BUCKET_STORAGES)
class BucketFileTests(SecurityProofCase):
    def setUp(self):
        recruitment = make_recruitment(company=self.company_a)
        self.candidate = make_candidate(
            recruitment=recruitment,
            email="candidate@example.com",
            stage=Stage.objects.filter(recruitment_id=recruitment).first(),
        )

    def assertShown(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["file_content"], b"%PDF-1.7 synthetic")
        self.assertEqual(response.context["content_type"], "application/pdf")

    def test_the_document_of_a_candidate_is_shown(self):
        document = CandidateDocument.objects.create(
            title="Passport", candidate_id=self.candidate, document=file()
        )
        address = reverse("candidate-view-file", args=[document.pk])
        browser = self.client_as("superuser")
        self.assertShown(browser.get(address, **self.HTMX))
        default_storage.delete(document.document.name)
        response = browser.get(address, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["file_content"])

    def test_the_document_of_a_ticket_is_shown(self):
        kind = TicketType.objects.create(title="T", type="suggestion", prefix="TT")
        ticket = Ticket.objects.create(
            title="x",
            employee_id=self.employee,
            ticket_type=kind,
            description="d",
            priority="low",
            raised_on=str(self.employee.pk),
            assigning_type="individual",
            deadline="2027-01-01",
        )
        document = Attachment.objects.create(ticket=ticket, file=file())
        address = reverse("view-ticket-document", args=[document.pk])
        self.assertShown(self.client_as("employee").get(address, **self.HTMX))

    def test_the_photo_of_a_candidate_is_removed_with_its_file(self):
        from recruitment.views.views import delete_profile_image

        for gone in (False, True):
            with self.subTest(file_is_gone=gone):
                self.candidate.profile = photo()
                self.candidate.save()
                name = self.candidate.profile.name
                self.assertTrue(default_storage.exists(name))
                if gone:
                    default_storage.delete(name)
                self.client_as("superuser").post(
                    reverse(delete_profile_image, args=[self.candidate.pk])
                )
                self.candidate.refresh_from_db()
                self.assertFalse(self.candidate.profile)
                self.assertFalse(default_storage.exists(name))
