"""A password reset changes credentials without switching the browser's account."""

import secrets

from django.contrib.auth import SESSION_KEY
from django.contrib.auth.tokens import default_token_generator
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from horilla.testkit import make_company, make_employee


class PasswordResetCompleteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Reset completion")
        cls.recipient = make_employee(
            company=company, email="recipient@example.test"
        ).employee_user_id
        cls.current = make_employee(
            company=company, email="existing@example.test"
        ).employee_user_id
        cls.current.is_new_employee = False
        cls.current.save(update_fields=["is_new_employee"])

    def reset_password(self):
        url = reverse(
            "password_reset_confirm",
            kwargs={
                "uidb64": urlsafe_base64_encode(force_bytes(self.recipient.pk)),
                "token": default_token_generator.make_token(self.recipient),
            },
        )
        form = self.client.get(url, follow=True)
        self.assertTemplateUsed(form, "reset_password.html")
        password = secrets.token_urlsafe(32)
        response = self.client.post(
            form.request["PATH_INFO"],
            {"new_password1": password, "new_password2": password},
        )
        self.assertRedirects(
            response, reverse("password_reset_complete"), fetch_redirect_response=False
        )
        self.recipient.refresh_from_db()
        self.assertTrue(self.recipient.check_password(password))
        self.assertFalse(self.recipient.is_new_employee)
        return self.client.get(response.url)

    def test_signed_out_recipient_goes_to_login(self):
        response = self.reset_password()
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_resetting_own_password_requires_sign_in_again(self):
        self.recipient.is_new_employee = False
        self.recipient.save(update_fields=["is_new_employee"])
        self.client.force_login(self.recipient)
        response = self.reset_password()
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_another_signed_in_account_gets_a_choice(self):
        self.client.force_login(self.current)
        response = self.reset_password()
        self.assertTemplateUsed(response, "password_reset_complete.html")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, self.current.get_username())
        self.assertNotContains(response, self.recipient.email)
        self.assertContains(response, f'href="{reverse("home-page")}"')
        self.assertContains(response, f'action="{reverse("logout")}"')
        self.assertEqual(self.client.session[SESSION_KEY], str(self.current.pk))

    def test_switch_uses_the_existing_logout_form_with_csrf(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.current)
        response = self.client.get(reverse("password_reset_complete"))
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertEqual(self.client.post(reverse("logout")).status_code, 403)
        self.assertIn(SESSION_KEY, self.client.session)
        self.client.post(
            reverse("logout"),
            {"csrfmiddlewaretoken": self.client.cookies["csrftoken"].value},
        )
        self.assertNotIn(SESSION_KEY, self.client.session)
