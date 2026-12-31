"""Runs live capture for one biometric device; it is started on its own when live capture is switched on."""

from django.core.management.base import BaseCommand

from biometric.live_worker import run_worker


class Command(BaseCommand):
    help = "Listens to one biometric device and keeps its punches as they happen, until live capture is switched off."

    def add_arguments(self, parser):
        parser.add_argument("device_id", help="The id of the device.")

    def handle(self, *args, **options):
        run_worker(options["device_id"])
