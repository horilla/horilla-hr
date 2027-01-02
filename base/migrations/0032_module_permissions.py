from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("base", "0031_punchtreatment_network_on_mobile")]

    operations = [
        migrations.AlterModelOptions(
            name="company",
            options={
                "verbose_name": "Company",
                "verbose_name_plural": "Companies",
                "permissions": (
                    ("access_asset", "Can access Assets"),
                    ("access_directory", "Can access Employee directory"),
                    ("access_helpdesk", "Can access Helpdesk"),
                    ("access_offboarding", "Can access Offboarding"),
                    ("access_onboarding", "Can access Onboarding"),
                    ("access_pms", "Can access Performance"),
                    ("access_project", "Can access Projects"),
                    ("access_recruitment", "Can access Recruitment"),
                    ("access_report", "Can access Reports"),
                    ("access_surveys", "Can access Surveys"),
                ),
            },
        ),
    ]
