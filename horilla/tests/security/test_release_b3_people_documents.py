"""Employee documents: who decides, which status can be stored, and what may be uploaded."""

import json
import shutil
import tempfile
from unittest import mock

from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.tests.security.base import SecurityProofCase
from horilla_documents.models import Document, DocumentRequest

API = "/api/employee/"


class DocumentCase(SecurityProofCase):
    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        self.request_row = DocumentRequest.objects.create(
            title="Identity card", format="any", max_size=5
        )
        from django.contrib.auth.models import Permission

        self.users["hr_manager"].user_permissions.add(
            *Permission.objects.filter(content_type__app_label="horilla_documents")
        )

    def upload(self, name="card.pdf"):
        return SimpleUploadedFile(name, b"abc")

    def document(self, employee, status="requested", request=True):
        item = Document.objects.create(
            title="Identity card",
            employee_id=employee,
            document_request_id=self.request_row if request else None,
            document=self.upload(),
        )
        Document.objects.filter(pk=item.pk).update(status=status)
        item.refresh_from_db()
        return item

    def status(self, document):
        return Document.objects.entire().get(pk=document.pk).status

    def web(self, persona, name, *args, **data):
        return self.client_as(persona).post(reverse(name, args=args), data, **self.HTMX)

    def api(self, persona, method, path, data=None, **kwargs):
        token = RefreshToken.for_user(self.users[persona]).access_token
        if not kwargs:
            data = json.dumps(data or {})
            kwargs = {"content_type": "application/json"}
        kwargs.pop("format", None)
        return getattr(self.client_as(None), method)(
            API + path, data, HTTP_AUTHORIZATION=f"Bearer {token}", **kwargs
        )

    def decisions(self, document):
        """Every way to decide, as (name, call(persona, status))."""
        pk = document.pk

        def single(who, status):
            if status == "approved":
                return self.web(who, "document-approve", pk)
            return self.web(who, "document-reject", pk, reject_reason="Blurred")

        def bulk(who, status):
            name = "approve" if status == "approved" else "reject"
            return self.web(
                who, f"document-bulk-{name}", ids=[pk], reject_reason="Blurred"
            )

        return (
            ("page", single),
            ("bulk", bulk),
            (
                "api",
                lambda who, status: self.api(
                    who, "post", f"document-request-approve-reject/{pk}/{status}/"
                ),
            ),
            (
                "api bulk",
                lambda who, status: self.api(
                    who,
                    "put",
                    "document-bulk-approve-reject/",
                    {"ids": [pk], "status": status},
                ),
            ),
        )


class DecisionTests(DocumentCase):
    def test_nobody_decides_on_an_own_document(self):
        document = self.document(self.hr)
        for status in ("approved", "rejected"):
            for label, decide in self.decisions(document):
                with self.subTest(way=label, status=status):
                    decide("hr_manager", status)
                    self.assertEqual(self.status(document), "requested")

    def test_a_second_person_decides(self):
        for persona in ("hr_manager", "manager_of_one"):
            for status in ("approved", "rejected"):
                document = self.document(self.report)
                for label, decide in self.decisions(document):
                    with self.subTest(way=label, status=status, persona=persona):
                        Document.objects.filter(pk=document.pk).update(
                            status="requested"
                        )
                        decide(persona, status)
                        self.assertEqual(self.status(document), status)

    def test_a_superuser_approves_the_own_document_and_it_is_recorded(self):
        document = self.document(self.superuser)
        self.web("superuser", "document-approve", document.pk)
        self.assertEqual(self.status(document), "approved")
        self.assertEqual(
            LogEntry.objects.get_for_object(document)
            .filter(changes__has_key="Decision on the own request")
            .count(),
            1,
        )

    def test_a_status_is_one_of_the_two_decisions(self):
        document = self.document(self.report)
        for label, decide in self.decisions(document)[2:]:
            for status in ("anything", "requested", ""):
                with self.subTest(way=label, status=status):
                    response = decide("hr_manager", status or "%20")
                    self.assertGreaterEqual(response.status_code, 400)
                    self.assertEqual(self.status(document), "requested")

    def test_the_bulk_api_answers_without_ids(self):
        response = self.api(
            "hr_manager",
            "put",
            "document-bulk-approve-reject/",
            {"status": "approved"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])

    def test_a_page_request_does_not_approve(self):
        document = self.document(self.report)
        response = self.client_as("hr_manager").get(
            reverse("document-approve", args=[document.pk]), **self.HTMX
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.status(document), "requested")

    def test_the_same_decision_is_not_taken_twice(self):
        from horilla_documents import decisions

        document = self.document(self.report)
        first, second = (Document.objects.get(pk=document.pk) for _ in range(2))
        decisions.decide_document(self.hr_user, first, "approved")
        with self.assertRaises(decisions.DocumentDecisionRefused):
            decisions.decide_document(self.hr_user, second, "approved")
        decisions.decide_document(self.hr_user, second, "rejected", "Wrong page")
        self.assertEqual(self.status(document), "rejected")


class ApiBodyCase(DocumentCase):
    def body(self, employee, **extra):
        return {
            "title": "Identity card",
            "employee_id": employee.pk,
            "document_request_id": self.request_row.pk,
            "document": self.upload(),
            **extra,
        }

    def multipart(self, body):
        from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart

        return encode_multipart(BOUNDARY, body), {"content_type": MULTIPART_CONTENT}

    def send(self, persona, method, path, body):
        if method == "post":
            return self.api(persona, method, path, body, format=None)
        data, kwargs = self.multipart(body)
        return self.api(persona, method, path, data, **kwargs)


class ApiWriteTests(ApiBodyCase):
    def test_the_own_document_is_not_saved_as_approved(self):
        self.request_row.employee_id.add(self.hr)
        response = self.send(
            "hr_manager", "post", "documents/", self.body(self.hr, status="approved")
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(
            Document.objects.get(pk=response.json()["id"]).status, "requested"
        )
        document = self.document(self.hr)
        self.send(
            "hr_manager",
            "put",
            f"documents/{document.pk}/",
            self.body(self.hr, status="approved"),
        )
        self.assertEqual(self.status(document), "requested")

    def test_the_permission_still_sets_the_status_of_others(self):
        document = self.document(self.report)
        self.send(
            "hr_manager",
            "put",
            f"documents/{document.pk}/",
            self.body(self.report, status="approved"),
        )
        self.assertEqual(self.status(document), "approved")

    def test_a_new_file_of_the_owner_waits_again(self):
        document = self.document(self.report, status="approved")
        response = self.send(
            "report", "put", f"documents/{document.pk}/", self.body(self.report)
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.status(document), "requested")


class EditedDocumentTests(ApiBodyCase):
    """What an edit does to a decision that was taken before it."""

    def row(self, document):
        return Document.objects.entire().get(pk=document.pk)

    def put(self, persona, document, employee, **values):
        body = {"title": "Identity card", "employee_id": employee.pk, **values}
        return self.api(persona, "put", f"documents/{document.pk}/", body)

    def test_the_link_to_the_request_is_kept(self):
        document = self.document(self.report)
        self.put("report", document, self.report, document_request_id=None)
        row = self.row(document)
        self.assertEqual(row.document_request_id, self.request_row)
        self.assertEqual(row.status, "requested")
        self.put(
            "report",
            document,
            self.report,
            document_request_id=self.request_row.pk,
        )
        self.assertEqual(self.status(document), "requested")

    def test_a_document_without_a_request_stays_without(self):
        for persona, employee in (
            ("report", self.report),
            ("hr_manager", self.hr),
        ):
            document = self.document(employee, status="approved", request=False)
            with self.subTest(persona=persona):
                self.put(
                    persona,
                    document,
                    employee,
                    document_request_id=self.request_row.pk,
                )
                self.assertIsNone(self.row(document).document_request_id)

    def test_a_document_moved_to_oneself_waits(self):
        document = self.document(self.colleague, status="approved")
        response = self.put(
            "hr_manager",
            document,
            self.hr,
            document_request_id=self.request_row.pk,
            status="approved",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.row(document).employee_id, self.hr)
        self.assertEqual(self.status(document), "requested")

    def test_new_dates_of_the_owner_wait_again(self):
        document = self.document(self.report, status="approved")
        self.put(
            "report",
            document,
            self.report,
            document_request_id=self.request_row.pk,
            expiry_date="2099-01-01",
        )
        self.assertEqual(self.status(document), "requested")

    def test_the_permission_edits_documents_of_others(self):
        document = self.document(self.report)
        response = self.put(
            "hr_manager",
            document,
            self.report,
            document_request_id=self.request_row.pk,
            status="approved",
            expiry_date="2099-01-01",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.status(document), "approved")
        self.put("hr_manager", document, self.report, document_request_id=None)
        self.assertIsNone(self.row(document).document_request_id)

    def test_the_upload_page_waits_for_a_new_file_only(self):
        document = self.document(self.report, status="approved")
        url = reverse("file-upload", args=[document.pk])
        client = self.client_as("report")
        client.post(url, {"notify_before": 1}, **self.HTMX)
        self.assertEqual(self.status(document), "approved")
        client.post(
            url, {"document": self.upload("new.pdf"), "notify_before": 1}, **self.HTMX
        )
        self.assertEqual(self.status(document), "requested")
        self.assertIn("new", self.row(document).document.name)

    def test_a_new_document_answers_a_request_made_to_the_employee_once(self):
        response = self.send("report", "post", "documents/", self.body(self.report))
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(Document.objects.filter(document__gt="").exists())
        self.request_row.employee_id.add(self.report)
        first = self.send("report", "post", "documents/", self.body(self.report))
        self.assertEqual(first.status_code, 201, first.content)
        second = self.send("report", "post", "documents/", self.body(self.report))
        self.assertEqual(second.status_code, 400, second.content)


class UploadTests(DocumentCase):
    def create(self, persona, employee, **data):
        return self.client_as(persona).post(
            reverse("document-create", args=[employee.pk]),
            {
                "title": "Certificate",
                "employee_id": employee.pk,
                "document": self.upload(),
                "notify_before": 1,
                **data,
            },
            **self.HTMX,
        )

    def test_a_digital_asset_needs_the_asset_permission(self):
        from asset.models import Asset

        self.create("report", self.report, is_digital_asset="on")
        saved = Document.objects.get(title="Certificate")
        self.assertFalse(saved.is_digital_asset)
        self.assertFalse(Asset.objects.exists())
        token_body = {
            "title": "Certificate two",
            "employee_id": self.report.pk,
            "is_digital_asset": True,
        }
        self.api("report", "post", "documents/", token_body)
        self.assertFalse(Asset.objects.exists())

    def test_the_asset_permission_registers_one_asset(self):
        from django.contrib.auth.models import Permission

        from asset.models import Asset

        self.hr_user.user_permissions.add(Permission.objects.get(codename="add_asset"))
        self.create("hr_manager", self.report, is_digital_asset="on")
        saved = Document.objects.get(title="Certificate")
        self.assertTrue(saved.is_digital_asset)
        self.assertEqual(Asset.objects.count(), 1)
        saved.title = "Certificate of 2026"
        saved.save()
        self.assertEqual(Asset.objects.count(), 1)

    def test_only_known_file_types_are_uploaded(self):
        for name, stored in (
            ("page.xhtml", False),
            ("page.shtml", False),
            ("page.svgz", False),
            ("noextension", False),
            ("letter.pdf", True),
            ("photo.JPG", True),
            ("archive.zip", True),
        ):
            for way in ("page", "api"):
                with self.subTest(name=name, way=way):
                    Document.objects.all().delete()
                    if way == "page":
                        self.create("report", self.report, document=self.upload(name))
                    else:
                        with mock.patch("notifications.signals.notify.send"):
                            token = RefreshToken.for_user(
                                self.users["report"]
                            ).access_token
                            self.client_as(None).post(
                                API + "documents/",
                                {
                                    "title": "Certificate",
                                    "employee_id": self.report.pk,
                                    "document": self.upload(name),
                                },
                                HTTP_AUTHORIZATION=f"Bearer {token}",
                            )
                    self.assertEqual(Document.objects.exists(), stored)
