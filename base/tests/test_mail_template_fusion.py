"""Mail-template sanitizing: dropped pieces must not fuse into a working tag.

The sanitizer removes forbidden constructs and joins what is left. The renderer
then lexes the joined text afresh, so text on either side of a removed piece could
fuse into a construct the check never saw: ``{`` + a removed comment +
``% firstof instance.employee_user_id.password %}`` rendered the user's password
hash. These tests use a real user with a real hash and the real renderer.
"""

import itertools

from django import template
from django.contrib.auth.models import Permission
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from base.forms import MailTemplateForm
from base.methods import (
    sanitize_mail_template_body,
    sanitize_mail_template_placeholders,
)
from horilla.testkit import make_company, make_employee, make_user

HASH_PATH = "instance.employee_user_id.password"


class FusionBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Fusion Co")
        cls.user = make_user("fu_one")
        cls.user.set_password("a-very-secret-password-1")
        cls.user.save()
        cls.me = make_employee(
            company=cls.company, email="fu1@test.horilla", user=cls.user
        )
        cls.hash = cls.user.password
        assert cls.hash.startswith(("pbkdf2", "argon2", "bcrypt", "md5", "sha1"))

    def render(self, body, *, preview=False):
        words = set(MailTemplateForm().get_employee_template_language().values())
        body = sanitize_mail_template_body(body)
        if preview:
            body = sanitize_mail_template_placeholders(body, words)
        return template.Template(body).render(
            template.Context({"instance": self.me, "self": self.me})
        )

    def assertNoHash(self, rendered, source):
        self.assertNotIn(self.hash, rendered, f"hash leaked via {source!r}")
        self.assertNotIn("pbkdf2", rendered, f"hash leaked via {source!r}")


class DocumentedPayloadTests(FusionBase):
    PAYLOADS = [
        "{{# x #}% firstof " + HASH_PATH + " %}",
        '{{% now "Y" %}% firstof ' + HASH_PATH + " %}",
        "{{# a #}{{ " + HASH_PATH + " }}",
        "{%{# a #}% with h=" + HASH_PATH + " %}{{ h }}{%{# a #}% endwith %}",
    ]

    def test_the_hash_is_never_rendered(self):
        for payload in self.PAYLOADS:
            for preview in (False, True):
                with self.subTest(payload=payload, preview=preview):
                    self.assertNoHash(self.render(payload, preview=preview), payload)

    def test_the_sanitized_text_holds_no_live_construct_naming_a_secret(self):
        # The word may survive as inert text; what must not survive is a variable
        # or tag, as the renderer's own lexer sees it, that names it.
        from django.template.base import Lexer, TokenType

        for payload in self.PAYLOADS:
            with self.subTest(payload=payload):
                for token in Lexer(sanitize_mail_template_body(payload)).tokenize():
                    if token.token_type != TokenType.TEXT:
                        self.assertNotIn("password", token.contents)


class FuzzTests(FusionBase):
    """Every way of gluing the dangerous fragments together, not just the two
    shapes that were reported. The alphabet is small on purpose so that every
    sequence up to the length of the known payloads is tried, not a sample."""

    FRAGMENTS = [
        "{",
        "{# c #}",
        "{% now 'Y' %}",
        "% firstof ",
        HASH_PATH,
        "%}",
        "{{",
        "}}",
    ]
    MAX_LENGTH = 5

    def sequences(self):
        for length in range(1, self.MAX_LENGTH + 1):
            for parts in itertools.product(self.FRAGMENTS, repeat=length):
                yield "".join(parts)

    def test_the_known_payload_shapes_are_inside_the_search_space(self):
        # If the alphabet ever stops containing the reported shapes, this test
        # would pass for the wrong reason, so check that it still does.
        space = set(self.sequences())
        self.assertIn("{{# c #}% firstof " + HASH_PATH + "%}", space)
        self.assertIn("{{% now 'Y' %}% firstof " + HASH_PATH + "%}", space)

    def test_no_sequence_renders_the_hash(self):
        rendered_count = 0
        for index, body in enumerate(self.sequences()):
            # the preview path (a second sanitizer) is slower: try it on a spread
            for preview in (False,) if index % 7 else (False, True):
                try:
                    rendered = self.render(body, preview=preview)
                except template.TemplateSyntaxError:
                    continue  # a body that does not compile renders nothing
                rendered_count += 1
                self.assertNoHash(rendered, body)
        self.assertGreater(rendered_count, 20000)

    def test_the_sanitized_output_is_stable(self):
        # Sanitizing twice must change nothing further: a second pass that keeps
        # removing things means the first pass left something that should have gone.
        for body in itertools.islice(self.sequences(), 0, 8000):
            once = sanitize_mail_template_body(body)
            self.assertEqual(sanitize_mail_template_body(once), once, body)


class WiderWordsTests(FusionBase):
    def test_bank_and_salary_paths_are_dropped(self):
        for path in (
            "instance.employee_bank_details.account_number",
            "instance.employee_work_info.basic_salary",
            "instance.employee_bank_details",
            "instance.employee_user_id.password",
        ):
            with self.subTest(path=path):
                self.assertEqual(sanitize_mail_template_body("{{ " + path + " }}"), "")

    def test_ordinary_templates_are_kept(self):
        body = (
            "Hello {{ instance.get_full_name }}, from {{ self.get_full_name }}"
            "{% if instance %} welcome{% endif %}"
        )
        self.assertEqual(sanitize_mail_template_body(body), body)

    def test_text_that_merely_mentions_a_word_is_kept(self):
        body = "Please reset your password and check your bank details."
        self.assertEqual(sanitize_mail_template_body(body), body)

    def test_allowed_placeholders_survive_the_preview_filter(self):
        words = set(MailTemplateForm().get_employee_template_language().values())
        body = "Hi {{ instance.get_full_name }}!"
        self.assertEqual(sanitize_mail_template_placeholders(body, words), body)


class PreviewPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Prev Co")
        cls.plain_user = make_user("pv_plain")
        cls.plain = make_employee(
            company=cls.company, email="pv1@test.horilla", user=cls.plain_user
        )
        cls.hr_user = make_user("pv_hr")
        cls.hr = make_employee(
            company=cls.company, email="pv2@test.horilla", user=cls.hr_user
        )
        cls.hr_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="employee", codename="change_employee"
            )
        )
        cls.url = reverse("get-employee-mail-preview")

    def _post(self, user):
        self.client.force_login(user)
        return self.client.post(
            self.url + f"?emp_id={self.hr.pk}",
            {"body": "Hello {{ instance.get_full_name }} PREVIEWMARK"},
            follow=False,
        )

    def test_an_ordinary_employee_gets_no_preview(self):
        response = self._post(self.plain_user)
        self.assertNotIn(b"PREVIEWMARK", response.content)

    def test_someone_who_may_send_mail_still_gets_it(self):
        response = self._post(self.hr_user)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"PREVIEWMARK", response.content)


class SanityTests(SimpleTestCase):
    def test_empty_body_is_unchanged(self):
        self.assertEqual(sanitize_mail_template_body(""), "")
        self.assertIsNone(sanitize_mail_template_body(None))
