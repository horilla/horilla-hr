"""Forms and filters: what they offer, and what they accept, follows the same rule."""

from __future__ import annotations

import datetime
import re

from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.urls import reverse

from accessibility.models import DefaultAccessibility
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit import factories
from horilla.tests.security.test_release_b2_fw_readable_rows import NAME, RecordsCase
from horilla_widgets.generic_ajax import load_queryset

TODAY = datetime.date.today()


class FormsCase(RecordsCase):
    def page(self, persona, url, data=None):
        response = self.client_as(persona).get(url, data or {}, **self.HTMX)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def give(self, persona, *codenames):
        for codename in codenames:
            self.users[persona].user_permissions.add(
                Permission.objects.get(codename=codename)
            )


class ProjectFormTests(FormsCase):
    """``employee`` and ``report`` work on one task; the other project is foreign."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from project.models import Project, ProjectStage, Task

        cls.project, cls.stage, cls.task = {}, {}, {}
        for key in ("own", "foreign"):
            project = Project.objects.create(
                title=f"{NAME} {key} project",
                start_date=TODAY,
                company_id=cls.company_a,
            )
            stage = ProjectStage.objects.create(
                project=project, title=f"{NAME} {key} stage", sequence=9
            )
            cls.project[key], cls.stage[key] = project, stage
            cls.task[key] = Task.objects.create(
                title=f"{NAME} {key} task", project=project, stage=stage
            )
        cls.project["own"].managers.add(cls.manager)
        cls.task["own"].task_members.add(cls.employee, cls.report)

    def log(self, persona, employee, task="own", project="own", spaced=False):
        """Post a time entry; the number of entries it made for ``employee``."""
        from project.models import TimeSheet

        ids = [self.project[project].pk, self.task[task].pk, employee.pk]
        project_id, task_id, employee_id = (
            [f" {pk}" for pk in ids] if spaced else map(str, ids)
        )
        self.client_as(persona).post(
            reverse("create-time-sheet"),
            {
                "project_id": project_id,
                "task_id": task_id,
                "employee_id": employee_id,
                "date": TODAY.isoformat(),
                "time_spent": "01:00",
                "status": "in_Progress",
                "description": "Work",
            },
            **self.HTMX,
        )
        return TimeSheet.objects.filter(employee_id=employee).count()

    def test_a_member_logs_own_time_only(self):
        for spaced in (False, True):
            with self.subTest(spaced=spaced):
                self.assertEqual(self.log("employee", self.report, spaced=spaced), 0)
                self.assertEqual(
                    self.log("employee", self.employee, task="foreign", spaced=spaced),
                    0,
                )
                self.assertEqual(
                    self.log(
                        "employee",
                        self.employee,
                        task="foreign",
                        project="foreign",
                        spaced=spaced,
                    ),
                    0,
                )
        self.assertEqual(self.log("employee", self.employee), 1)

    def test_the_project_manager_logs_time_for_a_member(self):
        self.assertEqual(self.log("manager_of_one", self.report), 1)

    def test_the_time_sheet_form_offers_own_tasks(self):
        body = self.page("employee", reverse("create-time-sheet"))
        self.assertIn(f"{NAME} own task", body)
        self.assertNotIn(f"{NAME} foreign task", body)

    def test_the_task_form_offers_the_stages_of_own_projects(self):
        url = reverse("create-task-all")
        self.assertNotIn(f"{NAME} own stage", self.page("employee", url))
        body = self.page("manager_of_one", url)
        self.assertIn(f"{NAME} own stage", body)
        self.assertNotIn(f"{NAME} foreign stage", body)
        own = self.page(
            "manager_of_one", url, {"dynamic_project": self.project["own"].pk}
        )
        self.assertIn(f"{NAME} own stage", own)

    def test_the_task_form_refuses_another_project_however_it_is_named(self):
        for value in (self.project["foreign"].pk, f" {self.project['foreign'].pk}"):
            with self.subTest(value=value):
                response = self.client_as("manager_of_one").get(
                    reverse("create-task-all"), {"dynamic_project": value}, **self.HTMX
                )
                self.assertNotLeaked(response, f"{NAME} foreign stage")


class ReviewFormTests(FormsCase):
    def create(self, persona, employee):
        from pms.models import Feedback, QuestionTemplate

        template, _created = QuestionTemplate.objects.get_or_create(
            question_template="Standard"
        )
        self.client_as(persona).post(
            reverse("feedback-creation"),
            {
                "review_cycle": "Yearly",
                "employee_id": employee.pk,
                "manager_id": self.manager.pk,
                "start_date": TODAY.isoformat(),
                "end_date": TODAY.isoformat(),
                "question_template_id": template.pk,
            },
            **self.HTMX,
        )
        return Feedback.objects.filter(employee_id=employee).exists()

    def test_a_manager_starts_a_review_of_the_own_people_only(self):
        self.assertFalse(self.create("manager_of_one", self.colleague))
        self.assertTrue(self.create("manager_of_one", self.report))

    def test_the_permission_allows_a_review_of_everybody(self):
        self.give("employee", "add_feedback")
        self.assertTrue(self.create("employee", self.colleague))

    def test_the_bonus_point_form_offers_the_own_people(self):
        body = self.page("manager_of_one", reverse("create-employee-bonus-point"))
        self.assertIn(f'value="{self.report.pk}"', body)
        self.assertNotIn(f'value="{self.colleague.pk}"', body)


class PickerTests(FormsCase):
    """The people picker does not answer questions about personal data."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        people = Employee.objects.filter(pk__in=[cls.colleague.pk, cls.report.pk])
        people.update(gender="female", country="Norway")
        EmployeeWorkInformation.objects.filter(employee_id__in=people).update(
            date_joining="2019-03-07"
        )

    def token(self, persona):
        """The token of the picker on a form that offers everybody."""
        user = self.users[persona]
        body = self.page(persona, reverse("leave-allocation-request-bulk-create"))
        for token in set(re.findall(r"[\w.\-]{20,}:[\w-]{4,}:[\w-]{20,}", body)):
            try:
                if load_queryset(token, user=user).model is Employee:
                    return token
            except ValueError:
                continue
        self.fail("the form has no people picker")

    def picked(self, persona, **filters):
        response = self.client_as(persona).post(
            reverse("employee-picker-ids"), {"token": self.token(persona), **filters}
        )
        return set(response.json()["ids"])

    QUESTIONS = (
        {"gender": "female"},
        {"country": "Norway"},
        {"joined_from": "2019-03-07"},
        {"joined_till": "2019-03-07"},
    )

    def test_an_employee_asks_about_nobody_else(self):
        self.assertIn(self.colleague.pk, self.picked("employee"))
        for question in self.QUESTIONS:
            with self.subTest(question=question):
                self.assertNotIn(self.colleague.pk, self.picked("employee", **question))

    def test_the_view_permission_opens_the_question(self):
        self.give("employee", "view_employee")
        for question in self.QUESTIONS:
            with self.subTest(question=question):
                self.assertIn(self.colleague.pk, self.picked("employee", **question))


class RecruitmentFormTests(FormsCase):
    def test_the_forms_name_the_applicants_of_the_own_recruitment(self):
        self.assertNotIn(
            f"{NAME} applicant foreign",
            self.page("manager_of_one", reverse("export")),
        )
        stage = self.recruitments["own"].onboarding_stage.first()
        body = self.page(
            "manager_of_one",
            reverse("task-creation"),
            {"stage_id": stage.pk},
        )
        self.assertIn(f"{NAME} applicant own", body)
        self.assertNotIn(f"{NAME} applicant foreign", body)

    def test_a_task_form_with_an_error_names_no_other_applicant(self):
        stage = self.recruitments["own"].onboarding_stage.first()
        response = self.client_as("manager_of_one").post(
            reverse("task-creation", args=[stage.pk]), {"task_title": ""}, **self.HTMX
        )
        body = response.content.decode()
        self.assertIn('name="task_title"', body)
        self.assertNotIn(NAME + " applicant foreign", body)
        self.assertNotIn(NAME + " post foreign", body)

    def test_a_candidate_is_offered_the_stages_of_the_own_recruitment(self):
        candidate = self.candidates["own"]
        for key in ("own", "foreign"):
            self.recruitments[key].stage_set.create(stage=f"{NAME} {key} talk")
        for persona in ("manager_of_one", "superuser"):
            with self.subTest(persona=persona):
                body = self.page(
                    persona, reverse("cbv-change-stage", args=[candidate.pk])
                )
                self.assertIn(f"{NAME} own talk", body)
                self.assertNotIn(f"{NAME} foreign talk", body)

    def test_a_candidate_is_edited_within_the_own_recruitments(self):
        url = reverse("rec-candidate-update", args=[self.candidates["own"].pk])
        body = self.page("manager_of_one", url)
        self.assertIn(f"{NAME} post own", body)
        self.assertNotIn(f"{NAME} post foreign", body)
        self.assertIn(f"{NAME} post foreign", self.page("superuser", url))


class OtherAnswerTests(FormsCase):
    def test_deductions_need_the_permission_for_deductions(self):
        from payroll.models.models import Deduction

        Deduction.objects.create(title=f"{NAME} fund", amount=11, is_fixed=True)
        url = reverse("filter-deduction")
        self.give("employee", "view_allowance")
        self.assertNotLeaked(self.client_as("employee").get(url, **self.HTMX), NAME)
        self.give("report", "view_deduction")
        self.assertIn(NAME, self.page("report", url))

    def test_a_refused_move_does_not_show_the_other_offboarding(self):
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        stages = {}
        for key in ("own", "foreign"):
            offboarding = Offboarding.objects.create(
                title=f"{NAME} {key} exit", company_id=self.company_a
            )
            stages[key] = OffboardingStage.objects.create(
                title=f"{NAME} {key} step", offboarding_id=offboarding, type="other"
            )
        stages["own"].offboarding_id.managers.add(self.manager)
        leaver = OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=stages["own"]
        )
        for key, seen in (("foreign", False), ("own", True)):
            with self.subTest(stage=key):
                response = self.client_as("manager_of_one").post(
                    reverse("offboarding-change-stage"),
                    {"employee_ids": leaver.pk, "stage_id": stages[key].pk},
                    **self.HTMX,
                )
                body = response.content.decode()
                self.assertEqual(f"{NAME} {key} step" in body, seen)
                leaver.refresh_from_db()
                self.assertEqual(leaver.stage_id, stages["own"])

    def test_the_document_filter_offers_the_requests_to_the_own_people(self):
        from horilla_documents.models import DocumentRequest

        for person in (self.report, self.colleague):
            DocumentRequest.objects.create(
                title=f"{NAME} paper {person.employee_first_name}"
            ).employee_id.add(person)
        url = reverse("document-request-nav-cbv")
        for persona, offered in (
            ("report", {"Report"}),
            ("manager_of_one", {"Report"}),
            ("superuser", {"Report", "Colleague"}),
        ):
            with self.subTest(persona=persona):
                self.assertEqual(
                    set(re.findall(rf"{NAME} paper (\w+)", self.page(persona, url))),
                    offered,
                )

    def test_the_monthly_summary_names_nobody_while_the_directory_is_closed(self):
        DefaultAccessibility.objects.create(
            feature="employee_view", filter={}, exclude_all=True, is_enabled=True
        )
        cache.clear()
        url = reverse("attendance-monthly-summary")
        key = "employee_work_info__reporting_manager_id"
        for person, seen in ((self.colleague, False), (self.report, True)):
            with self.subTest(person=person.employee_first_name):
                body = (
                    self.client_as("manager_of_one")
                    .get(url, {key: person.pk})
                    .content.decode()
                )
                option = rf"<option[^>]*>\s*[^<]*{person.employee_first_name}"
                self.assertEqual(bool(re.search(option, body)), seen)
