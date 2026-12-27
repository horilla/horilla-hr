"""
Text in a payroll or report export is text: no cell of a produced file is a
formula, and amounts are still numbers.
"""

import csv
import io
import json

from django.test import SimpleTestCase
from django.urls import reverse
from openpyxl import load_workbook

from horilla.export_safety import FORMULA_TRIGGERS, safe_text_cell
from horilla.tests.security.test_release_b1_wp8b_reports import (
    ALL_TIME,
    ReportDataCase,
)
from horilla.tests.security.test_release_b2_pay_reads import FIRST, TODAY
from horilla.tests.security.test_release_b2_pay_reads import PayrollDataCase

MARK = "B2CELL"
TEXTS = [f"{sign}1+2 {MARK}" for sign in "=+-@"]


def workbook_cells(response):
    book = load_workbook(io.BytesIO(response.content))
    return [
        cell
        for sheet in book
        for row in sheet.iter_rows()
        for cell in row
        if cell.value is not None
    ]


class CellAssertions:
    def assertPlainText(self, values):
        """The marked texts are in the file and none starts like a formula."""
        marked = [value for value in values if isinstance(value, str) and MARK in value]
        self.assertTrue(marked, "the texts are not in the file")
        for value in marked:
            self.assertFalse(value.startswith(FORMULA_TRIGGERS), value)

    def assertNoFormula(self, cells, allowed=()):
        for cell in cells:
            if cell.data_type == "f" and str(cell.value) not in allowed:
                self.fail(f"{cell.parent.title}!{cell.coordinate}: {cell.value!r}")

    def assertNumbers(self, values, *numbers):
        found = [
            value
            for value in values
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
        for number in numbers:
            self.assertIn(number, found)


class PayrollExportCellTests(CellAssertions, PayrollDataCase):
    """Names, titles and badge ids that start like a formula, in every export."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Department
        from employee.models import EmployeeWorkInformation
        from payroll.models.models import Allowance, Contract, Deduction, Payslip

        type(cls.colleague).objects.entire().filter(pk=cls.colleague.pk).update(
            employee_first_name=TEXTS[0], badge_id=TEXTS[1]
        )
        type(cls.employee).objects.entire().filter(pk=cls.employee.pk).update(
            employee_first_name=TEXTS[2], badge_id=TEXTS[3]
        )
        department = Department.objects.create(department=TEXTS[0])
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[cls.colleague, cls.employee]
        ).update(department_id=department)
        Contract.objects.entire().filter(employee_id=cls.colleague).update(
            contract_name=TEXTS[0], contract_end_date=TODAY
        )
        # Titles of components everybody has are column headings of the
        # detailed export.
        Allowance.objects.entire().filter(pk=cls.own_allowance.pk).update(
            title=TEXTS[0], include_active_employees=True
        )
        Deduction.objects.entire().filter(pk=cls.own_deduction.pk).update(
            title=TEXTS[1], include_active_employees=True
        )
        for slip in Payslip.objects.entire():
            slip.group_name = TEXTS[3]
            head = slip.pay_head_data
            head["allowances"][0].update(
                allowance_id=cls.own_allowance.pk, title=TEXTS[0], amount=1234.5
            )
            head["post_tax_deductions"][0].update(
                deduction_id=cls.own_deduction.pk,
                title=TEXTS[1],
                amount=77.25,
                employer_contribution_amount=88.75,
            )
            Payslip.objects.entire().filter(pk=slip.pk).update(
                group_name=slip.group_name, pay_head_data=head
            )

    def fetch(self, name, params=None, method="get", query=""):
        client = self.client_as("superuser")
        response = getattr(client, method)(reverse(name) + query, params or {})
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.get("Content-Disposition", ""))
        return response

    period = {
        "start_date": FIRST.isoformat(),
        "end_date": TODAY.isoformat(),
        "from_date": FIRST.isoformat(),
        "to_date": TODAY.isoformat(),
    }

    def test_the_payslip_workbooks(self):
        fields = ["employee_id", "group_name", "net_pay", "status"]
        for name in ("payslip-info-export", "payslip-detailed-export"):
            with self.subTest(route=name):
                cells = workbook_cells(self.fetch(name, {"selected_fields": fields}))
                self.assertNoFormula(cells)
                self.assertPlainText([cell.value for cell in cells])

    def test_the_detailed_payslip_workbook_keeps_headings_and_amounts(self):
        cells = workbook_cells(
            self.fetch("payslip-detailed-export", {"selected_fields": ["employee_id"]})
        )
        headings = [cell.value for cell in cells if cell.row == 2]
        self.assertIn("'" + TEXTS[0], headings)
        self.assertIn("'" + TEXTS[1], headings)
        self.assertNumbers([cell.value for cell in cells], 1234.5, 77.25, 2469.0)
        # The filler of the totals row stays a plain dash or a total.
        self.assertNotIn("'-", [cell.value for cell in cells])

    def test_the_dashboard_workbook(self):
        cells = workbook_cells(
            self.fetch(
                "dashboard-export",
                {**self.period, "contributions": [self.colleague.pk]},
                method="post",
            )
        )
        self.assertNoFormula(cells)
        values = [cell.value for cell in cells]
        self.assertPlainText(values)
        self.assertNumbers(values, 4099.75, 88.75, 77.25)

    def test_the_contract_workbook(self):
        cells = workbook_cells(
            self.fetch(
                "contract-export",
                {"selected_fields": ["contract_name", "employee_id", "wage"]},
            )
        )
        self.assertNoFormula(cells)
        self.assertPlainText([cell.value for cell in cells])

    def test_the_contribution_file(self):
        response = self.fetch("payroll-contribution-export", self.period)
        rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
        values = [value for row in rows for value in row]
        self.assertPlainText(values)
        self.assertIn("'" + TEXTS[1], values)
        self.assertIn("77.25", values)
        self.assertIn("88.75", values)

    def test_the_component_report_files(self):
        from payroll.methods import component_report

        for kind, component, amount in (
            ("allowance", self.own_allowance, 1234.5),
            ("deduction", self.own_deduction, 77.25),
        ):
            for scope in ("summary", "detail"):
                columns = (
                    component_report.summary_columns(kind, False)
                    if scope == "summary"
                    else component_report.detail_columns(kind, False)
                )
                query = f"?kind={kind}&from_date={self.period['from_date']}&to_date={self.period['to_date']}"
                data = {
                    "scope": scope,
                    "component_id": component.pk,
                    "columns": json.dumps([[str(c[0]), c[1]] for c in columns]),
                }
                with self.subTest(kind=kind, scope=scope, format="xlsx"):
                    cells = workbook_cells(
                        self.fetch(
                            "payroll-component-report-export",
                            {**data, "format": "xlsx"},
                            "post",
                            query,
                        )
                    )
                    self.assertNoFormula(cells)
                    self.assertPlainText([cell.value for cell in cells])
                    self.assertTrue(
                        any(isinstance(cell.value, (int, float)) for cell in cells)
                    )
                with self.subTest(kind=kind, scope=scope, format="csv"):
                    response = self.fetch(
                        "payroll-component-report-export",
                        {**data, "format": "csv"},
                        "post",
                        query,
                    )
                    text = response.content.decode("utf-8-sig")
                    self.assertPlainText(
                        [v for row in csv.reader(io.StringIO(text)) for v in row]
                    )


class ReportExportCellTests(CellAssertions, ReportDataCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import Department
        from employee.models import EmployeeWorkInformation
        from payroll.models.models import LoanAccount, Reimbursement

        type(cls.colleague).objects.entire().filter(pk=cls.colleague.pk).update(
            employee_first_name=TEXTS[0], badge_id=TEXTS[1]
        )
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            department_id=Department.objects.create(department=TEXTS[2]),
            location=TEXTS[3],
        )
        LoanAccount.objects.entire().update(title=TEXTS[0])
        Reimbursement.objects.entire().update(title=TEXTS[0])
        type(cls.company_a).objects.filter(pk=cls.company_a.pk).update(
            company=TEXTS[0], address=TEXTS[1]
        )

    def test_every_standard_report(self):
        """Only the totals of the data sheet are formulas."""
        from report.registry import list_reports

        client = self.client_as("superuser")
        seen = 0
        for definition in list_reports():
            url = reverse("standard-report-export", args=[definition.slug])
            with self.subTest(report=definition.slug, format="xlsx"):
                response = client.get(f"{url}?{ALL_TIME}&format=xlsx")
                self.assertEqual(response.status_code, 200)
                cells = workbook_cells(response)
                for cell in cells:
                    if cell.data_type == "f":
                        self.assertEqual(cell.parent.title, "Data")
                        self.assertRegex(cell.value, r"^=SUM\([A-Z]+\d+:[A-Z]+\d+\)$")
                    elif isinstance(cell.value, str) and MARK in cell.value:
                        self.assertFalse(cell.value.startswith(FORMULA_TRIGGERS))
                        seen += 1
            with self.subTest(report=definition.slug, format="csv"):
                response = client.get(f"{url}?{ALL_TIME}&format=csv")
                text = response.content.decode("utf-8-sig")
                for row in csv.reader(io.StringIO(text)):
                    for value in row:
                        if MARK in value:
                            self.assertFalse(value.startswith(FORMULA_TRIGGERS), value)
        self.assertGreater(seen, 20)

    def test_every_sheet_of_the_workbook(self):
        """Titles, labels, hints, filters, series and categories."""
        from report.export import export_xlsx

        text = TEXTS[0]
        response = export_xlsx(
            {
                "title": text,
                "slug": text,
                "domain": text,
                "period": {"from_date": "2026-01-01", "to_date": "2026-01-31"},
                "period_note": text,
                "narrative": text,
                "message": text,
                "kpis": [
                    {
                        "label": text,
                        "value": -12.5,
                        "prior_value": text,
                        "delta_label": "-12 (-5.0%)",
                        "hint": text,
                    }
                ],
                "charts": [
                    {
                        "id": "c",
                        "title": text,
                        "categories": TEXTS,
                        "series": [{"name": text, "data": [-1, 2.5, 3, 4]}],
                    }
                ],
                "table": {
                    "columns": [{"key": "a", "label": text}, {"key": "b"}],
                    "rows": [{"a": value, "b": -7.5} for value in TEXTS],
                },
            },
            filename="x.xlsx",
            meta={
                "company": {"name": text, "address": text, "city": text, "zip": "1"},
                "user": text,
                "filters_pairs": [(text, text)],
                "product_name": text,
            },
        )
        cells = workbook_cells(response)
        for cell in cells:
            if cell.data_type == "f":
                self.assertEqual(cell.parent.title, "Data")
                self.assertTrue(cell.value.startswith("=SUM("), cell.value)
        for sheet in ("Cover", "Data", "Charts"):
            with self.subTest(sheet=sheet):
                values = [c.value for c in cells if c.parent.title == sheet]
                self.assertPlainText([v for v in values if not self.is_total(v)])
        values = [cell.value for cell in cells]
        self.assertNumbers(values, -12.5, -1, 2.5, -7.5)
        self.assertIn("-12 (-5.0%)", values)

    @staticmethod
    def is_total(value):
        return isinstance(value, str) and value.startswith("=SUM(")


class SafeTextCellTests(SimpleTestCase):
    def test_numbers_and_their_text_stay_as_they_are(self):
        for value in (-5, 1.5, None, True, "-5", "+12.5%", "-1.0 pp", "-", "—"):
            self.assertEqual(safe_text_cell(value), value)
        self.assertEqual(safe_text_cell("-1,200 (-5.0%)"), "-1,200 (-5.0%)")

    def test_other_text_is_guarded(self):
        for value in (*TEXTS, "-5-3", "+1 call", "-1\n", "-cmd|x", "\t=1", "—A1"):
            self.assertEqual(safe_text_cell(value), "'" + value)
