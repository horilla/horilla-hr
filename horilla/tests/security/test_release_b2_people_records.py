"""
Records of other people: documents, document requests, bank details, and the
shift and work type requests of the API.

The records belong to ``report``. ``manager_of_one`` manages ``report`` only.
"""

import json

from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework.test import APIClient

from accessibility.models import DefaultAccessibility
from base.models import (
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkType,
    WorkTypeRequest,
)
from employee.models import EmployeeBankDetails, ProfileEditFeature
from horilla.testkit.factories import make_shift
from horilla.tests.security.test_accounts_and_profiles import TODAY, SiblingRouteBase
from horilla_documents.models import Document, DocumentRequest


class PeopleCase(SiblingRouteBase):
    def give(self, persona, *names):
        for name in names:
            app_label, codename = name.split(".")
            self.users[persona].user_permissions.add(
                Permission.objects.get(
                    content_type__app_label=app_label, codename=codename
                )
            )
        return self.client_as(persona)

    def api(self, persona):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.users[persona])
        return client

    def body(self, client, url, data=None):
        response = client.get(url, data or {}, **self.HTMX)
        self.assertNotEqual(response.status_code, 500, url)
        return response.content.decode(errors="ignore")


class DocumentListTests(PeopleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(content_type__app_label="horilla_documents")
        )
        cls.request_row = DocumentRequest.objects.create(
            title="PASSPORTGROUP", format="any"
        )
        cls.request_row.employee_id.set([cls.report, cls.colleague])
        cls.loose = Document.objects.create(
            title="WARNINGLETTER", employee_id=cls.report
        )

    def test_rows_without_a_request_are_not_for_everybody(self):
        url = reverse("document-request-list")
        for persona in ("employee", "other_team_manager"):
            with self.subTest(persona=persona):
                self.assertNotIn(
                    "WARNINGLETTER", self.body(self.client_as(persona), url)
                )
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertIn("WARNINGLETTER", self.body(self.client_as(persona), url))

    def test_rows_of_a_request_are_limited_to_own_people(self):
        url = reverse("document-request-list")
        data = {"document_request_id": self.request_row.pk}
        self.assertNotIn(
            "Upload PASSPORTGROUP", self.body(self.client_as("employee"), url, data)
        )
        manager = self.body(self.client_as("manager_of_one"), url, data)
        self.assertIn("Report Proof", manager)
        self.assertNotIn("Colleague Proof", manager)
        hr = self.body(self.client_as("hr_manager"), url, data)
        self.assertIn("Report Proof", hr)
        self.assertIn("Colleague Proof", hr)

    def test_the_request_page_shows_groups_of_own_people(self):
        url = reverse("document-request-filter-view")
        self.assertNotIn("PASSPORTGROUP", self.body(self.client_as("employee"), url))
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertIn("PASSPORTGROUP", self.body(self.client_as(persona), url))
        other = Document.objects.get(
            employee_id=self.colleague, document_request_id=self.request_row
        )
        own = Document.objects.get(
            employee_id=self.report, document_request_id=self.request_row
        )
        context = self.client_as("manager_of_one").get(url, **self.HTMX).context
        self.assertEqual(json.loads(context["select_all_ids"]), [own.pk])
        self.assertNotIn(other.pk, json.loads(context["select_all_ids"]))

    def test_the_view_permission_of_requests_opens_their_rows_only(self):
        client = self.give("employee", "horilla_documents.view_documentrequest")
        url = reverse("document-request-list")
        self.assertNotIn("WARNINGLETTER", self.body(client, url))
        self.assertIn(
            "Colleague Proof",
            self.body(client, url, {"document_request_id": self.request_row.pk}),
        )


class DocumentRequestApiTests(PeopleCase):
    def put(self, persona, record, employees):
        return self.api(persona).put(
            f"/api/employee/document-request/{record.pk}/",
            {"title": "Passport", "format": "any", "employee_id": employees},
            format="json",
        )

    def setUp(self):
        super().setUp()
        self.record = DocumentRequest.objects.create(title="Passport", format="any")
        self.record.employee_id.set([self.report])

    def addressees(self):
        return set(self.record.employee_id.values_list("pk", flat=True))

    def test_a_manager_adds_only_own_people(self):
        for employees in (
            [self.report.pk, self.colleague.pk],
            [self.colleague.pk],
            [self.manager.pk],
        ):
            with self.subTest(employees=employees):
                response = self.put("manager_of_one", self.record, employees)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(self.addressees(), {self.report.pk})

    def test_a_manager_still_edits_the_request_of_own_people(self):
        response = self.put("manager_of_one", self.record, [self.report.pk])
        self.assertEqual(response.status_code, 200, response.content)

    def test_the_change_permission_readdresses(self):
        self.give("employee", "horilla_documents.change_documentrequest")
        response = self.put(
            "employee", self.record, [self.report.pk, self.colleague.pk]
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.addressees(), {self.report.pk, self.colleague.pk})


class BankDetailsSwitchTests(PeopleCase):
    DATA = {
        "bank_name": "New Bank",
        "account_number": "998877",
        "branch": "B",
        "address": "A",
        "country": "India",
        "state": "Kerala",
        "city": "Kochi",
        "any_other_code1": "C1",
        "any_other_code2": "C2",
    }

    def setUp(self):
        super().setUp()
        for employee in (self.report, self.manager):
            EmployeeBankDetails.objects.create(
                employee_id=employee, bank_name="Old Bank", account_number="1"
            )

    def switch(self, on, *allowed):
        ProfileEditFeature.objects.all().delete()
        ProfileEditFeature.objects.create(is_enabled=on)
        DefaultAccessibility.objects.filter(feature="profile_edit").delete()
        row = DefaultAccessibility.objects.create(
            feature="profile_edit", filter={"feature": ["profile_edit"]}
        )
        row.employees.set(allowed)

    def bank_of(self, employee):
        return EmployeeBankDetails.objects.get(employee_id=employee).bank_name

    def own_routes(self, persona, employee):
        row = EmployeeBankDetails.objects.get(employee_id=employee)
        client = self.client_as(persona)
        return {
            "profile": lambda: client.post(
                reverse("employee-profile-bank-update"), self.DATA
            ),
            "update": lambda: client.post(
                reverse("employee-update-bank-details", args=[employee.pk]), self.DATA
            ),
            "view-update": lambda: client.post(
                reverse("employee-bank-details-view-update", args=[row.pk]), self.DATA
            ),
            "api": lambda: self.api(persona).put(
                f"/api/employee/employee-bank-details/{row.pk}/",
                {**self.DATA, "employee_id": employee.pk},
                format="json",
            ),
        }

    def test_switched_off_no_route_changes_the_own_bank_details(self):
        self.switch(True)
        for persona, employee in (
            ("report", self.report),
            ("manager_of_one", self.manager),
        ):
            for name, send in self.own_routes(persona, employee).items():
                with self.subTest(persona=persona, route=name):
                    self.assertNotEqual(send().status_code, 500)
                    self.assertEqual(self.bank_of(employee), "Old Bank")

    def test_with_editing_open_the_employee_changes_the_own_bank_details(self):
        self.switch(False)
        self.own_routes("report", self.report)["profile"]()
        self.assertEqual(self.bank_of(self.report), "New Bank")
        response = self.own_routes("manager_of_one", self.manager)["api"]()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.bank_of(self.manager), "New Bank")

    def test_an_employee_with_the_grant_changes_the_own_bank_details(self):
        self.switch(True, self.report)
        self.own_routes("report", self.report)["profile"]()
        self.assertEqual(self.bank_of(self.report), "New Bank")

    def test_a_manager_still_edits_a_report(self):
        self.switch(True)
        row = EmployeeBankDetails.objects.get(employee_id=self.report)
        self.client_as("manager_of_one").post(
            reverse("employee-bank-details-view-update", args=[row.pk]), self.DATA
        )
        self.assertEqual(self.bank_of(self.report), "New Bank")


class IndividualRequestApiTests(PeopleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shift = make_shift("Night")
        work_type = WorkType.objects.create(work_type="Remote")
        ShiftRequest.objects.create(
            employee_id=cls.report,
            shift_id=shift,
            requested_date=TODAY,
            description="PRIVATENOTE",
        )
        WorkTypeRequest.objects.create(
            employee_id=cls.report,
            work_type_id=work_type,
            requested_date=TODAY,
            description="PRIVATENOTE",
        )
        rotating_shift = RotatingShift.objects.create(
            name="RS", shift1=shift, shift2=make_shift("Day2")
        )
        RotatingShiftAssign.objects.create(
            employee_id=cls.report,
            rotating_shift_id=rotating_shift,
            start_date=TODAY,
            based_on="after",
        )
        rotating_type = RotatingWorkType.objects.create(
            name="RW",
            work_type1=work_type,
            work_type2=WorkType.objects.create(work_type="Office"),
        )
        RotatingWorkTypeAssign.objects.create(
            employee_id=cls.report,
            rotating_work_type_id=rotating_type,
            start_date=TODAY,
            based_on="after",
        )

    ROUTES = {
        "individual-shift-request/": "base.view_shiftrequest",
        "individual-worktype-request/": "base.view_worktyperequest",
        "individual-rotating-shifts/": "base.view_rotatingshiftassign",
        "individual-rotating-worktypes/": "base.view_rotatingworktypeassign",
    }

    def test_each_list_asks_for_its_own_permission(self):
        for route, needed in self.ROUTES.items():
            url = f"/api/base/{route}"
            for held in self.ROUTES.values():
                with self.subTest(route=route, held=held):
                    self.users["employee"].user_permissions.clear()
                    self.give("employee", held)
                    self.users["employee"] = type(self.employee_user).objects.get(
                        pk=self.employee_user.pk
                    )
                    response = self.api("employee").get(
                        url, {"employee_id": self.report.pk}
                    )
                    self.assertEqual(
                        response.status_code, 200 if held == needed else 400
                    )

    def test_the_employee_and_the_manager_read_the_lists(self):
        for route in self.ROUTES:
            for persona in ("report", "manager_of_one"):
                with self.subTest(route=route, persona=persona):
                    response = self.api(persona).get(
                        f"/api/base/{route}", {"employee_id": self.report.pk}
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["count"], 1)
