import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("base", "0028_installregistration_supportmessage"),
        ("employee", "0013_copy_login_address"),
    ]

    operations = [
        migrations.AddField(
            model_name="emaillog",
            name="employee",
            field=models.ForeignKey(
                blank=True,
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="employee.employee",
            ),
        ),
    ]
