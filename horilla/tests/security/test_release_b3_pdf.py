"""A PDF shows what is in the page and what its reader may open, and loads nothing else."""

import base64
import io
import pathlib
import tempfile
import time
from unittest import mock

import pymupdf
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from PIL import Image
from rest_framework_simplejwt.tokens import RefreshToken

from base.methods import generate_pdf
from horilla.pdf import PDFError, _prepared, html_to_pdf, image_source
from horilla.testkit.factories import make_payslip
from horilla.tests.security.base import SecurityProofCase
from horilla_documents.models import Document


def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (20, 20), "red").save(buffer, "PNG")
    return buffer.getvalue()


def opened(content):
    return pymupdf.open("pdf", content)


def pictures(content):
    with opened(content) as document:
        return sum(len(page.get_images(full=True)) for page in document)


def text(content):
    with opened(content) as document:
        return "".join(page.get_text() for page in document)


class PageTests(SimpleTestCase):
    def test_no_file_of_the_server_is_opened(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, "inside.png")
            path.write_bytes(picture())
            for source in (
                str(path),
                f"file://{path}",
                f"file:{path}",
                "../inside.png",
            ):
                with self.subTest(source=source):
                    page = f'<p>Text</p><img src="{source}">'
                    self.assertEqual(pictures(html_to_pdf(page)), 0)
            path = pathlib.Path(folder, "inside.txt")
            path.write_text("words of the server")
            for part in (
                f'<iframe src="{path}"></iframe>',
                f'<frameset><frame src="file:{path}"></frameset>',
                f'<object data="{path}"></object>',
                f'<link rel="stylesheet" href="{path}">',
                f"<style>@import url({path}); p {{ background: url({path}) }}</style>",
            ):
                with self.subTest(part=part.replace(folder, "")):
                    found = text(html_to_pdf(f"{part}<p>Text</p>"))
                    self.assertNotIn("words of the server", found)

    def test_no_address_is_opened(self):
        page = (
            '<link rel="stylesheet" href="http://files.test/a.css">'
            "<style>@import url(http://files.test/b.css);"
            "@font-face {font-family: x; src: url(http://files.test/x.ttf)}</style>"
            '<p style="font-family: x">Text</p><img src="http://files.test/a.png">'
        )
        with mock.patch(
            "socket.socket.connect", side_effect=AssertionError
        ), mock.patch("socket.getaddrinfo", side_effect=AssertionError):
            content = html_to_pdf(page)
        self.assertIn("Text", text(content))
        self.assertEqual(pictures(content), 0)

    def test_scripts_do_not_run(self):
        found = text(html_to_pdf("<p>Text</p><script>document.write('ran')</script>"))
        self.assertIn("Text", found)
        self.assertNotIn("ran", found)

    def test_a_picture_of_the_page_and_of_the_static_files_is_shown(self):
        data = base64.b64encode(picture()).decode()
        for source in (
            f"data:image/png;base64,{data}",
            "/static/images/ui/auth-logo.png",
        ):
            with self.subTest(source=source[:20]):
                page = f'<p>Text</p><img src="{source}" width="40">'
                self.assertEqual(pictures(html_to_pdf(page)), 1)

    def test_pages_are_numbered_and_every_script_is_readable(self):
        rows = "".join(f"<tr><td>Row {number}</td></tr>" for number in range(120))
        names = "Asha आशा محمد Анна 王小明 ₹"
        content = html_to_pdf(f"<h1>{names}</h1><table>{rows}</table>")
        with opened(content) as document:
            self.assertGreater(document.page_count, 1)
            self.assertIn(f"1/{document.page_count}", document[0].get_text())
            fonts = document[0].get_fonts()
        found = text(content)
        self.assertIn("Row 119", found)
        self.assertIn("Анна", found)
        self.assertIn("王小明", found)
        self.assertTrue(fonts)

    def test_a_point_and_its_pixels_have_the_same_size(self):
        content = html_to_pdf(
            '<p style="font-size: 12pt">One</p><p style="font-size: 16px">Two</p>'
        )
        with opened(content) as document:
            sizes = {
                span["text"].strip(): round(span["size"])
                for block in document[0].get_text("dict")["blocks"]
                for line in block.get("lines", [])
                for span in line["spans"]
            }
        self.assertEqual((sizes["One"], sizes["Two"]), (12, 12))

    def test_a_long_address_is_not_cut(self):
        address = "https://example.com/" + "x" * 400
        for page in (f"<p>{address}</p>", f"<table><td>{address}</td></table>"):
            document = pymupdf.open("pdf", html_to_pdf(page, page_numbers=False))
            self.assertEqual(document[0].get_text().count("x"), 401)

    def test_deep_nesting_keeps_the_text(self):
        for start, end in (
            ("<div>", "</div>"),
            ("<blockquote>", "</blockquote>"),
            ("<table><tr><td>", "</td></tr></table>"),
        ):
            page = start * 150 + "The last line" + end * 150
            document = pymupdf.open("pdf", html_to_pdf(page))
            self.assertIn("The last line", " ".join(document[0].get_text().split()))

    def test_odd_input(self):
        page = (
            '<img src="/static/../x"><img src="/static/images"><img src="http://[bad">'
            f'<p style="width: {"1" * 100000}x">Still \ud800 here</p>'
        )
        started = time.monotonic()
        document = pymupdf.open("pdf", html_to_pdf(page))
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("Still", document[0].get_text())
        self.assertEqual(document[0].get_images(), [])

    def test_text_that_is_lost_is_an_error(self):
        with (
            mock.patch("horilla.pdf._flattened"),
            self.assertLogs("horilla.pdf", "ERROR"),
            self.assertRaises(PDFError),
        ):
            html_to_pdf("<div>" * 150 + "Text" + "</div>" * 150)

    def test_a_document_that_cannot_be_made(self):
        with mock.patch("horilla.pdf._laid_out", side_effect=RuntimeError("inside")):
            with self.assertRaises(PDFError):
                html_to_pdf("<p>Text</p>")
            from base.methods import template_pdf

            response = template_pdf("<p>Text</p>")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(b"inside", response.content)


class MediaPictureTests(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = override_settings(MEDIA_ROOT=folder.name)
        settings.enable()
        self.addCleanup(settings.disable)

    def test_a_private_picture_is_not_put_into_a_letter(self):
        """Not by anybody: the letter goes to somebody else than its writer."""
        document = Document.objects.create(
            title="Passport",
            employee_id=self.colleague,
            document=ContentFile(picture(), name="passport.png"),
        )
        page = f'<p>Text</p><img src="/media/{document.document.name}">'
        for persona in ("superuser", "colleague"):
            client = self.client_as(persona)
            client.get("/")
            with self.subTest(persona=persona):
                content = generate_pdf(page, {}, title="Letter").content
                self.assertIn("Text", text(content))
                self.assertEqual(pictures(content), 0)

    def test_only_pictures_of_a_sensible_kind_and_size(self):
        small, eps = io.BytesIO(), io.BytesIO()
        Image.new("RGB", (20, 20), "red").save(small, "JPEG")
        Image.new("RGB", (20, 20), "red").save(eps, "EPS")
        for content, shown in ((small, 1), (eps, 0)):
            data = base64.b64encode(content.getvalue()).decode()
            page = f'<p>Text</p><img src="data:image/png;base64,{data}">'
            self.assertEqual(pictures(html_to_pdf(page)), shown)
            if shown:
                with mock.patch("horilla.pdf.MAX_IMAGE_PIXELS", 100):
                    self.assertEqual(pictures(html_to_pdf(page)), 0)
                with mock.patch("horilla.pdf.MAX_IMAGES", 2):
                    self.assertEqual(_prepared(page * 5)[0].count("<img"), 2)

    def test_a_way_out_of_the_media_folder_is_refused(self):
        page = '<p>Text</p><img src="/media/base/company/icon/../../../x.png">'
        with mock.patch.object(default_storage, "open", side_effect=AssertionError):
            content = html_to_pdf(page)
        self.assertEqual(pictures(content), 0)

    def test_the_logo_of_the_company(self):
        self.company_a.icon = ContentFile(picture(), name="logo.png")
        self.company_a.save()
        self.assertTrue(image_source(self.company_a.icon).startswith("data:image/png"))
        page = f'<p>Text</p><img src="/media/{self.company_a.icon.name}">'
        self.assertEqual(pictures(html_to_pdf(page)), 1)
        self.assertEqual(image_source(None), "")


class ColumnWidthTests(SimpleTestCase):
    """The text of one column is not printed on the text of the next one."""

    def places(self, html):
        words = opened(html_to_pdf(html))[0].get_text("words")
        return {word[4]: word[:4] for word in words}

    def assertBeside(self, html):
        found = self.places(html)
        label, value = found["Label-of-this-row"], found["Value"]
        self.assertGreater(value[0], label[2])
        self.assertLess(abs(value[1] - label[1]), 5)

    def test_a_width_on_one_of_the_columns(self):
        row = "<tr><td {}>Label-of-this-row</td><td {}>Value</td></tr>"
        wide = 'style="width: 100%"'
        for table, one, two in (
            (wide, 'style="width: 25%; padding: 0"', 'style="padding: 0"'),
            (wide, "", 'style="width:75%"'),
            (wide, 'width="30%"', ""),
            ('width="100%"', 'width="30%"', ""),
            ("", 'style="width: 25%"', ""),
            (wide, 'style="width: 80%"', 'style="width: 70%"'),
            (wide, 'colspan="0" style="width: 25%"', 'colspan="x"'),
        ):
            with self.subTest(table=table, one=one, two=two):
                self.assertBeside(f"<table {table}>{row.format(one, two)}</table>")

    def test_a_width_in_a_style_sheet(self):
        self.assertBeside(
            "<style>/* a */ table { width: 100% } td:hover::x, { width: 3% }"
            " .label { width: 25%; white-space: nowrap } td { padding: 0 }</style>"
            '<table><tr><td class="label">Label-of-this-row</td><td>Value</td></tr></table>'
        )

    def test_a_line_over_all_columns_and_a_table_inside(self):
        self.assertBeside(
            '<table><tr><td colspan="2">Whole line of text</td></tr><tr>'
            '<td width="20%">Side</td><td><table><tr><td width="40%">Label-of-this-row</td>'
            "<td>Value</td></tr></table></td></tr></table>"
        )


class PayslipTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        lists = ("basic_pay", "gross_pay", "pretax", "post_tax", "tax")
        cls.payslip = make_payslip(
            employee=cls.colleague, start_date="2026-08-01", end_date="2026-08-31"
        )
        cls.payslip.pay_head_data = {
            "start_date": str(cls.payslip.start_date),
            "end_date": str(cls.payslip.end_date),
            "basic_pay": 3000.0,
            "gross_pay": 3000.0,
            "net_pay": 3000.0,
            "contract_wage": 3000.0,
            "allowances": [],
            "net_deductions": [],
            **{f"{name}_deductions": [] for name in lists},
        }
        cls.payslip.save()

    def test_the_page_names_no_other_address(self):
        page = render_to_string(
            "payroll/payslip/payslip_pdf.html",
            {
                **self.payslip.pay_head_data,
                "employee": self.colleague,
                "company": self.company_a,
            },
        )
        self.assertNotIn("http", page)
        self.assertIn("data:image/png", page)

    def test_the_employee_gets_the_payslip(self):
        address = reverse("payslip-pdf", args=[self.payslip.pk])
        page = self.client_as("colleague").get(address)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Content-Type"], "application/pdf")
        found = text(page.content)
        self.assertIn(str(self.colleague).strip(), found)
        self.assertIn("3000.00", found)
        words = [word[:5] for word in opened(page.content)[0].get_text("words")]
        label = [word for word in words if word[4] == "pay:"][-1]
        amount = [word for word in words if "3000.00" in word[4]][-1]
        self.assertGreater(amount[0], label[2])
        refused = self.client_as("employee").get(address)
        self.assertNotEqual(refused.get("Content-Type"), "application/pdf")

    def test_the_api_gives_the_same_document(self):
        address = f"/api/v1/payroll/payslip-download/{self.payslip.pk}"
        for persona, status in (("colleague", 200), ("employee", 403)):
            with self.subTest(persona=persona):
                token = RefreshToken.for_user(self.users[persona]).access_token
                page = self.client_as(None).get(
                    address, HTTP_AUTHORIZATION=f"Bearer {token}"
                )
                self.assertEqual(page.status_code, status)
                if status == 200:
                    self.assertIn("Payslip", page.content.decode())
                    page = self.client_as(None).get(
                        f"{address}?format=pdf", HTTP_AUTHORIZATION=f"Bearer {token}"
                    )
                    self.assertIn("3000.00", text(page.content))
