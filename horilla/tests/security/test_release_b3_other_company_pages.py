"""Pages that still named, counted or changed something of another company."""

import io

import openpyxl
from django.contrib.auth.models import Permission
from django.urls import reverse

from base.models import HorillaMailTemplate
from employee.models import Actiontype, DisciplinaryAction, Employee
from horilla.testkit import factories
from horilla.tests.security.test_release_a_company_roles import CompanyRoleCase
from horilla_automations.models import MailAutomation
from onboarding.models import OnboardingStage, OnboardingTask


class OtherCompanyPages(CompanyRoleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_role.permissions.add(
            *Permission.objects.filter(
                codename__regex="^(view|add|change|delete|export)_"
            )
        )
        cls.automations = {}
        for name, company in (("A", cls.company_a), ("B", cls.company_b)):
            template = HorillaMailTemplate.objects.create(title=f"T{name}", body="x")
            HorillaMailTemplate._base_manager.filter(pk=template.pk).update(
                company_id=company
            )
            cls.automations[name] = MailAutomation.objects.bulk_create(
                [
                    MailAutomation(
                        title=f"Automation of {name}",
                        model="leave.models.LeaveRequest",
                        mail_to="[]",
                        mail_details="pk",
                        trigger="on_create",
                        mail_template=template,
                        condition_querystring="",
                    )
                ]
            )[0]

    def test_an_automation_goes_by_the_company_of_its_template(self):
        client = self.selected(self.company_a)
        other, own = self.automations["B"].pk, self.automations["A"].pk
        for route in ("update-automation", "automation-detailed-view"):
            with self.subTest(route=route):
                page = client.get(reverse(route, args=[other]), **self.HTMX)
                self.assertLess(page.status_code, 500)
                self.assertNotContains(
                    page, "Automation of B", status_code=page.status_code
                )
                page = client.get(reverse(route, args=[own]), **self.HTMX)
                self.assertContains(page, "Automation of A")
        client.post(reverse("delete-automation", args=[other]), **self.HTMX)
        self.assertTrue(MailAutomation.objects.filter(pk=other).exists())
        client.post(reverse("delete-automation", args=[own]), **self.HTMX)
        self.assertFalse(MailAutomation.objects.filter(pk=own).exists())

    def test_the_list_of_filters_in_an_export_names_nobody_of_another_company(self):
        client = self.selected(self.company_a)
        for person, named in ((self.other, False), (self.colleague, True)):
            answer = client.get(
                reverse("work-record-export"), {"employee_id": person.pk}
            )
            self.assertEqual(answer.status_code, 200)
            content = b"".join(answer) if answer.streaming else answer.content
            book = openpyxl.load_workbook(io.BytesIO(content))
            text = " ".join(
                str(cell)
                for row in book.active.iter_rows(values_only=True)
                for cell in row
                if cell is not None
            )
            self.assertEqual(person.get_full_name() in text, named, text[:400])

    def test_the_badge_range_is_that_of_the_own_company(self):
        Employee._base_manager.filter(pk=self.other.pk).update(badge_id="ZZB9")
        Employee._base_manager.filter(pk=self.colleague.pk).update(badge_id="QQA7")
        page = self.selected(self.company_a).get(
            reverse("get-first-last-badge-id"), **self.HTMX
        )
        self.assertContains(page, "QQA7")
        self.assertNotContains(page, "ZZB9")

    def test_a_department_without_positions_in_reach_is_an_empty_list(self):
        from base.models import Department

        department = Department.objects.create(department="Of B")
        department.company_id.set([self.company_b])
        position = factories.make_job_position(department=department)
        position.company_id.set([self.company_b])
        page = self.selected(self.company_a).get(
            reverse("get-job-positions-hx"),
            {"department_id": department.pk},
            **self.HTMX,
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, position.job_position)

    def test_a_kind_of_action_used_by_another_company_stays(self):
        kind = Actiontype.objects.create(title="Warning", action_type="warning")
        action = DisciplinaryAction.objects.create(
            action=kind, description="x", start_date="2027-01-04"
        )
        action.employee_id.add(self.other)
        client = self.selected(self.company_a)
        client.post(reverse("action-type-delete", args=[kind.pk]), **self.HTMX)
        self.assertTrue(Actiontype.objects.filter(pk=kind.pk).exists())
        self.assertTrue(DisciplinaryAction._base_manager.filter(pk=action.pk).exists())

    def test_nobody_of_another_company_becomes_the_manager_of_a_task(self):
        recruitment = factories.make_recruitment(company=self.company_a)
        stage = OnboardingStage.objects.create(
            stage_title="First", recruitment_id=recruitment
        )
        client = self.selected(self.company_a)
        client.post(
            reverse("task-creation", args=[stage.pk]),
            {
                "stage_id": stage.pk,
                "task_title": "Desk",
                "managers": [self.other.pk, self.colleague.pk],
            },
            **self.HTMX,
        )
        task = OnboardingTask._base_manager.get(task_title="Desk")
        self.assertEqual(list(task.employee_id.all()), [self.colleague])

    def test_nor_of_a_copied_opening(self):
        from recruitment.models import Recruitment

        original = factories.make_recruitment(company=self.company_a)
        position = factories.make_job_position(title="Copied")
        page = self.selected(self.company_a).post(
            reverse("recruitment-duplicate", args=[original.pk]),
            {
                "title": "Copy of it",
                "description": "x",
                "start_date": "2027-01-04",
                "vacancy": 1,
                "open_positions": [position.pk],
                "company_id": self.company_a.pk,
                "recruitment_managers": [self.other.pk, self.colleague.pk],
            },
            **self.HTMX,
        )
        self.assertEqual(page.status_code, 200)
        copy = Recruitment._base_manager.exclude(pk=original.pk).get()
        self.assertEqual(list(copy.recruitment_managers.all()), [self.colleague])
