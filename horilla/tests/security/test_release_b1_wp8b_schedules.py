"""
Scheduled reports are checked again when they are sent: the owner must still
hold the permission in the company of the schedule, and only active employees
with an active login receive the mail.
"""

import datetime
import json
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from base.models import CompanyGroupAssignment, DynamicEmailConfiguration
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase
from horilla.testkit.factories import make_payslip
from report.delivery import deliver_subscription
from report.models import ReportSubscription


class ScheduledReportCase(SecurityProofCase):
    def setUp(self):
        DynamicEmailConfiguration.objects.create(
            host="smtp.invalid",
            port=25,
            from_email="hr@test.horilla",
            username="u",
            display_name="HR",
            password="x",
            is_primary=True,
        )
        first, last = datetime.date(2026, 11, 1), datetime.date(2026, 11, 30)
        make_payslip(employee=self.colleague, start_date=first, end_date=last)
        make_payslip(employee=self.other, start_date=first, end_date=last)

    def _subscription(self, owner, recipients, company=None):
        subscription = ReportSubscription.objects.create(
            report_slug="payslip-register",
            name="WP8 daily",
            frequency="daily",
            filters={"format": "xlsx", "period_preset": "all_time"},
            owner=owner,
            company_id=company or self.company_a,
        )
        subscription.recipients_employees.set(recipients)
        return subscription

    def _deliver(self, subscription):
        subscription = ReportSubscription.objects.select_related("owner").get(
            pk=subscription.pk
        )
        sent = []

        def fake_send(message, fail_silently=False):
            sent.append(list(message.to))
            return 1

        with mock.patch("django.core.mail.EmailMessage.send", fake_send):
            result = deliver_subscription(subscription, force=True)
        return result, [address for to in sent for address in to]


class RecipientTests(ScheduledReportCase):
    def test_archived_recipient_is_dropped_at_send_time(self):
        subscription = self._subscription(
            self.payroll_user, [self.payroll, self.colleague]
        )
        result, sent = self._deliver(subscription)
        self.assertTrue(result.ok)
        self.assertCountEqual(
            sent, ["payroll_manager@test.horilla", "colleague@test.horilla"]
        )

        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)
        result, sent = self._deliver(subscription)
        self.assertTrue(result.ok)
        self.assertEqual(sent, ["payroll_manager@test.horilla"])

    def test_recipient_with_login_switched_off_is_dropped(self):
        subscription = self._subscription(
            self.payroll_user, [self.payroll, self.colleague]
        )
        type(self.colleague_user).objects.filter(pk=self.colleague_user.pk).update(
            is_active=False
        )
        result, sent = self._deliver(subscription)
        self.assertTrue(result.ok)
        self.assertEqual(sent, ["payroll_manager@test.horilla"])

    def test_no_mail_when_no_recipient_is_left(self):
        subscription = self._subscription(self.payroll_user, [self.colleague])
        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)
        with self.assertLogs("report.delivery", level="WARNING") as logs:
            result, sent = self._deliver(subscription)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "no_recipients")
        self.assertEqual(sent, [])
        self.assertIn(str(subscription.pk), "".join(logs.output))

    def test_bulk_subscribe_does_not_store_an_archived_recipient(self):
        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)
        response = self.client_as("payroll_manager").post(
            reverse("standard-report-bulk-subscribe"),
            data=json.dumps(
                {
                    "report_slugs": ["payslip-register"],
                    "frequency": "daily",
                    "format": "xlsx",
                    "recipients": [self.colleague.id, self.payroll.id],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        subscription = ReportSubscription.objects.get(owner=self.payroll_user)
        stored = list(
            ReportSubscription.recipients_employees.through.objects.filter(
                reportsubscription_id=subscription.id
            ).values_list("employee_id", flat=True)
        )
        self.assertEqual(stored, [self.payroll.id])

    def test_bulk_subscribe_with_only_archived_recipients_is_refused(self):
        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)
        response = self.client_as("payroll_manager").post(
            reverse("standard-report-bulk-subscribe"),
            data=json.dumps(
                {
                    "report_slugs": ["payslip-register"],
                    "frequency": "daily",
                    "recipients": [self.colleague.id],
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ReportSubscription.objects.exists())

    def test_form_does_not_store_an_archived_recipient(self):
        from django.http import QueryDict

        from report.forms import ReportSubscriptionForm

        Employee.objects.filter(pk=self.colleague.pk).update(is_active=False)

        def form_for(ids):
            data = QueryDict(mutable=True)
            data.update(
                {
                    "report_slug": "payslip-register",
                    "name": "WP8",
                    "frequency": "daily",
                    "format": "xlsx",
                }
            )
            data.setlist("recipients_employees", [str(pk) for pk in ids])
            return ReportSubscriptionForm(
                data, report_choices=[("payslip-register", "Payslip Register")]
            )

        form = form_for([self.colleague.id])
        self.assertFalse(form.is_valid())
        self.assertIn("recipients_employees", form.errors)

        form = form_for([self.colleague.id, self.payroll.id])
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            list(form.cleaned_data["recipients_employees"]), [self.payroll]
        )


class OwnerTests(ScheduledReportCase):
    def test_deactivated_owner_does_not_deliver(self):
        for owner in (self.super_user, self.payroll_user):
            subscription = self._subscription(owner, [self.payroll])
            result, sent = self._deliver(subscription)
            self.assertTrue(result.ok, owner)
            type(owner).objects.filter(pk=owner.pk).update(is_active=False)
            with self.assertLogs("report.delivery", level="WARNING"):
                result, sent = self._deliver(subscription)
            self.assertFalse(result.ok, owner)
            self.assertEqual(result.status, "denied_view")
            self.assertEqual(sent, [])

    def test_owner_who_lost_the_role_in_that_company_does_not_deliver(self):
        role = Group.objects.create(name="WP8 Payroll Viewer")
        role.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="payroll",
                codename__in=["view_payslip", "export_payslip"],
            )
        )
        owner = self.employee_user  # works in company A

        def assign(company):
            row = CompanyGroupAssignment.objects.create(
                user=owner, company=company, group=role
            )
            CompanyGroupAssignment.sync_user_group_membership(owner, role)
            return row

        assign(self.company_a)
        role_in_b = assign(self.company_b)
        subscription = self._subscription(
            owner, [self.employee], company=self.company_b
        )
        result, sent = self._deliver(subscription)
        self.assertTrue(result.ok, result.detail)
        self.assertEqual(sent, ["employee@test.horilla"])

        role_in_b.delete()
        CompanyGroupAssignment.sync_user_group_membership(owner, role)
        with self.assertLogs("report.delivery", level="WARNING"):
            result, sent = self._deliver(subscription)
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "denied_view")
        self.assertEqual(sent, [])

        # The schedule of the company where the role remains still runs.
        kept = self._subscription(owner, [self.employee], company=self.company_a)
        result, sent = self._deliver(kept)
        self.assertTrue(result.ok, result.detail)
