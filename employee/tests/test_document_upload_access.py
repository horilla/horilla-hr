"""
The employee document upload and title routes must be scoped to the document's owner.

``file-upload/<pk>/`` carried ``login_required`` alone, so any signed-in
employee could bind ``DocumentUpdateForm`` to someone else's document id,
replace its file and reassign it to themselves through ``employee_id``. The
owner, the owner's reporting manager and holders of ``change_document`` keep
access; ``employee_id`` is read-only for everyone.
"""

from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from employee.models import EmployeeWorkInformation
from horilla.testkit import make_company, make_employee, make_user
from horilla_documents.models import Document

HX = {"HTTP_HX_REQUEST": "true"}
DENIED = "decorator_404.html"


def _grant(user, dotted):
    app_label, codename = dotted.split(".")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label=app_label, codename=codename)
    )


class DocumentAccessBase(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        company = make_company("Upload Co")
        self.manager_user = make_user("upmanager")
        self.manager = make_employee(
            company=company, email="upmanager@test.horilla", user=self.manager_user
        )
        self.owner_user = make_user("upowner")
        self.owner = make_employee(
            company=company, email="upowner@test.horilla", user=self.owner_user
        )
        self.stranger_user = make_user("upstranger")
        self.stranger = make_employee(
            company=company, email="upstranger@test.horilla", user=self.stranger_user
        )
        self.hr_user = make_user("uphr")
        make_employee(company=company, email="uphr@test.horilla", user=self.hr_user)
        _grant(self.hr_user, "horilla_documents.change_document")
        EmployeeWorkInformation.objects.filter(employee_id=self.owner).update(
            reporting_manager_id=self.manager
        )
        self.document = Document.objects.create(
            title="Passport", employee_id=self.owner, status="requested"
        )
        self.url = reverse("file-upload", kwargs={"pk": self.document.pk})


class DocumentUploadAccessTests(DocumentAccessBase):
    def _post(self, user, employee_id=None):
        self.client.force_login(user)
        data = {
            "title": "Moved",
            "employee_id": employee_id or self.stranger.pk,
            "status": "requested",
            "notify_before": 1,
            "is_digital_asset": "false",
            "document": SimpleUploadedFile(
                "replacement.pdf",
                b"%PDF-1.4 replacement",
                content_type="application/pdf",
            ),
        }
        return self.client.post(self.url, data, **HX)

    def assertDenied(self, response):
        names = [t.name for t in response.templates]
        self.assertTrue(
            response.status_code == 403 or DENIED in names,
            f"expected a refusal, got {response.status_code} {names}",
        )

    def test_a_stranger_cannot_reassign_or_replace_the_document(self):
        response = self._post(self.stranger_user)
        self.assertDenied(response)
        self.document.refresh_from_db()
        self.assertEqual(self.document.employee_id, self.owner)
        self.assertEqual(self.document.title, "Passport")
        self.assertFalse(self.document.document)

    def test_a_stranger_cannot_open_the_form(self):
        self.client.force_login(self.stranger_user)
        self.assertDenied(self.client.get(self.url, **HX))

    def test_the_owner_can_upload_but_not_reassign(self):
        response = self._post(self.owner_user)
        self.assertNotEqual(response.status_code, 403)
        self.document.refresh_from_db()
        self.assertTrue(self.document.document)
        self.assertEqual(self.document.employee_id, self.owner)
        self.assertEqual(self.document.title, "Passport")

    def test_the_reporting_manager_can_upload(self):
        response = self._post(self.manager_user, employee_id=self.owner.pk)
        self.assertNotEqual(response.status_code, 403)
        self.document.refresh_from_db()
        self.assertTrue(self.document.document)

    def test_a_change_document_holder_can_upload(self):
        response = self._post(self.hr_user, employee_id=self.owner.pk)
        self.assertNotEqual(response.status_code, 403)
        self.document.refresh_from_db()
        self.assertTrue(self.document.document)
        self.assertEqual(self.document.employee_id, self.owner)


class DocumentTitleUpdateAccessTests(DocumentAccessBase):
    def setUp(self):
        super().setUp()
        self.title_url = reverse(
            "update-document-title", kwargs={"id": self.document.pk}
        )

    def _rename(self, user, url=None):
        self.client.force_login(user)
        return self.client.post(url or self.title_url, {"title": "Renamed"}, **HX)

    def test_a_stranger_cannot_rename_the_document(self):
        response = self._rename(self.stranger_user)
        self.assertEqual(response.status_code, 200)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Passport")
        self.assertIn(
            "You do not have permission",
            " ".join(str(m) for m in get_messages(response.wsgi_request)),
        )

    def test_the_owner_can_rename_the_document(self):
        self._rename(self.owner_user)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Renamed")

    def test_the_reporting_manager_can_rename_the_document(self):
        self._rename(self.manager_user)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Renamed")

    def test_a_change_document_holder_can_rename_the_document(self):
        self._rename(self.hr_user)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Renamed")

    def test_a_missing_document_is_reported_not_raised(self):
        url = reverse("update-document-title", kwargs={"id": self.document.pk + 1000})
        response = self._rename(self.owner_user, url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "No Document found",
            " ".join(str(m) for m in get_messages(response.wsgi_request)),
        )


class AdminUploadedDocumentLockTests(DocumentAccessBase):
    """An employee cannot edit or delete a document someone else uploaded."""

    def setUp(self):
        super().setUp()
        self.document.document_request_id = None
        self.document.save()
        # Set created_by directly: the thread-local request is absent in tests.
        Document.objects.filter(pk=self.document.pk).update(created_by=self.hr_user)
        self.title_url = reverse(
            "update-document-title", kwargs={"id": self.document.pk}
        )
        self.delete_url = reverse("document-delete", kwargs={"id": self.document.pk})

    def test_owner_cannot_rename(self):
        self.client.force_login(self.owner_user)
        self.client.post(self.title_url, {"title": "Renamed"}, **HX)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Passport")

    def test_owner_cannot_delete(self):
        self.client.force_login(self.owner_user)
        self.client.post(self.delete_url, **HX)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_owner_cannot_replace_the_file(self):
        self.client.force_login(self.owner_user)
        response = self.client.get(self.url, **HX)
        self.assertIn("have permission", response.content.decode())
        self.document.refresh_from_db()
        self.assertFalse(self.document.document)

    def test_hr_can_still_rename_and_delete(self):
        _grant(self.hr_user, "horilla_documents.delete_document")
        self.client.force_login(self.hr_user)
        self.client.post(self.title_url, {"title": "Renamed"}, **HX)
        self.document.refresh_from_db()
        self.assertEqual(self.document.title, "Renamed")
        self.client.post(self.delete_url, **HX)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())

    def test_owner_keeps_control_of_their_own_upload(self):
        Document.objects.filter(pk=self.document.pk).update(created_by=self.owner_user)
        self.client.force_login(self.owner_user)
        self.client.post(self.delete_url, **HX)
        self.assertFalse(Document.objects.filter(pk=self.document.pk).exists())
