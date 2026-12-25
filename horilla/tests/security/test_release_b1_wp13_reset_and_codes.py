"""
The forgot-password page, one-time codes and the rules for a new password.

The forgot-password page gives one answer whether or not the account exists
and limits how often it can be asked. Sign-in codes come from the operating
system's random source and are limited too. A password is checked against the
configured validators wherever a person sets one.
"""

import random
from unittest import mock

from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse

from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser

LOCMEM_MAIL = "django.core.mail.backends.locmem.EmailBackend"
STRONG = "Quiet-harbour-91-lamp"


class HeldThread:
    """Stands in for threading.Thread: keeps the work and runs it when told."""

    held = []

    def __init__(self, target=None, args=(), kwargs=None, **_options):
        self.work = (target, args, kwargs or {})

    def start(self):
        self.held.append(self.work)

    @classmethod
    def run_all(cls):
        while cls.held:
            target, args, kwargs = cls.held.pop(0)
            target(*args, **kwargs)


class ThreadAtOnce(HeldThread):
    """Runs the work at start(), so a test sees its result after the request."""

    def start(self):
        target, args, kwargs = self.work
        target(*args, **kwargs)


def reset_mail_at_once():
    return mock.patch("base.views.threading.Thread", ThreadAtOnce)


@override_settings(EMAIL_BACKEND=LOCMEM_MAIL)
class ForgotPassword(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        mail.outbox.clear()
        patcher = reset_mail_at_once()
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_request_does_no_work_that_depends_on_the_account(self):
        from django.contrib.auth.tokens import PasswordResetTokenGenerator

        from base import views

        HeldThread.held.clear()
        self.addCleanup(HeldThread.held.clear)
        with mock.patch("base.views.threading.Thread", HeldThread), mock.patch.object(
            views, "find_reset_user", wraps=views.find_reset_user
        ) as find, mock.patch.object(
            PasswordResetTokenGenerator,
            "make_token",
            autospec=True,
            side_effect=PasswordResetTokenGenerator.make_token,
        ) as make_token:
            known = self.ask(self.colleague_user.username)
            unknown = self.ask("nobody-by-this-name")
            # Both answers are out; nothing was looked up, made or sent yet.
            self.assertEqual(known, unknown)
            self.assertEqual(len(HeldThread.held), 2)
            find.assert_not_called()
            make_token.assert_not_called()
            self.assertEqual(mail.outbox, [])

            with self.assertNoLogs("base.views", "ERROR"):
                HeldThread.run_all()
            self.assertEqual(find.call_count, 2)
            self.assertEqual(make_token.call_count, 1)
        self.assertEqual(
            [message.to for message in mail.outbox], [[self.colleague_user.email]]
        )

    def test_a_failure_while_sending_is_logged_and_does_not_reach_the_visitor(self):
        with mock.patch(
            "base.forms.PassWordResetForm.send_mail", side_effect=OSError("no route")
        ), self.assertLogs("base.views", "ERROR"):
            answer = self.ask(self.colleague_user.username)
        self.assertEqual(answer, self.ask("nobody-by-this-name"))

    def ask(self, identifier, **extra):
        response = Client(raise_request_exception=False).post(
            reverse("forgot-password"), {"email": identifier}, **extra
        )
        return (
            response.status_code,
            response.get("Location"),
            [str(message) for message in get_messages(response.wsgi_request)],
        )

    def test_the_answer_is_the_same_for_a_known_and_an_unknown_name(self):
        HorillaUser.objects.filter(pk=self.report_user.pk).update(email="")
        known = self.ask(self.colleague_user.username)
        self.assertEqual(self.ask("nobody-by-this-name"), known)
        self.assertEqual(self.ask("nobody@elsewhere.test"), known)
        self.assertEqual(self.ask(self.report_user.username), known)
        self.assertEqual(known[0], 302)
        self.assertEqual(known[1], reverse("reset-send-success"))
        for text in known[2]:
            self.assertNotIn("@", text)

    def test_the_owner_of_the_account_still_gets_the_link(self):
        self.ask(self.colleague_user.username)
        self.assertEqual(
            [message.to for message in mail.outbox], [[self.colleague_user.email]]
        )
        self.assertIn("/accounts/reset/", mail.outbox[0].body)

    def test_one_account_is_not_flooded_with_mail(self):
        from base import views

        answers = {
            str(self.ask(self.colleague_user.username, REMOTE_ADDR=f"10.2.0.{number}"))
            for number in range(1, views.RESET_ACCOUNT_LIMIT + 4)
        }
        self.assertEqual(len(mail.outbox), views.RESET_ACCOUNT_LIMIT)
        self.assertEqual(len(answers), 1, "the answer changed once the limit was hit")

    def test_one_address_cannot_ask_without_end(self):
        from base import views

        for number in range(views.RESET_ADDRESS_LIMIT):
            self.assertEqual(self.ask(f"name-{number}")[0], 302)
        self.assertEqual(self.ask(self.colleague_user.username)[0], 429)
        self.assertEqual(mail.outbox, [])
        # Somebody else is not affected.
        self.assertEqual(
            self.ask(self.colleague_user.username, REMOTE_ADDR="10.2.0.99")[0], 302
        )
        self.assertEqual(len(mail.outbox), 1)


class SignInCodes(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_a_code_does_not_come_from_the_predictable_generator(self):
        from base.methods import generate_otp

        refuse = mock.Mock(side_effect=AssertionError("predictable generator used"))
        with mock.patch.object(random, "randint", refuse), mock.patch.object(
            random, "randrange", refuse
        ), mock.patch.object(random, "random", refuse):
            codes = {generate_otp() for _number in range(50)}
        for code in codes:
            self.assertRegex(code, r"^[1-9]\d{5}$")
        self.assertGreater(len(codes), 40)

    @override_settings(TWO_FACTORS_AUTHENTICATION=True, EMAIL_BACKEND=LOCMEM_MAIL)
    def test_a_signed_in_person_cannot_have_codes_mailed_without_end(self):
        from base import views

        client = self.client_as("employee")
        with mock.patch("base.views.threading.Thread") as thread:
            for _number in range(views.OTP_SEND_LIMIT + 5):
                client.post(reverse("send-otp"))
        self.assertEqual(thread.call_count, views.OTP_SEND_LIMIT)

    @override_settings(TWO_FACTORS_AUTHENTICATION=True, EMAIL_BACKEND=LOCMEM_MAIL)
    def test_a_code_is_still_sent_and_accepted(self):
        client = self.client_as("employee")
        with mock.patch("base.views.threading.Thread") as thread:
            client.post(reverse("send-otp"))
        self.assertEqual(thread.call_count, 1)
        code = client.session["otp_code"]
        response = client.post(reverse("two-factor"), {"otp": code})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(client.session["otp_code_verified"])


class CountersNeedASharedCache(SimpleTestCase):
    LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    SHARED = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "cache_table",
        }
    }

    def warning(self):
        from horilla.rate_limit import per_process_cache_warning

        return per_process_cache_warning()

    @override_settings(IS_PRODUCTION=True, CACHES=LOCMEM)
    def test_production_with_a_cache_per_process_is_reported(self):
        self.assertIn("REDIS_URL", self.warning())

    @override_settings(IS_PRODUCTION=True, CACHES=LOCMEM)
    def test_the_report_goes_to_the_log_at_start_and_does_not_stop_the_start(self):
        from horilla.rate_limit import warn_about_per_process_cache

        with self.assertLogs("horilla.rate_limit", "WARNING") as logs:
            warn_about_per_process_cache()
        self.assertEqual(len(logs.records), 1)

    @override_settings(IS_PRODUCTION=True, CACHES=SHARED)
    def test_production_with_a_shared_cache_is_not_reported(self):
        self.assertIsNone(self.warning())

    @override_settings(IS_PRODUCTION=False, CACHES=LOCMEM)
    def test_a_development_installation_is_not_reported(self):
        self.assertIsNone(self.warning())

    def test_a_counter_is_one_number_for_every_caller(self):
        from horilla.rate_limit import within_limit

        cache.delete("wp13-test-counter")
        self.addCleanup(cache.delete, "wp13-test-counter")
        answers = [within_limit("wp13-test-counter", 3, 60) for _call in range(5)]
        self.assertEqual(answers, [True, True, True, False, False])


class PasswordRules(SecurityProofCase):
    def change(self, client, new):
        return client.post(
            reverse("change-password"),
            {"old_password": PASSWORD, "new_password": new, "confirm_password": new},
        )

    def test_the_change_form_refuses_what_the_validators_refuse(self):
        client = self.client_as("employee")
        for weak in ("x", "12345678", "password", "employee"):
            with self.subTest(password=weak):
                self.change(client, weak)
                self.employee_user.refresh_from_db()
                self.assertTrue(self.employee_user.check_password(PASSWORD))

    def test_the_change_form_says_why(self):
        response = self.change(self.client_as("employee"), "x")
        self.assertContains(response, "too short")

    def test_a_good_password_is_accepted_and_signs_in(self):
        client = self.client_as("employee")
        self.change(client, STRONG)
        self.employee_user.refresh_from_db()
        self.assertTrue(self.employee_user.check_password(STRONG))
        fresh = Client()
        response = fresh.post("/login/", {"username": "employee", "password": STRONG})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("login", response["Location"])
        self.assertIn("_auth_user_id", fresh.session)
