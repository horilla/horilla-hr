"""The directory and mail connectors check who they talk to."""

import importlib
import ssl
import sys
from types import SimpleNamespace
from unittest import mock

from django.contrib.messages.storage.fallback import FallbackStorage
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from base.models import IntegrationApps
from employee.models import Employee
from horilla.backends import ZimbraBackend
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_c_devices_sign_in import optional_outlook
from horilla_ldap.models import LDAPSettings

OTHER_SITE = "https://elsewhere.example/page"


class MailServerTests(SimpleTestCase):
    def opened(self, **options):
        connection = mock.Mock()
        backend = ZimbraBackend(
            host="mail.example", port=587, username="u", password="p", **options
        )
        backend_class = mock.Mock(return_value=connection)
        with mock.patch.object(
            ZimbraBackend, "connection_class", backend_class, create=True
        ):
            self.assertTrue(backend.open())
        return backend_class, connection

    def assertChecks(self, context, checked=True):
        self.assertEqual(context.check_hostname, checked)
        self.assertEqual(
            context.verify_mode, ssl.CERT_REQUIRED if checked else ssl.CERT_NONE
        )

    def test_starttls_checks_the_certificate(self):
        _class, connection = self.opened(use_tls=True)
        self.assertChecks(connection.starttls.call_args.kwargs["context"])

    def test_a_connection_with_tls_from_the_start_checks_it_too(self):
        backend_class, _connection = self.opened(use_ssl=True)
        self.assertChecks(backend_class.call_args.kwargs["context"])

    @override_settings(ZIMBRA_VERIFY_TLS=False)
    def test_the_setting_ends_the_check(self):
        _class, connection = self.opened(use_tls=True)
        self.assertChecks(connection.starttls.call_args.kwargs["context"], False)


class DirectoryTests(SecurityProofCase):
    def run_command(self, path, fakes, address):
        LDAPSettings.objects.all().delete()
        LDAPSettings.objects.create(
            ldap_server=address,
            bind_dn="cn=admin,dc=x",
            bind_password="p",
            base_dn="dc=x",
        )
        with mock.patch.dict(sys.modules, fakes):
            sys.modules.pop(path, None)
            importlib.import_module(path).Command().handle()
        sys.modules.pop(path, None)

    def with_ldap3(self, command, address):
        ldap3 = mock.MagicMock()
        ldap3.Connection.return_value.entries = []
        errors = SimpleNamespace(
            LDAPException=type("LDAPException", (Exception,), {}),
        )
        self.run_command(
            f"horilla_ldap.management.commands.{command}",
            {
                "ldap3": ldap3,
                "ldap3.core": mock.Mock(),
                "ldap3.core.exceptions": errors,
            },
            address,
        )
        return ldap3

    def test_the_certificate_of_the_directory_is_checked(self):
        for command in ("import_ldap_users", "import_users_to_ldap"):
            with self.subTest(command=command):
                tls = self.with_ldap3(command, "ldaps://dir.example").Tls
                self.assertEqual(tls.call_args.kwargs["validate"], ssl.CERT_REQUIRED)
                with override_settings(
                    LDAP_VERIFY_TLS=False, LDAP_CA_CERT_FILE="/etc/ca.pem"
                ):
                    tls = self.with_ldap3(command, "LDAPS://dir.example").Tls
                self.assertEqual(
                    tls.call_args.kwargs,
                    {"validate": ssl.CERT_NONE, "ca_certs_file": "/etc/ca.pem"},
                )
                # an unencrypted address keeps working as before
                ldap3 = self.with_ldap3(command, "ldap://dir.example")
                self.assertFalse(ldap3.Tls.called)
                self.assertTrue(ldap3.Connection.called)

    def test_the_older_command_checks_it_too(self):
        ldap = mock.MagicMock()
        ldap.LDAPError = type("LDAPError", (Exception,), {})
        connection = ldap.initialize.return_value
        connection.search_s.return_value = []
        path = "employee.management.commands.import_ldap_users_legacy"
        self.run_command(path, {"ldap": ldap}, "ldaps://dir.example")
        connection.set_option.assert_any_call(
            ldap.OPT_X_TLS_REQUIRE_CERT, ldap.OPT_X_TLS_DEMAND
        )
        self.assertTrue(connection.simple_bind_s.called)

    def test_a_user_name_stays_one_value_in_the_directory(self):
        user = self.employee.employee_user_id
        user.username = "a,ou=x*)(uid=*"
        user.save()
        Employee.objects.exclude(pk=self.employee.pk).update(employee_user_id=None)
        ldap3 = self.with_ldap3("import_users_to_ldap", "ldap://dir.example")
        connection = ldap3.Connection.return_value
        self.assertEqual(
            connection.add.call_args.args[0], r"uid=a\,ou\=x*)(uid\=*,dc=x"
        )
        self.assertEqual(
            connection.search.call_args.args[1], r"(uid=a,ou=x\2a\29\28uid=\2a)"
        )

    def test_escaping_follows_the_directory_standards(self):
        from horilla_ldap.connection import escape_filter, escape_name

        for value, name in (
            ("alice@example.com", "alice@example.com"),
            ("#a", r"\#a"),
            (" a ", r"\ a\ "),
            (" ", r"\ "),
            ("a\\", r"a\\"),
            ("a\0", r"a\00"),
        ):
            with self.subTest(value=value):
                self.assertEqual(escape_name(value), name)
        self.assertEqual(escape_filter("a\\b\0"), r"a\5cb\00")
        self.assertEqual(escape_filter("alice@example.com"), "alice@example.com")


class SameSiteAnswerTests(SecurityProofCase):
    def test_meet_goes_back_to_a_page_of_this_site_only(self):
        from horilla_meet.models import GoogleCredential

        IntegrationApps.objects.update_or_create(
            app_label="horilla_meet", company=None, defaults={"is_enabled": True}
        )
        GoogleCredential.objects.create(
            employee_id=self.superuser,
            token="t",
            refresh_token="r",
            token_uri="https://oauth2.googleapis.com/token",
            client_id="c",
            client_secret="s",
            scopes="a",
            expires_at=timezone.now(),
        )
        client = self.client_as("superuser")
        url = reverse("create-google-meet")
        for page, target in (
            (OTHER_SITE, "/"),
            ("http://testserver/meet/x/", "http://testserver/meet/x/"),
        ):
            with self.subTest(page=page):
                response = client.get(url, HTTP_REFERER=page)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response["Location"], target)


class OutlookTests(SecurityProofCase):
    def request(self, **headers):
        request = RequestFactory().get("/", **headers)
        request.user = self.superuser.employee_user_id
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def test_no_page_sends_mail_on_request(self):
        with optional_outlook():
            from outlook_auth import urls, views

            called = [pattern.callback for pattern in urls.urlpatterns]
        self.assertNotIn(views.send_outlook_email, called)
        self.assertIn(views.refresh_token, called)

    def test_the_refresh_goes_back_to_a_page_of_this_site_only(self):
        with optional_outlook() as AzureApi:
            from outlook_auth import views

            api = AzureApi(pk=1, token={"access_token": "A", "refresh_token": "R"})
            with mock.patch.object(AzureApi, "objects") as rows, mock.patch.object(
                views, "refresh_outlook_token", return_value=api
            ) as refresh:
                rows.get.return_value = api
                response = views.refresh_token(self.request(HTTP_REFERER=OTHER_SITE), 1)
                self.assertEqual(response["Location"], "/")
                self.assertEqual(refresh.call_count, 1)
                # nothing to refresh: a message, no error page
                api.token = {}
                response = views.refresh_token(self.request(), 1)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(refresh.call_count, 1)

    def test_a_mail_without_a_sign_in_is_reported_as_not_sent(self):
        with optional_outlook() as AzureApi:
            from outlook_auth import views

            with mock.patch.object(AzureApi, "objects") as rows, mock.patch.object(
                views, "OAuth2Session"
            ) as session:
                rows.filter.return_value.first.return_value = AzureApi(pk=1, token={})
                for request in (None, self.request()):
                    self.assertEqual(
                        views.send_outlook_email(request, {"a": 1}), (None, {"a": 1})
                    )
                self.assertFalse(session.called)

    def test_the_sign_in_answer_needs_the_state_that_was_sent(self):
        with optional_outlook() as AzureApi:
            from outlook_auth import views

            for saved, given, accepted in (
                (None, "", False),
                (None, "x", False),
                ("x", "y", False),
                ("x", "x", True),
            ):
                api = AzureApi(pk=1, oauth_state=saved)
                request = self.request()
                request.GET = {"state": given, "code": "c"}
                with self.subTest(saved=saved, given=given), mock.patch.object(
                    AzureApi, "objects"
                ) as rows, mock.patch.object(AzureApi, "save"), mock.patch.object(
                    views, "OAuth2Session"
                ) as session, mock.patch.object(
                    views, "redirect"
                ):
                    rows.filter.return_value.first.return_value = api
                    session.return_value.fetch_token.return_value = {"a": 1}
                    views.outlook_callback(request)
                    self.assertEqual(session.called, accepted)
