"""Leave: the days of a later cycle are for dates in that cycle.

A leave after the next reset may be requested and approved today. That brings the
balance forward; what it brought is not there for a leave before that reset.
"""

import datetime
from unittest import mock

from horilla.tests.security.leave_case import TODAY, LeaveDecisionCase
from leave import forecast
from leave.models import AvailableLeave, LeaveRequest, LeaveType
from leave.services import refund_leave_days

RESET = TODAY + datetime.timedelta(days=40)
NEXT_RESET = RESET + datetime.timedelta(days=30)


def day(number):
    return datetime.timedelta(days=number)


class ForecastCase(LeaveDecisionCase):
    carryforward_type = "no carryforward"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.auto = LeaveType.objects.create(
            name="No Approval",
            total_days=10,
            limit_leave=True,
            reset=True,
            reset_based="custom",
            custom_reset_days=30,
            carryforward_type=cls.carryforward_type,
            carryforward_max=100,
            require_approval="no",
        )
        for person in (cls.employee, cls.colleague):
            balance = cls.give(person, cls.auto, 1)
            AvailableLeave.objects.filter(pk=balance.pk).update(
                available_days=1, carryforward_days=0, reset_date=RESET
            )

    def balance(self, person=None):
        return AvailableLeave.objects.get(
            employee_id=person or self.employee, leave_type_id=self.auto
        )

    def ask(self, start, days, person=None, persona="employee"):
        """Ask for a leave on the web; the leave when it was granted, else None."""
        end = start + day(days - 1)
        person = person or self.employee
        self.post(
            persona,
            "/leave/leave-request-create/",
            employee_id=person.pk,
            leave_type_id=self.auto.pk,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            start_date_breakdown="full_day",
            end_date_breakdown="full_day",
            description="x",
        )
        return LeaveRequest.objects.filter(
            employee_id=person, start_date=start, end_date=end, status="approved"
        ).first()

    def fits(self, end, days):
        return forecast.check(self.balance(), end, days).ok


class LaterCycleTests(ForecastCase):
    def test_a_leave_after_the_reset_is_granted_from_the_days_of_that_cycle(self):
        leave = self.ask(RESET + day(2), 2)
        self.assertEqual(leave.provided_cycle, RESET)

    def test_those_days_are_not_there_for_a_leave_before_the_reset(self):
        self.assertIsNone(self.ask(TODAY + day(1), 8, self.colleague, "colleague"))
        self.assertIsNotNone(self.ask(RESET + day(2), 2))
        self.assertIsNone(self.ask(TODAY + day(1), 8))
        self.assertIsNone(self.ask(TODAY + day(1), 2))

    def test_the_rest_of_the_later_cycle_can_still_be_booked(self):
        self.ask(RESET + day(2), 2)
        self.assertIsNotNone(self.ask(RESET + day(5), 8))
        self.assertIsNone(self.ask(RESET + day(15), 3))

    def test_repeating_it_over_several_cycles_gives_no_day_of_the_current_one(self):
        start = TODAY + day(1)
        for number in range(3):
            later = RESET + day(30 * number + 2)
            self.assertIsNotNone(self.ask(later, 2), number)
            self.assertIsNone(self.ask(start, 8), number)
            start += day(9)
        early = LeaveRequest.objects.filter(
            employee_id=self.employee, end_date__lt=RESET, status="approved"
        )
        self.assertLessEqual(sum(leave.requested_days for leave in early), 1)

    def test_a_leave_of_a_later_cycle_leaves_the_one_between_alone(self):
        self.ask(RESET + day(2), 9)
        self.assertIsNotNone(self.ask(NEXT_RESET + day(2), 9))
        self.assertTrue(self.fits(RESET + day(15), 1))
        self.assertFalse(self.fits(RESET + day(15), 5))
        self.assertTrue(self.fits(NEXT_RESET + day(15), 1))

    def test_a_waiting_request_of_the_later_cycle_keeps_its_days(self):
        self.ask(RESET + day(2), 2)
        LeaveRequest.objects.create(
            employee_id=self.employee,
            leave_type_id=self.auto,
            start_date=RESET + day(5),
            end_date=RESET + day(9),
            description="x",
        )
        check = forecast.check(self.balance(), RESET + day(20), 4, include_pending=True)
        self.assertFalse(check.ok)
        self.assertTrue(
            forecast.check(self.balance(), RESET + day(20), 3, include_pending=True).ok
        )

    def test_the_days_are_there_once_the_cycle_has_started(self):
        self.ask(RESET + day(2), 2)
        with mock.patch("django.utils.timezone.localdate", return_value=RESET + day(1)):
            self.assertTrue(self.fits(RESET + day(12), 8))

    def test_undoing_the_later_leave_gives_the_current_days_back(self):
        leave = self.ask(RESET + day(2), 2)
        balance = self.balance()
        refund_leave_days(leave, balance)
        balance.save()
        leave.status = "cancelled"
        leave.save()
        self.assertTrue(self.fits(TODAY + day(5), 1))
        self.assertFalse(self.fits(TODAY + day(5), 2))


class CarryForwardTests(ForecastCase):
    carryforward_type = "carryforward"

    def test_the_days_held_now_can_still_be_taken_now(self):
        self.ask(RESET + day(2), 2)
        self.assertEqual(self.balance().total_leave_days, 9)
        self.assertTrue(self.fits(TODAY + day(5), 1))
        self.assertFalse(self.fits(TODAY + day(5), 2))

    def waiting(self, start, days=1):
        return LeaveRequest.objects.create(
            employee_id=self.employee,
            leave_type_id=self.auto,
            start_date=start,
            end_date=start + day(days - 1),
            description="x",
        )

    def test_the_approval_of_a_manager_follows_the_same_rule(self):
        self.auto.require_approval = "yes"
        self.auto.save()
        later = self.waiting(RESET + day(2), 2)
        self.post("hr_manager", f"/leave/request-approve/{later.pk}/?confirm=1")
        self.assertEqual(self.status(later), "approved")
        early = self.waiting(TODAY + day(3), 5)
        self.approve("hr_manager", early)
        self.api_approve("hr_manager", early)
        self.assertEqual(self.status(early), "requested")
        one_day = self.waiting(TODAY + day(20))
        self.approve("hr_manager", one_day)
        self.assertEqual(self.status(one_day), "approved")
