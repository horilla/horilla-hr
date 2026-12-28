"""Helpdesk: one rule for changing a ticket, one for its comments and files, on the web and in the API."""

from __future__ import annotations

import shutil
import tempfile
from unittest import mock

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_records_and_api import api_client

API = "/api/v1/helpdesk/"


class TicketCase(SecurityProofCase):
    """A ticket of ``report`` for the department of ``payroll``, assigned to ``colleague``.

    ``manager_of_one`` is the reporting manager of the owner and ``payroll_manager``
    manages the department the ticket is raised on.
    """

    def setUp(self):
        super().setUp()
        for thread in (
            "TicketSendThread",
            "AddAssigneeThread",
            "RemoveAssigneeThread",
        ):
            mail = mock.patch(f"helpdesk.views.{thread}")
            mail.start()
            self.addCleanup(mail.stop)
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)
        from base.models import Department, Tags
        from helpdesk.models import DepartmentManager, Ticket, TicketType

        self.department = Department.objects.create(department="Printing")
        DepartmentManager.objects.create(
            manager=self.payroll, department=self.department
        )
        self.kind = TicketType.objects.create(
            title="Repair", type="service_request", prefix="REP"
        )
        self.ticket = Ticket.objects.create(
            title="Paper jam",
            employee_id=self.report,
            ticket_type=self.kind,
            description="Third floor",
            assigning_type="department",
            raised_on=str(self.department.pk),
        )
        self.ticket.assigned_to.add(self.colleague)
        self.tag = Tags.objects.create(title="Hardware", color="#112233")
        self.other_tag = Tags.objects.create(title="Urgent", color="#332211")

    # helpers
    def grant(self, user, *codenames):
        user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))

    def post(self, persona, name, data=None, **kwargs):
        return self.client_as(persona).post(
            reverse(name, kwargs=kwargs), data or {}, **self.HTMX
        )

    def comment(self, author, ticket=None, text="First look"):
        from helpdesk.models import Comment

        return Comment.objects.create(
            ticket=ticket or self.ticket, employee_id=author, comment=text
        )

    def attachment(self, user, ticket=None, comment=None):
        from helpdesk.models import Attachment

        item = Attachment.objects.create(
            file=SimpleUploadedFile("photo.png", b"abc"), ticket=ticket, comment=comment
        )
        Attachment.objects.filter(pk=item.pk).update(created_by=user)
        return item

    def exists(self, obj):
        return type(obj).objects.filter(pk=obj.pk).exists()


class ChangeTicketTests(TicketCase):
    def set_tags(self, persona):
        self.ticket.tags.set([self.tag])
        self.post(
            persona,
            "ticket-change-tag",
            {"ticketId": self.ticket.pk, "selectedValues[]": [self.other_tag.pk]},
        )
        return list(self.ticket.tags.all()) == [self.other_tag]

    def drop_tag(self, persona):
        self.ticket.tags.set([self.tag])
        self.post(
            persona,
            "remove-tag",
            {"ticket_id": self.ticket.pk, "tag_id": self.tag.pk},
        )
        return not self.ticket.tags.exists()

    def set_status(self, route):
        def change(persona):
            type(self.ticket).objects.filter(pk=self.ticket.pk).update(status="new")
            self.post(
                persona, route, {"status": "in_progress"}, ticket_id=self.ticket.pk
            )
            self.ticket.refresh_from_db()
            return self.ticket.status == "in_progress"

        return change

    def actions(self):
        return {
            "set tags": self.set_tags,
            "remove tag": self.drop_tag,
            "status, detail page": self.set_status("change-ticket-status"),
            "status, list": self.set_status("ticket-status-change"),
        }

    def test_others_cannot_change_the_ticket(self):
        self.grant(self.employee_user, "view_ticket")
        for label, action in self.actions().items():
            for persona in ("employee", "manager_of_one"):
                with self.subTest(action=label, persona=persona):
                    self.assertFalse(action(persona))

    def test_people_of_the_ticket_can_change_it(self):
        for label, action in self.actions().items():
            for persona in ("report", "colleague", "payroll_manager", "hr_manager"):
                # The person who raised it only resolves or cancels it.
                if persona == "report" and label.startswith("status"):
                    continue
                with self.subTest(action=label, persona=persona):
                    self.assertTrue(action(persona))

    def test_unknown_status_is_refused(self):
        for route in ("change-ticket-status", "ticket-status-change"):
            with self.subTest(route=route):
                self.post(
                    "report", route, {"status": "made-up"}, ticket_id=self.ticket.pk
                )
                self.ticket.refresh_from_db()
                self.assertEqual(self.ticket.status, "new")

    def test_new_tag_entry_does_not_empty_the_tags(self):
        self.ticket.tags.set([self.tag])
        self.post(
            "report",
            "ticket-change-tag",
            {
                "ticketId": self.ticket.pk,
                "selectedValues[]": [self.tag.pk, "create_new_tag"],
            },
        )
        self.assertEqual(list(self.ticket.tags.all()), [self.tag])

    def test_tag_field_is_shown_to_the_assignee(self):
        response = self.client_as("colleague").get(
            reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk})
        )
        self.assertContains(response, 'name="tags"')

    def test_ticket_is_deleted_by_its_owner_or_with_the_permission(self):
        for persona in ("employee", "manager_of_one", "colleague"):
            with self.subTest(persona=persona):
                self.post(persona, "ticket-delete", ticket_id=self.ticket.pk)
                self.assertTrue(self.exists(self.ticket))
        self.post("report", "ticket-delete", ticket_id=self.ticket.pk)
        self.assertFalse(self.exists(self.ticket))

    def test_ticket_is_deleted_with_the_permission(self):
        self.post("hr_manager", "ticket-delete", ticket_id=self.ticket.pk)
        self.assertFalse(self.exists(self.ticket))

    def test_page_works_when_the_department_is_gone(self):
        type(self.ticket).objects.filter(pk=self.ticket.pk).update(raised_on="99999")
        response = self.client_as("report").get(
            reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk})
        )
        self.assertContains(response, "Paper jam")

    def test_claim_request_is_decided_by_the_department_or_the_permission(self):
        from helpdesk.models import ClaimRequest

        claim = ClaimRequest.objects.create(
            ticket_id=self.ticket, employee_id=self.employee
        )
        # The claimant and their manager do not decide on it.
        for persona in ("employee", "report", "manager_of_one"):
            with self.subTest(persona=persona):
                self.post(
                    persona,
                    "approve-claim-request",
                    {"approve": "True"},
                    req_id=claim.pk,
                )
                self.assertNotIn(self.employee, self.ticket.assigned_to.all())
        self.post(
            "payroll_manager",
            "approve-claim-request",
            {"approve": "True"},
            req_id=claim.pk,
        )
        self.assertIn(self.employee, self.ticket.assigned_to.all())


class RaisedOnTests(TicketCase):
    def raise_on(self, kind, value, persona="report"):
        self.post(
            persona,
            "ticket-change-raised-on",
            {"assigning_type": kind, "raised_on": value},
            ticket_id=self.ticket.pk,
        )
        self.ticket.refresh_from_db()
        return self.ticket.assigning_type, str(self.ticket.raised_on).strip()

    def test_target_must_exist(self):
        before = ("department", str(self.department.pk))
        for kind, value in (
            ("department", "99999"),
            ("department", "abc"),
            ("job_position", "99999"),
            ("individual", "99999"),
        ):
            with self.subTest(kind=kind, value=value):
                self.assertEqual(self.raise_on(kind, value), before)

    def test_existing_target_is_saved(self):
        from base.models import JobPosition

        JobPosition.objects.create(job_position="Clerk", department_id=self.department)
        position = JobPosition.objects.create(
            job_position="Printer", department_id=self.department
        )
        # The list on the page puts a space in front of the id.
        self.assertEqual(
            self.raise_on("job_position", f" {position.pk}"),
            ("job_position", str(position.pk)),
        )
        self.assertEqual(self.ticket.raised_on, str(position.pk))

    def test_new_ticket_target_must_exist(self):
        from helpdesk.models import Ticket

        body = {
            "title": "Broken chair",
            "ticket_type_id": self.kind.pk,
            "description": "Leg",
            "priority": "low",
            "assigning_type": "department",
            "raised_on": "99999",
        }
        client = api_client(self.users["employee"])
        response = client.post(API + "ticket/", body, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertFalse(Ticket.objects.filter(title="Broken chair").exists())
        body["raised_on"] = str(self.department.pk)
        response = client.post(API + "ticket/", body, format="json")
        self.assertEqual(response.status_code, 201, response.content)


class CommentTests(TicketCase):
    def edit(self, persona, comment):
        self.client_as(persona).post(
            reverse("comment-edit") + f"?comment_id={comment.pk}",
            {"new_comment": "Rewritten"},
            **self.HTMX,
        )
        comment.refresh_from_db()
        return comment.comment == "Rewritten"

    def edit_api(self, persona, comment):
        api_client(self.users[persona]).put(
            f"{API}comment/{comment.pk}/", {"comment": "Rewritten"}, format="json"
        )
        comment.refresh_from_db()
        return comment.comment == "Rewritten"

    def delete(self, persona, comment):
        self.post(persona, "comment-delete", comment_id=comment.pk)
        return not self.exists(comment)

    def delete_api(self, persona, comment):
        api_client(self.users[persona]).delete(f"{API}comment/{comment.pk}/")
        return not self.exists(comment)

    def test_only_the_author_or_the_permission_changes_a_comment(self):
        for action in (self.edit, self.edit_api, self.delete, self.delete_api):
            for persona, author, allowed in (
                ("report", self.colleague, False),
                ("payroll_manager", self.colleague, False),
                ("manager_of_one", self.report, False),
                ("colleague", self.report, False),
                ("employee", self.report, False),
                ("colleague", self.colleague, True),
                ("report", self.report, True),
                ("hr_manager", self.report, True),
            ):
                with self.subTest(
                    action=action.__name__, persona=persona, author=str(author)
                ):
                    self.assertEqual(action(persona, self.comment(author)), allowed)

    def test_buttons_follow_the_rule(self):
        comment = self.comment(self.colleague)
        delete_url = reverse("comment-delete", kwargs={"comment_id": comment.pk})
        for persona, shown in (("colleague", True), ("payroll_manager", False)):
            with self.subTest(persona=persona):
                body = (
                    self.client_as(persona)
                    .get(reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk}))
                    .content.decode()
                )
                self.assertIn("First look", body)
                self.assertEqual(delete_url in body, shown)
                self.assertEqual('toggleCommentEdit(this)"' in body, shown)


class AttachmentTests(TicketCase):
    def delete(self, persona, item):
        self.post(persona, "delete-ticket-document", doc_id=item.pk)
        return not self.exists(item)

    def delete_api(self, persona, item):
        api_client(self.users[persona]).delete(f"{API}attachment/{item.pk}/")
        return not self.exists(item)

    def test_a_file_is_deleted_by_who_added_it_or_with_the_permission(self):
        for action in (self.delete, self.delete_api):
            for persona, user, allowed in (
                ("colleague", self.report_user, False),
                ("manager_of_one", self.report_user, False),
                ("payroll_manager", self.report_user, False),
                ("employee", self.report_user, False),
                ("report", None, False),
                ("report", self.report_user, True),
                ("hr_manager", self.report_user, True),
            ):
                with self.subTest(
                    action=action.__name__, persona=persona, added_by=str(user)
                ):
                    item = self.attachment(user, ticket=self.ticket)
                    self.assertEqual(action(persona, item), allowed)

    def test_a_file_of_a_comment_follows_the_author_of_the_comment(self):
        for action in (self.delete, self.delete_api):
            for persona, allowed in (
                ("report", False),
                ("payroll_manager", False),
                ("colleague", True),
                ("hr_manager", True),
            ):
                with self.subTest(action=action.__name__, persona=persona):
                    item = self.attachment(
                        self.report_user,
                        ticket=self.ticket,
                        comment=self.comment(self.colleague),
                    )
                    self.assertEqual(action(persona, item), allowed)

    def test_delete_cross_follows_the_rule(self):
        item = self.attachment(self.report_user, ticket=self.ticket)
        of_comment = self.attachment(
            self.colleague_user, comment=self.comment(self.colleague)
        )
        for persona, own, foreign in (
            ("report", item, of_comment),
            ("colleague", of_comment, item),
        ):
            with self.subTest(persona=persona):
                body = (
                    self.client_as(persona)
                    .get(reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk}))
                    .content.decode()
                )
                url = lambda one: reverse(
                    "delete-ticket-document", kwargs={"doc_id": one.pk}
                )
                self.assertIn(url(own), body)
                self.assertNotIn(url(foreign), body)

    def upload(self, persona, path, **extra):
        return api_client(self.users[persona]).post(
            API + path,
            {"file": SimpleUploadedFile("photo.png", b"abc"), **extra},
            format="multipart",
        )

    def test_every_parent_named_in_the_upload_is_checked(self):
        from helpdesk.models import Attachment, Ticket

        foreign = Ticket.objects.create(
            title="Salary question",
            employee_id=self.hr,
            ticket_type=self.kind,
            description="x",
            assigning_type="individual",
            raised_on=str(self.hr.pk),
        )
        foreign_comment = self.comment(self.hr, ticket=foreign)
        own_comment = self.comment(self.report)
        colleague_comment = self.comment(self.colleague)
        path = f"ticket/{self.ticket.pk}/attachment/"
        for label, target, extra in (
            ("comment of another ticket", path, {"comment_id": foreign_comment.pk}),
            ("comment of somebody else", path, {"comment_id": colleague_comment.pk}),
            ("foreign ticket", f"ticket/{foreign.pk}/attachment/", {}),
        ):
            with self.subTest(label):
                response = self.upload("report", target, **extra)
                self.assertIn(response.status_code, (400, 403), response.content)
        self.assertFalse(Attachment.objects.exists())
        for target, extra in (
            (path, {}),
            (f"comment/{own_comment.pk}/attachment/", {}),
            # The address decides, a ticket in the body does not count.
            (f"comment/{own_comment.pk}/attachment/", {"ticket_id": foreign.pk}),
        ):
            with self.subTest("own", target=target, extra=extra):
                response = self.upload("report", target, **extra)
                self.assertEqual(response.status_code, 201, response.content)
        self.assertFalse(foreign.ticket_attachment.exists())


class ClaimAndManagerApiTests(TicketCase):
    def claim(self, persona, **extra):
        return api_client(self.users[persona]).post(
            API + "claim-request/",
            {"ticket_id_write": self.ticket.pk, **extra},
            format="json",
        )

    def test_a_ticket_not_offered_to_the_person_cannot_be_claimed(self):
        from helpdesk.models import ClaimRequest

        response = self.claim("employee")
        self.assertEqual(response.status_code, 403, response.content)
        self.assertNotIn("Paper jam", response.content.decode())
        self.assertFalse(ClaimRequest.objects.exists())

    def test_people_of_the_department_can_claim(self):
        from employee.models import EmployeeWorkInformation
        from helpdesk.models import ClaimRequest

        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            department_id=self.department
        )
        response = self.claim("employee", is_rejected=True, is_approved=True)
        self.assertEqual(response.status_code, 201, response.content)
        claim = ClaimRequest.objects.get()
        self.assertFalse(claim.is_rejected)
        self.assertFalse(claim.is_approved)

    def test_department_managers_are_listed_with_the_permission(self):
        from helpdesk.models import DepartmentManager

        pk = DepartmentManager.objects.get().pk
        for path in ("department-manager/", f"department-manager/{pk}/"):
            with self.subTest(path=path):
                response = api_client(self.users["employee"]).get(API + path)
                self.assertIn(response.status_code, (401, 403), response.content)
                response = api_client(self.users["hr_manager"]).get(API + path)
                self.assertEqual(response.status_code, 200, response.content)
