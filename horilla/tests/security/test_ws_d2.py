"""Projects, tasks, asset fines and reimbursements: more than a login.

The harness proofs (test_proof_g4) already hold the attacker half for PMS-50/51/52,
PAY-02 and PAY-04. These add what a proof of exploitation cannot show: that the
people who are meant to do each thing still can (so a refusal is never just an
invalid form), and the sibling routes the report names for the same flaw.
"""

import json
from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase

TODAY = date.today()


class ProjectBase(SecurityProofCase):
    def make_project(self, title="Secret project", managers=()):
        from project.models import Project, ProjectStage, Task

        project = Project.objects.create(
            title=title, status="new", start_date=TODAY, description="d"
        )
        Project.objects.filter(pk=project.pk).update(company_id=self.company_a)
        project.refresh_from_db()
        project.managers.add(*managers)
        stage = ProjectStage.objects.filter(project=project).first()
        task = Task.objects.create(
            title=f"{title} task", project=project, stage=stage, description="d"
        )
        return project, stage, task


class ProjectFormTests(ProjectBase):
    def _update(self, persona, project, title):
        return self.client_as(persona).post(
            reverse("update-project", kwargs={"pk": project.pk}),
            {
                "title": title,
                "status": "new",
                "start_date": TODAY.isoformat(),
                "description": "d",
                "managers": [self.manager.pk],
            },
            **self.HTMX,
        )

    def test_a_project_manager_can_still_edit_their_project(self):
        project, _stage, _task = self.make_project(managers=[self.manager])
        self._update("manager_of_one", project, "Renamed by manager")
        project.refresh_from_db()
        self.assertEqual(project.title, "Renamed by manager")

    def test_a_plain_employee_cannot(self):
        project, _stage, _task = self.make_project(managers=[self.manager])
        self._update("employee", project, "Hijacked")
        project.refresh_from_db()
        self.assertEqual(project.title, "Secret project")

    def test_a_manager_of_another_project_cannot(self):
        mine, _s, _t = self.make_project("Mine", managers=[self.manager])
        theirs, _s2, _t2 = self.make_project("Theirs", managers=[self.hr])
        self._update("manager_of_one", theirs, "Taken")
        theirs.refresh_from_db()
        self.assertEqual(theirs.title, "Theirs")
        self.assertTrue(mine.managers.filter(pk=self.manager.pk).exists())

    def test_creating_a_project_needs_the_add_permission(self):
        from project.models import Project

        payload = {
            "title": "Brand new",
            "status": "new",
            "start_date": TODAY.isoformat(),
            "description": "d",
            "managers": [self.hr.pk],
        }
        self.client_as("employee").post(reverse("create-project"), payload, **self.HTMX)
        self.assertFalse(Project.objects.filter(title="Brand new").exists())
        self.client_as("hr_manager").post(
            reverse("create-project"), payload, **self.HTMX
        )
        self.assertTrue(Project.objects.filter(title="Brand new").exists())


class TaskFormTests(ProjectBase):
    def _payload(self, project, stage, title, **extra):
        data = {
            "title": title,
            "project": project.pk,
            "stage": stage.pk,
            "description": "d",
            "status": "to_do",
            "allocated_hours": "00:00",
            "sequence": 0,
            "task_managers": [self.manager.pk],
            "task_members": [self.manager.pk],
        }
        data.update(extra)
        return data

    def test_a_project_manager_can_still_edit_a_task(self):
        project, stage, task = self.make_project(managers=[self.manager])
        self.client_as("manager_of_one").post(
            reverse("update-task", kwargs={"pk": task.pk}),
            self._payload(project, stage, "Edited by manager"),
            **self.HTMX,
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Edited by manager")

    def test_a_plain_employee_cannot(self):
        project, stage, task = self.make_project(managers=[self.manager])
        self.client_as("employee").post(
            reverse("update-task", kwargs={"pk": task.pk}),
            self._payload(project, stage, "Hijacked", task_managers=[self.employee.pk]),
            **self.HTMX,
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Secret project task")
        self.assertFalse(task.task_managers.filter(pk=self.employee.pk).exists())

    def test_a_manager_cannot_move_a_task_into_a_project_they_do_not_manage(self):
        mine, my_stage, my_task = self.make_project("Mine", managers=[self.manager])
        theirs, their_stage, _t = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("update-task", kwargs={"pk": my_task.pk}),
            self._payload(theirs, their_stage, "Moved"),
            **self.HTMX,
        )
        my_task.refresh_from_db()
        self.assertEqual(my_task.project_id, mine.pk)
        self.assertEqual(my_task.title, "Mine task")

    def test_a_manager_cannot_create_a_task_in_another_project(self):
        from project.models import Task

        mine, my_stage, _mt = self.make_project("Mine", managers=[self.manager])
        theirs, their_stage, _t = self.make_project("Theirs", managers=[self.hr])
        # authorised for the project in the URL, but the body names another one
        self.client_as("manager_of_one").post(
            reverse("create-task", kwargs={"project_id": mine.pk}),
            self._payload(theirs, their_stage, "Planted"),
            **self.HTMX,
        )
        self.assertFalse(Task.objects.filter(title="Planted").exists())
        # the control: the same request aimed at their own project works
        self.client_as("manager_of_one").post(
            reverse("create-task", kwargs={"project_id": mine.pk}),
            self._payload(mine, my_stage, "Honest"),
            **self.HTMX,
        )
        self.assertTrue(Task.objects.filter(title="Honest", project=mine).exists())

    def test_quick_create_follows_the_url_not_the_body(self):
        from project.models import Task

        mine, my_stage, _mt = self.make_project("Mine", managers=[self.manager])
        theirs, their_stage, _t = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("quick-create-task", kwargs={"stage_id": my_stage.pk}),
            {
                "title": "Quick planted",
                "project": theirs.pk,
                "stage": their_stage.pk,
                "task_managers": [self.manager.pk],
            },
            **self.HTMX,
        )
        self.assertFalse(Task.objects.filter(title="Quick planted").exists())
        self.client_as("manager_of_one").post(
            reverse("quick-create-task", kwargs={"stage_id": my_stage.pk}),
            {
                "title": "Quick honest",
                "project": mine.pk,
                "stage": my_stage.pk,
                "task_managers": [self.manager.pk],
            },
            **self.HTMX,
        )
        self.assertTrue(
            Task.objects.filter(title="Quick honest", project=mine).exists()
        )


class StageBelongsToProjectTests(ProjectBase):
    """A task may only sit in a stage of its own project, on every route."""

    def test_create_task_in_project_refuses_a_stage_of_another_project(self):
        from project.models import Task

        mine, _ms, _mt = self.make_project("Mine", managers=[self.manager])
        _theirs, their_stage, _t = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("create-task-in-project", kwargs={"project_id": mine.pk}),
            {
                "title": "Wrong stage",
                "project": mine.pk,
                "stage": their_stage.pk,
                "description": "d",
                "status": "to_do",
                "task_managers": [self.manager.pk],
                "allocated_hours": "00:00",
                "sequence": 0,
            },
            **self.HTMX,
        )
        self.assertFalse(Task.objects.filter(title="Wrong stage").exists())

    def test_the_timesheet_route_refuses_it_too(self):
        from project.models import Task

        mine, _ms, _mt = self.make_project("Mine", managers=[self.manager])
        _theirs, their_stage, _t = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("create-task-time-sheet"),
            {
                "title": "Wrong stage ts",
                "project": mine.pk,
                "stage": their_stage.pk,
                "description": "d",
                "status": "to_do",
                "task_managers": [self.manager.pk],
                "allocated_hours": "00:00",
                "sequence": 0,
            },
            **self.HTMX,
        )
        self.assertFalse(Task.objects.filter(title="Wrong stage ts").exists())


class TaskBulkRouteTests(ProjectBase):
    def test_a_project_manager_can_still_delete_and_archive_their_tasks(self):
        from project.models import Task

        _p, _s, task = self.make_project(managers=[self.manager])
        client = self.client_as("manager_of_one")
        client.post(
            reverse("task-all-archive", kwargs={"task_id": task.pk}), **self.HTMX
        )
        self.assertFalse(Task.objects.get(pk=task.pk).is_active)
        client.post(reverse("task-all-bulk-delete"), {"ids": json.dumps([task.pk])})
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())

    def test_a_mixed_selection_only_touches_what_the_user_manages(self):
        from project.models import Task

        _p, _s, mine = self.make_project("Mine", managers=[self.manager])
        _p2, _s2, theirs = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("task-all-bulk-delete"),
            {"ids": json.dumps([mine.pk, theirs.pk])},
        )
        self.assertFalse(Task.objects.filter(pk=mine.pk).exists())
        self.assertTrue(Task.objects.filter(pk=theirs.pk).exists())

    def test_bulk_archive_is_scoped_the_same_way(self):
        from project.models import Task

        _p, _s, mine = self.make_project("Mine", managers=[self.manager])
        _p2, _s2, theirs = self.make_project("Theirs", managers=[self.hr])
        self.client_as("manager_of_one").post(
            reverse("task-all-bulk-archive"),
            {"ids": json.dumps([mine.pk, theirs.pk])},
        )
        self.assertFalse(Task.objects.get(pk=mine.pk).is_active)
        self.assertTrue(Task.objects.get(pk=theirs.pk).is_active)


class StageAndTimesheetRouteTests(ProjectBase):
    def test_a_plain_employee_cannot_add_a_stage_to_any_project(self):
        from project.models import ProjectStage

        project, _s, _t = self.make_project(managers=[self.manager])
        before = ProjectStage.objects.filter(project=project).count()
        self.client_as("employee").post(
            reverse("create-stage-taskall"),
            {"title": "Planted stage", "project": project.pk},
            **self.HTMX,
        )
        self.assertEqual(ProjectStage.objects.filter(project=project).count(), before)

    def test_a_project_manager_can_add_a_stage(self):
        from project.models import ProjectStage

        project, _s, _t = self.make_project(managers=[self.manager])
        self.client_as("manager_of_one").post(
            reverse("create-stage-taskall"),
            {"title": "Honest stage", "project": project.pk},
            **self.HTMX,
        )
        self.assertTrue(
            ProjectStage.objects.filter(project=project, title="Honest stage").exists()
        )

    def test_the_stage_form_post_needs_standing_in_the_project(self):
        from project.models import ProjectStage

        project, stage, _t = self.make_project(managers=[self.manager])
        self.client_as("employee").post(
            reverse("update-project-stage", kwargs={"pk": stage.pk}),
            {"title": "Renamed", "project": project.pk},
            **self.HTMX,
        )
        self.assertNotEqual(ProjectStage.objects.get(pk=stage.pk).title, "Renamed")

    def test_creating_a_task_from_a_timesheet_needs_standing_in_the_project(self):
        from project.models import Task

        project, stage, _t = self.make_project(managers=[self.manager])
        payload = {
            "title": "From timesheet",
            "project": project.pk,
            "stage": stage.pk,
            "description": "d",
            "status": "to_do",
            "task_managers": [self.employee.pk],
            "allocated_hours": "00:00",
            "sequence": 0,
        }
        self.client_as("employee").post(
            reverse("create-task-time-sheet"), payload, **self.HTMX
        )
        self.assertFalse(Task.objects.filter(title="From timesheet").exists())
        self.client_as("manager_of_one").post(
            reverse("create-task-time-sheet"), payload, **self.HTMX
        )
        self.assertTrue(Task.objects.filter(title="From timesheet").exists())


class PayrollClaimTests(SecurityProofCase):
    def _claim(self, owner, status="requested", title="Taxi"):
        from payroll.models.models import Reimbursement

        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title=title,
                    type="reimbursement",
                    employee_id=owner,
                    allowance_on=TODAY,
                    attachment="x.pdf",
                    amount=100,
                    description="taxi",
                    status=status,
                )
            ]
        )
        return Reimbursement.objects.get(title=title)

    def _edit(self, persona, claim, title="Edited", **extra):
        return self.client_as(persona).post(
            reverse("reimbursement-update", kwargs={"pk": claim.pk}),
            {
                **extra,
                "title": title,
                "type": "reimbursement",
                "allowance_on": TODAY.isoformat(),
                "amount": 250,
                "description": "taxi",
                "attachment": SimpleUploadedFile(
                    "r.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
                ),
            },
            **self.HTMX,
        )

    def test_the_owner_can_still_edit_a_pending_claim(self):
        claim = self._claim(self.employee)
        self._edit("employee", claim)
        claim.refresh_from_db()
        self.assertEqual((claim.title, claim.amount), ("Edited", 250))
        self.assertEqual(claim.employee_id, self.employee)

    def test_the_owner_cannot_reopen_an_approved_claim(self):
        claim = self._claim(self.employee, status="approved")
        self._edit("employee", claim)
        claim.refresh_from_db()
        self.assertEqual((claim.title, claim.amount), ("Taxi", 100))

    def test_someone_with_the_change_permission_can_edit_anyones(self):
        claim = self._claim(self.colleague)
        # the form a holder of the change permission gets also names the employee
        self._edit("payroll_manager", claim, employee_id=self.colleague.pk)
        claim.refresh_from_db()
        self.assertEqual(claim.title, "Edited")
        self.assertEqual(claim.employee_id, self.colleague)  # not re-owned

    def test_the_older_function_view_is_gated_too(self):
        claim = self._claim(self.colleague)
        self.client_as("employee").post(
            reverse("create-reimbursement") + f"?instance_id={claim.pk}",
            {
                "title": "Mine now",
                "type": "reimbursement",
                "allowance_on": TODAY.isoformat(),
                "amount": 9000,
                "description": "taxi",
            },
            **self.HTMX,
        )
        claim.refresh_from_db()
        self.assertEqual((claim.title, claim.employee_id), ("Taxi", self.colleague))

    def test_an_asset_fine_is_an_hr_action(self):
        from asset.models import Asset, AssetCategory, AssetGeneralSetting
        from payroll.models.models import LoanAccount

        AssetGeneralSetting.objects.create(
            enable_asset_fine=True, company_id=self.company_a
        )
        cat = AssetCategory.objects.create(asset_category_name="Laptops")
        cat.company_id.add(self.company_a)
        asset = Asset.objects.create(
            asset_name="Laptop",
            owner=self.colleague,
            asset_tracking_id="LT-D2-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=cat,
            asset_status="In use",
        )
        url = (
            reverse("asset-fine")
            + f"?asset_id={asset.id}&employee_id={self.colleague.id}"
        )
        payload = {
            "title": "Fine",
            "loan_amount": 500,
            "provided_date": TODAY.isoformat(),
            "description": "x",
            "installments": 1,
            "installment_start_date": TODAY.isoformat(),
            "installment_amount": 500,
        }
        for persona, expect in (("employee", False), ("payroll_manager", True)):
            client = self.client_as(persona)
            session = client.session
            session["selected_company"] = str(self.company_a.id)
            session.save()
            client.post(url, payload, **self.HTMX)
            self.assertEqual(
                LoanAccount.objects.filter(
                    employee_id=self.colleague, type="fine"
                ).exists(),
                expect,
                persona,
            )
            LoanAccount.objects.filter(type="fine").delete()
