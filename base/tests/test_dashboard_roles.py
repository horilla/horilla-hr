"""Dashboard role resolver, prefs migration, and Phase 5/6 guards."""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import patch

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import Resolver404, resolve, reverse

from base.dashboard_roles import can_see_analytics_home, resolve_home_role
from horilla.testkit.factories import make_company, make_employee, make_user


class ResolveHomeRoleTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def _request(self, user, **get):
        request = self.factory.get("/dashboard/", get)
        request.user = user
        request.session = {}
        return request

    def test_superuser_is_leadership(self):
        user = SimpleNamespace(
            is_superuser=True,
            is_staff=False,
            has_perm=lambda p: False,
            employee_get=None,
        )
        self.assertEqual(resolve_home_role(self._request(user)), "leadership")

    def test_employee_leave_recruitment_is_leadership(self):
        perms = {
            "employee.view_employee",
            "leave.view_leaverequest",
            "recruitment.view_recruitment",
        }
        user = SimpleNamespace(
            is_superuser=False,
            is_staff=False,
            has_perm=lambda p: p in perms,
            employee_get=None,
        )
        self.assertEqual(resolve_home_role(self._request(user)), "leadership")

    def test_employee_leave_is_hr(self):
        perms = {"employee.view_employee", "leave.view_leaverequest"}
        user = SimpleNamespace(
            is_superuser=False,
            is_staff=False,
            has_perm=lambda p: p in perms,
            employee_get=None,
        )
        with patch("base.dashboard_roles._is_reporting_manager", return_value=False):
            self.assertEqual(resolve_home_role(self._request(user)), "hr")

    def test_reporting_manager_is_manager(self):
        user = SimpleNamespace(
            is_superuser=False,
            is_staff=False,
            has_perm=lambda p: False,
            employee_get=object(),
        )
        with patch("base.dashboard_roles._is_reporting_manager", return_value=True):
            self.assertEqual(resolve_home_role(self._request(user)), "manager")

    def test_pure_employee(self):
        user = SimpleNamespace(
            is_superuser=False,
            is_staff=False,
            has_perm=lambda p: False,
            employee_get=None,
        )
        with patch("base.dashboard_roles._is_reporting_manager", return_value=False):
            self.assertEqual(resolve_home_role(self._request(user)), "employee")
            self.assertFalse(can_see_analytics_home("employee"))


class ModernDashboardFetchInventoryTests(TestCase):
    """The dashboard page must only call data endpoints that exist."""

    @classmethod
    def setUpTestData(cls):
        company = make_company("Dash Co")
        cls.user = make_user("dash-boss", is_superuser=True)
        make_employee(company=company, email="dash-boss@dash.test", user=cls.user)

    def test_dashboard_fetches_only_current_chart_endpoints(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("home-page"), follow=True)
        self.assertEqual(response.status_code, 200)

        # Every URL the page's scripts fetch must resolve to a live view. A
        # chart endpoint removed from urls.py but still fetched leaves a
        # spinner that never ends.
        fetched = set(
            re.findall(r"""fetch[P]?\(\s*["'`]([^"'`?]+)""", response.content.decode())
        )
        # The shared layout fetches its own endpoints too (notifications and so
        # on); only the dashboard's data endpoints are this test's business.
        names = set()
        for path in sorted(p for p in fetched if "dashboard" in p):
            try:
                match = resolve(path)
            except Resolver404:
                self.fail(f"dashboard fetches a dead endpoint: {path}")
            names.add(match.url_name)

        # The charts the simplified dashboard still draws.
        for required in (
            "dashboard-attendance-overview",
            "dashboard-leave-trends",
            "dashboard-hiring-timeline",
            "dashboard-recruitment-by-stage",
        ):
            self.assertIn(required, names)
        # Endpoints removed with the KPI redesign must not come back.
        for legacy in (
            "department-overtime-chart",
            "overall-leave",
            "department-leave-chart",
            "recruitment-pipeline",
            "dashboard-hiring",
        ):
            self.assertNotIn(legacy, names)
