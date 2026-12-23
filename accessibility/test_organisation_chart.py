from unittest.mock import Mock, patch

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase

from accessibility.methods import can_view_organisation_chart
from employee.sidebar import organisation_chart_accessibility
from employee.views import organisation_chart


class OrganisationChartAccessibilityTests(SimpleTestCase):
    def setUp(self):
        self.user = Mock()
        self.user.pk = 42
        self.user.is_superuser = False
        self.user.has_perm.return_value = False

    @patch("accessibility.methods.check_is_accessible", return_value=False)
    def test_restricted_employee(self, check):
        self.assertFalse(can_view_organisation_chart(self.user))
        check.assert_called_once_with(
            "organisation_chart", "org-chart-access-42", self.user.employee_get
        )

    @patch("accessibility.methods.check_is_accessible", return_value=True)
    def test_authorized_employee(self, check):
        self.assertTrue(can_view_organisation_chart(self.user))

    @patch("accessibility.methods.check_is_accessible", return_value=False)
    def test_superuser_retains_access(self, check):
        self.user.is_superuser = True
        self.assertTrue(can_view_organisation_chart(self.user))
        check.assert_not_called()

    @patch("accessibility.methods.check_is_accessible", return_value=False)
    def test_employee_view_permission_retains_access(self, check):
        self.user.has_perm.return_value = True
        self.assertTrue(can_view_organisation_chart(self.user))
        check.assert_not_called()

    @patch("accessibility.methods.check_is_accessible", return_value=False)
    def test_sidebar_hidden_for_restricted_employee(self, check):
        request = Mock(user=self.user)
        self.assertFalse(
            organisation_chart_accessibility(request, None, None)
        )

    @patch("accessibility.methods.check_is_accessible", return_value=False)
    def test_restricted_employee_cannot_access_chart(self, check):
        factory = RequestFactory()
        requests = (
            factory.get("/employee/organisation-chart/"),
            factory.post("/employee/organisation-chart/", {"manager_id": "1"}),
        )
        for request in requests:
            with self.subTest(method=request.method):
                request.user = self.user
                with self.assertRaises(PermissionDenied):
                    organisation_chart.__wrapped__(request)

        self.assertEqual(check.call_count, 2)
