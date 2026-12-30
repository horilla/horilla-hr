"""
Smaller points: error texts, the readiness probe, the API documentation, log lines for
refused access, mail and tour frames, import error sheets, history and template cache.
"""

from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError
from django.db.models import ProtectedError
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import NotFound

from employee.models import EmployeeBankDetails
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase

SECRET = "relation payroll_contract at db.internal:5432"


class ErrorTextTests(SimpleTestCase):
    def test_a_text_written_for_a_person_is_passed_on(self):
        from horilla.error_text import error_text
        from horilla.shared_records import SharedRecordError

        for error, text in (
            (ValidationError("Choose a later date."), "Choose a later date."),
            (ValidationError({"name": ["One.", "Two."]}), "One. Two."),
            (PermissionDenied("Not your record."), "Not your record."),
            (NotFound("No such shift."), "No such shift."),
        ):
            self.assertEqual(error_text(error), text)
        self.assertIn(
            "a shared record", error_text(SharedRecordError("a shared record"))
        )

    def test_any_other_text_goes_to_the_log_only(self):
        from horilla.error_text import error_text

        for error in (
            OperationalError(SECRET),
            RuntimeError(SECRET),
            ValueError(SECRET),
            KeyError(SECRET),
            ProtectedError(SECRET, set()),
        ):
            with self.subTest(type(error).__name__):
                self.assertNotIn("payroll_contract", str(error_text(error)))
        with self.assertLogs("horilla.error_text", "ERROR") as log:
            error_text(OperationalError(SECRET))
        self.assertIn("payroll_contract", "\n".join(log.output))


class ErrorPageTests(SecurityProofCase):
    def failing(self, error):
        from horilla.decorators import login_required

        @login_required
        def view(request):
            raise error

        request = RequestFactory().get("/employee/x/")
        request.user = self.employee_user
        request.session = self.client_as("employee").session
        request._messages = mock.MagicMock()
        said = []
        request._messages.add = lambda level, text, extra="": said.append(str(text))
        response = view(request)
        return response, " ".join(said)

    @mock.patch("horilla.decorators.settings.DEBUG", False)
    def test_the_error_page_does_not_repeat_the_exception(self):
        response, said = self.failing(OperationalError(SECRET))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(said)
        self.assertNotIn("payroll_contract", said)
        self.assertNotContains(response, "payroll_contract", status_code=404)

    @mock.patch("horilla.decorators.settings.DEBUG", False)
    def test_a_validation_message_is_still_shown(self):
        self.assertIn(
            "Choose a later date.",
            self.failing(ValidationError("Choose a later date."))[1],
        )

    def test_the_api_does_not_repeat_the_exception(self):
        from horilla_api.api_views.base import views as base_views
        from horilla_api.api_views.employee import views as employee_views

        for module in (base_views, employee_views):
            broken = mock.Mock()
            broken.objects.get.side_effect = OperationalError(SECRET)
            answer, status = module.object_delete(broken, 1)
            self.assertEqual(status, 400)
            self.assertNotIn("payroll_contract", str(answer["error"]))
            broken.objects.get.side_effect = ValidationError("It is approved.")
            self.assertEqual(
                module.object_delete(broken, 1)[0]["error"], "It is approved."
            )


class OpenPagesTests(SecurityProofCase):
    @mock.patch(
        "horilla.urls.settings.REDIS_URL", "redis://cache.internal", create=True
    )
    def test_the_readiness_probe_names_no_server(self):
        with mock.patch("horilla.urls.cache.set", side_effect=OSError(SECRET)):
            response = self.client_as(None).get("/ready/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["cache"], "error")
        self.assertNotContains(response, "db.internal", status_code=503)

    def test_the_api_documentation_is_for_administrators(self):
        self.assertFalse(settings.HORILLA_API_DOCS_PUBLIC)
        for name in ("schema-swagger-ui", "schema-redoc", "schema-docs"):
            for persona in (None, "employee"):
                answer = self.client_as(persona).get(reverse(name))
                self.assertIn(answer.status_code, (401, 403), (name, persona))
        schema = reverse("schema-json", args=[".json"])
        self.assertIn(self.client_as(None).get(schema).status_code, (401, 403))
        type(self.super_user).objects.filter(pk=self.super_user.pk).update(
            is_staff=False
        )
        page = self.client_as("superuser").get(reverse("schema-swagger-ui"))
        self.assertEqual(page.status_code, 200)

    def test_debug_alone_does_not_open_the_documentation(self):
        source = (Path(settings.BASE_DIR) / "horilla_api/urls.py").read_text()
        self.assertNotIn("settings.DEBUG", source)


class RefusedAccessLogTests(SecurityProofCase):
    def test_a_refused_page_leaves_a_line(self):
        with self.assertLogs("horilla.security", "WARNING") as log:
            answer = self.client_as("employee").get(
                reverse("asset-import") + "?token=private-value"
            )
        self.assertRedirects(answer, "/", fetch_redirect_response=False)
        line = "\n".join(log.output)
        self.assertIn("access refused", line)
        self.assertIn(f"user={self.employee_user.pk} ", line)
        self.assertIn("asset", line)
        self.assertIn("address=127.0.0.1", line)
        self.assertNotIn("private-value", line)

    def test_an_allowed_page_leaves_none(self):
        with self.assertNoLogs("horilla.security", "WARNING"):
            page = self.client_as("superuser").get(reverse("asset-import"))
        self.assertEqual(page.status_code, 200)

    @override_settings(TWO_FACTORS_AUTHENTICATION=True)
    def test_a_wrong_code_leaves_a_line_without_the_code(self):
        client = self.client_as("employee")
        session = client.session
        session["otp_code"] = "123456"
        session["otp_code_timestamp"] = timezone.now().timestamp()
        session.save()
        with self.assertLogs("horilla.security", "WARNING") as log:
            client.post(reverse("two-factor"), {"otp": "654321"})
        line = "\n".join(log.output)
        self.assertIn("wrong one-time code", line)
        self.assertNotIn("654321", line)
        self.assertNotIn("123456", line)


class FramesAndTextsTests(SecurityProofCase):
    def test_each_mail_page_shows_the_mail_in_a_closed_frame(self):
        for name in (
            "base/templates/cbv/mail_log_tab/iframe.html",
            "horilla_theme/templates/cbv/mail_log_tab/iframe.html",
        ):
            source = (Path(settings.BASE_DIR) / name).read_text()
            self.assertIn('sandbox="allow-popups"', source, name)
            self.assertIn("srcdoc", source, name)
            self.assertNotIn("contentDocument", source, name)

    def test_the_text_of_a_tour_loads_nothing(self):
        from horilla_tour.models import Tour, TourStep

        tour = Tour.objects.create(
            title="Start", slug="start-here", is_active=True, is_published=True
        )
        TourStep.objects.create(
            tour=tour,
            title="One",
            description='<b>Bold</b> 1 < 2 <img src="/some/page/"><a href="/x">go</a>',
        )
        from horilla_tour.views import _serialize_steps

        text = _serialize_steps(tour, "")[0]["description"]
        self.assertIn("<b>Bold</b>", text)
        self.assertIn("go", text)
        for part in ("<img", "<a", "/some/page/"):
            self.assertNotIn(part, text)

    def test_a_feature_that_is_off_leads_back_to_this_site_only(self):
        from offboarding.models import OffboardingGeneralSetting

        OffboardingGeneralSetting.objects.all().delete()
        url = reverse("search-resignation-request")
        for referer, target in (
            ("https://other.example/page", "/"),
            ("http://testserver/employee/x/", "http://testserver/employee/x/"),
        ):
            response = self.client_as("superuser").get(url, HTTP_REFERER=referer)
            self.assertRedirects(response, target, fetch_redirect_response=False)
            self.assertNotIn(b"<script", response.content)

    def test_the_work_information_form_keeps_the_pay(self):
        info = self.report.employee_work_info
        info.reporting_manager_id = self.manager
        info.basic_salary, info.salary_hour = 1000, 10
        info.save()
        EmployeeBankDetails.objects.get_or_create(employee_id=self.report)
        url = reverse("employee-work-info-view-update", args=[info.pk])
        for persona in ("manager_of_one", "superuser"):
            self.client_as(persona).post(
                url,
                {
                    "basic_salary": 9999,
                    "salary_hour": 99,
                    "location": f"Desk {persona}",
                    "company_id": self.company_a.pk,
                    "reporting_manager_id": self.manager.pk,
                },
            )
            info.refresh_from_db()
            self.assertEqual((info.basic_salary, info.salary_hour), (1000, 10))
            self.assertEqual(info.location, f"Desk {persona}")


class ImportErrorSheetTests(SecurityProofCase):
    def sheets(self):
        from asset.views import handle_asset_import_errors
        from attendance.views.handle_attendance_errors import handle_attendance_errors
        from attendance.views.views import handle_activity_import_error
        from base.views import generate_error_report
        from leave import views as leave_views

        rows = [{"Badge ID": "E1", "Error 1": "wrong"}]

        def columns():
            return {"Badge ID": [], "Error 1": []}

        yield handle_asset_import_errors(rows)
        yield handle_attendance_errors([dict(rows[0])])
        yield handle_activity_import_error(rows)
        yield leave_views.generate_error_report(rows, columns(), "x.xlsx")
        yield generate_error_report(rows, columns(), "x.xlsx")

    def test_only_the_person_who_imported_gets_the_sheet_and_once(self):
        request = RequestFactory().post("/")
        request.user = self.hr_user
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)
        addresses = list(self.sheets())
        self.assertEqual(len(set(addresses)), 5)
        for address in addresses:
            with self.subTest(address.split("error-sheet")[0]):
                url = "/" + address
                for persona in (None, "employee", "superuser"):
                    answer = self.client_as(persona).get(url)
                    self.assertNotIn("attachment", str(answer.headers), persona)
                sheet = self.client_as("hr_manager").get(url)
                self.assertEqual(sheet.status_code, 200)
                self.assertIn("attachment", sheet["Content-Disposition"])
                again = self.client_as("hr_manager").get(url)
                self.assertNotIn("attachment", str(again.headers))


class HistoryAndCacheTests(SecurityProofCase):
    def test_looking_at_the_history_deletes_nothing(self):
        info = self.report.employee_work_info
        info.basic_salary = 100
        info.save()
        info.basic_salary = 200
        info.save()
        last = info.history_set.first()
        last.pk = None
        last.history_date = timezone.now()
        last.save()
        before = info.history_set.count()
        from horilla_audit.methods import get_diff as audit_diff
        from horilla_views.history_methods import get_diff

        audit_diff(info)
        amounts = [
            (c["old"], c["new"])
            for entry in get_diff(info, "history_set")
            for c in entry.get("changes", [])
            if c["field_name"] == "basic_salary"
        ]
        self.assertEqual(amounts.count((100, 200)), 1)
        self.assertEqual(info.history_set.count(), before)

    def test_more_records_are_kept_from_a_manager(self):
        from django.apps import apps

        from horilla_views.history_access import history_scope

        info = self.report.employee_work_info
        info.reporting_manager_id = self.manager
        info.save()
        note = apps.get_model("employee", "EmployeeNote")
        claim = apps.get_model("helpdesk", "ClaimRequest")
        for model in (note, claim):
            self.assertIsNone(history_scope(self.manager_user, self.report, model))
            self.assertTrue(history_scope(self.super_user, self.report, model))
        self.assertIsNone(history_scope(self.report_user, self.report, note))
        self.assertTrue(
            history_scope(self.manager_user, self.report, type(self.report))
        )

    def test_two_template_names_never_share_a_cache_entry(self):
        from horilla_dbtemplate.utils.cache import get_cache_key

        names = ("a/b.html", "ab.html", "a.b/html", "abhtml")
        self.assertEqual(len({get_cache_key(name) for name in names}), len(names))
        self.assertEqual(get_cache_key("a/b.html"), get_cache_key("a/b.html"))
        self.assertLess(len(get_cache_key("x/" * 200)), 200)
