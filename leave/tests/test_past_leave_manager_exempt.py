"""
Past Leave Restriction exempts superusers and the manager of the employee the
request is for, and nobody else.
"""

from datetime import date, timedelta
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import TestCase

from horilla import horilla_middlewares
from horilla.testkit import make_company, make_employee, make_user
from leave.models import (
    AvailableLeave,
    EmployeePastLeaveRestrict,
    LeaveRequest,
    LeaveType,
)

PAST_DATES_MESSAGE = "cannot be made for past dates"


class PastLeaveManagerExemptionTests(TestCase):
    def setUp(self):
        self.company = make_company("Past Leave Co")
        self.manager_user = make_user("past_manager")
        self.manager = make_employee(
            company=self.company,
            email="past_manager@test.horilla",
            user=self.manager_user,
        )
        self.staff_user = make_user("past_staff")
        self.staff = make_employee(
            company=self.company, email="past_staff@test.horilla", user=self.staff_user
        )
        self.colleague_user = make_user("past_colleague")
        self.colleague = make_employee(
            company=self.company,
            email="past_colleague@test.horilla",
            user=self.colleague_user,
        )
        self.admin_user = make_user("past_admin", is_superuser=True)
        make_employee(
            company=self.company, email="past_admin@test.horilla", user=self.admin_user
        )
        self._set_reporting_manager(self.staff, self.manager)
        self.restriction = EmployeePastLeaveRestrict.objects.create(
            enabled=True, company_id=self.company
        )
        self.leave_type = LeaveType.objects.create(
            name="Past Leave Type", total_days=20
        )
        for employee in (self.manager, self.staff, self.colleague):
            AvailableLeave.objects.create(
                employee_id=employee,
                leave_type_id=self.leave_type,
                available_days=20,
                carryforward_days=0,
                total_leave_days=20,
            )
        self.addCleanup(self._clear_request)

    def _set_reporting_manager(self, employee, manager):
        work_info = employee.employee_work_info
        work_info.reporting_manager_id = manager
        work_info.save()

    def _clear_request(self):
        horilla_middlewares._thread_locals.request = None

    def _is_blocked(self, requester_user, employee):
        horilla_middlewares._thread_locals.request = SimpleNamespace(
            user=requester_user
        )
        yesterday = date.today() - timedelta(days=1)
        leave = LeaveRequest(
            employee_id=employee,
            leave_type_id=self.leave_type,
            start_date=yesterday,
            end_date=yesterday,
            start_date_breakdown="full_day",
            end_date_breakdown="full_day",
            description="past leave",
        )
        try:
            leave.clean()
        except ValidationError as error:
            return PAST_DATES_MESSAGE in str(error).lower()
        return False

    def test_employee_is_blocked_for_their_own_past_leave(self):
        self.assertTrue(self._is_blocked(self.staff_user, self.staff))

    def test_manager_may_create_past_leave_for_a_subordinate(self):
        self.assertFalse(self._is_blocked(self.manager_user, self.staff))

    def test_manager_is_blocked_for_their_own_past_leave(self):
        self.assertTrue(self._is_blocked(self.manager_user, self.manager))

    def test_unrelated_employee_is_blocked_for_someone_elses_leave(self):
        self.assertTrue(self._is_blocked(self.colleague_user, self.staff))

    def test_manager_of_someone_else_cannot_act_for_this_employee(self):
        self.assertTrue(self._is_blocked(self.manager_user, self.colleague))

    def test_employee_who_is_their_own_reporting_manager_is_still_blocked(self):
        self._set_reporting_manager(self.colleague, self.colleague)
        self.assertTrue(self._is_blocked(self.colleague_user, self.colleague))

    def test_superuser_is_exempt(self):
        self.assertFalse(self._is_blocked(self.admin_user, self.staff))

    def test_nothing_is_blocked_when_the_restriction_is_off(self):
        self.restriction.enabled = False
        self.restriction.save()
        self.assertFalse(self._is_blocked(self.staff_user, self.staff))
