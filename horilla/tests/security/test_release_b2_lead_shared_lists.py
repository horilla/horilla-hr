"""Shared lists: former colleagues, removed department managers, authors of anonymous notes."""

from __future__ import annotations

import html
import json
import re

from django.contrib.auth.models import Permission
from django.test import RequestFactory
from django.urls import reverse

from employee.models import Employee
from helpdesk.models import DepartmentManager
from horilla.readable_rows import readable_rows
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_records_and_api import api_client
from horilla.tests.security.test_release_b2_fw_declared_columns import EXPORT_ACTION
from horilla.tests.security.test_release_b2_work_department_manager import (
    DepartmentManagerCase,
)
from horilla.tests.security.test_release_b2_work_pms import WorkPmsCase


class FormerColleagueTests(SecurityProofCase):
    """The directory is about the people who work here; who left is for staff
    with the permission."""

    def setUp(self):
        super().setUp()
        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)

    def listed(self, persona, **params):
        found = set()
        for name in ("employees-list", "employees-card"):
            response = self.client_as(persona).get(reverse(name), params, **self.HTMX)
            self.assertEqual(response.status_code, 200)
            found |= {row.pk for row in response.context["queryset"]}
        return found

    def test_directory(self):
        for value in ("false", "False", "all"):
            with self.subTest(is_active=value):
                self.assertNotIn(
                    self.colleague.pk, self.listed("employee", is_active=value)
                )
                self.assertIn(
                    self.colleague.pk, self.listed("hr_manager", is_active=value)
                )

    def test_joined_window(self):
        self.assertNotIn(
            self.colleague.pk, self.listed("employee", joined_from="1990-01-01")
        )

    def test_older_page(self):
        for persona, listed in (("employee", False), ("hr_manager", True)):
            with self.subTest(persona=persona):
                response = self.client_as(persona).get(
                    reverse("employee-filter-view"),
                    {"is_active": "False"},
                    **self.HTMX,
                )
                self.assertEqual(response.status_code, 200)
                rows = {row.pk for row in response.context["data"]}
                self.assertEqual(self.colleague.pk in rows, listed)

    def test_picker(self):
        response = self.client_as("employee").get(
            reverse("employee-widget-filter"), {"is_active": "false"}
        )
        self.assertNotIn(self.colleague.pk, response.json()["ids"])

    def test_app(self):
        def ids(user):
            rows = api_client(user).get("/api/v1/employee/list/employees/").json()
            return {row["id"] for row in rows["results"]}

        self.assertNotIn(self.colleague.pk, ids(self.users["employee"]))
        self.assertIn(self.colleague.pk, ids(self.hr_user))

    def test_a_manager_still_lists_a_report_who_left(self):
        Employee.objects.filter(pk=self.report.pk).update(is_active=False)
        self.assertIn(self.report.pk, self.listed("manager_of_one", is_active="false"))

    def test_people_who_work_here_stay_listed(self):
        Employee.objects.filter(pk=self.colleague.pk).update(is_active=True)
        self.assertIn(self.colleague.pk, self.listed("employee"))


class TicketNameTests(DepartmentManagerCase):
    def named(self):
        request = RequestFactory().get("/")
        request.user = self.payroll_user
        return readable_rows(
            request, type(self.ticket).objects.filter(pk=self.ticket.pk)
        ).exists()

    def test_a_removed_department_manager_no_longer_reads_the_name(self):
        self.assertTrue(self.named())
        DepartmentManager.objects.filter(pk=self.row.pk).update(is_active=False)
        self.assertFalse(self.named())


class FeedbackAuthorExportTests(WorkPmsCase):
    def test_permission_holder_does_not_export_the_author(self):
        from pms.models import AnonymousFeedback

        note = AnonymousFeedback.objects.create(
            feedback_subject="Banana",
            based_on="employee",
            employee_id=self.report,
            anonymous_feedback_id="8800003",
        )
        self.hr_user.user_permissions.add(
            Permission.objects.get(codename="view_anonymousfeedback")
        )
        client = self.client_as("hr_manager")
        page = client.get(reverse("anonymous-feedback-tab"), **self.HTMX)
        link = html.unescape(EXPORT_ACTION.search(page.content.decode()).group(1))
        columns = [["Subject", "feedback_subject"], ["Author", "anonymous_feedback_id"]]
        for address in (link, re.sub(r"&scope=[^&]+", "", link)):
            response = client.post(
                address,
                {
                    "ids": json.dumps([note.pk]),
                    "columns": json.dumps(columns),
                    "format": "csv",
                },
            )
            text = response.content.decode(errors="ignore")
            self.assertIn("Banana", text)
            self.assertNotIn("8800003", text)
