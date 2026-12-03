from django.core.management.base import BaseCommand

from base.telemetry.client import current_payload, fetch_advisories, send_reports
from base.telemetry.models import HorillaTelemetrySettings


class Command(BaseCommand):
    help = "Preview or send installation intelligence (never blocks Horilla)."

    def add_arguments(self, parser):
        parser.add_argument(
            "action", choices=["preview", "send", "regenerate", "advisories"]
        )
        parser.add_argument("--yes", action="store_true")

    def handle(self, *args, **options):
        row = HorillaTelemetrySettings.load()
        action = options["action"]
        if action == "preview":
            # The report the next weekly run would send: the trend report if it is on,
            # otherwise the anonymous one.
            self.stdout.write(__import__("json").dumps(current_payload(row), indent=2))
            return
        if action == "regenerate":
            if not options["yes"]:
                self.stderr.write("Pass --yes to regenerate the installation ID.")
                return
            row.regenerate_installation_id()
            self.stdout.write(str(row.installation_id))
            return
        if action == "advisories":
            fetch_advisories(row)
            self.stdout.write("ok")
            return
        self.stdout.write("sent" if send_reports(row) else "skipped")
