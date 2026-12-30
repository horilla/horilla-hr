"""The API: files follow the rules of the pages, and exports, imports and bulk actions have a limit of their own."""

import tempfile
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle
from rest_framework_simplejwt.tokens import AccessToken

from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase
from horilla_documents.models import Document, DocumentRequest
from recruitment.models import CandidateDocument, CandidateDocumentRequest, Stage

DOCUMENTS = "/api/employee/documents/"
CANDIDATE = "/api/recruitment/candidate-document/"


def upload(name="contract.pdf", size=20):
    return SimpleUploadedFile(name, b"%PDF-" + b"a" * size)


class ApiCase(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        storage = Document._meta.get_field("document").storage
        moved = patch.multiple(storage, location=folder.name, base_location=folder.name)
        moved.start()
        self.addCleanup(moved.stop)

    def api(self, persona):
        client = APIClient(raise_request_exception=False)
        token = AccessToken.for_user(self.users[persona])
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return client


class EmployeeDocumentTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.wanted = DocumentRequest.objects.create(
            title="Contract", format="pdf", max_size=1
        )
        self.wanted.employee_id.add(self.report)

    def send(self, file, persona="superuser", title="Contract", **values):
        data = {"title": title, "employee_id": self.report.pk, "document": file}
        data["document_request_id"] = self.wanted.pk
        return self.api(persona).post(DOCUMENTS, {**data, **values}, format="multipart")

    def test_a_file_the_request_asks_for_is_stored(self):
        self.assertEqual(self.send(upload()).status_code, 201)

    def test_another_format_is_refused(self):
        response = self.send(upload("contract.png"))
        self.assertEqual(response.status_code, 400)
        self.assertIn("pdf", str(response.json()["document"]))
        self.assertFalse(Document.objects.filter(document__gt="").exists())

    def test_a_file_above_the_size_of_the_request_is_refused(self):
        response = self.send(upload(size=1024 * 1024 + 1))
        self.assertEqual(response.status_code, 400)
        self.assertIn("document", response.json())
        self.assertFalse(Document.objects.filter(document__gt="").exists())

    def test_a_title_has_three_characters(self):
        response = self.send(upload(), title="ab")
        self.assertEqual(response.status_code, 400)
        self.assertIn("title", response.json())

    def test_a_document_without_a_request_has_the_general_size_limit(self):
        self.wanted.max_size = 5
        self.wanted.save()
        with override_settings(HORILLA_MAX_UPLOAD_MB=1):
            for request in (self.wanted.pk, ""):
                response = self.send(
                    upload(size=1024 * 1024 + 1), document_request_id=request
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("too large", str(response.json()["document"]))
            response = self.send(upload("photo.png"), document_request_id="")
            self.assertEqual(response.status_code, 201)

    def test_the_owner_changes_the_file_by_the_rule_of_the_stored_request(self):
        document = Document.objects.create(
            title="Contract", employee_id=self.report, document_request_id=self.wanted
        )

        def change(file):
            data = {"title": "Contract", "employee_id": self.report.pk}
            data["document"] = file
            # Without naming the request: the stored one stays.
            return self.api("report").put(
                f"{DOCUMENTS}{document.pk}/", data, format="multipart"
            )

        self.assertEqual(change(upload("contract.png")).status_code, 400)
        document.refresh_from_db()
        self.assertFalse(document.document)
        self.assertEqual(change(upload()).status_code, 200)
        document.refresh_from_db()
        self.assertTrue(document.document)


class CandidateDocumentTests(ApiCase):
    def setUp(self):
        super().setUp()
        recruitment = make_recruitment(company=self.employee.get_company())
        self.candidate = make_candidate(
            recruitment=recruitment,
            email="cand@example.com",
            stage=Stage.objects.filter(recruitment_id=recruitment).first(),
        )
        self.wanted = CandidateDocumentRequest.objects.create(
            title="Passport", format="pdf", max_size=1
        )

    def send(self, file, **values):
        data = {"title": "Passport", "document": file}
        data["candidate_id_write"] = self.candidate.pk
        data["document_request_id_write"] = self.wanted.pk
        return self.api("superuser").post(
            CANDIDATE, {**data, **values}, format="multipart"
        )

    def test_the_rules_of_the_request_hold(self):
        for refused in (upload("passport.png"), upload(size=1024 * 1024 + 1)):
            response = self.send(refused)
            self.assertEqual(response.status_code, 400)
            self.assertIn("error", response.json())
        self.assertFalse(CandidateDocument.objects.exists())
        self.assertEqual(self.send(upload()).status_code, 201)
        document = CandidateDocument.objects.get()
        change = self.api("superuser").put
        address = f"{CANDIDATE}{document.pk}/"
        response = change(address, {"document": upload("a.png")}, format="multipart")
        self.assertEqual(response.status_code, 400)
        response = change(address, {"title": "Passport 2"}, format="multipart")
        self.assertEqual(response.status_code, 200)

    def test_only_document_types_are_stored(self):
        self.wanted.format = "any"
        self.wanted.save()
        self.assertEqual(self.send(upload("page.html")).status_code, 400)
        self.assertEqual(self.send(upload("scan.png")).status_code, 201)


class BulkLimitTests(ApiCase):
    """A limit of two in a minute stands for the default."""

    EXPORT = "/api/employee/employee-work-info-export/"

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        rates = {**SimpleRateThrottle.THROTTLE_RATES, "bulk": "2/min"}
        limits = patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates)
        limits.start()
        self.addCleanup(limits.stop)

    def test_an_export_can_be_repeated_a_few_times(self):
        api = self.api("superuser")
        for _ in range(2):
            self.assertEqual(api.get(self.EXPORT).status_code, 200)
        self.assertEqual(api.get(self.EXPORT).status_code, 429)
        # Another person, and everything else of the same person, goes on.
        self.assertEqual(self.api("hr_manager").get(self.EXPORT).status_code, 200)
        for _ in range(4):
            self.assertEqual(api.get(DOCUMENTS).status_code, 200)

    def test_every_export_import_and_bulk_address_has_the_limit(self):
        base, employee = "/api/base/", "/api/employee/"
        addresses = [
            ("get", f"{employee}employee-work-info-export/"),
            ("get", f"{employee}employee-work-info-import/"),
            ("put", f"{employee}employee-bulk-update/"),
            ("put", f"{employee}document-bulk-approve-reject/"),
            ("post", f"{employee}employee-bulk- archive/True/"),
            ("get", f"{base}shift-request-export"),
            ("post", f"{base}shift-request-bulk-approve"),
            ("post", f"{base}shift-request-bulk-cancel"),
            ("delete", f"{base}shift-request-bulk-delete"),
            ("get", f"{base}work-type-request-export"),
            ("get", f"{base}rotating-shift-assign-export"),
            ("put", f"{base}rotating-shift-assign-bulk-archive/True"),
            ("delete", f"{base}rotating-shift-assign-bulk-delete"),
            ("put", "/api/leave/request-bulk-action/"),
            ("post", "/api/payroll/payslip-send-mail/"),
        ]
        api = self.api("superuser")
        for _ in range(2):
            api.get(self.EXPORT)
        for method, address in addresses:
            with self.subTest(address=address):
                self.assertEqual(getattr(api, method)(address).status_code, 429)
