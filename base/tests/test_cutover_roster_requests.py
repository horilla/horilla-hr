"""The one-time hand-over of running shift requests from the old jobs to roster rows."""

from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from base.models import EmployeeShift, Roster, ShiftRequest
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_company, make_employee

TODAY = date.today()


def day(offset):
    return TODAY + timedelta(days=offset)


def rows(employee):
    return {row.date: row for row in Roster.objects.entire().filter(employee=employee)}


def default_shift(employee):
    return EmployeeWorkInformation.objects.get(employee_id=employee).shift_id


def run(*args):
    out = StringIO()
    call_command("cutover_roster_requests", *args, stdout=out)
    return out.getvalue()


class Fixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Cutover Ltd")
        cls.early = EmployeeShift.objects.create(employee_shift="Early")
        cls.late = EmployeeShift.objects.create(employee_shift="Late")
        cls.night = EmployeeShift.objects.create(employee_shift="Night")
        cls.employee = make_employee(
            company=company, email="worker@cutover.test", shift=cls.night
        )
        cls.partner = make_employee(
            company=company, email="partner@cutover.test", shift=cls.late
        )

    def old_state(self, started=True, **extra):
        values = {
            "employee_id": self.employee,
            "shift_id": self.early,
            "previous_shift_id": self.night,
            "requested_date": day(-1) if started else day(2),
            "requested_till": day(3),
            "description": "x",
        }
        values.update(extra)
        shift_request = ShiftRequest.objects.create(**values)
        ShiftRequest.objects.filter(pk=shift_request.pk).update(
            approved=True, shift_changed=started
        )
        if started:
            self.set_default(self.employee, self.early)
        if shift_request.reallocate_to_id:
            self.set_default(self.partner, self.night)
        shift_request.refresh_from_db()
        return shift_request

    def set_default(self, employee, shift):
        EmployeeWorkInformation.objects.filter(employee_id=employee).update(
            shift_id=shift
        )


class DryRunTests(Fixture):
    def test_nothing_changes_without_apply(self):
        self.old_state()
        output = run()
        self.assertEqual(default_shift(self.employee), self.early)
        self.assertEqual(rows(self.employee), {})
        self.assertIn("Dry run", output)
        self.assertIn("1 default shift(s) to restore", output)


class ApplyTests(Fixture):
    def test_a_running_request_gets_its_rows_and_the_default_back(self):
        self.old_state()
        run("--apply")
        self.assertEqual(default_shift(self.employee), self.night)
        found = rows(self.employee)
        self.assertEqual(sorted(found), [day(0), day(1), day(2), day(3)])
        self.assertEqual({row.shift for row in found.values()}, {self.early})
        self.assertEqual({row.source for row in found.values()}, {"request"})

    def test_an_upcoming_request_gets_its_rows(self):
        self.old_state(started=False)
        run("--apply")
        self.assertEqual(default_shift(self.employee), self.night)
        self.assertEqual(sorted(rows(self.employee)), [day(2), day(3)])

    def test_a_default_changed_since_is_left_alone(self):
        self.old_state()
        self.set_default(self.employee, self.late)
        run("--apply")
        self.assertEqual(default_shift(self.employee), self.late)
        self.assertEqual(len(rows(self.employee)), 4)

    def test_the_swapped_partner_gets_the_original_shift_back(self):
        self.old_state(reallocate_to=self.partner)
        run("--apply")
        self.assertEqual(default_shift(self.partner), self.early)
        found = rows(self.partner)
        self.assertEqual(sorted(found), [day(0), day(1), day(2), day(3)])
        self.assertEqual({row.shift for row in found.values()}, {self.night})

    def test_running_it_twice_changes_nothing_more(self):
        self.old_state(reallocate_to=self.partner)
        run("--apply")
        before = {
            employee: rows(employee) for employee in (self.employee, self.partner)
        }
        run("--apply")
        for employee in (self.employee, self.partner):
            self.assertEqual(
                {d: r.pk for d, r in before[employee].items()},
                {d: r.pk for d, r in rows(employee).items()},
            )
        self.assertEqual(default_shift(self.employee), self.night)
        self.assertEqual(default_shift(self.partner), self.early)

    def test_an_ended_request_is_ignored(self):
        self.old_state(requested_date=day(-5), requested_till=day(-2))
        output = run("--apply")
        self.assertIn("0 request(s)", output)
        self.assertEqual(rows(self.employee), {})

    def test_a_pending_request_is_ignored(self):
        shift_request = self.old_state(started=False)
        ShiftRequest.objects.filter(pk=shift_request.pk).update(approved=False)
        run("--apply")
        self.assertEqual(rows(self.employee), {})

    def test_a_permanent_request_is_ignored(self):
        self.old_state(
            started=False,
            is_permanent_shift=True,
            requested_date=TODAY,
            requested_till=None,
        )
        output = run("--apply")
        self.assertIn("0 request(s)", output)
