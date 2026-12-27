"""
With the export setting off, no export route of the project hands out a file
to a user who holds every permission but the export ones.
"""

import re

from django.contrib.auth.models import Permission
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from horilla.tests.security.test_release_b2_pay_exports import export_setting
from horilla.tests.security.test_release_b2_pay_reads import PayrollDataCase

# Files that are not an export of records: empty import templates, the rows of
# the caller's own import, and the printed payslip.
NOT_EXPORTS = {
    "holidays-excel-template",
    "roster-template-download",
    "leave-request-excel",
    "assign-leave-type-excel",
    "asset-excel",
    "attendance-excel",
    "attendance-activity-import-excel",
    "master-import-template",
    "master-import-download",
}
PRINTED_PAYSLIP = "payroll/payslip-download/"

# Exports of other modules that do not ask the export setting yet. Take a name
# out when its route does; do not add one.
NOT_YET = {
    "work-record-export",
    "attendance-monthly-summary-export",
    "survey-export",
}

FILE_TYPES = ("spreadsheet", "ms-excel", "csv", "pdf")


def routes(patterns, prefix=""):
    for entry in patterns:
        path = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            yield from routes(entry.url_patterns, path)
        elif isinstance(entry, URLPattern):
            yield path, entry.name


def is_file(response):
    kind = response.get("Content-Type", "")
    return "attachment" in response.get("Content-Disposition", "") or any(
        name in kind for name in FILE_TYPES
    )


class ExportWalkTests(PayrollDataCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from surveys.models import Survey

        cls.survey = Survey.objects.create(title="B2PAY survey")
        cls.employee_user.user_permissions.set(
            Permission.objects.exclude(codename__startswith="export_")
        )

    def export_routes(self):
        for path, name in routes(get_resolver().url_patterns):
            label = f"{path} {name}"
            if (
                path.startswith("admin/")
                or not re.search("export|excel|download", label)
                or name in NOT_EXPORTS
                or PRINTED_PAYSLIP in path
            ):
                continue
            url = "/" + path.replace("<slug:slug>", "joiners-leavers").replace(
                "<int:pk>", str(self.survey.pk)
            ).replace("<int:emp_id>", str(self.colleague.pk))
            yield name, re.sub(r"<[^>]+>", "1", url)

    def handed_out(self):
        """The export routes that answer with a file."""
        page = self.client_as("employee")
        api = APIClient(raise_request_exception=False)
        api.force_authenticate(user=self.employee_user)
        api.force_login(self.employee_user)
        found = set()
        for name, url in self.export_routes():
            client = api if url.startswith("/api/") else page
            for call in (client.get, client.post):
                if is_file(call(url, HTTP_REFERER="http://testserver/")):
                    found.add(name)
        return found

    def test_no_export_ignores_the_setting(self):
        export_setting(True)
        open_routes = self.handed_out()
        # The walk reaches the exports; otherwise it would prove nothing.
        self.assertGreater(len(open_routes), 20, sorted(open_routes))
        self.assertLessEqual(
            {
                "payslip-info-export",
                "payslip-detailed-export",
                "dashboard-export",
                "contract-export",
                "payroll-contribution-export",
                "standard-report-export",
            },
            open_routes,
        )
        export_setting(False)
        self.assertEqual(self.handed_out() - NOT_YET, set())
