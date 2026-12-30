"""The sheet with the rows an import refused belongs to the person who imported."""

import io
import re
from unittest.mock import patch

import pandas as pd
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import get_resolver, reverse

from base.import_template_data import import_template_frame
from employee.methods.methods import error_data_template
from horilla.tests.security.base import SecurityProofCase

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LINK = re.compile(r"handleDownloadAndRefresh\(event, '(/[^']+)'\)")

# url name, name of the file field, template with the columns
IMPORTS = (
    ("holidays-info-import", "holidays_import", "holiday"),
    ("work-info-import", "file", "work_info"),
    ("project-import", "file", "project"),
    ("asset-import", "asset_import", "asset"),
    ("attendance-info-import", "attendance_import", "attendance"),
    ("attendance-activity-import", "activity_import", "attendance_activity"),
    ("assign-leave-type-info-import", "assign_leave_type_import", "assign_leave"),
    ("leave-request-info-import", "leave_request_import", "leave_request"),
)


class ErrorSheetTests(SecurityProofCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def imported(self, name, field, template, value="not-known"):
        """Import one row of nonsense; returns the address of the error sheet."""
        if template == "work_info":
            columns = [name for name in error_data_template if "Error" not in name]
        else:
            columns = import_template_frame(template).columns
        row = {column: value for column in columns}
        if template == "attendance_activity":
            row["Attendance Date"] = "2025-01-06"
        row = pd.DataFrame([row])
        stream = io.BytesIO()
        row.to_excel(stream, index=False)
        file = SimpleUploadedFile("rows.xlsx", stream.getvalue(), content_type=XLSX)
        response = self.client_as("superuser").post(
            reverse(name), {field: file}, **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        link = LINK.search(response.content.decode())
        self.assertIsNotNone(link, response.content[:300])
        return link.group(1).encode().decode("unicode_escape")

    def test_only_the_person_who_imported_gets_the_sheet(self):
        for name, field, template in IMPORTS:
            with self.subTest(name=name):
                address = self.imported(name, field, template)
                anonymous = self.client_as("anonymous").get(address)
                self.assertEqual(anonymous.status_code, 302)
                self.assertIn("login", anonymous["Location"])
                self.assertEqual(
                    self.client_as("hr_manager").get(address).status_code, 404
                )
                own = self.client_as("superuser").get(address)
                self.assertEqual(own.status_code, 200)
                self.assertIn(".xlsx", own["Content-Disposition"])
                self.assertIn(
                    "not-known", pd.read_excel(io.BytesIO(own.content)).to_string()
                )

    def test_the_sheet_is_kept_for_an_hour(self):
        with patch("django.core.cache.backends.locmem.time.time") as now:
            now.return_value = 2_000_000_000
            address = self.imported(*IMPORTS[0])
            now.return_value += 60 * 59
            self.assertEqual(self.client_as("superuser").get(address).status_code, 200)
            now.return_value += 60 * 2
            self.assertEqual(self.client_as("superuser").get(address).status_code, 404)

    def test_an_import_adds_no_address(self):
        def addresses(patterns):
            return sum(
                addresses(entry.url_patterns) if hasattr(entry, "url_patterns") else 1
                for entry in patterns
            )

        counts = []
        for _round in range(3):
            for name, field, template in IMPORTS:
                self.imported(name, field, template)
            counts.append(addresses(get_resolver().url_patterns))
        # The first requests may still load address lists of the apps.
        self.assertEqual(counts[1], counts[2])

    def test_a_second_import_has_its_own_rows_and_all_columns(self):
        columns = list(error_data_template)
        for value in ("first-one", "second-one"):
            address = self.imported("work-info-import", "file", "work_info", value)
            sheet = self.client_as("superuser").get(address)
            text = pd.read_excel(io.BytesIO(sheet.content)).to_string()
            self.assertIn(value, text)
            self.assertEqual("first-one" in text, value == "first-one")
        self.assertEqual(list(error_data_template), columns)
        self.assertFalse(any(error_data_template.values()))
