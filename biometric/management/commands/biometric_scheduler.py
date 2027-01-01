"""Runs the scheduled fetches of biometric devices; it is started on its own when a device is scheduled."""

from django.core.management.base import BaseCommand

from biometric.fetch_scheduler import run_scheduler


class Command(BaseCommand):
    help = "Fetches each scheduled biometric device when its interval has passed, until nothing is scheduled any more."

    def handle(self, *args, **options):
        run_scheduler()
