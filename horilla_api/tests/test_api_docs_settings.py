"""Tests for the Settings -> REST API & Documentation page."""

import ast
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla_auth.models import HorillaUser


class ApiDocumentationSettingsTests(TestCase):
    def test_api_documentation_page_requires_staff_or_superuser(self):
        company = make_company("API Docs Co")
        plain = make_user("api_docs_plain", password="x", is_superuser=False)
        make_employee(company=company, email="plain@apidocs.test", user=plain)
        staff = make_user("api_docs_staff", password="x", is_superuser=False)
        staff.is_staff = True
        staff.save(update_fields=["is_staff"])
        make_employee(company=company, email="staff@apidocs.test", user=staff)
        HorillaUser.objects.update(is_new_employee=False)

        url = reverse("api-documentation-settings")

        self.client.force_login(plain)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(staff)
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "REST API")

    def test_api_docs_accessibility_defined_once_in_sidebar(self):
        sidebar_path = Path(settings.BASE_DIR) / "base" / "sidebar.py"
        tree = ast.parse(sidebar_path.read_text(encoding="utf-8"))
        defs = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "api_docs_accessibility"
        ]
        self.assertEqual(len(defs), 1)
