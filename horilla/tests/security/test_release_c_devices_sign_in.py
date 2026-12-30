"""A saved secret goes to the saved address only, also while a form is checked."""

import contextlib
from unittest import mock

from django.apps import AppConfig, apps
from django.contrib import admin
from django.test import RequestFactory, override_settings
from django.urls import reverse

from biometric import views
from biometric.connections import DeviceConnectionError
from biometric.forms import BiometricDeviceForm
from biometric.models import BiometricDevices
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_c_devices_secrets import stored


@contextlib.contextmanager
def optional_outlook():
    """The model of the optional app; it has no table here."""
    if apps.is_installed("outlook_auth"):
        from outlook_auth.models import AzureApi

        yield AzureApi
        return
    # Added to the registry for this block only, so that no other test sees it.
    config = AppConfig.create("outlook_auth")
    config.apps, config.models = apps, apps.all_models["outlook_auth"]
    with mock.patch.dict(apps.app_configs, {"outlook_auth": config}):
        from outlook_auth.models import AzureApi

        yield AzureApi
    apps.clear_cache()


OLD_URL = "https://93.184.216.34/api"
NEW_URL = "https://93.184.216.35/api"


def answer(status=200, body=None):
    response = mock.Mock(status_code=status, is_redirect=False)
    response.json.return_value = body or {
        "payload": {"token": "TOKEN-NEW", "expires": "2030-01-01T00:00:00+00:00"}
    }
    return response


class SignInCase(SecurityProofCase):
    def setUp(self):
        self.device = BiometricDevices.objects.create(
            name="Door",
            machine_type="anviz",
            anviz_request_id="request-1",
            api_url=OLD_URL,
            api_key="KEY-OLD",
            api_secret="SECRET-OLD",
            api_token="TOKEN-OLD",
            api_expires="2099-01-01T00:00:00+00:00",
            scheduler_duration="00:30",
            company_id=self.company_a,
        )
        self.data = {
            "name": "Door",
            "machine_type": "anviz",
            "anviz_request_id": "request-1",
            "api_url": OLD_URL,
            "device_direction": "system",
            "company_id": self.company_a.pk,
            "scheduler_duration": "01:00",
        }
        patch = mock.patch("requests.sessions.Session.request", return_value=answer())
        self.http = patch.start()
        self.addCleanup(patch.stop)

    def sent(self):
        """``(address, key, secret)`` of each sign-in."""
        found = []
        for call in self.http.call_args_list:
            url = call.kwargs.get("url") or call.args[-1]
            keys = call.kwargs["json"]["payload"]
            found.append((url, keys["api_key"], keys["api_secret"]))
        return found

    def row(self):
        return {
            name: stored(self.device, name)
            for name in ("api_url", "api_key", "api_secret", "api_token")
        }

    def make_form(self, **data):
        device = BiometricDevices.objects.get(pk=self.device.pk)
        return BiometricDeviceForm({**self.data, **data}, instance=device)

    def make_admin_form(self, **data):
        request = RequestFactory().get("/")
        request.user = self.super_user
        device = BiometricDevices.objects.get(pk=self.device.pk)
        page = admin.site._registry[BiometricDevices]
        form = page.get_form(request, device, change=True)
        return form({**self.data, **data}, instance=device)


class AnvizSignInTests(SignInCase):
    def test_a_new_address_does_not_get_the_saved_keys(self):
        before = self.row()
        for make in (self.make_form, self.make_admin_form):
            with self.subTest(form=make.__name__):
                form = make(api_url=NEW_URL)
                self.assertFalse(form.is_valid())
                self.assertEqual(self.http.call_count, 0, "something was sent")
                self.assertIn("The address changed", str(form.errors))
                self.assertFalse(form.instance.api_key or form.instance.api_secret)
                self.assertIn("Leave blank to keep", str(form))
                self.assertEqual(self.row(), before)

    def test_a_key_that_cannot_be_read_is_not_used_either(self):
        with override_settings(SECRET_KEY="another-key-of-this-installation"):
            before = self.row()
            for make in (self.make_form, self.make_admin_form):
                form = make(api_url=NEW_URL)
                self.assertFalse(form.is_valid())
                self.assertEqual(self.http.call_count, 0)
                self.assertEqual(self.row(), before)

    def test_the_page_refuses_and_still_says_that_a_value_is_saved(self):
        before = self.row()
        url = reverse("biometric-device-edit", args=[self.device.pk])
        page = self.client_as("superuser").post(
            url, {**self.data, "api_url": NEW_URL}, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "The address changed")
        self.assertContains(page, "********")
        self.assertNotLeaked(page, "KEY-OLD", "SECRET-OLD", "TOKEN-OLD")
        self.assertEqual(self.http.call_count, 0)
        self.assertEqual(self.row(), before)

    def test_control_the_saved_address_is_used_with_the_saved_keys(self):
        for make in (self.make_form, self.make_admin_form):
            with self.subTest(form=make.__name__):
                self.http.reset_mock()
                form = make(name="Front door")
                self.assertTrue(form.is_valid(), form.errors)
                form.save()
                self.assertTrue(self.sent() == [(OLD_URL, "KEY-OLD", "SECRET-OLD")])
                device = BiometricDevices.objects.get(pk=self.device.pk)
                self.assertTrue(device.api_token == "TOKEN-NEW")
                self.assertTrue(device.api_expires.startswith("2030"))

    def test_control_a_new_address_with_new_keys(self):
        for make in (self.make_form, self.make_admin_form):
            with self.subTest(form=make.__name__):
                self.http.reset_mock()
                form = make(api_url=NEW_URL, api_key="K2", api_secret="S2")
                self.assertTrue(form.is_valid(), form.errors)
                self.assertTrue(self.sent() == [(NEW_URL, "K2", "S2")])

    def test_a_refused_sign_in_is_said_on_the_form(self):
        self.http.return_value = answer(status=401)
        form = self.make_form()
        self.assertFalse(form.is_valid())
        self.assertIn("Authentication failed", str(form.errors["api_url"]))

    def test_checking_a_record_sends_nothing(self):
        BiometricDevices.objects.get(pk=self.device.pk).clean()
        self.assertEqual(self.http.call_count, 0)


class SavedTokenTests(SignInCase):
    """The token of a sign-in belongs to the address and the keys it was made with."""

    def device_now(self):
        return BiometricDevices.objects.get(pk=self.device.pk)

    def test_another_type_with_a_new_address_has_no_token(self):
        for make in (self.make_form, self.make_admin_form):
            with self.subTest(form=make.__name__):
                BiometricDevices.objects.filter(pk=self.device.pk).update(
                    machine_type="anviz",
                    api_url=OLD_URL,
                    api_token="TOKEN-OLD",
                    is_scheduler=True,
                )
                form = make(
                    machine_type="etimeoffice",
                    api_url=NEW_URL,
                    bio_password="pw",
                    is_scheduler="on",
                )
                self.assertTrue(form.is_valid(), form.errors)
                form.save()
                device = self.device_now()
                self.assertEqual((device.api_url, device.is_scheduler), (NEW_URL, True))
                self.assertFalse(device.api_token or device.api_expires, "kept")
                views.anviz_biometric_attendance_scheduler(device.pk)
                self.assertEqual(self.http.call_count, 0)

    def test_every_writer_passes_the_rule(self):
        for name, value in (
            ("api_url", NEW_URL),
            ("anviz_request_id", "request-2"),
            ("api_key", "K2"),
            ("machine_type", "cosec"),
        ):
            for options in ({}, {"update_fields": [name]}):
                with self.subTest(field=name, **options):
                    BiometricDevices.objects.filter(pk=self.device.pk).update(
                        api_token="TOKEN-OLD", api_expires="2099-01-01"
                    )
                    device = self.device_now()
                    before = getattr(device, name)
                    setattr(device, name, value)
                    device.save(**options)
                    device = self.device_now()
                    self.assertFalse(device.api_token or device.api_expires, "kept")
                    setattr(device, name, before)
                    device.save()

    def test_a_new_sign_in_is_kept(self):
        for make in (self.make_form, self.make_admin_form):
            BiometricDevices.objects.filter(pk=self.device.pk).update(
                api_url=OLD_URL, api_token="TOKEN-OLD"
            )
            form = make(api_url=NEW_URL, api_key="K2", api_secret="S2")
            self.assertTrue(form.is_valid(), form.errors)
            form.save()
            self.assertTrue(self.device_now().api_token == "TOKEN-NEW")

    def test_control_an_unrelated_change_keeps_the_token(self):
        device = self.device_now()
        device.name, device.device_direction = "Front door", "in"
        device.save()
        with self.assertNumQueries(1):
            device.save(update_fields=["name"])
        self.assertTrue(self.device_now().api_token == "TOKEN-OLD")

    def fetch(self):
        """The tokens that a scheduled fetch sends for the list of punches."""
        BiometricDevices.objects.filter(pk=self.device.pk).update(is_scheduler=True)
        self.http.reset_mock()
        views.anviz_biometric_attendance_scheduler(self.device.pk)
        bodies = [call.kwargs["json"] for call in self.http.call_args_list]
        return [body["authorize"]["token"] for body in bodies if "authorize" in body]

    def test_control_a_scheduled_fetch_uses_the_saved_token(self):
        self.assertTrue(self.fetch() == ["TOKEN-OLD"])
        self.assertEqual(self.http.call_count, 1)

    def test_a_fetch_without_a_valid_token_signs_in_first(self):
        for values in (
            {"api_token": None, "api_expires": None},
            {"api_token": "", "api_expires": ""},
            {"api_token": "TOKEN-OLD", "api_expires": "2020-01-01T00:00:00+00:00"},
        ):
            BiometricDevices.objects.filter(pk=self.device.pk).update(**values)
            self.assertTrue(self.fetch() == ["TOKEN-NEW"])
            self.assertTrue(self.device_now().api_token == "TOKEN-NEW")

    def test_a_fetch_that_gets_no_token_stops(self):
        BiometricDevices.objects.filter(pk=self.device.pk).update(api_token=None)
        self.http.return_value = answer(body={"payload": {"message": "AUTH_ERROR"}})
        with self.assertRaisesMessage(DeviceConnectionError, "API credentials"):
            self.fetch()
        self.assertEqual(self.http.call_count, 1)
        page = self.client_as("superuser").post(
            reverse("biometric-device-fetch-logs", args=[self.device.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertLess(page.status_code, 400)


class DeviceAddressTests(SignInCase):
    def test_a_new_machine_address_does_not_get_the_saved_password(self):
        for kind, name in (
            ("zk", "zk_password"),
            ("cosec", "bio_password"),
            ("dahua", "bio_password"),
        ):
            with self.subTest(type=kind), mock.patch("zk.base.ZK.connect") as connect:
                BiometricDevices.objects.filter(pk=self.device.pk).update(
                    machine_type=kind,
                    machine_ip="10.0.0.5",
                    port=80,
                    bio_username="admin",
                    zk_password="4711",
                    bio_password="PASS-OLD",
                )
                form = self.make_form(
                    machine_type=kind,
                    machine_ip="10.0.0.9",
                    port=80,
                    bio_username="admin",
                )
                self.assertFalse(form.is_valid())
                self.assertFalse(getattr(form.instance, name))
                self.assertEqual((self.http.call_count, connect.call_count), (0, 0))


class OtherServiceTests(SecurityProofCase):
    """The same rule for the tokens of the mail and calendar connections."""

    def test_a_new_mail_endpoint_ends_the_saved_sign_in(self):
        with optional_outlook() as AzureApi:
            saved = AzureApi(pk=1, token={"access_token": "A"})
            for field, value, kept in (
                ("outlook_display_name", "B", True),
                ("outlook_api_endpoint", "https://other.example/v1", False),
                ("outlook_token_url", "https://other.example/token", False),
            ):
                api = AzureApi(pk=1, token={"access_token": "A"}, is_primary=True)
                setattr(api, field, value)
                api._state.adding = False
                with self.subTest(field=field), mock.patch.object(
                    AzureApi, "objects"
                ), mock.patch(
                    "horilla.encrypted_fields._saved_row", return_value=saved
                ), mock.patch(
                    "django.db.models.Model.save"
                ) as save:
                    api.save()
                    self.assertEqual(save.call_count, 1)
                    self.assertEqual(api.token, {"access_token": "A"} if kept else {})

    def test_a_new_token_address_asks_for_the_google_tokens_again(self):
        from horilla_meet.models import GoogleCredential

        page = admin.site._registry[GoogleCredential]
        self.assertEqual(page.secret_destinations, ("token_uri",))
