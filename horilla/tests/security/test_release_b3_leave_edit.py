"""Leave: a request is edited while it waits; a decided one only by HR, and the balance follows."""

import datetime
from unittest import mock

from horilla.tests.security.leave_case import SOON, LeaveDecisionCase
from leave.models import LeaveRequest

NEXT_DAY = SOON + datetime.timedelta(days=1)


class EditCase(LeaveDecisionCase):
    def edit(self, persona, leave, own=False, **changes):
        data = {
            "employee_id": leave.employee_id_id,
            "leave_type_id": leave.leave_type_id_id,
            "start_date": leave.start_date.isoformat(),
            "end_date": leave.end_date.isoformat(),
            "start_date_breakdown": "full_day",
            "end_date_breakdown": "full_day",
            "description": leave.description,
        }
        data.update(
            {
                key: value.isoformat() if hasattr(value, "isoformat") else value
                for key, value in changes.items()
            }
        )
        route = "user-request-update" if own else "request-update"
        return self.post(persona, f"/leave/{route}/{leave.pk}/", **data)

    def now(self, leave):
        fresh = LeaveRequest.objects.get(pk=leave.pk)
        return fresh.end_date, fresh.status


class OwnerTests(EditCase):
    def test_the_owner_edits_a_request_that_waits(self):
        leave = self.leave(self.employee)
        self.edit("employee", leave, own=True, end_date=NEXT_DAY)
        self.assertEqual(self.now(leave), (NEXT_DAY, "requested"))

    def test_the_owner_does_not_edit_a_decided_request(self):
        for number, state in enumerate(
            ("approved", "cancel_requested", "rejected", "cancelled")
        ):
            leave = self.leave(
                self.employee, state, start=SOON + datetime.timedelta(days=4 * number)
            )
            longer = leave.end_date + datetime.timedelta(days=1)
            self.edit("employee", leave, own=True, end_date=longer)
            self.assertEqual(self.now(leave), (leave.end_date, state), state)

    def test_a_manager_does_not_edit_an_own_decided_request(self):
        for persona, person in (
            ("manager_of_one", self.manager),
            ("hr_manager", self.hr),
        ):
            leave = self.leave(person, "approved")
            self.edit(persona, leave, end_date=NEXT_DAY)
            self.assertEqual(self.now(leave), (SOON, "approved"), persona)
            waiting = self.leave(person, start=SOON + datetime.timedelta(days=5))
            longer = waiting.end_date + datetime.timedelta(days=1)
            self.edit(persona, waiting, end_date=longer)
            self.assertEqual(self.now(waiting), (longer, "requested"), persona)


class DecidedLeaveTests(EditCase):
    def test_a_manager_without_the_permission_does_not_edit_it(self):
        leave = self.leave(self.report, "approved")
        self.edit("manager_of_one", leave, end_date=NEXT_DAY)
        self.assertEqual(self.now(leave), (SOON, "approved"))
        waiting = self.leave(self.report, start=SOON + datetime.timedelta(days=5))
        longer = waiting.end_date + datetime.timedelta(days=1)
        self.edit("manager_of_one", waiting, end_date=longer)
        self.assertEqual(self.now(waiting), (longer, "requested"))

    def test_other_days_give_the_old_ones_back_and_ask_for_approval_again(self):
        leave = self.leave(self.report, "approved")
        self.assertEqual(self.days(self.report), 9)
        self.edit("hr_manager", leave, end_date=NEXT_DAY)
        self.assertEqual(self.now(leave), (NEXT_DAY, "requested"))
        self.assertEqual(self.days(self.report), 10)
        self.approve("hr_manager", leave)
        self.assertEqual((self.status(leave), self.days(self.report)), ("approved", 8))

    def test_the_days_of_the_leave_itself_count_for_its_correction(self):
        leave = self.leave(self.report, "approved", days=6)
        self.assertEqual(self.days(self.report), 4)
        shorter = leave.end_date - datetime.timedelta(days=1)
        self.edit("hr_manager", leave, end_date=shorter)
        self.assertEqual(self.now(leave), (shorter, "requested"))
        self.assertEqual(self.days(self.report), 10)

    def test_a_corrected_text_changes_neither_the_state_nor_the_balance(self):
        leave = self.leave(self.report, "approved")
        self.edit("hr_manager", leave, description="corrected")
        leave.refresh_from_db()
        self.assertEqual((leave.description, leave.status), ("corrected", "approved"))
        self.assertEqual(self.days(self.report), 9)

    def test_a_leave_that_waits_for_a_cancellation_is_not_edited(self):
        leave = self.leave(self.report, "cancel_requested")
        self.edit("hr_manager", leave, end_date=NEXT_DAY)
        self.assertEqual(self.now(leave), (SOON, "cancel_requested"))

    def test_a_type_without_approval_is_charged_again_at_once(self):
        self.leave_type.require_approval = "no"
        self.leave_type.save()
        leave = self.leave(self.report, "approved")
        self.edit("hr_manager", leave, end_date=NEXT_DAY)
        self.assertEqual(self.now(leave), (NEXT_DAY, "approved"))
        self.assertEqual(self.days(self.report), 8)


class EditDuringADecisionTests(EditCase):
    """An edit that was opened while the request waited is not saved over the decision."""

    def test_an_allocation(self):
        from rest_framework.exceptions import ValidationError

        from horilla_api.api_serializers.leave.serializers import (
            LeaveAllocationRequestSerilaizer,
        )
        from leave.models import LeaveAllocationRequest

        def allocation():
            return LeaveAllocationRequest.objects.create(
                employee_id=self.report,
                leave_type_id=self.leave_type,
                requested_days=2,
                description="more",
            )

        def edit(record):
            serializer = LeaveAllocationRequestSerilaizer(
                record, data={"requested_days": 3}, partial=True
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

        opened = allocation()
        self.post("hr_manager", f"/leave/leave-allocation-request-approve/{opened.pk}/")
        with self.assertRaises(ValidationError):
            edit(opened)
        self.assertEqual(
            (self.status(opened), self.days(self.report)), ("approved", 12)
        )
        waiting = allocation()
        edit(waiting)
        waiting.refresh_from_db()
        self.assertEqual((waiting.requested_days, waiting.status), (3, "requested"))

    def test_a_leave_request(self):
        from leave.services import save_edited_leave_request

        opened = self.leave(self.report)
        self.approve("hr_manager", opened)
        opened.end_date = NEXT_DAY
        saved, _error = save_edited_leave_request(self.hr_user, opened)
        self.assertFalse(saved)
        self.assertEqual(self.now(opened), (SOON, "approved"))


class WithoutApprovalTests(EditCase):
    """A leave type that needs no approval: the days are taken when the request is made."""

    def setUp(self):
        self.leave_type.require_approval = "no"
        self.leave_type.save()

    def test_a_request_from_whatsapp_takes_its_days(self):
        from whatsapp import utils

        answers = {
            "leave_type": str(self.leave_type.pk),
            "start_date": SOON.isoformat(),
            "end_date": NEXT_DAY.isoformat(),
            "start_date_breakdown": "full_day",
            "end_date_breakdown": "full_day",
            "description": "x",
        }
        with mock.patch.object(utils, "get_meta_details_from_number", return_value={}):
            utils.leave_request_create(self.hr, answers)
        leave = LeaveRequest.objects.get(employee_id=self.hr)
        self.assertEqual((leave.status, self.days(self.hr)), ("approved", 8))

    def test_a_request_made_by_a_manager_takes_its_days_once(self):
        self.post(
            "manager_of_one",
            "/leave/request-creation/",
            employee_id=self.report.pk,
            leave_type_id=self.leave_type.pk,
            start_date=SOON.isoformat(),
            end_date=NEXT_DAY.isoformat(),
            start_date_breakdown="full_day",
            end_date_breakdown="full_day",
            description="x",
        )
        leave = LeaveRequest.objects.get(employee_id=self.report)
        self.assertEqual((leave.status, self.days(self.report)), ("approved", 8))
