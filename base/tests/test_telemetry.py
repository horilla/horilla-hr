import ast
import inspect
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from base.telemetry.client import (
    build_heartbeat_payload,
    can_send_heartbeat,
    fetch_advisories,
    send_heartbeat,
)
from base.telemetry.models import HorillaTelemetrySettings
from base.telemetry.schema import (
    ALLOWED_KEYS,
    ANONYMOUS_KEYS,
    TELEMETRY_HOST,
    TERMS_VERSION,
)


class TelemetryModelTests(TestCase):
    def test_singleton_and_default_off(self):
        a = HorillaTelemetrySettings.load()
        b = HorillaTelemetrySettings.load()
        self.assertEqual(a.pk, b.pk)
        self.assertFalse(a.ping_enabled)
        self.assertIsNone(a.installation_id)

    def test_load_create_false_does_not_mint(self):
        self.assertIsNone(HorillaTelemetrySettings.load(create=False))
        HorillaTelemetrySettings.load()
        self.assertIsNotNone(HorillaTelemetrySettings.load(create=False))

    def test_ensure_id_stable(self):
        row = HorillaTelemetrySettings.load()
        first = row.ensure_installation_id()
        second = HorillaTelemetrySettings.load().ensure_installation_id()
        self.assertEqual(first, second)

    def test_env_id_must_be_uuid(self):
        with override_settings(HORILLA_INSTALLATION_ID="not-a-uuid"):
            row = HorillaTelemetrySettings.load()
            row.ensure_installation_id()
            self.assertIsNotNone(row.installation_id)

    def test_regenerate_changes_id(self):
        row = HorillaTelemetrySettings.load()
        old = row.ensure_installation_id()
        new = row.regenerate_installation_id()
        self.assertNotEqual(old, new)


class TelemetryPayloadTests(TestCase):
    def test_allowlist_only(self):
        row = HorillaTelemetrySettings.load()
        payload = build_heartbeat_payload(row)
        self.assertEqual(set(payload), ALLOWED_KEYS - ACCEPTANCE_KEYS)
        blob = json.dumps(payload)
        self.assertNotIn("@", blob)
        self.assertNotIn("postgres://", blob)
        self.assertNotIn("employee_name", blob)
        self.assertNotIn("SECRET_KEY", blob)

    def test_custom_app_not_listed(self):
        row = HorillaTelemetrySettings.load()
        with override_settings(APPS=["leave", "evil_custom"]):
            payload = build_heartbeat_payload(row)
        self.assertIn("leave", payload["enabled_modules"])
        self.assertNotIn("evil_custom", payload["enabled_modules"])
        self.assertLessEqual(len(payload["enabled_modules"]), 64)

    def test_installed_apps_not_unioned(self):
        row = HorillaTelemetrySettings.load()
        with override_settings(APPS=["leave"]):
            payload = build_heartbeat_payload(row)
        self.assertEqual(payload["enabled_modules"], ["leave"])


# Only present once the terms have been accepted (see _acceptance_facts in the client).
ACCEPTANCE_KEYS = frozenset({"terms_version", "terms_accepted_on"})

# The telemetry code is part of the core `base` app: base/telemetry/.
TELEMETRY_DIR = Path(__file__).resolve().parents[1] / "telemetry"


class TelemetryDialogStylesTests(SimpleTestCase):
    def test_the_dialog_stays_usable_while_the_product_tour_runs(self):
        """driver.js sets `.driver-active * { pointer-events: none }` for a brand-new
        administrator; without this rule the terms dialog could not be scrolled or clicked.
        """
        css = (
            Path(__file__).resolve().parents[1]
            / "static"
            / "base"
            / "telemetry"
            / "telemetry.css"
        ).read_text()
        compact = " ".join(css.split())
        self.assertIn(
            ".driver-active #tl-question, .driver-active #tl-question * { pointer-events: auto; }",
            compact,
        )


class TelemetryNoticeLinkTests(SimpleTestCase):
    """The full-notice link: a website address when the operator sets one, the bundled file otherwise."""

    def _get(self, **overrides):
        from django.test import RequestFactory

        from base.telemetry import views

        view = views.telemetry_docs_view
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        request = RequestFactory().get("/settings/privacy-product-insights/docs/")
        request.user = MagicMock(is_authenticated=True, is_superuser=True)
        with override_settings(**overrides):
            return view(request)

    def test_without_an_address_the_bundled_notice_is_served(self):
        response = self._get(HORILLA_TELEMETRY_NOTICE_URL="")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"telemetry.horilla.com", response.content)

    def test_an_https_address_is_followed(self):
        response = self._get(
            HORILLA_TELEMETRY_NOTICE_URL="https://example.com/privacy/usage-statistics"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"], "https://example.com/privacy/usage-statistics"
        )

    def test_anything_but_a_plain_https_address_is_ignored(self):
        for bad in (
            "http://example.com/notice",
            "javascript:alert(1)",
            "//example.com/notice",
            "https://user:pw@example.com/notice",
            "https:///nohost",
            "ftp://example.com/x",
            "/relative/path",
        ):
            response = self._get(HORILLA_TELEMETRY_NOTICE_URL=bad)
            self.assertEqual(response.status_code, 200, bad)
            self.assertNotIn("Location", response, bad)


class TelemetryPrivacySourceTests(SimpleTestCase):
    def test_client_does_not_import_hr_models(self):
        source = (TELEMETRY_DIR / "client.py").read_text()
        tree = ast.parse(source)
        imported = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.append(node.module)
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
        joined = " ".join(imported)
        self.assertNotIn("employee.models", joined)
        self.assertNotIn("payroll", joined)
        self.assertNotIn("leave.models", joined)

    def test_host_is_constant(self):
        self.assertEqual(TELEMETRY_HOST, "telemetry.horilla.com")
        self.assertNotIn("HORILLA_TELEMETRY_URL", inspect.getsource(send_heartbeat))

    @override_settings(DEBUG=True, HORILLA_TELEMETRY_LOCAL=True)
    def test_local_loopback_only(self):
        from base.telemetry.schema import telemetry_url

        self.assertEqual(
            telemetry_url("/v1/heartbeats"),
            "http://127.0.0.1:8765/v1/heartbeats",
        )

    def test_mutating_views_require_post(self):
        source = (TELEMETRY_DIR / "views.py").read_text()
        self.assertGreaterEqual(source.count("@require_POST"), 6)
        self.assertIn("url_has_allowed_host_and_scheme", source)

    def test_docs_list_allowed_keys(self):
        docs = (
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("docs", "installation-intelligence.md")
            .read_text()
        )
        for key in ALLOWED_KEYS:
            self.assertIn(key, docs)
        self.assertNotIn("verify=False", (TELEMETRY_DIR / "client.py").read_text())

    def test_official_apps_covers_settings_apps(self):
        from django.conf import settings

        from base.telemetry.schema import OFFICIAL_APPS

        labels = {a if isinstance(a, str) else a[0] for a in (settings.APPS or [])}
        missing = labels - OFFICIAL_APPS - {"auth"}
        self.assertEqual(missing, set())

    def test_official_apps_exist_on_disk(self):
        from base.telemetry.schema import OFFICIAL_APPS

        root = Path(__file__).resolve().parents[2]
        missing = [
            name
            for name in sorted(OFFICIAL_APPS)
            if not (root / name / "apps.py").exists()
        ]
        self.assertEqual(missing, [])

    def test_scheduler_lock_is_exclusive(self):
        from base.telemetry.scheduler import try_scheduler_lock

        path = Path("/tmp/horilla-telemetry-scheduler-test.lock")
        first = try_scheduler_lock(str(path))
        self.assertIsNotNone(first)
        second = try_scheduler_lock(str(path))
        self.assertIsNone(second)
        first.close()
        path.unlink(missing_ok=True)


class TelemetrySendTests(TestCase):
    def test_send_cli_does_not_opt_in(self):
        from io import StringIO

        from django.core.management import call_command

        row = HorillaTelemetrySettings.load()
        self.assertFalse(row.ping_enabled)
        out = StringIO()
        call_command("telemetry", "send", stdout=out)
        row.refresh_from_db()
        self.assertFalse(row.ping_enabled)
        self.assertIn("skipped", out.getvalue())

    def test_disabled_does_not_post(self):
        row = HorillaTelemetrySettings.load()
        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(send_heartbeat(row))
            post.assert_not_called()

    @override_settings(DEBUG=True, HORILLA_TELEMETRY_FORCE=False)
    def test_debug_does_not_post(self):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.save()
        self.assertFalse(can_send_heartbeat(row))
        with patch("base.telemetry.client.requests.post") as post:
            send_heartbeat(row)
            post.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY=False)
    def test_kill_switch(self):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.save()
        with patch("base.telemetry.client.requests.post") as post:
            send_heartbeat(row)
            post.assert_not_called()

    @override_settings(
        DEBUG=False, HORILLA_TELEMETRY=True, HORILLA_TELEMETRY_FORCE=True
    )
    def test_post_no_redirects_and_timeout(self):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.save()
        mock_resp = MagicMock()
        mock_resp.status_code = 202
        with patch(
            "base.telemetry.client.requests.post", return_value=mock_resp
        ) as post:
            self.assertTrue(send_heartbeat(row))
            kwargs = post.call_args.kwargs
            self.assertFalse(kwargs["allow_redirects"])
            self.assertEqual(kwargs["timeout"], 5)
            self.assertTrue(kwargs["verify"])
            # terms accepted, but no acceptance timestamp on this row: no acceptance day yet
            self.assertEqual(set(kwargs["json"]), ALLOWED_KEYS - {"terms_accepted_on"})

    @override_settings(
        DEBUG=False, HORILLA_TELEMETRY=True, HORILLA_TELEMETRY_FORCE=True
    )
    def test_network_error_fail_open(self):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.save()
        with patch(
            "base.telemetry.client.requests.post",
            side_effect=ConnectionError("offline"),
        ):
            self.assertFalse(send_heartbeat(row))

    @override_settings(
        DEBUG=False, HORILLA_VERSION_CHECK=True, HORILLA_TELEMETRY_FORCE=True
    )
    def test_advisory_ignores_disable_and_bad_url(self):
        row = HorillaTelemetrySettings.load()
        row.terms_version = TERMS_VERSION
        row.save()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.iter_content.return_value = [
            json.dumps(
                {
                    "disable": True,
                    "current_horilla_version": "9.9.9",
                    "notices": [
                        {
                            "severity": "security",
                            "url": "https://evil.example/pwn",
                            "html": "<script>",
                        },
                        {
                            "severity": "info",
                            "url": "https://horilla.com/blog/upgrade",
                        },
                    ],
                }
            ).encode()
        ]
        with patch("base.telemetry.client.requests.get", return_value=mock_resp) as get:
            fetch_advisories(row)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
        row.refresh_from_db()
        self.assertTrue(row.ping_enabled is False)
        self.assertEqual(row.advisory_url, "https://horilla.com/blog/upgrade")
        self.assertEqual(row.advisory_current_version, "9.9.9")


class TelemetryErasureTests(TestCase):
    """Deletion must be verifiable: an erasure control an operator cannot
    trust is worse than none, because completion gets reported to a regulator
    on its word."""

    def _undecorated(self, view_name):
        """Peel the auth/require_POST decorators off a view.

        These tests target the erasure logic; the decorators themselves are
        asserted separately by test_mutating_views_require_post.
        """
        from base.telemetry import views

        view = getattr(views, view_name)
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        return view

    def _post_request(self):
        """A POST aimed straight at the undecorated view.

        Deliberately not self.client: going through the HTTP stack requires an
        attached Employee for horilla's login_required, and creating one fires
        signals that write AttendanceGeneralSetting rows stamped with this
        test's user -- which outlive the rolled-back transaction and break
        later TestCases with a dangling FK. Auth/CSRF on these views is
        already covered by test_mutating_views_require_post.
        """
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        request = RequestFactory().post("/settings/privacy-product-insights/delete/")
        request.session = {}
        request.user = MagicMock(is_authenticated=True, is_superuser=True)
        request._messages = FallbackStorage(request)
        return request

    def _enabled_row(self):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.ensure_installation_id()
        row.save()
        return row

    def test_delete_reports_failure_and_keeps_identity(self):
        from base.telemetry.client import delete_remote_history

        row = self._enabled_row()
        original = row.installation_id
        with patch("base.telemetry.client.requests.delete") as delete:
            delete.return_value = MagicMock(status_code=403)
            self.assertFalse(delete_remote_history(row))
        row.refresh_from_db()
        # Identity survives so the admin can retry.
        self.assertEqual(row.installation_id, original)

    def test_delete_treats_404_as_erased(self):
        from base.telemetry.client import delete_remote_history

        row = self._enabled_row()
        with patch("base.telemetry.client.requests.delete") as delete:
            delete.return_value = MagicMock(status_code=404)
            self.assertTrue(delete_remote_history(row))

    def test_delete_network_error_is_not_success(self):
        from base.telemetry.client import delete_remote_history

        row = self._enabled_row()
        with patch(
            "base.telemetry.client.requests.delete", side_effect=OSError("down")
        ):
            self.assertFalse(delete_remote_history(row))

    def test_forget_installation_stops_resurrection(self):
        row = self._enabled_row()
        row.accept_terms(
            MagicMock(get_username=lambda: "maya"),
            anonymous_stats=True,
            trend_report=True,
        )
        row.forget_installation()
        row.refresh_from_db()
        self.assertIsNone(row.installation_id)
        self.assertEqual(row.deletion_token, "")
        self.assertFalse(row.ping_enabled)
        # Erasing stops all sharing: the anonymous report must not take over next Monday.
        self.assertFalse(row.anonymous_stats_enabled)
        # Must not re-nag the admin who just erased their data.
        self.assertFalse(row.needs_terms())
        # And the weekly job must now be a no-op.
        from base.telemetry.client import send_reports

        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(send_heartbeat(row))
            self.assertFalse(send_reports(row))
            post.assert_not_called()

    def test_delete_view_clears_identity_only_on_confirmed_erasure(self):
        view = self._undecorated("telemetry_delete_view")
        row = self._enabled_row()

        # Rejected erasure: identity must survive so the admin can retry.
        with patch("base.telemetry.client.requests.delete") as delete:
            delete.return_value = MagicMock(status_code=500)
            view(self._post_request())
        row.refresh_from_db()
        self.assertIsNotNone(row.installation_id)

        # Confirmed erasure: identity is discarded.
        with patch("base.telemetry.client.requests.delete") as delete:
            delete.return_value = MagicMock(status_code=204)
            view(self._post_request())
        row.refresh_from_db()
        self.assertIsNone(row.installation_id)
        self.assertFalse(row.ping_enabled)

    def test_regenerate_erases_old_record_first(self):
        """The documented backup/restore flow lands here. The old deletion
        token is the only credential that can erase the old record, and
        regenerate overwrites it -- so the delete must happen first."""
        view = self._undecorated("telemetry_regenerate_view")
        row = self._enabled_row()
        old_id, old_token = row.installation_id, row.deletion_token

        with patch("base.telemetry.client.requests.delete") as delete:
            delete.return_value = MagicMock(status_code=204)
            view(self._post_request())
            delete.assert_called_once()
            sent = delete.call_args.kwargs["headers"]["X-Horilla-Deletion-Token"]
            self.assertEqual(sent, old_token)
        row.refresh_from_db()
        self.assertNotEqual(row.installation_id, old_id)


class TelemetryContractTests(TestCase):
    def test_allowlist_breach_is_not_swallowed_as_network_error(self):
        """A payload-contract violation must be loud. Previously it was caught
        by the same handler as a connection timeout and logged as a skipped
        ping."""
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = True
        row.terms_version = TERMS_VERSION
        row.ensure_installation_id()
        row.save()
        with patch(
            "base.telemetry.client.build_heartbeat_payload",
            side_effect=RuntimeError("telemetry payload extra keys: {'secret'}"),
        ):
            with patch("base.telemetry.client.requests.post") as post:
                with self.assertRaises(RuntimeError):
                    send_heartbeat(row)
                post.assert_not_called()


class TelemetrySchedulerLockTests(SimpleTestCase):
    def test_no_locking_support_starts_nothing(self):
        """Better no scheduler than one per worker multiplying heartbeats."""
        import base.telemetry.scheduler as sched

        with patch.object(sched, "fcntl", None), patch.object(sched, "msvcrt", None):
            self.assertIsNone(sched.try_scheduler_lock())

    def test_preloading_master_defers(self):
        import base.telemetry.scheduler as sched

        with patch.object(sched.sys, "argv", ["gunicorn", "horilla.wsgi"]):
            with patch.dict("os.environ", {"GUNICORN_PID": "1"}, clear=False):
                self.assertTrue(sched._is_preloading_master())
            with patch.dict("os.environ", {}, clear=True):
                self.assertFalse(sched._is_preloading_master())

    def test_start_is_idempotent(self):
        import base.telemetry.scheduler as sched

        with patch.object(sched, "_started", True):
            self.assertTrue(sched.start())


class TelemetryCITests(SimpleTestCase):
    def test_app_is_in_ci_smoke_labels(self):
        """Every privacy guarantee in this file is dead code unless the app is
        in the label list CI actually runs."""
        makefile = Path(__file__).resolve().parents[2] / "Makefile"
        line = next(
            l for l in makefile.read_text().splitlines() if l.startswith("SMOKE_LABELS")
        )
        # The tests live in the core `base` app, so CI runs them whenever it runs `base`.
        self.assertIn(" base ", line)


class TelemetryConsentDefaultsTests(TestCase):
    """Usage data waits for an answer; version notices are on by default."""

    def _request(self, choice=None, user=None, **switches):
        from django.test import RequestFactory

        data = {"choice": choice, "next": "/", **switches} if choice else {}
        request = RequestFactory().post(
            "/settings/privacy-product-insights/prompt/", data
        )
        request.session = {}
        request.user = user or MagicMock(
            is_authenticated=True, is_superuser=True, get_username=lambda: "maya"
        )
        return request

    def _prompt_view(self):
        from base.telemetry import views

        view = views.telemetry_prompt_view
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        return view

    def test_trend_report_is_off_and_terms_unaccepted_by_default(self):
        row = HorillaTelemetrySettings.load()
        self.assertFalse(
            row.ping_enabled
        )  # the report with an installation ID is opt-in
        self.assertTrue(
            row.anonymous_stats_enabled
        )  # the anonymous one is on by default
        self.assertTrue(row.needs_terms())
        self.assertEqual(row.prompt_state, "pending")
        self.assertIsNone(row.prompt_answered_at)

    def test_version_check_is_on_by_default(self):
        from base.telemetry.client import version_check_enabled

        self.assertTrue(HorillaTelemetrySettings.load().version_check_enabled)
        self.assertTrue(version_check_enabled(HorillaTelemetrySettings.load()))

    @override_settings(HORILLA_VERSION_CHECK=False)
    def test_operator_can_forbid_version_check(self):
        from base.telemetry.client import version_check_enabled

        self.assertFalse(version_check_enabled(HorillaTelemetrySettings.load()))

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_superuser_switched_off_version_check_sends_nothing(self):
        row = HorillaTelemetrySettings.load()
        row.version_check_enabled = False
        row.save()
        with patch("base.telemetry.client.requests.get") as get:
            fetch_advisories(row)
            get.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_version_check_sends_no_installation_id(self):
        row = HorillaTelemetrySettings.load()
        row.terms_version = TERMS_VERSION
        row.ensure_installation_id()
        with patch("base.telemetry.client.requests.get") as get:
            get.return_value = MagicMock(status_code=500)
            fetch_advisories(row)
        sent = json.dumps(get.call_args.kwargs.get("params") or {}) + str(
            get.call_args.args
        )
        self.assertNotIn(str(row.installation_id), sent)
        self.assertEqual(
            set(get.call_args.kwargs["params"]), {"horilla_version", "python_version"}
        )

    def test_there_is_no_later(self):
        """Only "accept" is an answer; "not now", "decline" and the old values are refused."""
        for choice in ("not_now", "dont_ask", "enable", "share", "decline", ""):
            response = self._prompt_view()(self._request(choice))
            self.assertEqual(response.status_code, 400, choice)
        row = HorillaTelemetrySettings.load()
        self.assertEqual(row.prompt_state, "pending")
        self.assertTrue(row.needs_terms())

    def test_accepting_runs_the_version_check_with_any_switch_setting(self):
        for switches in (
            {},
            {"anonymous_stats": "on"},
            {"anonymous_stats": "on", "trend_report": "on"},
        ):
            HorillaTelemetrySettings.objects.all().delete()
            with patch("base.telemetry.views.send_reports"), patch(
                "base.telemetry.views.fetch_advisories"
            ) as fetch:
                self._prompt_view()(self._request("accept", **switches))
                fetch.assert_called_once()

    def test_first_check_skipped_once_one_has_succeeded(self):
        from django.utils import timezone

        from base.telemetry import scheduler

        row = HorillaTelemetrySettings.load()
        with patch.object(scheduler, "fetch_advisories") as fetch:
            scheduler._first_advisory_job()
            fetch.assert_called_once()
            fetch.reset_mock()
            row.last_advisory_at = timezone.now()
            row.save()
            scheduler._first_advisory_job()
            fetch.assert_not_called()

    def test_accepting_with_the_default_switch_records_who_and_when(self):
        with patch("base.telemetry.views.send_reports") as send:
            self._prompt_view()(self._request("accept", anonymous_stats="on"))
            send.assert_called_once()
        row = HorillaTelemetrySettings.load()
        self.assertFalse(row.needs_terms())
        self.assertEqual(row.terms_version, TERMS_VERSION)
        self.assertEqual(row.prompt_state, "accepted")
        self.assertTrue(row.anonymous_stats_enabled)
        self.assertFalse(row.ping_enabled)
        self.assertIsNone(
            row.installation_id
        )  # no ID is minted unless the trend switch is on
        self.assertEqual(row.prompt_answered_by, "maya")
        self.assertIsNotNone(row.prompt_answered_at)

    def test_unticking_the_statistics_switch_still_accepts_but_shares_nothing(self):
        with patch("base.telemetry.client.requests.post") as post:
            self._prompt_view()(
                self._request("accept")
            )  # an unticked box is absent from the POST
            post.assert_not_called()
        row = HorillaTelemetrySettings.load()
        self.assertFalse(row.needs_terms())
        self.assertFalse(row.anonymous_stats_enabled)
        self.assertFalse(row.ping_enabled)

    def test_the_trend_switch_mints_an_id_and_replaces_the_anonymous_report(self):
        with patch("base.telemetry.views.send_reports"):
            self._prompt_view()(
                self._request("accept", anonymous_stats="on", trend_report="on")
            )
        row = HorillaTelemetrySettings.load()
        self.assertTrue(row.ping_enabled)
        self.assertIsNotNone(row.installation_id)
        from base.telemetry.client import can_send_anonymous

        self.assertFalse(can_send_anonymous(row))  # the trend report already covers it

    def _banner_context(self, user):
        from django.test import RequestFactory

        from base.telemetry import context_processors

        request = RequestFactory().get("/")
        request.session = {"telemetry_prompt_hidden": True}  # the old session escape
        request.user = user
        with patch.object(context_processors, "_ensure_scheduler_started"):
            return context_processors.telemetry_banners(request)

    def test_terms_show_for_superusers_until_accepted(self):
        su = MagicMock(
            is_authenticated=True, is_superuser=True, get_username=lambda: "maya"
        )
        HorillaTelemetrySettings.load()
        self.assertTrue(self._banner_context(su)["show_telemetry_prompt"])
        row = HorillaTelemetrySettings.load()
        row.accept_terms(su, anonymous_stats=False, trend_report=False)
        self.assertFalse(self._banner_context(su)["show_telemetry_prompt"])

    def test_new_terms_bring_the_screen_back(self):
        su = MagicMock(
            is_authenticated=True, is_superuser=True, get_username=lambda: "maya"
        )
        row = HorillaTelemetrySettings.load()
        row.accept_terms(su, anonymous_stats=True, trend_report=False)
        self.assertFalse(self._banner_context(su)["show_telemetry_prompt"])
        with patch("base.telemetry.models.TERMS_VERSION", "2099-01"):
            self.assertTrue(self._banner_context(su)["show_telemetry_prompt"])

    def test_question_never_shows_to_other_users(self):
        HorillaTelemetrySettings.load()
        user = MagicMock(is_authenticated=True, is_superuser=False)
        self.assertFalse(self._banner_context(user)["show_telemetry_prompt"])

    @override_settings(HORILLA_TELEMETRY=False)
    def test_kill_switch_hides_the_question(self):
        HorillaTelemetrySettings.load()
        su = MagicMock(is_authenticated=True, is_superuser=True)
        self.assertFalse(self._banner_context(su)["show_telemetry_prompt"])

    def test_the_terms_screen_has_one_primary_action_and_two_labelled_switches(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "templates"
            / "base"
            / "telemetry"
            / "banners.html"
        )
        text = template.read_text()
        prompt = text[: text.index("{% if show_telemetry_advisory %}")]
        self.assertIn('value="accept"', prompt)
        self.assertEqual(prompt.count("tl-btn--primary"), 1)
        self.assertNotIn("decline", prompt)
        self.assertNotIn("not_now", prompt)
        self.assertEqual(prompt.count('role="switch"'), 2)
        self.assertIn('for="tl-q-stats"', prompt)
        self.assertIn('for="tl-q-trend"', prompt)
        # Both switches follow one flag: on by default, off to start with for Europe.
        self.assertEqual(
            prompt.count("{% if telemetry_default_on %}checked{% endif %}"), 2
        )
        # The screen itself carries no hosting or retention details; the full notice does.
        for hidden in ("AWS", "Mumbai", "90 days", "India (", "kept on"):
            self.assertNotIn(hidden, prompt)


class TelemetryAnonymousReportTests(TestCase):
    """The default-on report: no installation ID, a band instead of a count, gated by terms."""

    def _accepted(self, anonymous=True, trend=False):
        row = HorillaTelemetrySettings.load()
        row.accept_terms(
            MagicMock(get_username=lambda: "maya"),
            anonymous_stats=anonymous,
            trend_report=trend,
        )
        return row

    def test_payload_has_no_id_and_no_exact_count(self):
        from base.telemetry.client import build_anonymous_payload

        with patch("base.telemetry.client._employee_count", return_value=63):
            payload = build_anonymous_payload(self._accepted())
        self.assertNotIn("installation_id", payload)
        self.assertNotIn("employee_count", payload)
        self.assertEqual(payload["employee_band"], "51-200")
        self.assertLessEqual(set(payload), ANONYMOUS_KEYS)

    def test_every_report_names_the_terms_version_but_never_the_person(self):
        from base.telemetry.client import (
            build_anonymous_payload,
            build_heartbeat_payload,
        )

        row = self._accepted(anonymous=True, trend=True)
        anonymous = build_anonymous_payload(row)
        trend = build_heartbeat_payload(row, mint=False)
        self.assertEqual(anonymous["terms_version"], TERMS_VERSION)
        self.assertEqual(trend["terms_version"], TERMS_VERSION)
        # The day of acceptance goes with the identified report only, as a date with no time.
        self.assertNotIn("terms_accepted_on", anonymous)
        self.assertRegex(trend["terms_accepted_on"], r"^\d{4}-\d{2}-\d{2}$")
        for payload in (anonymous, trend):
            self.assertNotIn(
                "maya", json.dumps(payload)
            )  # prompt_answered_by never leaves
            self.assertNotIn("prompt_answered_by", payload)

    def test_after_acceptance_the_report_is_exactly_the_allowed_set(self):
        from base.telemetry.client import (
            build_anonymous_payload,
            build_heartbeat_payload,
        )

        row = self._accepted(anonymous=True, trend=True)
        with patch("base.telemetry.client._employee_count", return_value=12):
            self.assertEqual(
                set(build_heartbeat_payload(row, mint=False)), ALLOWED_KEYS
            )
            self.assertEqual(set(build_anonymous_payload(row)), ANONYMOUS_KEYS)

    def test_the_text_of_the_current_terms_version_is_kept_in_the_repo(self):
        """What was agreed must be reproducible: one file per version, in docs/terms/."""
        text_file = (
            Path(__file__).resolve().parents[2]
            / "docs"
            / "terms"
            / f"{TERMS_VERSION}.md"
        )
        self.assertTrue(text_file.exists(), text_file)
        text = text_file.read_text()
        for needed in (
            "What is shared",
            "What is never shared",
            "Accept And Continue",
            TERMS_VERSION,
        ):
            self.assertIn(needed, text)

    def test_no_terms_facts_before_the_terms_are_accepted(self):
        from base.telemetry.client import build_anonymous_payload

        payload = build_anonymous_payload(HorillaTelemetrySettings.load())
        self.assertNotIn("terms_version", payload)

    def test_payload_is_never_a_superset_of_the_trend_report(self):
        self.assertNotIn("installation_id", ANONYMOUS_KEYS)
        self.assertNotIn("employee_count", ANONYMOUS_KEYS)
        self.assertLess(ANONYMOUS_KEYS - {"employee_band"}, ALLOWED_KEYS)
        self.assertNotIn("terms_accepted_on", ANONYMOUS_KEYS)
        self.assertNotIn("prompt_answered_by", ALLOWED_KEYS | ANONYMOUS_KEYS)

    def test_bands_cover_every_count_and_match_the_server_labels(self):
        from base.telemetry.schema import EMPLOYEE_BANDS, employee_band

        cases = {
            0: "0",
            1: "1-10",
            10: "1-10",
            11: "11-50",
            50: "11-50",
            51: "51-200",
            200: "51-200",
            201: "201-1000",
            1000: "201-1000",
            1001: "1001+",
            9_999_999: "1001+",
        }
        for count, label in cases.items():
            self.assertEqual(employee_band(count), label, count)
        self.assertEqual(
            [b[0] for b in EMPLOYEE_BANDS],
            ["0", "1-10", "11-50", "51-200", "201-1000", "1001+"],
        )

    def test_band_is_left_out_when_the_count_is_unreadable(self):
        from base.telemetry.client import build_anonymous_payload

        with patch("base.telemetry.client._employee_count", return_value=None):
            self.assertNotIn("employee_band", build_anonymous_payload(self._accepted()))

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_nothing_is_sent_before_the_terms_are_accepted(self):
        from base.telemetry.client import send_anonymous_stats

        row = (
            HorillaTelemetrySettings.load()
        )  # anonymous_stats_enabled defaults to True
        self.assertTrue(row.anonymous_stats_enabled)
        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(send_anonymous_stats(row))
            post.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_it_posts_to_the_stats_path_with_no_id_or_token_header(self):
        from base.telemetry.client import send_anonymous_stats

        row = self._accepted()
        with patch("base.telemetry.client.requests.post") as post:
            post.return_value = MagicMock(status_code=202)
            self.assertTrue(send_anonymous_stats(row))
        url = post.call_args.args[0]
        self.assertTrue(url.endswith("/v1/stats"), url)
        self.assertEqual(post.call_args.kwargs["headers"], {})
        self.assertNotIn("installation_id", post.call_args.kwargs["json"])
        row.refresh_from_db()
        self.assertTrue(row.last_stats_ok)
        self.assertIsNotNone(row.last_stats_at)

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_a_failed_send_is_recorded_and_not_raised(self):
        from base.telemetry.client import send_anonymous_stats

        row = self._accepted()
        with patch("base.telemetry.client.requests.post", side_effect=OSError("down")):
            self.assertFalse(send_anonymous_stats(row))
        row.refresh_from_db()
        self.assertFalse(row.last_stats_ok)

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_switch_off_sends_nothing(self):
        from base.telemetry.client import send_anonymous_stats

        row = self._accepted(anonymous=False)
        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(send_anonymous_stats(row))
            post.assert_not_called()

    @override_settings(
        DEBUG=False, HORILLA_TELEMETRY_FORCE=True, HORILLA_TELEMETRY=False
    )
    def test_operator_kill_switch_stops_both_reports(self):
        from base.telemetry.client import send_reports

        row = self._accepted(anonymous=True, trend=True)
        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(send_reports(row))
            post.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_only_one_report_goes_out_per_run(self):
        from base.telemetry.client import send_reports

        for trend, path in ((False, "/v1/stats"), (True, "/v1/heartbeats")):
            HorillaTelemetrySettings.objects.all().delete()
            row = self._accepted(anonymous=True, trend=trend)
            with patch("base.telemetry.client.requests.post") as post:
                post.return_value = MagicMock(status_code=202)
                self.assertTrue(send_reports(row))
            self.assertEqual(post.call_count, 1)
            self.assertTrue(post.call_args.args[0].endswith(path))

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_the_scheduler_job_sends_the_applicable_report(self):
        from base.telemetry import scheduler

        self._accepted()
        with patch("base.telemetry.client.requests.post") as post:
            post.return_value = MagicMock(status_code=202)
            scheduler._heartbeat_job()
        self.assertTrue(post.call_args.args[0].endswith("/v1/stats"))

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_the_cron_command_sends_and_previews_the_report_that_applies(self):
        import io

        from django.core.management import call_command

        self._accepted()
        out = io.StringIO()
        call_command("telemetry", "preview", stdout=out)
        preview = json.loads(out.getvalue())
        self.assertNotIn(
            "installation_id", preview
        )  # anonymous: that is what would be sent
        out = io.StringIO()
        with patch("base.telemetry.client.requests.post") as post:
            post.return_value = MagicMock(status_code=202)
            call_command("telemetry", "send", stdout=out)
        self.assertEqual(out.getvalue().strip(), "sent")
        self.assertTrue(post.call_args.args[0].endswith("/v1/stats"))

    def test_the_cron_command_sends_nothing_before_the_terms_are_accepted(self):
        import io

        from django.core.management import call_command

        out = io.StringIO()
        with patch("base.telemetry.client.requests.post") as post:
            call_command("telemetry", "send", stdout=out)
            post.assert_not_called()
        self.assertEqual(out.getvalue().strip(), "skipped")

    def test_settings_page_carries_no_hosting_or_retention_details(self):
        text = (
            Path(__file__).resolve().parents[1]
            / "templates"
            / "base"
            / "telemetry"
            / "settings.html"
        ).read_text()
        for hidden in ("AWS", "Mumbai", "90 days"):
            self.assertNotIn(hidden, text)

    def test_the_full_notice_still_states_where_data_is_kept_and_for_how_long(self):
        notice = (
            Path(__file__).resolve().parents[2]
            / "docs"
            / "installation-intelligence.md"
        ).read_text()
        for needed in ("Mumbai", "three years", "support@horilla.com"):
            self.assertIn(needed, notice)

    def test_statistics_switch_starts_off_for_european_time_zones(self):
        from base.telemetry.context_processors import stats_default_on

        for zone, expected in (
            ("Europe/Berlin", False),
            ("Europe/London", False),
            ("Atlantic/Reykjavik", False),
            ("Asia/Kolkata", True),
            ("America/New_York", True),
            ("UTC", True),
        ):
            with override_settings(TIME_ZONE=zone):
                self.assertEqual(stats_default_on(), expected, zone)

    def test_settings_preview_shows_the_anonymous_report_without_an_id(self):
        from base.telemetry import views

        row = self._accepted()
        view = views.telemetry_settings_view
        while hasattr(view, "__wrapped__"):
            view = view.__wrapped__
        from django.test import RequestFactory

        request = RequestFactory().get("/settings/privacy-product-insights/")
        request.user = MagicMock(is_authenticated=True, is_superuser=True)
        with patch.object(views, "render") as render:
            view(request)
        context = render.call_args.args[2]
        self.assertIn("horilla_version", context["anonymous_payload_pretty"])
        self.assertNotIn("installation_id", context["anonymous_payload_pretty"])
        self.assertNotIn("installation_id", context["allowed_keys"])
        self.assertIsNone(context["payload_pretty"])  # the trend report is off


class TelemetryDesignTests(SimpleTestCase):
    """The question, the notice and the privacy page follow the Horilla design guide."""

    ROOT = Path(__file__).resolve().parents[1]

    def _text(self, *parts):
        return (self.ROOT.joinpath(*parts)).read_text()

    def _notice(self):
        text = self._text("templates", "base", "telemetry", "banners.html")
        return text[text.index("{% if show_telemetry_advisory %}") :]

    def test_question_is_a_native_labelled_dialog(self):
        text = self._text("templates", "base", "telemetry", "banners.html")
        prompt = text[: text.index("{% if show_telemetry_advisory %}")]
        self.assertIn("<dialog", prompt)
        self.assertIn('aria-labelledby="tl-question-title"', prompt)
        self.assertIn('aria-describedby="tl-question-lead"', prompt)

    def test_question_script_opens_modal_and_keeps_it_required(self):
        js = self._text("static", "base", "telemetry", "telemetry.js")
        self.assertIn("showModal()", js)
        self.assertIn('"cancel"', js)  # Escape must not dismiss the question
        self.assertIn("preventDefault", js)

    def test_update_notice_is_a_persistent_card_not_a_toast(self):
        notice = self._notice()
        self.assertNotIn(
            "oh-alert", notice
        )  # neither the toast class nor its container
        self.assertIn("tl-notice", notice)
        self.assertIn('role="status"', notice)
        self.assertIn("telemetry-dismiss-advisory", notice)
        css = self._text("static", "base", "telemetry", "telemetry.css")
        block = css[css.index(".tl-notice {") :]
        block = block[: block.index("}")]
        self.assertIn("position: fixed", block)
        self.assertIn("bottom:", block)  # clear of the toolbar

    def test_templates_carry_no_color_literals_or_inline_styles(self):
        """D-COL-01: colors live in the token block of the stylesheet only."""
        import re

        for name in ("banners.html", "settings.html"):
            text = self._text("templates", "base", "telemetry", name)
            self.assertIsNone(re.search(r"#[0-9a-fA-F]{6}\b", text), name)
            self.assertNotIn("style=", text, name)

    def test_stylesheet_has_dark_mode_reduced_motion_and_focus_ring(self):
        css = self._text("static", "base", "telemetry", "telemetry.css")
        self.assertIn("body.dark .tl", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn(":focus-visible", css)

    def test_settings_switches_are_real_switches(self):
        text = self._text("templates", "base", "telemetry", "settings.html")
        self.assertEqual(text.count('role="switch"'), 3)
        self.assertIn('for="tl-stats"', text)
        self.assertIn('for="tl-ping"', text)
        self.assertIn('for="tl-version"', text)
        self.assertEqual(
            text.count("tl-btn--primary"), 1
        )  # one primary action per view


class TelemetryEmployeeCountTests(TestCase):
    """The usage report carries one number from HR data: how many employees are active."""

    def test_payload_has_the_count_and_nothing_about_who(self):
        from unittest.mock import patch

        row = HorillaTelemetrySettings.load()
        with patch("base.telemetry.client._employee_count", return_value=42):
            payload = build_heartbeat_payload(row)
        self.assertEqual(payload["employee_count"], 42)
        self.assertIsInstance(payload["employee_count"], int)
        self.assertEqual(set(payload), ALLOWED_KEYS - ACCEPTANCE_KEYS)

    def test_count_leaves_the_key_out_when_unreadable(self):
        row = HorillaTelemetrySettings.load()
        with patch("base.telemetry.client._employee_count", return_value=None):
            payload = build_heartbeat_payload(row)
        self.assertNotIn("employee_count", payload)

    def test_count_is_active_employees_across_the_installation(self):
        """Archived people are not counted, and no company filter hides any."""
        from django.apps import apps

        from base.telemetry.client import _employee_count

        model = apps.get_model("employee", "Employee")
        before = _employee_count()
        self.assertEqual(before, model._base_manager.filter(is_active=True).count())

    def test_count_asks_for_a_count_not_for_rows(self):
        source = inspect.getsource(
            __import__("base.telemetry.client", fromlist=["x"])._employee_count
        )
        self.assertIn(".count()", source)
        for loaded in (".values", ".only(", ".all()", "list(", "iterator"):
            self.assertNotIn(loaded, source)

    def test_only_the_count_function_reads_hr_data(self):
        """Nothing else in the module may touch the employee model."""
        source = (TELEMETRY_DIR / "client.py").read_text()
        self.assertEqual(source.count('get_model("employee"'), 1)
        for other in ("payroll", "leave", "attendance", "recruitment"):
            self.assertNotIn(f'get_model("{other}"', source)

    def test_the_question_and_the_docs_disclose_the_count(self):
        from base.telemetry.context_processors import SHARED_ITEMS

        self.assertTrue(any("employees" in str(item) for item in SHARED_ITEMS))
        docs = (
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("docs", "installation-intelligence.md")
            .read_text()
        )
        self.assertIn("employee_count", docs)


class TelemetryHardeningTests(TestCase):
    """Findings from the security review: nothing leaves early, and the remote host is not trusted."""

    def _row(self, accepted, trend=False):
        row = HorillaTelemetrySettings.load()
        row.ping_enabled = trend
        row.terms_version = TERMS_VERSION if accepted else ""
        row.save()
        return row

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_the_trend_report_waits_for_the_terms_even_if_the_switch_is_on(self):
        from base.telemetry.client import send_reports

        row = self._row(
            accepted=False, trend=True
        )  # what a POST to the settings page can do
        with patch("base.telemetry.client.requests.post") as post:
            self.assertFalse(can_send_heartbeat(row))
            self.assertFalse(send_heartbeat(row))
            self.assertFalse(send_reports(row))
            post.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_a_new_terms_version_stops_the_trend_report_until_it_is_accepted(self):
        row = self._row(accepted=True, trend=True)
        self.assertTrue(can_send_heartbeat(row))
        with patch("base.telemetry.models.TERMS_VERSION", "2099-01"):
            self.assertFalse(can_send_heartbeat(row))

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_the_version_check_waits_for_the_terms(self):
        row = self._row(accepted=False)
        with patch("base.telemetry.client.requests.get") as get:
            fetch_advisories(row)
            get.assert_not_called()

    @override_settings(
        DEBUG=False, HORILLA_TELEMETRY_FORCE=True, HORILLA_TELEMETRY=False
    )
    def test_the_version_check_runs_on_its_own_switch_when_the_operator_removed_the_terms_screen(
        self,
    ):
        row = self._row(accepted=False)
        with patch("base.telemetry.client.requests.get") as get:
            get.return_value = MagicMock(status_code=500)
            fetch_advisories(row)
            get.assert_called_once()

    def _stream(self, chunks):
        response = MagicMock(status_code=200)
        response.iter_content.return_value = chunks
        return response

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_an_oversize_notice_is_dropped_before_it_is_parsed(self):
        row = self._row(accepted=True)
        big = [b"x" * 4096] * 6  # 24 KB, over the 16 KB cap
        with patch(
            "base.telemetry.client.requests.get", return_value=self._stream(big)
        ) as get, patch("base.telemetry.client.json.loads") as loads:
            fetch_advisories(row)
        self.assertTrue(
            get.call_args.kwargs["stream"]
        )  # read in chunks, never all at once
        loads.assert_not_called()

    @override_settings(DEBUG=False, HORILLA_TELEMETRY_FORCE=True)
    def test_a_host_that_drips_bytes_hits_the_total_deadline(self):
        row = self._row(accepted=True)
        clock = iter(
            [0, 1, 2, 100, 101, 102, 103]
        )  # the third chunk arrives past the deadline
        with patch(
            "base.telemetry.client.requests.get", return_value=self._stream([b"{"] * 6)
        ), patch(
            "base.telemetry.client.time.monotonic", side_effect=lambda: next(clock)
        ), patch(
            "base.telemetry.client.json.loads"
        ) as loads:
            fetch_advisories(row)
        loads.assert_not_called()

    def test_only_horilla_links_on_https_are_accepted(self):
        from base.telemetry.client import _valid_advisory_url as ok

        for good in (
            "https://horilla.com/blog/x",
            "https://docs.horilla.com/en/latest/",
            "https://github.com/horilla/horilla-hr/releases/tag/2.5.0",
        ):
            self.assertTrue(ok(good), good)
        for bad in (
            "http://horilla.com/x",
            "https://horilla.com.evil.example/x",
            "https://horilla.com@evil.example/x",
            "https://evil.example/https://horilla.com/",
            "https://horilla.com:8443/x",
            "https://github.com/evil/repo",
            "https://github.com/horillaevil/x",
            "javascript:alert(1)",
            "https://horilla.com/" + "a" * 200,
            "",
            None,
            5,
        ):
            self.assertFalse(ok(bad), bad)

    def test_only_a_version_shaped_string_is_shown(self):
        from base.telemetry.client import _valid_version as ok

        for good in ("2.5.0", "10.0", "2.4.0.1"):
            self.assertTrue(ok(good), good)
        for bad in (
            "<script>",
            "update your password now",
            "2",
            "2.5.0; rm",
            "9" * 40,
            "",
            None,
        ):
            self.assertFalse(ok(bad), bad)

    def test_a_planted_or_unusable_lock_file_does_not_crash_or_get_followed(self):
        import os
        import tempfile

        from base.telemetry.scheduler import try_scheduler_lock

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target"
            target.write_text("keep me")
            link = Path(tmp) / "lock"
            os.symlink(target, link)
            self.assertIsNone(
                try_scheduler_lock(str(link))
            )  # a symlink is refused, not followed
            self.assertEqual(target.read_text(), "keep me")
            self.assertIsNone(
                try_scheduler_lock(str(Path(tmp) / "no" / "such" / "dir" / "lock"))
            )

    def test_the_default_lock_lives_in_a_private_directory_owned_by_the_service(self):
        import os
        import stat
        import tempfile

        from base.telemetry import scheduler

        with tempfile.TemporaryDirectory() as base, override_settings(BASE_DIR=base):
            path = scheduler._lock_path()
            self.assertEqual(Path(path).parent, Path(base) / ".horilla-telemetry")
            info = os.lstat(Path(path).parent)
            self.assertTrue(stat.S_ISDIR(info.st_mode))
            self.assertEqual(info.st_uid, os.getuid())
            self.assertEqual(
                info.st_mode & 0o077, 0
            )  # nobody else can read or write it

    def test_a_directory_others_can_write_to_is_not_used_for_the_lock(self):
        import os
        import tempfile

        from base.telemetry import scheduler

        with tempfile.TemporaryDirectory() as base, override_settings(BASE_DIR=base):
            planted = Path(base) / ".horilla-telemetry"
            planted.mkdir()
            os.chmod(planted, 0o777)  # someone else could drop a file in here
            self.assertIsNone(scheduler._private_dir(str(planted)))
            path = (
                scheduler._lock_path()
            )  # falls back to the private per-user temp directory
            self.assertNotEqual(Path(path).parent, planted)
            self.assertEqual(Path(path).parent.parent.stat().st_mode & 0o077, 0)

    def test_a_symlinked_lock_directory_is_refused(self):
        import os
        import tempfile

        from base.telemetry import scheduler

        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "real"
            real.mkdir(mode=0o700)
            link = Path(tmp) / "link"
            os.symlink(real, link)
            self.assertIsNone(scheduler._private_dir(str(link)))

    def test_no_safe_place_means_a_warning_not_a_silent_skip(self):
        from base.telemetry import scheduler

        with patch.object(scheduler, "_lock_path", return_value=None), self.assertLogs(
            "base.telemetry.scheduler", level="WARNING"
        ) as logs:
            self.assertIsNone(scheduler.try_scheduler_lock())
        self.assertIn("no private directory", logs.output[0])

    def test_two_installations_get_two_locks(self):
        import tempfile

        from base.telemetry import scheduler

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            with override_settings(BASE_DIR=a):
                first = scheduler._lock_path()
            with override_settings(BASE_DIR=b):
                second = scheduler._lock_path()
        self.assertNotEqual(first, second)

    def test_the_settings_page_has_no_inline_script_handlers(self):
        text = (
            Path(__file__).resolve().parents[1]
            / "templates"
            / "base"
            / "telemetry"
            / "settings.html"
        ).read_text()
        self.assertNotIn("onsubmit", text)
        self.assertNotIn("onclick", text)
        self.assertEqual(text.count("data-confirm="), 2)

    def test_saving_the_id_does_not_rewrite_other_settings_from_a_stale_copy(self):
        stale = HorillaTelemetrySettings.load()
        fresh = HorillaTelemetrySettings.load()
        fresh.anonymous_stats_enabled = False
        fresh.save()
        stale.ensure_installation_id()  # must write only the ID fields
        self.assertFalse(HorillaTelemetrySettings.load().anonymous_stats_enabled)
