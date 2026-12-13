"""has_xss must flag the attributes htmx and hyperscript execute.

Both libraries load on every page. `<b _="on load ...">`, `hx-on::load=` and
`hx-trigger="load"` run code without a <script> tag or an on*= handler, so the
original patterns let them through. The check is defence in depth (output is
escaped by render_cell / sanitize_html); these tests pin the input side, and
the second half pins that ordinary text is still accepted.
"""

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from horilla.models import has_xss


class HasXssAttributeTests(SimpleTestCase):
    def test_hyperscript_attributes(self):
        for payload in (
            '<b _="on load call alert(1)">x</b>',
            "<b _=on>x</b>",
            '<b __="on load">',
            '<b script="on load call alert(1)">',
            '<b data-script="on load call alert(1)">',
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    def test_htmx_attributes(self):
        for payload in (
            '<b hx-on::load="alert(1)">x</b>',
            '<b hx-on:click="alert(1)">x</b>',
            '<b hx-on="click: alert(1)">x</b>',
            '<div hx-post="/x/" hx-trigger="load">x</div>',
            '<div hx-get="/x/">x</div>',
            '<div hx-vals="js:{a: alert(1)}">x</div>',
            '<div data-hx-get="/x/" data-hx-trigger="load">x</div>',
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    def test_framework_directives(self):
        for payload in (
            '<div x-data="{}" x-init="alert(1)">',
            '<div x-on:click="alert(1)">',
            '<div @click="alert(1)">',
            '<div v-on:click="alert(1)">',
            '<div v-html="x">',
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    def test_case_whitespace_and_separators(self):
        for payload in (
            '<B HX-ON::LOAD = "alert(1)">',
            '<b\n_\t=\n"on load">',
            "<b/_=on>",  # "/" separates attributes
            '<b title="x"_="on load">',  # no space after a quoted value
            '" _="on load call alert(1)',  # breaking out of an attribute
            "'hx-trigger='load",
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    def test_entity_encoding(self):
        for payload in (
            "&lt;b _=&quot;on load&quot;&gt;",
            "&amp;lt;b hx-on::load=x&amp;gt;",  # double-encoded
            '<a href="java&Tab;script:alert(1)">',
            '<a href="jav&#x61;script:alert(1)">',
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    def test_control_characters_inside_scheme(self):
        for payload in (
            '<a href="java\tscript:alert(1)">',
            '<a href="java\nscript:alert(1)">',
            '<a href="java\x00script:alert(1)">',
            '<a href="vbscript:x">',
            '<a href="data:text/html,<b>x">',
        ):
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload))

    # --- the half that must keep working -------------------------------

    def test_ordinary_text_is_accepted(self):
        for value in (
            "R&D <Ops> team",
            "a < b && c > d",
            "snake_case=1",
            "max-x-width=3",
            "user@example.com",
            "x-ray results attached",
            "The hx-100 model",
            "Tom & Jerry <tom@example.com>",
            "Use the onboarding script for details.",
            "O'Brien-Smith",
            '<p class="note">Meeting at <strong>3pm</strong></p>',
            '<a href="https://example.com" title="portal">portal</a>',
        ):
            with self.subTest(value=value):
                self.assertFalse(has_xss(value))


class PlainModelXssTests(TestCase):
    """Models that do not inherit HorillaModel now run the same check."""

    PAYLOAD = '<b _="on load call alert(1)">x</b>'

    def test_anonymous_feedback_refused_on_save(self):
        from pms.models import AnonymousFeedback

        with self.assertRaises(ValidationError):
            AnonymousFeedback(feedback_subject=self.PAYLOAD).save()
        with self.assertRaises(ValidationError):
            AnonymousFeedback(
                feedback_subject="ok", feedback_description=self.PAYLOAD
            ).save()
        self.assertFalse(AnonymousFeedback.objects.exists())

    def test_anonymous_feedback_plain_text_saved(self):
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback(
            feedback_subject="R&D <Ops>", feedback_description="a < b & c"
        )
        fb.save()
        fb.refresh_from_db()
        self.assertEqual(fb.feedback_subject, "R&D <Ops>")

    def test_okr_comment_refused_on_save(self):
        from pms.models import Comment

        with self.assertRaises(ValidationError):
            Comment(comment='<div hx-get="/x/" hx-trigger="load">').save()

    def test_form_reports_error_on_field(self):
        """clean_fields() reports it, so a ModelForm shows a field error."""
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback(feedback_subject=self.PAYLOAD)
        with self.assertRaises(ValidationError) as ctx:
            fb.clean_fields()
        self.assertIn("feedback_subject", ctx.exception.message_dict)
