"""An empty duration and an unreadable date in the attendance form are refused or ignored, not an error page."""

from datetime import date

from django.core.exceptions import ValidationError
from django.urls import reverse

from attendance.methods.utils import validate_time_format
from geofencing.tests.test_legacy_contract import LegacyBase


class UnreadableTimesTests(LegacyBase):
    def test_an_empty_duration_is_not_valid(self):
        with self.assertRaises(ValidationError):
            validate_time_format(None)

    def test_an_unreadable_date_counts_as_today(self):
        for text in ("", "31/12/2026", "not-a-date"):
            with self.subTest(text=text):
                answer = self.client.post(
                    reverse("update-shift-details"),
                    {"attendance_date": text},
                    HTTP_HX_REQUEST="true",
                )
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(
                    answer.json()["checkin_date"], date.today().isoformat()
                )
