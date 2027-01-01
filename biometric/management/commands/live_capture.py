"""Runs live capture for every live biometric device in one process; it is started on its own when live capture is switched on."""

from django.core.management.base import BaseCommand

from biometric.live_worker import run_host


class Command(BaseCommand):
    help = "Listens to every live biometric device and keeps its punches as they happen, until none is live."

    def handle(self, *args, **options):
        run_host()
