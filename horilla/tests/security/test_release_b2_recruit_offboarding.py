"""Managing one offboarding opens that offboarding: its board, its counts and
its leavers, and nothing of the next one."""

import json
import re
from datetime import date

from django.apps import apps
from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework.test import APIClient

from employee.models import Employee
from horilla.testkit import make_employee, make_user
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser
from offboarding.models import (
    EmployeeTask,
    Offboarding,
    OffboardingEmployee,
    OffboardingStage,
    OffboardingTask,
)
from offboarding.scope import moving_to_stage


class OffboardingCase(SecurityProofCase):
    """``manager_of_one`` manages the first offboarding, ``colleague`` a task in
    it and ``employee`` is leaving through it. ``report`` manages a stage of the
    second one. ``payroll_manager`` has nothing to do with either."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.quiet = make_employee(
            company=cls.company_a,
            email="quiet@test.horilla",
            first_name="Quiet",
            last_name="Leaver",
            user=make_user("quiet"),
        )
        cls.first, cls.first_notice, cls.first_handover = cls.process("Leaving One")
        cls.second, cls.second_notice, cls.second_handover = cls.process("Hidden Two")
        cls.first.managers.add(cls.manager)
        cls.second_notice.managers.add(cls.report)
        cls.task = OffboardingTask.objects.create(
            title="Return laptop", stage_id=cls.first_notice
        )
        cls.task.managers.add(cls.colleague)
        cls.hidden_task = OffboardingTask.objects.create(
            title="Hidden duty", stage_id=cls.second_notice
        )
        cls.own_exit = OffboardingEmployee.objects.create(
            employee_id=cls.employee,
            stage_id=cls.first_notice,
            notice_period_starts=date.today(),
        )
        cls.foreign_exit = OffboardingEmployee.objects.create(
            employee_id=cls.quiet,
            stage_id=cls.second_notice,
            notice_period_starts=date.today(),
        )
        # Not save(): it notifies on behalf of the signed-in user.
        EmployeeTask.objects.bulk_create(
            [
                EmployeeTask(employee_id=cls.own_exit, task_id=cls.task),
                EmployeeTask(employee_id=cls.foreign_exit, task_id=cls.hidden_task),
            ]
        )

    @classmethod
    def process(cls, title):
        process = Offboarding.objects.create(
            title=title, description="-", company_id=cls.company_a
        )
        notice = OffboardingStage.objects.get(
            offboarding_id=process, type="notice_period"
        )
        handover = OffboardingStage.objects.create(
            title=f"{title} next", type="handover", offboarding_id=process, sequence=1
        )
        return process, notice, handover

    def get(self, persona, name, *args, query=None):
        return self.client_as(persona).get(
            reverse(name, args=args), query or {}, **self.HTMX
        )

    def post(self, persona, name, *args, data=None):
        return self.client_as(persona).post(
            reverse(name, args=args), data or {}, **self.HTMX
        )

    def assert_opens(self, persona, name, *args, query=None, contains=None):
        response = self.get(persona, name, *args, query=query)
        body = response.content.decode()
        self.assertEqual(response.status_code, 200, f"{persona}: {name}")
        self.assertNotIn("You don&#x27;t have permission", body, f"{persona}: {name}")
        if contains is not None:
            self.assertIn(str(contains), body, f"{persona}: {name}")
        return body


class BoardTests(OffboardingCase):
    routes = (
        "get-offboarding-stage",
        "get-offboarding-kanban-stage",
        "offboarding-pipeline-shell",
        "offboarding-pipeline-tab-nav",
    )

    def test_the_board_of_another_offboarding_is_closed(self):
        for name in self.routes:
            for persona in (
                "manager_of_one",
                "colleague",
                "employee",
                "payroll_manager",
                "other_company_employee",
            ):
                with self.subTest(route=name, persona=persona):
                    response = self.get(persona, name, self.second.pk)
                    self.assertNotLeaked(response, "Hidden Two", "Quiet Leaver")
                    if persona != "other_company_employee":
                        self.assertDenied(response)
            for persona in ("report", "hr_manager"):
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, self.second.pk)

    def test_the_own_board_opens(self):
        for name in self.routes:
            for persona in ("manager_of_one", "colleague", "employee", "hr_manager"):
                with self.subTest(route=name, persona=persona):
                    self.assert_opens(persona, name, self.first.pk)

    def stage_counts(self, persona, process):
        response = self.get(persona, "get-offboarding-stage", process.pk)
        self.assertEqual(response.status_code, 200)
        return {stage.pk: stage.employee_count for stage in response.context["groups"]}

    def test_the_stage_counts_are_those_of_the_visible_leavers(self):
        OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=self.first_notice
        )
        # Somebody who is leaving counts themselves, not their colleagues.
        self.assertEqual(
            self.stage_counts("employee", self.first)[self.first_notice.pk], 1
        )
        for persona in ("manager_of_one", "colleague", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertEqual(
                    self.stage_counts(persona, self.first)[self.first_notice.pk], 2
                )

    def test_the_tabs_are_the_visible_offboardings(self):
        for persona in ("manager_of_one", "colleague", "employee"):
            with self.subTest(persona=persona):
                body = self.assert_opens(
                    persona, "get-offboarding-tab", contains="Leaving One"
                )
                self.assertNotIn("Hidden Two", body)
        body = self.assert_opens("report", "get-offboarding-tab", contains="Hidden Two")
        self.assertNotIn("Leaving One", body)
        body = self.assert_opens(
            "hr_manager", "get-offboarding-tab", contains="Hidden Two"
        )
        self.assertIn("Leaving One", body)

    def test_the_tab_badge_counts_the_visible_leavers(self):
        OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=self.first_notice
        )

        def badge(persona):
            tabs = self.get(persona, "get-offboarding-tab").context["tabs"]
            return {tab["offboarding_id"]: tab["badge"] for tab in tabs}

        self.assertEqual(badge("employee"), {self.first.pk: 1})
        self.assertEqual(badge("manager_of_one"), {self.first.pk: 2})
        self.assertEqual(badge("hr_manager"), {self.first.pk: 2, self.second.pk: 1})

    def test_the_leaver_list_keeps_the_task_names_of_another_stage(self):
        def query(stage):
            return {
                "offboarding_stage_id": stage.pk,
                "offboarding_id": stage.offboarding_id_id,
            }

        for persona in ("manager_of_one", "employee", "payroll_manager"):
            with self.subTest(persona=persona):
                response = self.get(
                    persona,
                    "get-offboarding-employees-cbv",
                    query=query(self.second_notice),
                )
                self.assertNotLeaked(response, "Hidden duty", "Quiet Leaver")
        for persona, stage, text in (
            ("report", self.second_notice, "Quiet Leaver"),
            ("hr_manager", self.second_notice, "Quiet Leaver"),
            ("manager_of_one", self.first_notice, "Employee Proof"),
            ("employee", self.first_notice, "Employee Proof"),
        ):
            with self.subTest(persona=persona):
                self.assert_opens(
                    persona,
                    "get-offboarding-employees-cbv",
                    query=query(stage),
                    contains=text,
                )

    def test_the_actions_are_those_of_a_manager_of_this_offboarding(self):
        nav = "offboarding-pipeline-tab-nav"
        self.assertIn(
            "create-offboarding-stage",
            self.assert_opens("manager_of_one", nav, self.first.pk),
        )
        # Managing the second one gives no buttons on the first.
        self.second.managers.add(self.colleague)
        body = self.assert_opens("colleague", nav, self.first.pk)
        self.assertNotIn("create-offboarding-stage", body)
        self.assertNotIn("add-offboarding-employee", body)


class OtherPipelineRouteTests(OffboardingCase):
    def test_the_filtered_pipeline(self):
        body = self.assert_opens(
            "manager_of_one", "offboarding-pipeline-filter", contains="Leaving One"
        )
        self.assertNotIn("Hidden Two", body)
        self.assertNotIn("Quiet Leaver", body)
        body = self.assert_opens(
            "hr_manager", "offboarding-pipeline-filter", contains="Hidden Two"
        )
        self.assertIn("Leaving One", body)

    def test_the_stage_order(self):
        order = {"order": json.dumps([self.second_handover.pk, self.second_notice.pk])}
        for persona in ("manager_of_one", "report", "employee"):
            with self.subTest(persona=persona):
                response = self.get(persona, "update-stage-sequence", self.second.pk)
                self.assertDenied(response)
                self.post(persona, "update-stage-sequence", self.second.pk, data=order)
                self.second_handover.refresh_from_db()
                self.assertEqual(self.second_handover.sequence, 1)
        self.second.managers.add(self.manager)
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                OffboardingStage.objects.filter(pk=self.second_notice.pk).update(
                    sequence=0
                )
                self.assert_opens(persona, "update-stage-sequence", self.second.pk)
                self.post(persona, "update-stage-sequence", self.second.pk, data=order)
                self.second_notice.refresh_from_db()
                self.assertEqual(self.second_notice.sequence, 2)

    def test_assigning_a_task(self):
        EmployeeTask.objects.all().delete()

        def assign(persona, task, leaver):
            self.post(
                persona,
                "offboarding-assign-task",
                data={"employee_ids": leaver.pk, "task_id": task.pk},
            )
            found = EmployeeTask.objects.filter(task_id=task, employee_id=leaver)
            created = found.exists()
            found.delete()
            return created

        self.assertFalse(assign("manager_of_one", self.hidden_task, self.foreign_exit))
        self.assertFalse(assign("manager_of_one", self.task, self.foreign_exit))
        self.assertFalse(assign("employee", self.task, self.own_exit))
        self.assertTrue(assign("manager_of_one", self.task, self.own_exit))
        self.assertTrue(assign("report", self.hidden_task, self.foreign_exit))
        self.assertTrue(assign("hr_manager", self.hidden_task, self.foreign_exit))

    def test_deleting_a_task(self):
        spare = OffboardingTask.objects.create(
            title="Spare duty", stage_id=self.second_notice
        )
        for persona in ("manager_of_one", "colleague", "employee"):
            with self.subTest(persona=persona):
                self.post(
                    persona, "delete-offboarding-task", data={"task_ids": spare.pk}
                )
                self.assertTrue(OffboardingTask.objects.filter(pk=spare.pk).exists())
        self.post("report", "delete-offboarding-task", data={"task_ids": spare.pk})
        self.assertFalse(OffboardingTask.objects.filter(pk=spare.pk).exists())
        self.post(
            "hr_manager", "delete-offboarding-task", data={"task_ids": self.task.pk}
        )
        self.assertFalse(OffboardingTask.objects.filter(pk=self.task.pk).exists())

    def test_the_dashboard_tables(self):
        body = self.assert_opens(
            "manager_of_one", "dashboard-task-table", contains="Employee Proof"
        )
        self.assertNotIn("Quiet", body)
        self.assertIn("Quiet", self.assert_opens("hr_manager", "dashboard-task-table"))

    def test_the_department_chart(self):
        from base.models import Department, JobPosition
        from employee.models import EmployeeWorkInformation

        for person, title in ((self.employee, "Sales"), (self.quiet, "Secret Lab")):
            department = Department.objects.create(department=title)
            EmployeeWorkInformation.objects.filter(employee_id=person).update(
                department_id=department,
                job_position_id=JobPosition.objects.create(
                    job_position=f"{title} lead", department_id=department
                ),
            )

        def labels(persona):
            return self.get(persona, "dashboard-department-chart").json()["labels"]

        self.assertEqual(labels("manager_of_one"), ["Sales"])
        self.assertEqual(sorted(labels("hr_manager")), ["Sales", "Secret Lab"])

    def test_unreturned_assets(self):
        if not apps.is_installed("asset"):
            self.skipTest("asset app not installed")
        from asset.models import Asset, AssetAssignment, AssetCategory

        category = AssetCategory.objects.create(
            asset_category_name="Laptops", asset_category_description="-"
        )
        for person, name in (
            (self.employee, "Plain book"),
            (self.quiet, "Secret book"),
        ):
            asset = Asset.objects.create(
                asset_name=name,
                asset_tracking_id=name,
                asset_purchase_date=date.today(),
                asset_purchase_cost=1,
                asset_category_id=category,
                asset_status="In use",
            )
            AssetAssignment.objects.create(
                asset_id=asset,
                assigned_to_employee_id=person,
                assigned_by_employee_id=self.hr,
            )
        for name in ("dashboard-asset-table", "dashboard-asset-table-cbv"):
            with self.subTest(route=name):
                body = self.assert_opens("manager_of_one", name, contains="Plain book")
                self.assertNotIn("Secret book", body)
                self.assert_opens("hr_manager", name, contains="Secret book")

    def test_open_feedback(self):
        if not apps.is_installed("pms"):
            self.skipTest("pms app not installed")
        from pms.models import Feedback, QuestionTemplate

        questions = QuestionTemplate.objects.create(question_template="Exit")
        for person, cycle in (
            (self.employee, "Plain cycle"),
            (self.quiet, "Secret cycle"),
        ):
            Feedback.objects.create(
                review_cycle=cycle,
                employee_id=person,
                manager_id=self.hr,
                question_template_id=questions,
                start_date=date.today(),
                end_date=date.today(),
            )
        for name in ("dashboard-feedback-table", "dashboard-feedback-table-cbv"):
            with self.subTest(route=name):
                body = self.assert_opens("manager_of_one", name)
                self.assertIn("Employee Proof", body)
                self.assertNotIn("Quiet Leaver", body)
                self.assertNotIn("Secret cycle", body)
                self.assert_opens("hr_manager", name, contains="Quiet Leaver")


class BulkCase(OffboardingCase):
    def bulk(self, persona, stage, ids, **data):
        """What the bulk form of one stage's list posts."""
        query = (
            f"?offboarding_stage_id={stage.pk}&offboarding_id={stage.offboarding_id_id}"
        )
        page = self.client_as("hr_manager").get(
            reverse("get-offboarding-employees-cbv") + query, **self.HTMX
        )
        token = re.search(r"get-bulk-update-([^/\"]+)/", page.content.decode()).group(1)
        return self.client_as(persona).post(
            f"/post-bulk-update-{token}/{query}",
            {"instance_ids": json.dumps([record.pk for record in ids]), **data},
            **self.HTMX,
        )

    def task_status(self, leaver):
        return EmployeeTask.objects.get(employee_id=leaver).status

    def stage_of(self, leaver):
        return OffboardingEmployee.objects.get(pk=leaver.pk).stage_id


class BulkUpdateTests(BulkCase):
    def test_moving_leavers_of_another_offboarding(self):
        for persona in ("manager_of_one", "colleague", "employee", "payroll_manager"):
            with self.subTest(persona=persona):
                self.bulk(
                    persona,
                    self.second_notice,
                    [self.foreign_exit],
                    stage_id=self.second_handover.pk,
                )
                self.assertEqual(self.stage_of(self.foreign_exit), self.second_notice)
        self.bulk(
            "report",
            self.second_notice,
            [self.foreign_exit],
            stage_id=self.second_handover.pk,
        )
        self.assertEqual(self.stage_of(self.foreign_exit), self.second_handover)

    def test_naming_the_own_stage_does_not_reach_foreign_leavers(self):
        status = {f"bulk_task_status_{self.hidden_task.pk}": "completed"}
        self.bulk(
            "manager_of_one",
            self.first_notice,
            [self.foreign_exit],
            stage_id=self.first_handover.pk,
            **status,
        )
        self.assertEqual(self.stage_of(self.foreign_exit), self.second_notice)
        self.assertEqual(self.task_status(self.foreign_exit), "todo")
        self.bulk("report", self.second_notice, [self.foreign_exit], **status)
        self.assertEqual(self.task_status(self.foreign_exit), "completed")

    def test_a_leaver_is_not_moved_into_another_offboarding(self):
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.bulk(
                    persona,
                    self.first_notice,
                    [self.own_exit],
                    stage_id=self.second_notice.pk,
                )
                self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
        self.bulk(
            "manager_of_one",
            self.first_notice,
            [self.own_exit],
            stage_id=self.first_handover.pk,
        )
        self.assertEqual(self.stage_of(self.own_exit), self.first_handover)

    def test_the_archived_stage_needs_the_permission(self):
        archived = OffboardingStage.objects.get(
            offboarding_id=self.first, type="archived"
        )
        move = {"stage_id": archived.pk}
        self.bulk("manager_of_one", self.first_notice, [self.own_exit], **move)
        self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
        self.bulk("hr_manager", self.first_notice, [self.own_exit], **move)
        self.assertEqual(self.stage_of(self.own_exit), archived)

    def test_a_required_task_holds_the_leaver_back(self):
        OffboardingTask.objects.filter(pk=self.task.pk).update(is_required=True)
        move = {"stage_id": self.first_handover.pk}
        self.bulk("manager_of_one", self.first_notice, [self.own_exit], **move)
        self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
        self.bulk(
            "manager_of_one",
            self.first_notice,
            [self.own_exit],
            **move,
            **{f"bulk_task_status_{self.task.pk}": "completed"},
        )
        self.assertEqual(self.stage_of(self.own_exit), self.first_handover)

    def test_the_status_of_tasks(self):
        field = f"bulk_task_status_{self.task.pk}"
        for persona in ("report", "payroll_manager", "employee"):
            with self.subTest(persona=persona):
                self.bulk(
                    persona, self.first_notice, [self.own_exit], **{field: "completed"}
                )
                self.assertEqual(self.task_status(self.own_exit), "todo")
        self.bulk(
            "manager_of_one", self.first_notice, [self.own_exit], **{field: "anything"}
        )
        self.assertEqual(self.task_status(self.own_exit), "todo")
        for persona, status in (
            ("manager_of_one", "completed"),
            ("colleague", "stuck"),
            ("hr_manager", "in_progress"),
        ):
            with self.subTest(persona=persona):
                self.bulk(
                    persona, self.first_notice, [self.own_exit], **{field: status}
                )
                self.assertEqual(self.task_status(self.own_exit), status)

    def test_an_empty_status_changes_nothing(self):
        EmployeeTask.objects.filter(employee_id=self.own_exit).update(status="stuck")
        self.bulk(
            "manager_of_one",
            self.first_notice,
            [self.own_exit],
            stage_id=self.first_handover.pk,
            **{f"bulk_task_status_{self.task.pk}": ""},
        )
        self.assertEqual(self.task_status(self.own_exit), "stuck")


class BulkStageTests(BulkCase):
    """The stage a bulk update writes is the stage that was checked."""

    def forms_of(self, stage):
        """The same number, written the ways a number may be posted."""
        return (str(stage.pk), f" {stage.pk}", f"+{stage.pk}", f"{stage.pk} ")

    @property
    def archived(self):
        return OffboardingStage.objects.get(offboarding_id=self.first, type="archived")

    def test_every_spelling_of_a_stage_is_checked(self):
        status = {f"bulk_task_status_{self.task.pk}": "completed"}
        for persona in ("manager_of_one", "hr_manager"):
            for value in (*self.forms_of(self.second_notice), "999999", "x", "-1"):
                with self.subTest(persona=persona, value=value):
                    self.bulk(
                        persona,
                        self.first_notice,
                        [self.own_exit],
                        stage_id=value,
                        **status,
                    )
                    self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
                    # Refused as a whole, before the tasks were written.
                    self.assertEqual(self.task_status(self.own_exit), "todo")
        for value in self.forms_of(self.archived):
            with self.subTest(archived=value):
                self.bulk(
                    "manager_of_one", self.first_notice, [self.own_exit], stage_id=value
                )
                self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
        for value in self.forms_of(self.first_handover):
            with self.subTest(allowed=value):
                self.bulk(
                    "manager_of_one", self.first_notice, [self.own_exit], stage_id=value
                )
                self.assertEqual(self.stage_of(self.own_exit), self.first_handover)
                OffboardingEmployee.objects.filter(pk=self.own_exit.pk).update(
                    stage_id=self.first_notice
                )

    def test_two_stages_are_refused(self):
        self.bulk(
            "manager_of_one",
            self.first_notice,
            [self.own_exit],
            stage_id=[self.second_notice.pk, self.first_handover.pk],
        )
        self.assertEqual(self.stage_of(self.own_exit), self.first_notice)

    def test_a_task_manager_sets_the_status_only(self):
        self.bulk(
            "colleague",
            self.first_notice,
            [self.own_exit],
            stage_id=self.first_handover.pk,
            **{f"bulk_task_status_{self.task.pk}": "completed"},
        )
        self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
        self.assertEqual(self.task_status(self.own_exit), "completed")


class ArchivedLoginTests(BulkCase):
    """The archived stage ends the login, moving out of it gives it back,
    whichever way the leaver is moved."""

    @property
    def archived(self):
        return OffboardingStage.objects.get(offboarding_id=self.first, type="archived")

    def login(self):
        account = HorillaUser.objects.get(pk=self.employee.employee_user_id_id)
        record = Employee.objects.entire().get(pk=self.employee.pk)
        self.assertEqual(account.is_active, record.is_active)
        return account.is_active

    def by_bulk(self, persona, source, target):
        self.bulk(persona, source, [self.own_exit], stage_id=target.pk)

    def by_menu(self, name):
        def move(persona, source, target):
            self.post(
                persona,
                name,
                data={"employee_ids": [self.own_exit.pk], "stage_id": target.pk},
            )

        return move

    def by_board(self, persona, source, target):
        self.post(
            persona,
            "get-offboarding-kanban-stage",
            self.first.pk,
            data={
                "kanban_action": "move-item",
                "groupId": target.pk,
                "order": json.dumps([self.own_exit.pk]),
            },
        )

    def by_form(self, persona, source, target):
        self.client_as(persona).post(
            reverse("add-employee", args=[self.own_exit.pk]) + f"?stage_id={target.pk}",
            {
                "employee_id": self.employee.pk,
                "stage_id": target.pk,
                "notice_period_starts": date.today().isoformat(),
                "notice_period_ends": date.today().isoformat(),
            },
            **self.HTMX,
        )

    def ways(self):
        return {
            "bulk": self.by_bulk,
            "menu": self.by_menu("offboarding-change-stage"),
            "list": self.by_menu("change-offboarding-stage"),
            "board": self.by_board,
            "form": self.by_form,
        }

    def test_the_login_follows_the_archived_stage(self):
        archived = self.archived
        for name, move in self.ways().items():
            with self.subTest(way=name):
                move("hr_manager", self.first_notice, archived)
                self.assertEqual(self.stage_of(self.own_exit), archived)
                self.assertFalse(self.login())
                move("manager_of_one", archived, self.first_notice)
                self.assertEqual(self.stage_of(self.own_exit), archived)
                self.assertFalse(self.login())
                move("hr_manager", archived, self.first_notice)
                self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
                self.assertTrue(self.login())

    def test_without_the_permission_nobody_is_archived(self):
        for name, move in self.ways().items():
            with self.subTest(way=name):
                move("manager_of_one", self.first_notice, self.archived)
                self.assertEqual(self.stage_of(self.own_exit), self.first_notice)
                self.assertTrue(self.login())

    def test_an_ordinary_move_leaves_the_login_alone(self):
        for name, move in self.ways().items():
            with self.subTest(way=name):
                move("manager_of_one", self.first_notice, self.first_handover)
                self.assertEqual(self.stage_of(self.own_exit), self.first_handover)
                self.assertTrue(self.login())
                move("manager_of_one", self.first_handover, self.first_notice)
        # Archived by HR on the employee page: a move does not undo that.
        self.employee.is_active = False
        self.employee.save()
        self.employee.sync_login_access()
        for name, move in self.ways().items():
            with self.subTest(way=name, archived_by_hr=True):
                move("hr_manager", self.first_notice, self.first_handover)
                self.assertFalse(self.login())
                move("hr_manager", self.first_handover, self.first_notice)


class LeaverRecordTests(BulkCase):
    """One record edited in the web form or through the API: the login check
    looks at the move and at the person that are really saved."""

    API = "/api/offboarding/offboarding-employee/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.archived = OffboardingStage.objects.get(
            offboarding_id=cls.first, type="archived"
        )
        cls.other_archive = OffboardingStage.objects.create(
            title="Old files", type="archived", offboarding_id=cls.first, sequence=9
        )
        cls.users["payroll_manager"].user_permissions.add(
            *Permission.objects.filter(
                codename__in=("change_offboardingemployee", "add_offboardingemployee"),
                content_type__app_label="offboarding",
            )
        )
        cls.boss = cls.users["superuser"].employee_get

    def api(self, persona, method="put", pk=None, **data):
        client = APIClient()
        client.force_authenticate(user=self.users[persona])
        path = self.API if method == "post" else f"{self.API}{self.own_exit.pk}/"
        return getattr(client, method)(path, data, format="json")

    def form(self, persona, stage, employee=None, new=False, **data):
        address = (
            reverse("add-offboarding-employee")
            if new
            else reverse("add-employee", args=[self.own_exit.pk])
        )
        return self.client_as(persona).post(
            f"{address}?stage_id={stage.pk}",
            {
                "employee_id": (employee or self.employee).pk,
                "stage_id": stage.pk,
                "notice_period_starts": "2026-01-05",
                "notice_period_ends": "2026-02-05",
                **data,
            },
            **self.HTMX,
        )

    def put_in(self, stage):
        OffboardingEmployee.objects.filter(pk=self.own_exit.pk).update(stage_id=stage)

    def record(self):
        return OffboardingEmployee.objects.get(pk=self.own_exit.pk)

    def active(self, employee=None):
        employee = employee or self.employee
        return HorillaUser.objects.get(pk=employee.employee_user_id_id).is_active

    def moves(self):
        """The two ways, each with somebody who may edit the record but not
        the offboarding."""
        return {
            "api": (
                "payroll_manager",
                lambda who, stage: self.api(who, stage_id_write=stage.pk),
            ),
            "form": ("manager_of_one", self.form),
            "form, add permission": ("payroll_manager", self.form),
        }

    def test_into_and_out_of_the_archived_stage(self):
        for name, (persona, move) in self.moves().items():
            with self.subTest(way=name):
                move(persona, self.archived)
                self.assertEqual(self.record().stage_id, self.first_notice)
                self.assertTrue(self.active())
                move("hr_manager", self.archived)
                self.assertEqual(self.record().stage_id, self.archived)
                self.assertFalse(self.active())
                move(persona, self.first_notice)
                self.assertEqual(self.record().stage_id, self.archived)
                self.assertFalse(self.active())
                move("hr_manager", self.first_notice)
                self.assertEqual(self.record().stage_id, self.first_notice)
                self.assertTrue(self.active())

    def test_between_two_archived_stages(self):
        """The person was made active again by hand and stays active."""
        for name, (persona, move) in self.moves().items():
            with self.subTest(way=name):
                self.put_in(self.archived)
                move(persona, self.other_archive)
                self.assertEqual(self.record().stage_id, self.archived)
                self.assertTrue(self.active())
                move("hr_manager", self.other_archive)
                self.assertEqual(self.record().stage_id, self.other_archive)
                self.assertTrue(self.active())
        for persona, target in (
            ("manager_of_one", self.archived),
            ("hr_manager", self.other_archive),
        ):
            with self.subTest(bulk=persona):
                self.put_in(self.archived)
                self.bulk(
                    persona,
                    self.archived,
                    [self.own_exit],
                    stage_id=self.other_archive.pk,
                )
                self.assertEqual(self.record().stage_id, target)
                self.assertTrue(self.active())

    def test_a_record_without_a_stage(self):
        for name, (persona, move) in self.moves().items():
            if name != "api":
                continue  # the form needs a stage to know the offboarding
            self.put_in(None)
            move(persona, self.archived)
            self.assertIsNone(self.record().stage_id)
            self.assertTrue(self.active())
            move("hr_manager", self.archived)
            self.assertEqual(self.record().stage_id, self.archived)
            self.assertFalse(self.active())
        # The step itself keeps the row, whatever saves it.
        Employee.objects.entire().filter(pk=self.employee.pk).update(is_active=True)
        HorillaUser.objects.filter(pk=self.employee.employee_user_id_id).update(
            is_active=True
        )
        self.put_in(None)
        with moving_to_stage(OffboardingEmployee.objects.all(), self.archived):
            self.put_in(self.archived)
        self.assertFalse(self.active())
        self.assertTrue(self.active(self.quiet))

    def test_the_record_keeps_its_person(self):
        for persona in ("payroll_manager", "hr_manager"):
            for stage in (self.first_notice, self.archived):
                with self.subTest(persona=persona, stage=stage.type):
                    response = self.api(
                        persona, employee_id_write=self.boss.pk, stage_id_write=stage.pk
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("employee_id_write", response.json())
                    response = self.form(persona, stage, self.boss)
                    self.assertContains(response, 'id="id_employee_id_error"')
                    record = self.record()
                    self.assertEqual(record.employee_id, self.employee)
                    self.assertEqual(record.stage_id, self.first_notice)
                    self.assertTrue(self.active(self.boss))
                    self.assertTrue(self.active())

    def test_a_swapped_person_keeps_the_login(self):
        """The second line: only the person the record had is touched."""
        leavers = OffboardingEmployee.objects.filter(pk=self.own_exit.pk)
        with moving_to_stage(leavers, self.archived):
            leavers.update(stage_id=self.archived, employee_id=self.boss)
        self.assertTrue(self.active(self.boss))
        self.assertFalse(self.active())

    def test_the_same_person_posted_again(self):
        for persona in ("payroll_manager", "hr_manager"):
            with self.subTest(persona=persona):
                response = self.api(
                    persona,
                    employee_id_write=self.employee.pk,
                    stage_id_write=self.first_handover.pk,
                    notice_period_ends="2026-03-01",
                )
                self.assertEqual(response.status_code, 200)
                record = self.record()
                self.assertEqual(str(record.notice_period_ends), "2026-03-01")
                self.assertEqual(record.stage_id, self.first_handover)
                self.form(persona, self.first_notice)
                record = self.record()
                self.assertEqual(str(record.notice_period_ends), "2026-02-05")
                self.assertEqual(record.stage_id, self.first_notice)
                self.assertTrue(self.active())
        # Also for a leaver who is archived already.
        self.api("hr_manager", stage_id_write=self.archived.pk)
        response = self.api(
            "payroll_manager",
            employee_id_write=self.employee.pk,
            stage_id_write=self.archived.pk,
            notice_period_ends="2026-03-02",
        )
        self.assertEqual(response.status_code, 200)
        self.form("manager_of_one", self.archived)
        self.assertEqual(str(self.record().notice_period_ends), "2026-02-05")
        self.assertFalse(self.active())

    def test_nobody_is_added_to_the_archived_stage(self):
        leavers = OffboardingEmployee.objects.filter(employee_id=self.colleague)
        for persona in ("payroll_manager", "hr_manager"):
            with self.subTest(persona=persona):
                response = self.api(
                    persona,
                    "post",
                    employee_id_write=self.colleague.pk,
                    stage_id_write=self.archived.pk,
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("stage_id_write", response.json())
                self.form(persona, self.archived, self.colleague, new=True)
                self.assertFalse(leavers.exists())
                self.assertTrue(self.active(self.colleague))
        response = self.api(
            "payroll_manager",
            "post",
            employee_id_write=self.colleague.pk,
            stage_id_write=self.first_notice.pk,
        )
        self.assertEqual(response.status_code, 201)
        leavers.delete()
        self.form("manager_of_one", self.first_notice, self.colleague, new=True)
        self.assertEqual(leavers.get().stage_id, self.first_notice)
        self.assertTrue(self.active(self.colleague))
