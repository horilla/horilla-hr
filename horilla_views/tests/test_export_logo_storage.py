"""
Exports read the company logo for the file header. On storages without a local
path (S3) ``icon.path`` raises NotImplementedError ("This backend doesn't
support absolute paths") and the whole export failed. The logo is optional; the
export must still be produced.
"""

from types import SimpleNamespace

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from horilla_views.views import _company_logo_path, render_export_file


class _NoPathIcon:
    def __bool__(self):
        return True

    @property
    def path(self):
        raise NotImplementedError("This backend doesn't support absolute paths.")


class CompanyLogoPathTests(SimpleTestCase):
    def test_storage_without_local_path_gives_none(self):
        company = SimpleNamespace(company="Acme", icon=_NoPathIcon())
        self.assertIsNone(_company_logo_path(company))

    def test_no_company_or_no_icon_gives_none(self):
        self.assertIsNone(_company_logo_path(None))
        self.assertIsNone(_company_logo_path(SimpleNamespace(icon=None)))

    def test_local_storage_still_gives_the_path(self):
        icon = SimpleNamespace(path="/tmp/logo.png")
        self.assertEqual(
            _company_logo_path(SimpleNamespace(icon=icon)), "/tmp/logo.png"
        )


class ExportWithRemoteLogoTests(SimpleTestCase):
    def test_xlsx_export_is_produced_when_logo_has_no_path(self):
        request = RequestFactory().get("/export")
        request.session = {}
        request.selected_company_instance = SimpleNamespace(
            company="Acme", icon=_NoPathIcon()
        )
        response = render_export_file(
            request, "xlsx", "people", ["A", "B"], [[1, 2]], date_range=""
        )
        self.assertIsInstance(response, HttpResponse)
        self.assertEqual(response.status_code, 200)
