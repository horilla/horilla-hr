"""Notifications sent when an employee's shift changes."""

from datetime import date, timedelta

from django.test import TestCase

from base.models import Roster, RotatingShift, RotatingShiftAssign, ShiftRequest
from base.roster_writers import notify_shift_changes, shift_changes
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee, make_user
from notifications.models import Notification

TODAY = date.today()
WEEK = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def day(offset):
    return TODAY + timedelta(days=offset)


def text(employee):
    return [
        notification.get_translated_verb()
        for notification in Notification.objects.filter(
            recipient=employee.employee_user_id
        ).order_by("id")
    ]


class Fixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Notice Ltd")
        cls.early = make_shift("Early", WEEK)
        cls.late = make_shift("Late", WEEK)
        cls.night = make_shift("Night", WEEK)
        cls.rotation = RotatingShift.objects.create(
            name="Early/Late", shift1=cls.early, shift2=cls.late
        )
        cls.employee = make_employee(
            company=company, email="worker@notice.test", shift=cls.night
        )
        cls.partner = make_employee(
            company=company, email="partner@notice.test", shift=cls.late
        )

    def add_bot(self):
        make_user("Horilla Bot")

    def request(self, **extra):
        values = {
            "employee_id": self.employee,
            "shift_id": self.early,
            "previous_shift_id": self.night,
            "requested_date": day(1),
            "requested_till": day(3),
            "description": "x",
        }
        values.update(extra)
        return ShiftRequest.objects.create(**values)

    def approve(self, shift_request):
        shift_request.approved = True
        shift_request.save()

    def manual(self, offset, **extra):
        values = {
            "employee": self.employee,
            "date": day(offset),
            "shift": self.late,
            "is_published": True,
            "source": "manual",
        }
        values.update(extra)
        return Roster.objects.create(**values)


class ApprovalNoticeTests(Fixture):
    def test_the_employee_is_told_the_shift_and_the_dates(self):
        self.add_bot()
        self.approve(self.request())
        self.assertEqual(
            text(self.employee),
            [
                "Your shift changes to Early from "
                f"{day(1):%d %b %Y} to {day(3):%d %b %Y}."
            ],
        )

    def test_a_swapped_employee_is_told_the_requesters_previous_shift(self):
        self.add_bot()
        self.approve(self.request(reallocate_to=self.partner))
        self.assertEqual(
            text(self.partner),
            [
                "Your shift changes to Night from "
                f"{day(1):%d %b %Y} to {day(3):%d %b %Y}."
            ],
        )

    def test_a_pending_request_tells_nobody(self):
        self.add_bot()
        self.request()
        self.assertEqual(text(self.employee), [])

    def test_saving_an_approved_request_again_tells_nobody_twice(self):
        self.add_bot()
        shift_request = self.request()
        self.approve(shift_request)
        shift_request.save()
        self.assertEqual(len(text(self.employee)), 1)

    def test_nothing_is_sent_without_the_bot(self):
        self.approve(self.request())
        self.assertEqual(Notification.objects.count(), 0)


class PermanentRequestNoticeTests(Fixture):
    def permanent(self):
        return self.request(
            is_permanent_shift=True, requested_date=TODAY, requested_till=None
        )

    def test_taking_effect_tells_the_employee(self):
        self.add_bot()
        self.approve(self.permanent())
        self.assertEqual(text(self.employee), ["Your shift has changed to Early."])

    def test_a_withdrawn_request_tells_the_employee_the_previous_shift(self):
        self.add_bot()
        shift_request = self.permanent()
        self.approve(shift_request)
        shift_request.approved = False
        shift_request.canceled = True
        shift_request.save()
        self.assertEqual(
            text(self.employee),
            ["Your shift has changed to Early.", "Your shift has changed to Night."],
        )


class ShiftChangeTests(Fixture):
    def test_a_rotation_switch_is_a_change_on_its_day(self):
        RotatingShiftAssign.objects.create(
            employee_id=self.employee,
            rotating_shift_id=self.rotation,
            start_date=TODAY,
            next_change_date=TODAY,
            based_on="after",
            rotate_after_day=3,
        )
        self.assertEqual(shift_changes(day(3)), {self.employee.pk: self.early})
        self.assertEqual(shift_changes(day(6)), {self.employee.pk: self.late})

    def test_a_day_inside_a_rotation_block_is_not_a_change(self):
        RotatingShiftAssign.objects.create(
            employee_id=self.employee,
            rotating_shift_id=self.rotation,
            start_date=TODAY,
            next_change_date=TODAY,
            based_on="after",
            rotate_after_day=3,
        )
        self.assertEqual(shift_changes(day(4)), {})

    def test_a_published_manual_row_is_a_change(self):
        self.manual(2)
        self.assertEqual(shift_changes(day(2)), {self.employee.pk: self.late})

    def test_a_draft_row_is_not_a_change(self):
        self.manual(2, is_published=False)
        self.assertEqual(shift_changes(day(2)), {})

    def test_a_day_off_between_the_same_shift_is_not_a_change(self):
        self.manual(1, shift=None, is_off=True)
        self.assertEqual(shift_changes(day(2)), {})

    def test_a_request_ending_is_a_change_back(self):
        self.approve(self.request())
        self.assertEqual(shift_changes(day(4)), {self.employee.pk: self.night})

    def test_the_day_after_a_change_is_not_a_change(self):
        self.manual(2)
        self.manual(3)
        self.assertEqual(shift_changes(day(3)), {})


class DailyNoticeTests(Fixture):
    def test_the_employee_is_told_on_the_day(self):
        self.add_bot()
        self.manual(2)
        self.assertEqual(notify_shift_changes(day(2)), 1)
        self.assertEqual(text(self.employee), ["Your shift has changed to Late."])

    def test_nobody_is_told_when_nothing_changes(self):
        self.add_bot()
        self.manual(2)
        self.assertEqual(notify_shift_changes(day(1)), 0)
        self.assertEqual(Notification.objects.count(), 0)
