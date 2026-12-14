"""
A roster Day Off through to a payslip, and a roster with a rotation on the same person.

Everything is unpatched: roster rows, rotations resolved from their rule,
attendance, the monthly summary and the payslip run.
"""

import unittest
from datetime import date, timedelta

from django.test import TestCase

from attendance.methods.utils import get_employee_attendance_summary
from base.models import Holidays, Roster, RotatingShift, RotatingShiftAssign
from base.roster_writers import top_up_roster
from base.tests.test_shift_resolver import WEEKDAYS, make_shift
from employee.models import Employee
from horilla.testkit.factories import make_attendance, make_company, make_employee
from payroll.methods.payroll_run import payroll_calculation
from payroll.models.models import Contract
from payroll.tests.factories_payroll import make_active_contract

START = date(2026, 10, 1)
END = date(2026, 10, 31)
OFF_DAY = date(2026, 10, 14)  # a Wednesday
HOLIDAY = date(2026, 10, 21)  # a Wednesday
SATURDAY = date(2026, 10, 10)
ROTATION_STARTS = date(2026, 9, 28)
WAGE = 31000.0


def days(start, end):
    return [start + timedelta(days=n) for n in range((end - start).days + 1)]


def employee_on(company, name, shift, wage_type="monthly", wage=WAGE):
    employee = make_employee(
        company=company, email=f"{name}@verify.test", first_name=name, shift=shift
    )
    Contract.objects.filter(employee_id=employee).delete()
    make_active_contract(employee, wage=wage, wage_type=wage_type)
    return employee


def punch_weekdays(employee, skip=()):
    for day in days(START, END):
        if day.weekday() < 5 and day not in skip:
            make_attendance(employee=employee, attendance_date=day)


def day_off(employee, day, published=True):
    return Roster.objects.create(
        employee=employee,
        date=day,
        is_off=True,
        is_published=published,
        source="manual",
    )


def payslip(employee):
    summary = get_employee_attendance_summary(
        Employee.objects.filter(pk=employee.pk), START, END
    )[employee.pk]
    return summary, payroll_calculation(employee, START, END, month_summary=summary)


class DayOffPayslipTests(TestCase):
    """The 21 Oct holiday is only for the two people on it, so the rest are absent that day."""

    @classmethod
    def setUpTestData(cls):
        company = make_company("Verify Day Off Ltd")
        shift = make_shift("Office", WEEKDAYS)
        cls.p = {}
        holiday_people = []

        def person(
            name,
            wage_type="monthly",
            wage=WAGE,
            off=False,
            published=True,
            punch_off_day=False,
            punch_holiday=False,
            on_holiday=False,
            off_on_holiday=False,
        ):
            employee = employee_on(company, name, shift, wage_type, wage)
            skip = set()
            if not punch_off_day:
                skip.add(OFF_DAY)
            if not punch_holiday:
                skip.add(HOLIDAY)
            punch_weekdays(employee, skip)
            if off:
                day_off(employee, OFF_DAY, published)
            if off_on_holiday:
                day_off(employee, HOLIDAY)
            if on_holiday:
                holiday_people.append(employee)
            cls.p[name] = employee

        person("m_control")
        person("m_dayoff", off=True)
        person("m_draft", off=True, published=False)
        person("m_worked", off=True, punch_off_day=True)
        person("d_control", "daily", 1000.0)
        person("d_dayoff", "daily", 1000.0, off=True)
        person("h_control", "hourly", 100.0)
        person("h_dayoff", "hourly", 100.0, off=True)
        person("h_worked", "hourly", 100.0, off=True, punch_off_day=True)
        person("h_holiday", "hourly", 100.0, on_holiday=True, punch_holiday=True)
        person(
            "h_holiday_and_off",
            "hourly",
            100.0,
            on_holiday=True,
            off_on_holiday=True,
            punch_holiday=True,
        )
        fest = Holidays.objects.create(
            name="Local Fest", start_date=HOLIDAY, end_date=HOLIDAY, is_specific=True
        )
        fest.employees.add(*holiday_people)

    def run_for(self, name):
        return payslip(self.p[name])

    def test_a_published_day_off_removes_one_absence_and_gives_the_day_back(self):
        control_row, control = self.run_for("m_control")
        row, slip = self.run_for("m_dayoff")
        self.assertEqual((control_row["absent"], row["absent"]), (2, 1))
        self.assertEqual(row["week_off"], control_row["week_off"] + 1)
        self.assertEqual(slip["basic_pay"] - control["basic_pay"], WAGE / 31)

    def test_a_draft_day_off_changes_nothing(self):
        control_row, control = self.run_for("m_control")
        row, slip = self.run_for("m_draft")
        self.assertEqual(row["absent"], control_row["absent"])
        self.assertEqual(slip["basic_pay"], control["basic_pay"])

    def test_a_day_off_that_was_worked_is_not_another_present_day(self):
        row, slip = self.run_for("m_worked")
        dayoff_row, dayoff = self.run_for("m_dayoff")
        self.assertEqual((row["present"], row["absent"]), (dayoff_row["present"], 1))
        self.assertEqual(slip["basic_pay"], dayoff["basic_pay"])

    def test_a_daily_wage_counts_the_day_off_as_a_paid_day(self):
        control_row, _control = self.run_for("d_control")
        row, slip = self.run_for("d_dayoff")
        self.assertEqual((control_row["absent"], row["absent"]), (2, 1))
        self.assertEqual(slip["paid_days"], 30)

    def test_an_hourly_wage_is_paid_for_hours_not_for_the_day_off(self):
        _row, control = self.run_for("h_control")
        _row, slip = self.run_for("h_dayoff")
        self.assertEqual(slip["basic_pay"], control["basic_pay"])

    def test_hours_worked_on_a_day_off_are_week_off_overtime(self):
        _row, slip = self.run_for("h_worked")
        self.assertEqual(slip["ot_week_off_hours_label"], "8h 00m")
        self.assertIsNone(slip.get("ot_holiday_hours_label"))

    def test_a_day_off_outranks_a_holiday_on_the_attendance_summary(self):
        row, _slip = self.run_for("h_holiday_and_off")
        self.assertEqual(row["holiday"], 0)
        self.assertEqual(row["week_off"], 10)

    @unittest.expectedFailure
    def test_hours_worked_on_a_day_off_that_is_also_a_holiday_are_week_off_overtime(
        self,
    ):
        """
        Known gap: the summary reads this date as the Day Off, the overtime split reads it as the holiday.
        """
        _row, slip = self.run_for("h_holiday_and_off")
        self.assertEqual(slip["ot_week_off_hours_label"], "8h 00m")
        self.assertIsNone(slip.get("ot_holiday_hours_label"))


class RosterWithRotationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Verify Rotation Ltd")
        cls.early = make_shift("Early", WEEKDAYS)
        cls.late = make_shift("Late", WEEKDAYS)
        rotation = RotatingShift.objects.create(
            name="Early/Late", shift1=cls.early, shift2=cls.late
        )
        cls.p = {}
        for name in ("plain", "rotating", "both"):
            employee = employee_on(company, name, cls.early)
            punch_weekdays(employee, skip={OFF_DAY} if name == "both" else ())
            cls.p[name] = employee
        for name in ("rotating", "both"):
            RotatingShiftAssign.objects.create(
                employee_id=cls.p[name],
                rotating_shift_id=rotation,
                start_date=ROTATION_STARTS,
                valid_from=ROTATION_STARTS,
                next_change_date=ROTATION_STARTS,
                based_on="after",
                rotate_after_day=7,
            )
        # The planner saves the Day Off as a manual row for that date.
        day_off(cls.p["both"], OFF_DAY)

    def row(self, name, day=OFF_DAY):
        return Roster.objects.entire().filter(employee=self.p[name], date=day).first()

    def test_a_rotation_writes_no_roster_rows(self):
        self.assertIsNone(self.row("rotating"))

    def test_the_day_off_wins_over_the_rotation_for_that_date(self):
        row = self.row("both")
        self.assertEqual(
            (row.source, row.is_off, row.is_published), ("manual", True, True)
        )
        info = Roster.day_info(self.p["both"], OFF_DAY)
        self.assertEqual((info.kind, info.source), ("week_off", "manual"))

    def test_the_rotation_still_decides_the_other_weekdays(self):
        info = Roster.day_info(self.p["both"], date(2026, 10, 15))
        self.assertEqual(
            (info.kind, info.source, info.shift), ("working", "rotation", self.late)
        )

    def test_the_daily_job_leaves_the_day_off_alone(self):
        top_up_roster(today=ROTATION_STARTS)
        row = self.row("both")
        self.assertEqual((row.source, row.is_off), ("manual", True))

    def test_clearing_the_day_off_gives_the_date_back_to_the_rotation_at_once(self):
        Roster.objects.entire().filter(employee=self.p["both"], date=OFF_DAY).delete()
        info = Roster.day_info(self.p["both"], OFF_DAY)
        self.assertEqual((info.kind, info.source), ("working", "rotation"))

    def test_the_day_off_is_not_an_absence_on_a_rotating_person(self):
        """'both' has no punch on the Day Off and 'rotating' has one: neither is absent that day."""
        row, _slip = payslip(self.p["both"])
        rotating_row, _slip = payslip(self.p["rotating"])
        self.assertEqual(row["absent"], rotating_row["absent"])
        self.assertEqual(row["present"], rotating_row["present"] - 1)

    def test_a_rotation_does_not_turn_the_weekend_into_working_days(self):
        """Both shifts here work Monday to Friday only, so the weekend stays a week-off."""
        plain_row, _plain = payslip(self.p["plain"])
        row, slip = payslip(self.p["rotating"])
        self.assertEqual(plain_row["absent"], 0)
        self.assertEqual(row["absent"], 0)
        self.assertEqual(slip["loss_of_pay"], 0)
        self.assertEqual(Roster.day_info(self.p["rotating"], SATURDAY).kind, "week_off")
