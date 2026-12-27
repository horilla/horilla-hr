"""
One-time cleanup for EmailLog.to rows written before the mail backends logged
one row per recipient: `to=message.to` (a list) was being saved straight into
a single-address EmailField, so the column holds the stringified list, e.g.
"['someone@example.com']", instead of a plain address. Exact-match lookups
(mail-log tabs) can't find those rows as a result.

Finds rows whose `to` parses as a Python list literal, fixes the first
address in place and, for a list with more than one address, creates one
additional row per extra address (copying the other fields, with created_at
restored to the original row's timestamp, and without a recipient). Prints
what it would do unless --apply is given.
"""

import ast

from django.core.management.base import BaseCommand
from django.db import transaction

from base.models import EmailLog


def parse_stringified_list(value):
    """
    The list of addresses `value` represents, or None if it is not a
    stringified Python list (i.e. it looks like a plain address already, or
    is something unparseable that should be left alone).
    """
    if not value or not value.startswith("["):
        return None
    try:
        parsed = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return None
    if not isinstance(parsed, list) or not all(isinstance(a, str) for a in parsed):
        return None
    return [a.strip() for a in parsed if a.strip()]


class Command(BaseCommand):
    help = (
        "Fix EmailLog.to rows that hold a stringified recipient list instead of a "
        "plain address, splitting multi-recipient rows into one row per address. "
        "Prints what it would do unless --apply is given."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Make the changes instead of only printing them.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        fixed = split = skipped_empty = 0
        rows = list(EmailLog.objects.all().order_by("pk"))
        for log in rows:
            addresses = parse_stringified_list(log.to)
            if addresses is None:
                continue
            if not addresses:
                skipped_empty += 1
                self.stdout.write(
                    f"EmailLog {log.pk}: no address in {log.to!r}, skipping"
                )
                continue
            self.stdout.write(f"EmailLog {log.pk}: {log.to!r} -> {addresses!r}")
            fixed += 1
            split += len(addresses) - 1
            if not apply:
                continue
            with transaction.atomic():
                log.to = addresses[0]
                log.save(update_fields=["to"])
                for extra in addresses[1:]:
                    new_log = EmailLog.objects.create(
                        subject=log.subject,
                        from_email=log.from_email,
                        to=extra,
                        body=log.body,
                        status=log.status,
                        company_id=log.company_id,
                    )
                    # An old mail: who carries the address today says nothing
                    # about who received it, so the row names no recipient.
                    EmailLog.objects.filter(pk=new_log.pk).update(
                        created_at=log.created_at, employee=None
                    )
        verb = "Done" if apply else "Dry run"
        self.stdout.write(
            f"{verb}: {fixed} row(s) fixed, {split} extra row(s) split out, "
            f"{skipped_empty} empty-list row(s) skipped"
            f"{'' if apply else '. Run with --apply to make the changes'}."
        )
