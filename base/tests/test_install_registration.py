"""Installation registration: skip rules, the strict payload, retry, the wizard step, the gate."""

import json
import os
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from base.models import Company
from base.registration import client
from base.registration.context_processors import registration_banner
from base.registration.models import InstallRegistration, SupportMessage
from base.registration.schema import ALLOWED_KEYS, NOTICE_VERSION
from horilla.testkit import make_employee
from horilla_auth.models import HorillaUser

HX = {"hx-request": "true"}
DETAILS = {
    "full_name": "Asha Rao",
    "email": "asha@acme.example",
    "phone": "",
    "company_name": "Acme Ltd",
    "country": "India",
    "company_size": "11-50",
    "usage": "internal",
    "accept_notice": "on",
}


class _Active:
    """Pretend this is a real installation: not a test run, no CI variable.

    The CI smoke job runs with CI set, which switches registration off, so a test that needs it ON
    must not depend on the machine it runs on. DEBUG is set off too, though it no longer matters. Works as a context manager
    or with start()/stop(), like unittest.mock patchers."""

    def __init__(self):
        self._stack = None

    def start(self):
        self._stack = ExitStack()
        self._stack.enter_context(
            patch("base.registration.client._in_test_run", return_value=False)
        )
        env = self._stack.enter_context(patch.dict("os.environ"))
        os.environ.pop("CI", None)
        self._stack.enter_context(override_settings(DEBUG=False))
        return env

    def stop(self):
        self._stack.close()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()


def _active():
    return _Active()


class SkipRuleTests(SimpleTestCase):
    def test_a_test_run_is_skipped(self):
        self.assertEqual(client.skip_reason(), "test run")

    def test_each_automated_case_is_skipped(self):
        cases = [
            (dict(HORILLA_REGISTRATION=False), "disabled by the operator"),
            (dict(HORILLA_EDITION="cloud"), "not the community edition"),
        ]
        with _active():
            for opts, reason in cases:
                with self.subTest(reason=reason), override_settings(**opts):
                    self.assertEqual(client.skip_reason(), reason)
            with patch.dict("os.environ", {"CI": "true"}), override_settings(
                DEBUG=False
            ):
                self.assertEqual(client.skip_reason(), "continuous integration")

    def test_debug_alone_does_not_skip_registration(self):
        """Most self-hosted installations keep DEBUG=True from the example settings: they must still register."""
        with _active(), patch.dict("os.environ"), override_settings(
            DEBUG=True, HORILLA_REGISTRATION=True, HORILLA_EDITION="community"
        ):
            os.environ.pop("CI", None)
            self.assertEqual(client.skip_reason(), "")
            self.assertTrue(client.applies())

    def test_a_real_installation_is_not_skipped(self):
        with _active(), patch.dict("os.environ"), override_settings(
            DEBUG=False, HORILLA_REGISTRATION=True, HORILLA_EDITION="community"
        ):
            os.environ.pop("CI", None)
            self.assertTrue(client.applies())


class PayloadTests(TestCase):
    def _row(self):
        row = InstallRegistration.load()
        row.record(DETAILS, MagicMock(get_username=lambda: "root"))
        return row

    def test_payload_has_only_allowlisted_keys(self):
        payload = client.build_payload(self._row())
        self.assertEqual(set(payload), set(ALLOWED_KEYS))
        self.assertEqual(payload["notice_version"], NOTICE_VERSION)
        self.assertNotIn("contact_ok", payload)  # no longer asked or sent (2.6.3)
        self.assertRegex(payload["accepted_on"], r"^\d{4}-\d{2}-\d{2}$")

    def test_a_key_outside_the_contract_is_refused_loudly(self):
        with self.assertRaises(RuntimeError):
            client._checked({**client.build_payload(self._row()), "password": "x"})

    def test_an_oversized_payload_is_refused(self):
        row = self._row()
        row.full_name = "x" * 5000
        with self.assertRaises(RuntimeError):
            client.build_payload(row)


class SendTests(TestCase):
    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, MagicMock(get_username=lambda: "root"))

    def _send(self, status=None, error=None):
        post = MagicMock()
        if error:
            post.side_effect = error
        else:
            post.return_value.status_code = status
        with patch("base.registration.client._post", post):
            return client.send_registration(self.row), post

    def test_success_marks_it_sent_and_it_is_not_sent_twice(self):
        ok, _ = self._send(201)
        self.assertTrue(ok)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, "sent")
        self.assertIsNotNone(self.row.sent_at)
        ok, post = self._send(201)
        self.assertFalse(ok)
        post.assert_not_called()

    def test_offline_keeps_it_pending_with_a_back_off(self):
        ok, _ = self._send(error=OSError("unreachable"))
        self.assertFalse(ok)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, "pending")
        self.assertEqual(self.row.attempts, 1)
        self.assertEqual(self.row.last_error, "network")
        self.assertGreater(self.row.next_attempt_at, timezone.now())
        self.assertTrue(self.row.is_complete)

    def test_a_server_error_is_retried_a_refusal_is_not(self):
        self._send(503)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, "pending")
        self.assertIsNotNone(self.row.next_attempt_at)
        self._send(422)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, "rejected")
        self.assertIsNone(self.row.next_attempt_at)

    def test_back_off_grows(self):
        gaps = []
        for _ in range(3):
            self._send(503)
            gaps.append(self.row.next_attempt_at - self.row.last_attempt_at)
        self.assertTrue(gaps[0] < gaps[1] < gaps[2])

    def test_retry_waits_for_the_back_off(self):
        self._send(503)
        with patch("base.registration.client._post") as post:
            self.assertFalse(client.retry_due())
            post.assert_not_called()
            self.row.next_attempt_at = timezone.now() - timedelta(minutes=1)
            self.row.save()
            post.return_value.status_code = 201
            self.assertTrue(client.retry_due())

    def test_nothing_is_sent_where_registration_does_not_apply(self):
        with override_settings(HORILLA_REGISTRATION=False), patch(
            "base.registration.client._post"
        ) as post:
            self.assertFalse(client.send_registration(self.row))
            post.assert_not_called()

    def test_nothing_is_sent_before_the_form_was_submitted(self):
        InstallRegistration.objects.all().delete()
        with patch("base.registration.client._post") as post:
            self.assertFalse(client.send_registration(InstallRegistration.load()))
            post.assert_not_called()


class OwnershipTokenTests(TestCase):
    """Horilla keeps a record only for a sender that can later prove it owns it."""

    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, MagicMock(get_username=lambda: "root"))

    def test_the_token_is_long_random_and_stable_across_edits(self):
        token = self.row.deletion_token
        self.assertGreaterEqual(len(token), 16)
        self.row.record(
            {**DETAILS, "full_name": "Asha R"}, MagicMock(get_username=lambda: "root")
        )
        self.assertEqual(self.row.deletion_token, token)

    def test_the_token_is_sent_in_a_header_and_never_in_the_payload(self):
        post = MagicMock()
        post.return_value.status_code = 202
        with patch("base.registration.client._post", post):
            client.send_registration(self.row)
        _url, payload, token = post.call_args.args
        self.assertEqual(token, self.row.deletion_token)
        self.assertNotIn("deletion_token", payload)
        self.assertNotIn(self.row.deletion_token, str(payload))

    def _erase(self, status=None, error=None):
        self.row.status, self.row.sent_at = "sent", timezone.now()
        delete = MagicMock()
        if error:
            delete.side_effect = error
        else:
            delete.return_value.status_code = status
            delete.return_value.json.return_value = (
                {"error": "not_found"} if status == 404 else {}
            )
        with patch("base.registration.client.requests.delete", delete):
            return client.erase_remote(self.row), delete

    def test_erasure_succeeds_only_when_horilla_confirms(self):
        for status, expected in ((204, True), (404, True), (403, False), (500, False)):
            with self.subTest(status=status):
                ok, delete = self._erase(status)
                self.assertEqual(ok, expected)
        ok, delete = self._erase(204)
        headers = delete.call_args.kwargs["headers"]
        self.assertEqual(
            headers["X-Horilla-Installation-Id"], str(self.row.installation_id)
        )
        self.assertEqual(headers["X-Horilla-Deletion-Token"], self.row.deletion_token)
        self.assertFalse(self._erase(error=OSError("down"))[0])

    def test_a_registration_never_attempted_needs_no_remote_erasure(self):
        self.row.status, self.row.attempts, self.row.sent_at = "pending", 0, None
        with patch("base.registration.client.requests.delete") as delete:
            self.assertTrue(client.erase_remote(self.row))
            delete.assert_not_called()

    def test_a_registration_edited_after_it_was_sent_is_still_erased_at_horilla(self):
        """Editing resets the local status to pending, but Horilla still holds the first copy."""
        post = MagicMock()
        post.return_value.status_code = 202
        with patch("base.registration.client._post", post):
            client.send_registration(self.row)
        self.row.refresh_from_db()
        self.row.record(
            {**DETAILS, "full_name": "Asha R"}, MagicMock(get_username=lambda: "root")
        )
        self.assertEqual(self.row.status, "pending")
        ok, delete = self._erase(204)
        self.assertTrue(ok)
        delete.assert_called_once()

    def test_a_failed_first_attempt_is_still_erased_at_horilla(self):
        self.row.status, self.row.attempts, self.row.sent_at = "pending", 1, None
        with patch("base.registration.client.requests.delete") as delete:
            delete.return_value.status_code = 204
            self.assertTrue(client.erase_remote(self.row))
            delete.assert_called_once()

    def test_a_send_that_finishes_after_deletion_does_not_bring_the_details_back(self):
        def delete_while_sending(*args, **kwargs):
            InstallRegistration.objects.get(
                pk=self.row.pk
            ).forget()  # the admin deletes mid-send
            response = MagicMock()
            response.status_code = 202
            return response

        with patch("base.registration.client._post", side_effect=delete_while_sending):
            client.send_registration(self.row)
        stored = InstallRegistration.objects.get(pk=self.row.pk)
        self.assertEqual(
            (stored.email, stored.full_name, stored.company_name), ("", "", "")
        )
        self.assertFalse(stored.is_complete)
        self.assertEqual(stored.status, "pending")
        self.assertIsNone(stored.sent_at)

    def test_a_stale_copy_sent_after_deletion_posts_nothing(self):
        stale = InstallRegistration.objects.get(pk=self.row.pk)
        InstallRegistration.objects.get(pk=self.row.pk).forget()
        with patch("base.registration.client._post") as post:
            self.assertFalse(client.send_registration(stale))
            post.assert_not_called()

    def test_forgetting_clears_the_details_and_the_identity(self):
        token, iid = self.row.deletion_token, self.row.installation_id
        self.row.required = True
        self.row.forget()
        self.row.refresh_from_db()
        self.assertEqual(
            (self.row.email, self.row.full_name, self.row.company_name), ("", "", "")
        )
        self.assertFalse(self.row.is_complete)
        self.assertFalse(self.row.required)
        self.assertNotEqual(self.row.installation_id, iid)
        self.assertEqual(self.row.deletion_token, "")
        self.row.record(DETAILS, MagicMock(get_username=lambda: "root"))
        self.assertNotEqual(self.row.deletion_token, token)


class WizardTemplateTests(SimpleTestCase):
    """The link that opens the registration step sits inside a form that swaps with outerHTML.
    htmx inherits that, so without its own swap mode the link replaces the whole wizard card, the
    card loses its id, and the next button finds no target and does nothing."""

    def test_the_continue_link_swaps_inside_the_card_whatever_the_form_around_it_does(
        self,
    ):
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        for rel in (
            "templates/initialize_database/horilla_job_position_form.html",
            "horilla_theme/templates/initialize_database/horilla_job_position_form.html",
        ):
            with self.subTest(template=rel):
                text = (root / rel).read_text()
                link = re.search(
                    r"<(?:a|button)[^>]*registration-wizard[^>]*>", text, re.S
                )
                self.assertIsNotNone(link)
                self.assertIn('hx-target="#ohAuthCard"', link.group(0))
                self.assertIn('hx-swap="innerHTML"', link.group(0))


class WebBase(TestCase):
    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        sender = patch("base.registration.client.send_in_background")
        self.sender = sender.start()
        self.addCleanup(sender.stop)
        self.company = Company.objects.create(
            company="Acme Ltd", hq=True, country="India"
        )
        self.admin = HorillaUser.objects.create_superuser(
            username="root", email="root@acme.example", password="pw-not-real"
        )
        make_employee(company=self.company, email="root@acme.example", user=self.admin)
        self.staff = HorillaUser.objects.create_user(
            username="staff", email="s@acme.example", password="pw-not-real"
        )
        make_employee(company=self.company, email="s@acme.example", user=self.staff)


class WizardStepTests(WebBase):
    url = "registration-wizard"

    def test_the_step_makes_registration_required_and_prefills_the_company(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse(self.url), headers=HX)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Acme Ltd")
        self.assertTrue(InstallRegistration.load().required)

    def test_a_valid_submission_is_saved_and_sent(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse(self.url), DETAILS, headers=HX)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["HX-Redirect"], "/")
        row = InstallRegistration.load()
        self.assertTrue(row.is_complete)
        self.assertEqual(row.email, "asha@acme.example")
        self.assertEqual(row.accepted_by, "root")
        self.sender.assert_called_once()

    def test_the_notice_must_be_acknowledged_and_the_required_fields_filled(self):
        self.client.force_login(self.admin)
        for drop in ("accept_notice", "email", "full_name", "company_name", "country"):
            with self.subTest(missing=drop):
                data = {k: v for k, v in DETAILS.items() if k != drop}
                response = self.client.post(reverse(self.url), data, headers=HX)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(InstallRegistration.load().is_complete)
        self.sender.assert_not_called()

    def test_a_registration_made_under_the_previous_notice_stays_complete(self):
        """2026-12-21 only removed the optional checkbox: nobody is sent back to the form or gated after upgrading."""
        from django.utils import timezone

        row = InstallRegistration.load()
        row.record(DETAILS, MagicMock(get_username=lambda: "root"))
        row.notice_version = "2026-12-20"
        row.save()
        self.assertTrue(InstallRegistration.load().is_complete)
        row.notice_version = "draft-1"
        row.save()
        self.assertFalse(
            InstallRegistration.load().is_complete
        )  # an older, different notice does not count

    def test_the_form_has_no_contact_checkbox_and_the_notice_says_how_to_stop(self):
        """2.6.3: the optional "contact me" box is gone; the notice says Horilla may write about support and services."""
        self.client.force_login(self.admin)
        page = self.client.get(reverse("registration-page")).content.decode()
        self.assertNotIn("contact_ok", page)
        self.assertNotIn("Contact me about", page)
        self.assertNotIn("tick the box", page)
        self.assertIn("We may also email you about support and services", page)
        self.assertIn("write to support@horilla.com to stop", page)
        self.client.post(reverse(self.url), {**DETAILS, "contact_ok": "on"}, headers=HX)
        self.assertFalse(
            InstallRegistration.load().contact_ok
        )  # a posted value is ignored

    def test_a_non_superuser_cannot_use_it(self):
        self.client.force_login(self.staff)
        self.client.post(reverse(self.url), DETAILS, headers=HX)
        self.assertFalse(InstallRegistration.load().is_complete)

    def test_it_is_skipped_where_registration_does_not_apply(self):
        self.client.force_login(self.admin)
        with override_settings(HORILLA_REGISTRATION=False):
            response = self.client.get(reverse(self.url), headers=HX)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["HX-Redirect"], "/")
        self.assertFalse(InstallRegistration.load().required)


class GateTests(WebBase):
    def _require(self, complete=False):
        row = InstallRegistration.load()
        row.required = True
        row.save()
        if complete:
            row.record(DETAILS, self.admin)

    def test_a_new_installation_is_sent_to_the_form_until_it_registers(self):
        self._require()
        self.client.force_login(self.admin)
        response = self.client.get("/")
        self.assertRedirects(
            response, reverse("registration-page"), fetch_redirect_response=False
        )
        htmx = self.client.get("/", headers=HX)
        self.assertEqual(htmx["HX-Redirect"], reverse("registration-page"))

    def test_the_form_api_and_sign_out_stay_reachable(self):
        self._require()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("registration-page")).status_code, 200)
        for path in ("/api/v1/anything/", "/static/x.css", "/logout/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertNotEqual(
                    response.get("Location"), reverse("registration-page")
                )

    def test_the_gate_opens_once_the_form_is_submitted_even_offline(self):
        self._require(complete=True)
        self.assertEqual(InstallRegistration.load().status, "pending")
        self.client.force_login(self.admin)
        response = self.client.get("/")
        self.assertNotEqual(response.get("Location"), reverse("registration-page"))

    def test_other_users_and_existing_installations_are_not_gated(self):
        self._require()
        self.client.force_login(self.staff)
        self.assertNotEqual(
            self.client.get("/").get("Location"), reverse("registration-page")
        )
        InstallRegistration.objects.all().delete()
        self.client.force_login(self.admin)
        self.assertNotEqual(
            self.client.get("/").get("Location"), reverse("registration-page")
        )

    def test_a_new_notice_version_asks_again(self):
        self._require(complete=True)
        InstallRegistration.objects.update(notice_version="older")
        self.client.force_login(self.admin)
        self.assertRedirects(
            self.client.get("/"),
            reverse("registration-page"),
            fetch_redirect_response=False,
        )

    def test_a_broken_gate_fails_open(self):
        self._require()
        self.client.force_login(self.admin)
        with patch.object(InstallRegistration, "load", side_effect=RuntimeError("db")):
            response = self.client.get("/")
        self.assertNotEqual(response.get("Location"), reverse("registration-page"))

    def test_nothing_is_gated_where_registration_does_not_apply(self):
        self._require()
        self.client.force_login(self.admin)
        with override_settings(HORILLA_REGISTRATION=False):
            response = self.client.get("/")
        self.assertNotEqual(response.get("Location"), reverse("registration-page"))


class BannerAndPageTests(WebBase):
    def _banner(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return registration_banner(request)["show_registration_reminder"]

    def test_existing_installations_get_a_reminder_until_they_register(self):
        self.assertTrue(self._banner(self.admin))
        InstallRegistration.load().record(DETAILS, self.admin)
        self.assertFalse(self._banner(self.admin))

    def test_only_superusers_see_it_and_not_where_it_does_not_apply(self):
        self.assertFalse(self._banner(self.staff))
        with override_settings(HORILLA_REGISTRATION=False):
            self.assertFalse(self._banner(self.admin))

    def test_the_reminder_can_be_dismissed_for_the_session(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("dashboard")).content.decode()
        self.assertIn('id="rg-remind"', html)
        self.assertIn("sessionStorage", html)
        self.assertIn(reverse("registration-page"), html)

    def test_the_reminder_is_not_shown_on_the_registration_page_itself(self):
        request = RequestFactory().get("/registration/")
        request.user = self.admin
        self.assertFalse(registration_banner(request)["show_registration_reminder"])

    def test_the_settings_menu_has_one_privacy_group_with_the_registration_entry(self):
        from horilla.menu import settings_menu

        privacy = [
            cls
            for cls in settings_menu._entries
            if str(getattr(cls, "title", "")) == "Privacy"
        ]
        self.assertEqual(len(privacy), 1)
        labels = [str(item["label"]) for item in privacy[0].items]
        self.assertIn("Privacy & Product Insights", labels)
        self.assertIn("Register This Installation", labels)

    def test_the_settings_page_saves_and_shows_the_state(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("registration-page"), DETAILS)
        self.assertRedirects(response, reverse("registration-page"))
        page = self.client.get(reverse("registration-page"))
        self.assertContains(page, "saved on this installation")
        self.assertContains(page, "Saved, not yet sent")
        self.sender.assert_called_once()

    def test_where_registration_is_off_the_page_has_no_form_and_stores_nothing(self):
        self.client.force_login(self.admin)
        url = reverse("registration-page")
        with override_settings(HORILLA_REGISTRATION=False):
            page = self.client.get(url)
            self.assertContains(page, "Registration is not active here")
            self.assertNotContains(page, 'name="full_name"')
            self.assertNotContains(page, 'class="rg-actions"')
            response = self.client.post(url, DETAILS)
            self.assertRedirects(response, url)
        row = InstallRegistration.load()
        self.assertFalse(row.is_complete)
        self.assertEqual((row.full_name, row.email), ("", ""))
        self.sender.assert_not_called()

    def test_switching_registration_off_keeps_an_earlier_registration_unchanged(self):
        InstallRegistration.load().record(DETAILS, self.admin)
        InstallRegistration.objects.update(status="sent")
        self.client.force_login(self.admin)
        url = reverse("registration-page")
        with override_settings(HORILLA_REGISTRATION=False):
            self.client.post(url, {**DETAILS, "full_name": "Somebody Else"})
            page = self.client.get(url)
            self.assertContains(page, "email support@horilla.com")
            self.assertNotContains(page, "update the details below")
            self.assertNotContains(page, "Delete My Registration")
        with override_settings(
            HORILLA_REGISTRATION=False, HORILLA_REGISTRATION_ALLOW_DELETE=True
        ):
            self.assertContains(self.client.get(url), "Delete My Registration")
        row = InstallRegistration.load()
        self.assertEqual((row.full_name, row.status), (DETAILS["full_name"], "sent"))

    def test_mistakes_are_shown_next_to_the_field_and_marked_for_assistive_technology(
        self,
    ):
        self.client.force_login(self.admin)
        page = self.client.post(
            reverse("registration-page"),
            {**DETAILS, "email": "nope", "accept_notice": ""},
        )
        html = page.content.decode()
        self.assertContains(
            page, 'class="rg-error"', count=2
        )  # the email and the notice
        self.assertContains(page, "Please fix 2 fields below.")
        self.assertContains(page, 'role="alert"')
        self.assertRegex(html, r'<input[^>]*name="email"[^>]*aria-invalid="true"')
        self.assertNotRegex(html, r'<input[^>]*name="full_name"[^>]*aria-invalid')
        self.assertFalse(InstallRegistration.load().is_complete)

    def test_the_form_gives_browsers_hints_and_marks_required_fields(self):
        self.client.force_login(self.admin)
        html = self.client.get(reverse("registration-page")).content.decode()
        for hint in (
            'autocomplete="name"',
            'autocomplete="email"',
            'autocomplete="organization"',
            'autocomplete="country-name"',
            'autocomplete="tel"',
        ):
            self.assertIn(hint, html)
        self.assertIn("Optional", html)  # the phone field says so
        self.assertNotIn(
            "oh-input", html.split('class="rg"', 1)[1]
        )  # one visual language inside the form

    def test_the_wizard_step_keeps_the_notice_collapsed_and_the_page_opens_it(self):
        self.client.force_login(self.admin)
        wizard = self.client.get(
            reverse("registration-wizard"), headers=HX
        ).content.decode()
        page = self.client.get(reverse("registration-page")).content.decode()
        self.assertNotRegex(wizard, r'<details class="rg-notice" open')
        self.assertRegex(page, r'<details class="rg-notice" open')
        self.assertIn("Finish Setup", wizard)

    def test_the_settings_page_is_for_superusers(self):
        self.client.force_login(self.staff)
        self.client.post(reverse("registration-page"), DETAILS)
        self.assertFalse(InstallRegistration.load().is_complete)

    @override_settings(HORILLA_REGISTRATION_ALLOW_DELETE=True)
    def test_deleting_the_registration_forgets_it_only_when_horilla_confirmed(self):
        InstallRegistration.load().record(DETAILS, self.admin)
        InstallRegistration.objects.update(status="sent")
        self.client.force_login(self.admin)
        with patch("base.registration.client.erase_remote", return_value=False):
            self.client.post(reverse("registration-delete"))
        self.assertTrue(InstallRegistration.load().is_complete)
        with patch("base.registration.client.erase_remote", return_value=True):
            self.client.post(reverse("registration-delete"))
        row = InstallRegistration.load()
        self.assertFalse(row.is_complete)
        self.assertEqual(row.email, "")

    @override_settings(HORILLA_REGISTRATION_ALLOW_DELETE=True)
    def test_deleting_needs_a_post_and_a_superuser(self):
        InstallRegistration.load().record(DETAILS, self.admin)
        self.client.force_login(self.admin)
        with patch("base.registration.client.erase_remote", return_value=True) as erase:
            self.client.get(reverse("registration-delete"))
            erase.assert_not_called()
        self.client.force_login(self.staff)
        with patch("base.registration.client.erase_remote", return_value=True) as erase:
            self.client.post(reverse("registration-delete"))
            erase.assert_not_called()
        self.assertTrue(InstallRegistration.load().is_complete)

    def test_finishing_the_company_step_marks_registration_required(self):
        InstallRegistration.objects.all().delete()
        client.mark_required()
        self.assertTrue(InstallRegistration.load().required)
        with override_settings(HORILLA_REGISTRATION=False):
            InstallRegistration.objects.all().delete()
            client.mark_required()
            self.assertIsNone(InstallRegistration.load(create=False))


class SupportClientTests(TestCase):
    """Writing to the Horilla team: who may, what leaves, how each answer is understood."""

    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, MagicMock(get_username=lambda: "root"))
        self.row.status = "sent"
        self.row.save()

    def _send(self, status=202, body=None, error=None, **kw):
        post = MagicMock()
        if error:
            post.side_effect = error
        else:
            post.return_value.status_code = status
            post.return_value.json.return_value = body if body is not None else {}
        with patch("base.registration.client.requests.post", post):
            return (
                client.send_support(
                    self.row,
                    "problem",
                    "Payroll export is empty",
                    "The export is empty since the upgrade.",
                    **kw,
                ),
                post,
            )

    def test_what_is_sent_and_how(self):
        result, post = self._send(202, {"reference": "HS-000123"})
        self.assertEqual(result, {"ok": True, "reference": "HS-000123"})
        args, kwargs = post.call_args
        self.assertTrue(args[0].endswith("/v1/support"))
        self.assertEqual(
            kwargs["headers"],
            {
                "X-Horilla-Installation-Id": str(self.row.installation_id),
                "X-Horilla-Deletion-Token": self.row.deletion_token,
            },
        )
        self.assertEqual(
            set(kwargs["json"]),
            {"schema_version", "topic", "subject", "message", "horilla_version"},
        )
        self.assertNotIn(
            self.row.deletion_token, str(kwargs["json"])
        )  # the token is a header, never in the body
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["verify"])

    def test_each_answer_is_understood(self):
        cases = [
            (409, {"error": "email_not_confirmed"}, "email_not_confirmed"),
            (404, {"error": "not_registered"}, "not_registered"),
            (403, {"error": "wrong_token"}, "wrong_token"),
            (429, {"error": "too_many"}, "too_many"),
            (400, {"error": "invalid"}, "server"),
            (500, {}, "server"),
            (418, {"error": "something unknown"}, "server"),
        ]
        for status, body, expected in cases:
            with self.subTest(status=status):
                self.assertEqual(
                    self._send(status, body)[0], {"ok": False, "error": expected}
                )

    def test_offline_is_reported_at_once_and_nothing_is_queued(self):
        self.assertEqual(
            self._send(error=OSError("down"))[0], {"ok": False, "error": "network"}
        )
        self.assertFalse(hasattr(self.row, "queued"))

    def test_an_answer_that_is_not_json_does_not_crash(self):
        post = MagicMock()
        post.return_value.status_code = 202
        post.return_value.json.side_effect = ValueError("not json")
        with patch("base.registration.client.requests.post", post):
            self.assertEqual(
                client.send_support(
                    self.row,
                    "question",
                    "Hello there",
                    "A question that is long enough.",
                ),
                {"ok": True, "reference": ""},
            )

    def test_nothing_is_sent_without_a_registration_that_arrived(self):
        with patch("base.registration.client.requests.post") as post:
            self.row.status = "pending"
            self.assertEqual(
                client.send_support(
                    self.row,
                    "question",
                    "Hello there",
                    "A question that is long enough.",
                )["error"],
                "not_sent",
            )
            self.row.status = "rejected"
            self.assertEqual(
                client.send_support(
                    self.row,
                    "question",
                    "Hello there",
                    "A question that is long enough.",
                )["error"],
                "not_sent",
            )
            InstallRegistration.objects.all().delete()
            self.assertEqual(
                client.send_support(
                    InstallRegistration.load(),
                    "question",
                    "Hello there",
                    "A question that is long enough.",
                )["error"],
                "not_registered",
            )
            self.assertEqual(
                client.send_support(
                    None, "question", "Hello there", "A question that is long enough."
                )["error"],
                "not_registered",
            )
            post.assert_not_called()

    def test_nothing_is_sent_where_registration_does_not_apply(self):
        with override_settings(HORILLA_REGISTRATION=False), patch(
            "base.registration.client.requests.post"
        ) as post:
            self.assertEqual(
                client.send_support(
                    self.row,
                    "question",
                    "Hello there",
                    "A question that is long enough.",
                )["error"],
                "not_active",
            )
            post.assert_not_called()

    def test_a_staging_address_moves_both_together(self):
        with override_settings(
            HORILLA_REGISTRATION_URL="https://staging.example.org/v1/registrations"
        ):
            self.assertEqual(
                client._support_url(), "https://staging.example.org/v1/support"
            )
        self.assertEqual(
            client._support_url(), "https://telemetry.horilla.com/v1/support"
        )


class SupportViewTests(WebBase):
    url = "support-page"
    GOOD = {
        "topic": "problem",
        "subject": "Payroll export is empty",
        "message": "The payroll export downloads an empty file since the upgrade.",
    }

    def sent_registration(self):
        row = InstallRegistration.load()
        row.record(DETAILS, self.admin)
        row.status = "sent"
        row.save()
        return row

    def test_only_a_superuser_may_use_it(self):
        self.sent_registration()
        self.client.force_login(self.staff)
        with patch("base.registration.client.send_support") as send:
            self.client.post(reverse(self.url), self.GOOD)
            send.assert_not_called()
        self.assertEqual(SupportMessage.objects.count(), 0)

    def test_the_page_explains_what_is_missing(self):
        self.client.force_login(self.admin)
        with override_settings(HORILLA_REGISTRATION=False):
            self.assertContains(self.client.get(reverse(self.url)), "not active here")
        page = self.client.get(reverse(self.url))
        self.assertContains(page, "Register this installation first")
        self.assertContains(page, reverse("registration-page"))
        self.assertNotContains(page, 'name="subject"')
        row = InstallRegistration.load()
        row.record(DETAILS, self.admin)
        self.assertContains(
            self.client.get(reverse(self.url)), "has not reached Horilla yet"
        )

    def test_the_form_shows_where_the_answer_goes(self):
        self.sent_registration()
        self.client.force_login(self.admin)
        page = self.client.get(reverse(self.url))
        self.assertContains(page, DETAILS["email"])
        for name in ('name="topic"', 'name="subject"', 'name="message"'):
            self.assertContains(page, name)
        self.assertContains(page, "No HR data is sent")

    def test_sending_a_message(self):
        row = self.sent_registration()
        self.client.force_login(self.admin)
        with patch(
            "base.registration.client.send_support",
            return_value={"ok": True, "reference": "HS-000042"},
        ) as send:
            response = self.client.post(reverse(self.url), self.GOOD)
        self.assertRedirects(response, reverse(self.url))
        send.assert_called_once()
        self.assertEqual(
            send.call_args.args[1:],
            ("problem", "Payroll export is empty", self.GOOD["message"]),
        )
        saved = SupportMessage.objects.get()
        self.assertEqual(
            (saved.reference, saved.subject, saved.sent_by),
            ("HS-000042", "Payroll export is empty", "root"),
        )
        self.assertFalse(
            any(
                self.GOOD["message"] in str(getattr(saved, f.name))
                for f in saved._meta.fields
            )
        )  # the text is not kept here
        self.assertContains(self.client.get(reverse(self.url)), "HS-000042")

    def test_mistakes_are_shown_and_nothing_is_sent(self):
        self.sent_registration()
        self.client.force_login(self.admin)
        with patch("base.registration.client.send_support") as send:
            page = self.client.post(
                reverse(self.url), {"topic": "", "subject": "abc", "message": "short"}
            )
            send.assert_not_called()
        html = page.content.decode()
        self.assertContains(page, "Please fix 3 fields below.")
        self.assertRegex(html, r'<input[^>]*name="subject"[^>]*aria-invalid="true"')
        self.assertEqual(SupportMessage.objects.count(), 0)

    def test_a_failure_is_explained_and_the_text_is_kept(self):
        self.sent_registration()
        self.client.force_login(self.admin)
        cases = {
            "network": "Nothing was sent",
            "email_not_confirmed": "confirm your email",
            "too_many": "several messages today",
            "wrong_token": "could not verify",
        }
        for code, text in cases.items():
            with self.subTest(code=code), patch(
                "base.registration.client.send_support",
                return_value={"ok": False, "error": code},
            ):
                page = self.client.post(reverse(self.url), self.GOOD)
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, text)
                self.assertContains(
                    page, "downloads an empty file"
                )  # what they wrote is still in the box
        self.assertEqual(SupportMessage.objects.count(), 0)

    def test_nothing_is_sent_when_the_installation_is_not_ready(self):
        self.client.force_login(self.admin)
        with patch("base.registration.client.send_support") as send:
            self.client.post(reverse(self.url), self.GOOD)
            send.assert_not_called()

    def test_the_menu_has_a_support_group(self):
        from horilla.menu import settings_menu

        groups = [
            cls
            for cls in settings_menu._entries
            if str(getattr(cls, "title", "")) == "Support"
        ]
        self.assertEqual(len(groups), 1)
        self.assertEqual(
            [str(i["label"]) for i in groups[0].items], ["Contact support"]
        )


class ChatClientTests(TestCase):
    def setUp(self):
        patcher = _active()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.row = InstallRegistration.load()
        self.row.record(DETAILS, MagicMock(get_username=lambda: "root"))
        self.row.status = "sent"
        self.row.save()

    def _call(self, fn, status, body=None, error=None, *args):
        request = MagicMock()
        if error:
            request.side_effect = error
        else:
            request.return_value.status_code = status
            request.return_value.json.return_value = body if body is not None else {}
            request.return_value.raw.read.return_value = json.dumps(
                body if body is not None else {}
            ).encode()
        with patch("base.registration.client.requests.request", request):
            return fn(self.row, *args), request

    def test_the_states(self):
        self.assertEqual(client.chat_state(self.row), "ready")
        self.row.status = "pending"
        self.assertEqual(client.chat_state(self.row), "unsent")
        self.assertEqual(client.chat_state(None), "unregistered")
        with override_settings(HORILLA_REGISTRATION=False):
            self.assertEqual(client.chat_state(self.row), "inactive")

    def test_fetching_the_conversation(self):
        messages = [
            {
                "id": 1,
                "at": "2026-12-19T10:00:00+00:00",
                "from": "me",
                "author": "Asha",
                "body": "hi",
            }
        ]
        result, request = self._call(client.chat_fetch, 200, {"messages": messages})
        self.assertEqual(result, {"ok": True, "messages": messages})
        args, kwargs = request.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].endswith("/v1/chat"))
        self.assertEqual(kwargs["params"], {"after": 0})
        self.assertEqual(
            kwargs["headers"],
            {
                "X-Horilla-Installation-Id": str(self.row.installation_id),
                "X-Horilla-Deletion-Token": self.row.deletion_token,
            },
        )
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(kwargs["verify"])

    def test_sending_a_message(self):
        result, request = self._call(
            client.chat_send, 202, {"id": 5}, None, "Hello team"
        )
        self.assertEqual(result, {"ok": True})
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(kwargs["json"], {"schema_version": 1, "body": "Hello team"})
        self.assertNotIn(
            self.row.deletion_token, str(kwargs["json"])
        )  # the token is a header

    def test_each_answer_is_understood(self):
        for status, body, expected in (
            (409, {"error": "email_not_confirmed"}, "email_not_confirmed"),
            (404, {"error": "not_registered"}, "not_registered"),
            (403, {"error": "wrong_token"}, "wrong_token"),
            (429, {"error": "too_many"}, "too_many"),
            (500, {}, "server"),
            (400, {"error": "invalid"}, "server"),
        ):
            with self.subTest(status=status):
                self.assertEqual(
                    self._call(client.chat_send, status, body, None, "hi")[0],
                    {"ok": False, "error": expected},
                )
                self.assertEqual(
                    self._call(client.chat_fetch, status, body)[0],
                    {"ok": False, "error": expected},
                )
        self.assertEqual(
            self._call(client.chat_send, 0, None, OSError("down"), "hi")[0],
            {"ok": False, "error": "network"},
        )
        self.assertEqual(
            self._call(client.chat_fetch, 200, {"messages": "not a list"})[0],
            {"ok": False, "error": "server"},
        )

    def test_nothing_goes_out_when_the_installation_is_not_ready(self):
        self.row.status = "pending"
        with patch("base.registration.client.requests.request") as request:
            self.assertEqual(
                client.chat_send(self.row, "hi"), {"ok": False, "error": "not_sent"}
            )
            self.assertEqual(
                client.chat_fetch(self.row), {"ok": False, "error": "not_sent"}
            )
            self.assertEqual(
                client.chat_fetch(None), {"ok": False, "error": "not_registered"}
            )
            request.assert_not_called()


class ChatWindowTests(WebBase):
    MESSAGES = [
        {
            "id": 1,
            "at": "2026-12-19T10:00:00+00:00",
            "from": "me",
            "author": "Asha Rao",
            "body": "Our <b>payroll</b> export is empty.",
        },
        {
            "id": 2,
            "at": "2026-12-19T10:05:00+00:00",
            "from": "team",
            "author": "Horilla team",
            "body": "Thanks, looking into it.",
        },
    ]

    def ready(self):
        row = InstallRegistration.load()
        row.record(DETAILS, self.admin)
        row.status = "sent"
        row.save()
        return row

    def fetch_ok(self):
        return patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": True, "messages": self.MESSAGES},
        )

    def test_only_a_superuser_may_use_it(self):
        self.ready()
        self.client.force_login(self.staff)
        with patch("base.registration.client.chat_send") as send, patch(
            "base.registration.client.chat_fetch"
        ) as fetch:
            self.client.post(reverse("chat-send"), {"body": "hi"})
            self.client.get(reverse("chat-panel"))
            self.client.get(reverse("chat-messages"))
            send.assert_not_called()
            fetch.assert_not_called()

    def test_the_window_shows_the_conversation_escaped(self):
        self.ready()
        self.client.force_login(self.admin)
        with self.fetch_ok():
            page = self.client.get(reverse("chat-panel"))
        self.assertContains(page, "Chat with Horilla")
        self.assertContains(page, "Our &lt;b&gt;payroll&lt;/b&gt; export is empty.")
        self.assertNotContains(page, "<b>payroll</b>")
        self.assertContains(page, "Horilla team")
        self.assertContains(page, "<b>You</b>")
        self.assertContains(page, 'name="body"')
        self.assertContains(page, 'hx-trigger="every 15s"')
        self.assertNotContains(page, "disabled")

    def test_an_empty_conversation_invites_the_first_message(self):
        self.ready()
        self.client.force_login(self.admin)
        with patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": True, "messages": []},
        ):
            self.assertContains(self.client.get(reverse("chat-panel")), "Say hello")

    def test_a_window_that_cannot_chat_says_why_and_disables_the_box(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("chat-panel"))  # not registered
        self.assertContains(page, "Register this installation first")
        self.assertContains(page, "disabled")
        self.assertNotContains(page, "Say hello")
        row = self.ready()
        with patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": False, "error": "email_not_confirmed"},
        ):
            self.assertContains(
                self.client.get(reverse("chat-panel")), "confirm your email"
            )

    def test_a_failed_poll_leaves_the_screen_alone(self):
        self.ready()
        self.client.force_login(self.admin)
        for error in ("network", "server", "too_many"):
            with self.subTest(error=error), patch(
                "base.registration.client.chat_fetch",
                return_value={"ok": False, "error": error},
            ):
                self.assertEqual(
                    self.client.get(reverse("chat-messages")).status_code, 204
                )
        with self.fetch_ok():
            self.assertContains(
                self.client.get(reverse("chat-messages")), "Thanks, looking into it."
            )
        with patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": False, "error": "email_not_confirmed"},
        ):
            self.assertContains(
                self.client.get(reverse("chat-messages")), "confirm your email"
            )

    def test_sending(self):
        self.ready()
        self.client.force_login(self.admin)
        with patch(
            "base.registration.client.chat_send", return_value={"ok": True}
        ) as send, self.fetch_ok():
            page = self.client.post(reverse("chat-send"), {"body": "  Hello team  "})
        send.assert_called_once()
        self.assertEqual(send.call_args.args[1], "Hello team")
        self.assertContains(page, "Thanks, looking into it.")
        self.assertNotContains(page, "rg-chat-note")

    def test_a_blank_or_too_long_message_is_not_sent(self):
        self.ready()
        self.client.force_login(self.admin)
        for body in ("   ", "", "x" * 1001):
            with self.subTest(length=len(body)), patch(
                "base.registration.client.chat_send"
            ) as send, self.fetch_ok():
                page = self.client.post(reverse("chat-send"), {"body": body})
                send.assert_not_called()
                self.assertContains(page, "Write a message of up to 1000 characters.")

    def test_a_failed_send_is_explained(self):
        self.ready()
        self.client.force_login(self.admin)
        for error, text in (
            ("network", "Nothing was sent"),
            ("too_many", "lot of messages"),
            ("email_not_confirmed", "confirm your email"),
        ):
            with self.subTest(error=error), patch(
                "base.registration.client.chat_send",
                return_value={"ok": False, "error": error},
            ), self.fetch_ok():
                self.assertContains(
                    self.client.post(reverse("chat-send"), {"body": "hello there"}),
                    text,
                )

    def test_the_methods_are_fixed(self):
        self.ready()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("chat-send")).status_code, 405)
        self.assertEqual(self.client.post(reverse("chat-panel")).status_code, 405)
        self.assertEqual(self.client.post(reverse("chat-messages")).status_code, 405)

    def _menu_page(self, user):
        """A page both kinds of user can open that carries the navbar, so an absence is not just a missing menu."""
        self.client.force_login(user)
        response = self.client.get(reverse("employee-profile"), follow=True)
        page = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Logout", page)  # the profile menu itself is there
        return page

    def test_the_profile_menu_and_the_window_are_for_administrators_only(self):
        admin_page = self._menu_page(self.admin)
        for text in (
            "Chat with Horilla",
            'id="rg-chat"',
            "window.rgChat",
        ):
            self.assertIn(text, admin_page)
        self.assertIn(reverse("support-page"), admin_page)
        staff_page = self._menu_page(self.staff)
        for text in (
            "Chat with Horilla",
            'id="rg-chat"',
            "window.rgChat",
        ):
            self.assertNotIn(text, staff_page)
        self.assertNotIn(reverse("support-page"), staff_page)
        with override_settings(HORILLA_REGISTRATION=False):
            off_page = self._menu_page(self.admin)
        for text in ("Chat with Horilla", 'id="rg-chat"'):
            self.assertNotIn(text, off_page)
        self.assertNotIn(reverse("support-page"), off_page)

    def test_administrators_get_a_chat_button_nobody_else_does(self):
        """The button is always on the page for administrators, so they need not open the profile menu."""
        self.assertIn('id="rg-chat-open"', self._menu_page(self.admin))
        self.assertNotIn('id="rg-chat-open"', self._menu_page(self.staff))
        with override_settings(HORILLA_REGISTRATION=False):
            self.assertNotIn('id="rg-chat-open"', self._menu_page(self.admin))

    def test_every_user_sees_the_documentation_link(self):
        """Documentation is for everyone: staff, administrators, and installs with registration off."""
        pages = [self._menu_page(self.admin), self._menu_page(self.staff)]
        with override_settings(HORILLA_REGISTRATION=False):
            pages.append(self._menu_page(self.staff))
            pages.append(self._menu_page(self.admin))
        for page in pages:
            self.assertIn('href="https://docs.horilla.com"', page)
            self.assertIn("Documentation", page)
            self.assertIn('rel="noopener noreferrer"', page)

    def test_the_context_flag_is_for_superusers_only(self):
        def flag(user):
            request = RequestFactory().get("/")
            request.user = user
            return registration_banner(request)["show_support_chat"]

        self.assertTrue(flag(self.admin))
        self.assertFalse(flag(self.staff))
        with override_settings(HORILLA_REGISTRATION=False):
            self.assertFalse(flag(self.admin))

    def test_the_menu_entries_stay_on_the_registration_page(self):
        self.client.force_login(self.admin)
        page = self.client.get(reverse("registration-page")).content.decode()
        self.assertIn("Chat with Horilla", page)
        self.assertNotIn(
            "Register this installation</strong>", page
        )  # the reminder itself is still hidden there
        self.assertTrue(
            registration_banner(self._request("/registration/"))["show_support_chat"]
        )

    def _request(self, path):
        request = RequestFactory().get(path)
        request.user = self.admin
        return request


class ChatLinkTests(TestCase):
    """Links in a message from Horilla: clickable only when they lead to Horilla's own places."""

    def render(self, text):
        from base.templatetags.registration_tags import chat_links

        return str(chat_links(text))

    def test_horilla_links_become_links_that_open_in_a_new_tab(self):
        for url in (
            "https://docs.horilla.com",
            "https://docs.horilla.com/hr/install",
            "https://github.com/horilla/horilla-hr/releases",
            "https://hub.docker.com/r/horilla/horilla-hr",
        ):
            with self.subTest(url=url):
                html = self.render(f"More: {url}")
                self.assertIn(
                    f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>',
                    html,
                )

    def test_other_addresses_stay_plain_text(self):
        for url in (
            "https://evil.example/phish",
            "https://docs.horilla.com.evil.example/x",
            "https://github.com/someone-else/repo",
            "http://docs.horilla.com",
            "javascript:alert(1)",
            "https://hub.docker.com/r/other/image",
        ):
            with self.subTest(url=url):
                self.assertNotIn("<a ", self.render(f"see {url} now"))

    def test_the_text_is_escaped_first_and_trailing_punctuation_is_left_outside(self):
        html = self.render(
            "<script>alert(1)</script> read https://docs.horilla.com. Thanks"
        )
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn(">https://docs.horilla.com</a>. Thanks", html)
        self.assertEqual(
            self.render(
                '"><img src=x onerror=alert(1)> https://docs.horilla.com/"onmouseover="x'
            ).count("<a "),
            1,
        )
        self.assertNotIn(
            'onmouseover="x"', self.render('https://docs.horilla.com/"onmouseover="x')
        )
        self.assertEqual(self.render(None), "")


class ChatAssistantWindowTests(WebBase):
    def test_the_assistants_messages_are_labelled_and_the_administrators_are_not_linked(
        self,
    ):
        row = InstallRegistration.load()
        row.record(DETAILS, self.admin)
        row.status = "sent"
        row.save()
        self.client.force_login(self.admin)
        messages = [
            {
                "id": 1,
                "at": "2026-12-19T10:00:00+00:00",
                "from": "me",
                "author": "Asha",
                "body": "see https://docs.horilla.com please",
            },
            {
                "id": 2,
                "at": "2026-12-19T10:00:01+00:00",
                "from": "team",
                "author": "Horilla assistant",
                "bot": True,
                "body": "Read the guide.\n\nMore: https://docs.horilla.com",
            },
            {
                "id": 3,
                "at": "2026-12-19T10:05:00+00:00",
                "from": "team",
                "author": "Horilla team",
                "bot": False,
                "body": "Hello from a person",
            },
        ]
        with patch(
            "base.registration.client.chat_fetch",
            return_value={"ok": True, "messages": messages},
        ):
            page = self.client.get(reverse("chat-panel")).content.decode()
        self.assertEqual(
            page.count('class="rg-botflag"'), 1
        )  # only the assistant is marked automated
        self.assertIn("Horilla assistant", page)
        self.assertIn('<a href="https://docs.horilla.com" target="_blank"', page)
        self.assertEqual(
            page.count('<a href="https://docs.horilla.com" target'), 1
        )  # the administrator's own text is not turned into a link
        self.assertNotIn("usually within a working day", page)


class SettingsEntriesTests(WebBase):
    """Settings > Privacy > Register This Installation and Settings > Support > Contact support
    exist only where registration applies: a Cloud workspace must not open a page that says it
    is inactive, so the menu and the settings search both leave them out."""

    REGISTER = "Register This Installation"
    SUPPORT = "Contact support"

    def _request(self, user):
        request = RequestFactory().get("/settings/")
        request.user = user
        return request

    def _labels(self, user):
        from horilla.menu import get_settings_menu

        return [
            str(item["label"])
            for section in get_settings_menu(self._request(user))
            for item in section["items"]
        ]

    def _searchable(self, user):
        from base.templatetags.basefilters import settings_search_index

        entries = json.loads(settings_search_index({"request": self._request(user)}))
        return {entry["page"] for entry in entries}

    def test_an_administrator_sees_both_where_registration_applies(self):
        labels = self._labels(self.admin)
        self.assertIn(self.REGISTER, labels)
        self.assertIn(self.SUPPORT, labels)
        self.assertIn(self.REGISTER, self._searchable(self.admin))
        self.assertIn(self.SUPPORT, self._searchable(self.admin))

    @override_settings(HORILLA_REGISTRATION=False)
    def test_neither_is_offered_where_registration_is_switched_off(self):
        labels = self._labels(self.admin)
        self.assertNotIn(self.REGISTER, labels)
        self.assertNotIn(self.SUPPORT, labels)
        self.assertNotIn(self.REGISTER, self._searchable(self.admin))
        self.assertNotIn(self.SUPPORT, self._searchable(self.admin))

    @override_settings(HORILLA_REGISTRATION=False)
    def test_the_usage_statistics_page_stays_where_registration_is_off(self):
        self.assertIn("Privacy & Product Insights", self._labels(self.admin))

    @override_settings(HORILLA_EDITION="cloud")
    def test_a_hosted_edition_does_not_offer_them(self):
        self.assertNotIn(self.REGISTER, self._labels(self.admin))
        self.assertNotIn(self.SUPPORT, self._labels(self.admin))

    def test_an_ordinary_user_never_sees_them(self):
        self.assertNotIn(self.REGISTER, self._labels(self.staff))
        self.assertNotIn(self.SUPPORT, self._labels(self.staff))
        self.assertNotIn(self.REGISTER, self._searchable(self.staff))
