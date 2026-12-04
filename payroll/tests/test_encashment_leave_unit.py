"""
The Leave Unit amount of the encashment settings is required, never negative,
and an empty one already stored no longer breaks leave encashment requests.
"""

from datetime import date
from types import SimpleNamespace

from django.test import TestCase

from horilla import horilla_middlewares
from horilla.testkit import make_company, make_employee, make_user
from leave.models import LeaveType
from payroll.forms.forms import EncashmentGeneralSettingsForm
from payroll.models.models import EncashmentGeneralSettings, Reimbursement


class LeaveUnitFormTests(TestCase):
    def _form(self, **data):
        payload = {"bonus_amount": "1"}
        payload.update(data)
        return EncashmentGeneralSettingsForm(payload)

    def test_empty_leave_unit_is_rejected(self):
        form = self._form(leave_amount="")
        self.assertFalse(form.is_valid())
        self.assertIn("leave_amount", form.errors)

    def test_missing_leave_unit_is_rejected(self):
        form = self._form()
        self.assertFalse(form.is_valid())
        self.assertIn("leave_amount", form.errors)

    def test_negative_leave_unit_is_rejected(self):
        form = self._form(leave_amount="-1")
        self.assertFalse(form.is_valid())
        self.assertIn("leave_amount", form.errors)

    def test_zero_is_accepted(self):
        form = self._form(leave_amount="0")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["leave_amount"], 0)

    def test_positive_value_is_accepted(self):
        form = self._form(leave_amount="25")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["leave_amount"], 25)

    def test_input_carries_a_min_of_zero(self):
        self.assertIn('min="0"', str(self._form()["leave_amount"]))


class LeaveEncashmentAmountTests(TestCase):
    def setUp(self):
        company = make_company("Encash Co")
        self.admin = make_user("encash_admin", is_superuser=True)
        self.employee = make_employee(
            company=company, email="encash_admin@test.horilla", user=self.admin
        )
        self.leave_type = LeaveType.objects.create(name="Encash Leave", total_days=20)
        EncashmentGeneralSettings.objects.all().delete()
        horilla_middlewares._thread_locals.request = SimpleNamespace(user=self.admin)
        self.addCleanup(self._clear_request)

    def _clear_request(self):
        horilla_middlewares._thread_locals.request = None

    def _request_amount(self):
        reimbursement = Reimbursement(
            title="Encash",
            type="leave_encashment",
            employee_id=self.employee,
            allowance_on=date.today(),
            leave_type_id=self.leave_type,
            ad_to_encash=2,
            cfd_to_encash=1,
            status="requested",
        )
        reimbursement.save()
        return reimbursement.amount

    def test_empty_stored_leave_unit_counts_as_one(self):
        EncashmentGeneralSettings.objects.create(leave_amount=None)
        self.assertEqual(self._request_amount(), 3)

    def test_no_settings_row_counts_as_one(self):
        self.assertEqual(self._request_amount(), 3)

    def test_leave_unit_multiplies_the_days(self):
        EncashmentGeneralSettings.objects.create(leave_amount=5)
        self.assertEqual(self._request_amount(), 15)

    def test_zero_leave_unit_stays_zero(self):
        EncashmentGeneralSettings.objects.create(leave_amount=0)
        self.assertEqual(self._request_amount(), 0)
