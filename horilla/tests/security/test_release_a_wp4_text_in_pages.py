"""Names and titles that the server itself puts into HTML come out as text."""

import re
from datetime import date
from html import unescape

from django.template import Context, Template
from django.urls import reverse

from base.models import Department, JobPosition
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit.factories import make_payslip
from horilla.tests.security.base import SecurityProofCase
from offboarding.models import (
    Offboarding,
    OffboardingEmployee,
    OffboardingStage,
    OffboardingTask,
)
from onboarding.models import CandidateStage, OnboardingStage, OnboardingTask
from recruitment.models import Candidate, Recruitment

HX = {"HTTP_HX_REQUEST": "true"}
NAME = '<b id="typed">Plan</b> & more'
SHOWN = "&lt;b id=&quot;typed&quot;&gt;Plan&lt;/b&gt; &amp; more"


class NamesInHtmlTests(SecurityProofCase):
    def candidates(self):
        """Two candidates of one recruitment."""
        department = Department.objects.create(department="Works")
        position = JobPosition.objects.create(
            job_position="Fitter", department_id=department
        )
        recruitment = Recruitment.objects.create(
            title="Drive", company_id=self.company_a, job_position_id=position
        )
        recruitment.open_positions.add(position)
        return [
            Candidate.objects.create(
                name=f"Person {n}",
                email=f"p{n}@test.horilla",
                recruitment_id=recruitment,
                job_position_id=position,
            )
            for n in (1, 2)
        ]

    def assertShownAsText(self, response):
        body = response.content.decode()
        self.assertEqual(200, response.status_code)
        self.assertNotIn('<b id="typed">', body)
        self.assertIn(SHOWN, body)

    def test_the_task_columns_of_the_exit_pipeline(self):
        process = Offboarding.objects.create(
            title="Exit", description="x", company_id=self.company_a
        )
        stage = OffboardingStage.objects.create(
            title="Handover", type="other", offboarding_id=process
        )
        task = OffboardingTask.objects.create(title="Keys", stage_id=stage)
        OffboardingEmployee.objects.create(employee_id=self.report, stage_id=stage)
        url = reverse("get-offboarding-employees-cbv")
        query = {"offboarding_stage_id": stage.pk, "offboarding_id": process.pk}
        client = self.client_as("superuser")
        self.assertContains(client.get(url, query, **HX), "Keys")
        OffboardingTask._base_manager.filter(pk=task.pk).update(title=NAME)
        self.assertShownAsText(client.get(url, query, **HX))

    def test_the_task_columns_of_the_onboarding_pipeline(self):
        person = self.candidates()[0]
        recruitment = person.recruitment_id
        stage = OnboardingStage.objects.create(
            stage_title="Papers", recruitment_id=recruitment
        )
        task = OnboardingTask.objects.create(task_title="Contract", stage_id=stage)
        CandidateStage.objects.create(candidate_id=person, onboarding_stage_id=stage)
        url = reverse("candidate-lists-cbv-onboarding")
        query = {"onboarding_stage_id": stage.pk, "rec_id": recruitment.pk}
        client = self.client_as("superuser")
        self.assertContains(client.get(url, query, **HX), "Contract")
        OnboardingTask._base_manager.filter(pk=task.pk).update(task_title=NAME)
        self.assertShownAsText(client.get(url, query, **HX))

    def test_the_candidate_named_in_the_mail_preview(self):
        people = self.candidates()
        data = {"body": "<p>Hello</p>", "candidates": [p.pk for p in people]}
        client = self.client_as("superuser")
        url = reverse("get-mail-preview")
        self.assertContains(client.post(url, data, **HX), "Preview shown for Person")
        Candidate._base_manager.filter(pk__in=data["candidates"]).update(name=NAME)
        self.assertShownAsText(client.post(url, data, **HX))

    def test_the_employee_named_in_the_mail_preview(self):
        data = {
            "body": "<p>Hello</p>",
            "employees": [self.report.pk, self.colleague.pk],
        }
        client = self.client_as("superuser")
        url = reverse("get-employee-mail-preview")
        self.assertContains(client.post(url, data, **HX), "Preview shown for ")
        Employee._base_manager.filter(pk__in=data["employees"]).update(
            employee_first_name=NAME
        )
        self.assertShownAsText(client.post(url, data, **HX))

    def test_the_title_column_of_online_meetings(self):
        from horilla_meet.models import GoogleMeeting

        self.assertIn("Stand-up", GoogleMeeting(title="Stand-up").get_title_column())
        self.assertIn(SHOWN, GoogleMeeting(title=NAME).get_title_column())


class NamesInScriptTests(SecurityProofCase):
    def test_the_department_row_of_the_payroll_dashboard(self):
        """The link holds the name; the script only reads the link."""
        name = "x';window.typed=1;'"
        department = Department.objects.create(department=name)
        department.company_id.set([self.company_a])
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            department_id=department
        )
        today = date.today()
        make_payslip(
            employee=self.colleague,
            start_date=today.replace(day=1),
            end_date=today,
            gross_pay=500,
            net_pay=111,
        )
        page = self.client_as("superuser").get(
            reverse("dashboard-department-chart-list"), **HX
        )
        body = unescape(page.content.decode())
        self.assertIn(f"?department={name}&", body)
        for script in re.findall(r'onclick="([^"]*)"', body):
            self.assertNotIn("window.typed", script)


class SavedConditionTableTests(SecurityProofCase):
    """The condition table of a mail automation is saved as HTML and printed again."""

    def render(self, filters, value):
        return Template(
            "{% load automation_condition_filters generic_template_filters %}{{ v|"
            + filters
            + " }}"
        ).render(Context({"v": value}))

    def test_the_table_keeps_its_form_fields(self):
        table = (
            '<tr class="dynamic-condition-row"><td class="sn">1</td><td>'
            '<select name="condition" onchange="addSelectedAttr(event)">'
            '<option value="a" selected="">A</option></select></td></tr>'
        )
        result = self.render(
            "condition_table_html", f"<table><tbody>{table}</tbody></table>"
        )
        for part in (
            'class="dynamic-condition-row"', 'name="condition"', 'value="a"', "selected",
            'onchange="addSelectedAttr(event)"',
        ):  # fmt: skip
            self.assertIn(part, result)

    def test_anything_else_is_left_out(self):
        result = self.render(
            "condition_table_html",
            '<table><tr onclick="other()"><td><script>x()</script>'
            '<img src="x" onerror="y()"><select onchange="z()"></select></td></tr></table>',
        )
        for part in ("<script", "<img", "onerror", "onclick", "onchange"):
            self.assertNotIn(part, result)
        self.assertEqual("", self.render("condition_table_html", None))

    def test_the_saved_recipients_are_data(self):
        self.assertEqual(
            '["a__b", "c"]', self.render("saved_list|js_literal", "['a__b', 'c']")
        )
        for value in ("alert(1)", "[x for x in y]", "", None, "{'a': 1}"):
            self.assertEqual("[]", self.render("saved_list|js_literal", value))
