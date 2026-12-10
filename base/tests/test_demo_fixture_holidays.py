"""The branch demo fixtures must load on any day of the year.

``_holidays_for`` adds "upcoming" company days off at today + N days. On a day
where one of those lands on a fixed holiday (9 Dec + 16 days is 25 Dec) the
insert hit ``unique_holiday_dates_per_company`` and aborted the whole load,
which left the nightly demo reset without its admin user.
"""

import datetime
from io import StringIO

from django.db import transaction
from django.test import TestCase

from base.management.commands.create_branch_demo_fixtures import (
    HOLIDAYS,
    MERIDIAN,
    NORTHWIND,
    UPCOMING_HOLIDAYS,
    Command,
)
from base.models import Holidays
from horilla.testkit import make_company


def _load(company, today):
    command = Command()
    command.stdout = StringIO()
    command._holidays_for(company, today)


class DemoFixtureHolidayTests(TestCase):
    def test_upcoming_day_that_is_already_a_fixed_holiday_is_skipped(self):
        company = make_company(MERIDIAN)
        # 9 Dec + 16 days = 25 Dec = Meridian's fixed "Christmas Day".
        _load(company, datetime.date(2026, 12, 9))
        christmas = Holidays.objects.filter(
            company_id=company,
            start_date=datetime.date(2026, 12, 25),
            end_date=datetime.date(2026, 12, 25),
        )
        self.assertEqual(christmas.count(), 1)
        self.assertEqual(christmas.get().name, "Christmas Day")

    def test_every_day_of_a_year_loads_for_both_companies(self):
        day = datetime.date(2026, 1, 1)
        companies = {name: make_company(name) for name in (NORTHWIND, MERIDIAN)}
        while day.year == 2026:
            for name, company in companies.items():
                with self.subTest(day=day, company=name), transaction.atomic():
                    Holidays.objects.filter(company_id=company).delete()
                    _load(company, day)
                    # Every fixed holiday is always created; upcoming ones
                    # only when the day was not already taken.
                    fixed = len(HOLIDAYS[name])
                    upcoming = len(UPCOMING_HOLIDAYS[name])
                    total = Holidays.objects.filter(company_id=company).count()
                    self.assertGreaterEqual(total, fixed)
                    self.assertLessEqual(total, fixed + upcoming)
            day += datetime.timedelta(days=1)
