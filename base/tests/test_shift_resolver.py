"""Tests for the roster resolver: precedence, defaults, holidays and the night-shift punch rule."""

from datetime import date, datetime, time

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from base.methods import resolve_days
from base.models import (
    CompanyLeaves,
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    Holidays,
    Roster,
)
from employee.models import Employee
from horilla.testkit import make_company, make_employee

MON = date(2026, 11, 2)
TUE = date(2026, 11, 3)
WED = date(2026, 11, 4)
SAT = date(2026, 11, 7)
SUN = date(2026, 11, 8)
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


def make_shift(name, days, start=time(9, 0), end=time(18, 0), minimum="08:00"):
    shift = EmployeeShift.objects.create(employee_shift=name)
    for day_name in days:
        day, _created = EmployeeShiftDay.objects.get_or_create(day=day_name)
        EmployeeShiftSchedule.objects.create(
            day=day,
            shift_id=shift,
            start_time=start,
            end_time=end,
            minimum_working_hour=minimum,
        )
    return shift


def make_row(employee, day, shift=None, source="manual", published=True, **extra):
    return Roster.objects.create(
        employee=employee,
        date=day,
        shift=shift,
        is_published=published,
        source=source,
        **extra,
    )


class ResolverFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Resolver Co")
        cls.day_shift = make_shift("Day", WEEKDAYS)
        cls.night_shift = make_shift(
            "Night", ("monday",), start=time(22, 0), end=time(6, 0), minimum="08:00"
        )
        cls.weekend_shift = make_shift(
            "Weekend", ("saturday",), time(10, 0), time(14, 0), "04:00"
        )
        cls.employee = make_employee(
            company=cls.company, email="res1@test.horilla", shift=cls.day_shift
        )
        cls.other = make_employee(
            company=cls.company, email="res2@test.horilla", shift=cls.day_shift
        )
        cls.unshifted = make_employee(company=cls.company, email="res3@test.horilla")

    def resolve(self, day, employee=None, **kwargs):
        employee = employee or self.employee
        return resolve_days([employee], day, day, **kwargs).day(employee, day)

    def make_saturday_off(self):
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="5")


class DefaultShiftTests(ResolverFixture):
    def test_scheduled_weekday_is_working_from_the_schedule(self):
        resolved = self.resolve(MON)
        self.assertEqual(resolved.kind, "working")
        self.assertEqual(resolved.source, "default")
        self.assertEqual(resolved.shift, self.day_shift)
        self.assertEqual((resolved.start, resolved.end), (time(9, 0), time(18, 0)))
        self.assertEqual(resolved.min_hours, "08:00")
        self.assertFalse(resolved.is_night)

    def test_weekday_without_a_schedule_is_a_week_off(self):
        resolved = self.resolve(SUN)
        self.assertEqual(resolved.kind, "week_off")
        self.assertEqual(resolved.source, "default")

    def test_employee_without_a_shift_is_working_with_no_times(self):
        resolved = self.resolve(SUN, self.unshifted)
        self.assertEqual(resolved.kind, "working")
        self.assertIsNone(resolved.shift)
        self.assertIsNone(resolved.start)
        self.assertEqual(resolved.min_hours, "00:00")


class HolidayAndCompanyLeaveTests(ResolverFixture):
    def test_company_leave_beats_the_default_shift(self):
        self.make_saturday_off()
        shift = make_shift("Sat", ("saturday",))
        employee = make_employee(
            company=self.company, email="sat@test.horilla", shift=shift
        )
        resolved = self.resolve(SAT, employee)
        self.assertEqual(resolved.kind, "company_leave")
        self.assertEqual(resolved.source, "company_leave")

    def test_global_holiday_beats_the_default_shift(self):
        Holidays.objects.create(name="Founders Day", start_date=MON, end_date=MON)
        resolved = self.resolve(MON)
        self.assertEqual(resolved.kind, "holiday")
        self.assertEqual(resolved.holiday_name, "Founders Day")

    def test_multi_day_holiday_covers_every_day(self):
        Holidays.objects.create(name="Break", start_date=MON, end_date=WED)
        roster = resolve_days([self.employee], MON, WED)
        self.assertEqual(
            roster.off_dates(self.employee, MON, WED),
            {MON: "holiday", TUE: "holiday", WED: "holiday"},
        )

    def test_specific_holiday_applies_only_to_listed_employees(self):
        holiday = Holidays.objects.create(
            name="Team Day", start_date=MON, end_date=MON, is_specific=True
        )
        holiday.employees.add(self.employee)
        self.assertEqual(self.resolve(MON, self.employee).kind, "holiday")
        self.assertEqual(self.resolve(MON, self.other).kind, "working")

    def test_recurring_holiday_matches_by_month_and_day_in_later_years(self):
        Holidays.objects.create(
            name="Christmas",
            start_date=date(2026, 12, 25),
            end_date=date(2026, 12, 25),
            recurring=True,
        )
        later = date(2027, 12, 25)
        resolved = self.resolve(later)
        self.assertEqual(resolved.kind, "holiday")
        self.assertEqual(resolved.holiday_name, "Christmas")
        self.assertNotEqual(self.resolve(date(2027, 12, 24)).kind, "holiday")


class RosterRowTests(ResolverFixture):
    def test_manual_row_replaces_the_default_shift(self):
        make_row(self.employee, MON, self.night_shift)
        resolved = self.resolve(MON)
        self.assertEqual(resolved.source, "manual")
        self.assertEqual(resolved.shift, self.night_shift)
        self.assertTrue(resolved.is_night)

    def test_manual_off_row_is_a_week_off(self):
        make_row(self.employee, MON, is_off=True)
        resolved = self.resolve(MON)
        self.assertEqual(resolved.kind, "week_off")
        self.assertEqual(resolved.source, "manual")

    def test_manual_row_beats_a_holiday_and_keeps_its_name(self):
        Holidays.objects.create(name="Founders Day", start_date=MON, end_date=MON)
        make_row(self.employee, MON, self.day_shift)
        resolved = self.resolve(MON)
        self.assertEqual(resolved.kind, "working")
        self.assertEqual(resolved.source, "manual")
        self.assertEqual(resolved.holiday_name, "Founders Day")

    def test_manual_row_beats_a_company_leave(self):
        self.make_saturday_off()
        make_row(self.employee, SAT, self.weekend_shift)
        resolved = self.resolve(SAT)
        self.assertEqual(resolved.kind, "working")
        self.assertEqual((resolved.start, resolved.end), (time(10, 0), time(14, 0)))
        self.assertEqual(resolved.min_hours, "04:00")

    def test_request_row_loses_to_a_holiday(self):
        Holidays.objects.create(name="Founders Day", start_date=MON, end_date=MON)
        make_row(self.employee, MON, self.night_shift, source="request")
        self.assertEqual(self.resolve(MON).kind, "holiday")

    def test_rotation_row_loses_to_a_company_leave(self):
        self.make_saturday_off()
        make_row(self.employee, SAT, self.weekend_shift, source="rotation")
        self.assertEqual(self.resolve(SAT).kind, "company_leave")

    def test_request_and_rotation_rows_beat_the_default_shift(self):
        make_row(self.employee, MON, self.night_shift, source="request")
        make_row(self.employee, TUE, self.night_shift, source="rotation")
        self.assertEqual(self.resolve(MON).source, "request")
        self.assertEqual(self.resolve(TUE).source, "rotation")

    def test_draft_rows_are_ignored_unless_asked_for(self):
        make_row(self.employee, MON, self.night_shift, published=False)
        self.assertEqual(self.resolve(MON).source, "default")
        self.assertEqual(self.resolve(MON, include_drafts=True).source, "manual")

    def test_row_without_a_shift_that_is_not_off_is_ignored(self):
        make_row(self.employee, MON)
        self.assertEqual(self.resolve(MON).source, "default")

    def test_custom_times_are_used_when_the_shift_has_no_schedule_that_day(self):
        make_row(
            self.employee,
            SUN,
            self.day_shift,
            start_time=time(20, 0),
            end_time=time(4, 0),
            minimum_working_hour="07:30",
        )
        resolved = self.resolve(SUN)
        self.assertEqual(resolved.kind, "working")
        self.assertEqual((resolved.start, resolved.end), (time(20, 0), time(4, 0)))
        self.assertEqual(resolved.min_hours, "07:30")
        self.assertTrue(resolved.is_night)


class RangeMethodTests(ResolverFixture):
    def test_off_dates_lists_each_kind(self):
        self.make_saturday_off()
        Holidays.objects.create(name="Founders Day", start_date=MON, end_date=MON)
        make_row(self.employee, TUE, is_off=True)
        roster = resolve_days([self.employee], MON, SUN)
        self.assertEqual(
            roster.off_dates(self.employee, MON, SUN),
            {
                MON: "holiday",
                TUE: "week_off",
                SAT: "company_leave",
                SUN: "week_off",
            },
        )

    def test_shift_days_only_changed_leaves_out_default_days(self):
        make_row(self.employee, MON, self.night_shift)
        roster = resolve_days([self.employee], MON, WED)
        self.assertEqual(
            set(roster.shift_days(self.employee, MON, WED)), {MON, TUE, WED}
        )
        self.assertEqual(
            set(roster.shift_days(self.employee, MON, WED, only_changed=True)), {MON}
        )

    def test_a_queryset_of_employees_is_accepted(self):
        queryset = Employee.objects.filter(pk__in=[self.employee.pk, self.other.pk])
        make_row(self.other, MON, is_off=True)
        roster = resolve_days(queryset, MON, MON)
        self.assertEqual(roster.day(self.employee, MON).kind, "working")
        self.assertEqual(roster.day(self.other, MON).kind, "week_off")

    def test_dates_and_employees_that_were_not_loaded_are_refused(self):
        roster = resolve_days([self.employee], MON, TUE)
        with self.assertRaises(ValueError):
            roster.day(self.employee, WED)
        with self.assertRaises(ValueError):
            roster.day(self.other, MON)

    def test_query_count_does_not_grow_with_employees_or_days(self):
        make_row(self.employee, MON, self.night_shift)
        make_row(self.other, TUE, is_off=True)
        Holidays.objects.create(name="Founders Day", start_date=WED, end_date=WED)

        def count(employees, start, end):
            with CaptureQueriesContext(connection) as queries:
                roster = resolve_days(employees, start, end)
                for employee in employees:
                    roster.days(employee, start, end)
            return len(queries)

        one_employee_one_day = count([self.employee], MON, MON)
        three_employees_a_month = count(
            [self.employee, self.other, self.unshifted], MON, date(2026, 11, 30)
        )
        self.assertEqual(one_employee_one_day, three_employees_a_month)

    def test_roster_classmethods_match_the_resolver(self):
        make_row(self.employee, MON, is_off=True)
        self.assertEqual(Roster.day_info(self.employee, MON).kind, "week_off")
        self.assertEqual(Roster.off_dates(self.employee, MON, TUE), {MON: "week_off"})
        self.assertEqual(set(Roster.shift_days(self.employee, MON, TUE)), {TUE})


class NightShiftPunchTests(ResolverFixture):
    def setUp(self):
        make_row(self.employee, MON, self.night_shift)
        make_row(self.employee, TUE, self.day_shift)

    def punch(self, moment, yesterday_open=False):
        return Roster.shift_day_for_punch(self.employee, moment, yesterday_open)

    def test_a_punch_after_noon_belongs_to_its_own_date(self):
        attendance_date, resolved = self.punch(datetime(2026, 11, 2, 22, 5))
        self.assertEqual(attendance_date, MON)
        self.assertEqual(resolved.shift, self.night_shift)

    def test_early_punch_before_the_night_shift_ends_belongs_to_yesterday(self):
        attendance_date, resolved = self.punch(datetime(2026, 11, 3, 1, 0))
        self.assertEqual(attendance_date, MON)
        self.assertEqual(resolved.shift, self.night_shift)

    def test_overrunning_punch_belongs_to_yesterday_while_it_is_still_open(self):
        attendance_date, _resolved = self.punch(
            datetime(2026, 11, 3, 6, 40), yesterday_open=True
        )
        self.assertEqual(attendance_date, MON)

    def test_punch_after_the_end_with_yesterday_closed_belongs_to_today(self):
        attendance_date, resolved = self.punch(datetime(2026, 11, 3, 9, 0))
        self.assertEqual(attendance_date, TUE)
        self.assertEqual(resolved.shift, self.day_shift)

    def test_early_punch_after_a_day_shift_belongs_to_today(self):
        attendance_date, _resolved = self.punch(datetime(2026, 11, 4, 1, 0))
        self.assertEqual(attendance_date, WED)

    def test_early_punch_after_a_day_off_belongs_to_today(self):
        Roster.objects.filter(employee=self.employee, date=MON).update(
            shift=None, is_off=True
        )
        attendance_date, _resolved = self.punch(datetime(2026, 11, 3, 1, 0))
        self.assertEqual(attendance_date, TUE)
