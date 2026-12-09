"""Multiple-approval chains list their managers in sequence order, whatever order the rows come back in."""

from datetime import date, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from horilla.testkit import make_company, make_employee, make_user
from leave.models import (
    AvailableLeave,
    LeaveRequest,
    LeaveRequestConditionApproval,
    LeaveType,
)
from leave.views import multiple_approvals_check


class MultipleApprovalOrderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        company = make_company("Chain Co")
        cls.owner = make_employee(
            company=company,
            email="chain_owner@test.horilla",
            user=make_user("chain_owner", password="secret123"),
        )
        cls.first = make_employee(
            company=company,
            email="chain_first@test.horilla",
            user=make_user("chain_first", password="secret123"),
        )
        cls.second = make_employee(
            company=company,
            email="chain_second@test.horilla",
            user=make_user("chain_second", password="secret123"),
        )
        leave_type = LeaveType.objects.create(name="Chain Leave", total_days=20)
        AvailableLeave.objects.create(
            employee_id=cls.owner,
            leave_type_id=leave_type,
            available_days=10,
            carryforward_days=0,
            total_leave_days=10,
        )
        start = date.today() + timedelta(days=3)
        leave = LeaveRequest(
            employee_id=cls.owner,
            leave_type_id=leave_type,
            start_date=start,
            end_date=start,
            start_date_breakdown="full_day",
            end_date_breakdown="full_day",
            requested_days=1,
            description="chain",
            approved_available_days=0,
            approved_carryforward_days=0,
            status="requested",
        )
        leave.no_approval()
        leave.save()
        cls.leave = LeaveRequest.objects.get(pk=leave.pk)
        # Created in the wrong order on purpose: the second approver's row comes first.
        LeaveRequestConditionApproval.objects.create(
            sequence=2, leave_request_id=cls.leave, manager_id=cls.second
        )
        LeaveRequestConditionApproval.objects.create(
            sequence=1, leave_request_id=cls.leave, manager_id=cls.first
        )

    def test_model_lists_managers_in_sequence_order(self):
        chain = self.leave.multiple_approvals()
        self.assertEqual(chain["managers"], [self.first, self.second])
        self.assertEqual([a.sequence for a in chain["approvals"]], [1, 2])

    def test_view_helper_lists_managers_in_sequence_order(self):
        chain = multiple_approvals_check(self.leave.pk)
        self.assertEqual(chain["managers"], [self.first, self.second])

    def test_last_manager_is_the_final_approver(self):
        # The approve view completes the request when the approver is managers[-1].
        chain = self.leave.multiple_approvals()
        self.assertEqual(chain["managers"][-1], self.second)
        self.assertNotEqual(chain["managers"][-1], self.first)

    def test_rows_are_fetched_with_an_explicit_sequence_order(self):
        # Without an ORDER BY the database may return the rows in any order (it follows the join
        # plan), which made the first approver look like the last one. Check the query asks for it.
        leave = LeaveRequest.objects.get(pk=self.leave.pk)
        with CaptureQueriesContext(connection) as queries:
            leave.multiple_approvals()
        sql = " ".join(q["sql"] for q in queries.captured_queries).lower()
        self.assertIn("order by", sql)
        self.assertIn("sequence", sql.split("order by", 1)[1])
