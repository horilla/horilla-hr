"""Puts the punches of In and Out devices back to the direction of their device."""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from attendance.methods.punch_pairing import pair_batch
from attendance.models import Attendance, PunchLog


class Command(BaseCommand):
    help = "Corrects device punches whose code differs from a fixed In or Out device. Shows the count unless --apply is given."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the corrections and pair the days again.",
        )

    def handle(self, *args, **options):
        wrong = PunchLog.with_archived.filter(device__isnull=False).filter(
            Q(device__device_direction="in", punch_code=PunchLog.OUT)
            | Q(device__device_direction="out", punch_code=PunchLog.IN)
        )
        locked = set(
            Attendance._base_manager.filter(punch_locked=True).values_list(
                "employee_id", "attendance_date"
            )
        )
        fix, skipped, since = [], 0, {}
        for punch in wrong.select_related("device"):
            day = timezone.localtime(punch.punch_time).date()
            if any(
                (punch.employee_id_id, d) in locked
                for d in (day, day - timedelta(days=1))
            ):
                skipped += 1
                continue
            fix.append(punch.pk)
            since[punch.employee_id_id] = min(
                punch.punch_time, since.get(punch.employee_id_id, punch.punch_time)
            )
        self.stdout.write(
            f"{len(fix)} punches to correct, {skipped} left on locked days."
        )
        if not options["apply"] or not fix:
            return
        PunchLog.with_archived.filter(pk__in=fix, device__device_direction="in").update(
            punch_code=PunchLog.IN
        )
        PunchLog.with_archived.filter(
            pk__in=fix, device__device_direction="out"
        ).update(punch_code=PunchLog.OUT)
        pair_batch(since)
        self.stdout.write(
            self.style.SUCCESS(
                f"Corrected {len(fix)} punches and paired {len(since)} employees again."
            )
        )
