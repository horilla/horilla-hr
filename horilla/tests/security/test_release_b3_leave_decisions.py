"""Leave: who decides on a request, in which state, and what it does to the balance.

A decision is made once, by a second person, in the order of the approval chain, and
moves the balance of the employee who asked. Every refusal has a control.
"""

import datetime
import json
from types import SimpleNamespace
from unittest import mock

from django.contrib import admin
from django.db.models import ProtectedError
from django.test import RequestFactory

from base.models import Department, MultipleApprovalCondition, MultipleApprovalManagers
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit.factories import make_attendance, make_leave_type
from horilla.tests.security.leave_case import SOON, TODAY, LeaveDecisionCase
from leave.models import (
    AvailableLeave,
    CompensatoryLeaveRequest,
    LeaveAllocationRequest,
    LeaveGeneralSetting,
    LeaveRequest,
    LeaveRequestConditionApproval,
    LeaveType,
)

BULK = "/api/v1/leave/request-bulk-action/"
BULK_ALLOCATION = "/leave/leave-allocation-request-bulk-create/"


class ApproveTests(LeaveDecisionCase):
    def test_a_manager_approves_and_the_days_are_taken_once(self):
        leave = self.leave(self.report)
        self.approve("manager_of_one", leave)
        self.assertEqual((self.status(leave), self.days(self.report)), ("approved", 9))
        response = self.approve("manager_of_one", leave)
        self.assertEqual(self.days(self.report), 9)
        message = json.loads(response["HX-Trigger"])["horillaMessage"]
        self.assertEqual(message["level"], "error")

    def test_a_decided_request_is_not_approved_again(self):
        for state in ("rejected", "cancelled"):
            leave = self.leave(self.report, state)
            self.approve("hr_manager", leave)
            self.assertEqual(
                (self.status(leave), self.days(self.report)), (state, 10), state
            )

    def test_two_approvals_from_the_same_page_take_the_days_once(self):
        leave = self.leave(self.report)
        stale = LeaveRequest.objects.get(pk=leave.pk)
        self.approve("manager_of_one", leave)
        with mock.patch.object(LeaveRequest, "find", return_value=stale):
            self.approve("hr_manager", leave)
        self.assertEqual((self.status(leave), self.days(self.report)), ("approved", 9))

    def test_nobody_approves_an_own_request(self):
        leave = self.leave(self.hr)
        self.approve("hr_manager", leave)
        self.api_approve("hr_manager", leave)
        self.api("hr_manager").put(
            BULK, {"leave_request_id": [leave.pk]}, format="multipart"
        )
        self.assertEqual((self.status(leave), self.days(self.hr)), ("requested", 10))
        other = self.leave(self.report)
        self.api("hr_manager").put(
            BULK, {"leave_request_id": [other.pk]}, format="multipart"
        )
        self.assertEqual((self.status(other), self.days(self.report)), ("approved", 9))

    def test_a_superuser_approves_an_own_request_and_it_is_recorded(self):
        leave = self.leave(self.superuser)
        self.approve("superuser", leave)
        self.assertEqual(self.status(leave), "approved")
        self.assertTrue(self.recorded(leave))
        other = self.leave(self.report)
        self.approve("superuser", other)
        self.assertEqual(self.status(other), "approved")
        self.assertFalse(self.recorded(other))


class RejectTests(LeaveDecisionCase):
    def test_the_api_gives_the_days_back_to_the_person_who_asked(self):
        leave = self.leave(self.report, "approved", days=3)
        self.assertEqual(self.days(self.report), 7)
        response = self.api("manager_of_one").put(f"/api/v1/leave/reject/{leave.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.status(leave), "rejected")
        self.assertEqual((self.days(self.report), self.days(self.manager)), (10, 10))

    def test_rejecting_twice_gives_the_days_back_once(self):
        from leave.views import _reject_leave_request

        leave = self.leave(self.report, "approved", days=3)
        first = LeaveRequest.objects.get(pk=leave.pk)
        second = LeaveRequest.objects.get(pk=leave.pk)
        request = SimpleNamespace(user=self.hr_user, META={}, headers={})
        with mock.patch("leave.views.LeaveMailSendThread"):
            self.assertTrue(_reject_leave_request(request, first, "no"))
            self.assertFalse(_reject_leave_request(request, second, "no"))
        self.assertEqual((self.status(leave), self.days(self.report)), ("rejected", 10))

    def test_a_waiting_request_is_rejected_without_touching_the_balance(self):
        leave = self.leave(self.report)
        self.reject("manager_of_one", leave)
        self.assertEqual((self.status(leave), self.days(self.report)), ("rejected", 10))

    def test_a_cancelled_leave_stays_cancelled(self):
        leave = self.leave(self.report, "cancelled")
        self.reject("manager_of_one", leave)
        self.api("manager_of_one").put(f"/api/v1/leave/reject/{leave.pk}/")
        self.assertEqual(self.status(leave), "cancelled")

    def test_an_own_approved_leave_is_given_back_through_a_cancellation(self):
        leave = self.leave(self.hr, "approved")
        self.reject("hr_manager", leave)
        self.assertEqual((self.status(leave), self.days(self.hr)), ("approved", 9))
        waiting = self.leave(self.hr, start=SOON + datetime.timedelta(days=5))
        self.reject("hr_manager", waiting)
        self.assertEqual(self.status(waiting), "rejected")


class ChainTests(LeaveDecisionCase):
    def setUp(self):
        self.request = self.leave(self.colleague)

    def test_the_last_approver_waits_for_the_others(self):
        self.chain(self.request, self.hr, self.manager)
        self.approve("manager_of_one", self.request)
        self.api_approve("manager_of_one", self.request)
        self.api("manager_of_one").put(
            BULK, {"leave_request_id": [self.request.pk]}, format="multipart"
        )
        self.assertEqual(self.status(self.request), "requested")
        self.assertFalse(
            LeaveRequestConditionApproval.objects.filter(
                leave_request_id=self.request, is_approved=True
            ).exists()
        )
        self.approve("hr_manager", self.request)
        self.assertEqual(self.status(self.request), "requested")
        self.approve("manager_of_one", self.request)
        self.assertEqual(
            (self.status(self.request), self.days(self.colleague)), ("approved", 9)
        )

    def test_the_api_follows_the_same_order(self):
        self.chain(self.request, self.hr, self.manager)
        self.assertEqual(
            self.api_approve("manager_of_one", self.request).status_code, 400
        )
        self.assertEqual(self.api_approve("hr_manager", self.request).status_code, 200)
        self.assertEqual(self.status(self.request), "requested")
        self.assertEqual(
            self.api_approve("manager_of_one", self.request).status_code, 200
        )
        self.assertEqual(
            (self.status(self.request), self.days(self.colleague)), ("approved", 9)
        )

    def test_a_last_stage_filled_in_automatically_does_not_block_the_leave(self):
        """The requester is the last approver: that stage is already closed."""
        self.chain(self.request, self.hr, self.colleague)
        self.approve("hr_manager", self.request)
        self.assertEqual(
            (self.status(self.request), self.days(self.colleague)), ("approved", 9)
        )

    def test_a_chain_of_the_requester_alone_needs_the_permission(self):
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            reporting_manager_id=self.manager
        )
        self.chain(self.request, self.colleague)
        self.approve("manager_of_one", self.request)
        self.assertEqual(self.status(self.request), "requested")
        self.approve("hr_manager", self.request)
        self.assertEqual(
            (self.status(self.request), self.days(self.colleague)), ("approved", 9)
        )

    def test_a_later_approver_is_shown_the_request_when_it_is_their_turn(self):
        from leave.methods import filter_conditional_leave_request

        self.chain(self.request, self.hr, self.manager, self.employee)
        LeaveRequestConditionApproval.objects.filter(
            leave_request_id=self.request, sequence=2
        ).update(is_approved=True)
        request = SimpleNamespace(user=self.employee_user)
        self.assertEqual(list(filter_conditional_leave_request(request)), [])
        LeaveRequestConditionApproval.objects.filter(
            leave_request_id=self.request, sequence=1
        ).update(is_approved=True)
        self.assertEqual(
            list(filter_conditional_leave_request(request)), [self.request]
        )

    def test_what_was_not_approved_asks_every_approver_again(self):
        """An approval counts for the person, type and dates it was given for."""
        other_type = make_leave_type("Study", 12)
        self.give(self.report, other_type, 10)
        self.department_rule(self.manager, self.hr)
        later = datetime.timedelta(days=7)
        for change in (
            {"end_date": SOON + datetime.timedelta(days=5)},
            {"start_date": SOON + later, "end_date": SOON + later},
            {"leave_type_id": other_type},
            {
                "start_date_breakdown": "first_half",
                "end_date_breakdown": "first_half",
            },
            {"employee_id": Employee.objects.get(pk=self.colleague.pk)},
        ):
            leave = self.leave(self.report)
            self.assertEqual(self.stages(leave), [False, False])
            self.approve("manager_of_one", leave)
            leave = LeaveRequest.objects.get(pk=leave.pk)
            leave.description = "a corrected text"
            leave.save()
            self.assertEqual(self.stages(leave), [True, False], change)
            for name, value in change.items():
                setattr(leave, name, value)
            leave.save()
            self.assertEqual(self.stages(leave), [False, False], change)
            self.assertEqual(self.status(leave), "requested")
            LeaveRequest._base_manager.filter(pk=leave.pk).delete()

    def test_stages_that_no_rule_asks_for_any_more_go_too(self):
        leave = self.chain(self.leave(self.report), self.manager, self.hr)
        self.approve("manager_of_one", leave)
        leave = LeaveRequest.objects.get(pk=leave.pk)
        leave.employee_id = self.colleague
        leave.save()
        self.assertEqual(self.stages(leave), [])

    def department_rule(self, *managers):
        """Every leave of the department is approved by ``managers``, in this order."""
        department = Department.objects.create(department="Field")
        for person in (self.report, self.colleague):
            EmployeeWorkInformation.objects.filter(employee_id=person).update(
                department_id=department
            )
        rule = MultipleApprovalCondition.objects.create(
            department=department,
            condition_field="requested_days",
            condition_operator="gt",
            condition_value="0",
            company_id=self.company_a,
        )
        for sequence, manager in enumerate(managers, start=1):
            MultipleApprovalManagers.objects.create(
                condition_id=rule, sequence=sequence, employee_id=manager.pk
            )

    def stages(self, leave):
        return list(
            LeaveRequestConditionApproval.objects.filter(leave_request_id=leave)
            .order_by("sequence")
            .values_list("is_approved", flat=True)
        )

    def test_a_superuser_closes_every_stage(self):
        self.chain(self.request, self.hr, self.manager)
        self.approve("superuser", self.request)
        self.assertEqual(
            (self.status(self.request), self.days(self.colleague)), ("approved", 9)
        )


class AllocationTests(LeaveDecisionCase):
    def allocation(self, person, days=2, status="requested"):
        return LeaveAllocationRequest.objects.create(
            employee_id=person,
            leave_type_id=self.leave_type,
            requested_days=days,
            description="more",
            status=status,
        )

    def url(self, action, allocation):
        return f"/leave/leave-allocation-request-{action}/{allocation.pk}/"

    def test_two_approvals_give_the_days_once(self):
        from leave.services import approve_allocation
        from leave.views import _approve_leave_allocation

        allocation = self.allocation(self.report)
        first = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        second = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        third = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        request = SimpleNamespace(user=self.hr_user)
        self.assertTrue(_approve_leave_allocation(request, first))
        self.assertFalse(_approve_leave_allocation(request, second))
        self.assertFalse(approve_allocation(self.hr_user, third))
        self.assertEqual(
            (self.status(allocation), self.days(self.report)), ("approved", 12)
        )

    def test_two_rejections_take_the_days_back_once(self):
        from leave.views import _reject_leave_allocation

        allocation = self.allocation(self.report)
        self.post("hr_manager", self.url("approve", allocation))
        self.assertEqual(self.days(self.report), 12)
        first = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        second = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        request = SimpleNamespace(user=self.hr_user)
        self.assertTrue(_reject_leave_allocation(request, first, "no"))
        self.assertFalse(_reject_leave_allocation(request, second, "no"))
        self.assertEqual(
            (self.status(allocation), self.days(self.report)), ("rejected", 10)
        )

    def test_only_a_positive_number_of_days_is_allocated(self):
        for days in (-5, 0, None):
            allocation = self.allocation(self.report, days)
            self.post("hr_manager", self.url("approve", allocation))
            self.api("hr_manager").put(
                f"/api/v1/leave/allocation-approve/{allocation.pk}/"
            )
            self.assertEqual(
                (self.status(allocation), self.days(self.report)), ("requested", 10)
            )

    def test_the_first_allocation_of_a_type_starts_from_the_days_asked(self):
        other = LeaveType.objects.create(name="Study", total_days=5)
        allocation = LeaveAllocationRequest.objects.create(
            employee_id=self.report,
            leave_type_id=other,
            requested_days=2,
            description="more",
        )
        self.post("manager_of_one", self.url("approve", allocation))
        self.assertEqual(self.days(self.report, other), 2)

    def test_an_allocation_approved_in_the_meantime_is_not_deleted(self):
        allocation = self.allocation(self.report)
        stale = LeaveAllocationRequest.objects.get(pk=allocation.pk)
        self.post("hr_manager", self.url("approve", allocation))
        with self.assertRaises(ProtectedError):
            stale.delete()
        self.assertEqual(self.status(allocation), "approved")

    def test_nobody_approves_an_own_allocation(self):
        for persona, person in (("hr_manager", self.hr), ("superuser", self.superuser)):
            allocation = self.allocation(person)
            self.post(persona, self.url("approve", allocation))
            self.api(persona).put(f"/api/v1/leave/allocation-approve/{allocation.pk}/")
            self.assertEqual(
                (self.status(allocation), self.days(person)), ("requested", 10)
            )


class BulkAllocationTests(LeaveDecisionCase):
    """Leave given to several people at once and approved with it."""

    def allocate(self, persona, *employees, approve=True):
        data = {
            "leave_type_id": self.leave_type.pk,
            "employee_id": [
                employee if isinstance(employee, str) else str(employee.pk)
                for employee in employees
            ],
            "requested_days": "3",
            "description": "more",
        }
        if approve:
            data["is_approved"] = "on"
        return self.post(persona, BULK_ALLOCATION, **data)

    def made(self):
        return LeaveAllocationRequest.objects.count()

    def test_other_people(self):
        self.allocate("hr_manager", self.report, self.colleague)
        self.assertEqual((self.days(self.report), self.days(self.colleague)), (13, 13))
        self.allocate("manager_of_one", self.report)
        self.assertEqual(self.days(self.report), 16)
        self.assertEqual(self.made(), 3)

    def test_not_oneself_however_the_number_is_written(self):
        own = self.hr.pk
        for written in (f"{own}", f" {own}", f"{own} ", f"0{own}", f"+{own}"):
            self.allocate("hr_manager", self.report, written)
            self.assertEqual(
                (self.days(self.hr), self.days(self.report), self.made()),
                (10, 10, 0),
                repr(written),
            )
        # Asked for without the approval, it waits for somebody else.
        self.allocate("hr_manager", self.hr, approve=False)
        self.assertEqual((self.days(self.hr), self.made()), (10, 1))

    def test_a_manager_only_for_the_own_people(self):
        for other in (self.colleague, self.manager, f" {self.colleague.pk}"):
            self.allocate("manager_of_one", self.report, other)
            self.assertEqual((self.days(self.report), self.made()), (10, 0), other)

    def test_a_superuser_may_and_it_is_recorded(self):
        self.allocate("superuser", self.superuser, self.report)
        self.assertEqual((self.days(self.superuser), self.days(self.report)), (13, 13))
        for person, recorded in ((self.superuser, True), (self.report, False)):
            record = LeaveAllocationRequest.objects.get(employee_id=person)
            self.assertIs(self.recorded(record), recorded)

    def test_all_of_them_or_none(self):
        from leave.services import Decision, approve_allocation

        def second_fails(user, record):
            if record.employee_id == self.colleague:
                return Decision(record=record, message="no")
            return approve_allocation(user, record)

        with mock.patch("leave.services.approve_allocation", second_fails):
            self.allocate("hr_manager", self.report, self.colleague)
        self.assertEqual((self.days(self.report), self.made()), (10, 0))


class CompensatoryTests(LeaveDecisionCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        cls.earned = LeaveType.objects.create(
            name="Days Off Worked", is_compensatory_leave=True
        )

    def earned_request(self, person, days=2, status="requested"):
        return CompensatoryLeaveRequest.objects.create(
            employee_id=person,
            leave_type_id=self.earned,
            requested_days=days,
            description="worked",
            status=status,
        )

    def decide(self, persona, action, record):
        data = {"reason": "no"} if action == "reject" else {}
        self.post(persona, f"/leave/{action}-compensatory-leave/{record.pk}/", **data)

    def test_nobody_approves_an_own_request(self):
        self.give(self.hr, self.earned, 0)
        record = self.earned_request(self.hr)
        self.decide("hr_manager", "approve", record)
        self.assertEqual(
            (self.status(record), self.days(self.hr, self.earned)), ("requested", 0)
        )
        other = self.earned_request(self.report)
        self.decide("hr_manager", "approve", other)
        self.assertEqual(
            (self.status(other), self.days(self.report, self.earned)), ("approved", 2)
        )

    def test_a_superuser_approves_an_own_request_and_it_is_recorded(self):
        record = self.earned_request(self.superuser)
        self.decide("superuser", "approve", record)
        self.assertEqual(self.status(record), "approved")
        self.assertTrue(self.recorded(record))

    def test_rejecting_a_waiting_request_takes_nothing(self):
        self.give(self.report, self.earned, 5)
        record = self.earned_request(self.report)
        self.decide("hr_manager", "reject", record)
        self.assertEqual(
            (self.status(record), self.days(self.report, self.earned)), ("rejected", 5)
        )

    def test_rejecting_an_approved_request_takes_its_days_back_once(self):
        self.give(self.report, self.earned, 5)
        record = self.earned_request(self.report)
        self.decide("hr_manager", "approve", record)
        self.assertEqual(self.days(self.report, self.earned), 7)
        self.decide("hr_manager", "reject", record)
        self.decide("hr_manager", "reject", record)
        self.assertEqual(
            (self.status(record), self.days(self.report, self.earned)), ("rejected", 5)
        )

    def test_a_day_worked_is_earned_once(self):
        """Two requests over the same attendance: the second one gives nothing."""
        self.give(self.report, self.earned, 0)
        attendance = make_attendance(
            employee=self.report, attendance_date=TODAY - datetime.timedelta(days=3)
        )
        first, second = self.earned_request(self.report), self.earned_request(
            self.report
        )
        for record in (first, second):
            record.attendance_id.add(attendance)
        self.decide("hr_manager", "approve", first)
        self.decide("hr_manager", "approve", second)
        self.assertEqual(
            (self.status(first), self.status(second)), ("approved", "requested")
        )
        self.assertEqual(self.days(self.report, self.earned), 2)
        # Once the first one is given back, the day can be earned with the second.
        self.decide("hr_manager", "reject", first)
        self.decide("hr_manager", "approve", second)
        self.assertEqual(self.status(second), "approved")
        self.assertEqual(self.days(self.report, self.earned), 2)

    def test_a_request_approved_in_the_meantime_is_not_deleted(self):
        record = self.earned_request(self.report)
        stale = CompensatoryLeaveRequest.objects.get(pk=record.pk)
        self.decide("hr_manager", "approve", record)
        with self.assertRaises(ProtectedError):
            stale.delete()
        self.assertEqual(self.status(record), "approved")
        waiting = self.earned_request(self.report)
        waiting.delete()
        self.assertFalse(
            CompensatoryLeaveRequest.objects.filter(pk=waiting.pk).exists()
        )

    def test_what_the_allowance_does_not_cover_comes_from_the_carry_forward(self):
        self.give(self.report, self.earned, 1, carryforward=5)
        record = self.earned_request(self.report, 3, "approved")
        self.decide("hr_manager", "reject", record)
        balance = AvailableLeave.objects.get(
            employee_id=self.report, leave_type_id=self.earned
        )
        self.assertEqual((balance.available_days, balance.carryforward_days), (0, 3))


class CancellationTests(LeaveDecisionCase):
    def test_a_superuser_decides_on_an_own_cancellation_and_it_is_recorded(self):
        leave = self.leave(self.superuser, "cancel_requested")
        self.post("superuser", f"/leave/cancellation-approve/{leave.pk}/")
        self.assertEqual(
            (self.status(leave), self.days(self.superuser)), ("cancelled", 10)
        )
        self.assertTrue(self.recorded(leave))

    def test_nobody_else_does(self):
        leave = self.leave(self.hr, "cancel_requested")
        self.post("hr_manager", f"/leave/cancellation-approve/{leave.pk}/")
        self.assertEqual(self.status(leave), "cancel_requested")
        other = self.leave(self.report, "cancel_requested")
        self.post("hr_manager", f"/leave/cancellation-approve/{other.pk}/")
        self.assertEqual(
            (self.status(other), self.days(self.report)), ("cancelled", 10)
        )
        self.assertFalse(self.recorded(other))


class DeleteTests(LeaveDecisionCase):
    def bulk_delete(self, persona, *leaves):
        return self.api(persona).delete(
            BULK,
            {"leave_request_id": [leave.pk for leave in leaves]},
            format="multipart",
        )

    def test_the_api_deletes_only_requests_that_wait(self):
        kept = [
            self.leave(self.report, state, start=SOON + datetime.timedelta(days=3 * n))
            for n, state in enumerate(
                ("approved", "cancel_requested", "rejected", "cancelled")
            )
        ]
        kept.append(self.leave(self.manager, "cancel_requested"))
        waiting = self.leave(self.report, start=SOON + datetime.timedelta(days=30))
        own = self.leave(self.manager, start=SOON + datetime.timedelta(days=30))
        for persona in ("manager_of_one", "hr_manager"):
            self.bulk_delete(persona, *kept, waiting, own)
        left = LeaveRequest.objects.filter(pk__in=[leave.pk for leave in kept])
        self.assertEqual(left.count(), len(kept))
        self.assertFalse(LeaveRequest.objects.filter(pk__in=[waiting.pk, own.pk]))

    def test_a_leave_approved_in_the_meantime_is_not_deleted(self):
        leave = self.leave(self.report)
        stale = LeaveRequest.objects.get(pk=leave.pk)
        self.approve("hr_manager", leave)
        stale.delete()
        self.assertEqual(self.status(leave), "approved")
        waiting = self.leave(self.report, start=SOON + datetime.timedelta(days=5))
        waiting.delete()
        self.assertFalse(LeaveRequest.objects.filter(pk=waiting.pk).exists())


class ButtonTests(LeaveDecisionCase):
    """The approve button is offered to the person whose turn it is."""

    def offers(self, persona, leave):
        from horilla.horilla_middlewares import _thread_locals

        old = getattr(_thread_locals, "request", None)
        user = type(self.users[persona]).objects.get(pk=self.users[persona].pk)
        _thread_locals.request = SimpleNamespace(user=user)
        try:
            return LeaveRequest.objects.get(pk=leave.pk).is_approved()
        finally:
            _thread_locals.request = old

    def test_it_follows_the_chain_and_the_own_request_rule(self):
        leave = self.chain(self.leave(self.colleague), self.hr, self.manager)
        self.assertTrue(self.offers("hr_manager", leave))
        self.assertFalse(self.offers("manager_of_one", leave))
        self.assertTrue(self.offers("superuser", leave))
        own = self.leave(self.hr)
        self.assertFalse(self.offers("hr_manager", own))
        self.assertTrue(self.offers("superuser", own))


class PageTests(LeaveDecisionCase):
    """The buttons in the pages follow the same rules."""

    def actions(self, persona, record, column):
        from django.contrib.sessions.backends.db import SessionStore
        from django.test import RequestFactory

        from horilla.horilla_middlewares import _thread_locals

        old = getattr(_thread_locals, "request", None)
        request = RequestFactory().get("/")
        request.user = type(self.users[persona]).objects.get(pk=self.users[persona].pk)
        request.session = SessionStore()
        request.session.create()
        _thread_locals.request = request
        try:
            fresh = type(record).objects.get(pk=record.pk)
            return str(getattr(fresh, column)())
        finally:
            _thread_locals.request = old

    def test_the_leave_list(self):
        for record, approve in (
            (self.leave(self.report), True),
            (self.leave(self.hr), False),
            (self.leave(self.report, "rejected"), False),
        ):
            for column in (
                "confirmation_col",
                "leave_requests_detail_view_actions",
            ):
                body = self.actions("hr_manager", record, column)
                self.assertEqual("/request-approve/" in body, approve, column)

    def test_an_own_allocation_has_no_decision_buttons(self):
        for person, offered in ((self.report, True), (self.hr, False)):
            record = LeaveAllocationRequest.objects.create(
                employee_id=person,
                leave_type_id=self.leave_type,
                requested_days=2,
                description="more",
            )
            for column in ("confirm_col", "leave_detail_action"):
                body = self.actions("hr_manager", record, column)
                self.assertEqual("request-approve/" in body, offered, column)
                self.assertEqual("request-reject/" in body, offered, column)


class AdminSiteTests(LeaveDecisionCase):
    """The admin site has no way round the decision, which also moves the balance."""

    def page(self, model):
        request = RequestFactory().get("/")
        request.user = self.super_user
        return admin.site._registry[model], request

    def test_the_state_of_a_request_is_only_read(self):
        for model in (LeaveRequest, LeaveAllocationRequest, CompensatoryLeaveRequest):
            page, request = self.page(model)
            self.assertIn("status", page.get_readonly_fields(request), model)

    def test_the_stages_of_a_chain_are_only_read(self):
        leave = self.chain(self.leave(self.report), self.manager, self.hr)
        page, request = self.page(LeaveRequestConditionApproval)
        stage = LeaveRequestConditionApproval.objects.first()
        self.assertFalse(page.has_add_permission(request))
        self.assertFalse(page.has_change_permission(request, stage))
        self.assertFalse(page.has_delete_permission(request, stage))
        # A waiting request is still deleted, with its stages.
        page, request = self.page(LeaveRequest)
        self.assertEqual(page.get_deleted_objects([leave], request)[2], set())
        page.delete_model(request, leave)
        self.assertFalse(LeaveRequestConditionApproval.objects.exists())

    def test_an_earlier_version_does_not_open_a_decided_request(self):
        page, request = self.page(LeaveRequest)
        leave = self.leave(self.report)
        earlier = LeaveRequest.objects.get(pk=leave.pk)
        self.approve("hr_manager", leave)
        self.assertFalse(page.has_change_permission(request, earlier))
        self.assertFalse(page.has_delete_permission(request, earlier))

    def test_a_decided_leave_is_neither_edited_nor_deleted(self):
        page, request = self.page(LeaveRequest)
        approved = self.leave(self.report, "approved")
        waiting = self.leave(self.report, start=SOON + datetime.timedelta(days=5))
        for record, allowed in ((approved, False), (waiting, True)):
            self.assertIs(page.has_change_permission(request, record), allowed)
            self.assertIs(page.has_delete_permission(request, record), allowed)
        page.delete_queryset(request, LeaveRequest.objects.all())
        self.assertEqual(list(LeaveRequest.objects.all()), [approved])
