"""Projects: lists, forms and bulk actions keep to the projects of the user."""

from __future__ import annotations

import io
import json
from datetime import date

import pandas as pd
from django.contrib.messages import get_messages
from django.urls import reverse

from horilla.tests.security.test_records_and_api import ProjectCase as _ProjectCase
from horilla.tests.security.test_records_and_api import api_client


class WorkProjectCase(_ProjectCase):
    """Two projects: ``mine`` of manager_of_one, ``theirs`` of the superuser."""

    def setUp(self):
        super().setUp()
        self.mine, self.my_stage, self.my_task = self.make_project(
            "Orchard plan", managers=[self.manager], members=[self.report]
        )
        self.theirs, self.their_stage, self.their_task = self.make_project(
            "Harbour plan", managers=[self.superuser], members=[self.colleague]
        )
        from project.models import ProjectStage

        ProjectStage.objects.filter(pk=self.my_stage.pk).update(title="Orchard stage")
        ProjectStage.objects.filter(pk=self.their_stage.pk).update(
            title="Harbour stage"
        )

    def messages_of(self, response):
        return " | ".join(str(m) for m in get_messages(response.wsgi_request))


class ExportAndBulkTests(WorkProjectCase):
    def exported(self, persona, ids=None):
        response = self.client_as(persona).post(
            reverse("project-bulk-export"),
            {"ids": json.dumps(ids)} if ids else {},
        )
        self.assertEqual(response.status_code, 200)
        frame = pd.read_excel(io.BytesIO(response.content), skiprows=3)
        return set(frame["Title"].dropna())

    def test_export_holds_only_visible_projects(self):
        ids = [self.mine.pk, self.theirs.pk]
        self.assertEqual(self.exported("manager_of_one", ids), {"Orchard plan"})
        self.assertEqual(self.exported("manager_of_one"), {"Orchard plan"})

    def test_export_without_any_visible_project_is_an_empty_sheet(self):
        self.assertEqual(self.exported("employee"), set())

    def test_empty_selection_exports_the_visible_projects(self):
        """The page sends an empty list when no row is ticked, which means all."""
        for persona, titles in (
            ("manager_of_one", {"Orchard plan"}),
            ("employee", set()),
        ):
            for body in ({}, {"ids": ""}, {"ids": "[]"}):
                with self.subTest(persona=persona, body=body):
                    response = self.client_as(persona).post(
                        reverse("project-bulk-export"), body
                    )
                    self.assertEqual(response.status_code, 200)
                    frame = pd.read_excel(io.BytesIO(response.content), skiprows=3)
                    self.assertEqual(set(frame["Title"].dropna()), titles)

    def test_view_permission_exports_everything(self):
        self.assertEqual(self.exported("hr_manager"), {"Orchard plan", "Harbour plan"})

    def test_bulk_delete_of_projects_counts_the_refused_rows(self):
        response = self.client_as("manager_of_one").post(
            reverse("project-bulk-delete"),
            {"ids": [self.mine.pk, self.theirs.pk]},
            **self.HTMX,
        )
        text = self.messages_of(response)
        self.assertNotIn("Harbour plan", text)
        self.assertIn("1", text)

    def test_bulk_delete_of_time_sheets_counts_the_refused_rows(self):
        from project.models import TimeSheet

        own = self.timesheet(self.my_task, self.report)
        other = self.timesheet(self.their_task, self.colleague)
        response = self.client_as("report").post(
            reverse("time-sheet-bulk-delete"),
            {"ids": json.dumps([own.pk, other.pk])},
        )
        text = self.messages_of(response)
        self.assertNotIn("Colleague", text)
        self.assertNotIn("Harbour", text)
        self.assertFalse(TimeSheet.objects.filter(pk=own.pk).exists())
        self.assertTrue(TimeSheet.objects.filter(pk=other.pk).exists())


class TaskTimeSheetListTests(WorkProjectCase):
    def setUp(self):
        super().setUp()
        self.my_task.task_members.add(self.employee)
        self.timesheet(self.my_task, self.report)
        self.timesheet(self.my_task, self.employee)
        self.url = reverse("task-timesheet", kwargs={"task_id": self.my_task.pk})

    def names(self, persona, params=None):
        response = self.client_as(persona).get(self.url, params or {}, **self.HTMX)
        body = response.content.decode(errors="ignore")
        return {n for n in ("Report Proof", "Employee Proof") if n in body}

    def test_member_reads_only_the_own_entries(self):
        for params in (
            {},
            {"employee_id": self.manager.pk},
            {"employee_id": self.superuser.pk},
            {"employee_id": self.employee.pk},
        ):
            with self.subTest(params=params):
                self.assertNotIn("Employee Proof", self.names("report", params))

    def test_member_still_reads_the_own_entries(self):
        self.assertIn("Report Proof", self.names("report"))

    def test_manager_of_the_project_reads_all(self):
        self.assertEqual(
            self.names("manager_of_one"), {"Report Proof", "Employee Proof"}
        )


class StageNamesTests(WorkProjectCase):
    """The stage and people lists of a project are for those who manage it."""

    def requests(self, project, stage):
        return {
            "get-stages": (reverse("get-stages"), {"project_id": project.pk}),
            "create-task-all": (
                reverse("create-task-all"),
                {"dynamic_project": project.pk},
            ),
            "create-task-time-sheet": (
                reverse("create-task-time-sheet"),
                {"project_id": project.pk},
            ),
            "create-stage-taskall": (
                reverse("create-stage-taskall"),
                {"project_id": project.pk},
            ),
            "update-project-stage": (
                reverse("update-project-stage", kwargs={"pk": stage.pk}),
                {},
            ),
        }

    def test_other_projects_are_refused(self):
        for persona in ("employee", "manager_of_one"):
            for name, (url, params) in self.requests(
                self.theirs, self.their_stage
            ).items():
                with self.subTest(route=name, persona=persona):
                    response = self.client_as(persona).get(url, params, **self.HTMX)
                    self.assertLess(response.status_code, 500)
                    self.assertNotLeaked(
                        response, "Harbour stage", "Harbour plan", "Colleague Proof"
                    )
                    if name in ("create-stage-taskall", "get-stages"):
                        self.assertDenied(response)

    def test_manager_still_opens_them_for_the_own_project(self):
        for name, (url, params) in self.requests(self.mine, self.my_stage).items():
            with self.subTest(route=name):
                response = self.client_as("manager_of_one").get(
                    url, params, **self.HTMX
                )
                self.assertEqual(response.status_code, 200)
                if name not in ("create-stage-taskall", "get-stages"):
                    self.assertIn("Orchard stage", response.content.decode())

    def test_time_sheet_form_of_a_foreign_task(self):
        url = reverse("create-timesheet-task", kwargs={"task_id": self.their_task.pk})
        response = self.client_as("report").get(url, **self.HTMX)
        self.assertDenied(response)
        url = reverse("create-timesheet-task", kwargs={"task_id": self.my_task.pk})
        response = self.client_as("report").get(url, **self.HTMX)
        self.assertEqual(response.status_code, 200)

    def test_status_charts_count_visible_records(self):
        for name in ("project-status-chart", "task-status-chart"):
            for persona, expected in (
                ("employee", 0),
                ("report", 1),
                ("hr_manager", 2),
            ):
                with self.subTest(route=name, persona=persona):
                    data = self.client_as(persona).get(reverse(name)).json()
                    total = sum(sum(row["data"]) for row in data["dataSet"])
                    self.assertEqual(total, expected)

    def test_projects_due_this_month(self):
        from project.models import Project

        Project.objects.filter(pk__in=[self.mine.pk, self.theirs.pk]).update(
            end_date=date.today()
        )
        response = self.get("report", reverse("projects-due-in-this-month"))
        self.assertShows(response, "Orchard plan")
        self.assertHides(response, "Harbour plan")


class MoveInsideTheProjectTests(WorkProjectCase):
    def setUp(self):
        super().setUp()
        from project.models import ProjectStage, Task

        self.second_stage = ProjectStage.objects.create(
            title="Second stage", project=self.mine, sequence=7
        )
        Task.objects.filter(pk=self.their_task.pk).update(sequence=5)
        ProjectStage.objects.filter(pk=self.their_stage.pk).update(sequence=5)

    def state(self):
        self.my_task.refresh_from_db()
        self.their_task.refresh_from_db()
        self.their_stage.refresh_from_db()
        return (
            self.my_task.stage_id,
            self.their_task.sequence,
            self.their_stage.sequence,
        )

    def test_task_stage_change(self):
        url = reverse("task-stage-change", kwargs={"task_id": self.my_task.pk})
        client = self.client_as("report")
        client.post(url, {"stage": self.their_stage.pk}, **self.HTMX)
        self.assertEqual(self.state()[0], self.my_stage.pk)
        client.post(url, {"stage": self.second_stage.pk}, **self.HTMX)
        self.assertEqual(self.state()[0], self.second_stage.pk)

    def drag(self, stage, sequence):
        return self.client_as("report").post(
            reverse("drag-and-drop-task"),
            {
                "updated_stage_id": stage.pk,
                "previous_task_id": self.my_task.pk,
                "previous_stage_id": self.my_stage.pk,
                "sequence": json.dumps(sequence),
            },
        )

    def test_drag_a_task_to_a_stage_of_another_project(self):
        response = self.drag(self.their_stage, {})
        self.assertLess(response.status_code, 500)
        self.assertEqual(self.state()[0], self.my_stage.pk)

    def test_drag_orders_only_tasks_of_the_project(self):
        self.drag(self.second_stage, {self.my_task.pk: 3, self.their_task.pk: 1})
        self.assertEqual(self.state()[:2], (self.second_stage.pk, 5))
        self.assertEqual(self.my_task.sequence, 3)

    def test_drag_orders_only_stages_of_the_project(self):
        self.client_as("report").post(
            reverse("drag-and-drop-stage"),
            {
                "sequence": json.dumps(
                    {
                        self.my_stage.pk: 4,
                        self.second_stage.pk: 2,
                        self.their_stage.pk: 1,
                    }
                )
            },
        )
        self.assertEqual(self.state()[2], 5)
        self.second_stage.refresh_from_db()
        self.assertEqual(self.second_stage.sequence, 2)

    def test_stage_of_the_address_is_the_stage_that_is_saved(self):
        """A manager of one project cannot create a stage in another one."""
        from project.models import ProjectStage

        url = reverse("create-project-stage", kwargs={"project_id": self.mine.pk})
        self.client_as("manager_of_one").post(
            url, {"title": "Smuggled", "project": self.theirs.pk}, **self.HTMX
        )
        self.assertFalse(
            ProjectStage.objects.filter(title="Smuggled", project=self.theirs).exists()
        )

    def test_api_keeps_a_task_in_a_stage_of_its_project(self):
        client = api_client(self.hr_user)
        url = f"/api/project/task/{self.my_task.pk}/"
        response = client.put(url, {"stage_id": self.their_stage.pk}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.state()[0], self.my_stage.pk)
        response = client.put(url, {"stage_id": self.second_stage.pk}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.state()[0], self.second_stage.pk)
