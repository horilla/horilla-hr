from django.db import migrations
from django.utils import timezone


def lock(apps, schema_editor):
    """
    Close the days that were validated, or whose overtime was approved, before punches were kept. Pairing rebuilds
    a day that is not locked, so the next punch of the employee would undo a correction made by hand. Today is left
    open: its shift may still be on.
    """
    Attendance = apps.get_model("attendance", "Attendance")
    past = Attendance._base_manager.filter(
        punch_locked=False, attendance_date__lt=timezone.localdate()
    )
    past.filter(attendance_validated=True).update(punch_locked=True)
    past.filter(attendance_overtime_approve=True).update(punch_locked=True)


class Migration(migrations.Migration):

    dependencies = [
        ("attendance", "0017_punch_logs_bulk_resolve_and_requests"),
    ]

    operations = [migrations.RunPython(lock, migrations.RunPython.noop)]
