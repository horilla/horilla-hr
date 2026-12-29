"""Saving a shared record in one company does not take it from the others."""

import datetime

from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse
from rest_framework_simplejwt.tokens import AccessToken

from attendance.models import AttendanceValidationCondition
from base.models import Department, HorillaMailTemplate, JobPosition, JobRole
from horilla.testkit import factories
from horilla.tests.security.test_release_a_company_roles import CompanyRoleCase
from offboarding.models import Offboarding
from pms.models import Period, QuestionTemplate


class SharedSaveCase(CompanyRoleCase):
    """``adm`` may add and change everything in company A and nothing in company B."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_role.permissions.add(
            *Permission.objects.filter(
                codename__regex="^(view|add|change|delete)_",
            )
        )
        both = [cls.company_a, cls.company_b]
        cls.period = Period.objects.create(
            period_name="Q",
            start_date=datetime.date(2027, 1, 1),
            end_date=datetime.date(2027, 3, 31),
        )
        cls.questions = QuestionTemplate.objects.create(question_template="T")
        cls.condition = AttendanceValidationCondition.objects.create(
            validation_at_work="09:00",
            minimum_overtime_to_approve="00:30",
            overtime_cutoff="02:00",
        )
        cls.department = Department.objects.create(department="Shared")
        cls.position = JobPosition.objects.create(
            job_position="Shared", department_id=cls.department
        )
        cls.role_record = JobRole.objects.create(
            job_role="Shared", job_position_id=cls.position
        )
        for record in (
            cls.period,
            cls.questions,
            cls.condition,
            cls.department,
            cls.position,
            cls.role_record,
        ):
            record.company_id.set(both)

    def companies(self, record):
        rows = type(record)._base_manager.filter(pk=record.pk).order_by()
        return set(rows.values_list("company_id", flat=True))

    def assertShared(self, record):
        self.assertEqual(self.companies(record), {self.company_a.pk, self.company_b.pk})

    def api(self):
        token = str(AccessToken.for_user(self.adm_user))
        return Client(
            raise_request_exception=False, HTTP_AUTHORIZATION=f"Bearer {token}"
        )


class SeveralCompaniesTests(SharedSaveCase):
    def pages(self):
        return [
            (
                reverse("period-update", args=[self.period.pk]),
                self.period,
                {
                    "period_name": "Changed",
                    "start_date": "2027-01-01",
                    "end_date": "2027-03-31",
                },
            ),
            (
                reverse("question-template-update", args=[self.questions.pk]),
                self.questions,
                {"question_template": "Changed"},
            ),
            (
                reverse("validation-condition-update", args=[self.condition.pk]),
                self.condition,
                {
                    "minimum_at_work_to_validate": "00:10",
                    "validation_at_work": "08:00",
                    "minimum_overtime_to_approve": "00:30",
                    "overtime_cutoff": "02:00",
                },
            ),
        ]

    def test_the_other_company_keeps_the_record_on_every_page(self):
        for selected in (self.company_a, "all"):
            client = self.selected(selected)
            for url, record, data in self.pages():
                with self.subTest(url=url, selected=str(selected)):
                    before = type(record)._base_manager.filter(pk=record.pk).values()[0]
                    client.post(
                        url, {**data, "company_id": self.company_a.pk}, **self.HTMX
                    )
                    self.assertShared(record)
                    after = type(record)._base_manager.filter(pk=record.pk).values()[0]
                    if selected != "all":
                        self.assertNotEqual(before, after, "the change was not saved")

    def test_a_company_the_form_does_not_show_stays(self):
        """Also for somebody with the permission in both, and for a superuser."""
        self.assign(self.company_b, self.hr_role)
        for persona in ("adm", "superuser"):
            client = self.selected(self.company_a, persona)
            for url, record, data in self.pages():
                with self.subTest(url=url, persona=persona):
                    client.post(
                        url, {**data, "company_id": self.company_a.pk}, **self.HTMX
                    )
                    self.assertShared(record)

    def test_the_other_company_keeps_the_record_over_the_api(self):
        api = self.api()
        for url, record, data in (
            (
                f"/api/v1/base/departments/{self.department.pk}/",
                self.department,
                {"department": "Changed"},
            ),
            (
                f"/api/v1/base/job-positions/{self.position.pk}/",
                self.position,
                {"job_position": "Changed", "department_id": self.department.pk},
            ),
            (
                f"/api/v1/base/job-roles/{self.role_record.pk}/",
                self.role_record,
                {"job_role": "Changed", "job_position_id": self.position.pk},
            ),
        ):
            with self.subTest(url=url):
                answer = api.put(
                    url,
                    {**data, "company_id": [self.company_a.pk]},
                    content_type="application/json",
                )
                self.assertEqual(answer.status_code, 200, answer.content[:300])
                self.assertShared(record)

    def test_the_api_answers_a_refused_delete(self):
        for name, record in (
            ("departments", self.department),
            ("job-roles", self.role_record),
        ):
            answer = self.api().delete(f"/api/v1/base/{name}/{record.pk}/")
            self.assertIn(answer.status_code, (400, 409))
            self.assertIn("other companies", answer.content.decode())
            self.assertShared(record)

    def test_control_the_own_link_goes_and_a_new_record_gets_its_company(self):
        """In a request: the rule leaves the caller's own companies to them."""
        client = self.selected(self.company_a)
        client.post(
            reverse("period-create"),
            {
                "period_name": "New",
                "start_date": "2027-04-01",
                "end_date": "2027-06-30",
                "company_id": self.company_a.pk,
            },
            **self.HTMX,
        )
        made = Period._base_manager.get(period_name="New")
        self.assertEqual(self.companies(made), {self.company_a.pk})


class EveryCompanyTests(SharedSaveCase):
    def test_a_record_of_all_companies_stays_one(self):
        template = HorillaMailTemplate.objects.create(title="Mail", body="old")
        leaving = Offboarding.objects.create(title="Exit", description="old")
        leave_type = factories.make_leave_type(name="For all")
        for record in (template, leaving, leave_type):
            type(record)._base_manager.filter(pk=record.pk).update(company_id=None)
        self.period.company_id.clear()
        client = self.selected(self.company_a)
        for url, record, data in (
            (
                reverse("view-mail-template", args=[template.pk]),
                template,
                {"title": "Mail", "body": "new"},
            ),
            (
                reverse("update-offboarding", args=[leaving.pk]),
                leaving,
                self.exit_form(description="new"),
            ),
            (self.pages_period(), self.period, {**self.PERIOD}),
        ):
            with self.subTest(url=url):
                rows = type(record)._base_manager.filter(pk=record.pk)
                before = rows.values()[0]
                client.post(url, {**data, "company_id": self.company_a.pk}, **self.HTMX)
                self.assertEqual(self.companies(record), {None})
                self.assertNotEqual(
                    before, rows.values()[0], "the change was not saved"
                )
        answer = self.api().put(
            f"/api/v1/leave/leave-type/{leave_type.pk}/",
            {"name": "For all", "company_id": self.company_a.pk},
            content_type="application/json",
        )
        self.assertEqual(answer.status_code, 201, answer.content[:300])
        self.assertEqual(self.companies(leave_type), {None})

    def exit_form(self, **data):
        return {
            "title": "Exit",
            "status": "ongoing",
            "managers": [self.manager.pk],
            **data,
        }

    PERIOD = {
        "period_name": "Changed",
        "start_date": "2027-01-01",
        "end_date": "2027-03-31",
    }

    def pages_period(self):
        return reverse("period-update", args=[self.period.pk])

    def test_control_the_own_record_moves_between_own_companies(self):
        self.assign(self.company_b, self.hr_role)
        leaving = Offboarding.objects.create(title="Exit", description="old")
        Offboarding._base_manager.filter(pk=leaving.pk).update(
            company_id=self.company_a
        )
        self.selected("all").post(
            reverse("update-offboarding", args=[leaving.pk]),
            self.exit_form(description="x", company_id=self.company_b.pk),
            **self.HTMX,
        )
        self.assertEqual(self.companies(leaving), {self.company_b.pk})
