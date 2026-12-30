"""Helpdesk REST API: listing or reading an attachment needs the same access as opening the ticket.

Every ``test_<...>`` asserts the SECURE behaviour; the ``_positive`` tests check that the people who
may open the ticket (owner, assignee, someone with ``view_ticket``) keep reading its attachments.
"""

import shutil
import tempfile

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient

from helpdesk.models import Attachment, Comment, Ticket
from horilla_api.tests.test_mobile_helpdesk import BASE, HelpdeskTestBase


class HelpdeskAttachmentReadAccessTests(HelpdeskTestBase):
    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        self.ticket = Ticket.objects.get()
        upload = SimpleUploadedFile("photo.png", b"abc", content_type="image/png")
        response = self.client.post(
            f"{BASE}ticket/{self.ticket.id}/attachment/",
            {"file": upload},
            format="multipart",
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.attachment = Attachment.objects.get(ticket=self.ticket)
        comment = Comment.objects.create(
            ticket=self.ticket, employee_id=self.employee, comment="see attached"
        )
        self.comment_attachment = Attachment.objects.create(
            comment=comment, file=self.attachment.file, format="file"
        )
        self.stranger = APIClient()
        self.stranger.force_authenticate(user=self.other_user)

    def _get(self, client, path):
        return client.get(BASE + path)

    # a person with no access to the ticket
    def test_a_stranger_cannot_list_the_attachments_of_a_ticket(self):
        response = self._get(self.stranger, f"ticket/{self.ticket.id}/attachment/")
        self.assertEqual(response.status_code, 403, response.content)

    def test_a_stranger_cannot_list_the_attachments_of_a_comment(self):
        response = self._get(
            self.stranger, f"comment/{self.comment_attachment.comment_id}/attachment/"
        )
        self.assertEqual(response.status_code, 403, response.content)

    def test_a_stranger_cannot_read_one_attachment(self):
        for attachment in (self.attachment, self.comment_attachment):
            with self.subTest(attachment=attachment.pk):
                response = self._get(self.stranger, f"attachment/{attachment.pk}/")
                self.assertEqual(response.status_code, 403, response.content)

    def test_the_refusal_does_not_leak_the_file_name(self):
        response = self._get(self.stranger, f"ticket/{self.ticket.id}/attachment/")
        self.assertNotIn("photo", response.content.decode())

    def test_an_unknown_ticket_or_comment_is_a_404_not_an_empty_list(self):
        self.assertEqual(
            self._get(self.stranger, "ticket/999999/attachment/").status_code, 404
        )
        self.assertEqual(
            self._get(self.stranger, "comment/999999/attachment/").status_code, 404
        )

    # people who may open the ticket keep reading
    def test_the_owner_reads_the_attachments_positive(self):
        listed = self._get(self.client, f"ticket/{self.ticket.id}/attachment/")
        self.assertEqual(listed.status_code, 200, listed.content)
        self.assertEqual(listed.json()["count"], 1)
        self.assertEqual(
            self._get(self.client, f"attachment/{self.attachment.pk}/").status_code, 200
        )
        self.assertEqual(
            self._get(
                self.client, f"comment/{self.comment_attachment.comment_id}/attachment/"
            ).status_code,
            200,
        )

    def test_an_assignee_reads_the_attachments_positive(self):
        self.ticket.assigned_to.add(self.other)
        self.assertEqual(
            self._get(
                self.stranger, f"ticket/{self.ticket.id}/attachment/"
            ).status_code,
            200,
        )
        self.assertEqual(
            self._get(self.stranger, f"attachment/{self.attachment.pk}/").status_code,
            200,
        )

    def test_someone_with_view_ticket_reads_the_attachments_positive(self):
        self.other_user.user_permissions.add(
            Permission.objects.get(codename="view_ticket")
        )
        stranger = APIClient()
        stranger.force_authenticate(
            user=type(self.other_user).objects.get(pk=self.other_user.pk)
        )
        self.assertEqual(
            self._get(stranger, f"ticket/{self.ticket.id}/attachment/").status_code, 200
        )
