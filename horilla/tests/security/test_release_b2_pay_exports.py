"""
Payroll exports: bank details need the bank permission, and every export
follows the export setting.
"""

import datetime
import io

from django.urls import reverse
from openpyxl import load_workbook

from horilla.tests.security.test_release_b1_wp8b_reports import grant, text
from horilla.tests.security.test_release_b2_pay_reads import (
    FIRST,
    TODAY,
    PayrollDataCase,
    refused,
)

ACCOUNT = "B2PAY-ACC-0099887766"
BANK = "B2PAY Savings Bank"
BANK_FIELDS = {
    "bank_name": BANK,
    "branch": "B2PAY-branch",
    "account_number": ACCOUNT,
    "any_other_code1": "B2PAY-code-1",
    "any_other_code2": "B2PAY-code-2",
    "country": "B2PAY-country",
    "state": "B2PAY-state",
    "city": "B2PAY-city",
}
BANK_COLUMNS = [f"employee_id__employee_bank_details__{name}" for name in BANK_FIELDS]
EXPORTS = ("payslip-info-export", "payslip-detailed-export")


def sheet_text(response):
    """Every cell of an exported workbook."""
    book = load_workbook(io.BytesIO(response.content))
    return " ".join(
        str(cell)
        for sheet in book
        for row in sheet.iter_rows(values_only=True)
        for cell in row
        if cell is not None
    )


def is_download(response):
    return "attachment" in response.get("Content-Disposition", "")


def export_setting(enabled):
    """The export setting of every company and of "all companies"."""
    from base.models import Company, DefaultExportPermission

    DefaultExportPermission.objects.all().delete()
    for company in (None, *Company.objects.all()):
        DefaultExportPermission.objects.create(company_id=company, is_enabled=enabled)


class PayslipBankColumnTests(PayrollDataCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from employee.models import EmployeeBankDetails

        EmployeeBankDetails.objects.entire().filter(employee_id=cls.colleague).delete()
        EmployeeBankDetails.objects.bulk_create(
            [EmployeeBankDetails(employee_id=cls.colleague, **BANK_FIELDS)]
        )
        grant(cls.employee_user, "payroll.view_payslip", "payroll.change_payslip")

    def download(self, name):
        response = self.client_as("employee").get(
            reverse(name),
            {
                "selected_fields": ["employee_id", "net_pay", *BANK_COLUMNS],
                "employee_id": self.colleague.pk,
            },
        )
        self.assertTrue(is_download(response), response.status_code)
        return sheet_text(response)

    def test_the_files_hold_no_bank_details_without_the_bank_permission(self):
        for name in EXPORTS:
            with self.subTest(route=name):
                exported = self.download(name)
                self.assertIn("4099.75", exported)
                for value in BANK_FIELDS.values():
                    self.assertNotIn(value, exported)

    def test_the_files_hold_them_with_the_bank_permission(self):
        grant(self.employee_user, "employee.view_employeebankdetails")
        for name in EXPORTS:
            with self.subTest(route=name):
                exported = self.download(name)
                for value in BANK_FIELDS.values():
                    self.assertIn(value, exported)

    def test_the_forms_offer_them_only_with_the_bank_permission(self):
        forms = (*EXPORTS[:1], "payslip-bulk-export-data")
        for name in forms:
            with self.subTest(route=name):
                page = self.client_as("employee").get(reverse(name), **self.HTMX)
                self.assertIn('value="net_pay"', text(page))
                self.assertNotLeaked(page, *BANK_COLUMNS)
        grant(self.employee_user, "employee.view_employeebankdetails")
        for name in forms:
            with self.subTest(route=name, permitted=True):
                page = text(self.client_as("employee").get(reverse(name), **self.HTMX))
                for column in BANK_COLUMNS:
                    self.assertIn(column, page)


class ExportFormTests(PayrollDataCase):
    def test_the_payslip_export_form_needs_the_permission_of_the_export(self):
        url = reverse("payslip-bulk-export-data")
        response = self.client_as("employee").get(url, **self.HTMX)
        self.assertTrue(refused(response))
        self.assertNotLeaked(response, self.colleague.get_full_name())
        grant(self.employee_user, "payroll.change_payslip")
        response = self.client_as("employee").get(url, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        self.assertIn('value="net_pay"', text(response))

    def test_the_payslip_menu_offers_only_the_exports_that_open(self):
        def menu():
            return text(
                self.client_as("employee").get(reverse("payslip-navbar"), **self.HTMX)
            )

        export, report = (
            reverse("payslip-bulk-export-data"),
            reverse("payslip-detailed-export"),
        )
        page = menu()
        self.assertNotIn(export, page)
        self.assertNotIn(report, page)
        grant(
            self.employee_user,
            "payroll.view_payslip",
            "payroll.add_payslip",
            "payroll.change_payslip",
        )
        page = menu()
        self.assertIn(export, page)
        self.assertIn(report, page)
        export_setting(False)
        page = menu()
        self.assertNotIn(export, page)
        self.assertNotIn(report, page)


class ExportSettingTests(PayrollDataCase):
    """With the export setting off, only holders of the export permission export."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        grant(
            cls.employee_user,
            "payroll.view_payslip",
            "payroll.change_payslip",
            "payroll.view_contract",
            "payroll.add_contract",
        )

    PERIOD = {
        "from_date": FIRST.isoformat(),
        "to_date": (TODAY + datetime.timedelta(days=31)).isoformat(),
    }
    DOWNLOADS = {
        "payslip-info-export": "payroll.export_payslip",
        "payslip-detailed-export": "payroll.export_payslip",
        "dashboard-export": "payroll.export_payslip",
        "payroll-contribution-export": "payroll.export_payslip",
    }
    FORMS = {
        "payslip-info-export": "payroll.export_payslip",
        "payslip-detailed-export": "payroll.export_payslip",
        "payslip-bulk-export-data": "payroll.export_payslip",
        "contracts-export": "payroll.export_contract",
        "contract-export": "payroll.export_contract",
    }

    def check(self, routes, exported, **headers):
        for name, perm in routes.items():
            url = reverse(name)
            with self.subTest(route=name):
                self.employee_user.user_permissions.filter(
                    codename__startswith="export_"
                ).delete()
                export_setting(True)
                response = self.client_as("employee").get(url, self.PERIOD, **headers)
                self.assertTrue(exported(response), "the setting is on")
                export_setting(False)
                response = self.client_as("employee").get(url, self.PERIOD, **headers)
                self.assertFalse(exported(response), "the setting is off")
                grant_export(self.employee_user, perm)
                response = self.client_as("employee").get(url, self.PERIOD, **headers)
                self.assertTrue(exported(response), "export permission held")

    def test_the_downloads_follow_the_setting(self):
        self.check(self.DOWNLOADS, is_download)

    def test_the_export_forms_follow_the_setting(self):
        self.check(
            self.FORMS,
            lambda response: "selected_fields" in text(response)
            or "payslipReportForm" in text(response),
            **self.HTMX,
        )

    def test_the_audit_activity_report_export_follows_the_setting(self):
        from report.access import user_can_export_report
        from report.registry import get_report

        definition = get_report("audit-activity")
        grant(self.employee_user, "horilla_audit.view_audittag")
        user = type(self.employee_user).objects.get(pk=self.employee_user.pk)
        for enabled in (True, False):
            export_setting(enabled)
            with self.subTest(enabled=enabled):
                self.assertEqual(
                    user_can_export_report(
                        user, definition, request=self.request_of(user)
                    ),
                    enabled,
                )

    def request_of(self, user):
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.user = user
        request.session = {}
        return request

    def test_every_standard_report_names_the_records_it_exports(self):
        from report.registry import list_reports

        for definition in list_reports():
            with self.subTest(report=definition.slug):
                self.assertTrue(definition.export_model)


def grant_export(user, name):
    """The export permissions are created by the models or a migration."""
    from django.contrib.auth.models import Permission
    from django.contrib.contenttypes.models import ContentType

    app, codename = name.split(".")
    content_type = ContentType.objects.get(
        app_label=app, model=codename.removeprefix("export_")
    )
    permission, _created = Permission.objects.get_or_create(
        content_type=content_type, codename=codename, defaults={"name": codename}
    )
    user.user_permissions.add(permission)
