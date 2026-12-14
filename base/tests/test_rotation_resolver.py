"""A rotation resolved from its rule: precedence, week-offs, equivalence with off_sets."""

from datetime import date, time, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from base.methods import resolve_days
from base.models import CompanyLeaves, Holidays, RotatingShift, RotatingShiftAssign
from base.tests.test_shift_resolver import WEEKDAYS, make_row, make_shift
from horilla.testkit import make_company, make_employee

MON = date(2026, 11, 2)
TUE = date(2026, 11, 3)
SAT = date(2026, 11, 7)
SUN = date(2026, 11, 8)


class RotationFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = company = make_company("Rotation Co")
        cls.morning = make_shift("Morning", WEEKDAYS, time(6, 0), time(14, 0))
        cls.night = make_shift("Night", WEEKDAYS, time(22, 0), time(6, 0))
        cls.default = make_shift("General", WEEKDAYS, time(9, 0), time(18, 0))
        cls.rotation = RotatingShift.objects.create(
            name="Morning/Night", shift1=cls.morning, shift2=cls.night
        )
        cls.employee = make_employee(
            company=company, email="rot1@test.horilla", shift=cls.default
        )
        cls.other = make_employee(
            company=company, email="rot2@test.horilla", shift=cls.default
        )

    def assign(self, employee=None, **extra):
        values = {
            "employee_id": employee or self.employee,
            "rotating_shift_id": self.rotation,
            "start_date": MON,
            "valid_from": MON,
            "next_change_date": MON,
            "based_on": "after",
            "rotate_after_day": 7,
            "from_start": True,
        }
        values.update(extra)
        return RotatingShiftAssign.objects.create(**values)

    def day(self, day, employee=None):
        return resolve_days([employee or self.employee], day, day).day(
            employee or self.employee, day
        )


class PrecedenceTests(RotationFixture):
    def test_the_rotation_beats_the_default_shift(self):
        self.assign()
        found = self.day(MON)
        self.assertEqual((found.source, found.shift), ("rotation", self.morning))
        self.assertEqual((found.start, found.end), (time(6, 0), time(14, 0)))

    def test_the_next_block_is_the_other_shift(self):
        self.assign()
        self.assertEqual(self.day(MON + timedelta(days=7)).shift, self.night)

    def test_a_night_rotation_day_is_marked_as_night(self):
        self.assign(start_position=1)
        self.assertTrue(self.day(MON).is_night)

    def test_a_manual_row_beats_the_rotation(self):
        self.assign()
        make_row(self.employee, TUE, None, is_off=True)
        self.assertEqual(
            (self.day(TUE).source, self.day(TUE).kind), ("manual", "week_off")
        )

    def test_an_approved_request_row_beats_the_rotation(self):
        self.assign()
        make_row(self.employee, TUE, self.night, source="request")
        found = self.day(TUE)
        self.assertEqual((found.source, found.shift), ("request", self.night))

    def test_a_holiday_beats_the_rotation(self):
        self.assign()
        Holidays.objects.create(name="Founders Day", start_date=TUE, end_date=TUE)
        self.assertEqual(self.day(TUE).kind, "holiday")

    def test_a_company_leave_beats_the_rotation(self):
        self.assign()
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="1")
        self.assertEqual(self.day(TUE).kind, "company_leave")

    def test_a_rotation_with_its_own_rest_days_ignores_the_company_weekly_off(self):
        self.assign()
        RotatingShift.objects.filter(pk=self.rotation.pk).update(
            rule={"weekoff": "work_rest", "work_days": 6, "rest_days": 1}
        )
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="1")
        found = self.day(TUE)
        self.assertEqual((found.kind, found.source), ("working", "rotation"))

    def test_the_company_mode_keeps_the_company_weekly_off(self):
        self.assign()
        RotatingShift.objects.filter(pk=self.rotation.pk).update(
            rule={"weekoff": "company"}
        )
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="1")
        self.assertEqual(self.day(TUE).kind, "company_leave")

    def test_a_holiday_still_beats_a_rotation_with_its_own_rest_days(self):
        self.assign()
        RotatingShift.objects.filter(pk=self.rotation.pk).update(
            rule={"weekoff": "none"}
        )
        Holidays.objects.create(name="Founders Day", start_date=TUE, end_date=TUE)
        self.assertEqual(self.day(TUE).kind, "holiday")

    def test_a_manual_row_beats_a_holiday_and_the_rotation(self):
        self.assign()
        Holidays.objects.create(name="Founders Day", start_date=TUE, end_date=TUE)
        make_row(self.employee, TUE, self.night)
        self.assertEqual(self.day(TUE).source, "manual")

    def test_a_draft_row_is_ignored(self):
        self.assign()
        make_row(self.employee, TUE, self.night, published=False)
        self.assertEqual(self.day(TUE).source, "rotation")

    def test_clearing_the_manual_row_returns_the_day_to_the_rotation(self):
        self.assign()
        row = make_row(self.employee, TUE, None, is_off=True)
        row.delete()
        self.assertEqual(self.day(TUE).source, "rotation")

    def test_the_rotation_is_per_person(self):
        self.assign()
        self.assertEqual(self.day(MON, self.other).source, "default")

    def test_the_latest_rotation_takes_over_where_two_overlap(self):
        self.assign(valid_to=TUE)
        later = self.assign(
            employee=self.employee,
            start_date=TUE + timedelta(days=1),
            valid_from=TUE + timedelta(days=1),
            start_position=1,
            is_active=False,
        )
        RotatingShiftAssign.objects.filter(pk=later.pk).update(
            valid_to=MON + timedelta(days=30)
        )
        self.assertEqual(self.day(TUE).shift, self.morning)
        self.assertEqual(self.day(TUE + timedelta(days=1)).shift, self.night)


class WeekOffTests(RotationFixture):
    def test_a_weekday_rotation_does_not_work_weekends(self):
        self.assign()
        self.assertEqual(
            (self.day(SAT).kind, self.day(SAT).source), ("week_off", "rotation")
        )
        self.assertEqual(self.day(SUN).kind, "week_off")
        self.assertEqual(self.day(MON).kind, "working")

    def test_the_rule_can_work_a_weekend_the_shift_does_not_schedule(self):
        RotatingShift.objects.filter(pk=self.rotation.pk).update(
            rule={"weekoff": "fixed", "weekoff_days": [2]}
        )
        self.assign()
        found = self.day(SAT)
        self.assertEqual((found.kind, found.shift), ("working", self.morning))
        self.assertEqual((found.start, found.end), (time(6, 0), time(14, 0)))
        self.assertEqual(self.day(MON + timedelta(days=2)).kind, "week_off")

    def test_a_week_off_is_listed_with_the_other_off_days(self):
        self.assign()
        resolved = resolve_days([self.employee], MON, MON + timedelta(days=6))
        off = resolved.off_dates(self.employee, MON, MON + timedelta(days=6))
        self.assertEqual(off, {SAT: "week_off", SUN: "week_off"})


class OffSetsTests(RotationFixture):
    def derived(self, resolved, employee, start, end):
        holidays, week_offs = set(), set()
        for found in resolved.days(employee, start, end):
            if found.kind == "holiday":
                holidays.add(found.day)
            elif found.kind in ("week_off", "company_leave"):
                week_offs.add(found.day)
        return holidays, week_offs

    def test_off_sets_agree_with_resolving_every_day(self):
        self.assign()
        RotatingShift.objects.filter(pk=self.rotation.pk).update(
            rule={"weekoff": "work_rest", "work_days": 5, "rest_days": 2}
        )
        Holidays.objects.create(
            name="Founders Day",
            start_date=MON + timedelta(days=3),
            end_date=MON + timedelta(days=3),
        )
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="2")
        make_row(self.employee, MON + timedelta(days=4), None, is_off=True)
        make_row(self.employee, MON + timedelta(days=5), self.night, source="request")
        make_row(
            self.employee, MON + timedelta(days=6), None, is_off=True, source="request"
        )
        end = MON + timedelta(days=60)
        resolved = resolve_days([self.employee, self.other], MON, end)
        for employee in (self.employee, self.other):
            self.assertEqual(
                resolved.off_sets(employee), self.derived(resolved, employee, MON, end)
            )


class QueryTests(RotationFixture):
    def count(self, employees):
        with CaptureQueriesContext(connection) as queries:
            resolved = resolve_days(employees, MON, MON + timedelta(days=30))
            for employee in employees:
                resolved.days(employee, MON, MON + timedelta(days=30))
        return len(queries)

    def test_query_count_does_not_grow_with_rotating_employees(self):
        self.assign()
        one = self.count([self.employee])
        extra = [
            make_employee(
                company=self.company,
                email=f"more{index}@test.horilla",
                shift=self.default,
            )
            for index in range(4)
        ]
        for employee in extra:
            self.assign(employee=employee)
        self.assertEqual(self.count([self.employee] + extra), one)
