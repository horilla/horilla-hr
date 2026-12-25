"""Projects, PMS and payroll records: the people a record belongs to keep
working with it, everyone else is refused.

The proofs in test_proof_g4 hold the attacker half for PMS-50/51/52, PMS-05,
API2-03, PAY-02 and PAY-04. Each test here pairs the legitimate actor with an
unrelated employee on the same route, so a refusal is never just a broken
form, and covers the sibling routes that had the same login-only check.
"""

import datetime
import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.tests.security.base import SecurityProofCase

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
