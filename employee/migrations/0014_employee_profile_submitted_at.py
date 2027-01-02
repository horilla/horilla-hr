from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("employee", "0013_copy_login_address")]

    operations = [
        migrations.AddField(
            model_name="employee",
            name="profile_submitted_at",
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
