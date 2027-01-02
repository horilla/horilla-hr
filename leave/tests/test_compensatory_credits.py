from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.utils import timezone

from horilla.testkit import make_company, make_employee, make_user
from leave import forecast, services
from leave.compensatory_credits import expire_due
from leave.methods import decide_leave_cancellation, request_leave_cancellation
from leave.models import (
    AvailableLeave,
    CompensatoryCredit,
    CompensatoryDebit,
    CompensatoryLeaveRequest,
    LeaveRequest,
    LeaveType,
)


@override_settings(HORILLA_COMP_OFF_EXPIRY_DAYS=90)
class CompensatoryCreditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Credit tests")
        cls.person = make_employee(company=company, email="staff@example.test")
        cls.admin = make_user("reviewer", is_superuser=True)
        cls.reviewer = make_employee(
            company=company, user=cls.admin, email="admin@example.test"
        )
        cls.kind = LeaveType.objects.create(
            name="Compensatory", is_compensatory_leave=True, total_days=0
        )
        cls.balance = AvailableLeave.objects.create(
            employee_id=cls.person, leave_type_id=cls.kind, available_days=0
        )

    def setUp(self):
        self.today = timezone.localdate()

    def approve(self, amount=1):
        claim = CompensatoryLeaveRequest.objects.create(
            employee_id=self.person,
            leave_type_id=self.kind,
            requested_days=amount,
            description="Day off worked",
        )
        decision = services.approve_compensatory(self.admin, claim)
        self.assertTrue(decision.done, decision.message)
        self.balance.refresh_from_db()
        return decision.record

    def request(self, offset=1, half=False):
        day = self.today + timedelta(days=offset)
        size = "first_half" if half else "full_day"
        return LeaveRequest(
            employee_id=self.person,
            leave_type_id=self.kind,
            start_date=day,
            end_date=day,
            start_date_breakdown=size,
            end_date_breakdown=size,
            description="Time off",
        )

    def remaining(self):
        self.balance.refresh_from_db()
        return self.balance.available_days

    @override_settings(HORILLA_COMP_OFF_EXPIRY_DAYS=0)
    def test_disabled_keeps_undated_award_and_reversal(self):
        claim = self.approve()
        self.assertFalse(CompensatoryCredit.objects.exists())
        expire_due(self.today + timedelta(days=365))
        self.assertEqual(self.remaining(), 1)
        self.assertTrue(services.reject_compensatory(self.admin, claim))
        self.assertEqual(self.remaining(), 0)

    def test_expiry_is_per_approval_and_leaves_older_undated_days(self):
        self.balance.available_days = 2
        self.balance.save()
        first = self.approve(0.5)
        self.assertFalse(services.approve_compensatory(self.admin, first))
        with self.settings(HORILLA_COMP_OFF_EXPIRY_DAYS=120):
            second = self.approve()
        day = self.today + timedelta(days=90)
        self.assertEqual(first.credit.expires_on, day)
        cell = render_to_string(
            "cbv/compensatory_leave/custom_date.html", {"instance": first}
        )
        self.assertIn("Expires on", cell)
        self.assertEqual(CompensatoryCredit.objects.count(), 2)
        expire_due(day - timedelta(days=1))
        self.assertEqual(self.remaining(), 3.5)
        with self.settings(HORILLA_COMP_OFF_EXPIRY_DAYS=0):
            expire_due(day)
            expire_due(day)
            self.assertEqual(self.remaining(), 3)
            self.assertTrue(services.reject_compensatory(self.admin, first))
            self.assertEqual(self.remaining(), 3)
            expire_due(second.credit.expires_on)
            self.assertEqual(self.remaining(), 2)

    def test_spend_soonest_expiring_first_and_never_expire_spent_days(self):
        later = self.approve()
        with self.settings(HORILLA_COMP_OFF_EXPIRY_DAYS=10):
            sooner = self.approve(0.5)
        req = self.request()
        req.save()
        self.assertTrue(services.approve_leave_request(self.admin, req.pk).finished)
        self.assertEqual(CompensatoryDebit.objects.filter(request=req).count(), 2)
        later.credit.refresh_from_db()
        sooner.credit.refresh_from_db()
        self.assertEqual(sooner.credit.remaining, 0)
        self.assertEqual(later.credit.remaining, 0.5)
        expire_due(sooner.credit.expires_on)
        self.assertEqual(self.remaining(), 0.5)
        expire_due(later.credit.expires_on)
        self.assertEqual(self.remaining(), 0)

    def test_expiry_boundary_applies_to_forecast_and_approval(self):
        claim = self.approve()
        day = claim.credit.expires_on
        self.assertTrue(forecast.check(self.balance, day - timedelta(days=1), 1).ok)
        self.assertFalse(forecast.check(self.balance, day, 1).ok)
        req = self.request(offset=90)
        req.save()
        self.assertFalse(services.approve_leave_request(self.admin, req.pk))
        self.assertFalse(services.approve_without_decision(self.request(offset=91)))
        self.assertEqual(self.remaining(), 1)

    def test_late_job_cannot_reopen_a_credit_for_backdated_leave(self):
        claim = self.approve()
        expiry = claim.credit.expires_on
        with patch("django.utils.timezone.localdate", return_value=expiry):
            self.assertFalse(forecast.check(self.balance, self.today, 1).ok)
        self.assertEqual(self.remaining(), 1)

    def test_model_approval_cannot_overdraw_after_cleanup(self):
        claim = self.approve()
        expire_due(claim.credit.expires_on)
        with self.assertRaises(ValidationError):
            self.request().no_approval()
        self.assertEqual(self.remaining(), 0)
        self.assertFalse(CompensatoryDebit.objects.exists())

    def test_automatic_charge_and_edit_share_the_original_credit(self):
        claim = self.approve()
        self.kind.require_approval = "no"
        self.kind.save()
        req = self.request(half=True)
        req.no_approval()
        self.assertEqual(self.remaining(), 0.5)
        req.start_date = req.end_date = self.today + timedelta(days=95)
        saved, _ = services.save_edited_leave_request(self.admin, req)
        self.assertFalse(saved)
        req.refresh_from_db()
        self.assertEqual(req.status, "approved")
        self.assertEqual(self.remaining(), 0.5)
        self.assertEqual(CompensatoryDebit.objects.get(request=req).credit, claim.credit)

    def test_skip_early_credit_when_spending_on_later_date(self):
        self.approve()
        with self.settings(HORILLA_COMP_OFF_EXPIRY_DAYS=120):
            later = self.approve()
        req = self.request(offset=90)
        self.assertTrue(services.approve_without_decision(req))
        self.assertEqual(CompensatoryDebit.objects.get(request=req).credit, later.credit)
        self.assertEqual(self.remaining(), 1)

    def test_refund_before_expiry_and_reversal_of_credit_in_use(self):
        claim = self.approve()
        req = self.request(half=True)
        self.assertTrue(services.approve_without_decision(req))
        self.assertEqual(self.remaining(), 0.5)
        self.assertFalse(services.reject_compensatory(self.admin, claim))
        _, error = request_leave_cancellation(req.pk, "Reschedule", self.person)
        self.assertIsNone(error)
        _, error = decide_leave_cancellation(req.pk, True, self.reviewer)
        self.assertIsNone(error)
        self.assertEqual(self.remaining(), 1)
        self.assertFalse(CompensatoryDebit.objects.exists())
        self.assertTrue(services.reject_compensatory(self.admin, claim))
        self.assertEqual(self.remaining(), 0)

    def test_late_refund_cannot_revive_expired_credit(self):
        claim = self.approve()
        req = self.request(half=True)
        self.assertTrue(services.approve_without_decision(req))
        day = claim.credit.expires_on
        expire_due(day)
        with patch("django.utils.timezone.localdate", return_value=day):
            self.assertTrue(services.reject_leave_request(self.admin, req.pk))
        self.assertEqual(self.remaining(), 0)
        self.assertFalse(CompensatoryDebit.objects.exists())

    def test_undated_carryforward_can_cover_an_ineligible_award(self):
        self.balance.carryforward_days = 1
        self.balance.save()
        self.approve()
        req = self.request(offset=91)
        self.assertTrue(services.approve_without_decision(req))
        self.assertEqual(req.approved_carryforward_days, 1)
        self.assertEqual(self.remaining(), 1)
        self.assertFalse(CompensatoryDebit.objects.exists())
