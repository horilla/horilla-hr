"""The WhatsApp webhook answers only to the configured token and signature."""

import hashlib
import hmac
import json
import time
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from base.models import IntegrationApps
from horilla.tests.security.base import SecurityProofCase
from whatsapp.models import WhatsappCredientials

TOKEN = "hook-token-1"
CHALLENGE = "<b>1158201444</b>"


class WebhookCase(SecurityProofCase):
    def setUp(self):
        IntegrationApps.objects.update_or_create(
            app_label="whatsapp", company=None, defaults={"is_enabled": True}
        )
        self.credential = self.new_credential()
        self.url = reverse("whatsapp")

    def new_credential(self, **values):
        return WhatsappCredientials.objects.create(
            **{
                "meta_token": "t",
                "meta_business_id": "b",
                "meta_phone_number_id": "p1",
                "meta_phone_number": "919000000000",
                "meta_webhook_token": TOKEN,
                "meta_app_secret": "app-secret-1",
                **values,
            }
        )


class WebhookSetupTests(WebhookCase):
    def ask(self, **data):
        return self.client.get(self.url, {"hub.challenge": CHALLENGE, **data})

    def test_the_right_token_returns_the_challenge_as_plain_text(self):
        response = self.ask(**{"hub.verify_token": TOKEN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), CHALLENGE)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))

    def test_any_other_token_is_refused(self):
        for token in ("", "wrong", TOKEN[:-1], "t\u00f6ken", "\u4ee4\u724c"):
            with self.subTest(token=token):
                response = self.ask(**{"hub.verify_token": token})
                self.assertEqual(response.status_code, 403)
                self.assertNotIn(b"1158201444", response.content)
        self.assertEqual(self.ask().status_code, 403)

    def test_no_token_matches_an_empty_or_unreadable_one(self):
        WhatsappCredientials.objects.update(meta_webhook_token="")
        for data in ({}, {"hub.verify_token": ""}):
            self.assertEqual(self.ask(**data).status_code, 403)
        WhatsappCredientials.objects.update(meta_webhook_token=TOKEN)
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            for data in ({}, {"hub.verify_token": ""}, {"hub.verify_token": TOKEN}):
                self.assertEqual(self.ask(**data).status_code, 403)

    def test_a_signature_with_other_characters_is_refused(self):
        response = self.client.post(
            self.url,
            data="{}",
            content_type="application/json",
            HTTP_X_HUB_SIGNATURE_256="sha256=\u00f6",
        )
        self.assertEqual(response.status_code, 403)


class DeliveryTests(WebhookCase):
    """A signed delivery is handled once, soon, and for the right number."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.credential.company_id.add(self.company_a)
        self.employee.phone = "15550001"
        self.employee.save()

    def message(self, ident="wamid.1", age=0, **values):
        return {
            "id": ident,
            "from": "15550001",
            "timestamp": str(int(time.time()) - age),
            "type": "text",
            "text": {"body": "leave"},
            **values,
        }

    def deliver(self, *messages, number="p1", secret="app-secret-1"):
        """How often a delivery was answered, and its status."""
        value = {"metadata": {"phone_number_id": number}, "messages": list(messages)}
        body = json.dumps(
            {
                "object": "whatsapp_business_account",
                "entry": [{"changes": [{"value": value}]}],
            }
        )
        signature = hmac.new(secret.encode(), body.encode(), hashlib.sha256)
        with mock.patch("whatsapp.views.send_flow_message") as send:
            response = self.client.post(
                self.url,
                data=body,
                content_type="application/json",
                HTTP_X_HUB_SIGNATURE_256=f"sha256={signature.hexdigest()}",
            )
        return send.call_count, response.status_code

    def test_a_message_is_handled_once(self):
        self.assertEqual(self.deliver(self.message()), (1, 200))
        self.assertEqual(self.deliver(self.message()), (0, 200))
        self.assertEqual(self.deliver(self.message("wamid.2")), (1, 200))

    def test_every_message_of_a_delivery_is_handled(self):
        self.assertEqual(
            self.deliver(self.message("wamid.1"), self.message("wamid.2")), (2, 200)
        )

    def test_an_old_message_is_not_handled(self):
        self.assertEqual(self.deliver(self.message(age=25 * 3600)), (0, 200))
        self.assertEqual(self.deliver(self.message(age=23 * 3600)), (1, 200))
        with override_settings(WHATSAPP_MESSAGE_MAX_HOURS=48):
            self.assertEqual(
                self.deliver(self.message("wamid.2", age=25 * 3600)), (1, 200)
            )

    def test_each_number_answers_with_its_own_secret(self):
        second = self.new_credential(
            meta_phone_number_id="p2",
            meta_webhook_token="hook-token-2",
            meta_app_secret="app-secret-2",
        )
        second.company_id.add(self.company_b)
        # the first number still works, for the people of its company
        self.assertEqual(self.deliver(self.message()), (1, 200))
        # the secret of the second one signs no delivery for the first
        other = {"secret": "app-secret-2"}
        self.assertEqual(self.deliver(self.message("wamid.2"), **other), (0, 200))
        # and its number does not act for an employee of the other company
        self.assertEqual(
            self.deliver(self.message("wamid.3"), number="p2", **other), (0, 200)
        )
        second.company_id.add(self.company_a)
        self.assertEqual(
            self.deliver(self.message("wamid.4"), number="p2", **other), (1, 200)
        )
        self.assertEqual(self.deliver(self.message("wamid.5"), secret="x")[1], 403)

    def test_the_setup_of_the_second_number_is_answered(self):
        self.new_credential(
            meta_phone_number_id="p2", meta_webhook_token="hook-token-2"
        )
        for token, status in ((TOKEN, 200), ("hook-token-2", 200), ("other", 403)):
            response = self.client.get(
                self.url, {"hub.verify_token": token, "hub.challenge": "1"}
            )
            self.assertEqual(response.status_code, status)

    def test_an_incomplete_delivery_is_no_server_error(self):
        for body in ("[]", '{"object": "whatsapp_business_account", "entry": [{}]}'):
            signature = hmac.new(b"app-secret-1", body.encode(), hashlib.sha256)
            response = self.client.post(
                self.url,
                data=body,
                content_type="application/json",
                HTTP_X_HUB_SIGNATURE_256=f"sha256={signature.hexdigest()}",
            )
            self.assertEqual(response.status_code, 200)

    def test_the_sender_is_not_told_the_cause_of_an_error(self):
        from base.forms import ShiftRequestForm
        from whatsapp.utils import create_request

        def broken(request):
            raise ValueError("table base_shiftrequest at 10.0.0.5")

        with self.assertLogs("whatsapp.utils", "ERROR"):
            answer = create_request(
                self.employee, {}, {}, ShiftRequestForm, broken, "Shift"
            )
        self.assertNotIn("10.0.0.5", answer)
        self.assertNotIn("broken", answer)
        self.assertTrue(answer)
