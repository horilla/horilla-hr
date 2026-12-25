"""
A form never shows a stored secret; an empty field on save keeps the value.
"""

from django.contrib.auth.models import Permission
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase

HX = {"HTTP_HX_REQUEST": "true"}


def perms(*names):
    return [
        Permission.objects.get(
            content_type__app_label=name.split(".")[0], codename=name.split(".")[1]
        )
        for name in names
    ]


class WhatsappCredentialTest(SecurityProofCase):
    def setUp(self):
        from base.models import IntegrationApps
        from whatsapp.models import WhatsappCredientials

        IntegrationApps.objects.update_or_create(
            app_label="whatsapp", company=None, defaults={"is_enabled": True}
        )
        self.credential = WhatsappCredientials.objects.create(
            meta_token="TOKEN-VALUE-1",
            meta_business_id="1",
            meta_phone_number_id="2",
            meta_phone_number="3",
            meta_webhook_token="hook-value-1",
            meta_app_secret="appsecret-1",
        )
        self.url = reverse("whatsapp-credential-update", args=[self.credential.pk])
        self.data = {
            "meta_business_id": "1",
            "meta_phone_number_id": "2",
            "meta_phone_number": "3",
        }

    def client_with(self, *names):
        self.colleague_user.user_permissions.set(perms(*names))
        return self.client_as("colleague")

    def test_add_permission_does_not_open_or_edit_a_saved_credential(self):
        client = self.client_with("whatsapp.add_whatsappcredientials")
        client.post(
            self.url,
            {**self.data, "meta_token": "CHANGED", "meta_app_secret": "mine"},
            **HX,
        )
        self.credential.refresh_from_db()
        self.assertEqual(self.credential.meta_token, "TOKEN-VALUE-1")
        self.assertEqual(self.credential.meta_app_secret, "appsecret-1")

    def test_the_form_and_the_list_do_not_show_saved_secrets(self):
        client = self.client_with(
            "whatsapp.view_whatsappcredientials",
            "whatsapp.add_whatsappcredientials",
            "whatsapp.change_whatsappcredientials",
        )
        form = client.get(self.url, **HX)
        self.assertEqual(form.status_code, 200)
        listing = client.get(reverse("whatsapp-credential-list"), **HX)
        self.assertEqual(listing.status_code, 200)
        self.assertNotLeaked(form, "TOKEN-VALUE-1", "hook-value-1", "appsecret-1")
        self.assertNotLeaked(listing, "TOKEN-VALUE-1", "hook-value-1", "appsecret-1")

    def test_control_an_empty_field_keeps_and_a_new_value_replaces(self):
        client = self.client_with(
            "whatsapp.add_whatsappcredientials", "whatsapp.change_whatsappcredientials"
        )
        client.post(self.url, {**self.data, "meta_phone_number": "44"}, **HX)
        self.credential.refresh_from_db()
        self.assertEqual(self.credential.meta_phone_number, "44")
        self.assertEqual(self.credential.meta_token, "TOKEN-VALUE-1")
        self.assertEqual(self.credential.meta_webhook_token, "hook-value-1")
        self.assertEqual(self.credential.meta_app_secret, "appsecret-1")
        client.post(self.url, {**self.data, "meta_app_secret": "new-secret"}, **HX)
        self.credential.refresh_from_db()
        self.assertEqual(self.credential.meta_app_secret, "new-secret")
        self.assertEqual(self.credential.meta_token, "TOKEN-VALUE-1")

    def test_template_creation_and_test_message_need_the_change_permission(self):
        from unittest import mock

        url = reverse("generic-template-creation", args=[self.credential.pk])
        with mock.patch(
            "whatsapp.views.create_template_buttons", side_effect=Exception("GRAPH-ERR")
        ) as buttons, mock.patch("whatsapp.views.create_welcome_message"), mock.patch(
            "whatsapp.views.create_help_message"
        ), mock.patch(
            "whatsapp.views.create_flows"
        ):
            for names in ((), ("whatsapp.view_whatsappcredientials",)):
                for method in ("get", "post"):
                    getattr(self.client_with(*names), method)(url)
            self.assertEqual(buttons.call_count, 0)
            # control: the change permission starts it, and the page gets no
            # text of the provider's error
            client = self.client_with("whatsapp.change_whatsappcredientials")
            for method in ("get", "post"):
                getattr(client, method)(url)
            self.assertGreaterEqual(buttons.call_count, 1)
            page = client.get("/", follow=True)
            self.assertNotLeaked(page, "GRAPH-ERR")
        with mock.patch("whatsapp.cbv.whatsapp.send_text_message") as send:
            url = reverse("send-test-message")
            self.client_with("whatsapp.view_whatsappcredientials").post(
                url, {"number": "1"}
            )
            self.assertEqual(send.call_count, 0)
            self.client_with("whatsapp.change_whatsappcredientials").post(
                url, {"number": "1"}
            )
            self.assertEqual(send.call_count, 1)


class OtherSavedSecretsTest(SecurityProofCase):
    def test_linkedin_token(self):
        from recruitment.forms import LinkedInAccountForm
        from recruitment.models import LinkedInAccount

        account = LinkedInAccount.objects.create(
            username="app",
            email="app@test.horilla",
            api_token="LINKEDIN-TOKEN-1",
            sub_id="sub-1",
        )
        url = reverse("update-linkedin-account", args=[account.pk])
        self.colleague_user.user_permissions.set(
            perms("recruitment.add_linkedinaccount")
        )
        add_only = self.client_as("colleague").get(url, **HX)
        self.assertNotLeaked(add_only, "LINKEDIN-TOKEN-1")
        self.assertDenied(
            self.client_as("colleague").post(url, {"username": "mine"}, **HX)
        )
        self.colleague_user.user_permissions.set(
            perms(
                "recruitment.add_linkedinaccount", "recruitment.change_linkedinaccount"
            )
        )
        changer = self.client_as("colleague").get(url, **HX)
        self.assertEqual(changer.status_code, 200)
        self.assertNotLeaked(changer, "LINKEDIN-TOKEN-1")
        self.assertNotIn(
            "LINKEDIN-TOKEN-1", LinkedInAccountForm(instance=account).as_p()
        )

    def test_outlook_client_secret(self):
        from django.apps import apps

        if not apps.is_installed("outlook_auth"):
            self.skipTest("outlook_auth is an optional app and is not installed")
        from outlook_auth.forms import OutlookServerForm
        from outlook_auth.models import AzureApi

        server = AzureApi(outlook_client_secret="OUTLOOK-SECRET-1")
        server.pk = 1
        form = OutlookServerForm(instance=server)
        self.assertNotIn("OUTLOOK-SECRET-1", form.as_p())
        self.assertFalse(form.fields["outlook_client_secret"].required)

    def test_device_form_has_no_connection_state_fields(self):
        from biometric.forms import BiometricDeviceForm

        fields = BiometricDeviceForm().fields
        for name in ("api_token", "api_expires", "is_live"):
            self.assertNotIn(name, fields)
