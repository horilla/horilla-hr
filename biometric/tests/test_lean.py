"""The lean start of the background workers."""

import inspect
from unittest import mock

from django.test import SimpleTestCase

from biometric import fetch_scheduler, lean, live_worker


class LeanStartTests(SimpleTestCase):
    def test_workers_are_started_through_the_lean_entry(self):
        for module, command in (
            (live_worker, "live_capture"),
            (fetch_scheduler, "biometric_scheduler"),
        ):
            # the arguments may be written on one line or on several
            source = " ".join(inspect.getsource(module).split())
            self.assertIn(f'"-m", "biometric.lean", "{command}"', source)

    def test_the_entry_point_names_the_command_it_runs(self):
        with mock.patch("django.core.management.execute_from_command_line") as run:
            lean.main("live_capture")
        run.assert_called_once_with(["manage.py", "live_capture"])
