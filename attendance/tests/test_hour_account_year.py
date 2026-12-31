"""The default year of an hour account."""

from datetime import datetime
from unittest import mock

from django.test import SimpleTestCase

from attendance.models import AttendanceOverTime


class HourAccountYearTests(SimpleTestCase):
    def test_the_default_year_follows_the_day_and_not_the_start_of_the_server(self):
        for year in (2026, 2027):
            with mock.patch("attendance.methods.utils.datetime") as clock:
                clock.now.return_value = datetime(year, 1, 1, 0, 5)
                self.assertEqual(AttendanceOverTime().year, str(year))
