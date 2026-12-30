"""Imported sheets: a file that is too large or cannot be read is refused with a clear message."""

import io
import zipfile

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from openpyxl import Workbook

from horilla.tests.security.base import SecurityProofCase

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TOO_LARGE = "too large"


def workbook(rows=2, columns=3, cells=()):
    """An .xlsx file; `cells` are extra (reference, value) pairs."""
    book = Workbook()
    sheet = book.active
    for row in range(rows):
        sheet.append([f"r{row}c{column}" for column in range(columns)])
    for reference, value in cells:
        sheet[reference] = value
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def upload(content, name="sheet.xlsx", kind=XLSX):
    return SimpleUploadedFile(name, content, content_type=kind)


class ImportPageTests(SecurityProofCase):
    """Every page that imports a sheet, with the limit of rows set to five."""

    # url name, name of the file field, whether a CSV file is taken too
    PAGES = (
        ("attendance-info-import", "attendance_import", True),
        ("attendance-activity-import", "activity_import", False),
        ("attendance-regularisation-import", "regularisation_file", True),
        ("attendance-daywise-import", "regularisation_file", False),
        ("asset-import", "asset_import", True),
        ("project-import", "file", True),
        ("work-info-import", "file", True),
        ("assign-leave-type-info-import", "assign_leave_type_import", False),
        ("leave-request-info-import", "leave_request_import", True),
        ("holidays-info-import", "holidays_import", True),
        ("rotating-shift-assign-info-import", "file", True),
        ("roster-import", "file", False),
        ("pay-adjustment-import", "file", True),
    )

    def send(self, name, field, file, **data):
        browser = self.client_as("superuser")
        session = browser.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        response = browser.post(reverse(name), {field: file, **data}, **self.HTMX)
        said = [str(m) for m in get_messages(response.wsgi_request)]
        return response.status_code, " ".join(
            [response.content.decode(errors="ignore"), *said]
        )

    @override_settings(HORILLA_MAX_SHEET_ROWS=5)
    def test_too_many_rows_are_refused_with_a_message(self):
        lines = b"a,b,c\n" + b"1,2,3\n" * 30
        for name, field, takes_csv in self.PAGES:
            files = [upload(workbook(rows=31))]
            if takes_csv:
                files.append(upload(lines, "sheet.csv", "text/csv"))
            for file in files:
                with self.subTest(page=name, file=file.name):
                    status, text = self.send(name, field, file)
                    self.assertLess(status, 400)
                    self.assertIn(TOO_LARGE, text)

    def test_a_file_that_is_no_sheet_is_refused_with_a_message(self):
        for name, field, _takes_csv in self.PAGES:
            with self.subTest(page=name):
                status, text = self.send(name, field, upload(b"not a sheet"))
                self.assertLess(status, 400)
                self.assertRegex(text, "(?i)could not (be )?read|not a day-wise sheet")

    def test_an_ordinary_sheet_reaches_the_import(self):
        for name, field, _takes_csv in self.PAGES:
            with self.subTest(page=name):
                _status, text = self.send(name, field, upload(workbook()))
                self.assertNotIn(TOO_LARGE, text)
                self.assertNotIn("The file could not be read", text)

    def test_holidays_are_imported_from_both_file_types(self):
        from base.models import Holidays

        titles = ["Holiday Name", "Start Date", "End Date", "Recurring", "Company"]
        book = Workbook()
        book.active.append(titles)
        book.active.append(
            ["From Excel", "2026-05-01", "2026-05-01", "no", "Company A"]
        )
        stream = io.BytesIO()
        book.save(stream)
        text = ",".join(titles) + "\r\nFrom CSV,2026-06-01,2026-06-01,no,Company A\r\n"
        self.send("holidays-info-import", "holidays_import", upload(stream.getvalue()))
        self.send(
            "holidays-info-import",
            "holidays_import",
            upload(text.encode(), "days.csv", "text/csv"),
        )
        names = set(Holidays.objects.entire().values_list("name", flat=True))
        self.assertLessEqual({"From Excel", "From CSV"}, names)


class ReaderTests(SimpleTestCase):
    """The shared reader itself."""

    def read(self, content, name="sheet.xlsx", **options):
        from horilla.upload_limits import read_sheet

        return read_sheet(upload(content, name), **options)

    def refused(self, content, name="sheet.xlsx", text=TOO_LARGE):
        from horilla.upload_limits import UploadRefused

        with self.assertRaises(UploadRefused) as caught:
            self.read(content, name)
        self.assertIn(text, str(caught.exception))

    def test_an_ordinary_sheet_is_read_as_before(self):
        import pandas as pd

        content = workbook(rows=4, columns=6)
        self.assertTrue(self.read(content).equals(pd.read_excel(io.BytesIO(content))))
        lines = b'name,number\n"a, b",007\n"two\nlines",8\n'
        self.assertTrue(
            self.read(lines, "a.csv").equals(pd.read_csv(io.BytesIO(lines)))
        )
        self.assertEqual(self.read(lines, "A.CSV", dtype=str)["number"][0], "007")

    @override_settings(HORILLA_MAX_SHEET_MB=1)
    def test_the_size_of_the_file(self):
        self.refused(b"a,b\n" * 300_000, "a.csv")

    @override_settings(HORILLA_MAX_SHEET_COLUMNS=5)
    def test_the_columns(self):
        self.refused(workbook(columns=6))
        self.refused(b"1,2,3,4,5,6\n", "a.csv")
        self.refused(b"a\n1,2,3,4,5,6\n", "a.csv")
        self.assertEqual(len(self.read(workbook(columns=5)).columns), 5)
        self.assertEqual(len(self.read(b'a,b\n"1,2,3,4,5,6,7",8\n', "a.csv")), 1)

    @override_settings(HORILLA_MAX_SHEET_ROWS=5)
    def test_the_rows(self):
        self.assertEqual(len(self.read(workbook(rows=6))), 5)
        self.assertEqual(len(self.read(b"a\n" + b"1\n" * 5, "a.csv")), 5)
        self.refused(workbook(rows=7))
        self.refused(b"a\n" + b"1\n" * 6, "a.csv")
        # One value far down makes the table as long as many rows.
        self.refused(workbook(cells=[("A900", 1)]))

    @override_settings(HORILLA_MAX_SHEET_CELLS=1000)
    def test_the_cells_between_two_far_values(self):
        self.refused(workbook(cells=[("A60", 1), ("AD1", 1)]))
        self.assertEqual(len(self.read(workbook(cells=[("A60", 1)]))), 59)

    def test_a_format_without_a_value_does_not_count_as_a_row(self):
        from openpyxl.styles import Font

        book = Workbook()
        book.active.append(["a", "b"])
        book.active.append([1, 2])
        book.active["A50"].font = Font(bold=True)
        stream = io.BytesIO()
        book.save(stream)
        with override_settings(HORILLA_MAX_SHEET_ROWS=5):
            self.assertEqual(len(self.read(stream.getvalue())), 1)

    @override_settings(HORILLA_MAX_SHEET_UNPACKED_MB=1)
    def test_what_the_file_unpacks_to(self):
        stream = io.BytesIO(workbook())
        with zipfile.ZipFile(stream, "a", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("xl/extra.xml", b" " * (2 * 1024 * 1024))
        self.assertLess(len(stream.getvalue()), 50_000)
        self.refused(stream.getvalue())

    def test_a_damaged_archive(self):
        self.refused(workbook()[:900], text="could not be read")
