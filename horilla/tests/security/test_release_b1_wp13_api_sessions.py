"""
API sign-in and the life of its tokens.

With two-factor sign-in enforced the API gives one answer to every password.
Signing out ends the access tokens of that session, not only its refresh
token, and an archived employee's refresh token gives nothing.
"""

from unittest import mock

from django.core.cache import cache
from rest_framework.test import APIClient

from employee.models import Employee
from horilla.tests.security.base import PASSWORD, SecurityProofCase

LOGIN = "/api/v1/auth/login/"
REFRESH = "/api/v1/auth/refresh/"
LOGOUT = "/api/v1/auth/logout/"
PROBE = "/api/v1/employee/employee-type/"


class ApiCase(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def login(self, username="employee", password=PASSWORD, prefix="/api/v1"):
        return APIClient().post(
            f"{prefix}/auth/login/",
            {"username": username, "password": password},
            format="json",
        )

    def probe(self, access):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        return client.get(PROBE)

    def refresh(self, token):
        return APIClient().post(REFRESH, {"refresh": token}, format="json")

    def logout(self, token):
        return APIClient().post(LOGOUT, {"refresh": token}, format="json")


class PasswordUnderTwoFactor(ApiCase):
    def enforced(self):
        return mock.patch(
            "horilla_api.api_views.auth.views.two_factor_is_enforced",
            return_value=True,
        )

    def test_a_right_and_a_wrong_password_get_the_same_answer(self):
        with self.enforced():
            right = self.login()
            wrong = self.login(password="not-the-password")
            unknown = self.login(username="nobody-by-this-name")
        self.assertEqual(right.status_code, 403)
        self.assertNotIn("access", right.json())
        for other in (wrong, unknown):
            self.assertEqual(other.status_code, right.status_code)
            self.assertEqual(other.json(), right.json())

    def test_the_answer_stays_the_same_after_many_wrong_passwords(self):
        with self.enforced():
            answers = {
                self.login(password=f"wrong-{number}").status_code
                for number in range(8)
            }
            answers.add(self.login().status_code)
        self.assertEqual(answers, {403})

    def test_without_two_factor_the_app_signs_in_as_before(self):
        for prefix in ("/api", "/api/v1"):
            with self.subTest(prefix=prefix):
                response = self.login(prefix=prefix)
                self.assertEqual(response.status_code, 200, response.content)
                body = response.json()
                for key in ("access", "refresh", "employee", "capabilities"):
                    self.assertIn(key, body)
                self.assertEqual(self.probe(body["access"]).status_code, 200)
        self.assertEqual(self.login(password="not-the-password").status_code, 401)


class SignOut(ApiCase):
    def test_the_access_token_stops_with_the_session(self):
        tokens = self.login().json()
        self.assertEqual(self.probe(tokens["access"]).status_code, 200)
        self.assertEqual(self.logout(tokens["refresh"]).status_code, 200)
        answer = self.probe(tokens["access"])
        self.assertEqual(answer.status_code, 401)
        # What the mobile app reads to know the session is over.
        self.assertEqual(answer.json().get("code"), "token_not_valid")

    def test_a_file_is_not_given_to_a_signed_out_token_either(self):
        from base.views import is_jwt_token_valid

        tokens = self.login().json()
        header = f"Bearer {tokens['access']}"
        self.assertEqual(is_jwt_token_valid(header), self.employee_user)
        self.logout(tokens["refresh"])
        self.assertIsNone(is_jwt_token_valid(header))

    def test_tokens_from_an_exchange_stop_as_well(self):
        first = self.login().json()
        second = self.refresh(first["refresh"]).json()
        third = self.refresh(second["refresh"]).json()
        for access in (first["access"], second["access"], third["access"]):
            self.assertEqual(self.probe(access).status_code, 200)
        self.assertEqual(self.logout(third["refresh"]).status_code, 200)
        for access in (first["access"], second["access"], third["access"]):
            self.assertEqual(self.probe(access).status_code, 401)
        self.assertEqual(self.refresh(third["refresh"]).status_code, 401)

    def test_an_older_refresh_token_of_the_session_ends_it_too(self):
        tablet = self.login().json()
        first = self.login().json()
        # Somebody exchanged the refresh token first; the owner holds the old one.
        second = self.refresh(first["refresh"]).json()
        third = self.refresh(second["refresh"]).json()
        self.assertEqual(self.refresh(first["refresh"]).status_code, 401)

        self.assertEqual(self.logout(first["refresh"]).status_code, 200)
        for access in (first["access"], second["access"], third["access"]):
            self.assertEqual(self.probe(access).status_code, 401)
        # The newest refresh token of that session gives nothing any more.
        answer = self.refresh(third["refresh"])
        self.assertEqual(answer.status_code, 401)
        self.assertNotIn("access", answer.json())
        # Another sign-in of the same person goes on.
        self.assertEqual(self.probe(tablet["access"]).status_code, 200)
        self.assertEqual(self.refresh(tablet["refresh"]).status_code, 200)

    def test_the_end_of_a_session_outlasts_every_token_of_it(self):
        """The record that a session ended must not be cleaned up while a
        newer token of that session could still run."""
        from datetime import timedelta

        from django.core.management import call_command
        from django.utils import timezone
        from rest_framework_simplejwt.settings import api_settings
        from rest_framework_simplejwt.tokens import RefreshToken

        from horilla_api.sessions import session_ended

        first = self.login().json()
        old = RefreshToken(first["refresh"])
        newest = self.refresh(first["refresh"]).json()["refresh"]
        # signed out with a token that is about to run out
        old.set_exp(lifetime=timedelta(minutes=1))
        self.assertEqual(self.logout(str(old)).status_code, 200)

        almost = timezone.now() + api_settings.REFRESH_TOKEN_LIFETIME
        with mock.patch(
            "rest_framework_simplejwt.token_blacklist.management.commands."
            "flushexpiredtokens.aware_utcnow",
            return_value=almost,
        ):
            call_command("flushexpiredtokens")
        self.assertTrue(session_ended(RefreshToken(newest)))
        self.assertEqual(self.refresh(newest).status_code, 401)

    def test_signing_out_twice_gives_the_same_answer(self):
        tokens = self.login().json()
        once = self.logout(tokens["refresh"])
        twice = self.logout(tokens["refresh"])
        self.assertEqual(once.status_code, 200)
        self.assertEqual(twice.status_code, once.status_code)
        self.assertEqual(twice.json(), once.json())

    def test_a_forged_or_wrong_token_ends_nothing(self):
        tokens = self.login().json()
        head, body, signature = tokens["refresh"].split(".")
        forged = ".".join((head, body, signature[::-1]))
        for bad in (forged, tokens["access"], "not-a-token"):
            with self.subTest(token=bad[:12]):
                self.assertEqual(self.logout(bad).status_code, 401)
        self.assertEqual(self.probe(tokens["access"]).status_code, 200)
        self.assertEqual(self.refresh(tokens["refresh"]).status_code, 200)

    def test_an_expired_refresh_token_ends_nothing(self):
        from datetime import timedelta

        from rest_framework_simplejwt.tokens import RefreshToken

        tokens = self.login().json()
        old = RefreshToken(tokens["refresh"])
        old.set_exp(lifetime=-timedelta(minutes=1))
        self.assertEqual(self.logout(str(old)).status_code, 401)
        self.assertEqual(self.probe(tokens["access"]).status_code, 200)

    def test_another_session_of_the_same_person_goes_on(self):
        phone = self.login().json()
        tablet = self.login().json()
        self.logout(phone["refresh"])
        self.assertEqual(self.probe(phone["access"]).status_code, 401)
        self.assertEqual(self.probe(tablet["access"]).status_code, 200)
        again = self.refresh(tablet["refresh"])
        self.assertEqual(again.status_code, 200)
        self.assertEqual(self.probe(again.json()["access"]).status_code, 200)

    def test_somebody_elses_session_goes_on(self):
        mine = self.login().json()
        theirs = self.login(username="colleague").json()
        self.logout(mine["refresh"])
        self.assertEqual(self.probe(theirs["access"]).status_code, 200)

    def test_an_exchange_keeps_working_while_nobody_signs_out(self):
        tokens = self.login().json()
        for _turn in range(3):
            answer = self.refresh(tokens["refresh"])
            self.assertEqual(answer.status_code, 200)
            tokens = answer.json()
            self.assertEqual(self.probe(tokens["access"]).status_code, 200)


class ArchivedEmployee(ApiCase):
    def archive(self, employee):
        Employee._base_manager.filter(pk=employee.pk).update(is_active=False)

    def test_the_refresh_token_gives_nothing(self):
        tokens = self.login().json()
        self.archive(self.employee)
        answer = self.refresh(tokens["refresh"])
        self.assertEqual(answer.status_code, 401)
        self.assertNotIn("access", answer.json())
        self.assertEqual(self.probe(tokens["access"]).status_code, 401)

    def test_an_active_colleague_is_not_affected(self):
        tokens = self.login(username="colleague").json()
        self.archive(self.employee)
        answer = self.refresh(tokens["refresh"])
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.probe(answer.json()["access"]).status_code, 200)
