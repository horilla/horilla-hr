"""Generic list, card and detail cells are escaped unless code marked them safe.

The generic templates printed every cell with ``|safe``, so text a user stored
in any field became markup in the viewer's page. ``render_cell`` replaces it:
trusted markup (format_html / render_template) passes through, plain text is
escaped, and a plain string of markup is cleaned to a display allow-list.

Both halves are tested: hostile values are neutralised, and legitimate cells
(badges, links, interactive widgets) and text with ``<`` / ``&`` still show.
"""

from types import SimpleNamespace
from unittest import mock

from django.template import Context, Template
from django.test import SimpleTestCase, TestCase
from django.utils.html import format_html
from django.utils.safestring import SafeData

from horilla_views.cbv_methods import render_template
from horilla_views.generic.cbv.views import _VIEW_ID_RE
from horilla_views.templatetags.generic_template_filters import format as format_filter
from horilla_views.templatetags.generic_template_filters import render_cell

HYPERSCRIPT = '<b _="on load call alert(1)">x</b>'
HTMX = '<div hx-get="/x/" hx-trigger="load" hx-on::load="alert(1)">x</div>'


def render(value):
    return Template("{% load generic_template_filters %}{{ v|render_cell }}").render(
        Context({"v": value})
    )


class RenderCellNeutralisesTests(SimpleTestCase):
    def test_hyperscript_and_htmx_attributes_are_dropped(self):
        for payload in (HYPERSCRIPT, HTMX, '<b data-hx-get="/x" x-init="a()">x</b>'):
            with self.subTest(payload=payload):
                out = render(payload)
                for marker in ("_=", "hx-", "x-init", "on load"):
                    self.assertNotIn(marker, out)

    def test_event_handlers_and_script_are_dropped(self):
        out = render('<img src=x onerror="alert(1)"><script>alert(2)</script>')
        self.assertNotIn("onerror", out)
        self.assertNotIn("<script", out)
        self.assertIn("&lt;script&gt;", out)  # shown as text

    def test_javascript_link_is_dropped(self):
        out = render('<a href="javascript:alert(1)">x</a>')
        self.assertNotIn("javascript:", out)

    def test_model_instance_text_is_escaped(self):
        """A related object prints via str(); its text is user data."""
        obj = type("Related", (), {"__str__": lambda self: HYPERSCRIPT})()
        out = render(obj)
        self.assertNotIn("_=", out)
        self.assertNotIn("on load", out)
        self.assertEqual(out, "<b>x</b>")  # display tag kept, attribute gone


class RenderCellKeepsLegitimateOutputTests(SimpleTestCase):
    def test_plain_text_with_angle_brackets_and_ampersand(self):
        """Stored as typed, displayed as typed: escaped once, not stripped."""
        self.assertEqual(render("R&D <Ops> team"), "R&amp;D &lt;Ops&gt; team")
        self.assertEqual(render("a < b && c > d"), "a &lt; b &amp;&amp; c &gt; d")
        self.assertEqual(render("O'Brien"), "O&#x27;Brien")

    def test_non_string_values(self):
        self.assertEqual(render(42), "42")
        self.assertEqual(render(None), "None")

    def test_trusted_markup_passes_unchanged(self):
        """Interactive cells built by code (format_html) keep every attribute."""
        cell = format_html(
            '<a hx-get="{}" hx-target="#x" onclick="event.stopPropagation()">{}</a>',
            "/detail/1/",
            "Open",
        )
        self.assertEqual(render(cell), str(cell))

    def test_badge_built_as_plain_string_survives(self):
        """A method that still returns an f-string badge keeps its look."""
        badge = '<span class="oh-badge oh-badge--info" style="color: red;">Yes</span>'
        self.assertEqual(render(badge), badge)

    def test_link_and_icon_built_as_plain_string_survive(self):
        cell = (
            '<a href="https://example.com/x" target="_blank" class="link">'
            '<ion-icon name="open-outline"></ion-icon> Open</a>'
        )
        out = render(cell)
        self.assertIn('href="https://example.com/x"', out)
        self.assertIn('<ion-icon name="open-outline">', out)
        self.assertIn("Open</a>", out)

    def test_render_cell_returns_safe_data(self):
        self.assertIsInstance(render_cell("x"), SafeData)


class RenderTemplateIsTrustedTests(TestCase):
    """TestCase: the database template loader reads the database."""

    def test_render_template_output_is_trusted(self):
        """Column methods render a template; that output must pass through."""
        with mock.patch(
            "horilla_views.cbv_methods.get_all_context_variables", return_value={}
        ):
            out = render_template(
                path="generic/penalty_badge.html",
                context={"count": 2, "redirect_url": "/p/?a=1&b=2"},
            )
        self.assertIsInstance(out, SafeData)
        self.assertEqual(render(out), str(out))


class FormatFilterEscapesValuesTests(SimpleTestCase):
    """`format` fills row_attrs / card titles; values must not break out."""

    def test_attribute_breakout_is_escaped(self):
        inst = SimpleNamespace(status='x" _="on load call alert(1)', pk=3)
        out = format_filter('class="row-{status}" data-id="{pk}"', inst)
        self.assertEqual(
            out,
            'class="row-x&quot; _=&quot;on load call alert(1)" data-id="3"',
        )

    def test_trusted_markup_value_is_kept(self):
        inst = SimpleNamespace(badge=format_html("<b>{}</b>", "ok"))
        self.assertEqual(
            format_filter("<div>{badge}</div>", inst), "<div><b>ok</b></div>"
        )

    def test_text_value_with_ampersand(self):
        inst = SimpleNamespace(title="R&D")
        self.assertEqual(format_filter("{title}", inst), "R&amp;D")


class ViewIdTests(SimpleTestCase):
    def test_identifiers_accepted(self):
        for value in ("hlv1a2b", "hlvab12-x_y"):
            self.assertTrue(_VIEW_ID_RE.fullmatch(value))

    def test_markup_and_script_refused(self):
        for value in ("x'onmouseover=alert(1)", "a</style><b>", "a\\", "1abc", ""):
            self.assertFalse(_VIEW_ID_RE.fullmatch(value), value)
