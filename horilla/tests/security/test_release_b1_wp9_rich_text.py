"""Images in rich text, and the text a rich-text editor starts from."""

import re
from html import unescape

from django.template import Context, Template
from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from base.forms import AnnouncementForm, MailTemplateForm
from base.templatetags.basefilters import sanitize_html
from employee.forms import PolicyForm
from horilla.tests.security.base import SecurityProofCase

STORED = (
    '<p style="position:fixed;color:red">Text</p>'
    '<img src="/work-type-request-approve/1/" alt="a">'
    '<img src="https://pictures.example/logo.png" alt="b">'
    "<style>body{display:none}</style>"
)


@override_settings(
    MEDIA_URL="/media/",
    ALLOWED_HOSTS=["*"],
    HORILLA_BASE_URL="",
    CSRF_TRUSTED_ORIGINS=["https://hr.example.com", "https://*.cloud.example"],
)
class ImageSourceTests(SimpleTestCase):
    def kept(self, source):
        return f'src="{source}"' in sanitize_html(f'<img src="{source}" alt="x">')

    def test_an_address_of_the_application_is_not_an_image(self):
        for source in (
            "/work-type-request-approve/1/",
            "work-type-request-approve/1/",
            "../shift-request-approve/1/",
            "?delete=1",
            "//hr.example.com/shift-request-approve/1/",
            "https://hr.example.com/shift-request-approve/1/",
            "https://HR.example.com/employee/employee-archive/1/",
            "https://one.cloud.example/logout",
            "https://localhost/logout",
            "https://127.0.0.1:8000/logout",
            "/media/../shift-request-approve/1/",
            "/media/%2e%2e/shift-request-approve/1/",
            "/media\\..\\logout",
            "/media/",
            "http://pictures.example/logo.png",
            "//pictures.example/logo.png",
            "data:image/png;base64,AAAA",
            "javascript:alert(1)",
            "https:///logout",
        ):
            with self.subTest(source=source):
                self.assertFalse(self.kept(source))
                # the picture's place and its text stay
                self.assertIn('alt="x"', sanitize_html(f'<img src="{source}" alt="x">'))

    def test_control_media_files_and_pictures_of_other_hosts_stay(self):
        for source in (
            "/media/base/announcement/chart.png",
            "/media/a%20b.png",
            "https://hr.example.com/media/logo.png",
            "https://pictures.example/logo.png",
            "https://pictures.example/a/b.png?size=2",
        ):
            with self.subTest(source=source):
                self.assertTrue(self.kept(source))

    @override_settings(MEDIA_URL="https://files.example/tenant/")
    def test_media_on_a_file_store_of_its_own(self):
        self.assertTrue(self.kept("https://files.example/tenant/a.png"))
        self.assertFalse(self.kept("/media/a.png"))
        self.assertFalse(self.kept("/tenant/a.png"))

    @override_settings(ALLOWED_HOSTS=["hr.internal", ".corp.example"])
    def test_the_allowed_host_names_are_this_installation(self):
        self.assertFalse(self.kept("https://hr.internal/logout"))
        self.assertFalse(self.kept("https://x.corp.example/logout"))
        self.assertTrue(self.kept("https://hr.internal/media/a.png"))

    def test_the_other_attributes_of_an_image(self):
        out = sanitize_html(
            '<img src="https://pictures.example/a.png" width="6" height="8" '
            'title="t" onerror="x()" style="position:fixed" srcset="/logout 1x">'
        )
        for kept in ('width="6"', 'height="8"', 'title="t"'):
            self.assertIn(kept, out)
        for gone in ("onerror", "srcset", "position"):
            self.assertNotIn(gone, out)


@override_settings(MEDIA_URL="/media/")
class EditorStartsFromCleanText(SecurityProofCase):
    """The stored text is cleaned before the editor makes live HTML of it."""

    def assertClean(self, html):
        """``html`` holds one text area of an editor, and its text is the cleaned one."""
        areas = re.findall(
            r"<textarea[^>]*data-summernote[^>]*>(.*?)</textarea>", html, re.S
        )
        self.assertEqual(len(areas), 1)
        # a text area holds escaped text, never tags of its own
        self.assertNotIn("<", areas[0])
        text = unescape(areas[0])
        self.assertNotIn("work-type-request-approve", text)
        self.assertNotIn("position", text)
        self.assertNotIn("<style", text)
        # control: the harmless part of the text is still there to edit
        self.assertIn("Text", text)
        self.assertIn('src="https://pictures.example/logo.png"', text)
        self.assertIn("color:red", text)

    def test_the_cleaner_returns_plain_text_for_a_text_area(self):
        from base.templatetags.basefilters import clean_rich_text

        cleaned = clean_rich_text(STORED)
        self.assertNotIn("__html__", dir(cleaned))
        shown = Template("<textarea>{{ text }}</textarea>").render(
            Context({"text": clean_rich_text("</textarea><b>x</b>")})
        )
        self.assertEqual(shown, "<textarea>&lt;b&gt;x&lt;/b&gt;</textarea>")

    def test_forms_with_an_editor(self):
        for form_class, field in (
            (MailTemplateForm, "body"),
            (PolicyForm, "body"),
            (AnnouncementForm, "description"),
        ):
            with self.subTest(form=form_class.__name__):
                form = form_class(initial={field: STORED})
                self.assertClean(str(form[field]))

    def test_minutes_of_a_meeting(self):
        from pms.models import Meetings

        meeting = Meetings.objects.create(title="Review", response=STORED)
        meeting.employee_id.add(self.superuser)
        page = self.client_as("superuser").get(
            reverse("add-response", args=[meeting.pk]), **self.HTMX
        )
        self.assertEqual(page.status_code, 200)
        self.assertClean(page.content.decode())

    def test_mail_template_page(self):
        from base.models import HorillaMailTemplate

        template = HorillaMailTemplate.objects.create(title="T", body=STORED)
        page = self.client_as("superuser").get(
            reverse("mail-template-edit-form", args=[template.pk]), **self.HTMX
        )
        self.assertEqual(page.status_code, 200)
        self.assertClean(page.content.decode())
