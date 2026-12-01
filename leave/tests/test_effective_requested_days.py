"""Tests for effective_requested_days: what a leave takes from the balance once the roster is applied."""

from datetime import date, time
from unittest.mock import patch

from django.test import TestCase

from attendance.methods.utils import monthly_leave_days
from base.methods import get_company_leave_dates
from base.models import CompanyLeaves, Holidays, Roster
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee
from leave.methods import effective_requested_days
from leave.models import LeaveType, cal_effective_requested_days

FRI, SAT, SUN, MON, TUE = (date(2026, 9, d) for d in (4, 5, 6, 7, 8))
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
WEEKEND = [SAT, SUN]


def company_weekend():
    return patch("base.methods.get_company_leave_dates", return_value=WEEKEND)


class EffectiveRequestedDaysTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Effective Days Co")
        cls.shift = make_shift("Weekdays", WEEKDAYS)
        cls.employee = make_employee(
            company=cls.company, email="eff1@test.horilla", shift=cls.shift
        )
        cls.unshifted = make_employee(company=cls.company, email="eff2@test.horilla")

    def leave_type(self, company="no", holiday="no"):
        return LeaveType.objects.create(
            name=f"Type {company}/{holiday}",
            payment="paid",
            exclude_company_leave=company,
            exclude_holiday=holiday,
        )

    def days(
        self,
        leave_type,
        employee=None,
        start=FRI,
        end=TUE,
        start_bd="full_day",
        end_bd="full_day",
    ):
        with company_weekend():
            return effective_requested_days(
                employee or self.unshifted, start, end, leave_type, start_bd, end_bd
            )

    def make_holiday(self, day=MON, **extra):
        return Holidays.objects.create(
            name="Eff Holiday", start_date=day, end_date=day, **extra
        )

    def test_a_type_that_excludes_nothing_takes_every_day(self):
        self.make_holiday()
        self.assertEqual(self.days(self.leave_type()), 5)

    def test_company_week_offs_are_excluded(self):
        self.assertEqual(self.days(self.leave_type(company="yes")), 3)

    def test_holidays_are_excluded(self):
        self.make_holiday()
        self.assertEqual(self.days(self.leave_type(holiday="yes")), 4)

    def test_both_flags_take_only_the_working_days(self):
        self.make_holiday()
        self.assertEqual(self.days(self.leave_type("yes", "yes")), 2)

    def test_a_published_roster_off_day_is_excluded(self):
        Roster.objects.create(
            employee=self.unshifted, date=TUE, is_off=True, is_published=True
        )
        self.assertEqual(self.days(self.leave_type(company="yes")), 2)

    def test_a_draft_roster_off_day_is_not(self):
        Roster.objects.create(
            employee=self.unshifted, date=TUE, is_off=True, is_published=False
        )
        self.assertEqual(self.days(self.leave_type(company="yes")), 3)

    def test_a_working_row_on_a_company_saturday_is_leave(self):
        Roster.objects.create(
            employee=self.unshifted, date=SAT, shift=self.shift, is_published=True
        )
        self.assertEqual(self.days(self.leave_type(company="yes")), 4)

    def test_a_working_row_on_a_holiday_is_leave(self):
        self.make_holiday()
        Roster.objects.create(
            employee=self.unshifted, date=MON, shift=self.shift, is_published=True
        )
        self.assertEqual(self.days(self.leave_type(holiday="yes")), 5)

    def test_a_day_the_default_shift_has_no_schedule_is_a_week_off(self):
        leave = self.leave_type(company="yes")
        with patch("base.methods.get_company_leave_dates", return_value=[]):
            days = effective_requested_days(self.employee, FRI, TUE, leave)
        self.assertEqual(days, 3)

    def test_a_holiday_for_someone_else_is_not_excluded(self):
        other = make_employee(company=self.company, email="eff3@test.horilla")
        holiday = self.make_holiday(is_specific=True)
        holiday.employees.add(other)
        self.assertEqual(self.days(self.leave_type(holiday="yes")), 5)
        self.assertEqual(self.days(self.leave_type(holiday="yes"), employee=other), 4)

    def test_an_excluded_half_day_takes_off_half_a_day(self):
        self.make_holiday(MON)
        leave = self.leave_type("yes", "yes")
        # Mon (half) to Tue (full): 0.5 + 1, the holiday takes off its half.
        self.assertEqual(self.days(leave, start=MON, end=TUE, start_bd="first_half"), 1)

    def test_an_excluded_half_day_on_a_single_flag_takes_off_half_a_day(self):
        self.make_holiday(MON)
        leave = self.leave_type(holiday="yes")
        self.assertEqual(self.days(leave, start=MON, end=TUE, start_bd="first_half"), 1)

    def test_a_single_excluded_half_day_is_nothing(self):
        leave = self.leave_type(company="yes")
        self.assertEqual(
            self.days(
                leave, start=SAT, end=SAT, start_bd="first_half", end_bd="first_half"
            ),
            0,
        )

    def test_without_an_employee_every_holiday_and_company_leave_applies(self):
        self.make_holiday(MON, is_specific=True)
        leave = self.leave_type("yes", "yes")
        with company_weekend():
            days = effective_requested_days(None, FRI, TUE, leave)
        self.assertEqual(days, 2)

    def test_an_employee_id_given_as_text_works(self):
        Roster.objects.create(
            employee=self.unshifted, date=TUE, is_off=True, is_published=True
        )
        with company_weekend():
            days = effective_requested_days(
                str(self.unshifted.pk), FRI, TUE, self.leave_type(company="yes")
            )
        self.assertEqual(days, 2)

    def test_datetimes_are_accepted(self):
        from datetime import datetime

        leave = self.leave_type(company="yes")
        with company_weekend():
            days = effective_requested_days(
                self.unshifted,
                datetime(2026, 9, 4),
                datetime(2026, 9, 8),
                leave,
            )
        self.assertEqual(days, 3)

    def test_the_old_helper_follows_the_roster_too(self):
        Roster.objects.create(
            employee=self.unshifted, date=TUE, is_off=True, is_published=True
        )
        with company_weekend():
            days = cal_effective_requested_days(
                FRI, TUE, self.leave_type(company="yes"), 5, employee=self.unshifted
            )
        self.assertEqual(days, 2)


class FifthWeekCompanyLeaveTests(TestCase):
    def test_a_month_without_a_fifth_week_does_not_raise(self):
        CompanyLeaves.objects.create(based_on_week="4", based_on_week_day="5")
        dates = get_company_leave_dates(2026)
        self.assertTrue(all(d.year == 2026 for d in dates))
        self.assertFalse(any(d.month == 2 for d in dates))

    def test_the_process_first_weekday_is_left_alone(self):
        import calendar

        CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="4")
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="5")
        before = calendar.firstweekday()
        get_company_leave_dates(2026)
        monthly_leave_days(9, 2026)
        self.assertEqual(calendar.firstweekday(), before)

    def test_a_weekly_leave_returns_every_such_weekday(self):
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="5")
        sept = [d for d in get_company_leave_dates(2026) if d.month == 9]
        self.assertEqual(sept, [date(2026, 9, d) for d in (5, 12, 19, 26)])

    def test_a_week_specific_leave_counts_weeks_from_sunday(self):
        CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="4")
        sept = [d for d in get_company_leave_dates(2026) if d.month == 9]
        self.assertEqual(sept, [date(2026, 9, 11)])
        self.assertEqual(monthly_leave_days(9, 2026), [date(2026, 9, 11)])

    def test_the_monthly_helper_matches_for_weekly_leaves_and_skips_a_missing_week(
        self,
    ):
        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="5")
        CompanyLeaves.objects.create(based_on_week="5", based_on_week_day="0")
        self.assertEqual(
            monthly_leave_days(2, 2026),
            [date(2026, 2, d) for d in (7, 14, 21, 28)],
        )
