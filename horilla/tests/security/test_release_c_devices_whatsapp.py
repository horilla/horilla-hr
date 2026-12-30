"""The WhatsApp webhook answers only to the configured token and signature."""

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
