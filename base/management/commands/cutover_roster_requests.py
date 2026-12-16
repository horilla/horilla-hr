"""
One-time cutover from the old shift jobs to roster rows.
"""

from datetime import date

from django.core.management.base import BaseCommand
from django.db import transaction

from base.models import ShiftRequest
from base.roster_writers import sync_request_rows, top_up_roster
from employee.models import EmployeeWorkInformation


def default_shift_fixes(shift_request):
    """
    The default-shift changes the old jobs left behind for one dated shift request.

    Parameters:
        shift_request: an approved, dated ShiftRequest that has not ended.

    Returns:
        list of (employee id, shift id to restore, shift id now set).
    """
    fixes = []
    if shift_request.shift_changed and shift_request.previous_shift_id_id:
        fixes.append(
            (
                shift_request.employee_id_id,
                shift_request.previous_shift_id_id,
                shift_request.shift_id_id,
            )
        )
    if shift_request.reallocate_to_id and shift_request.previous_shift_id_id:
        fixes.append(
            (
                shift_request.reallocate_to_id,
                shift_request.shift_id_id,
                shift_request.previous_shift_id_id,
            )
        )
    return fixes


class Command(BaseCommand):
    help = (
        "Hand running and upcoming dated shift requests over to roster rows: restore the "
        "default shifts the old jobs changed, write the request rows and start due permanent requests. "
        "Prints what it would do unless --apply is given."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Make the changes instead of only printing them.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        today = date.today()
        requests = list(
            ShiftRequest.objects.entire()
            .filter(
                approved=True,
                canceled=False,
                is_permanent_shift=False,
                requested_till__gte=today,
            )
            .select_related("employee_id", "shift_id", "previous_shift_id")
            .order_by("pk")
        )
        restored = written = 0
        for shift_request in requests:
            fixes = []
            for employee_id, restore_id, current_id in default_shift_fixes(
                shift_request
            ):
                work_info = (
                    EmployeeWorkInformation.objects.entire()
                    .filter(employee_id=employee_id)
                    .first()
                )
                if work_info is not None and work_info.shift_id_id == current_id:
                    fixes.append((work_info, restore_id))
            self.stdout.write(
                f"Request {shift_request.pk}: {shift_request.employee_id} "
                f"{shift_request.requested_date} to {shift_request.requested_till}, "
                f"{len(fixes)} default shift(s) to restore"
            )
            restored += len(fixes)
            written += 1
            if not apply:
                continue
            with transaction.atomic():
                for work_info, restore_id in fixes:
                    work_info.shift_id_id = restore_id
                    work_info.save(update_fields=["shift_id"])
                sync_request_rows(shift_request, today)
        if apply:
            top_up_roster(today)
        verb = "Done" if apply else "Dry run"
        self.stdout.write(
            f"{verb}: {written} request(s), {restored} default shift(s) restored"
            f"{', permanent requests started' if apply else '. Run with --apply to make the changes'}."
        )
