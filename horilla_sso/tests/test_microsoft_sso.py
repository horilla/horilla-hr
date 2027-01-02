"""Microsoft sign-in: the token checks, the employee match, the callback and the settings page."""

import time
from unittest import mock
from urllib.parse import parse_qs, urlparse

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.messages import get_messages
from django.test import Client, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla_sso import crypto, methods
from horilla_sso.models import MicrosoftSSOSettings, SSOLoginSettings

TENANT = "11111111-2222-3333-4444-555555555555"
CLIENT = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_config(**overrides):
    config = MicrosoftSSOSettings(
        is_enabled=True,
        tenant_id=TENANT,
        client_id=CLIENT,
        allowed_domains="",
        **overrides,
    )
    config.client_secret = "s3cret"
    config.save()
    return config


def id_token(nonce, **claims):
    body = {
        "aud": CLIENT,
        "iss": f"{methods.AUTHORITY}/{TENANT}/v2.0",
        "tid": TENANT,
        "exp": int(time.time()) + 600,
        "nonce": nonce,
        "email": "ada@contoso.test",
    }
    body.update(claims)
    return jwt.encode(body, KEY, algorithm="RS256")


def signed_by_us():
    return mock.patch.object(methods, "_signing_key", return_value=KEY.public_key())


class TokenTests(TestCase):
    def setUp(self):
        self.config = make_config()

    def check(self, token, nonce="n1"):
        with signed_by_us():
            return methods.validate_id_token(self.config, token, nonce)

    def test_valid_token_gives_claims(self):
        self.assertEqual(self.check(id_token("n1"))["email"], "ada@contoso.test")

    def test_other_directory_rejected_for_a_single_tenant_app(self):
        other = "99999999-2222-3333-4444-555555555555"
        with self.assertRaises(methods.SSOError):
            self.check(
                id_token("n1", tid=other, iss=f"{methods.AUTHORITY}/{other}/v2.0")
            )

    def test_issuer_must_match_the_token_tenant(self):
        with self.assertRaises(methods.SSOError):
            self.check(id_token("n1", iss="https://evil.test/x/v2.0"))

    def test_organizations_app_accepts_any_directory(self):
        self.config.tenant_id = "organizations"
        other = "99999999-2222-3333-4444-555555555555"
        claims = self.check(
            id_token("n1", tid=other, iss=f"{methods.AUTHORITY}/{other}/v2.0")
        )
        self.assertEqual(claims["tid"], other)


class EmployeeMatchTests(TestCase):
    def setUp(self):
        self.company = make_company("Match Co")
        self.employee = make_employee(
            company=self.company, email="ada@contoso.test", first_name="Ada"
        )

    def test_domain_filter(self):
        config = make_config()
        config.allowed_domains = "contoso.test, @fabrikam.test"
        self.assertTrue(methods.domain_allowed(config, {"email": "a@fabrikam.test"}))
        self.assertFalse(methods.domain_allowed(config, {"email": "a@evil.test"}))
        config.allowed_domains = ""
        self.assertTrue(methods.domain_allowed(config, {"email": "a@evil.test"}))


class CallbackTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.config = make_config()
        self.company = make_company("Sso Co")
        self.user = make_user("ada", password="x", email="ada@contoso.test")
        self.employee = make_employee(
            company=self.company,
            email="ada@contoso.test",
            first_name="Ada",
            user=self.user,
        )

    def start(self, **query):
        response = self.client.get(reverse("microsoft-sso-login"), query)
        self.assertEqual(response.status_code, 302)
        params = parse_qs(urlparse(response["Location"]).query)
        return params["state"][0], params["nonce"][0]

    def finish(self, token, state, code="abc"):
        with mock.patch.object(
            methods, "exchange_code", return_value=token
        ), signed_by_us():
            return self.client.get(
                reverse("microsoft-sso-callback"), {"code": code, "state": state}
            )

    def test_success_logs_in_and_lands_on_next(self):
        state, nonce = self.start(next="/employee/")
        response = self.finish(id_token(nonce), state)
        self.assertRedirects(response, "/employee/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def assert_refused(self, response):
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_disallowed_domain_refused(self):
        self.config.allowed_domains = "fabrikam.test"
        self.config.save()
        state, nonce = self.start()
        self.assert_refused(self.finish(id_token(nonce), state))


class LoginPageTests(TestCase):
    def test_no_button_without_configuration(self):
        page = Client().get(reverse("login"))
        self.assertNotContains(page, reverse("microsoft-sso-login"))

    def test_button_shown_when_ready(self):
        make_config()
        page = Client().get(reverse("login"))
        self.assertContains(page, reverse("microsoft-sso-login"))
        self.assertNotContains(page, "showPasswordLogin")


class SettingsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.company = make_company("Settings Co")
        self.admin = make_user("root", password="x", is_superuser=True)
        make_employee(company=self.company, email="root@x.test", user=self.admin)

    def post(self, **data):
        self.client.force_login(self.admin)
        payload = {
            "tenant_id": TENANT,
            "client_id": CLIENT,
            "client_secret": "s3cret",
            "is_enabled": "on",
        }
        payload.update(data)
        return self.client.post(reverse("microsoft-sso-settings"), payload)

    def test_saving_stores_the_secret_encrypted_and_never_shows_it_again(self):
        self.post()
        config = MicrosoftSSOSettings.current()
        self.assertEqual(config.client_secret, "s3cret")
        self.assertNotIn("s3cret", config.client_secret_encrypted)
        page = self.client.get(reverse("microsoft-sso-settings"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="client_secret"')
        self.assertNotContains(page, "s3cret")
        self.assertContains(page, reverse("microsoft-sso-callback"))
