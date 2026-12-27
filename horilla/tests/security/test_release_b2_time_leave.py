"""Leave: whose requests, balances and conflicts a person is shown.

A person sees their own records and those of the people who report to them; the
view permission shows all. A manager named by a multiple-approval condition
keeps what they need for the request they decide. Every refusal has a control.
"""

import datetime
import json

from django.urls import reverse
from rest_framework.test import APIClient

from base.models import MultipleApprovalCondition, MultipleApprovalManagers
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_leave_request, make_leave_type
from horilla.tests.security.base import SecurityProofCase
from leave.models import (
    AvailableLeave,
    CompensatoryLeaveRequest,
    LeaveAllocationRequest,
    LeaveGeneralSetting,
    LeaveRequestConditionApproval,
    LeaveType,
)

TODAY = datetime.date.today()
SOON = TODAY + datetime.timedelta(days=10)


class LeaveCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Department

        cls.leave_type = make_leave_type("Secret Type", 12)
        for person, days in ((cls.report, 7), (cls.colleague, 9), (cls.manager, 3)):
            AvailableLeave.objects.create(
                employee_id=person, leave_type_id=cls.leave_type, available_days=days
            )
        cls.department = Department.objects.create(department="Shared Dept")
        cls.department.company_id.add(cls.company_a)
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.report, cls.colleague, cls.employee, cls.manager]
        ).update(department_id=cls.department)

    def leave(self, employee, start=SOON, end=SOON, status="requested"):
        return make_leave_request(
            employee=employee,
            leave_type=self.leave_type,
            start_date=start,
            end_date=end,
            status=status,
        )

    def api(self, persona):
        client = APIClient()
        client.force_authenticate(user=self.users[persona])
        return client

    def name_approver(self, request, employee):
        condition = MultipleApprovalCondition.objects.create(
            department=self.department,
            condition_field="requested_days",
            condition_operator="equal",
        )
        MultipleApprovalManagers.objects.create(
            condition_id=condition, sequence=1, employee_id=employee.pk
        )
        LeaveRequestConditionApproval.objects.create(
            sequence=1, leave_request_id=request, manager_id=employee
        )


class AllocationListTests(LeaveCase):
    url = "/leave/list-leave-allocation-request/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for person in (cls.report, cls.colleague):
            LeaveAllocationRequest.objects.create(
                employee_id=person,
                leave_type_id=cls.leave_type,
                requested_days=2,
                description=f"note of {person.employee_first_name}",
            )

    def body(self, persona):
        return self.client_as(persona).get(self.url, **self.HTMX).content.decode()

    def test_an_employee_sees_only_own_requests(self):
        self.assertNotIn("note of", self.body("employee"))
        self.assertIn("note of Colleague", self.body("colleague"))
        self.assertNotIn("note of Report", self.body("colleague"))

    def test_a_manager_sees_the_team_and_hr_everybody(self):
        manager = self.body("manager_of_one")
        self.assertIn("note of Report", manager)
        self.assertNotIn("note of Colleague", manager)
        hr = self.body("hr_manager")
        self.assertIn("note of Report", hr)
        self.assertIn("note of Colleague", hr)


class CompensatoryListTests(LeaveCase):
    url = "/leave/compensatory-list/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        LeaveType.objects.create(name="Days Off Worked", is_compensatory_leave=True)
        for person in (cls.report, cls.colleague):
            CompensatoryLeaveRequest.objects.create(
                employee_id=person,
                leave_type_id=cls.leave_type,
                requested_days=1,
                description=f"worked by {person.employee_first_name}",
            )

    def body(self, persona, url=None):
        response = self.client_as(persona).get(url or self.url, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def people(self, persona):
        body = self.body(persona)
        return "Colleague Proof" in body, "Report Proof" in body

    def test_an_employee_sees_only_own_requests(self):
        self.assertEqual(self.people("employee"), (False, False))
        self.assertEqual(self.people("colleague"), (True, False))

    def test_a_manager_sees_the_team_and_hr_everybody(self):
        self.assertEqual(self.people("manager_of_one"), (False, True))
        self.assertEqual(self.people("hr_manager"), (True, True))


class AllocationApiTests(LeaveCase):
    url = "/api/leave/allocation-request/"

    def post(self, persona, employee):
        response = self.api(persona).post(
            self.url,
            {
                "employee_id": employee.pk,
                "leave_type_id": self.leave_type.pk,
                "requested_days": 3,
                "description": "more days",
            },
            format="json",
        )
        rows = LeaveAllocationRequest.objects.filter(employee_id=employee)
        return response.status_code, rows.count()

    def test_nobody_requests_for_a_person_outside_their_scope(self):
        self.assertEqual(self.post("employee", self.colleague), (403, 0))
        self.assertEqual(self.post("manager_of_one", self.colleague), (403, 0))
        response = self.api("employee").post(
            "/api/v1/leave/allocation-request/",
            {
                "employee_id": self.colleague.pk,
                "leave_type_id": self.leave_type.pk,
                "requested_days": 3,
                "description": "more days",
            },
            format="json",
        )
        self.assertEqual(response.status_code, 403)

    def test_self_the_manager_and_hr_still_request(self):
        self.assertEqual(self.post("employee", self.employee), (201, 1))
        self.assertEqual(self.post("manager_of_one", self.report), (201, 1))
        self.assertEqual(self.post("hr_manager", self.colleague), (201, 1))

    def test_a_missing_employee_is_a_plain_form_error(self):
        response = self.api("employee").post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 400)


class LeaveBalanceTests(LeaveCase):
    """The balance and the leave types of an employee, on every route."""

    def details(self, persona, employee):
        response = self.client_as(persona).post(
            reverse("employee-leave-details"),
            {"employee_id": employee.pk, "leave_type": self.leave_type.pk},
        )
        if response.status_code != 200:
            return None
        return response.json().get("leave_count")

    def available(self, persona, employee):
        return (
            self.client_as(persona)
            .get(
                reverse("employee-available-leave-count"),
                {
                    "employee_id": employee.pk,
                    "leave_type_id": self.leave_type.pk,
                    "start_date": SOON.isoformat(),
                    "end_date": SOON.isoformat(),
                },
                **self.HTMX,
            )
            .context.get("available_leave")
        )

    def types(self, persona, employee):
        response = self.client_as(persona).get(
            reverse("get-employee-leave-types"),
            {"employee_id": employee.pk},
            **self.HTMX,
        )
        return "Secret Type" in response.content.decode()

    def test_the_balance_of_an_unrelated_employee_is_not_given(self):
        for persona in ("employee", "manager_of_one"):
            self.assertIsNone(self.details(persona, self.colleague), persona)
            self.assertIsNone(self.available(persona, self.colleague), persona)
        self.assertFalse(self.types("manager_of_one", self.colleague))

    def test_self_the_manager_and_hr_see_the_balance(self):
        self.assertEqual(self.details("colleague", self.colleague), 9)
        self.assertEqual(self.details("manager_of_one", self.report), 7)
        self.assertEqual(self.details("hr_manager", self.colleague), 9)
        self.assertIsNotNone(self.available("colleague", self.colleague))
        self.assertIsNotNone(self.available("manager_of_one", self.report))
        self.assertIsNotNone(self.available("hr_manager", self.colleague))
        self.assertTrue(self.types("manager_of_one", self.report))
        self.assertTrue(self.types("manager_of_one", self.manager))
        self.assertTrue(self.types("hr_manager", self.colleague))

    def test_a_named_approver_sees_the_balance_for_the_request(self):
        self.name_approver(self.leave(self.colleague), self.employee)
        self.assertEqual(self.details("employee", self.colleague), 9)
        self.assertIsNotNone(self.available("employee", self.colleague))
        self.assertIsNone(self.details("employee", self.report))

    def test_the_request_form_does_not_list_the_types_of_others(self):
        def page(employee):
            url = f"/leave/leave-request-creation/{self.leave_type.pk}/{employee.pk}/"
            return (
                self.client_as("manager_of_one")
                .get(url, **self.HTMX)
                .content.decode()
                .count("Secret Type")
            )

        AvailableLeave.objects.filter(employee_id=self.manager).delete()
        self.assertEqual(page(self.colleague), 0)
        self.assertGreater(page(self.report), 0)

    def test_the_api_lists_leave_types_in_scope_only(self):
        def status(persona, employee, prefix="/api/"):
            return (
                self.api(persona)
                .get(f"{prefix}leave/employee-leave-type/{employee.pk}/")
                .status_code
            )

        self.assertEqual(status("employee", self.colleague), 403)
        self.assertEqual(status("employee", self.colleague, "/api/v1/"), 403)
        self.assertEqual(status("manager_of_one", self.colleague), 403)
        self.assertEqual(status("colleague", self.colleague), 200)
        self.assertEqual(status("manager_of_one", self.report), 200)
        self.assertEqual(status("hr_manager", self.colleague), 200)


class InterviewConflictTests(LeaveCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from horilla.testkit.factories import make_candidate, make_recruitment
        from recruitment.models import InterviewSchedule

        candidate = make_candidate(
            recruitment=make_recruitment(company=cls.company_a),
            email="hidden-candidate@test.horilla",
        )
        type(candidate).objects.filter(pk=candidate.pk).update(name="Hidden Candidate")
        for person in (cls.colleague, cls.report):
            interview = InterviewSchedule.objects.create(
                candidate_id=candidate,
                interview_date=SOON + datetime.timedelta(days=1),
                interview_time=datetime.time(10, 0),
            )
            interview.employee_id.add(person)

    def ask(self, persona, employee, days=2):
        return self.client_as(persona).get(
            "/leave/check-interview-conflicts/",
            {
                "employee_id": employee.pk,
                "start_date": SOON.isoformat(),
                "end_date": (SOON + datetime.timedelta(days=days)).isoformat(),
            },
        )

    def test_a_count_and_no_candidate_name(self):
        for persona, employee in (
            ("colleague", self.colleague),
            ("manager_of_one", self.report),
            ("hr_manager", self.colleague),
        ):
            response = self.ask(persona, employee)
            self.assertEqual(response.json(), {"interviews": 1}, persona)
        self.assertEqual(
            self.ask("colleague", self.colleague, days=0).json(), {"interviews": 0}
        )

    def test_an_unrelated_employee_is_refused(self):
        for persona in ("employee", "manager_of_one"):
            response = self.ask(persona, self.colleague)
            self.assertNotIn(b"interviews", response.content, persona)
            self.assertNotEqual(response.status_code, 200)


class CompensatoryDatesTests(LeaveCase):
    def dates(self, persona, employee):
        from horilla.testkit.factories import make_attendance

        day = TODAY - datetime.timedelta(days=9)
        make_attendance(employee=employee, attendance_date=day)
        response = self.client_as(persona).get(
            "/leave/get-leave-attendance-dates/",
            {"employee_id": employee.pk},
            **self.HTMX,
        )
        return 'name="attendance_id"' in response.content.decode()

    def test_attendance_dates_are_limited_to_the_scope(self):
        self.assertFalse(self.dates("employee", self.colleague))
        self.assertFalse(self.dates("manager_of_one", self.other))

    def test_self_the_manager_and_hr_get_the_dates(self):
        self.assertTrue(self.dates("employee", self.employee))
        self.assertTrue(self.dates("manager_of_one", self.report))
        self.assertTrue(self.dates("hr_manager", self.colleague))


class ClashListTests(LeaveCase):
    def rows(self, persona, request):
        response = self.client_as(persona).get(
            f"/leave/view-clashes/{request.pk}/", **self.HTMX
        )
        page = (response.context or {}).get("queryset")
        return sorted(row.employee_id_id for row in page) if page is not None else None

    def setUp(self):
        self.of_report = self.leave(self.report)
        self.of_colleague = self.leave(self.colleague)
        self.of_manager = self.leave(self.manager)

    def test_those_who_decide_the_request_see_all_clashes(self):
        others = sorted([self.colleague.pk, self.manager.pk])
        self.assertEqual(self.rows("manager_of_one", self.of_report), others)
        self.assertEqual(self.rows("hr_manager", self.of_report), others)
        self.name_approver(self.of_report, self.employee)
        self.assertEqual(self.rows("employee", self.of_report), others)

    def test_a_request_outside_the_scope_shows_nothing(self):
        self.assertFalse(self.rows("manager_of_one", self.of_colleague))
        self.name_approver(self.of_report, self.employee)
        self.assertFalse(self.rows("employee", self.of_colleague))

    def test_the_requester_sees_only_people_in_their_own_scope(self):
        self.assertEqual(self.rows("manager_of_one", self.of_manager), [self.report.pk])


class LeaveDashboardTests(LeaveCase):
    def setUp(self):
        self.leave(self.report, TODAY, TODAY, "approved")
        self.leave(self.colleague, TODAY, TODAY, "approved")

    def test_on_leave_today_is_the_team_of_the_manager(self):
        def people(persona):
            page = self.client_as(persona).get(
                "/leave/dashboard-on-leave/", **self.HTMX
            )
            return {row.employee_id_id for row in page.context["queryset"]}

        self.assertEqual(people("manager_of_one"), {self.report.pk})
        self.assertEqual(people("hr_manager"), {self.report.pk, self.colleague.pk})

    def test_the_leave_type_chart_needs_the_permission(self):
        def chart(persona):
            response = self.client_as(persona).get("/leave/leave-type-chart/")
            return json.loads(response.content)

        self.assertEqual(chart("employee"), {"no_permission": True})
        self.assertEqual(chart("hr_manager")["labels"], ["Secret Type"])


class CompensatoryFilterTests(LeaveCase):
    def test_the_permission_of_the_shown_records_counts(self):
        from django.contrib.auth.models import Permission

        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        LeaveType.objects.create(name="Days Off Worked", is_compensatory_leave=True)
        for person in (self.report, self.colleague):
            CompensatoryLeaveRequest.objects.create(
                employee_id=person, leave_type_id=self.leave_type, requested_days=1
            )

        def seen():
            page = self.client_as("employee").get(
                "/leave/filter-compensatory-leave/", **self.HTMX
            )
            return len(page.context["comp_leave_requests"].object_list)

        grant = self.employee_user.user_permissions
        grant.set(Permission.objects.filter(codename="view_leaveallocationrequest"))
        self.assertEqual(seen(), 0)
        grant.set(Permission.objects.filter(codename="view_compensatoryleaverequest"))
        self.assertEqual(seen(), 2)
