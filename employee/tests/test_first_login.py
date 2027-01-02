from datetime import timedelta

from django.core.exceptions import ImproperlyConfigured
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from employee.first_login import needs_submission, required_fields
from horilla.testkit import make_company, make_employee, make_user


@override_settings(HORILLA_ONBOARDING_FIELDS=["phone", "address"], HORILLA_ONBOARDING_FROM=None)
class FirstLoginTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("First login")
        cls.user = make_user("new-staff")
        cls.person = make_employee(
            company=company, user=cls.user, email="staff@example.test"
        )
        cls.other = make_employee(company=company, email="other@example.test")

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("complete-profile")

    @override_settings(HORILLA_ONBOARDING_FIELDS=[])
    def test_disabled_by_default(self):
        self.assertFalse(needs_submission(self.user))
        self.assertEqual(self.client.get(self.url).url, reverse("home-page"))

    def test_can_limit_to_new_accounts_and_exempts_admins(self):
        with self.settings(HORILLA_ONBOARDING_FROM=timezone.localdate() + timedelta(days=1)):
            self.assertFalse(needs_submission(self.user))
        self.user.is_superuser = True
        self.assertFalse(needs_submission(self.user))

    @override_settings(HORILLA_ONBOARDING_FIELDS=["employee_user_id"])
    def test_account_fields_are_never_editable(self):
        with self.assertRaises(ImproperlyConfigured):
            required_fields()

    def test_http_navigation_fragments_and_writes(self):
        for name in ("home-page", "employee-profile"):
            response = self.client.get(reverse(name))
            self.assertRedirects(response, self.url, fetch_redirect_response=False)
        fragment = self.client.get("/", HTTP_HX_REQUEST="true")
        self.assertEqual(fragment["HX-Redirect"], self.url)
        self.assertEqual(self.client.post("/").status_code, 403)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 200)

    def test_empty_or_invalid_form_does_not_release_the_gate(self):
        self.assertEqual(self.client.post(self.url, {}).status_code, 200)
        response = self.client.post(self.url, {"phone": "abc", "address": "Here"})
        self.assertIn("phone", response.context["form"].errors)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.client.get("/").url, self.url)

    def test_only_the_caller_and_selected_fields_are_updated_once(self):
        original = self.other.phone
        data = {
            "phone": "+1 202 555 0180",
            "address": "Test street",
            "employee_id": self.other.pk,
            "email": "changed@example.test",
        }
        self.assertRedirects(
            self.client.post(self.url, data), "/", fetch_redirect_response=False
        )
        self.client.post(self.url, dict(data, address="Later"))
        self.person.refresh_from_db()
        self.other.refresh_from_db()
        self.assertEqual(self.other.phone, original)
        self.assertIsNone(self.other.profile_submitted_at)
        self.assertEqual(self.person.email, "staff@example.test")
        self.assertEqual(self.person.address, "Test street")
        self.assertIsNotNone(self.person.profile_submitted_at)
        self.assertNotEqual(self.client.get("/").get("Location"), self.url)

    def test_form_requires_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        self.assertEqual(browser.post(self.url, {}).status_code, 403)

    def test_bearer_requests_require_browser_submission(self):
        api = APIClient()
        token = RefreshToken.for_user(self.user).access_token
        api.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        endpoint = "/api/employee/employee-type/"
        self.assertEqual(api.get(endpoint).status_code, 403)
        self.client.post(self.url, {"phone": "2025550180", "address": "Test street"})
        self.assertEqual(api.get(endpoint).status_code, 200)
