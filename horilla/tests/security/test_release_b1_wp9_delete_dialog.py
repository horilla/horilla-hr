"""The shared delete dialog has fixed routes and keeps nothing between requests."""

import datetime
import re

from django.urls import clear_url_caches, get_resolver, reverse

from base.models import ShiftRequest
from horilla.testkit import factories
from horilla.tests.security.base import SecurityProofCase

HX = SecurityProofCase.HTMX


class DeleteDialogRoutes(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = factories.make_shift(name="Dialog shift")
        cls.request_row = ShiftRequest.objects.create(
            employee_id=cls.report,
            shift_id=cls.shift,
            requested_date=datetime.date(2027, 1, 11),
            requested_till=datetime.date(2027, 1, 12),
            description="for the dialog",
        )

    def dialog_url(self):
        return (
            f"{reverse('generic-delete')}?model=employee.Employee&pk={self.report.pk}"
        )

    def list_url(self, origin_pk=None, related="base.ShiftRequest"):
        return reverse(
            "generic-delete-related",
            kwargs={
                "origin": "employee.Employee",
                "origin_pk": origin_pk or self.report.pk,
                "related": related,
            },
        )

    def test_opening_the_dialog_adds_no_route(self):
        client = self.client_as("superuser")
        self.assertEqual(client.get(self.dialog_url(), **HX).status_code, 200)
        clear_url_caches()
        before = len(get_resolver().url_patterns)
        for _again in range(3):
            self.assertEqual(client.get(self.dialog_url(), **HX).status_code, 200)
        clear_url_caches()
        self.assertEqual(len(get_resolver().url_patterns), before)

    def test_the_dialog_links_each_list_to_the_fixed_route(self):
        page = self.client_as("superuser").get(self.dialog_url(), **HX)
        self.assertContains(page, self.list_url())
        self.assertNotRegex(page.content.decode(), r"generic-delete[0-9a-f]{10}")

    def test_control_the_list_shows_the_related_records_and_their_update(self):
        client = self.client_as("superuser")
        page = client.get(self.list_url(), **HX)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertIn(str(self.request_row), body)
        form_path = re.search(r"get-bulk-update-[\w.:-]+/", body)
        self.assertTrue(form_path, "no bulk update link")
        form = client.post(
            "/" + form_path.group(0),
            {"instance_ids": f"[{self.request_row.pk}]"},
            **HX,
        )
        self.assertEqual(form.status_code, 200)
        self.assertContains(form, "employee_id")

    def test_the_list_is_empty_without_the_delete_permission_for_the_record(self):
        for persona in ("employee", "manager_of_one"):
            with self.subTest(persona=persona):
                page = self.client_as(persona).get(self.list_url(), **HX)
                self.assertNotLeaked(page, str(self.request_row), "for the dialog")

    def test_the_list_needs_a_session_and_a_known_model(self):
        anonymous = self.client_as(None).get(self.list_url(), **HX)
        self.assertNotLeaked(anonymous, str(self.request_row))
        self.assertNotEqual(anonymous.status_code, 200)
        client = self.client_as("superuser")
        self.assertEqual(
            client.get(self.list_url(related="nothing.Here"), **HX).status_code, 404
        )
        self.assertEqual(
            client.get(self.list_url(origin_pk=999999), **HX).status_code, 200
        )

    def test_the_update_of_a_list_keeps_to_its_records(self):
        """The update form of the list changes only records that hang on the one to delete."""
        other = ShiftRequest.objects.create(
            employee_id=self.colleague,
            shift_id=self.shift,
            requested_date=datetime.date(2027, 2, 11),
            requested_till=datetime.date(2027, 2, 12),
            description="of somebody else",
        )
        client = self.client_as("superuser")
        body = client.get(self.list_url(), **HX).content.decode()
        token = re.search(r"get-bulk-update-([\w.:-]+)/", body).group(1)
        client.post(
            f"/post-bulk-update-{token}/",
            {
                "instance_ids": f"[{other.pk}]",
                "employee_id": self.employee.pk,
            },
            **HX,
        )
        other.refresh_from_db()
        self.assertEqual(other.employee_id, self.colleague)
