"""
Smaller reads: policies, announcements, work information, request ids, the
settings pages and the figures of the dashboards.

The records belong to ``report``, managed by ``manager_of_one``; ``colleague``
is managed by ``other_team_manager``.
"""

import json
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from accessibility.models import DefaultAccessibility
from base.models import (
    Announcement,
    Department,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkType,
    WorkTypeRequest,
)
from employee.models import (
    Employee,
    EmployeeWorkInformation,
    Policy,
    PolicyMultipleFile,
)
from horilla.testkit.factories import make_shift
from horilla.tests.security.test_accounts_and_profiles import TODAY
from horilla.tests.security.test_release_b2_people_records import PeopleCase
from horilla_documents.models import Document


class PolicyAndAnnouncementTests(PeopleCase):
    def test_attachments_of_a_policy_for_other_people(self):
        policy = Policy.objects.create(
            title="LEADERSONLY", body="x", is_visible_to_all=False
        )
        policy.filtered_employees.set([self.report])
        attachment = PolicyMultipleFile.objects.create(
            attachment="employee/policy/LEADERFILE.pdf"
        )
        policy.attachments.add(attachment)
        url = reverse("get-attachments-policy")
        data = {"policy_id": policy.pk}
        self.assertNotIn("LEADERFILE", self.body(self.client_as("employee"), url, data))
        for persona in ("report", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertIn(
                    "LEADERFILE", self.body(self.client_as(persona), url, data)
                )

    def test_announcement_of_another_department(self):
        department = Department.objects.create(department="Closed Department")
        EmployeeWorkInformation.objects.filter(employee_id=self.report).update(
            department_id=department
        )
        targeted = Announcement.objects.create(title="FORONEDEPARTMENT")
        targeted.department.add(department)
        Announcement.objects.create(title="FOREVERYBODY")
        url = reverse("announcement-list")
        other = self.body(self.client_as("employee"), url)
        self.assertNotIn("FORONEDEPARTMENT", other)
        self.assertIn("FOREVERYBODY", other)
        for persona in ("report", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertIn(
                    "FORONEDEPARTMENT", self.body(self.client_as(persona), url)
                )


class WorkInformationTests(PeopleCase):
    MAIL = "work.of.report@corp.test"

    def setUp(self):
        super().setUp()
        EmployeeWorkInformation.objects.filter(employee_id=self.report).update(
            email=self.MAIL
        )

    def pages(self):
        return (
            (reverse("employee-work-detailed", args=[self.report.pk]), {}),
            (reverse("employee-work-tab"), {"pk": self.report.pk}),
        )

    def test_work_information_of_a_colleague(self):
        for url, data in self.pages():
            for persona in ("employee", "other_team_manager"):
                with self.subTest(url=url, persona=persona):
                    self.assertNotIn(
                        self.MAIL, self.body(self.client_as(persona), url, data)
                    )
            for persona in ("report", "manager_of_one", "hr_manager"):
                with self.subTest(url=url, persona=persona):
                    self.assertIn(
                        self.MAIL, self.body(self.client_as(persona), url, data)
                    )

    def test_the_view_permission_of_work_information(self):
        client = self.give("employee", "employee.view_employeeworkinformation")
        for url, data in self.pages():
            with self.subTest(url=url):
                self.assertIn(self.MAIL, self.body(client, url, data))


class RequestIdTests(PeopleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shift, other_shift = make_shift("B2 Day"), make_shift("B2 Night")
        office = WorkType.objects.create(work_type="B2 Office")
        remote = WorkType.objects.create(work_type="B2 Remote")
        rotating_shift = RotatingShift.objects.create(
            name="B2 rota", shift1=shift, shift2=other_shift
        )
        rotating_type = RotatingWorkType.objects.create(
            name="B2 types", work_type1=office, work_type2=remote
        )
        cls.rows = {}
        later = {"start_date": TODAY, "next_change_date": TODAY + timedelta(days=7)}
        for employee in (cls.report, cls.colleague):
            cls.rows[employee.pk] = {
                "shift-select": ShiftRequest.objects.create(
                    employee_id=employee, shift_id=shift, requested_date=TODAY
                ),
                "work-type-select": WorkTypeRequest.objects.create(
                    employee_id=employee, work_type_id=office, requested_date=TODAY
                ),
                "r-shift-select": RotatingShiftAssign.objects.create(
                    employee_id=employee, rotating_shift_id=rotating_shift, **later
                ),
                "r-work-type-select": RotatingWorkTypeAssign.objects.create(
                    employee_id=employee, rotating_work_type_id=rotating_type, **later
                ),
            }

    def ids(self, persona, name, data):
        response = self.client_as(persona).get(reverse(name), data)
        self.assertEqual(response.status_code, 200)
        return set(response.json().get("employee_ids", []))

    def test_ids_are_of_own_people(self):
        for name in self.rows[self.report.pk]:
            report = str(self.rows[self.report.pk][name].pk)
            colleague = str(self.rows[self.colleague.pk][name].pk)
            for route, data in (
                (name, {"page": "all"}),
                (name, {}),
                (f"{name}-filter", {"page": "all", "filter": "{}"}),
            ):
                with self.subTest(route=route, data=data):
                    self.assertEqual(self.ids("employee", route, data), set())
                    manager = self.ids("manager_of_one", route, data)
                    self.assertNotIn(colleague, manager)
                    if data:
                        self.assertEqual(manager, {report})
                        self.assertEqual(self.ids("report", route, data), {report})
                        self.assertEqual(
                            self.ids("hr_manager", route, data), {report, colleague}
                        )


class SettingsPageTests(PeopleCase):
    def test_encashment_settings_need_the_permission(self):
        url = reverse("encashment-settings-view")
        self.assertDenied(self.client_as("employee").get(url, **self.HTMX))
        client = self.give("employee", "payroll.change_encashmentgeneralsettings")
        self.assertEqual(client.get(url).status_code, 200)

    def test_system_preferences_hand_out_no_settings(self):
        url = reverse("system-preferences-view")
        page = self.client_as("employee").get(url)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("companies", page.context)
        self.assertNotIn("language_company_options", page.context)
        client = self.give("employee", "base.view_company")
        self.assertIn("language_company_options", client.get(url).context)


class DashboardFigureTests(PeopleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        closed = Department.objects.create(department="Closed Department")
        own = Department.objects.create(department="Own Department")
        for employee, department in ((cls.colleague, closed), (cls.report, own)):
            Employee.objects.filter(pk=employee.pk).update(gender="female")
            EmployeeWorkInformation.objects.filter(employee_id=employee).update(
                department_id=department, date_joining=timezone.localdate()
            )
            Document.objects.create(
                title=f"EXPIRES{employee.pk}",
                employee_id=employee,
                status="approved",
                expiry_date=timezone.now().date() + timedelta(days=5),
            )

    def json(self, persona, name, data=None):
        response = self.client_as(persona).get(reverse(name), data or {}, **self.HTMX)
        self.assertEqual(response.status_code, 200, name)
        return json.loads(response.content)

    def test_headcount_per_department(self):
        def counts(persona):
            rows = self.json(persona, "dashboard-department-headcount")["departments"]
            return {row["department"]: row["count"] for row in rows}

        self.assertEqual(counts("employee")["Closed Department"], 0)
        self.assertEqual(counts("manager_of_one")["Closed Department"], 0)
        self.assertEqual(counts("manager_of_one")["Own Department"], 1)
        self.assertEqual(counts("hr_manager")["Closed Department"], 1)

    def test_gender_split(self):
        name = "dashboard-gender-split"
        for data in ({}, {"view": "department"}):
            with self.subTest(data=data):
                self.assertEqual(self.json("employee", name, data)["genders"], [])
                genders = self.json("manager_of_one", name, data)["genders"]
                self.assertEqual([row["key"] for row in genders], ["female"])
                self.assertTrue(self.json("hr_manager", name, data)["genders"])
        self.assertEqual(
            [row["count"] for row in self.json("manager_of_one", name)["genders"]], [1]
        )

    def test_anniversaries_follow_the_birthday_setting(self):
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[self.report, self.colleague]
        ).update(date_joining=timezone.localdate().replace(day=1, year=2020))

        def ids(persona):
            rows = self.json(persona, "dashboard-birthdays-anniversaries")
            return {row["id"] for row in rows["anniversaries"]}

        both = {self.report.pk, self.colleague.pk}
        self.assertLessEqual(both, ids("employee"))
        DefaultAccessibility.objects.create(
            feature="birthday_view", filter={}, is_enabled=True, exclude_all=True
        )
        self.assertFalse(both & ids("employee"))
        self.assertEqual(both & ids("manager_of_one"), {self.report.pk})
        self.assertLessEqual(both, ids("hr_manager"))

    def test_older_counts_are_of_own_people(self):
        for name in (
            "dashboard-employee",
            "dashboard-employee-gender",
            "dashboard-employee-department",
        ):
            with self.subTest(name=name):
                rows = {
                    persona: sum(self.json(persona, name)["dataSet"][0]["data"])
                    for persona in ("employee", "manager_of_one", "hr_manager")
                }
                self.assertEqual(rows["employee"], 0)
                self.assertEqual(rows["manager_of_one"], 1)
                self.assertGreater(rows["hr_manager"], 1)

    def test_employee_dashboard_is_of_own_people(self):
        for name in (
            "employee-dashboard-dept",
            "employee-dashboard-work-type",
            "employee-dashboard-shift",
            "employee-dashboard-reporting-managers",
        ):
            with self.subTest(name=name):
                rows = {
                    persona: sum(
                        row["count"] for row in self.json(persona, name)["items"]
                    )
                    for persona in ("manager_of_one", "hr_manager")
                }
                self.assertEqual(rows["manager_of_one"], 1)
                self.assertGreater(rows["hr_manager"], 1)
        joiners = self.json("manager_of_one", "employee-dashboard-new-joiners")
        self.assertEqual([e["id"] for e in joiners["employees"]], [self.report.pk])
        self.assertEqual(joiners["total"], 1)
        joiners = self.json("hr_manager", "employee-dashboard-new-joiners")
        self.assertEqual(joiners["total"], 2)
        positions = self.json("manager_of_one", "employee-dashboard-dept-positions")
        self.assertEqual(
            [row["label"] for row in positions["departments"]], ["Own Department"]
        )

    def test_expiring_documents_are_of_own_people(self):
        name = "employee-dashboard-expired-documents"
        manager = self.json("manager_of_one", name)
        self.assertEqual(
            [row["title"] for row in manager["documents"]],
            [f"EXPIRES{self.report.pk}"],
        )
        self.assertEqual(manager["total"], 1)
        self.give(
            "hr_manager",
            "horilla_documents.view_document",
            "horilla_documents.view_documentrequest",
        )
        self.assertEqual(self.json("hr_manager", name)["total"], 2)
