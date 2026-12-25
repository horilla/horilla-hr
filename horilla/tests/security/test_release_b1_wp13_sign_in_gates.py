"""
The two gates after the password: the sign-in code, then the forced change of
a first password.

They run in that order. A new employee on an installation with two-factor
sign-in gets the code page first and the change-password page after it. While
a change of password is forced, nothing but changing it ends the forced state.
"""

import re
from unittest import mock

from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse

from base.models import DynamicEmailConfiguration, ForcePasswordChangeSetting
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser

LOCMEM_MAIL = "django.core.mail.backends.locmem.EmailBackend"
STRONG = "Quiet-harbour-91-lamp"
HTMX = {"HTTP_HX_REQUEST": "true"}
FROM_CHANGE_PAGE = {**HTMX, "HTTP_HX_CURRENT_URL": "http://testserver/change-password/"}


class GateCase(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def new_hire(self, user, value=True):
        HorillaUser.objects.filter(pk=user.pk).update(is_new_employee=value)

    def is_new(self, user):
        return HorillaUser.objects.get(pk=user.pk).is_new_employee

    def forced_change_off(self):
        for company in (None, self.company_a):
            ForcePasswordChangeSetting.objects.create(
                company_id=company, is_enabled=False
            )

    def change(self, client, new=STRONG):
        return client.post(
            reverse("change-password"),
            {"old_password": PASSWORD, "new_password": new, "confirm_password": new},
        )


@override_settings(TWO_FACTORS_AUTHENTICATION=True, EMAIL_BACKEND=LOCMEM_MAIL)
class NewEmployeeWithTwoFactor(GateCase):
    def setUp(self):
        super().setUp()
        DynamicEmailConfiguration.objects.create(
            host="localhost",
            port=25,
            from_email="hr@test.horilla",
            display_name="HR",
            is_primary=True,
        )
        patcher = mock.patch("base.views.threading.Thread")
        patcher.start()
        self.addCleanup(patcher.stop)

    def sign_in(self, username):
        client = Client()
        response = client.post("/login/", {"username": username, "password": PASSWORD})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("login", response["Location"])
        return client

    def target(self, response):
        self.assertEqual(response.status_code, 302, response.content[:200])
        return response["Location"].rstrip("/")

    def test_a_new_employee_gets_the_code_first_and_the_password_page_after(self):
        self.new_hire(self.employee_user)
        client = self.sign_in("employee")

        self.assertEqual(self.target(client.get("/")), "/two-factor")
        self.assertEqual(client.get("/two-factor/").status_code, 200)
        # The password page stays closed until the code is given.
        self.assertEqual(self.target(client.get("/change-password/")), "/two-factor")
        self.assertEqual(self.target(client.post("/send-otp/")), "/two-factor")
        self.assertEqual(self.target(self.change(client)), "/two-factor")
        self.assertTrue(
            HorillaUser.objects.get(pk=self.employee_user.pk).check_password(PASSWORD)
        )

        code = client.session["otp_code"]
        self.assertEqual(self.target(client.post("/two-factor/", {"otp": code})), "")
        self.assertEqual(self.target(client.get("/")), "/change-password")
        self.assertEqual(client.get("/change-password/").status_code, 200)
        self.assertEqual(self.change(client).status_code, 200)

        self.assertFalse(self.is_new(self.employee_user))
        after = client.get(reverse("reload-messages"), **HTMX)
        self.assertEqual(after.status_code, 200)
        self.assertNotIn("HX-Redirect", after)

    def test_an_employee_who_is_not_new_signs_in_with_the_code_as_before(self):
        client = self.sign_in("colleague")
        self.assertEqual(self.target(client.get("/")), "/two-factor")
        self.assertEqual(client.get("/two-factor/").status_code, 200)
        code = client.session["otp_code"]
        self.assertEqual(self.target(client.post("/two-factor/", {"otp": code})), "")
        response = client.get(reverse("reload-messages"), **HTMX)
        self.assertEqual(response.status_code, 200)

    def test_a_wrong_code_does_not_open_the_password_page(self):
        self.new_hire(self.employee_user)
        client = self.sign_in("employee")
        client.get("/two-factor/")
        client.post("/two-factor/", {"otp": "000000"})
        self.assertEqual(self.target(client.get("/change-password/")), "/two-factor")


class ForcedPasswordChange(GateCase):
    def setUp(self):
        super().setUp()
        self.new_hire(self.employee_user)
        self.client = self.client_as("employee")

    def test_a_page_is_answered_with_the_change_password_page(self):
        response = self.client.get(reverse("employee-profile"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("change-password"))

    def test_a_header_of_the_caller_does_not_open_other_routes(self):
        response = self.client.get(reverse("employee-profile"), **FROM_CHANGE_PAGE)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        # Nothing to load again either: the page that asked is the right page.
        self.assertNotIn("HX-Redirect", response)

    def test_a_part_request_from_another_page_is_sent_to_the_change_page(self):
        response = self.client.get(reverse("employee-profile"), **HTMX)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["HX-Redirect"], "/change-password/")

    def test_the_change_page_and_what_it_loads_do_not_send_the_browser_in_a_circle(
        self,
    ):
        page = self.client.get(reverse("change-password"))
        self.assertEqual(page.status_code, 200)
        urls = set(re.findall(r'hx-(?:get|post)="([^"]+)"', page.content.decode()))
        self.assertIn(reverse("reload-messages"), urls)
        for url in sorted(urls - {reverse("change-password")}):
            with self.subTest(url=url):
                response = self.client.get(url, **FROM_CHANGE_PAGE)
                self.assertNotIn("HX-Redirect", response)
                self.assertNotEqual(response.status_code, 302)
        messages = self.client.get(reverse("reload-messages"), **FROM_CHANGE_PAGE)
        self.assertEqual(messages.status_code, 200)

    def test_closing_the_form_does_not_end_the_forced_change(self):
        self.client.post(reverse("change-password"), {"dismiss": "1"})
        self.assertTrue(self.is_new(self.employee_user))
        self.assertEqual(
            self.client.get(reverse("employee-profile"))["Location"],
            reverse("change-password"),
        )

    def test_the_form_offers_no_way_around_while_the_change_is_forced(self):
        page = self.client.get(reverse("change-password"))
        self.assertNotContains(page, 'name="dismiss"')

    def test_a_new_user_name_does_not_end_the_forced_change(self):
        response = self.client.post(
            reverse("change-username"),
            {
                "old_username": "employee",
                "username": "employee-renamed",
                "password": PASSWORD,
            },
            **FROM_CHANGE_PAGE,
        )
        self.assertNotEqual(response.status_code, 200)
        self.assertTrue(self.is_new(self.employee_user))
        self.assertEqual(
            HorillaUser.objects.get(pk=self.employee_user.pk).username, "employee"
        )

    def test_a_new_password_ends_it(self):
        self.assertEqual(self.change(self.client).status_code, 200)
        self.assertFalse(self.is_new(self.employee_user))
        self.assertNotEqual(
            self.client.get(reverse("employee-profile")).get("Location"),
            reverse("change-password"),
        )

    def test_with_the_company_setting_off_the_form_can_be_closed(self):
        self.forced_change_off()
        page = self.client.get(reverse("change-password"))
        self.assertContains(page, 'name="dismiss"')
        self.client.post(reverse("change-password"), {"dismiss": "1"})
        self.assertFalse(self.is_new(self.employee_user))

    def test_with_the_company_setting_off_nobody_is_stopped(self):
        self.forced_change_off()
        response = self.client.get(reverse("employee-profile"))
        self.assertNotEqual(response.get("Location"), reverse("change-password"))

    def test_changing_the_user_name_alone_keeps_the_new_hire_state(self):
        self.forced_change_off()
        self.client.post(
            reverse("change-username"),
            {
                "old_username": "employee",
                "username": "employee-renamed",
                "password": PASSWORD,
            },
        )
        self.assertEqual(
            HorillaUser.objects.get(pk=self.employee_user.pk).username,
            "employee-renamed",
        )
        self.assertTrue(self.is_new(self.employee_user))
