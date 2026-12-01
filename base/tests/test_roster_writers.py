"""
Roster rows written from rotating shifts and shift requests, and the daily top-up.
"""

from datetime import date, timedelta

from django.test import TestCase

from base.models import (
    EmployeeShift,
    Roster,
    RotatingShift,
    RotatingShiftAssign,
    ShiftRequest,
)
from base.roster_writers import WINDOW_DAYS, rotation_schedule, top_up_roster
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_company, make_employee

TODAY = date.today()


def day(offset):
    return TODAY + timedelta(days=offset)


def rows(employee):
    return {row.date: row for row in Roster.objects.entire().filter(employee=employee)}


class Fixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Writers Ltd")
        cls.early = EmployeeShift.objects.create(employee_shift="Early")
        cls.late = EmployeeShift.objects.create(employee_shift="Late")
        cls.night = EmployeeShift.objects.create(employee_shift="Night")
        cls.rotation = RotatingShift.objects.create(
            name="Early/Late", shift1=cls.early, shift2=cls.late
        )
        cls.employee = make_employee(
            company=company, email="worker@writers.test", shift=cls.night
        )
        cls.partner = make_employee(
            company=company, email="partner@writers.test", shift=cls.late
        )

    def assign(self, start=TODAY, based_on="after", **extra):
        values = {
            "employee_id": self.employee,
            "rotating_shift_id": self.rotation,
            "start_date": start,
            "next_change_date": start,
            "based_on": based_on,
            "rotate_after_day": 3,
        }
        values.update(extra)
        return RotatingShiftAssign.objects.create(**values)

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

    def default_shift(self):
        return EmployeeWorkInformation.objects.get(employee_id=self.employee).shift_id


class RotationRowTests(Fixture):
    def test_the_first_shift_starts_on_the_first_change(self):
        self.assign()
        found = rows(self.employee)
        self.assertNotIn(day(0), found)
        self.assertNotIn(day(2), found)
        self.assertEqual(found[day(3)].shift, self.early)
        self.assertEqual(found[day(5)].shift, self.early)
        self.assertEqual(found[day(6)].shift, self.late)
        self.assertEqual(found[day(9)].shift, self.early)

    def test_rows_are_published_and_marked_as_rotation(self):
        self.assign()
        row = rows(self.employee)[day(4)]
        self.assertEqual(
            (row.source, row.is_published, row.is_off), ("rotation", True, False)
        )

    def test_rows_stop_at_the_end_of_the_window(self):
        self.assign()
        found = rows(self.employee)
        self.assertEqual(max(found), day(WINDOW_DAYS))
        self.assertEqual(len(found), WINDOW_DAYS - 2)

    def test_the_roster_resolves_the_rotation_shift(self):
        self.assign()
        resolved = Roster.day_info(self.employee, day(4))
        self.assertEqual((resolved.source, resolved.shift), ("rotation", self.early))

    def test_a_manual_row_wins(self):
        Roster.objects.create(
            employee=self.employee,
            date=day(4),
            is_off=True,
            is_published=True,
            source="manual",
        )
        self.assign()
        self.assertEqual(rows(self.employee)[day(4)].source, "manual")
        self.assertTrue(rows(self.employee)[day(4)].is_off)

    def test_saving_again_changes_nothing(self):
        assign = self.assign()
        before = {row.date: row.pk for row in rows(self.employee).values()}
        assign.save()
        after = {row.date: row.pk for row in rows(self.employee).values()}
        self.assertEqual(before, after)

    def test_archiving_removes_future_rows_and_keeps_past_ones(self):
        Roster.objects.create(
            employee=self.employee,
            date=day(-2),
            shift=self.early,
            is_published=True,
            source="rotation",
        )
        assign = self.assign()
        assign.is_active = False
        assign.save()
        self.assertEqual(list(rows(self.employee)), [day(-2)])

    def test_deleting_removes_future_rows(self):
        assign = self.assign()
        assign.delete()
        self.assertEqual(rows(self.employee), {})

    def test_the_weekly_rotation_changes_on_the_chosen_weekday(self):
        self.assign(based_on="weekly", rotate_every_weekend="monday")
        found = rows(self.employee)
        monday = day((7 - TODAY.weekday()) % 7)
        self.assertEqual(min(found), monday)
        self.assertEqual(found[monday].shift, self.early)
        self.assertEqual(found[monday + timedelta(days=6)].shift, self.early)
        self.assertEqual(found[monday + timedelta(days=7)].shift, self.late)

    def test_the_monthly_rotation_holds_the_day_to_the_month_length(self):
        assign = self.assign(
            start=date(2027, 1, 20), based_on="monthly", rotate_every="31"
        )
        schedule = rotation_schedule(assign, date(2027, 1, 20), date(2027, 3, 31))
        self.assertNotIn(date(2027, 1, 30), schedule)
        self.assertEqual(schedule[date(2027, 1, 31)], self.early.pk)
        self.assertEqual(schedule[date(2027, 2, 27)], self.early.pk)
        self.assertEqual(schedule[date(2027, 2, 28)], self.late.pk)
        self.assertEqual(schedule[date(2027, 3, 30)], self.late.pk)
        self.assertEqual(schedule[date(2027, 3, 31)], self.early.pk)

    def test_the_last_day_rotation_follows_the_month(self):
        assign = self.assign(
            start=date(2027, 1, 15), based_on="monthly", rotate_every="last"
        )
        schedule = rotation_schedule(assign, date(2027, 1, 15), date(2027, 3, 1))
        self.assertEqual(schedule[date(2027, 1, 31)], self.early.pk)
        self.assertEqual(schedule[date(2027, 2, 27)], self.early.pk)
        self.assertEqual(schedule[date(2027, 2, 28)], self.late.pk)

    def test_the_assignment_shows_its_next_change(self):
        assign = self.assign()
        assign.refresh_from_db()
        self.assertEqual(
            (assign.next_change_date, assign.next_shift), (day(3), self.early)
        )

    def test_the_top_up_extends_the_window(self):
        self.assign()
        top_up_roster(today=day(30))
        self.assertEqual(max(rows(self.employee)), day(30 + WINDOW_DAYS))

    def test_an_employee_who_left_gets_no_rows(self):
        self.employee.is_active = False
        self.employee.save()
        self.assign()
        self.assertEqual(rows(self.employee), {})


class RequestRowTests(Fixture):
    def test_an_approved_request_writes_a_row_per_day(self):
        shift_request = self.request()
        self.approve(shift_request)
        found = rows(self.employee)
        self.assertEqual(sorted(found), [day(1), day(2), day(3)])
        self.assertEqual({row.shift for row in found.values()}, {self.early})
        self.assertEqual({row.source for row in found.values()}, {"request"})
        self.assertTrue(all(row.is_published for row in found.values()))

    def test_the_default_shift_is_left_alone(self):
        self.approve(self.request())
        self.assertEqual(self.default_shift(), self.night)

    def test_a_pending_request_writes_nothing(self):
        self.request()
        self.assertEqual(rows(self.employee), {})

    def test_the_roster_resolves_the_request_shift(self):
        self.approve(self.request())
        resolved = Roster.day_info(self.employee, day(2))
        self.assertEqual((resolved.source, resolved.shift), ("request", self.early))

    def test_days_already_past_get_no_row(self):
        self.approve(self.request(requested_date=day(-2), requested_till=day(1)))
        self.assertEqual(sorted(rows(self.employee)), [day(0), day(1)])

    def test_a_manual_row_wins(self):
        Roster.objects.create(
            employee=self.employee,
            date=day(2),
            is_off=True,
            is_published=True,
            source="manual",
        )
        self.approve(self.request())
        self.assertEqual(rows(self.employee)[day(2)].source, "manual")

    def test_a_request_takes_the_place_of_a_rotation_row(self):
        self.assign(start=day(-3))
        before = rows(self.employee)[day(2)]
        self.assertEqual(before.source, "rotation")
        self.approve(self.request(shift_id=self.night, previous_shift_id=self.early))
        after = rows(self.employee)[day(2)]
        self.assertEqual((after.source, after.shift), ("request", self.night))

    def test_rejecting_the_request_gives_the_rotation_back(self):
        self.assign(start=day(-3))
        shift_request = self.request(shift_id=self.night, previous_shift_id=self.early)
        self.approve(shift_request)
        shift_request.approved = False
        shift_request.canceled = True
        shift_request.save()
        found = rows(self.employee)
        self.assertEqual(
            {found[day(offset)].source for offset in (1, 2, 3)}, {"rotation"}
        )

    def test_rejecting_removes_the_rows(self):
        shift_request = self.request()
        self.approve(shift_request)
        shift_request.approved = False
        shift_request.canceled = True
        shift_request.save()
        self.assertEqual(rows(self.employee), {})

    def test_a_bulk_delete_removes_the_rows(self):
        shift_request = self.request()
        self.approve(shift_request)
        ShiftRequest.objects.filter(pk=shift_request.pk).delete()
        self.assertEqual(rows(self.employee), {})

    def test_a_pending_request_saved_again_leaves_other_rows_alone(self):
        self.approve(self.request())
        self.request(requested_date=day(10), requested_till=day(12))
        self.assertEqual(sorted(rows(self.employee)), [day(1), day(2), day(3)])

    def test_the_reallocated_employee_takes_the_previous_shift(self):
        shift_request = self.request(reallocate_to=self.partner)
        self.approve(shift_request)
        found = rows(self.partner)
        self.assertEqual(sorted(found), [day(1), day(2), day(3)])
        self.assertEqual({row.shift for row in found.values()}, {self.night})

    def test_rejecting_clears_the_reallocated_employee_too(self):
        shift_request = self.request(reallocate_to=self.partner)
        self.approve(shift_request)
        shift_request.approved = False
        shift_request.canceled = True
        shift_request.save()
        self.assertEqual(rows(self.partner), {})


class PermanentRequestTests(Fixture):
    def permanent(self, **extra):
        values = {
            "is_permanent_shift": True,
            "requested_date": TODAY,
            "requested_till": None,
        }
        values.update(extra)
        return self.request(**values)

    def test_approving_moves_the_default_shift(self):
        shift_request = self.permanent()
        self.approve(shift_request)
        self.assertEqual(self.default_shift(), self.early)
        self.assertEqual(rows(self.employee), {})

    def test_rejecting_puts_the_previous_shift_back(self):
        shift_request = self.permanent()
        self.approve(shift_request)
        shift_request.approved = False
        shift_request.canceled = True
        shift_request.save()
        self.assertEqual(self.default_shift(), self.night)

    def test_a_pending_request_changes_nothing(self):
        self.permanent()
        self.assertEqual(self.default_shift(), self.night)

    def test_a_future_request_waits_for_its_date(self):
        shift_request = self.permanent(requested_date=day(5))
        self.approve(shift_request)
        self.assertEqual(self.default_shift(), self.night)
        top_up_roster(today=day(4))
        self.assertEqual(self.default_shift(), self.night)
        top_up_roster(today=day(5))
        self.assertEqual(self.default_shift(), self.early)

    def test_the_top_up_applies_it_once(self):
        shift_request = self.permanent(requested_date=day(1))
        self.approve(shift_request)
        top_up_roster(today=day(1))
        EmployeeWorkInformation.objects.filter(employee_id=self.employee).update(
            shift_id=self.late
        )
        top_up_roster(today=day(2))
        self.assertEqual(self.default_shift(), self.late)
