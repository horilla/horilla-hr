"""Leave API: a request is held to the rules of the web form, in the shape the app reads."""

import datetime

from base.models import Department
from employee.models import EmployeeWorkInformation
from horilla.tests.security.leave_case import SOON, LeaveDecisionCase
from leave.models import (
    AvailableLeave,
    LeaveAllocationRequest,
    LeaveRequest,
    LeaveType,
    RestrictLeave,
)

MINE = "/api/v1/leave/user-request/"
TEAM = "/api/v1/leave/request/"


class RequestRuleTests(LeaveDecisionCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        department = Department.objects.create(department="Closing Books")
        department.company_id.add(cls.company_a)
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.employee, cls.report]
        ).update(department_id=department)
        restriction = RestrictLeave.objects.create(
            title="Year end",
            start_date=SOON,
            end_date=SOON + datetime.timedelta(days=2),
            include_all=True,
            company_id=cls.company_a,
        )
        restriction.department.add(department)

    def ask(self, persona, url=MINE, **data):
        body = {
            "leave_type_id": self.leave_type.pk,
            "start_date": SOON.isoformat(),
            "end_date": SOON.isoformat(),
            "description": "x",
        }
        body.update(data)
        return self.api(persona).post(url, body, format="json")

    def test_restricted_days_are_refused(self):
        response = self.ask("employee")
        self.assertEqual(response.status_code, 400)
        self.assertIn("restricted", str(response.data["non_field_errors"][0]))
        response = self.ask("manager_of_one", TEAM, employee_id=self.report.pk)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(LeaveRequest.objects.exists())

    def test_other_days_are_accepted(self):
        free = (SOON + datetime.timedelta(days=5)).isoformat()
        response = self.ask("employee", start_date=free, end_date=free)
        self.assertEqual(response.status_code, 201, response.data)
        response = self.ask(
            "manager_of_one",
            TEAM,
            employee_id=self.report.pk,
            start_date=free,
            end_date=free,
        )
        self.assertEqual(response.status_code, 201, response.data)

    def test_an_edit_does_not_move_a_request_to_restricted_days(self):
        free = SOON + datetime.timedelta(days=5)
        leave = self.leave(self.employee, start=free)
        body = {
            "leave_type_id": self.leave_type.pk,
            "start_date": SOON.isoformat(),
            "end_date": SOON.isoformat(),
            "description": "x",
        }
        response = self.api("employee").put(f"{MINE}{leave.pk}/", body, format="json")
        self.assertEqual(response.status_code, 400)
        leave.refresh_from_db()
        self.assertEqual(leave.start_date, free)
        later = (free + datetime.timedelta(days=2)).isoformat()
        body.update(start_date=later, end_date=later)
        response = self.api("employee").put(f"{MINE}{leave.pk}/", body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.status(leave), "requested")

    def test_the_field_errors_keep_their_shape(self):
        free = SOON + datetime.timedelta(days=5)
        response = self.ask(
            "employee", start_date=free.isoformat(), end_date=SOON.isoformat()
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("end_date", response.data)
        self.leave_type.require_attachment = "yes"
        self.leave_type.save()
        response = self.ask(
            "employee", start_date=free.isoformat(), end_date=free.isoformat()
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("attachment", response.data)


class AllocationRuleTests(LeaveDecisionCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.earned = LeaveType.objects.create(
            name="Days Off Worked", is_compensatory_leave=True
        )

    def ask(
        self, persona="employee", url="/api/v1/leave/user-allocation-request/", **data
    ):
        body = {
            "leave_type_id": self.leave_type.pk,
            "requested_days": 2,
            "description": "x",
        }
        body.update(data)
        return self.api(persona).post(url, body, format="json")

    def test_the_days_are_a_positive_number(self):
        for days in (-3, 0):
            response = self.ask(requested_days=days)
            self.assertEqual(response.status_code, 400, days)
            self.assertIn("requested_days", response.data)
        self.assertFalse(LeaveAllocationRequest.objects.exists())
        self.assertEqual(self.ask().status_code, 200)

    def test_earned_leave_is_not_allocated(self):
        response = self.ask(leave_type_id=self.earned.pk)
        self.assertEqual(response.status_code, 400)
        self.assertIn("leave_type_id", response.data)

    def test_an_edit_follows_the_same_rule(self):
        self.ask()
        allocation = LeaveAllocationRequest.objects.get()
        url = f"/api/v1/leave/user-allocation-request/{allocation.pk}/"
        body = {
            "leave_type_id": self.leave_type.pk,
            "requested_days": -4,
            "description": "x",
        }
        response = self.api("employee").put(url, body, format="json")
        self.assertEqual(response.status_code, 400)
        body["requested_days"] = 0.5
        response = self.api("employee").put(url, body, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        allocation.refresh_from_db()
        self.assertEqual(allocation.requested_days, 0.5)

    def test_the_web_form_follows_it_too(self):
        def ask(days):
            self.post(
                "employee",
                "/leave/leave-allocation-request-create/",
                employee_id=self.employee.pk,
                leave_type_id=self.leave_type.pk,
                requested_days=days,
                description="x",
            )
            return LeaveAllocationRequest.objects.count()

        self.assertEqual(ask(-3), 0)
        self.assertEqual(ask(3), 1)


class BalanceTests(LeaveDecisionCase):
    def test_a_failed_approval_says_why(self):
        leave = self.leave(self.report, days=3)
        AvailableLeave.objects.filter(employee_id=self.report).update(available_days=1)
        response = self.api_approve("hr_manager", leave)
        self.assertEqual(response.status_code, 400)
        self.assertIn("non_field_errors", response.data)
        self.assertEqual(self.status(leave), "requested")
