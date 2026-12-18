"""The mobile app's ticketing: the form's choices, raising a ticket, reading it back and commenting."""

import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from base.models import Department, JobPosition
from helpdesk.models import Attachment, Comment, DepartmentManager, Ticket, TicketType
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_user
from notifications.models import Notification

BASE = "/api/v1/helpdesk/"


class HelpdeskTestBase(TestCase):
    """A company with two employees, a ticket type and a department."""

    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Helpdesk Co")
        self.user = make_user("ticket_user")
        self.employee = make_employee(
            company=self.company, email="ticket@test.horilla", user=self.user
        )
        self.other_user = make_user("ticket_other")
        self.other = make_employee(
            company=self.company, email="other@test.horilla", user=self.other_user
        )
        self.type = TicketType.objects.create(
            title="Laptop Issue", type="service_request", prefix="LAP"
        )
        self.department = Department.objects.create(department="IT Support")
        self.position = JobPosition.objects.create(
            job_position="Support Engineer", department_id=self.department
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def payload(self, **extra):
        data = {
            "title": "Screen Flickers",
            "ticket_type_id": self.type.id,
            "description": "It flickers when charging.",
            "priority": "medium",
            "assigning_type": "department",
            "raised_on": str(self.department.id),
        }
        data.update(extra)
        return data


class MobileHelpdeskTests(HelpdeskTestBase):
    def test_options_need_a_login(self):
        self.assertEqual(APIClient().get(BASE + "ticket-options/").status_code, 401)

    def test_options_list_the_form_choices_for_a_plain_employee(self):
        response = self.client.get(BASE + "ticket-options/")
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual([t["title"] for t in body["ticket_types"]], ["Laptop Issue"])
        self.assertEqual(body["ticket_types"][0]["prefix"], "LAP")
        self.assertIn("IT Support", [d["name"] for d in body["departments"]])
        self.assertIn("Support Engineer", [j["name"] for j in body["job_positions"]])
        self.assertEqual(
            [p["value"] for p in body["priorities"]], ["low", "medium", "high"]
        )
        self.assertIn("in_progress", [s["value"] for s in body["statuses"]])

    def test_employee_raises_a_ticket_in_their_own_name(self):
        response = self.client.post(BASE + "ticket/", self.payload(), format="json")
        self.assertEqual(response.status_code, 201, response.content)
        ticket = Ticket.objects.get()
        self.assertEqual(ticket.employee_id, self.employee)
        self.assertEqual(ticket.status, "new")
        self.assertEqual(response.json()["raised_on_display"], "IT Support")

    def test_employee_cannot_raise_a_ticket_for_someone_else(self):
        data = self.payload(employee_id_write=self.other.id)
        self.client.post(BASE + "ticket/", data, format="json")
        self.assertEqual(Ticket.objects.get().employee_id, self.employee)

    def test_list_and_detail_show_only_own_tickets(self):
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        other_client = APIClient()
        other_client.force_authenticate(user=self.other_user)
        self.assertEqual(other_client.get(BASE + "ticket/").json()["count"], 0)
        ticket = Ticket.objects.get()
        self.assertEqual(
            other_client.get(f"{BASE}ticket/{ticket.id}/").status_code, 403
        )
        mine = self.client.get(BASE + "ticket/").json()
        self.assertEqual(mine["count"], 1)
        self.assertEqual(mine["results"][0]["title"], "Screen Flickers")

    def test_detail_comes_back_with_its_type(self):
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        ticket = Ticket.objects.get()
        response = self.client.get(f"{BASE}ticket/{ticket.id}/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["ticket_type"]["prefix"], "LAP")

    def test_owner_comments_and_reads_the_thread(self):
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        ticket = Ticket.objects.get()
        posted = self.client.post(
            f"{BASE}ticket/{ticket.id}/comment/",
            {"comment": "Any update?"},
            format="json",
        )
        self.assertEqual(posted.status_code, 201, posted.content)
        thread = self.client.get(f"{BASE}ticket/{ticket.id}/comment/").json()
        self.assertEqual([c["comment"] for c in thread["results"]], ["Any update?"])
        self.assertEqual(Comment.objects.get().employee_id, self.employee)

    def test_a_stranger_cannot_comment(self):
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        ticket = Ticket.objects.get()
        other_client = APIClient()
        other_client.force_authenticate(user=self.other_user)
        response = other_client.post(
            f"{BASE}ticket/{ticket.id}/comment/", {"comment": "Hi"}, format="json"
        )
        self.assertEqual(response.status_code, 403)


class MobileHelpdeskAttachmentTests(HelpdeskTestBase):
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.client.post(BASE + "ticket/", self.payload(), format="json")
        self.ticket = Ticket.objects.get()

    def upload(self, url, name="photo.png", content=b"abc", client=None):
        file = SimpleUploadedFile(name, content, content_type="image/png")
        return (client or self.client).post(url, {"file": file}, format="multipart")

    def test_file_is_attached_to_the_ticket_from_its_url(self):
        response = self.upload(f"{BASE}ticket/{self.ticket.id}/attachment/")
        self.assertEqual(response.status_code, 201, response.content)
        attachment = Attachment.objects.get()
        self.assertEqual((attachment.ticket, attachment.format), (self.ticket, "image"))

    def test_ticket_detail_lists_its_attachments(self):
        self.upload(f"{BASE}ticket/{self.ticket.id}/attachment/")
        detail = self.client.get(f"{BASE}ticket/{self.ticket.id}/").json()
        self.assertEqual(len(detail["attachments"]), 1)
        self.assertIn("photo", detail["attachments"][0]["file"])

    def test_file_is_attached_to_a_comment_and_listed_with_it(self):
        comment = self.client.post(
            f"{BASE}ticket/{self.ticket.id}/comment/",
            {"comment": "See attached"},
            format="json",
        ).json()
        response = self.upload(
            f"{BASE}comment/{comment['id']}/attachment/", name="notes.pdf"
        )
        self.assertEqual(response.status_code, 201, response.content)
        thread = self.client.get(f"{BASE}ticket/{self.ticket.id}/comment/").json()[
            "results"
        ]
        self.assertEqual(len(thread[0]["attachments"]), 1)
        self.assertEqual(thread[0]["attachments"][0]["format"], "file")

    def test_a_stranger_cannot_attach_to_the_ticket(self):
        other_client = APIClient()
        other_client.force_authenticate(user=self.other_user)
        response = self.upload(
            f"{BASE}ticket/{self.ticket.id}/attachment/", client=other_client
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Attachment.objects.count(), 0)

    def test_a_file_over_ten_megabytes_is_refused(self):
        response = self.upload(
            f"{BASE}ticket/{self.ticket.id}/attachment/",
            content=b"x" * (10 * 1024 * 1024 + 1),
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Attachment.objects.count(), 0)

    def test_a_request_without_a_file_is_refused(self):
        response = self.client.post(
            f"{BASE}ticket/{self.ticket.id}/attachment/", {}, format="multipart"
        )
        self.assertEqual(response.status_code, 400)

    def test_the_ticket_owner_can_download_the_file_the_app_will_show(self):
        self.upload(f"{BASE}ticket/{self.ticket.id}/attachment/", content=b"hello")
        url = self.client.get(f"{BASE}ticket/{self.ticket.id}/").json()["attachments"][
            0
        ]["file"]
        # The media route is a plain Django view, so it sees the bearer token, not the test client's forced login.
        token = RefreshToken.for_user(self.user).access_token
        response = APIClient().get(url, HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"hello")


class ManagedTicketBase(HelpdeskTestBase):
    """A department manager with every permission, and a helper that raises a ticket to the department."""

    def setUp(self):
        super().setUp()
        self.manager_user = make_user("ticket_manager", is_superuser=True)
        self.manager = make_employee(
            company=self.company, email="manager@test.horilla", user=self.manager_user
        )
        DepartmentManager.objects.create(
            department=self.department, manager=self.manager
        )
        self.manager_client = APIClient()
        self.manager_client.force_authenticate(user=self.manager_user)

    def raise_ticket(self):
        data = {
            "title": "Screen Flickers",
            "ticket_type_id": self.type.id,
            "description": "It flickers.",
            "priority": "low",
            "assigning_type": "department",
            "raised_on": str(self.department.id),
        }
        response = self.client.post(BASE + "ticket/", data, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        return Ticket.objects.get()


class MobileHelpdeskNotificationTests(ManagedTicketBase):
    def test_raising_a_ticket_tells_the_department_manager_and_not_the_owner(self):
        ticket = self.raise_ticket()
        tells = Notification.objects.filter(recipient=self.manager_user)
        self.assertEqual(tells.count(), 1)
        self.assertIn("Raised A New Ticket", tells.get().verb)
        self.assertEqual(
            tells.get().data["redirect"], f"/helpdesk/ticket-detail/{ticket.id}/"
        )
        self.assertFalse(Notification.objects.filter(recipient=self.user).exists())

    def test_a_reply_from_the_manager_tells_the_owner(self):
        ticket = self.raise_ticket()
        self.manager_client.post(
            f"{BASE}ticket/{ticket.id}/comment/", {"comment": "On it"}, format="json"
        )
        tells = Notification.objects.filter(recipient=self.user)
        self.assertEqual(tells.count(), 1)
        self.assertIn("Replied On Ticket", tells.get().verb)
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.manager_user, verb__contains="Replied"
            ).exists()
        )

    def test_a_reply_from_the_owner_tells_the_manager(self):
        ticket = self.raise_ticket()
        Notification.objects.all().delete()
        self.client.post(
            f"{BASE}ticket/{ticket.id}/comment/",
            {"comment": "Any news?"},
            format="json",
        )
        self.assertEqual(
            Notification.objects.filter(recipient=self.manager_user).count(), 1
        )

    def test_changing_the_status_tells_the_owner_once_and_only_on_a_change(self):
        ticket = self.raise_ticket()
        url = f"{BASE}ticket/{ticket.id}/status/"
        self.manager_client.put(url, {"status": "in_progress"}, format="json")
        tells = Notification.objects.filter(recipient=self.user)
        self.assertEqual(tells.count(), 1)
        self.assertIn("In Progress", tells.get().data["verb_params"]["status"])
        self.manager_client.put(url, {"status": "in_progress"}, format="json")
        self.assertEqual(Notification.objects.filter(recipient=self.user).count(), 1)

    def test_a_ticket_with_nobody_to_tell_still_saves(self):
        DepartmentManager.objects.all().delete()
        self.raise_ticket()
        self.assertEqual(Notification.objects.count(), 0)


class MobileResolveAndCloseTests(ManagedTicketBase):
    """Who may resolve or close a ticket from the app, and what the detail says they may do."""

    def url(self, ticket):
        return f"{BASE}ticket/{ticket.id}/status/"

    def test_the_owner_may_resolve_or_close_their_own_open_ticket(self):
        ticket = self.raise_ticket()
        detail = self.client.get(f"{BASE}ticket/{ticket.id}/").json()
        self.assertEqual(sorted(detail["allowed_statuses"]), ["canceled", "resolved"])
        self.assertEqual(
            self.client.put(
                self.url(ticket), {"status": "resolved"}, format="json"
            ).status_code,
            200,
        )
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "resolved")
        self.assertIsNotNone(ticket.resolved_date)

    def test_the_owner_cannot_move_it_anywhere_else_or_reopen_it(self):
        ticket = self.raise_ticket()
        self.assertEqual(
            self.client.put(
                self.url(ticket), {"status": "on_hold"}, format="json"
            ).status_code,
            403,
        )
        self.client.put(self.url(ticket), {"status": "canceled"}, format="json")
        self.assertEqual(
            self.client.put(
                self.url(ticket), {"status": "new"}, format="json"
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(f"{BASE}ticket/{ticket.id}/").json()["allowed_statuses"], []
        )

    def test_someone_unrelated_cannot_change_it(self):
        ticket = self.raise_ticket()
        other = APIClient()
        other.force_authenticate(user=self.other_user)
        self.assertEqual(
            other.put(
                self.url(ticket), {"status": "canceled"}, format="json"
            ).status_code,
            403,
        )

    def test_an_assignee_may_resolve_it(self):
        ticket = self.raise_ticket()
        ticket.assigned_to.add(self.other)
        other = APIClient()
        other.force_authenticate(user=self.other_user)
        self.assertEqual(
            other.put(
                self.url(ticket), {"status": "resolved"}, format="json"
            ).status_code,
            200,
        )

    def test_staff_with_the_change_permission_may_use_any_status(self):
        ticket = self.raise_ticket()
        detail = self.manager_client.get(f"{BASE}ticket/{ticket.id}/").json()
        self.assertIn("on_hold", detail["allowed_statuses"])
        self.assertNotIn("new", detail["allowed_statuses"])
        self.assertEqual(
            self.manager_client.put(
                self.url(ticket), {"status": "on_hold"}, format="json"
            ).status_code,
            200,
        )


class TicketListCellTests(ManagedTicketBase):
    def test_a_ticket_with_nobody_assigned_shows_nothing_in_the_assigned_cell(self):
        ticket = self.raise_ticket()
        self.assertEqual(ticket.get_assigned_to(), "")
        ticket.assigned_to.add(self.other)
        self.assertEqual(ticket.get_assigned_to(), self.other.get_full_name())
