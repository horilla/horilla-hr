"""Editing a multiple-approval rule shows its "Reporting Manager" step instead of an empty first slot."""

from django.test import TestCase
from django.urls import reverse

from base.models import Department, MultipleApprovalCondition, MultipleApprovalManagers
from horilla.testkit import make_company, make_employee, make_user


class ApprovalRuleEditFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Rule Edit Co")
        cls.user = make_user("rule_edit_admin", is_superuser=True)
        cls.admin = make_employee(
            company=company, email="rule_edit_admin@test.horilla", user=cls.user
        )
        department = Department.objects.create(department="Ops")
        cls.rule = MultipleApprovalCondition.objects.create(
            department=department,
            condition_field="requested_days",
            condition_operator="ge",
            condition_value="5",
            company_id=company,
        )
        MultipleApprovalManagers.objects.create(
            condition_id=cls.rule,
            sequence=1,
            employee_id=None,
            reporting_manager="reporting_manager_id",
        )
        MultipleApprovalManagers.objects.create(
            condition_id=cls.rule, sequence=2, employee_id=cls.admin.pk
        )

    def _edit_form(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("multiple-level-approval-edit", args=[self.rule.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        return response.context["form"]

    def test_first_slot_is_the_reporting_manager(self):
        form = self._edit_form()
        self.assertEqual(form.initial["multi_approval_manager"], "reporting_manager_id")

    def test_later_slots_keep_their_employee(self):
        form = self._edit_form()
        self.assertEqual(form.initial["multi_approval_manager_1"], self.admin.pk)
