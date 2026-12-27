"""Take the personal survey links out of the mail log rows written so far."""

import re

from django.db import migrations

REDACTED = "[redacted: credential omitted from mail log]"
LINK = re.compile(r"(/surveys/s/)(?!\[redacted)([^/\s\"'<>]+)", re.IGNORECASE)
BATCH = 500


def take_out_links(apps, schema_editor):
    rows = apps.get_model("base", "EmailLog")._base_manager.using(
        schema_editor.connection.alias
    )
    last = 0
    while True:
        batch = list(
            rows.filter(pk__gt=last, body__icontains="/surveys/s/")
            .only("pk", "body")
            .order_by("pk")[:BATCH]
        )
        if not batch:
            return
        for row in batch:
            row.body = LINK.sub(lambda m: f"{m.group(1)}{REDACTED}", row.body)
        rows.bulk_update(batch, ["body"])
        last = batch[-1].pk


class Migration(migrations.Migration):

    dependencies = [
        ("base", "0029_emaillog_employee"),
    ]

    operations = [
        migrations.RunPython(take_out_links, migrations.RunPython.noop),
    ]
