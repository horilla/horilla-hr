"""
HORILLA_FIRST_DAY_OF_WEEK must reach every "This Week" calculation, not just
the generic Quick Date menu: the dashboards' presets, the reports, and the
PMS / leave / roster filters.
"""

from datetime import date, datetime

from django.test import SimpleTestCase, override_settings

from horilla.week import week_start

# Sunday 2026-11-08, the day from the bug report.
SUNDAY = date(2026, 11, 8)


class FirstDayOfWeekContextTests(SimpleTestCase):
    def test_week_start_for_the_reported_case(self):
        with override_settings(HORILLA_FIRST_DAY_OF_WEEK="6"):
            self.assertEqual(week_start(SUNDAY), date(2026, 11, 7))
            # Datetimes (some filters use datetime.today()) work too.
            self.assertEqual(
                week_start(datetime(2026, 11, 8, 15, 30)), datetime(2026, 11, 7, 15, 30)
            )
        with override_settings(HORILLA_FIRST_DAY_OF_WEEK="1"):
            self.assertEqual(week_start(SUNDAY), date(2026, 11, 2))
