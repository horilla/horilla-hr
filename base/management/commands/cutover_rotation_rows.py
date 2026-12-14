"""
One-time cutover from stored rotation rows to rotations resolved from their rule.
"""

from datetime import date

from django.core.management.base import BaseCommand

from base.models import Roster, RotatingShiftAssign
from base.roster_writers import refresh_stale_displays


class Command(BaseCommand):
    help = (
        "Remove the rotation rows stored for today and later; the roster now works the "
        "rotation out from its rule. Rows of past days are kept as they were. Prints "
        "what it would do unless --apply is given."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Make the changes instead of only printing them.",
        )

    def handle(self, *args, **options):
        today = date.today()
        employee_ids = set(
            RotatingShiftAssign.objects.entire().values_list("employee_id", flat=True)
        )
        rows = Roster.objects.entire().filter(
            employee_id__in=employee_ids, source="rotation", date__gte=today
        )
        count = rows.count()
        if options["apply"]:
            rows.delete()
            refresh_stale_displays(today)
        verb = "Done" if options["apply"] else "Dry run"
        self.stdout.write(
            f"{verb}: {count} stored rotation row(s) from {today} onward for "
            f"{len(employee_ids)} employee(s)"
            f"{'' if options['apply'] else '. Run with --apply to remove them'}."
        )
