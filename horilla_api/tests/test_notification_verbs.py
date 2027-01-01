from django.test import SimpleTestCase

from horilla_api.api_serializers.notifications.serializers import NotificationSerializer
from notifications.models import Notification


class NotificationVerbTests(SimpleTestCase):
    def render(self, verb, params):
        note = Notification(
            verb=verb, data={"verb_params": params} if params is not None else None
        )
        return NotificationSerializer(note).to_representation(note)["verb"]

    def test_placeholders_are_filled_for_the_app(self):
        self.assertEqual(
            self.render(
                "Your punch fix request for %(day)s was approved", {"day": "2026-12-30"}
            ),
            "Your punch fix request for 2026-12-30 was approved",
        )

    def test_a_plain_verb_is_left_as_it_is(self):
        self.assertEqual(
            self.render("You are added to rotating work type", None),
            "You are added to rotating work type",
        )

    def test_params_that_do_not_fit_keep_the_stored_text(self):
        self.assertEqual(
            self.render("Hello %(name)s", {"other": "x"}), "Hello %(name)s"
        )
