"""
check_mail_placeholders - list stored mail texts that hold unsupported parts.

Mail templates and the titles of mail automations show a fixed list of
placeholders (base/mail_text.py). Everything else in ``{{ }}`` or ``{% %}`` is
left empty when the mail is sent. Run this after an upgrade to find the texts to
edit. It changes nothing and prints record ids and placeholder names only.

Usage:
    python manage.py check_mail_placeholders
"""

from collections import defaultdict

from django.apps import apps
from django.core.management.base import BaseCommand

from base.mail_text import (
    MAIL_LIST_PLACEHOLDERS,
    MAIL_PLACEHOLDERS,
    unsupported_placeholders,
)
from base.models import HorillaMailTemplate

EMPLOYEE = "employee.Employee"
CANDIDATE = "recruitment.Candidate"


class Command(BaseCommand):
    help = (
        "List stored mail templates and mail automations with placeholders that "
        "are left empty when the mail is sent."
    )

    def handle(self, *args, **options):
        found = 0
        for heading, rows in (
            ("Mail template", self.templates()),
            ("Mail automation (title)", self.automation_titles()),
        ):
            for pk, parts in rows:
                if parts:
                    found += 1
                    self.stdout.write(f"{heading} {pk}: {', '.join(sorted(parts))}")
        if found:
            self.stdout.write(
                self.style.WARNING(
                    f"{found} stored text(s) hold parts that are left empty in the "
                    "mail. Open them in Settings > Mail and use the placeholders "
                    "the editor offers when you type {."
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "Every stored mail text uses supported placeholders."
                )
            )

    def automations(self):
        """``(automation, label of the model it watches)`` of every automation."""
        if not apps.is_installed("horilla_automations"):
            return
        from horilla_automations.methods.methods import get_model_class
        from horilla_automations.models import MailAutomation

        for automation in MailAutomation._base_manager.order_by("pk"):
            try:
                label = get_model_class(automation.model)._meta.label
            except LookupError:
                label = ""  # the app of that model is not installed any more
            yield automation, label

    def templates(self):
        """``(id, unsupported parts)`` of every stored mail template."""
        watched = defaultdict(set)
        for automation, label in self.automations():
            used = set(automation.template_attachments.values_list("pk", flat=True))
            for pk in used | {automation.mail_template_id}:
                watched[pk].add(label)
        every_model = set(MAIL_PLACEHOLDERS) | set(MAIL_LIST_PLACEHOLDERS)
        rows = HorillaMailTemplate._base_manager.order_by("pk")
        for pk, body in rows.values_list("pk", "body"):
            yield pk, unsupported_placeholders(
                body,
                {
                    "instance": {EMPLOYEE, CANDIDATE},
                    "self": {EMPLOYEE},
                    "model_instance": watched.get(pk, every_model),
                },
            )

    def automation_titles(self):
        """``(id, unsupported parts)`` of the title of every mail automation."""
        for automation, label in self.automations():
            yield automation.pk, unsupported_placeholders(
                automation.title, {"instance": {label}, "self": {EMPLOYEE}}
            )
