"""Project, PMS, payroll and API record-scoping regression tests."""

from __future__ import annotations

import datetime
import json
import secrets
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from base.email_redaction import REDACTED, redact_credential_body
from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.models import has_xss
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import PASSWORD, SecurityProofCase

# ======================================================================
# Projects, PMS and payroll records: the people a record belongs to keep
# ======================================================================

TODAY = datetime.date.today()
DENIED = "have permission"


def api_client(user):
    client = APIClient()
    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}"
    )
    return client


class ScopingCase(SecurityProofCase):
    def get(self, persona, url, **extra):
        return self.client_as(persona).get(url, **self.HTMX, **extra)

    def assertShows(self, response, text, msg=None):
        self.assertEqual(response.status_code, 200, msg)
        self.assertIn(text, response.content.decode(errors="ignore"), msg)

    def assertHides(self, response, text, msg=None):
        self.assertNotIn(text, response.content.decode(errors="ignore"), msg)


# ----------------------------------------------------------------- projects
class ProjectCase(ScopingCase):
    def make_project(self, title="Secret project", managers=(), members=()):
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
        task.task_members.add(*members)
        return project, stage, task

    def timesheet(self, task, employee, description="worked"):
        from project.models import TimeSheet

        return TimeSheet.objects.create(
            project_id=task.project,
            task_id=task,
            employee_id=employee,
            date=TODAY,
            time_spent="01:00",
            description=description,
        )


class ProjectAndTaskWriteTests(ProjectCase):
    """PMS-50/51/52: update-project, update-task, task-all-archive, task-all-bulk-delete."""

    def test_update_project(self):
        project, _s, _t = self.make_project(managers=[self.manager])
        payload = {
            "status": "new",
            "start_date": TODAY.isoformat(),
            "description": "d",
            "managers": [self.manager.pk],
        }
        url = reverse("update-project", kwargs={"pk": project.pk})
        self.client_as("employee").post(url, {**payload, "title": "X"}, **self.HTMX)
        project.refresh_from_db()
        self.assertEqual(project.title, "Secret project")
        self.client_as("manager_of_one").post(
            url, {**payload, "title": "Renamed"}, **self.HTMX
        )
        project.refresh_from_db()
        self.assertEqual(project.title, "Renamed")

    def test_update_task(self):
        project, stage, task = self.make_project(managers=[self.manager])
        url = reverse("update-task", kwargs={"pk": task.pk})

        def payload(title, manager):
            return {
                "title": title,
                "project": project.pk,
                "stage": stage.pk,
                "description": "d",
                "status": "to_do",
                "allocated_hours": "00:00",
                "sequence": 0,
                "task_managers": [manager.pk],
                "task_members": [manager.pk],
            }

        self.client_as("employee").post(url, payload("X", self.employee), **self.HTMX)
        task.refresh_from_db()
        self.assertEqual(task.title, "Secret project task")
        self.client_as("manager_of_one").post(
            url, payload("Edited", self.manager), **self.HTMX
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Edited")

    def test_task_archive_and_bulk_delete(self):
        from project.models import Task

        _p, _s, task = self.make_project(managers=[self.manager])
        archive = reverse("task-all-archive", kwargs={"task_id": task.pk})
        self.client_as("employee").post(archive, **self.HTMX)
        self.assertTrue(Task.objects.get(pk=task.pk).is_active)
        self.client_as("manager_of_one").post(archive, **self.HTMX)
        self.assertFalse(Task.objects.get(pk=task.pk).is_active)

        ids = {"ids": json.dumps([task.pk])}
        self.client_as("employee").post(reverse("task-all-bulk-delete"), ids)
        self.assertTrue(Task.objects.filter(pk=task.pk).exists())
        self.client_as("manager_of_one").post(reverse("task-all-bulk-delete"), ids)
        self.assertFalse(Task.objects.filter(pk=task.pk).exists())


class ProjectReadAndStatusTests(ProjectCase):
    def test_task_details(self):
        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        url = reverse("task-details", kwargs={"task_id": task.pk})
        self.assertShows(self.get("report", url), "Secret project task")
        self.assertHides(self.get("employee", url), "Secret project task")

    def test_task_detail_view(self):
        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        url = reverse("task-detail-view", kwargs={"pk": task.pk})
        self.assertShows(self.get("report", url), "Secret project task")
        self.assertHides(self.get("employee", url), "Secret project task")

    def test_project_detail_view(self):
        project, _s, _t = self.make_project(managers=[self.manager])
        url = reverse("project-detailed-view", kwargs={"pk": project.pk})
        self.assertShows(self.get("manager_of_one", url), "Secret project")
        self.assertHides(self.get("employee", url), "Secret project")

    def test_task_status_change(self):
        from project.models import Task

        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        url = reverse("update-project-task-status", kwargs={"task_id": task.pk})
        self.client_as("employee").post(url + "?status=completed", **self.HTMX)
        self.assertEqual(Task.objects.get(pk=task.pk).status, "to_do")
        self.client_as("report").post(url + "?status=in_progress", **self.HTMX)
        self.assertEqual(Task.objects.get(pk=task.pk).status, "in_progress")

    def test_project_from_timesheet_needs_add_permission(self):
        from project.models import Project

        payload = {
            "title": "Side project",
            "status": "new",
            "start_date": TODAY.isoformat(),
            "description": "d",
        }
        url = reverse("create-project-time-sheet")
        self.client_as("employee").post(url, payload, **self.HTMX)
        self.assertFalse(Project.objects.filter(title="Side project").exists())
        self.client_as("hr_manager").post(url, payload, **self.HTMX)
        self.assertTrue(Project.objects.filter(title="Side project").exists())


class TimesheetTests(ProjectCase):
    def test_single_view_and_detail_view(self):
        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        sheet = self.timesheet(task, self.report, description="SHEET-NOTE")
        for name, kwargs in (
            ("view-single-time-sheet", {"time_sheet_id": sheet.pk}),
            ("time-sheet-detail-view", {"pk": sheet.pk}),
        ):
            url = reverse(name, kwargs=kwargs)
            with self.subTest(name):
                self.assertShows(self.get("report", url), "SHEET-NOTE")
                self.assertShows(self.get("manager_of_one", url), "SHEET-NOTE")
                self.assertHides(self.get("colleague", url), "SHEET-NOTE")

    def test_bulk_delete(self):
        from project.models import TimeSheet

        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        sheet = self.timesheet(task, self.report)
        ids = {"ids": json.dumps([sheet.pk])}
        self.client_as("employee").post(reverse("time-sheet-bulk-delete"), ids)
        self.assertTrue(TimeSheet.objects.filter(pk=sheet.pk).exists())
        self.client_as("report").post(reverse("time-sheet-bulk-delete"), ids)
        self.assertFalse(TimeSheet.objects.filter(pk=sheet.pk).exists())

    def test_personal_chart_data(self):
        _p, _s, task = self.make_project(managers=[self.manager], members=[self.report])
        self.timesheet(task, self.report)
        url = (
            reverse("personal-time-sheet")
            + f"?emp_id={self.report.pk}&selected=week&year={TODAY.isocalendar()[0]}"
            + f"&week={TODAY.isocalendar()[1]}"
        )
        for persona, allowed in (
            ("report", True),
            ("manager_of_one", True),
            ("employee", False),
        ):
            with self.subTest(persona):
                r = self.client_as(persona).get(url)
                self.assertEqual(r.status_code, 200 if allowed else 403)

    def test_update_cannot_move_an_entry_to_someone_else(self):
        _p, _s, task = self.make_project(
            managers=[self.manager], members=[self.employee]
        )
        sheet = self.timesheet(task, self.employee)
        url = reverse("update-time-sheet", kwargs={"pk": sheet.pk})

        def post(persona, employee, description):
            return self.client_as(persona).post(
                url,
                {
                    "project_id": task.project_id,
                    "task_id": task.pk,
                    "employee_id": employee.pk,
                    "date": TODAY.isoformat(),
                    "time_spent": "02:00",
                    "status": "in_Progress",
                    "description": description,
                },
                **self.HTMX,
            )

        post("employee", self.colleague, "moved")
        sheet.refresh_from_db()
        self.assertEqual(sheet.employee_id, self.employee)
        self.assertEqual(sheet.description, "worked")
        post("employee", self.employee, "own edit")
        sheet.refresh_from_db()
        self.assertEqual(sheet.description, "own edit")


# ---------------------------------------------------------------------- pms
class PmsCase(ScopingCase):
    def objective(self):
        from pms.models import Comment, EmployeeObjective, Objective

        obj = Objective.objects.create(title="Q1 revenue", description="d", duration=30)
        obj.managers.add(self.manager)
        obj.assignees.add(self.colleague)
        emp_obj = EmployeeObjective.objects.create(
            objective_id=obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        comment = Comment.objects.create(
            comment="REVIEW-NOTE",
            employee_id=self.manager,
            employee_objective_id=emp_obj,
        )
        return obj, emp_obj, comment

    def meeting(self):
        from pms.models import Meetings

        meeting = Meetings.objects.create(title="One to one", response="MOM-NOTE")
        Meetings.objects.filter(pk=meeting.pk).update(company_id=self.company_a)
        meeting.manager.add(self.manager)
        meeting.employee_id.add(self.colleague)
        return meeting

    def feedback(self):
        from pms.models import Feedback, Question, QuestionTemplate

        template = QuestionTemplate.objects.create(question_template="Review form")
        question = Question.objects.create(
            question="How did it go?", question_type="1", template_id=template
        )
        feedback = Feedback.objects.create(
            review_cycle="H1 review",
            manager_id=self.manager,
            employee_id=self.colleague,
            question_template_id=template,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=10),
        )
        return feedback, question


class PmsApiDetailTests(PmsCase):
    """PMS-05 / API2-03: the API detail routes."""

    def check(self, url, secret, allowed, refused):
        for user in allowed:
            with self.subTest(url=url, user=user.username):
                r = api_client(user).get(url)
                self.assertEqual(r.status_code, 200)
                self.assertIn(secret, r.content.decode())
        for user in refused:
            with self.subTest(url=url, user=user.username):
                r = api_client(user).get(url)
                self.assertEqual(r.status_code, 404)
                self.assertNotIn(secret, r.content.decode())

    def test_employee_objective_and_comment(self):
        _obj, emp_obj, comment = self.objective()
        allowed = (self.colleague_user, self.manager_user, self.hr_user)
        refused = (self.employee_user, self.report_user)
        self.check(
            f"/api/pms/employee-objective/{emp_obj.pk}/", "Q1 revenue", allowed, refused
        )
        self.check(f"/api/pms/comment/{comment.pk}/", "REVIEW-NOTE", allowed, refused)

    def test_meeting(self):
        meeting = self.meeting()
        self.check(
            f"/api/pms/meetings/{meeting.pk}/",
            "MOM-NOTE",
            (self.colleague_user, self.manager_user, self.hr_user),
            (self.employee_user,),
        )

    def test_feedback(self):
        feedback, _q = self.feedback()
        self.check(
            f"/api/pms/feedback/{feedback.pk}/",
            "H1 review",
            (self.colleague_user, self.manager_user, self.hr_user),
            (self.employee_user,),
        )

    def test_anonymous_feedback_is_for_its_author(self):
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback.objects.create(
            feedback_subject="ANON-SUBJECT",
            based_on="employee",
            employee_id=self.employee,
            anonymous_feedback_id=str(self.colleague_user.id),
        )
        self.check(
            f"/api/pms/anonymous-feedback/{fb.pk}/",
            "ANON-SUBJECT",
            (self.colleague_user, self.hr_user),
            (self.report_user,),
        )


class PmsWebTests(PmsCase):
    def test_meeting_pages(self):
        meeting = self.meeting()
        for name, kwargs in (
            ("meeting-single-view", {"id": meeting.pk}),
            ("meetings-detail-view", {"pk": meeting.pk}),
        ):
            url = reverse(name, kwargs=kwargs)
            if name == "meeting-single-view":
                # the page's prev/next links need the list it was opened from
                url += f"?requests_ids=[{meeting.pk}]"
            with self.subTest(name):
                self.assertShows(self.get("colleague", url), "One to one")
                self.assertShows(self.get("manager_of_one", url), "One to one")
                self.assertHides(self.get("employee", url), "One to one")

    def test_meeting_edit_and_minutes(self):
        from pms.models import Meetings

        meeting = self.meeting()
        url = reverse("add-response", kwargs={"id": meeting.pk})
        self.client_as("employee").post(url, {"response": "forged"}, **self.HTMX)
        self.assertEqual(Meetings.objects.get(pk=meeting.pk).response, "MOM-NOTE")
        self.client_as("manager_of_one").post(url, {"response": "agreed"}, **self.HTMX)
        self.assertEqual(Meetings.objects.get(pk=meeting.pk).response, "agreed")

        update = reverse("update-meeting", kwargs={"pk": meeting.pk})
        self.assertIn(DENIED, self.get("employee", update).content.decode())
        self.assertNotIn(DENIED, self.get("manager_of_one", update).content.decode())

    def test_creating_a_meeting_needs_the_add_permission(self):
        url = reverse("create-meeting")
        self.assertIn(DENIED, self.get("employee", url).content.decode())
        self.assertNotIn(DENIED, self.get("hr_manager", url).content.decode())

    def test_objective_comment(self):
        from pms.models import Comment

        _obj, emp_obj, _c = self.objective()
        url = reverse("objective-detailed-view-comment", kwargs={"id": emp_obj.pk})
        self.client_as("employee").post(url, {"comment": "intruder"}, **self.HTMX)
        self.assertFalse(Comment.objects.filter(comment="intruder").exists())
        self.client_as("colleague").post(url, {"comment": "mine"}, **self.HTMX)
        self.assertTrue(Comment.objects.filter(comment="mine").exists())

    def test_objective_bulk_archive(self):
        from pms.models import EmployeeObjective

        _obj, emp_obj, _c = self.objective()
        url = reverse("objective-bulk-archive") + "?is_active=False"
        ids = {"ids": json.dumps([emp_obj.pk])}
        self.client_as("employee").post(url, ids)
        self.assertFalse(EmployeeObjective.objects.get(pk=emp_obj.pk).archive)
        self.client_as("manager_of_one").post(url, ids)
        self.assertTrue(EmployeeObjective.objects.get(pk=emp_obj.pk).archive)

    def test_feedback_bulk_archive(self):
        from pms.models import Feedback

        feedback, _q = self.feedback()
        url = reverse("feedback-bulk-archive") + "?is_active=False"
        ids = {"ids": json.dumps([feedback.pk])}
        self.client_as("employee").post(url, ids)
        self.assertFalse(Feedback.objects.get(pk=feedback.pk).archive)
        self.client_as("manager_of_one").post(url, ids)
        self.assertTrue(Feedback.objects.get(pk=feedback.pk).archive)

    def test_feedback_answer(self):
        from pms.models import Answer

        feedback, question = self.feedback()
        url = reverse("feedback-answer-post", kwargs={"id": feedback.pk})
        self.client_as("employee").post(url, {f"answer{question.pk}": "forged"})
        self.assertFalse(Answer.objects.filter(employee_id=self.employee).exists())
        self.client_as("colleague").post(url, {f"answer{question.pk}": "honest"})
        self.assertTrue(Answer.objects.filter(employee_id=self.colleague).exists())

    def test_share_feedback(self):
        feedback, _q = self.feedback()
        url = reverse("share-feedback", kwargs={"pk": feedback.pk})
        self.assertIn(DENIED, self.get("employee", url).content.decode())
        self.assertNotIn(DENIED, self.get("colleague", url).content.decode())

    def test_anonymous_feedback_edit_and_view(self):
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback.objects.create(
            feedback_subject="ANON-SUBJECT",
            based_on="general",
            feedback_description="d",
            anonymous_feedback_id=str(self.colleague_user.id),
        )
        view = reverse("single-anonymous-feedback-view", kwargs={"pk": fb.pk})
        self.assertShows(self.get("colleague", view), "ANON-SUBJECT")
        self.assertHides(self.get("employee", view), "ANON-SUBJECT")

        edit = reverse("edit-anonymous-feedback", kwargs={"pk": fb.pk})
        payload = {
            "feedback_subject": "Taken over",
            "based_on": "general",
            "feedback_description": "d",
            "status": "On Track",
        }
        self.client_as("employee").post(edit, payload, **self.HTMX)
        fb.refresh_from_db()
        self.assertEqual(fb.feedback_subject, "ANON-SUBJECT")
        self.assertEqual(fb.anonymous_feedback_id, str(self.colleague_user.id))
        self.client_as("colleague").post(
            edit, {**payload, "feedback_subject": "Reworded"}, **self.HTMX
        )
        fb.refresh_from_db()
        self.assertEqual(fb.feedback_subject, "Reworded")
        self.assertEqual(fb.anonymous_feedback_id, str(self.colleague_user.id))


# ------------------------------------------------------------------ payroll
class PayrollCase(ScopingCase):
    def claim(self, owner, status="requested", title="Taxi"):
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


class PayrollTests(PayrollCase):
    def test_reimbursement_update(self):
        """PAY-04: the owner edits a pending claim; nobody else can take it."""
        claim = self.claim(self.colleague)
        url = reverse("reimbursement-update", kwargs={"pk": claim.pk})

        def post(persona, title):
            self.client_as(persona).post(
                url,
                {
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
            claim.refresh_from_db()

        post("employee", "Mine now")
        self.assertEqual((claim.title, claim.employee_id), ("Taxi", self.colleague))
        post("colleague", "Edited")
        self.assertEqual((claim.title, claim.employee_id), ("Edited", self.colleague))

    def test_asset_fine(self):
        """PAY-02: a fine is created by payroll, not by a colleague."""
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
            asset_tracking_id="LT-SCOPE-1",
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

    def test_claim_comments(self):
        from payroll.models.models import ReimbursementrequestComment

        claim = self.claim(self.colleague)
        add = reverse("payroll-request-add-comment", kwargs={"payroll_id": claim.pk})
        self.client_as("employee").post(add, {"comment": "intruder"}, **self.HTMX)
        self.assertFalse(
            ReimbursementrequestComment.objects.filter(comment="intruder").exists()
        )
        self.client_as("colleague").post(
            add, {"comment": "receipt attached"}, **self.HTMX
        )
        self.assertTrue(
            ReimbursementrequestComment.objects.filter(
                comment="receipt attached"
            ).exists()
        )
        view = reverse("payroll-request-view-comment", kwargs={"payroll_id": claim.pk})
        self.assertShows(self.get("colleague", view), "receipt attached")
        self.assertShows(self.get("payroll_manager", view), "receipt attached")
        self.assertHides(self.get("employee", view), "receipt attached")

    def test_single_allowance_view(self):
        from payroll.models.models import Allowance

        allowance = Allowance.objects.create(
            title="Hardship pay", is_fixed=True, amount=1
        )
        url = reverse("single-allowance-view", kwargs={"allowance_id": allowance.pk})
        self.assertShows(self.get("payroll_manager", url), "Hardship pay")
        self.assertHides(self.get("employee", url), "Hardship pay")

    def test_assigned_leaves(self):
        url = reverse("get-assigned-leaves") + f"?employeeId={self.colleague.pk}"
        self.assertEqual(self.client_as("colleague").get(url).status_code, 200)
        self.assertEqual(self.client_as("payroll_manager").get(url).status_code, 200)
        self.assertEqual(self.client_as("employee").get(url).status_code, 403)


# ======================================================================
# Projects, tasks, asset fines and reimbursements: more than a login.
# ======================================================================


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


# ======================================================================
# Proof tests, group 4: helpdesk, pms, project, payroll, API reads, stored XSS.
# ======================================================================

# Payloads that execute in the browser (hyperscript and htmx are on every page)
# but contain none of the patterns has_xss looks for.
HYPERSCRIPT = '<b _="on load call alert(1)">x</b>'
HTMX_ON = '<b hx-on::load="alert(1)">x</b>'
HTMX_TRIGGER = '<div hx-post="/x/" hx-trigger="load">x</div>'


def _png_1px():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buf, format="PNG")
    return buf.getvalue()


XSS_PAYLOADS = (HYPERSCRIPT, HTMX_ON, HTMX_TRIGGER)
# Fragments that must never reach a rendered page verbatim.
XSS_MARKERS = ('_="on load', "hx-on::load=", 'hx-trigger="load"')


class G4ProofTests(SecurityProofCase):
    # ------------------------------------------------------------------ H4
    def test_exploit_H4_has_xss_flags_htmx_and_hyperscript(self):
        """Attacker stores a hyperscript/htmx attribute payload that has_xss lets through."""
        for payload in XSS_PAYLOADS:
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload), f"has_xss passes {payload!r}")

    def test_exploit_H4_REC01_applicant_name(self):
        """Anonymous applicant submits a name with an htmx/hyperscript attribute that reaches the recruiter's list."""
        from horilla.testkit.factories import make_recruitment
        from recruitment.models import Candidate

        rec = make_recruitment(company=self.company_a, title="Open role")
        rec.is_published = True
        rec.save()
        client = self.client_as("anonymous")
        url = reverse("application-form") + f"?recruitmentId={rec.id}"

        def apply(name, email):
            return client.post(
                url,
                {
                    "name": name,
                    "email": email,
                    "mobile": "9999999999",
                    "recruitment_id": rec.id,
                    "job_position_id": rec.job_position_id.id,
                    "gender": "male",
                    "referral_source": "job_board",
                    "resume": SimpleUploadedFile(
                        "cv.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
                    ),
                    "profile": SimpleUploadedFile(
                        "p.png", _png_1px(), content_type="image/png"
                    ),
                },
            )

        # Control: a benign application must go through, or the test proves nothing.
        resp = apply("Plain Applicant", "plain@ok.test")
        self.assertTrue(
            Candidate.objects.filter(email="plain@ok.test").exists(),
            "harness problem: benign application was not stored: "
            f"{resp.status_code} {[str(m) for m in getattr(resp, 'context', None) and resp.context.get('messages', []) or []]}",
        )
        for i, payload in enumerate((HYPERSCRIPT, HTMX_ON)):
            apply(payload, f"applicant{i}@evil.test")
        stored = list(
            Candidate.objects.filter(email__endswith="@evil.test").values_list(
                "name", flat=True
            )
        )
        if not stored:
            return  # refused at save: secure
        # Stored: it must at least be neutralised when the recruiter views it.
        r = self.client_as("hr_manager").get(reverse("list-candidate"), **self.HTMX)
        body = r.content.decode(errors="ignore")
        self.assertIn(
            "Plain Applicant", body, "harness problem: candidate list not rendered"
        )
        for marker in XSS_MARKERS:
            self.assertNotIn(marker, body, f"applicant name rendered raw: {marker}")

    def test_exploit_H4_shift_request_description(self):
        """Employee saves a shift request whose description carries a hyperscript/htmx payload."""
        from base.models import ShiftRequest
        from horilla.testkit import make_shift

        shift = make_shift("Night")
        refused = 0
        for payload in XSS_PAYLOADS:
            req = ShiftRequest(
                employee_id=self.employee,
                shift_id=shift,
                requested_date=TODAY,
                requested_till=TODAY,
                description=payload,
            )
            try:
                req.save()
            except ValidationError:
                refused += 1
        self.assertEqual(
            refused,
            len(XSS_PAYLOADS),
            f"{len(XSS_PAYLOADS) - refused} XSS payload(s) stored in ShiftRequest.description",
        )

    # ----------------------------------------------------------- H11 PMS-30
    def test_exploit_H11(self):
        """Employee claims a ticket raised to another department via claim-ticket/<id>/."""
        from base.models import Department
        from helpdesk.models import Ticket, TicketType

        dept = Department.objects.create(department="Legal")
        ttype = TicketType.objects.create(
            title="Grievance", type="complaint", prefix="GRV"
        )
        ticket = Ticket.objects.create(
            title="Private grievance",
            employee_id=self.colleague,
            ticket_type=ttype,
            description="confidential",
            assigning_type="department",
            raised_on=str(dept.id),
        )
        response = self.client_as("employee").post(
            reverse("claim-ticket", kwargs={"id": ticket.id})
        )
        self.assertNotEqual(response.status_code, 405)
        ticket.refresh_from_db()
        self.assertNotIn(
            self.employee,
            ticket.assigned_to.all(),
            "employee claimed someone else's ticket",
        )

    # ----------------------------------------------------------- H12 PMS-03
    def _objective(self):
        from pms.models import EmployeeObjective, KeyResult, Objective

        kr = KeyResult.objects.create(
            title="KR", description="kr", progress_type="%", duration=30
        )
        obj = Objective.objects.create(
            title="Q1 revenue", description="desc", duration=30
        )
        obj.managers.add(self.manager)
        obj.assignees.add(self.colleague)
        obj.key_result_id.add(kr)
        emp_obj = EmployeeObjective.objects.create(
            objective_id=obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        return obj, emp_obj, kr

    def test_exploit_H12(self):
        """Employee posts objective-update/<id>/ to make himself manager and drop the colleague's objective."""
        from pms.models import EmployeeObjective

        obj, emp_obj, kr = self._objective()
        self.client_as("employee").post(
            reverse("objective-update", kwargs={"pk": obj.id}),
            {
                "title": "Hijacked",
                "description": "desc",
                "managers": [self.employee.id],
                "assignees": [self.employee.id],
                "key_result_id": [kr.id],
                "duration": 30,
                "duration_unit": "days",
                "start_date": TODAY.isoformat(),
            },
            **self.HTMX,
        )
        obj.refresh_from_db()
        with self.subTest("title"):
            self.assertEqual(obj.title, "Q1 revenue", "objective title rewritten")
        with self.subTest("managers"):
            self.assertNotIn(
                self.employee, obj.managers.all(), "employee made himself manager"
            )
        with self.subTest("assignee removal"):
            self.assertTrue(
                EmployeeObjective.objects.filter(pk=emp_obj.pk).exists(),
                "colleague's employee objective deleted",
            )

    # ------------------------------------------------------- PMS-50/51/52
    def _project(self):
        from project.models import Project, ProjectStage, Task

        project = Project.objects.create(
            title="Secret project", status="new", start_date=TODAY, description="d"
        )
        Project.objects.filter(pk=project.pk).update(company_id=self.company_a)
        project.refresh_from_db()
        project.managers.add(self.manager)
        stage = ProjectStage.objects.filter(project=project).first()
        task = Task.objects.create(
            title="Secret task", project=project, stage=stage, description="d"
        )
        task.task_managers.add(self.manager)
        return project, stage, task

    def test_exploit_PMS50(self):
        """Employee posts update-project/<id>/ to rename a project and add himself as manager."""
        project, _stage, _task = self._project()
        self.client_as("employee").post(
            reverse("update-project", kwargs={"pk": project.id}),
            {
                "title": "Hijacked project",
                "status": "new",
                "start_date": TODAY.isoformat(),
                "description": "d",
                "managers": [self.employee.id],
            },
            **self.HTMX,
        )
        project.refresh_from_db()
        self.assertEqual(project.title, "Secret project", "project rewritten")
        self.assertNotIn(
            self.employee, project.managers.all(), "employee became project manager"
        )

    def test_exploit_PMS51(self):
        """Employee posts update-task/<id>/ to rename a task and add himself as task manager."""
        project, stage, task = self._project()
        self.client_as("employee").post(
            reverse("update-task", kwargs={"pk": task.id}),
            {
                "title": "Hijacked task",
                "project": project.id,
                "stage": stage.id,
                "description": "d",
                "status": "to_do",
                "allocated_hours": "00:00",
                "sequence": 0,
                "task_managers": [self.employee.id],
                "task_members": [self.employee.id],
            },
            **self.HTMX,
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Secret task", "task rewritten")
        self.assertNotIn(
            self.employee, task.task_managers.all(), "employee became task manager"
        )

    def test_exploit_PMS52(self):
        """Employee bulk-deletes and archives a task he has nothing to do with."""
        from project.models import Task

        _project, _stage, task = self._project()
        client = self.client_as("employee")
        with self.subTest("archive toggle"):
            client.post(
                reverse("task-all-archive", kwargs={"task_id": task.id}), **self.HTMX
            )
            self.assertTrue(
                Task.objects.get(pk=task.pk).is_active,
                "employee archived someone else's task",
            )
        with self.subTest("bulk delete"):
            client.post(reverse("task-all-bulk-delete"), {"ids": json.dumps([task.id])})
            self.assertTrue(
                Task.objects.filter(pk=task.pk).exists(),
                "employee deleted someone else's task",
            )

    # ------------------------------------------------- PMS-05 / API2-03
    def test_exploit_PMS05(self):
        """Employee reads a colleague's objective and comment through the PMS API detail routes."""
        from pms.models import Comment

        _obj, emp_obj, _kr = self._objective()
        comment = Comment.objects.create(
            comment="CONFIDENTIAL-REVIEW-NOTE",
            employee_id=self.colleague,
            employee_objective_id=emp_obj,
        )
        client = api_client(self.employee_user)
        for url, secret in (
            (f"/api/pms/employee-objective/{emp_obj.pk}/", "Q1 revenue"),
            (f"/api/pms/comment/{comment.pk}/", "CONFIDENTIAL-REVIEW-NOTE"),
        ):
            with self.subTest(url=url):
                r = client.get(url)
                self.assertIn(
                    r.status_code, (403, 404), f"{url} returned {r.status_code}"
                )
                self.assertNotLeaked(r, secret)

    def _meeting(self):
        from pms.models import Meetings

        meeting = Meetings.objects.create(
            title="Layoff planning", response="MOM-SECRET"
        )
        Meetings.objects.filter(pk=meeting.pk).update(company_id=self.company_a)
        meeting.manager.add(self.manager)
        meeting.employee_id.add(self.colleague)
        return meeting

    def test_exploit_API2_03(self):
        """Employee who is not a participant reads a 1:1 meeting and its minutes via /api/pms/meetings/<pk>/."""
        meeting = self._meeting()
        r = api_client(self.employee_user).get(f"/api/pms/meetings/{meeting.pk}/")
        self.assertIn(
            r.status_code,
            (403, 404),
            f"non-participant meeting detail returned {r.status_code}",
        )
        self.assertNotLeaked(r, "MOM-SECRET")

    def test_exploit_PMS05_cross_company(self):
        """NOT REPRODUCED: other-company employee reads company A PMS records by id; the JWT auth class sets the company context and the HorillaCompanyManager on Meetings/EmployeeObjective/Comment hides them (404)."""
        from pms.models import Comment

        meeting = self._meeting()
        _obj, emp_obj, _kr = self._objective()
        comment = Comment.objects.create(
            comment="XCO-NOTE",
            employee_id=self.colleague,
            employee_objective_id=emp_obj,
        )
        client = api_client(self.other_user)
        for url in (
            f"/api/pms/meetings/{meeting.pk}/",
            f"/api/pms/employee-objective/{emp_obj.pk}/",
            f"/api/pms/comment/{comment.pk}/",
        ):
            with self.subTest(url=url):
                r = client.get(url)
                self.assertIn(
                    r.status_code, (403, 404), f"{url} returned {r.status_code}"
                )
                self.assertNotLeaked(r, "MOM-SECRET", "XCO-NOTE", "Q1 revenue")

    # ------------------------------------------------- API2-02 / PMS-01
    def test_exploit_API2_02(self):
        """Recipient (and any employee) reads the author's user id off anonymous feedback via the API."""
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback.objects.create(
            feedback_subject="About you",
            based_on="employee",
            employee_id=self.employee,
            anonymous_feedback_id=str(self.colleague_user.id),
        )
        author = str(self.colleague_user.id)

        def leaked(item):
            return str(item.get("anonymous_feedback_id")) == author

        r = api_client(self.employee_user).get("/api/pms/anonymous-feedback/")
        results = r.json().get("results", []) if r.status_code == 200 else []
        self.assertFalse(
            any(leaked(i) for i in results), "list exposes the author's user id"
        )

        for user in (self.employee_user, self.report_user):
            r = api_client(user).get(f"/api/pms/anonymous-feedback/{fb.pk}/")
            if r.status_code == 200:
                self.assertFalse(
                    leaked(r.json()),
                    f"detail exposes the author's user id to {user.username}",
                )

    # -------------------------------------------------------------- PAY-04
    def test_exploit_PAY04(self):
        """Employee edits a colleague's pending reimbursement by id and takes it over."""
        from payroll.models.models import Reimbursement

        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title="Colleague taxi",
                    type="reimbursement",
                    employee_id=self.colleague,
                    allowance_on=TODAY,
                    attachment="x.pdf",
                    amount=100,
                    description="taxi",
                    status="requested",
                )
            ]
        )
        claim = Reimbursement.objects.get(title="Colleague taxi")
        self.client_as("employee").post(
            reverse("reimbursement-update", kwargs={"pk": claim.pk}),
            {
                "title": "Mine now",
                "type": "reimbursement",
                "allowance_on": TODAY.isoformat(),
                "amount": 5000,
                "description": "taxi",
                "attachment": SimpleUploadedFile(
                    "r.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
                ),
            },
            **self.HTMX,
        )
        claim.refresh_from_db()
        self.assertEqual(
            claim.employee_id, self.colleague, "claim re-owned by attacker"
        )
        self.assertEqual(claim.title, "Colleague taxi", "claim title changed")
        self.assertEqual(claim.amount, 100, "claim amount changed")

    # -------------------------------------------------------------- PAY-02
    def test_exploit_PAY02(self):
        """Employee creates an asset fine (payslip deduction) against a colleague."""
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
            asset_tracking_id="LT-PROOF-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=cat,
            asset_status="In use",
        )
        client = self.client_as("employee")
        session = client.session
        session["selected_company"] = str(self.company_a.id)
        session.save()
        client.post(
            reverse("asset-fine")
            + f"?asset_id={asset.id}&employee_id={self.colleague.id}",
            {
                "title": "Fine",
                "loan_amount": 99999,
                "provided_date": TODAY.isoformat(),
                "description": "x",
                "installments": 1,
                "installment_start_date": TODAY.isoformat(),
                "installment_amount": 99999,
            },
            **self.HTMX,
        )
        self.assertFalse(
            LoanAccount.objects.filter(
                employee_id=self.colleague, type="fine"
            ).exists(),
            "employee created a fine against a colleague",
        )

    # ------------------------------------------------------------- API1-03
    def test_exploit_API1_03(self):
        """Employee PUTs his own bank record with employee_id of a colleague who has none."""
        from employee.models import EmployeeBankDetails

        bank = EmployeeBankDetails.objects.create(
            employee_id=self.employee,
            bank_name="AttackerBank",
            account_number="ATTACKER-ACC-1",
            branch="B",
            country="C",
            any_other_code1="X",
        )
        api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            {
                "employee_id": self.colleague.id,
                "bank_name": "AttackerBank",
                "account_number": "ATTACKER-ACC-1",
                "branch": "B",
                "country": "C",
                "any_other_code1": "X",
            },
            format="json",
        )
        bank.refresh_from_db()
        self.assertEqual(
            bank.employee_id, self.employee, "bank record re-pointed to colleague"
        )
        self.assertFalse(
            EmployeeBankDetails.objects.filter(employee_id=self.colleague).exists(),
            "colleague now has the attacker's bank account",
        )


# ======================================================================
# Positive and negative checks for the WS-I/WS-L fixes: the legitimate actor
# ======================================================================


class BankDetailsApiTests(SecurityProofCase):
    def _bank(self, employee, number):
        return EmployeeBankDetails.objects.create(
            employee_id=employee,
            bank_name="Bank",
            account_number=number,
            branch="B",
            country="C",
            any_other_code1="X",
        )

    def _payload(self, employee, **extra):
        data = {
            "employee_id": employee.id,
            "bank_name": "New Bank",
            "account_number": "ACC-NEW",
            "branch": "B",
            "country": "C",
            "any_other_code1": "X",
        }
        data.update(extra)
        return data

    def test_owner_updates_own_record(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.employee),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        bank.refresh_from_db()
        self.assertEqual(bank.bank_name, "New Bank")

    def test_owner_cannot_move_record(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)
        bank.refresh_from_db()
        self.assertEqual(bank.employee_id, self.employee)

    def test_manager_updates_report_but_cannot_move_it(self):
        bank = self._bank(self.report, "ACC-REPORT")
        client = api_client(self.manager_user)
        resp = client.put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.report),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        resp = client.put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.manager),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)
        bank.refresh_from_db()
        self.assertEqual(bank.employee_id, self.report)

    def test_unrelated_employee_refused(self):
        bank = self._bank(self.colleague, "ACC-COLL")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_permission_holder_may_reassign(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.hr_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)


class AnonymousFeedbackApiTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from pms.models import AnonymousFeedback

        cls.feedback = AnonymousFeedback.objects.create(
            feedback_subject="About employee",
            based_on="employee",
            employee_id=cls.employee,
            anonymous_feedback_id=str(cls.colleague_user.id),
        )

    def test_recipient_reads_without_author(self):
        client = api_client(self.employee_user)
        resp = client.get(f"/api/pms/anonymous-feedback/{self.feedback.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("anonymous_feedback_id", resp.json())
        resp = client.get("/api/pms/anonymous-feedback/")
        ids = [item["id"] for item in resp.json()["results"]]
        self.assertIn(self.feedback.pk, ids)

    def test_author_sees_own_feedback(self):
        resp = api_client(self.colleague_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("anonymous_feedback_id", resp.json())

    def test_unrelated_employee_refused(self):
        resp = api_client(self.report_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 404)
        resp = api_client(self.report_user).get("/api/pms/anonymous-feedback/")
        self.assertEqual(resp.json()["results"], [])

    def test_permission_holder_reads_the_feedback_without_the_author(self):
        resp = api_client(self.hr_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["id"], self.feedback.pk)
        self.assertNotIn("anonymous_feedback_id", resp.json())


class CandidateSerializerTests(SecurityProofCase):
    def test_portal_password_hash_never_returned(self):
        rec = make_recruitment(company=self.company_a, title="Serializer opening")
        cand = make_candidate(recruitment=rec, email="cand@test.horilla")
        cand.issue_portal_password("Secret-123")
        resp = api_client(self.super_user).get(f"/api/recruitment/candidate/{cand.pk}/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertNotIn("portal_password", resp.json())
        self.assertIn("email", resp.json())

    def test_recruitment_detail_follows_list_scope(self):
        rec = make_recruitment(company=self.company_a, title="Scoped opening")
        self.assertEqual(
            api_client(self.employee_user)
            .get(f"/api/recruitment/recruitment/{rec.pk}/")
            .status_code,
            404,
        )
        self.assertEqual(
            api_client(self.hr_user)
            .get(f"/api/recruitment/recruitment/{rec.pk}/")
            .status_code,
            200,
        )


class OnboardingPortalTests(SecurityProofCase):
    ACCOUNT = "ACCT-PORTAL-99887766"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        email = "portalhire@test.horilla"
        cls.hire_user = make_user(email, password=PASSWORD, email=email)
        cls.hire = make_employee(
            company=cls.company_a,
            email=email,
            user=cls.hire_user,
            first_name="Portal",
            last_name="Hire",
        )
        rec = make_recruitment(company=cls.company_a, title="Portal opening")
        cls.candidate = make_candidate(
            recruitment=rec, email=email, name="Portal Hire", hired=True
        )
        cls.candidate.converted_employee_id = cls.hire
        cls.candidate.save()

    def _portal(self, **kw):
        from onboarding.models import OnboardingPortal

        token = secrets.token_hex(15)
        # The steps up to the bank details are done: the portal made this account.
        kw = {
            "candidate_id": self.candidate,
            "count": 3,
            "account_id": self.hire_user,
            **kw,
        }
        return OnboardingPortal.objects.create(token=token, **kw)

    def _bank_post(self, token):
        return self.client_as("anonymous").post(
            f"/onboarding/employee-bank-details/{token}/",
            {
                "bank_name": "Hire Bank",
                "account_number": self.ACCOUNT,
                "branch": "Main",
                "address": "1 Bank St",
                "any_other_code1": "IFSC1",
            },
        )

    def test_open_portal_saves_bank_details_once(self):
        portal = self._portal()
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        self._bank_post(portal.token)
        self.assertTrue(
            EmployeeBankDetails.objects.filter(
                employee_id=self.hire, account_number=self.ACCOUNT
            ).exists()
        )
        portal.refresh_from_db()
        self.assertTrue(portal.used)
        # Completed: the link is dead for reads and writes.
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertNotIn(self.ACCOUNT, resp.content.decode())
        self.client_as("anonymous").post(
            f"/onboarding/employee-bank-details/{portal.token}/",
            {
                "bank_name": "X",
                "account_number": "OTHER-1",
                "branch": "X",
                "address": "X",
                "any_other_code1": "X",
            },
        )
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number="OTHER-1").exists()
        )

    def test_existing_account_number_is_masked(self):
        EmployeeBankDetails.objects.create(
            employee_id=self.hire,
            bank_name="Hire Bank",
            account_number=self.ACCOUNT,
            branch="Main",
            any_other_code1="I",
        )
        portal = self._portal()
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertNotIn(self.ACCOUNT, body)
        self.assertIn(self.ACCOUNT[-4:], body)

    def test_expired_portal_refused(self):
        portal = self._portal()
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=15)
        )
        for path in ("employee-bank-details", "user-creation", "profile-view"):
            resp = self.client_as("anonymous").get(
                f"/onboarding/{path}/{portal.token}/"
            )
            self.assertTemplateUsed(resp, "404.html")
        self._bank_post(portal.token)
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number=self.ACCOUNT).exists()
        )

    @override_settings(ONBOARDING_PORTAL_TOKEN_DAYS=30)
    def test_expiry_is_configurable(self):
        portal = self._portal()
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=15)
        )
        portal.refresh_from_db()
        self.assertTrue(portal.is_open())

    def test_reissue_restarts_expiry(self):
        portal = self._portal(used=True)
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=40)
        )
        portal.refresh_from_db()
        self.assertFalse(portal.is_open())
        portal.issue_token(secrets.token_hex(15))
        portal.save()
        portal.refresh_from_db()
        self.assertTrue(portal.is_open())
        self.assertEqual(portal.count, 0)

    def test_fresh_portal_first_step_works(self):
        candidate = make_candidate(
            recruitment=self.candidate.recruitment_id, email="fresh@cand.test"
        )
        portal = self._portal(candidate_id=candidate, count=0, account_id=None)
        resp = self.client_as("anonymous").get(
            f"/onboarding/user-creation/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateNotUsed(resp, "404.html")

    def test_mail_log_redacts_portal_link(self):
        body = '<a href="https://hr.example/onboarding/user-creation/abcdef0123/">Start</a>'
        logged = redact_credential_body("Congratulations on your selection!", body)
        self.assertNotIn("abcdef0123", logged)
        self.assertIn(REDACTED, logged)


class SalaryFilterTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            basic_salary=73000
        )

    def _ids(self, persona, **params):
        resp = self.client_as(persona).get("/employee/employee-widget-filter/", params)
        self.assertEqual(resp.status_code, 200)
        return set(resp.json()["ids"])

    def test_permission_holder_filters_by_salary(self):
        inside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        outside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertIn(self.colleague.pk, inside)
        self.assertNotIn(self.colleague.pk, outside)

    def test_salary_filter_ignored_without_permission(self):
        inside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        outside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertEqual(inside, outside)


class OffboardingScopeTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import Offboarding, OffboardingStage

        cls.off = Offboarding.objects.create(
            title="Team exit", description="x", company_id=cls.company_a
        )
        cls.off.managers.add(cls.manager)
        cls.notice = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="notice_period"
        )
        cls.handover = OffboardingStage.objects.create(
            title="Handover", type="handover", offboarding_id=cls.off
        )
        cls.archived = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="archived"
        )

    def _add(self, persona, employee):
        today = date.today()
        return self.client_as(persona).post(
            f"/offboarding/add-offboarding-employee/?stage_id={self.notice.pk}",
            {
                "employee_id": employee.pk,
                "stage_id": self.notice.pk,
                "notice_period_starts": today.isoformat(),
                "notice_period_ends": (today + timedelta(days=30)).isoformat(),
            },
            **self.HTMX,
        )

    def _exists(self, employee):
        from offboarding.models import OffboardingEmployee

        return OffboardingEmployee.objects.filter(employee_id=employee).exists()

    def test_offboarding_manager_adds_regular_employee(self):
        self._add("manager_of_one", self.report)
        self.assertTrue(self._exists(self.report))

    def test_offboarding_manager_cannot_add_superuser(self):
        self._add("manager_of_one", self.superuser)
        self.assertFalse(self._exists(self.superuser))

    def test_unrelated_employee_cannot_add(self):
        self._add("employee", self.colleague)
        self.assertFalse(self._exists(self.colleague))

    def test_permission_holder_adds(self):
        self._add("hr_manager", self.colleague)
        self.assertTrue(self._exists(self.colleague))

    def _move(self, persona, oe, stage):
        return self.client_as(persona).post(
            "/offboarding/offboarding-change-stage/",
            {"employee_ids": oe.pk, "stage_id": stage.pk},
            **self.HTMX,
        )

    def test_manager_moves_between_ordinary_stages_but_not_to_archived(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=self.notice
        )
        self._move("manager_of_one", oe, self.handover)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.handover)
        self._move("manager_of_one", oe, self.archived)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.handover)
        self.assertTrue(Employee.objects.entire().get(pk=self.report.pk).is_active)

    def test_permission_holder_archives(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.colleague, stage_id=self.notice
        )
        self._move("hr_manager", oe, self.archived)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.archived)
        self.assertFalse(Employee.objects.entire().get(pk=self.colleague.pk).is_active)

    def test_unrelated_employee_cannot_move(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.colleague, stage_id=self.notice
        )
        self._move("employee", oe, self.handover)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.notice)


# ======================================================================
# PMS per-record writes: the people a record belongs to (or holders of the
# ======================================================================


class PmsRecordWriteCase(SecurityProofCase):
    def setUp(self):
        from pms.models import (
            Comment,
            EmployeeBonusPoint,
            EmployeeKeyResult,
            EmployeeObjective,
            Feedback,
            KeyResult,
            Meetings,
            Objective,
            QuestionTemplate,
        )

        Objective.objects.create(title="Other", description="d", duration=5)
        self.kr = KeyResult.objects.create(
            company_id=self.company_a,
            title="KR",
            description="kr",
            progress_type="%",
            duration=30,
        )
        self.obj = Objective.objects.create(
            title="Q1 revenue",
            description="desc",
            duration=30,
            company_id=self.company_a,
        )
        self.obj.managers.add(self.manager)
        self.obj.assignees.add(self.colleague)
        self.obj.key_result_id.add(self.kr)
        self.emp_obj = EmployeeObjective.objects.create(
            objective_id=self.obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.ekr = EmployeeKeyResult.objects.create(
            employee_objective_id=self.emp_obj,
            key_result_id=self.kr,
            start_value=0,
            current_value=0,
            target_value=10,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.comment = Comment.objects.create(
            comment="note",
            employee_id=self.colleague,
            employee_objective_id=self.emp_obj,
        )
        self.meeting = Meetings.objects.create(title="1:1", response="mom")
        Meetings.objects.filter(pk=self.meeting.pk).update(company_id=self.company_a)
        self.meeting.manager.add(self.manager)
        self.meeting.employee_id.add(self.colleague)
        self.template = QuestionTemplate.objects.create(question_template="Tpl")
        self.template.company_id.add(self.company_a)
        self.feedback = Feedback.objects.create(
            question_template_id=self.template,
            review_cycle="Cycle",
            employee_id=self.colleague,
            manager_id=self.manager,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.bonus = EmployeeBonusPoint.objects.create(
            employee_id=self.colleague, bonus_point=5, based_on="x"
        )

    def web(self, persona, name, kwargs=None, data=None, method="post"):
        client = self.client_as(persona)
        from django.urls import NoReverseMatch

        kwargs = kwargs or {}
        candidates = [kwargs]
        if len(kwargs) == 1:
            value = next(iter(kwargs.values()))
            candidates += [{"pk": value}, {"id": value}]
        for candidate in candidates:
            try:
                url = reverse(name, kwargs=candidate)
                break
            except NoReverseMatch:
                continue
        else:
            raise NoReverseMatch(name)
        return getattr(client, method)(url, data or {}, **self.HTMX)


def snapshot():
    """Every pms row with its many-to-many links, to see whether a request wrote."""
    from django.apps import apps
    from django.forms.models import model_to_dict

    state = {}
    for model in apps.get_app_config("pms").get_models():
        for row in model._base_manager.all():
            state[(model.__name__, row.pk)] = repr(model_to_dict(row))
    return state


class WebWriteProbe(PmsRecordWriteCase):
    def routes(self):
        o, e, k = self.obj.pk, self.emp_obj.pk, self.ekr.pk
        f, m, b = self.feedback.pk, self.meeting.pk, self.bonus.pk
        mine = self.employee.pk
        return [
            ("objective-delete", {"obj_id": o}, {}),
            ("objective-archive", {"id": o}, {}),
            ("archive-key-result", {"pk": self.kr.pk}, {}),
            ("key-result-delete", {"key_id": self.kr.pk}, {}),
            ("key-result-remove", {"obj_id": o, "kr_id": self.kr.pk}, {}),
            (
                "objective-manager-remove",
                {"obj_id": o, "manager_id": self.manager.pk},
                {},
            ),
            ("assignees-remove", {"obj_id": o, "emp_id": self.colleague.pk}, {}),
            (
                "add-assignees",
                {"obj_id": o},
                {"assignees": [mine], "start_date": str(TODAY)},
            ),
            (
                "objective-update",
                {"pk": o},
                {
                    "title": "pwned",
                    "description": "d",
                    "managers": [mine],
                    "assignees": [mine],
                    "key_result_id": [self.kr.pk],
                    "duration": 30,
                    "duration_unit": "days",
                    "start_date": str(TODAY),
                },
            ),
            (
                "update-key-result",
                {"pk": self.kr.pk},
                {
                    "title": "pwned",
                    "description": "d",
                    "progress_type": "%",
                    "duration": 30,
                },
            ),
            (
                "objective-detailed-view-objective-status",
                {"id": e},
                {"status": "Closed"},
            ),
            (
                "objective-detailed-view-key-result-status",
                {"obj_id": e, "kr_id": k},
                {"status": "Closed"},
            ),
            (
                "objective-detailed-view-current-value",
                {"kr_id": k},
                {"current_value": 9},
            ),
            ("objective-detailed-view-comment", {"id": e}, {"comment": "pwned"}),
            (
                "change-employee-objective-status",
                {},
                {"emp_obj_id": e, "status": "Closed"},
            ),
            ("employee-keyresult-update-status", {"kr_id": k}, {"status": "Closed"}),
            (
                "key-result-current-value-update",
                {},
                {"emp_kr_id": k, "current_value": 9},
            ),
            ("archive-employee-objective", {"emp_obj_id": e}, {}),
            ("delete-employee-objective", {"emp_obj_id": e}, {}),
            ("delete-employee-keyresult", {"kr_id": k}, {}),
            (
                "update-employee-objective",
                {"pk": e},
                {
                    "employee_id": mine,
                    "objective_id": o,
                    "start_date": str(TODAY),
                    "end_date": str(TODAY),
                },
            ),
            (
                "employee-key-result-update",
                {"pk": k},
                {
                    "employee_objective_id": e,
                    "key_result_id": self.kr.pk,
                    "start_value": 0,
                    "current_value": 5,
                    "target_value": 10,
                    "start_date": str(TODAY),
                },
            ),
            ("feedback-archive", {"id": f}, {}),
            ("feedback-delete", {"id": f}, {}),
            ("feedback-detailed-view-status", {"id": f}, {"status": "Closed"}),
            (
                "feedback-update",
                {"pk": f},
                {
                    "review_cycle": "pwned",
                    "employee_id": mine,
                    "manager_id": self.manager.pk,
                    "question_template_id": self.template.pk,
                    "start_date": str(TODAY),
                    "end_date": str(TODAY),
                    "status": "Not Started",
                },
            ),
            ("share-feedback", {"pk": f}, {"colleague_id": [mine]}),
            ("archive-meeting", {"obj_id": m}, {}),
            ("meetings-delete", {"obj_id": m}, {}),
            (
                "meeting-manager-remove",
                {"meet_id": m, "manager_id": self.manager.pk},
                {},
            ),
            (
                "meeting-employee-remove",
                {"meet_id": m, "employee_id": self.colleague.pk},
                {},
            ),
            ("meeting-answer-post", {"id": m}, {"answer": "x"}),
            (
                "update-meeting",
                {"pk": m},
                {
                    "title": "pwned",
                    "response": "pwned",
                    "manager": [mine],
                    "employee_id": [mine],
                    "date": str(TODAY),
                },
            ),
            ("add-response", {"id": m}, {"response": "pwned"}),
            (
                "update-employee-bonus-point",
                {"pk": b},
                {"employee_id": mine, "bonus_point": 99, "based_on": "x"},
            ),
            ("delete-employee-bonus-point", {"pk": b}, {}),
            ("question-template-delete", {"template_id": self.template.pk}, {}),
            (
                "objective-bulk-archive",
                {},
                {"ids": json.dumps([e]), "is_active": "False"},
            ),
            ("objective-bulk-delete", {}, {"ids": json.dumps([e])}),
            (
                "feedback-bulk-archive",
                {},
                {"ids": json.dumps([f]), "is_active": "False"},
            ),
            ("feedback-bulk-delete", {}, {"ids": json.dumps([f])}),
        ]

    def test_unrelated_caller_writes_nothing(self):
        """An employee with no tie to the records, and one from another company,
        change nothing through any web write route."""
        from django.db import transaction

        before = snapshot()
        wrote = []
        for name, kw, data in self.routes():
            for persona in ("employee", "other_company_employee"):
                with transaction.atomic():
                    r = self.web(persona, name, kw, data)
                    if snapshot() != before:
                        wrote.append((name, persona, r.status_code))
                    transaction.set_rollback(True)
        self.assertEqual(wrote, [], "unrelated caller wrote")


class ApiWriteTests(PmsRecordWriteCase):
    """PUT and DELETE on the PMS API detail routes."""

    def routes(self):
        return {
            "objective": (self.obj, {"title": "changed"}),
            "employee-objective": (self.emp_obj, {"start_date": str(TODAY)}),
            "employee-key-result": (self.ekr, {"current_value": 3}),
            "comment": (self.comment, {"comment": "changed"}),
            "feedback": (self.feedback, {"review_cycle": "changed"}),
            "meetings": (self.meeting, {"title": "changed"}),
            "employee-bonus-point": (self.bonus, {"bonus_point": 7}),
            "key-result": (self.kr, {"title": "changed"}),
            "question-template": (self.template, {"question_template": "changed"}),
        }

    def test_unrelated_callers_cannot_write_or_delete(self):
        for persona in (
            "employee",
            "colleague",
            "manager_of_one",
            "other_company_employee",
        ):
            client = api_client(self.users[persona])
            for name, (rec, payload) in self.routes().items():
                url = f"/api/pms/{name}/{rec.pk}/"
                with self.subTest(persona=persona, url=url):
                    before = snapshot()
                    self.assertIn(
                        client.put(url, payload, format="json").status_code,
                        (401, 403, 404),
                    )
                    self.assertIn(client.delete(url).status_code, (401, 403, 404))
                    self.assertEqual(snapshot(), before)

    def test_other_company_holder_of_permissions_cannot_write(self):
        from horilla.tests.security.base import grant_app_permissions

        grant_app_permissions(self.other_user, ["pms"])
        client = api_client(self.other_user)
        for name, (rec, payload) in self.routes().items():
            url = f"/api/pms/{name}/{rec.pk}/"
            with self.subTest(url=url):
                before = snapshot()
                self.assertIn(
                    client.put(url, payload, format="json").status_code, (401, 403, 404)
                )
                self.assertIn(client.delete(url).status_code, (401, 403, 404))
                self.assertEqual(snapshot(), before)

    def test_holder_of_permission_keeps_write_access(self):
        client = api_client(self.hr_user)
        r = client.put(
            f"/api/pms/objective/{self.obj.pk}/", {"title": "renamed"}, format="json"
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, "renamed")
        r = client.delete(f"/api/pms/comment/{self.comment.pk}/")
        self.assertEqual(r.status_code, 204, r.content)

    def test_holder_cannot_repoint_record_to_other_company_employee(self):
        client = api_client(self.hr_user)
        for name, field in (
            ("employee-objective", "employee_id_write"),
            ("comment", "employee_id_write"),
            ("feedback", "employee_id_write"),
            ("employee-bonus-point", "employee_id_write"),
        ):
            rec = self.routes()[name][0]
            r = client.put(
                f"/api/pms/{name}/{rec.pk}/", {field: self.other.pk}, format="json"
            )
            rec.refresh_from_db()
            self.assertNotEqual(rec.employee_id_id, self.other.pk, f"{name} repointed")
            self.assertGreaterEqual(r.status_code, 400, name)

    def _resolved(self, serializer_class, data, scoped=True):
        """Run only the field validation (partial) for the given payload."""
        from contextlib import nullcontext

        from django.contrib.auth import get_user_model

        from pms.access import scope_writes

        # a fresh user, as a real request has (the cached one may predate its work info)
        user = get_user_model().objects.get(pk=self.hr_user.pk)
        request = type("Request", (), {"user": user})()
        serializer = serializer_class(data=data, partial=True)
        with scope_writes(request) if scoped else nullcontext():
            ok = serializer.is_valid()
        return ok

    def test_padded_or_odd_ids_are_checked_like_plain_ones(self):
        from rest_framework.exceptions import PermissionDenied

        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        for value in (str(self.other.pk), f" {self.other.pk}", f"+{self.other.pk}"):
            with self.assertRaises(PermissionDenied, msg=repr(value)):
                self._resolved(
                    EmployeeObjectiveSerializer,
                    {"objective_id_write": self.obj.pk, "employee_id_write": value},
                )

    def test_every_employee_field_is_checked_not_just_a_list_of_names(self):
        from rest_framework.exceptions import PermissionDenied

        from horilla_api.api_serializers.pms.serializers import (
            FeedbackSerializer,
            MeetingsSerializer,
            ObjectiveSerializer,
        )

        cases = (
            (ObjectiveSerializer, {"managers_ids": [self.other.pk]}),
            (ObjectiveSerializer, {"assignees_ids": [self.other.pk]}),
            (FeedbackSerializer, {"manager_id_write": self.other.pk}),
            (FeedbackSerializer, {"colleague_id_ids": [self.other.pk]}),
            (FeedbackSerializer, {"subordinate_id_ids": [self.other.pk]}),
            (FeedbackSerializer, {"others_id_ids": [self.other.pk]}),
            (MeetingsSerializer, {"manager_ids": [self.other.pk]}),
            (MeetingsSerializer, {"answer_employees_ids": [self.other.pk]}),
        )
        for serializer_class, data in cases:
            with self.assertRaises(
                PermissionDenied, msg=f"{serializer_class.__name__} {data}"
            ):
                self._resolved(serializer_class, data)

    def test_an_employee_of_the_callers_company_is_accepted(self):
        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        self.assertTrue(
            self._resolved(
                EmployeeObjectiveSerializer,
                {
                    "objective_id_write": self.obj.pk,
                    "employee_id_write": self.report.pk,
                },
            )
        )

    def _denied(self, serializer_class, data):
        """True when the write is refused, by the scope check or by validation."""
        from rest_framework.exceptions import PermissionDenied

        try:
            return not self._resolved(serializer_class, data)
        except PermissionDenied:
            return True

    def test_records_of_another_company_cannot_be_referenced(self):
        from horilla_api.api_serializers.pms.serializers import (
            CommentSerializer,
            PeriodSerializer,
        )
        from pms.models import EmployeeObjective

        theirs = EmployeeObjective.objects.create(
            objective_id=self.obj,
            employee_id=self.other,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        self.assertTrue(
            self._denied(CommentSerializer, {"employee_objective_id_write": theirs.pk})
        )
        self.assertTrue(
            self._denied(PeriodSerializer, {"company_id_ids": [self.company_b.pk]})
        )

    def test_a_caller_without_a_company_may_not_name_company_records(self):
        from unittest import mock

        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        with mock.patch("pms.access._allowed_company_ids", return_value=set()):
            self.assertTrue(
                self._denied(
                    EmployeeObjectiveSerializer,
                    {
                        "objective_id_write": self.obj.pk,
                        "employee_id_write": self.report.pk,
                    },
                )
            )

    def test_the_check_is_inert_outside_a_write(self):
        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        self.assertTrue(
            self._resolved(
                EmployeeObjectiveSerializer,
                {"objective_id_write": self.obj.pk, "employee_id_write": self.other.pk},
                scoped=False,
            )
        )


class WebWriteRuleTests(PmsRecordWriteCase):
    def test_objective_manager_can_archive(self):
        self.web("manager_of_one", "objective-archive", {"id": self.obj.pk})
        self.obj.refresh_from_db()
        self.assertTrue(self.obj.archive)

    def test_employee_cannot_archive_objective(self):
        self.web("employee", "objective-archive", {"id": self.obj.pk})
        self.obj.refresh_from_db()
        self.assertFalse(self.obj.archive)

    def test_owner_updates_own_key_result_status(self):
        self.web(
            "colleague",
            "objective-detailed-view-key-result-status",
            {"obj_id": self.emp_obj.pk, "kr_id": self.ekr.pk},
            {"key_result_status": "On Track"},
        )
        self.ekr.refresh_from_db()
        self.assertEqual(self.ekr.status, "On Track")

    def test_key_result_must_belong_to_the_objective_named(self):
        self.web(
            "employee",
            "objective-detailed-view-key-result-status",
            {"obj_id": 99999, "kr_id": self.ekr.pk},
            {"key_result_status": "Closed"},
        )
        self.ekr.refresh_from_db()
        self.assertNotEqual(self.ekr.status, "Closed")


class MissingValueTests(PmsRecordWriteCase):
    def test_meeting_single_view_without_requests_ids(self):
        r = self.client_as("manager_of_one").get(
            reverse("meeting-single-view", kwargs={"id": self.meeting.pk}), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)

    def test_meeting_single_view_with_bad_requests_ids(self):
        r = self.client_as("manager_of_one").get(
            reverse("meeting-single-view", kwargs={"id": self.meeting.pk})
            + "?requests_ids=notjson",
            **self.HTMX,
        )
        self.assertEqual(r.status_code, 400)

    def test_key_result_without_duration_saves(self):
        from pms.models import EmployeeKeyResult, KeyResult

        kr = KeyResult.objects.create(title="NoDur", description="d", progress_type="%")
        ekr = EmployeeKeyResult(
            employee_objective_id=self.emp_obj,
            key_result_id=kr,
            start_value=0,
            current_value=0,
            target_value=5,
            start_date=TODAY,
        )
        ekr.save()
        self.assertIsNone(ekr.end_date)
