"""Updating an available leave balance reloads the list without htmx:targetError."""

import re

from django.test import Client, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from leave.models import AvailableLeave, LeaveType


def _assert_balanced_divs(testcase, html):
    opens = len(re.findall(r"<div\b", html))
    closes = len(re.findall(r"</div\s*>", html))
    testcase.assertEqual(
        opens, closes, f"Unbalanced <div> tags: {opens} open vs {closes} close"
    )


class AvailableLeaveUpdateReloadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Leave Reload Co")
        cls.admin = make_user("reload_admin", password="secret123", is_superuser=True)
        cls.admin_employee = make_employee(
            company=company, email="reload_admin@test.horilla", user=cls.admin
        )
        cls.employee = make_employee(company=company, email="reload_emp@test.horilla")
        cls.leave_type = LeaveType.objects.create(
            name="Annual Leave", total_days=20, carryforward_type="no carryforward"
        )
        cls.balance = AvailableLeave.objects.create(
            employee_id=cls.employee,
            leave_type_id=cls.leave_type,
            available_days=20,
        )

    def setUp(self):
        self.client = Client()
        self.client.force_login(self.admin)

    def _post_update(self, available_days):
        return self.client.post(
            reverse("available-leave-update", kwargs={"id": self.balance.pk}),
            {"available_days": available_days},
            HTTP_HX_REQUEST="true",
        )

    def test_valid_update_reloads_cbv_list_without_broken_hx_target(self):
        response = self._post_update(15)
        self.assertEqual(response.status_code, 200)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.available_days, 15)

        html = response.content.decode()
        self.assertIn('$(".reload-record").click();', html)
        self.assertNotIn('hx-target="#assignedLeaves"', html)
        _assert_balanced_divs(self, html)

    def test_invalid_update_keeps_modal_open_with_balanced_html(self):
        response = self._post_update("not-a-number")
        self.assertEqual(response.status_code, 200)
        self.balance.refresh_from_db()
        self.assertEqual(self.balance.available_days, 20)

        html = response.content.decode()
        self.assertNotIn(".reload-record", html)
        self.assertNotIn('$(".oh-modal__close--custom").click();', html)
        self.assertEqual(html.count("<!-- form errors  -->"), 1)
        _assert_balanced_divs(self, html)
