from django.db import migrations, models

import attendance.methods.utils


class Migration(migrations.Migration):
    """The default is the year of the day a record is made; stored rows stay as they are."""

    dependencies = [
        ("attendance", "0015_attendance_check_in_address_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="attendanceovertime",
            name="year",
            field=models.CharField(
                default=attendance.methods.utils.current_year,
                max_length=10,
                null=True,
                verbose_name="Year",
            ),
        ),
    ]
