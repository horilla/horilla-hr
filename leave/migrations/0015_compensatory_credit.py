import django.db.models.deletion
from django.db import migrations, models

import horilla.models


class Migration(migrations.Migration):
    dependencies = [("leave", "0014_alter_leavetype_carryforward_max_and_more")]

    operations = [
        migrations.CreateModel(
            name="CompensatoryCredit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("expires_on", models.DateField(db_index=True)),
                ("remaining", models.FloatField()),
                (
                    "balance",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="leave.availableleave",
                    ),
                ),
                (
                    "claim",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="credit",
                        to="leave.compensatoryleaverequest",
                    ),
                ),
            ],
            options={"default_permissions": ()},
            bases=(models.Model, horilla.models.NoPermissionModel),
        ),
        migrations.CreateModel(
            name="CompensatoryDebit",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("days", models.FloatField()),
                (
                    "credit",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="leave.compensatorycredit",
                    ),
                ),
                (
                    "request",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        to="leave.leaverequest",
                    ),
                ),
            ],
            options={
                "default_permissions": (),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("credit", "request"), name="unique_compensatory_debit"
                    )
                ],
            },
            bases=(models.Model, horilla.models.NoPermissionModel),
        ),
    ]
