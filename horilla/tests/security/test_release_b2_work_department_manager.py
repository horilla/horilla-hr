"""Helpdesk: only a current department manager works on the tickets of the department."""

from __future__ import annotations

from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from employee.models import EmployeeWorkInformation
from helpdesk.methods import ticket_audience
from helpdesk.models import Attachment, Comment, DepartmentManager
from helpdesk.threading import TicketSendThread
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.test_records_and_api import api_client
from horilla.tests.security.test_release_b2_work_helpdesk import API, TicketCase


class DepartmentManagerCase(TicketCase):
    """``payroll_manager`` manages the department the ticket was raised on."""

    def setUp(self):
        super().setUp()
        EmployeeWorkInformation.objects.filter(employee_id=self.payroll).update(
            department_id=self.department
        )
        self.row = DepartmentManager.objects.get(department=self.department)
        self.file = self.attachment(self.report_user, ticket=self.ticket)
        self.note = self.comment(self.report)

    def remove(self):
        self.post("hr_manager", "department-manager-delete", dep_id=self.row.pk)
        self.row.refresh_from_db()
        self.assertFalse(self.row.is_active)

    # what a department manager does with a ticket
    def opens(self):
        response = self.client_as("payroll_manager").get(
            reverse("ticket-detail", kwargs={"ticket_id": self.ticket.pk})
        )
        return "Third floor" in response.content.decode()

    def changes_status(self):
        type(self.ticket).objects.filter(pk=self.ticket.pk).update(status="new")
        self.post(
            "payroll_manager",
            "change-ticket-status",
            {"status": "in_progress"},
            ticket_id=self.ticket.pk,
        )
        self.ticket.refresh_from_db()
        return self.ticket.status == "in_progress"

    def changes_tags(self):
        self.ticket.tags.set([self.tag])
        self.post(
            "payroll_manager",
            "ticket-change-tag",
            {"ticketId": self.ticket.pk, "selectedValues[]": [self.other_tag.pk]},
        )
        return list(self.ticket.tags.all()) == [self.other_tag]

    def opens_file(self):
        response = self.client_as("payroll_manager").get(
            reverse("view-ticket-document", kwargs={"doc_id": self.file.pk}),
            **self.HTMX,
        )
        return self.file.file.name in response.content.decode()

    def api(self):
        return api_client(self.payroll_user)

    def reads_comments_in_api(self):
        response = self.api().get(f"{API}ticket/{self.ticket.pk}/comment/")
        return "First look" in response.content.decode()

    def comments_in_api(self):
        before = Comment.objects.count()
        self.api().post(
            f"{API}ticket/{self.ticket.pk}/comment/",
            {"comment": "On my way"},
            format="json",
        )
        return Comment.objects.count() == before + 1

    def reads_file_in_api(self):
        return self.api().get(f"{API}attachment/{self.file.pk}/").status_code == 200

    def adds_file_in_api(self):
        before = Attachment.objects.count()
        self.api().post(
            f"{API}ticket/{self.ticket.pk}/attachment/",
            {"file": SimpleUploadedFile("photo.png", b"abc")},
            format="multipart",
        )
        return Attachment.objects.count() == before + 1

    def is_notified(self):
        return self.payroll_user in ticket_audience(self.ticket)

    def is_mailed(self, request=None):
        with mock.patch.object(TicketSendThread, "send_email") as send:
            TicketSendThread(
                request or RequestFactory().get("/"), self.ticket, type="create"
            ).run()
        return any(self.payroll in call.args[2] for call in send.call_args_list)

    ABILITIES = (
        "opens",
        "changes_status",
        "changes_tags",
        "opens_file",
        "reads_comments_in_api",
        "comments_in_api",
        "reads_file_in_api",
        "adds_file_in_api",
        "is_notified",
        "is_mailed",
    )

    def assertAbilities(self, expected):
        for name in self.ABILITIES:
            with self.subTest(ability=name):
                self.assertEqual(getattr(self, name)(), expected)


class RemovedDepartmentManagerTests(DepartmentManagerCase):
    def test_current_manager_works_on_the_tickets(self):
        self.assertAbilities(True)

    def test_removed_manager_no_longer_does(self):
        self.remove()
        self.assertAbilities(False)

    def test_removed_manager_of_a_job_position_ticket(self):
        from base.models import JobPosition

        position = JobPosition.objects.create(
            job_position="Printer", department_id=self.department
        )
        type(self.ticket).objects.filter(pk=self.ticket.pk).update(
            assigning_type="job_position", raised_on=str(position.pk)
        )
        self.ticket = type(self.ticket).objects.get(pk=self.ticket.pk)
        self.assertTrue(self.opens())
        self.remove()
        self.assertFalse(self.opens())
        self.assertFalse(self.is_notified())

    def test_address_of_the_request_does_not_bring_the_mail_back(self):
        self.remove()
        request = RequestFactory().get("/", {"is_active": "False"})
        request.user = self.hr_user
        _thread_locals.request = request
        try:
            self.assertFalse(self.is_mailed(request))
        finally:
            _thread_locals.request = None

    def test_new_ticket_does_not_tell_a_removed_manager(self):
        from notifications.models import Notification

        def raise_ticket(title):
            Notification.objects.all().delete()
            response = api_client(self.users["employee"]).post(
                API + "ticket/",
                {
                    "title": title,
                    "ticket_type_id": self.kind.pk,
                    "description": "x",
                    "priority": "low",
                    "assigning_type": "department",
                    "raised_on": str(self.department.pk),
                },
                format="json",
            )
            self.assertEqual(response.status_code, 201, response.content)
            return Notification.objects.filter(recipient=self.payroll_user).exists()

        self.assertTrue(raise_ticket("Toner"))
        self.remove()
        self.assertFalse(raise_ticket("Paper"))


class AddedAgainTests(DepartmentManagerCase):
    def rows(self):
        return DepartmentManager.objects.filter(department=self.department)

    def add(self, route):
        return self.post(
            "hr_manager",
            route,
            {"department": self.department.pk, "manager": self.payroll.pk},
        )

    def test_helpdesk_form(self):
        self.remove()
        response = self.add("department-manager-create")
        self.assertNotContains(response, "already exists")
        self.assertEqual(self.rows().get().is_active, True)
        self.assertAbilities(True)

    def test_a_current_manager_is_not_added_twice(self):
        response = self.add("department-manager-create")
        self.assertContains(response, "already exists")
        self.assertEqual(self.rows().count(), 1)

    def test_department_settings_page(self):
        self.remove()
        response = self.post(
            "hr_manager",
            "settings-department-update",
            {
                "department": "Printing",
                "company_id": [self.company_a.pk],
                "manager": self.payroll.pk,
            },
            pk=self.department.pk,
        )
        self.assertLess(response.status_code, 400)
        self.assertEqual(self.rows().get().is_active, True)
        self.assertAbilities(True)

    def test_department_page_and_form_leave_out_a_removed_manager(self):
        from base.cbv.department import _attach_department_managers
        from base.forms import DepartmentForm

        def shown():
            (row,) = _attach_department_managers([self.department])
            form = DepartmentForm(instance=self.department)
            return row.manager_names, form.fields["manager"].initial

        self.assertEqual(shown(), (self.payroll.get_full_name(), self.payroll.pk))
        self.remove()
        self.assertEqual(shown(), ("-", None))
