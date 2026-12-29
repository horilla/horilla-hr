from django.db import migrations, models


class Migration(migrations.Migration):
    """
    New treatments check the network on mobile punches too. The treatments that exist keep
    what is saved on them; the switch is on the IP Restriction page.
    """

    dependencies = [
        ("base", "0030_emaillog_survey_links"),
    ]

    operations = [
        migrations.AlterField(
            model_name="punchtreatment",
            name="check_ip_on_mobile",
            field=models.BooleanField(
                default=True,
                help_text="On, The Network Rules Apply To The Mobile App Too. Off, The Mobile App Is Checked For Location Only.",
                verbose_name="Check The Network On Mobile Punches",
            ),
        ),
    ]
