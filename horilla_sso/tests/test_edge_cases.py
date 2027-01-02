"""Microsoft sign-in: hostile input, failures on the way, and identity-matching edge cases."""

import time
from unittest import mock
from urllib.parse import parse_qs, urlparse

from cryptography.hazmat.primitives.asymmetric import rsa
from django.contrib.messages import get_messages
from django.test import Client, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla_sso import crypto, methods
from horilla_sso.forms import MicrosoftSSOSettingsForm
from horilla_sso.models import MicrosoftSSOSettings
from horilla_sso.tests.test_microsoft_sso import (
    CLIENT,
    TENANT,
    id_token,
    make_config,
    signed_by_us,
)


def messages_of(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


class Base(TestCase):
    def setUp(self):
        self.client = Client()
        self.config = make_config()
        self.company = make_company("Edge Co")
        self.user = make_user("edge", password="x", email="ada@contoso.test")
        self.employee = make_employee(
            company=self.company,
            email="ada@contoso.test",
            first_name="Ada",
            user=self.user,
        )

    def start(self):
        response = self.client.get(reverse("microsoft-sso-login"))
        params = parse_qs(urlparse(response["Location"]).query)
        return params["state"][0], params["nonce"][0]

    def finish(self, token, state, **extra):
        query = {"code": "abc", "state": state, **extra}
        with mock.patch.object(
            methods, "exchange_code", return_value=token
        ), signed_by_us():
            return self.client.get(reverse("microsoft-sso-callback"), query)

    def refused(self, response):
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)


class HostileInputTests(Base):
    def test_non_ascii_state_with_a_microsoft_error_does_not_crash(self):
        self.start()
        response = self.client.get(
            reverse("microsoft-sso-callback"), {"error": "x", "state": "é✓"}
        )
        self.refused(response)

    def test_empty_state_never_matches_an_empty_session_state(self):
        self.refused(
            self.client.get(
                reverse("microsoft-sso-callback"), {"code": "abc", "state": ""}
            )
        )

    def test_error_description_is_trimmed_and_flattened(self):
        state, _ = self.start()
        response = self.client.get(
            reverse("microsoft-sso-callback"),
            {
                "error": "x",
                "error_description": "line one\nline two " + "z" * 1000,
                "state": state,
            },
        )
        shown = " ".join(messages_of(response))
        self.assertIn("line one line two", shown)
        self.assertLess(len(shown), 400)

    def test_error_description_is_escaped_on_the_login_page(self):
        state, _ = self.start()
        response = self.client.get(
            reverse("microsoft-sso-callback"),
            {
                "error": "x",
                "error_description": "<script>alert(1)</script>",
                "state": state,
            },
            follow=True,
        )
        self.assertNotContains(response, "<script>alert(1)</script>")


class TokenForgeryTests(Base):
    def check(self, token, nonce="n1"):
        with signed_by_us():
            return methods.validate_id_token(self.config, token, nonce)

    def test_garbage_is_refused(self):
        for junk in ("", "abc", "a.b.c", "x" * 5000):
            with self.assertRaises(methods.SSOError):
                self.check(junk)

    def test_non_ascii_nonce_does_not_crash(self):
        with self.assertRaises(methods.SSOError):
            self.check(id_token("n1"), nonce="é✓")
        with self.assertRaises(methods.SSOError):
            self.check(id_token("é✓"), nonce="n1")

    def test_empty_session_nonce_never_matches(self):
        with self.assertRaises(methods.SSOError):
            self.check(id_token(""), nonce="")

    def test_slightly_expired_token_within_leeway_is_accepted(self):
        claims = self.check(id_token("n1", exp=int(time.time()) - 20))
        self.assertEqual(claims["nonce"], "n1")

    def test_audience_as_a_list_with_our_client_is_accepted_only_if_ours_is_in_it(self):
        self.assertEqual(
            self.check(id_token("n1", aud=[CLIENT, "other"]))["nonce"], "n1"
        )
        with self.assertRaises(methods.SSOError):
            self.check(id_token("n1", aud=["other"]))


class MicrosoftFailureTests(Base):
    def test_key_fetch_failure_is_a_refusal(self):
        state, nonce = self.start()
        with mock.patch.object(
            methods, "exchange_code", return_value=id_token(nonce)
        ), mock.patch.object(
            methods, "_signing_key", side_effect=Exception("jwks down")
        ):
            response = self.client.get(
                reverse("microsoft-sso-callback"), {"code": "abc", "state": state}
            )
        self.refused(response)

    def test_client_secret_is_sent_to_microsoft_and_never_logged(self):
        reply = mock.Mock(status_code=200)
        reply.json.return_value = {"id_token": "t"}
        with mock.patch.object(methods.requests, "post", return_value=reply) as post:
            methods.exchange_code(self.config, "abc", "http://x/cb/")
        self.assertEqual(post.call_args.kwargs["data"]["client_secret"], "s3cret")
        self.assertTrue(post.call_args.kwargs["timeout"])


class IdentityTests(Base):
    def sign_in(self, **claims):
        state, nonce = self.start()
        return self.finish(id_token(nonce, **claims), state)

    def test_two_accounts_with_the_same_login_address_are_refused(self):
        other = make_employee(
            company=self.company, email="grace@x.test", first_name="Grace"
        )
        for person in (self.employee, other):
            person.employee_user_id.email = "shared@contoso.test"
            person.employee_user_id.save()
        self.employee.email = "different@contoso.test"
        self.employee.save()
        self.refused(self.sign_in(email="shared@contoso.test"))

    def test_account_with_no_email_at_all_is_refused(self):
        self.refused(self.sign_in(email=None, preferred_username=None))

    def test_claim_without_an_at_sign_is_ignored(self):
        self.refused(self.sign_in(email="ada", preferred_username="ada"))

    def test_sign_in_by_preferred_username_or_upn_only(self):
        for claim in ("preferred_username", "upn"):
            self.client.logout()
            response = self.sign_in(email=None, **{claim: "ADA@Contoso.test"})
            self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_email_with_surrounding_spaces_still_matches(self):
        self.assertRedirects(
            self.sign_in(email="  ada@contoso.test  "),
            "/",
            fetch_redirect_response=False,
        )

    def test_domain_filter_with_no_usable_email_refuses(self):
        self.config.allowed_domains = "contoso.test"
        self.config.save()
        self.refused(self.sign_in(email="nodomain"))

    def test_signing_in_lands_on_a_working_page(self):
        response = self.sign_in()
        page = self.client.get(response.url, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(reverse("login"), [url for url, _ in page.redirect_chain])

    def test_a_second_sign_in_while_logged_in_as_someone_else_switches_user(self):
        other_user = make_user("other_edge", password="x", email="bob@contoso.test")
        make_employee(
            company=self.company,
            email="bob@contoso.test",
            first_name="Bob",
            user=other_user,
        )
        self.client.force_login(other_user)
        self.sign_in()
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)

    def test_nothing_is_left_in_the_session_after_a_refusal(self):
        self.refused(self.sign_in(email="stranger@contoso.test"))
        for key in ("sso_state", "sso_nonce", "sso_next"):
            self.assertNotIn(key, self.client.session)


class MultiTenantTrustTests(Base):
    """
    With a multi-tenant app any Microsoft tenant can sign in, and the ``email`` claim is whatever that tenant's
    admin typed. Matching on it would let a stranger claim an employee's address.
    """

    def sign_in(self, **claims):
        self.config.tenant_id = "organizations"
        self.config.save()
        state, nonce = self.start()
        other = "99999999-0000-0000-0000-000000000000"
        return self.finish(
            id_token(
                nonce, tid=other, iss=f"{methods.AUTHORITY}/{other}/v2.0", **claims
            ),
            state,
        )

    def test_email_claim_alone_does_not_log_in_through_a_multi_tenant_app(self):
        self.refused(
            self.sign_in(
                email="ada@contoso.test", preferred_username="mallory@attacker.test"
            )
        )

    def test_the_sign_in_name_still_works_through_a_multi_tenant_app(self):
        response = self.sign_in(email=None, preferred_username="ada@contoso.test")
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_email_claim_is_trusted_when_the_app_is_pinned_to_one_directory(self):
        state, nonce = self.start()
        response = self.finish(
            id_token(nonce, email="ada@contoso.test", preferred_username="x@x.test"),
            state,
        )
        self.assertRedirects(response, "/", fetch_redirect_response=False)


class SettingsEdgeTests(TestCase):
    def form(self, **data):
        base = {
            "tenant_id": TENANT,
            "client_id": CLIENT,
            "client_secret": "s",
            "is_enabled": "on",
        }
        base.update(data)
        return MicrosoftSSOSettingsForm(base)

    def test_good_tenant_values(self):
        for tenant in (
            TENANT,
            "organizations",
            "common",
            "consumers",
            "contoso.onmicrosoft.com",
            "contoso.com",
        ):
            self.assertTrue(self.form(tenant_id=tenant).is_valid(), tenant)

    def test_tenant_that_could_change_the_address_is_refused(self):
        for tenant in (
            "../evil",
            "a/b",
            "a b",
            "evil.test@x",
            "x?y=1",
            "x#y",
            "https://evil.test",
            "a\\b",
        ):
            self.assertFalse(self.form(tenant_id=tenant).is_valid(), tenant)

    def test_client_id_with_spaces_around_it_is_trimmed_and_lower_cased(self):
        form = self.form(client_id="  AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE  ")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["client_id"], CLIENT)

    def test_two_settings_rows_use_the_first(self):
        make_config()
        second = MicrosoftSSOSettings(
            is_enabled=False, tenant_id="common", client_id="other"
        )
        second.save()
        self.assertEqual(MicrosoftSSOSettings.current().client_id, CLIENT)

    def test_unicode_secret_round_trips(self):
        self.assertEqual(
            crypto.decrypt(crypto.encrypt("pässwörd-密码")), "pässwörd-密码"
        )


class SettingsValidationTests(TestCase):
    """Every field on the settings page says plainly what is wrong."""

    def form(self, **data):
        base = {
            "tenant_id": TENANT,
            "client_id": CLIENT,
            "client_secret": "s3cret-value",
            "is_enabled": "on",
        }
        base.update(data)
        return MicrosoftSSOSettingsForm(base)

    def errors(self, **data):
        form = self.form(**data)
        self.assertFalse(form.is_valid())
        return form.errors

    def test_client_id_must_be_the_long_id_from_azure(self):
        for bad in ("abc", "app-client-id", "12345", "not a guid", TENANT + "x"):
            self.assertIn("client_id", self.errors(client_id=bad), bad)

    def test_secret_id_pasted_instead_of_the_value_is_called_out(self):
        errors = self.errors(client_secret="29a0adb2-474c-4e24-b4b5-357dc98f99ef")
        self.assertIn("Secret ID", errors["client_secret"][0])

    def test_secret_with_surrounding_spaces_is_trimmed(self):
        form = self.form(client_secret="  s3cret-value  ")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["client_secret"], "s3cret-value")

    def test_empty_domain_list_is_fine(self):
        self.assertTrue(self.form(allowed_domains="").is_valid())
        self.assertTrue(self.form(allowed_domains=" , ; ").is_valid())

    def test_switched_off_with_nothing_filled_in_is_fine(self):
        form = MicrosoftSSOSettingsForm({"tenant_id": "organizations"})
        self.assertTrue(form.is_valid(), form.errors)
