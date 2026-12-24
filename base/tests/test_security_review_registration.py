"""Regression tests for the 12-19 security review of the HR registration client and the setup wizard."""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from base.models import Company, Department, JobPosition
from base.registration import client
from base.registration.middleware import RegistrationRequiredMiddleware
from base.registration.models import InstallRegistration, SupportMessage
from base.tests.test_install_registration import DETAILS, _active
from horilla.testkit import make_employee
from horilla_auth.models import HorillaUser

ROOT = MagicMock(get_username=lambda: "root")
HX = {"hx-request": "true"}


class GateDoesNotTrapTheAdministrator(TestCase):
    """Two-factor and forced password change send people to their own pages first; the registration gate must
    not send them back, or the two redirect to each other for ever."""

    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        row = InstallRegistration.load()
        row.required = True
        row.save()
        self.user = HorillaUser.objects.create_superuser(
            username="root", email="root@test.horilla", password="pw-not-real-1A!"
        )

    def _blocked(self, path):
        request = RequestFactory().get(path)
        request.user = self.user
        return RegistrationRequiredMiddleware._blocked(request)

    def test_the_pages_other_middlewares_send_people_to_are_never_blocked(self):
        for path in (
            "/two-factor/",
            "/send-otp/",
            "/login/",
            "/change-password/",
            "/forgot-password/",
        ):
            with self.subTest(path=path):
                self.assertFalse(self._blocked(path))

    def test_everything_else_is_still_gated_until_registered(self):
        self.assertTrue(self._blocked("/employee/employee-view/"))


class ClientIsNotFooledByTheCollector(TestCase):
    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, ROOT)

    def _send(self, status):
        post = MagicMock()
        post.return_value.status_code = status
        with patch("base.registration.client._post", post):
            client.send_registration(self.row)
        return InstallRegistration.objects.get(pk=self.row.pk)

    def test_a_redirect_is_not_the_collector_saying_yes(self):
        for status in (301, 302, 307, 399):
            with self.subTest(status=status):
                self.row.status, self.row.attempts = "pending", 0
                self.row.save()
                self.assertNotEqual(self._send(status).status, "sent")
        self.row.status, self.row.attempts = "pending", 0
        self.row.save()
        self.assertEqual(self._send(202).status, "sent")

    def test_a_misrouted_404_is_retried_not_final(self):
        row = self._send(404)
        self.assertEqual(row.status, "pending")
        self.assertIsNotNone(row.next_attempt_at)

    def test_refused_data_is_final_at_once(self):
        self.assertEqual(self._send(422).status, "rejected")

    def test_a_persistent_403_gives_up_after_several_tries(self):
        self.row.attempts = 8
        self.row.save()
        self.assertEqual(self._send(403).status, "rejected")

    def test_a_404_from_somewhere_else_does_not_make_the_installation_forget_its_token(
        self,
    ):
        self.row.status, self.row.sent_at = "sent", client.timezone.now()
        for body in (ValueError("not json"), {"error": "other"}, {}):
            delete = MagicMock()
            delete.return_value.status_code = 404
            if isinstance(body, Exception):
                delete.return_value.json.side_effect = body
            else:
                delete.return_value.json.return_value = body
            with patch("base.registration.client.requests.delete", delete):
                self.assertFalse(client.erase_remote(self.row), body)

    def test_the_collector_saying_not_found_counts_as_gone(self):
        self.row.status, self.row.sent_at = "sent", client.timezone.now()
        delete = MagicMock()
        delete.return_value.status_code = 404
        delete.return_value.json.return_value = {"error": "not_found"}
        with patch("base.registration.client.requests.delete", delete):
            self.assertTrue(client.erase_remote(self.row))

    def test_forgetting_also_drops_the_stored_message_subjects(self):
        SupportMessage.objects.create(
            reference="HS-1", topic="question", subject="About payroll", sent_by="root"
        )
        self.row.forget()
        self.assertEqual(SupportMessage.objects.count(), 0)


class ChatAnswersAreUntrusted(TestCase):
    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, ROOT)
        self.row.status = "sent"
        self.row.save()

    def _fetch(self, payload, status=200):
        request = MagicMock()
        request.return_value.status_code = status
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        request.return_value.raw.read.return_value = raw
        with patch("base.registration.client.requests.request", request):
            return client.chat_fetch(self.row)

    def test_only_well_formed_recent_items_are_kept(self):
        messages = ["junk", 5, None] + [{"id": i, "body": "x"} for i in range(500)]
        result = self._fetch({"messages": messages})
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["messages"]), client.CHAT_MAX_MESSAGES)
        self.assertTrue(all(isinstance(m, dict) for m in result["messages"]))

    def test_an_enormous_answer_is_treated_as_no_answer(self):
        result = self._fetch(b"x" * (client.CHAT_MAX_BYTES + 10))
        self.assertFalse(result["ok"])

    def test_an_invalid_date_does_not_break_the_window(self):
        from base.registration import views

        context = views._chat_context(
            self.row,
            fetch={
                "ok": True,
                "messages": [
                    {"id": 1, "at": "2020-13-45T00:00:00", "from": "team", "body": "hi"}
                ],
            },
        )
        self.assertEqual(len(context["messages"]), 1)
        self.assertIsNone(context["messages"][0]["at"])


class WizardAccountIsValidated(TestCase):
    """The first setup step must not create an administrator that cannot sign in or has no password."""

    def setUp(self):
        self.url = reverse("initialize-database-user")
        session = self.client.session
        session["db_init_verified"] = True
        session.save()

    def _post(self, **over):
        data = {
            "firstname": "Asha",
            "lastname": "Rao",
            "email": "asha@acme-test.example",
            "phone": "9876543210",
            "badge_id": "EMP001",
            "username": "asha.rao",
            "password": "Wizard-Demo-Pass-91!",
            "confirm_password": "Wizard-Demo-Pass-91!",
        }
        data.update(over)
        return self.client.post(self.url, data, headers=HX)

    def test_a_valid_account_is_created(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            HorillaUser.objects.filter(username="asha.rao", is_superuser=True).exists()
        )

    def test_an_empty_password_creates_nothing(self):
        response = self._post(password="", confirm_password="")
        self.assertFalse(HorillaUser.objects.exists())
        self.assertContains(response, "Choose a password.")

    def test_missing_fields_create_nothing_and_do_not_crash(self):
        data = {"username": "x"}
        response = self.client.post(self.url, data, headers=HX)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(HorillaUser.objects.exists())

    def test_a_weak_password_is_refused_with_a_reason(self):
        response = self._post(password="12345678", confirm_password="12345678")
        self.assertFalse(HorillaUser.objects.exists())
        self.assertContains(response, "rg-error")

    def test_a_bad_email_is_refused(self):
        self._post(email="not-an-email")
        self.assertFalse(HorillaUser.objects.exists())

    def test_what_was_typed_is_kept_when_something_is_wrong(self):
        response = self._post(password="", confirm_password="")
        self.assertContains(response, 'value="asha.rao"')

    def test_nothing_is_left_half_made_if_signing_in_fails(self):
        with patch("base.views.authenticate", return_value=None):
            with self.assertRaises(ValueError):
                self._post()
        self.assertFalse(HorillaUser.objects.exists())
        from employee.models import Employee

        self.assertFalse(Employee.objects.exists())

    def test_the_database_password_is_compared_in_constant_time(self):
        import inspect

        from base import views

        self.assertIn(
            "_setup_password_error", inspect.getsource(views.initialize_database)
        )
        self.assertIn("compare_digest", inspect.getsource(views._setup_password_error))


class WizardJobPositionEdit(TestCase):
    def setUp(self):
        self.company = Company.objects.create(company="Acme", hq=True)
        self.d1 = Department.objects.create(department="Engineering")
        self.d2 = Department.objects.create(department="Finance")
        for d in (self.d1, self.d2):
            d.company_id.add(self.company)
        user = HorillaUser.objects.create_superuser(
            username="root", email="root@test.horilla", password="pw-not-real-1A!"
        )
        make_employee(company=self.company, email="root@test.horilla", user=user)
        self.client.force_login(user)
        self.position = JobPosition.objects.create(
            job_position="Dev", department_id=self.d1
        )

    def test_changing_the_department_in_the_wizard_edit_is_saved(self):
        self.client.post(
            reverse("initialize-job-position-edit", args=[self.position.pk]),
            {"job_position": "Dev", "department_id": self.d2.pk},
            headers=HX,
        )
        self.position.refresh_from_db()
        self.assertEqual(self.position.department_id, self.d2)

    def test_a_non_numeric_department_does_not_crash(self):
        response = self.client.post(
            reverse("initialize-database-job-position"),
            {"job_position": "QA", "department_id": "abc"},
            headers=HX,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(JobPosition.objects.filter(job_position="QA").exists())


class PrivacyNoticeIsAtThePointOfCollection(TestCase):
    """What people are told where their details are collected: who, why, how long, how to delete, and the policy."""

    POLICY = "https://www.horilla.com/privacy-policy/"

    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        company = Company.objects.create(company="Acme", hq=True)
        self.admin = HorillaUser.objects.create_superuser(
            username="root", email="root@test.horilla", password="pw-not-real-1A!"
        )
        make_employee(
            company=company, email="root@test.horilla", user=self.admin
        )  # setup counts as finished
        self.client.force_login(self.admin)

    def test_the_registration_notice_names_the_controller_retention_and_contact(self):
        page = self.client.get(reverse("registration-page")).content.decode()
        for needle in (
            "Cybrosys Technologies Pvt. Ltd.",
            "kept until you ask us to delete them",
            "support@horilla.com",
            "legitimate interest",
            "deleted after 30 days",
        ):
            self.assertIn(needle, page)

    def test_the_notice_has_one_privacy_contact_and_does_not_ask_for_consent(self):
        """Decisions of 2026-12-20: support@horilla.com is the one privacy contact; registration rests on legitimate
        interest, so the tick box is an acknowledgement and must not read as consent."""
        page = self.client.get(reverse("registration-page")).content.decode()
        self.assertNotIn("info@horilla.com", page)
        self.assertIn("I have read the privacy notice", page)
        self.assertNotIn("agree that Horilla may store", page)

    def test_the_notice_version_is_not_a_draft(self):
        """A draft notice must not ship in a release (base/registration/schema.py)."""
        from base.registration.schema import NOTICE_VERSION

        self.assertFalse(NOTICE_VERSION.startswith("draft"), NOTICE_VERSION)

    def test_the_policy_link_is_there_by_default(self):
        page = self.client.get(reverse("registration-page")).content.decode()
        self.assertIn(f'href="{self.POLICY}"', page)

    def test_an_operator_can_point_the_link_at_their_own_https_page_but_never_a_plain_http_one(
        self,
    ):
        with override_settings(
            HORILLA_REGISTRATION_NOTICE_URL="https://example.org/privacy"
        ):
            self.assertIn(
                'href="https://example.org/privacy"',
                self.client.get(reverse("registration-page")).content.decode(),
            )
        with override_settings(
            HORILLA_REGISTRATION_NOTICE_URL="http://example.org/privacy"
        ):
            page = self.client.get(reverse("registration-page")).content.decode()
            self.assertNotIn("http://example.org", page)
            self.assertIn(self.POLICY, page)

    def test_talk_to_horilla_says_how_long_messages_are_kept_and_links_the_policy(self):
        row = InstallRegistration.load()
        row.record(DETAILS, ROOT)
        row.status = "sent"
        row.save()
        page = self.client.get(reverse("support-page")).content.decode()
        self.assertIn("Messages are kept for up to a year.", page)
        self.assertIn(self.POLICY, page)

    def test_the_chat_window_says_it_too(self):
        row = InstallRegistration.load()
        row.record(DETAILS, ROOT)
        row.status = "sent"
        row.save()
        with patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": True, "messages": []},
        ):
            panel = self.client.get(reverse("chat-panel"), headers=HX).content.decode()
        self.assertIn("Messages are kept for up to a year.", panel)
        self.assertIn(self.POLICY, panel)
