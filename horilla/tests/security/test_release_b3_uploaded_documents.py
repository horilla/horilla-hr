"""A document that an employee uploads without being asked waits for a decision."""

import json

from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.tests.security.test_release_b3_people_documents import API, DocumentCase
from horilla_documents.models import Document
from notifications.models import Notification


class UploadCase(DocumentCase):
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

    def create_by_api(self, persona, employee, **data):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return self.client_as(None).post(
            API + "documents/",
            {
                "title": "Certificate",
                "employee_id": employee.pk,
                "document": self.upload(),
                **data,
            },
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def uploaded(self):
        return Document.objects.entire().get(title="Certificate")

    def unasked(self, employee, status="requested"):
        return self.document(employee, status=status, request=False)


class NewUploadTests(UploadCase):
    def each_way(self):
        for name, create in (("page", self.create), ("api", self.create_by_api)):
            Document.objects.all().delete()
            yield name, create

    def test_an_own_upload_waits(self):
        for persona, employee in (
            ("report", self.report),
            ("hr_manager", self.hr),
            ("superuser", self.superuser),
        ):
            for way, create in self.each_way():
                with self.subTest(way=way, persona=persona):
                    create(persona, employee, status="approved")
                    self.assertEqual(self.uploaded().status, "requested")

    def test_an_upload_for_somebody_else_by_who_may_decide_is_approved(self):
        for persona in ("hr_manager", "manager_of_one", "superuser"):
            for way, create in self.each_way():
                with self.subTest(way=way, persona=persona):
                    create(persona, self.report)
                    self.assertEqual(self.uploaded().status, "approved")

    def test_the_manager_is_told_about_a_waiting_upload_only(self):
        manager = self.users["manager_of_one"]
        self.create("report", self.report)
        told = Notification.objects.filter(recipient=manager)
        self.assertEqual(told.count(), 1)
        page = self.client_as("manager_of_one").get(told.get().data["redirect"])
        self.assertEqual(page.status_code, 200)
        Document.objects.all().delete()
        self.create("hr_manager", self.report)
        self.assertEqual(told.count(), 1)


class DecisionTests(UploadCase):
    def test_it_is_approved_and_rejected_in_every_way(self):
        for persona in ("hr_manager", "manager_of_one"):
            for status in ("approved", "rejected"):
                document = self.unasked(self.report)
                for label, decide in self.decisions(document):
                    with self.subTest(way=label, status=status, persona=persona):
                        Document.objects.filter(pk=document.pk).update(
                            status="requested"
                        )
                        decide(persona, status)
                        self.assertEqual(self.status(document), status)

    def test_nobody_decides_on_the_own_one(self):
        for persona, employee in (("report", self.report), ("hr_manager", self.hr)):
            document = self.unasked(employee)
            for status in ("approved", "rejected"):
                for label, decide in self.decisions(document):
                    with self.subTest(way=label, status=status, persona=persona):
                        decide(persona, status)
                        self.assertEqual(self.status(document), "requested")


class ChangedUploadTests(UploadCase):
    def rename(self, persona, document, title):
        self.web(persona, "update-document-title", document.pk, title=title)
        document.refresh_from_db()
        self.assertEqual(document.title, title)

    def test_a_new_title_of_the_owner_waits_again(self):
        document = self.unasked(self.report, "approved")
        self.rename("report", document, "Identity card")
        self.assertEqual(self.status(document), "approved")
        self.rename("report", document, "Master degree")
        self.assertEqual(self.status(document), "requested")

    def test_a_new_title_does_not_change_other_decisions(self):
        document = self.unasked(self.report, "approved")
        self.rename("hr_manager", document, "Identity card, front")
        self.assertEqual(self.status(document), "approved")
        document = self.document(self.report, "approved")
        self.rename("report", document, "Identity card, back")
        self.assertEqual(self.status(document), "approved")
        for status in ("requested", "rejected"):
            document = self.unasked(self.report, status)
            self.rename("hr_manager", document, "Identity card, front")
            self.assertEqual(self.status(document), status)

    def test_a_new_file_waits_unless_the_uploader_may_decide(self):
        for persona, status in (("report", "requested"), ("hr_manager", "approved")):
            document = self.unasked(self.report, "approved")
            with self.subTest(persona=persona):
                self.client_as(persona).post(
                    reverse("file-upload", args=[document.pk]),
                    {"document": self.upload("new.pdf"), "notify_before": 1},
                    **self.HTMX,
                )
                document.refresh_from_db()
                self.assertIn("new", document.document.name)
                self.assertEqual(document.status, status)


class WaitingListTests(UploadCase):
    def groups(self, persona, **query):
        response = self.client_as(persona).get(
            reverse("document-request-filter-view"), query, **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        return response

    def rows(self, persona):
        response = self.client_as(persona).get(
            reverse("document-request-list"), {"without_request": 1}, **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        return {row.pk for row in response.context["queryset"]}

    def test_the_requests_page_shows_the_waiting_uploads(self):
        waiting = self.unasked(self.report)
        self.unasked(self.report, "approved")
        for persona in ("hr_manager", "manager_of_one"):
            with self.subTest(persona=persona):
                response = self.groups(persona)
                group = response.context["uploads_group"]
                self.assertEqual(json.loads(group.select_ids), [waiting.pk])
                self.assertContains(response, "without_request=1")
                self.assertContains(response, "Uploaded Without a Request")
                self.assertEqual(self.rows(persona), {waiting.pk})
        self.assertIsNone(
            self.groups("hr_manager", status="approved").context["uploads_group"]
        )
        self.assertIsNone(self.groups("colleague").context["uploads_group"])
        self.assertEqual(self.rows("colleague"), set())

    def test_no_group_without_waiting_uploads(self):
        self.unasked(self.report, "approved")
        response = self.groups("hr_manager")
        self.assertIsNone(response.context["uploads_group"])
        self.assertNotContains(response, "Uploaded Without a Request")

    def test_the_dashboard_counts_them(self):
        self.unasked(self.report)
        self.unasked(self.report, "approved")
        response = self.client_as("hr_manager").get(reverse("employee-dashboard-kpi"))
        self.assertEqual(response.json()["document_requests"], 1)

    def test_the_buttons_are_for_who_may_decide(self):
        document = self.unasked(self.report)
        approve = reverse("document-approve", args=[document.pk])
        file_page = ("view-file", [document.pk], {})
        profile = ("employee-document-tab-list", [self.report.pk], {})
        requests = ("document-request-list", [], {"without_request": 1})
        for persona, shown, pages in (
            ("hr_manager", True, (file_page, profile, requests)),
            ("manager_of_one", True, (file_page, requests)),
            ("report", False, (file_page, profile, requests)),
        ):
            for name, args, query in pages:
                with self.subTest(persona=persona, page=name):
                    response = self.client_as(persona).get(
                        reverse(name, args=args), query, **self.HTMX
                    )
                    self.assertContains(response, document.title)
                    self.assertEqual(approve in response.content.decode(), shown)


class OpenFileTests(UploadCase):
    def opens(self, persona, document):
        response = self.client_as(persona).get(
            reverse("view-file", args=[document.pk]), **self.HTMX
        )
        return "Identity card" in response.content.decode()

    def test_the_manager_opens_the_documents_of_the_reports_only(self):
        for document in (
            self.unasked(self.report),
            self.unasked(self.report, "approved"),
            self.document(self.report),
        ):
            with self.subTest(document=document.pk):
                self.assertTrue(self.opens("manager_of_one", document))
                self.assertTrue(self.opens("report", document))
                self.assertFalse(self.opens("colleague", document))
                self.assertFalse(self.opens("other_company_employee", document))
        for employee in (self.colleague, self.hr, self.other):
            with self.subTest(employee=str(employee)):
                self.assertFalse(self.opens("manager_of_one", self.unasked(employee)))

    def test_a_report_does_not_open_the_documents_of_the_manager(self):
        self.assertFalse(self.opens("report", self.unasked(self.manager)))

    def test_a_former_manager_does_not_open_them(self):
        document = self.unasked(self.report)
        work = self.report.employee_work_info
        type(work).objects.filter(pk=work.pk).update(reporting_manager_id=self.hr)
        self.assertFalse(self.opens("manager_of_one", document))
