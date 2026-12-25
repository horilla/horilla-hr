"""
Rate limits count per client address, and the address comes from one place.

The address of a client is the connection's own address unless the connection
comes from a reverse proxy listed in HORILLA_TRUSTED_PROXIES. A forwarding
header from anybody else is not believed, and the log says so once.
"""

import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from horilla import client_ip as client_ip_module
from horilla.client_ip import client_ip
from horilla.testkit import make_company, make_employee, make_user

LOGIN_URL = "/api/v1/auth/login/"
PROXY = "10.9.8.7"


class ApiLimitAddress(TestCase):
    RATE = "3/min"

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        original = SimpleRateThrottle.THROTTLE_RATES
        SimpleRateThrottle.THROTTLE_RATES = {**original, "login": self.RATE}
        self.addCleanup(setattr, SimpleRateThrottle, "THROTTLE_RATES", original)
        user = make_user("limit_user", password="secret-for-limit-1")
        make_employee(
            company=make_company("Limit Co"), email="limit@test.horilla", user=user
        )

    def login(self, **extra):
        return (
            APIClient()
            .post(
                LOGIN_URL,
                {"username": "limit_user", "password": "secret-for-limit-1"},
                format="json",
                **extra,
            )
            .status_code
        )

    def test_a_new_forwarding_header_on_each_call_does_not_reset_the_limit(self):
        answers = [
            self.login(HTTP_X_FORWARDED_FOR=f"203.0.113.{number}")
            for number in range(1, 7)
        ]
        self.assertEqual(answers, [200, 200, 200, 429, 429, 429])

    @override_settings(HORILLA_TRUSTED_PROXIES=[PROXY])
    def test_clients_behind_a_listed_proxy_are_counted_one_by_one(self):
        def behind_proxy(address):
            return self.login(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR=address)

        self.assertEqual(
            [behind_proxy("203.0.113.1") for _call in range(4)], [200, 200, 200, 429]
        )
        self.assertEqual(behind_proxy("203.0.113.2"), 200)

    @override_settings(HORILLA_TRUSTED_PROXIES=[PROXY])
    def test_what_a_client_wrote_in_front_of_the_proxy_entry_is_not_used(self):
        answers = [
            self.login(
                REMOTE_ADDR=PROXY,
                HTTP_X_FORWARDED_FOR=f"198.51.100.{number}, 203.0.113.1",
            )
            for number in range(1, 5)
        ]
        self.assertEqual(answers, [200, 200, 200, 429])

    def test_every_default_limit_reads_the_address_the_same_way(self):
        from rest_framework.settings import api_settings

        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="203.0.113.50")
        for throttle in api_settings.DEFAULT_THROTTLE_CLASSES:
            with self.subTest(throttle=throttle.__name__):
                self.assertEqual(throttle().get_ident(request), "127.0.0.1")


class SurveyLinkLimitAddress(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def probe(self, **extra):
        return self.client.get("/surveys/s/not-a-real-token/", **extra).status_code

    def test_a_new_forwarding_header_on_each_call_does_not_reset_the_limit(self):
        from surveys import public

        for number in range(public.TOKEN_PROBE_LIMIT):
            self.assertEqual(
                self.probe(HTTP_X_FORWARDED_FOR=f"203.0.113.{number}"), 404
            )
        self.assertEqual(self.probe(HTTP_X_FORWARDED_FOR="203.0.113.250"), 429)

    @override_settings(HORILLA_TRUSTED_PROXIES=[PROXY])
    def test_another_client_behind_a_listed_proxy_is_not_limited(self):
        from surveys import public

        for _number in range(public.TOKEN_PROBE_LIMIT + 1):
            self.probe(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR="203.0.113.1")
        self.assertEqual(
            self.probe(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR="203.0.113.1"), 429
        )
        self.assertEqual(
            self.probe(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR="203.0.113.2"), 404
        )


class UnlistedProxyWarning(SimpleTestCase):
    LOGGER = "horilla.client_ip"

    def setUp(self):
        client_ip_module._warned.clear()
        self.addCleanup(client_ip_module._warned.clear)

    def request(self, **meta):
        return RequestFactory().get("/", **meta)

    def test_a_forwarding_header_from_an_unlisted_address_is_reported_once(self):
        request = self.request(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR="203.0.113.1")
        with self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.assertEqual(client_ip(request), PROXY)
            client_ip(request)
        self.assertEqual(len(logs.records), 1)
        text = logs.records[0].getMessage()
        self.assertIn(PROXY, text)
        self.assertIn("HORILLA_TRUSTED_PROXIES", text)
        # The header is written by the sender: it is not copied into the log.
        self.assertNotIn("203.0.113.1", text)

    def test_many_senders_do_not_fill_the_log(self):
        with self.assertLogs(self.LOGGER, "WARNING") as logs:
            for number in range(1, 60):
                client_ip(
                    self.request(
                        REMOTE_ADDR=f"10.1.1.{number}",
                        HTTP_X_FORWARDED_FOR="203.0.113.1",
                    )
                )
        self.assertLessEqual(len(logs.records), client_ip_module.WARN_ADDRESSES)

    @override_settings(HORILLA_TRUSTED_PROXIES=[PROXY])
    def test_a_listed_proxy_is_believed_and_not_reported(self):
        request = self.request(REMOTE_ADDR=PROXY, HTTP_X_FORWARDED_FOR="203.0.113.1")
        with self.assertNoLogs(self.LOGGER, "WARNING"):
            self.assertEqual(client_ip(request), "203.0.113.1")

    def test_a_direct_request_without_the_header_is_not_reported(self):
        with self.assertNoLogs(self.LOGGER, "WARNING"):
            self.assertEqual(client_ip(self.request(REMOTE_ADDR=PROXY)), PROXY)


class ShippedConfiguration(SimpleTestCase):
    ROOT = Path(settings.BASE_DIR)

    def test_the_proxy_limits_sign_in_on_every_api_prefix(self):
        text = (self.ROOT / "docker" / "nginx.conf").read_text(encoding="utf-8")
        pattern = re.search(r"location ~ (\S+) \{\s*limit_req zone=horilla_login", text)
        self.assertIsNotNone(pattern, "no rate-limited sign-in location")
        for path in (
            "/login/",
            "/login",
            "/api/auth/login/",
            "/api/v1/auth/login/",
            "/api/v1/auth/login",
        ):
            with self.subTest(path=path):
                self.assertRegex(path, pattern.group(1))
        for path in ("/api/v1/auth/refresh/", "/employee/login/", "/api/v9/x/login/"):
            with self.subTest(path=path):
                self.assertNotRegex(path, pattern.group(1))

    def test_the_setting_is_explained_where_an_administrator_looks(self):
        for name in ("docker/README.md", ".env.dist"):
            with self.subTest(file=name):
                text = (self.ROOT / name).read_text(encoding="utf-8")
                self.assertIn("HORILLA_TRUSTED_PROXIES", text)
                self.assertIn("lock", text.lower())


class ReplacedAddressRule(TestCase):
    """A hosting platform may replace horilla.client_ip.client_ip at start.
    Every limit then has to use the replacement."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch(
            "horilla.client_ip.client_ip",
            side_effect=lambda request: request.META.get("HTTP_X_REAL_IP"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_api_limits_use_it(self):
        from horilla_api import throttling

        request = RequestFactory().get("/", HTTP_X_REAL_IP="203.0.113.7")
        for throttle in (
            throttling.AnonRateThrottle,
            throttling.UserRateThrottle,
            throttling.ScopedRateThrottle,
        ):
            self.assertEqual(throttle().get_ident(request), "203.0.113.7")

    def test_the_survey_link_limit_uses_it(self):
        from surveys import public

        request = RequestFactory().get("/", HTTP_X_REAL_IP="203.0.113.7")
        with mock.patch.object(public, "cache") as used:
            used.get.return_value = 0
            public.find_invitation(request, "unknown-token")
        self.assertIn("203.0.113.7", str(used.mock_calls))

    def test_the_forgot_password_limit_uses_it(self):
        with mock.patch("base.views.within_limit", return_value=False) as limit:
            self.client.post(
                "/forgot-password/",
                {"email": "nobody"},
                HTTP_X_REAL_IP="203.0.113.7",
            )
        if limit.called:  # the page asks for a mail server first
            self.assertIn("203.0.113.7", limit.call_args.args[0])
        else:
            self.fail("the limit was not asked")
