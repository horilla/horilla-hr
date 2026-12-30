from django.db import migrations

from horilla_audit.old_secrets import mask_old_entries


def mask(apps, schema_editor):
    model = apps.get_model("auditlog", "LogEntry")
    mask_old_entries(model._base_manager.using(schema_editor.connection.alias).all())


class Migration(migrations.Migration):

    dependencies = [
        ("horilla_audit", "0004_alter_accountblockunblock_is_active_and_more"),
        ("auditlog", "0015_alter_logentry_changes"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        # A masked value cannot come back, so there is nothing to do on the way back.
        migrations.RunPython(mask, migrations.RunPython.noop),
    ]
