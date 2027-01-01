"""Nothing before the day an employee joined is counted: not as absent, not as a working day, not in payroll."""

from datetime import date, time

from django.test import TestCase

from attendance.views.summary import _build_calendar_context, build_monthly_summary
from base.methods import get_working_days
from base.models import EmployeeShift, EmployeeShiftDay, EmployeeShiftSchedule
from base.tests.test_shift_resolver import WEEKDAYS
from employee.models import Employee
from horilla.testkit.factories import make_company, make_employee

FIRST, LAST = date(2026, 10, 5), date(2026, 10, 9)
JOINED = date(2026, 10, 7)


class JoiningDateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Joining Ltd")
        shift = EmployeeShift.objects.create(employee_shift="Weekdays")
        shift.company_id.add(company)
        for name in WEEKDAYS:
            EmployeeShiftSchedule.objects.create(
                shift_id=shift,
                day=EmployeeShiftDay.objects.get(day=name),
                start_time=time(8, 0),
                end_time=time(16, 0),
                minimum_working_hour="08:00",
            )
        cls.joiner = make_employee(
            company=company,
            email="joiner@summary.test",
            first_name="Joiner",
            shift=shift,
            date_joining=JOINED,
        )
        cls.veteran = make_employee(
            company=company,
            email="veteran@summary.test",
            first_name="Veteran",
            shift=shift,
            date_joining=date(2026, 1, 1),
        )

    def rows(self):
        rows, _header, _totals = build_monthly_summary(
            FIRST,
            LAST,
            Employee.objects.filter(pk__in=[self.joiner.pk, self.veteran.pk]),
        )
        return {row["employee"].pk: row for row in rows}

    def test_the_summary_counts_only_the_days_since_joining(self):
        rows = self.rows()
        self.assertEqual(rows[self.joiner.pk]["total_working"], 3)
        self.assertEqual(rows[self.joiner.pk]["absent"], 3)
        self.assertEqual(rows[self.veteran.pk]["total_working"], 5)
        self.assertEqual(rows[self.veteran.pk]["absent"], 5)

    def test_the_calendar_leaves_the_days_before_joining_out(self):
        context = _build_calendar_context(self.joiner, FIRST, LAST)
        cells = {
            c["date"]: c for m in context["months"] for w in m["weeks"] for c in w if c
        }
        self.assertEqual(cells[date(2026, 10, 6)]["status"], "out_of_range")
        self.assertNotEqual(cells[JOINED]["status"], "out_of_range")
        self.assertEqual(context["cal_summary"]["absent"], 3)

    def test_payroll_working_days_start_at_joining(self):
        found = get_working_days(FIRST, LAST, self.joiner)
        self.assertEqual(found["total_working_days"], 3)
        self.assertNotIn(
            date(2026, 10, 6), found["working_days_on"] + found["company_leave_dates"]
        )
        self.assertEqual(
            get_working_days(FIRST, LAST, self.veteran)["total_working_days"], 5
        )
