"""The address of links in outgoing mail comes from the configuration, not from the caller."""

from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import NoReverseMatch, reverse

from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_b1_wp13_reset_and_codes import (
    reset_mail_at_once,
)

ORIGINS = ["https://hr.example.test"]


@override_settings(
    ALLOWED_HOSTS=["*"],
    CSRF_TRUSTED_ORIGINS=ORIGINS,
    HORILLA_BASE_URL="",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ResetMail(SecurityProofCase):
    def _mail(self, **extra):
        mail.outbox.clear()
        cache.clear()  # the page limits requests per address and per account
        # The mail is made after the answer, in a thread; here it runs at once.
        with reset_mail_at_once():
            self.client.post(
                reverse("forgot-password"),
                {"email": self.colleague_user.username},
                **extra,
            )
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        return message.body + "".join(str(a[0]) for a in message.alternatives)

    def test_a_foreign_host_never_gets_into_the_mail(self):
        for host in (
            "elsewhere.test",
            "elsewhere.test:443",
            "hr.example.test.elsewhere.test",
        ):
            with self.subTest(host=host):
                body = self._mail(HTTP_HOST=host)
                self.assertNotIn("elsewhere.test", body)
                self.assertIn("https://hr.example.test/accounts/reset/", body)

    def test_the_real_address_still_works(self):
        body = self._mail(HTTP_HOST="hr.example.test")
        self.assertIn("https://hr.example.test/accounts/reset/", body)

    @override_settings(HORILLA_BASE_URL="https://people.example.test:8443")
    def test_the_configured_address_wins(self):
        body = self._mail(HTTP_HOST="hr.example.test")
        self.assertIn("https://people.example.test:8443/accounts/reset/", body)
        self.assertNotIn("hr.example.test", body)


@override_settings(
    ALLOWED_HOSTS=["*"], CSRF_TRUSTED_ORIGINS=ORIGINS, HORILLA_BASE_URL=""
)
class OtherMails(SecurityProofCase):
    """Every other mail that carries a link to Horilla."""

    def _request(self):
        request = RequestFactory().post("/", HTTP_HOST="elsewhere.test")
        request.user = self.hr_user
        return request

    def test_mail_threads(self):
        from employee.threading import InvitationMailSendThread
        from helpdesk.threading import (
            AddAssigneeThread,
            RemoveAssigneeThread,
            TicketSendThread,
        )
        from leave.threading import LeaveMailSendThread
        from payroll.threadings.mail import MailSendThread

        ticket = mock.MagicMock()
        threads = [
            LeaveMailSendThread(self._request(), None, "request"),
            MailSendThread(self._request(), {}, []),
            TicketSendThread(self._request(), ticket, "create"),
            AddAssigneeThread(self._request(), ticket, []),
            RemoveAssigneeThread(self._request(), ticket, []),
        ]
        for thread in threads:
            with self.subTest(thread=type(thread).__name__):
                self.assertEqual(
                    (thread.protocol, thread.host), ("https", "hr.example.test")
                )
        invitation = InvitationMailSendThread(self._request(), [])
        self.assertEqual(
            (invitation.host, invitation.is_secure), ("hr.example.test", True)
        )

    def test_employee_invitation(self):
        client = self.client_as("hr_manager")
        with mock.patch(
            "employee.views.send_employee_invitation", return_value=True
        ) as send:
            client.post(
                reverse("employee-send-invitation", args=[self.colleague.pk]),
                HTTP_HOST="elsewhere.test",
                **self.HTMX,
            )
        self.assertEqual(send.call_args.args[1:], ("hr.example.test", True))

    def test_survey_link(self):
        from surveys.views import _answer_url

        url = _answer_url(self._request(), mock.Mock(token="tok"))
        self.assertTrue(url.startswith("https://hr.example.test/"), url)


class BaseAddressRules(SimpleTestCase):
    def address(self, host=None, secure=False, **settings):
        from horilla.base_address import mail_base_address

        settings.setdefault("HORILLA_BASE_URL", "")
        settings.setdefault("CSRF_TRUSTED_ORIGINS", ["http://localhost:8000"])
        with override_settings(**settings):
            request = host and RequestFactory().get("/", HTTP_HOST=host, secure=secure)
            return mail_base_address(request or None).url

    def test_a_listed_host_is_used_with_its_port(self):
        self.assertEqual(
            self.address(
                "hr.example.test:8443", True, ALLOWED_HOSTS=["hr.example.test"]
            ),
            "https://hr.example.test:8443",
        )

    def test_the_trusted_origin_decides_between_http_and_https(self):
        self.assertEqual(
            self.address(
                "hr.example.test", ALLOWED_HOSTS=["*"], CSRF_TRUSTED_ORIGINS=ORIGINS
            ),
            "https://hr.example.test",
        )

    def test_a_configured_origin_decides_the_scheme_and_the_port(self):
        for hosts in (["hr.example.test"], [".example.test"], ["*"]):
            for host in ("hr.example.test:1337", "hr.example.test:80"):
                for secure in (False, True):
                    with self.subTest(hosts=hosts, host=host, secure=secure):
                        self.assertEqual(
                            self.address(
                                host,
                                secure,
                                ALLOWED_HOSTS=hosts,
                                CSRF_TRUSTED_ORIGINS=[
                                    "https://first.example.test",
                                    "https://hr.example.test:8443",
                                ],
                            ),
                            "https://hr.example.test:8443",
                        )

    def test_the_request_does_not_turn_an_http_origin_into_https(self):
        self.assertEqual(
            self.address(
                "hr.example.test",
                True,
                ALLOWED_HOSTS=["hr.example.test"],
                CSRF_TRUSTED_ORIGINS=["http://hr.example.test"],
            ),
            "http://hr.example.test",
        )

    def test_two_origins_with_the_same_name(self):
        origins = ["https://hr.example.test:8443", "https://hr.example.test:9443"]
        for host, expected in (
            ("hr.example.test:8443", origins[0]),
            ("hr.example.test:9443", origins[1]),
            ("hr.example.test:1337", origins[0]),
            ("hr.example.test", origins[0]),
        ):
            with self.subTest(host=host):
                self.assertEqual(
                    self.address(
                        host,
                        ALLOWED_HOSTS=["hr.example.test"],
                        CSRF_TRUSTED_ORIGINS=origins,
                    ),
                    expected,
                )

    def test_https_wins_when_both_schemes_are_configured(self):
        for secure in (False, True):
            self.assertEqual(
                self.address(
                    "hr.example.test",
                    secure,
                    ALLOWED_HOSTS=["hr.example.test"],
                    CSRF_TRUSTED_ORIGINS=["http://hr.example.test", *ORIGINS],
                ),
                "https://hr.example.test",
            )

    def test_an_ipv6_address(self):
        hosts = ["[2001:db8::5]"]
        for host in ("[2001:db8::5]:1337", "[2001:db8::5]", "[2001:db8::5]:8443"):
            with self.subTest(host=host):
                self.assertEqual(
                    self.address(
                        host,
                        ALLOWED_HOSTS=hosts,
                        CSRF_TRUSTED_ORIGINS=["https://[2001:db8::5]:8443"],
                    ),
                    "https://[2001:db8::5]:8443",
                )
        self.assertEqual(
            self.address("[2001:db8::5]:8000", ALLOWED_HOSTS=hosts),
            "http://[2001:db8::5]:8000",
        )

    def test_a_name_that_is_only_in_allowed_hosts_keeps_the_port(self):
        # A plain installation without a proxy, opened as http://10.0.0.5:8000.
        for origins in (["http://localhost:8000"], ORIGINS):
            with self.subTest(origins=origins):
                self.assertEqual(
                    self.address(
                        "10.0.0.5:8000",
                        ALLOWED_HOSTS=["10.0.0.5", "hr.example.test"],
                        CSRF_TRUSTED_ORIGINS=origins,
                    ),
                    "http://10.0.0.5:8000",
                )

    def test_a_subdomain_pattern_comes_after_an_exact_origin(self):
        self.assertEqual(
            self.address(
                "any.example.test",
                ALLOWED_HOSTS=[".example.test"],
                CSRF_TRUSTED_ORIGINS=ORIGINS,
            ),
            "https://hr.example.test",
        )
        self.assertEqual(
            self.address("any.example.test", ALLOWED_HOSTS=[".example.test"]),
            "http://any.example.test",
        )

    def test_a_wildcard_origin_is_not_an_address(self):
        self.assertEqual(
            self.address(
                "elsewhere.test",
                ALLOWED_HOSTS=["*"],
                CSRF_TRUSTED_ORIGINS=["https://*.example.test", *ORIGINS],
            ),
            "https://hr.example.test",
        )

    def test_a_local_name_does_not_replace_the_public_address(self):
        # localhost is on the list for the container health check.
        self.assertEqual(
            self.address(
                "localhost:9",
                ALLOWED_HOSTS=["hr.example.test", "localhost"],
                CSRF_TRUSTED_ORIGINS=ORIGINS,
            ),
            "https://hr.example.test",
        )

    def test_local_development_uses_the_address_in_the_browser(self):
        for host in ("localhost:8000", "127.0.0.1:9000", "[::1]:8000"):
            with self.subTest(host=host):
                self.assertEqual(
                    self.address(
                        host, ALLOWED_HOSTS=["localhost", "127.0.0.1", "[::1]"]
                    ),
                    f"http://{host}",
                )

    def test_without_any_configured_address_the_caller_is_still_not_believed(self):
        with self.assertLogs("horilla.base_address", "WARNING"):
            self.assertEqual(
                self.address("elsewhere.test", ALLOWED_HOSTS=["*"]),
                "http://localhost:8000",
            )

    def test_without_a_request(self):
        self.assertEqual(
            self.address(ALLOWED_HOSTS=["*"], CSRF_TRUSTED_ORIGINS=ORIGINS),
            "https://hr.example.test",
        )


class SecondResetPage(SecurityProofCase):
    def test_only_the_routes_in_use_are_mounted(self):
        for path in (
            "password_reset/",
            "password_reset/done/",
            "password_change/",
            "password_change/done/",
            "logout/",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    self.client_as("employee").get(f"/accounts/{path}").status_code, 404
                )
        for name in ("password_reset", "password_reset_done"):
            with self.assertRaises(NoReverseMatch):
                reverse(name)

    def test_the_link_in_the_mail_still_opens(self):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        user = self.colleague_user
        url = reverse(
            "password_reset_confirm",
            kwargs={
                "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": default_token_generator.make_token(user),
            },
        )
        page = self.client.get(url, follow=True)
        self.assertEqual(page.status_code, 200)
        self.assertTemplateUsed(page, "reset_password.html")
        self.assertEqual(reverse("password_reset_complete"), "/accounts/reset/done/")
        self.assertEqual(reverse("login"), "/login/")
        self.assertEqual(reverse("logout"), "/logout/")
