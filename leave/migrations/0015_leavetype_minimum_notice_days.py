from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("leave", "0014_alter_leavetype_carryforward_max_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="leavetype",
            name="minimum_notice_days",
            field=models.PositiveSmallIntegerField(
                blank=True,
                null=True,
                verbose_name="Minimum Notice (Days)",
                help_text="Calendar days required before leave starts. Leave blank or enter zero for no minimum.",
            ),
        ),
    ]
