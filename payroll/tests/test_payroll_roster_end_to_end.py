"""
Payslips worked out from the roster, with attendance, leave and the summary unpatched.
"""

from datetime import date, timedelta

from django.test import TestCase

from attendance.methods.utils import get_employee_attendance_summary
from base.models import Roster
from base.tests.test_shift_resolver import WEEKDAYS, make_shift
from employee.models import Employee
from horilla.testkit.factories import (
    make_attendance,
    make_company,
    make_employee,
    make_leave_request,
    make_leave_type,
)
from payroll.methods.payroll_run import payroll_calculation
from payroll.models.models import Contract
from payroll.tests.factories_payroll import make_active_contract

START = date(2026, 10, 1)
END = date(2026, 10, 31)
WEEKDAY_COUNT = 22
WAGE = 31000.0


def days(start, end):
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def weekdays():
    return [day for day in days(START, END) if day.weekday() < 5]


class Fixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Payroll Roster Ltd")
        cls.shift = make_shift("Office", WEEKDAYS)
        cls.plain = cls.person(company, "plain")
        cls.day_off = cls.person(company, "dayoff")
        cls.saturday = cls.person(company, "saturday")
        cls.leave = cls.person(company, "leave")
        cls.off_day = date(2026, 10, 14)
        cls.extra_saturday = date(2026, 10, 10)
        Roster.objects.create(
            employee=cls.day_off,
            date=cls.off_day,
            is_off=True,
            is_published=True,
            source="manual",
        )
        Roster.objects.create(
            employee=cls.saturday,
            date=cls.extra_saturday,
            shift=cls.shift,
            is_published=True,
            source="manual",
        )
        unpaid = make_leave_type("Unpaid", total_days=30)
        unpaid.payment = "unpaid"
        unpaid.exclude_company_leave = "yes"
        unpaid.exclude_holiday = "yes"
        unpaid.save()
        make_leave_request(
            employee=cls.leave,
            leave_type=unpaid,
            start_date=date(2026, 10, 23),
            end_date=date(2026, 10, 26),
            requested_days=2,
        )
        leave_days = {date(2026, 10, 23), date(2026, 10, 26)}
        for person in (cls.plain, cls.day_off, cls.saturday, cls.leave):
            for day in weekdays():
                if person is cls.day_off and day == cls.off_day:
                    continue
                if person is cls.leave and day in leave_days:
                    continue
                make_attendance(employee=person, attendance_date=day)

    @classmethod
    def person(cls, company, name):
        employee = make_employee(
            company=company,
            email=f"{name}@payroll-roster.test",
            first_name=name.title(),
            shift=cls.shift,
        )
        Contract.objects.filter(employee_id=employee).delete()
        make_active_contract(employee, wage=WAGE)
        return employee

    def summary(self):
        return get_employee_attendance_summary(
            Employee.objects.filter(
                pk__in=[
                    self.plain.pk,
                    self.day_off.pk,
                    self.saturday.pk,
                    self.leave.pk,
                ]
            ),
            START,
            END,
        )

    def payslip(self, employee):
        return payroll_calculation(
            employee, START, END, month_summary=self.summary()[employee.pk]
        )


class SummaryRowTests(Fixture):
    def test_an_employee_with_no_roster_rows_works_the_weekdays(self):
        row = self.summary()[self.plain.pk]
        self.assertEqual(row["present"], WEEKDAY_COUNT)
        self.assertEqual(row["absent"], 0)
        self.assertEqual(row["week_off"], 31 - WEEKDAY_COUNT)

    def test_a_published_day_off_is_a_week_off_and_not_an_absence(self):
        row = self.summary()[self.day_off.pk]
        self.assertEqual(row["present"], WEEKDAY_COUNT - 1)
        self.assertEqual(row["absent"], 0)
        self.assertEqual(row["week_off"], 31 - WEEKDAY_COUNT + 1)

    def test_a_published_working_saturday_with_no_punch_is_absent(self):
        row = self.summary()[self.saturday.pk]
        self.assertEqual(row["present"], WEEKDAY_COUNT)
        self.assertEqual(row["absent"], 1)

    def test_unpaid_leave_over_a_weekend_counts_only_the_working_days(self):
        row = self.summary()[self.leave.pk]
        self.assertEqual(row["unpaid_leave"], 2)
        self.assertEqual(row["absent"], 0)


class PayslipTests(Fixture):
    def test_a_full_attender_is_paid_the_whole_wage(self):
        slip = self.payslip(self.plain)
        self.assertEqual(slip["unpaid_days"], 0)
        self.assertEqual(slip["paid_days"], 31)
        self.assertAlmostEqual(slip["basic_pay"], WAGE, places=2)

    def test_a_published_day_off_costs_nothing(self):
        slip = self.payslip(self.day_off)
        self.assertEqual(slip["unpaid_days"], 0)
        self.assertAlmostEqual(slip["basic_pay"], WAGE, places=2)

    def test_a_missed_published_working_saturday_costs_one_day(self):
        slip = self.payslip(self.saturday)
        self.assertEqual(slip["unpaid_days"], 1)
        self.assertLess(slip["basic_pay"], WAGE)
        self.assertGreater(slip["basic_pay"], WAGE * 29 / 31 - 1)

    def test_weekend_inside_unpaid_leave_is_not_deducted(self):
        slip = self.payslip(self.leave)
        self.assertEqual(slip["unpaid_days"], 2)

    def test_the_net_pay_follows_the_basic_pay(self):
        plain = self.payslip(self.plain)
        missed = self.payslip(self.saturday)
        self.assertGreater(plain["net_pay"], missed["net_pay"])

    def test_the_path_without_a_summary_agrees_on_leave_and_days_off(self):
        for employee in (self.plain, self.day_off, self.leave):
            with self.subTest(employee=employee.get_full_name()):
                with_summary = self.payslip(employee)
                without = payroll_calculation(employee, START, END)
                self.assertEqual(with_summary["unpaid_days"], without["unpaid_days"])
                self.assertAlmostEqual(
                    with_summary["basic_pay"], without["basic_pay"], places=2
                )
