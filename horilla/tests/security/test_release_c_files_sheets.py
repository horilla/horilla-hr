"""Imported sheets: a file that is too large or cannot be read is refused with a clear message."""

import io
import random
import re
import warnings
import zipfile
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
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
        text = (
            ",".join(titles)
            + "\r\nFrom CSV,2026-06-01,2026-06-01,no,Company A\r\n"
            + "Caf\u00e9,2026-06-02,2026-06-02,no,Company A\r\n"
        )
        self.send("holidays-info-import", "holidays_import", upload(stream.getvalue()))
        self.send(
            "holidays-info-import",
            "holidays_import",
            upload(text.encode("cp1252"), "days.csv", "text/csv"),
        )
        names = set(Holidays.objects.entire().values_list("name", flat=True))
        # A character of another encoding is left out, the row is kept.
        self.assertLessEqual({"From Excel", "From CSV", "Caf"}, names)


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


SHEET_1 = "xl/worksheets/sheet1.xml"


def changed(content, edit=None, extra=None, **edits):
    """
    An .xlsx file with other XML for its first worksheet and with more parts.
    `edits` change the workbook, its relationships and the list of parts.
    """
    changes = {
        SHEET_1: edit,
        "xl/workbook.xml": edits.get("workbook"),
        "xl/_rels/workbook.xml.rels": edits.get("relations"),
        "[Content_Types].xml": edits.get("types"),
    }
    stream = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old:
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as new:
            for name in old.namelist():
                part = old.read(name)
                if changes.get(name):
                    part = changes[name](part.decode()).encode()
                new.writestr(name, part)
            for name, part in (extra or {}).items():
                new.writestr(name, part)
    return stream.getvalue()


@override_settings(
    HORILLA_MAX_SHEET_ROWS=50,
    HORILLA_MAX_SHEET_COLUMNS=20,
    HORILLA_MAX_SHEET_CELLS=200,
)
class EarlyCheckTests(SimpleTestCase):
    """What is refused before pandas or openpyxl opens the file."""

    def refused(self, content, name="sheet.xlsx", text=TOO_LARGE):
        from horilla import upload_limits

        own_reader = "csv_text" if name.endswith(".csv") else "sheet_content"
        for function in ("read_sheet", own_reader):
            with (
                self.subTest(function=function),
                patch("pandas.read_excel") as excel,
                patch("pandas.read_csv") as lines,
                patch("openpyxl.load_workbook") as book,
                self.assertRaises(upload_limits.UploadRefused) as caught,
            ):
                getattr(upload_limits, function)(upload(content, name))
            self.assertIn(text, str(caught.exception))
            for reader in (excel, lines, book):
                reader.assert_not_called()

    def read(self, content, name="sheet.xlsx"):
        from horilla.upload_limits import read_sheet

        return read_sheet(upload(content, name))

    def test_a_row_number_is_plain_digits(self):
        small = workbook(rows=2, columns=1)
        for number in (" 100", "1e2", "100.0", "+9", "0", "1048577", "\u0661", ""):
            with self.subTest(number=number):
                self.refused(
                    changed(
                        small,
                        lambda xml, number=number: xml.replace(
                            '<row r="2"', f'<row r="{number}"'
                        ).replace('r="A2"', ""),
                    ),
                    text="could not be read",
                )
        self.refused(
            changed(small, lambda xml: xml.replace('<row r="2"', '<row r="100"'))
        )
        for reference in ("XFE2", "AAAA2", "A 2", "A", "2", "A0"):
            with self.subTest(reference=reference):
                self.refused(
                    changed(
                        small,
                        lambda xml, reference=reference: xml.replace("A2", reference),
                    ),
                    text="could not be read",
                )

    def test_a_worksheet_is_found_through_the_workbook(self):
        def other_root(xml):
            return xml.replace("<worksheet", "<other").replace("</worksheet", "</other")

        self.refused(changed(workbook(rows=100, columns=1), other_root))

        def moved(content, name):
            stream = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(content)) as old:
                with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as new:
                    for part in old.namelist():
                        text = old.read(part).replace(b"worksheets/sheet1.xml", name)
                        target = part.replace("worksheets/sheet1.xml", name.decode())
                        new.writestr(target, text)
            return stream.getvalue()

        self.refused(moved(workbook(rows=100, columns=1), b"media/a.png"))
        self.assertEqual(len(self.read(moved(workbook(rows=3), b"media/a.png"))), 2)

        # A child element of the entry names another part than its attribute.
        with zipfile.ZipFile(io.BytesIO(workbook(rows=100, columns=1))) as large:
            other = large.read(SHEET_1)
        kind = (
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
            "/worksheet"
        )
        self.refused(
            changed(
                workbook(),
                extra={"xl/worksheets/other.bin": other},
                workbook=lambda xml: re.sub(
                    r"(<sheet [^>]*?)\s*/>", r"\1><id>rId9</id></sheet>", xml
                ),
                relations=lambda xml: xml.replace(
                    "</Relationships>",
                    f'<Relationship Id="rId9" Type="{kind}" '
                    'Target="worksheets/other.bin"/></Relationships>',
                ),
            )
        )

    def test_a_row_of_another_namespace_is_no_row(self):
        def without_numbers(xml):
            xml = re.sub(r' r="[A-Z]*[0-9]+"', "", xml)
            return xml.replace("</row>", '</row><x:row xmlns:x="urn:x" r="1"/>')

        self.refused(changed(workbook(rows=100, columns=1), without_numbers))
        content = changed(workbook(rows=4, columns=2), without_numbers)
        self.assertEqual(self.read(content).shape, (3, 2))

    def test_the_lookup_of_the_worksheets(self):
        """openpyxl is asked with names of its own code: they have to be there."""
        from openpyxl.packaging.manifest import Manifest
        from openpyxl.reader.excel import _find_workbook_part
        from openpyxl.reader.workbook import WorkbookParser
        from openpyxl.xml.functions import fromstring

        with zipfile.ZipFile(io.BytesIO(workbook())) as archive:
            manifest = Manifest.from_tree(
                fromstring(archive.read("[Content_Types].xml"))
            )
            part = _find_workbook_part(manifest)
            self.assertEqual(part.PartName, "/xl/workbook.xml")
            parser = WorkbookParser(archive, part.PartName[1:], keep_links=False)
            parser.parse()
            ((sheet, relation),) = parser.find_sheets()
        self.assertEqual((sheet.name, relation.target), ("Sheet", SHEET_1))
        # Without the lookup no file is accepted.
        with patch(
            "openpyxl.reader.workbook.WorkbookParser.find_sheets",
            side_effect=AttributeError,
        ):
            self.refused(workbook(), text="could not be read")

    def test_a_worksheet_is_complete_and_plain_xml(self):
        for edit in (
            lambda xml: xml.replace("</sheetData>", ""),
            lambda xml: "<!DOCTYPE worksheet>" + xml.partition("?>")[2],
            lambda xml: '<?xml version="1.0" encoding="iso-8859-1"?>' + xml,
            lambda xml: xml.replace("<row ", "<row><row ", 1).replace(
                "</row>", "</row></row>", 1
            ),
        ):
            self.refused(changed(workbook(), edit), text="could not be read")

    def test_only_an_archive_is_an_xlsx_file(self):
        for content in (
            b"xx" + workbook(),
            b"",
            b"PK",
            # The start of an .xls file: there is no reader for the older format.
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600,
        ):
            self.refused(content, text="could not be read")

    @patch("horilla.upload_limits.MORE_ELEMENTS", 1000)
    def test_many_elements_in_another_part(self):
        def with_elements(count):
            more = "<a>" + "<b/>" * count + "</a>"
            return changed(workbook(), extra={"xl/more.xml": more})

        self.assertEqual(len(self.read(with_elements(1000))), 1)
        self.refused(with_elements(2000))

    def test_a_workbook_with_other_parts_is_read(self):
        from openpyxl.chart import BarChart, Reference
        from openpyxl.comments import Comment

        book = Workbook()
        sheet = book.active
        for number in range(5):
            sheet.append([f"name {number}", number])
        sheet["A1"].comment = Comment("Synthetic", "Author")
        chart = BarChart()
        chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=5))
        sheet.add_chart(chart, "D2")
        book.create_sheet("Second").append(["x"])
        book.create_sheet("Hidden").sheet_state = "hidden"
        stream = io.BytesIO()
        book.save(stream)
        content = changed(
            stream.getvalue(),
            extra={
                "xl/media/image1.svg": '<!DOCTYPE svg><svg xmlns="x"/>',
                "xl/media/image2.png": b"\x89PNG\r\n\x1a\n\0\0",
                "xl/pivotCache/pivotCacheRecords1.xml": "<records>"
                + '<r><x v="1"/></r>' * 300
                + "</records>",
                # Rows of a picture's position are no rows of a sheet.
                "xl/drawings/drawing9.xml": '<d xmlns:xdr="urn:drawing">'
                + "<xdr:row>70000</xdr:row>" * 300
                + "</d>",
            },
        )
        with patch("openpyxl.reader.excel.find_images") as drawings:
            self.assertEqual(self.read(content).shape, (4, 2))
        # The chart next to the data is allowed: it is not read.
        drawings.assert_not_called()

    def test_a_sheet_that_only_holds_a_chart(self):
        from openpyxl.chart import BarChart, Reference

        book = Workbook()
        for number in range(5):
            book.active.append([number])
        chart = BarChart()
        chart.add_data(Reference(book.active, min_col=1, min_row=1, max_row=5))
        book.create_chartsheet("Chart").add_chart(chart)
        stream = io.BytesIO()
        book.save(stream)
        with patch("openpyxl.reader.excel.find_images") as drawings:
            self.refused(stream.getvalue(), text="only holds a chart")
        drawings.assert_not_called()
        del book["Chart"]
        stream = io.BytesIO()
        book.save(stream)
        self.assertEqual(self.read(stream.getvalue()).shape, (4, 1))

    def test_empty_rows_with_a_format(self):
        blank = "".join(f'<row r="{n}"><c r="A{n}" s="0"/></row>' for n in range(3, 90))
        content = changed(
            workbook(rows=2),
            lambda xml: xml.replace("</sheetData>", blank + "</sheetData>"),
        )
        self.assertEqual(len(self.read(content)), 1)
        many = '<row r="3"><c r="XFD3" s="0"/></row>'
        self.refused(
            changed(
                workbook(rows=2),
                lambda xml: xml.replace("</sheetData>", many + "</sheetData>"),
            )
        )

    def test_exactly_at_the_limit(self):
        self.assertEqual(self.read(workbook(rows=10, columns=20)).shape, (9, 20))
        self.assertEqual(self.read(workbook(rows=51, columns=3)).shape, (50, 3))
        self.refused(workbook(rows=11, columns=20))
        self.refused(workbook(rows=52, columns=3))
        line = b",".join([b"1"] * 20) + b"\n"
        self.assertEqual(self.read(line * 10, "a.csv").shape, (9, 20))
        self.assertEqual(self.read(b"a\n" * 51, "a.csv").shape, (50, 1))
        self.refused(line * 11, "a.csv")
        self.refused(b"a\n" * 52, "a.csv")

    def test_the_line_ends_of_a_csv_file(self):
        header = ",".join(f"c{number}" for number in range(20))
        for end in ("\n", "\r", "\r\n"):
            with self.subTest(end=end):
                small = end.join(["a,b", "1,2", "3,4", ""]).encode()
                self.assertEqual(self.read(small, "a.csv").shape, (2, 2))
                # Short rows are filled up to the width of the header.
                self.refused(end.join([header] + ["1"] * 40).encode(), "a.csv")
                self.refused(("a" + end).encode() * 100, "a.csv")

    def test_quoted_texts_of_a_csv_file(self):
        text = b'name,note\n"a, b","one\ntwo\r\nthree, ""four"""\n'
        for start in (b"", b"\xef\xbb\xbf"):
            table = self.read(start + text, "a.csv")
            self.assertEqual(list(table.columns), ["name", "note"])
            self.assertEqual(table["name"][0], "a, b")
        self.refused(b'"a\n"' + b",b" * 30 + b"\n1\n", "a.csv")
        self.refused(b'\xef\xbb\xbf"a\n","b"' + b"\n1" * 60, "a.csv")
        for marks in range(4):
            self.refused(
                b"\xef\xbb\xbf" * marks + b'"a\n"b"\n' + b"x\n" * 100 + b'"\n', "a.csv"
            )
        self.refused(b"," * 1000, "a.csv")

    def test_a_long_text_in_one_cell_of_a_csv_file(self):
        text = "a long note; " * 20_000
        table = self.read(f'name,note\nx,"{text}"\n'.encode(), "a.csv")
        self.assertEqual(table["note"][0], text)

    def test_a_part_is_named_by_one_entry(self):
        def entries(count):
            return lambda xml: re.sub(
                r"<sheet [^>]*/>",
                lambda entry: "".join(
                    entry[0]
                    .replace('name="Sheet"', f'name="S{number}"')
                    .replace('sheetId="1"', f'sheetId="{number}"')
                    for number in range(1, count + 1)
                ),
                xml,
            )

        self.assertEqual(len(self.read(changed(workbook(), workbook=entries(1)))), 1)
        self.refused(changed(workbook(), workbook=entries(2)), text="could not be read")
        book = Workbook()
        for number in range(4):
            book.create_sheet(f"More {number}")
        stream = io.BytesIO()
        book.save(stream)
        self.assertEqual(len(self.read(stream.getvalue())), 0)
        with patch("horilla.upload_limits.MOST_SHEETS", 4):
            self.refused(stream.getvalue(), text="could not be read")

    def test_a_link_to_another_file_is_not_opened(self):
        from horilla.upload_limits import open_workbook, worksheet_rows

        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        package = "http://schemas.openxmlformats.org/package/2006/relationships"
        link = (
            f'<externalLink xmlns="{main}"><externalBook xmlns:r="{office}" '
            'r:id="rId1"><sheetNames><sheetName val="a"/></sheetNames><sheetDataSet>'
            '<sheetData sheetId="0"><row r="900000"><cell r="A900000"><v>1</v></cell>'
            "</row></sheetData></sheetDataSet></externalBook></externalLink>"
        )
        part = "xl/externalLinks/externalLink1.xml"
        kind = "application/vnd.openxmlformats-officedocument.spreadsheetml"
        content = changed(
            workbook(rows=3),
            extra={
                part: link,
                "xl/externalLinks/_rels/externalLink1.xml.rels": (
                    f'<Relationships xmlns="{package}"><Relationship Id="rId1" '
                    f'Type="{office}/externalLinkPath" Target="other.xlsx" '
                    'TargetMode="External"/></Relationships>'
                ),
            },
            types=lambda xml: xml.replace(
                "</Types>",
                f'<Override PartName="/{part}" ContentType="{kind}.externalLink+xml"/>'
                "</Types>",
            ),
            workbook=lambda xml: xml.replace(
                "</sheets>",
                "</sheets><externalReferences>"
                + f'<externalReference xmlns:r="{office}" r:id="rId77"/>' * 3
                + "</externalReferences>",
            ),
            relations=lambda xml: xml.replace(
                "</Relationships>",
                f'<Relationship Id="rId77" Type="{office}/externalLink" '
                f'Target="/{part}"/></Relationships>',
            ),
        )
        self.assertEqual(self.read(content).shape, (2, 3))
        with patch("openpyxl.reader.workbook.read_external_link") as opened:
            book = open_workbook(upload(content))
            self.assertEqual(len(list(worksheet_rows(book.active))), 3)
        opened.assert_not_called()

    def test_a_large_second_worksheet(self):
        book = Workbook()
        book.active.append(["a"])
        second = book.create_sheet("Second")
        for number in range(100):
            second.append([number])
        stream = io.BytesIO()
        book.save(stream)
        self.refused(stream.getvalue())

    def test_the_text_that_is_checked_is_the_text_that_is_read(self):
        from horilla.upload_limits import csv_text

        # Without the byte in the middle the quoted text goes on.
        content = b'"a"\xff"b\n"\n' + b"x\n" * 100 + b'"\n'
        with self.assertRaises(ValidationError):
            csv_text(upload(content, "a.csv"))
        self.assertEqual(csv_text(upload(b"Caf\xe9,1\n", "a.csv")), "Caf,1\n")


class ComparisonTests(SimpleTestCase):
    """The check counts at least what the reader makes of the same file."""

    def let_through(self, function, file, rows, columns):
        """The limits below the real size that did not stop the file."""
        from horilla.upload_limits import UploadRefused

        passed = []
        for name, most in (
            ("ROWS", rows - 2),
            ("COLUMNS", columns - 1),
            ("CELLS", rows * columns - 1),
        ):
            if most < 0:
                continue
            with override_settings(**{f"HORILLA_MAX_SHEET_{name}": most}):
                try:
                    function(file())
                except UploadRefused:
                    continue
            passed.append(name)
        return passed

    def test_csv_files(self):
        import csv

        import pandas as pd

        from horilla.upload_limits import csv_text

        draw = random.Random(20261230)
        compared = 0
        for _index in range(2500):
            length = draw.randint(1, 24)
            content = "\ufeff" * draw.choice([0, 0, 0, 1, 2, 3]) + "".join(
                draw.choice('",\r\n a1\t\xe9') for _ in range(length)
            )
            content = content.encode(
                draw.choice(["utf-8", "utf-8", "cp1252"]), "ignore"
            )
            # The text that is handed on, for a reader of either kind.
            text = csv_text(upload(content, "a.csv"))
            rows = list(csv.reader(io.StringIO(text, newline=None)))
            sizes = [(len(rows), max(map(len, rows), default=0))]
            try:
                sizes.append(pd.read_csv(io.BytesIO(text.encode()), header=None).shape)
            except Exception:  # noqa: BLE001 - no table, nothing to compare
                pass
            for size in sizes:
                compared += 1
                passed = self.let_through(
                    csv_text, lambda content=content: upload(content, "a.csv"), *size
                )
                self.assertEqual(passed, [], content)
        self.assertGreater(compared, 3000)

    def test_worksheets(self):
        from openpyxl import load_workbook

        from horilla.upload_limits import sheet_content

        draw = random.Random(20261230)
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"

        def cell(prefix):
            tag = draw.choice([f"{prefix}c"] * 3 + ["x:c"])
            place = draw.choice("ABCDZ") + draw.choice(["", "", "A"])
            reference = draw.choice(
                ["", "", f' r="{place}{draw.randint(1, 9)}"', ' r="b2"', ' x:r="Z9"']
            )
            value = draw.choice(["", f"<{prefix}v>1</{prefix}v>", "<x:v>1</x:v>"])
            return f"<{tag}{reference}>{value}</{tag}>"

        def row(prefix):
            tag = draw.choice([f"{prefix}row"] * 4 + ["x:row"])
            number = draw.choice(
                ["", "", "", f' r="{draw.randint(1, 30)}"', ' r="1"', ' r="1e1"']
            )
            cells = "".join(cell(prefix) for _ in range(draw.randint(0, 4)))
            return f"<{tag}{number}>{cells}</{tag}>"

        small, compared = workbook(), 0
        for _index in range(500):
            prefix = draw.choice(["", "", "m:"])
            name = prefix.rstrip(":")
            xml = (
                f'<{prefix}worksheet xmlns{":" + name if name else ""}="{main}" '
                f'xmlns:x="urn:x"><{prefix}sheetData>'
                + "".join(row(prefix) for _ in range(draw.randint(1, 9)))
                + f"</{prefix}sheetData></{prefix}worksheet>"
            )
            content = changed(small, lambda _old, xml=xml: xml)
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    sheet = load_workbook(io.BytesIO(content), read_only=True).active
                    sheet.reset_dimensions()
                    grid = list(sheet.iter_rows(values_only=True))
            except Exception:  # noqa: BLE001 - not readable, nothing to compare
                continue
            filled = [
                (line, column)
                for line, values in enumerate(grid, start=1)
                for column, value in enumerate(values, start=1)
                if value is not None
            ]
            if filled:
                compared += 1
                size = [max(numbers) for numbers in zip(*filled, strict=True)]
                passed = self.let_through(
                    sheet_content, lambda content=content: upload(content), *size
                )
                self.assertEqual(passed, [], xml)
        self.assertGreater(compared, 200)


@override_settings(HORILLA_MAX_SHEET_ROWS=5, HORILLA_MAX_SHEET_CELLS=30)
class SheetRowsTests(SimpleTestCase):
    """The rows for a page that reads the worksheet itself."""

    def rows(self, content):
        from horilla.upload_limits import open_workbook, worksheet_rows

        with patch("horilla.upload_limits._check_workbook"):
            return list(worksheet_rows(open_workbook(upload(content)).active))

    def test_rows_without_the_empty_end(self):
        content = changed(
            workbook(rows=1, columns=2, cells=[("B4", 7)]),
            lambda xml: xml.replace(
                "</sheetData>", '<row r="9"><c r="C9"/></row></sheetData>'
            ),
        )
        self.assertEqual(self.rows(content), [("r0c0", "r0c1"), (), (), (None, 7)])
        self.assertEqual(self.rows(workbook(rows=0)), [])

    def test_the_limits(self):
        from horilla.upload_limits import UploadRefused

        self.assertEqual(len(self.rows(workbook(rows=6))), 6)
        for content in (workbook(rows=7), workbook(rows=5, columns=7)):
            with self.assertRaises(UploadRefused):
                self.rows(content)
