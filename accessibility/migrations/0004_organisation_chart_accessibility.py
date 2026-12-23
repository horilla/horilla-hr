from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accessibility", "0003_alter_defaultaccessibility_is_active"),
    ]

    operations = [
        migrations.AlterField(
            model_name="defaultaccessibility",
            name="feature",
            field=models.CharField(
                choices=[
                    ("employee_view", "Default Employee View"),
                    ("employee_detailed_view", "Default Employee Detailed View"),
                    ("organisation_chart", "Can view Organization Chart"),
                    ("gender_chart", "Can view Gender Chart"),
                    ("department_chart", "Can view Department Chart"),
                    ("employees_chart", "Can view Employees Chart"),
                    ("birthday_view", "Can view Birthdays"),
                ],
                max_length=100,
            ),
        ),
    ]
