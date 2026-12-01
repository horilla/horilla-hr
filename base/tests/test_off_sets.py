"""off_sets must give the same dates as resolving every day."""

import random
from datetime import date, timedelta

from base.methods import resolve_days
from base.models import CompanyLeaves, Holidays, Roster
from base.tests.test_shift_resolver import (
    MON,
    SAT,
    TUE,
    WED,
    ResolverFixture,
    make_row,
    make_shift,
)
from horilla.testkit import make_employee


def per_day_sets(resolved, employee, start, end):
    days = resolved.days(employee, start, end)
    return (
        {d.day for d in days if d.kind == "holiday"},
        {d.day for d in days if d.kind in ("week_off", "company_leave")},
    )


class OffSetsTests(ResolverFixture):
    def check(self, employees, start, end, include_drafts=False):
        resolved = resolve_days(employees, start, end, include_drafts)
        for employee in employees:
            self.assertEqual(
                resolved.off_sets(employee),
                per_day_sets(resolved, employee, start, end),
                employee.email,
            )

    def test_default_days_only(self):
        self.check([self.employee, self.unshifted], MON, MON + timedelta(days=13))

    def test_company_leave_and_holidays(self):
        self.make_saturday_off()
        Holidays.objects.create(name="Global", start_date=TUE, end_date=WED)
        specific = Holidays.objects.create(
            name="Mine", start_date=MON, end_date=MON, is_specific=True
        )
        specific.employees.add(self.employee)
        Holidays.objects.create(
            name="Yearly",
            start_date=date(2025, 11, 10),
            end_date=date(2025, 11, 10),
            recurring=True,
        )
        self.check(
            [self.employee, self.other, self.unshifted], MON, MON + timedelta(days=13)
        )

    def test_manual_working_row_takes_a_holiday_out(self):
        Holidays.objects.create(name="Global", start_date=TUE, end_date=TUE)
        make_row(self.employee, TUE, self.day_shift)
        holidays, week_offs = resolve_days([self.employee], MON, WED).off_sets(
            self.employee
        )
        self.assertNotIn(TUE, holidays)
        self.assertNotIn(TUE, week_offs)

    def test_manual_off_row_on_a_holiday_is_a_week_off(self):
        Holidays.objects.create(name="Global", start_date=TUE, end_date=TUE)
        make_row(self.employee, TUE, is_off=True)
        holidays, week_offs = resolve_days([self.employee], MON, WED).off_sets(
            self.employee
        )
        self.assertNotIn(TUE, holidays)
        self.assertIn(TUE, week_offs)

    def test_working_row_on_a_default_off_day_is_working(self):
        make_row(self.employee, SAT, self.weekend_shift)
        _holidays, week_offs = resolve_days([self.employee], MON, SAT).off_sets(
            self.employee
        )
        self.assertNotIn(SAT, week_offs)

    def test_request_row_loses_to_company_leave(self):
        self.make_saturday_off()
        make_row(self.employee, SAT, self.weekend_shift, source="request")
        _holidays, week_offs = resolve_days([self.employee], MON, SAT).off_sets(
            self.employee
        )
        self.assertIn(SAT, week_offs)

    def test_default_shift_with_no_schedule_is_a_week_off(self):
        _holidays, week_offs = resolve_days(
            [self.employee], MON, MON + timedelta(days=6)
        ).off_sets(self.employee)
        self.assertEqual(week_offs, {SAT, SAT + timedelta(days=1)})

    def test_employee_not_loaded_raises(self):
        with self.assertRaises(ValueError):
            resolve_days([self.employee], MON, MON).off_sets(self.other)

    def test_random_rosters_agree_with_per_day_resolution(self):
        rng = random.Random(7)
        start = MON
        end = MON + timedelta(days=20)
        span = [start + timedelta(days=i) for i in range(21)]
        shifts = [self.day_shift, self.night_shift, self.weekend_shift, None]
        employees = [
            make_employee(
                company=self.company,
                email=f"rand{i}@test.horilla",
                shift=shifts[i % len(shifts)],
            )
            for i in range(8)
        ]
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="6")
        Holidays.objects.create(name="G1", start_date=span[3], end_date=span[4])
        Holidays.objects.create(
            name="Yearly",
            start_date=span[9].replace(year=2024),
            end_date=span[9].replace(year=2024),
            recurring=True,
        )
        specific = Holidays.objects.create(
            name="Some", start_date=span[6], end_date=span[7], is_specific=True
        )
        specific.employees.add(*employees[::2])
        for employee in employees:
            for day in span:
                if rng.random() < 0.45:
                    kind = rng.choice(["work", "off", "empty"])
                    make_row(
                        employee,
                        day,
                        shift=rng.choice(shifts[:3]) if kind == "work" else None,
                        source=rng.choice(["manual", "request", "rotation"]),
                        published=rng.random() < 0.8,
                        is_off=kind == "off",
                    )
        self.assertTrue(Roster.objects.exists())
        self.check(employees, start, end)
        self.check(employees, start, end, include_drafts=True)
