"""
Indexes on the date columns these tables are actually filtered by.

Before this, Meta.indexes was empty on Attendance, LeaveRequest and Payslip
while the codebase carried ~100 range filters on attendance_date and ~240 on
start_date/end_date. Repo-wide, AddIndex had appeared in two migration
operations in one app, ever.

The composite indexes Django creates from unique_together/UniqueConstraint do
not help: they lead on employee_id, so a date-range scan that does not pin an
employee cannot use them -- which is what every dashboard and report does.
"""

from datetime import date

from django.test import TestCase


class MonthPredicateTests(TestCase):
    """
    __month=/__year= wrap the column in a database function, so a B-tree index
    on that column cannot be used no matter what is declared above. These
    queries were rewritten to range predicates; this guards the rewrite.
    """

    def test_month_date_range_matches_calendar_months(self):
        from attendance.methods.utils import month_date_range

        self.assertEqual(
            month_date_range(2026, 1), (date(2026, 1, 1), date(2026, 1, 31))
        )
        # Leap and non-leap February.
        self.assertEqual(
            month_date_range(2024, 2), (date(2024, 2, 1), date(2024, 2, 29))
        )
        self.assertEqual(
            month_date_range(2026, 2), (date(2026, 2, 1), date(2026, 2, 28))
        )
        self.assertEqual(
            month_date_range(2026, 12), (date(2026, 12, 1), date(2026, 12, 31))
        )

    def test_month_date_range_accepts_strings(self):
        """AttendanceOverTime.year is a CharField."""
        from attendance.methods.utils import month_date_range

        self.assertEqual(
            month_date_range("2026", "3"), (date(2026, 3, 1), date(2026, 3, 31))
        )
