"""The one-time removal of stored rotation rows."""

from datetime import date, timedelta
from io import StringIO

from django.core.management import call_command

from base.models import Roster
from base.tests.test_roster_writers import Fixture, rows

TODAY = date.today()


class CutoverTests(Fixture):
    def stored(self, offset, source="rotation"):
        return Roster.objects.create(
            employee=self.employee,
            date=TODAY + timedelta(days=offset),
            shift=self.early,
            is_published=True,
            source=source,
        )

    def run_command(self, *args):
        out = StringIO()
        call_command("cutover_rotation_rows", *args, stdout=out)
        return out.getvalue()

    def test_it_only_prints_by_default(self):
        self.assign()
        self.stored(3)
        self.assertIn("Dry run: 1", self.run_command())
        self.assertEqual(len(rows(self.employee)), 1)

    def test_future_rotation_rows_are_removed_and_past_ones_kept(self):
        self.assign()
        self.stored(-2)
        self.stored(3)
        self.run_command("--apply")
        self.assertEqual(list(rows(self.employee)), [TODAY - timedelta(days=2)])

    def test_manual_and_request_rows_stay(self):
        self.assign()
        self.stored(3, "manual")
        self.stored(4, "request")
        self.run_command("--apply")
        self.assertEqual(len(rows(self.employee)), 2)

    def test_rows_of_people_without_a_rotation_stay(self):
        self.stored(3)
        self.run_command("--apply")
        self.assertEqual(len(rows(self.employee)), 1)
