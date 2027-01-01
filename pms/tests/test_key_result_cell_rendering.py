from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from django.utils.html import format_html

from horilla_views.templatetags.generic_template_filters import render_cell
from pms.models import EmployeeKeyResult


class KeyResultCellRenderingTests(SimpleTestCase):
    def setUp(self):
        request = SimpleNamespace(user=SimpleNamespace(has_perm=lambda perm: True))
        patcher = patch(
            "pms.models._thread_locals",
            SimpleNamespace(request=request),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        self.key_result = EmployeeKeyResult(
            id=42, current_value=7, progress_percentage=35
        )

    def test_current_value_preserves_editable_input(self):
        html = render_cell(self.key_result.get_current_value_col())

        self.assertIn("<input", html)
        self.assertIn('type="number"', html)
        self.assertIn('value="7"', html)
        self.assertIn('onchange="delayedProgress(this)"', html)

    def test_progress_preserves_markup(self):
        html = render_cell(self.key_result.get_progress_col())

        self.assertIn("<span", html)
        self.assertIn('class="progressPercentage"', html)
        self.assertIn("35%", html)

    def test_status_preserves_editable_selector(self):
        key, label = EmployeeKeyResult.STATUS_CHOICES[0]
        self.key_result.status = key

        with patch("pms.models.reverse", return_value="/test/status/"):
            html = render_cell(self.key_result.status_col())

        self.assertIn("<select", html)
        self.assertIn('hx-post="/test/status/"', html)
        self.assertIn(
            format_html('<option value="{}" selected>{}</option>', key, label),
            html,
        )

    def test_dynamic_values_are_escaped(self):
        self.key_result.current_value = "<img src=x onerror=alert(1)>"
        html = render_cell(self.key_result.get_current_value_col())

        self.assertIn("<input", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;img", html)
