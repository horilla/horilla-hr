"""
A report built outside a request (a schedule, an export sent by mail) holds
only rows of the companies in which its owner holds the permissions of the
report. The access matrix counts a group only in the company where the user
holds it.
"""

import contextvars
import datetime
import io
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.urls import reverse

from base.models import CompanyGroupAssignment, DynamicEmailConfiguration
from horilla.horilla_middlewares import _thread_locals, set_selected_company
from horilla.testkit import make_company, make_employee
from horilla.testkit.factories import make_payslip
from horilla.tests.security.base import SecurityProofCase
from report.delivery import deliver_subscription
from report.models import ReportAccess, ReportSubscription

PAY_A, PAY_B, PAY_C = "5551", "6661", "7771"


def workbook_text(content):
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(content))
    cells = []
    for sheet in book.worksheets:
        for row in sheet.iter_rows(values_only=True):
            cells.extend(str(value) for value in row if value is not None)
    return " | ".join(cells)


class InlineThread:
    """Runs the worker as a new thread would: no selected company, no request."""

    def __init__(self, target=None, **kwargs):
        self.target = target

    def start(self):
        saved = getattr(_thread_locals, "request", None)
        _thread_locals.request = None
        try:
            contextvars.Context().run(self.target)
        finally:
            _thread_locals.request = saved


class BackgroundCase(SecurityProofCase):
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
        self.company_c = make_company("Company C")
        self.in_c = make_employee(
            company=self.company_c,
            email="c1@test.horilla",
            first_name="Cee",
            last_name="Only",
        )
        first, last = datetime.date(2026, 11, 1), datetime.date(2026, 11, 30)
        for employee, net in (
            (self.colleague, 5551),
            (self.other, 6661),
            (self.in_c, 7771),
        ):
            make_payslip(
                employee=employee, start_date=first, end_date=last, net_pay=net
            )
        self.role = Group.objects.create(name="WP8 Payroll Viewer")
        self.role.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="payroll",
                codename__in=["view_payslip", "export_payslip"],
            )
        )
        self.owner = self.employee_user  # works in company A

    def assign(self, company, group=None, user=None):
        group = group or self.role
        user = user or self.owner
        row = CompanyGroupAssignment.objects.create(
            user=user, company=company, group=group
        )
        CompanyGroupAssignment.sync_user_group_membership(user, group)
        return row

    def capture(self):
        sent = []

        def fake_send(message, fail_silently=False):
            name, content = (
                message.attachments[0][:2] if message.attachments else ("", b"")
            )
            sent.append(workbook_text(content) if name.endswith("xlsx") else "")
            return 1

        return sent, mock.patch("django.core.mail.EmailMessage.send", fake_send)

    def scheduled(self, company=None):
        subscription = ReportSubscription.objects.create(
            report_slug="payslip-register",
            name="WP8 daily",
            frequency="daily",
            filters={"format": "xlsx", "period_preset": "all_time"},
            owner=self.owner,
            company_id=company,
        )
        subscription.recipients_employees.set([self.employee])
        subscription = ReportSubscription.objects.select_related("owner").get(
            pk=subscription.pk
        )
        sent, patch = self.capture()
        with patch:
            result = deliver_subscription(subscription, force=True)
        return result, (sent[0] if sent else "")

    def mailed_export(self, company_id=None):
        from report import async_export

        sent, patch = self.capture()
        with patch, mock.patch.object(async_export.threading, "Thread", InlineThread):
            async_export.queue_export_email(
                user_id=self.owner.id,
                to_email="employee@test.horilla",
                slug="payslip-register",
                fmt="xlsx",
                filters_dict={"period_preset": "all_time"},
                meta={},
                company_id=company_id,
            )
        return sent[0] if sent else ""


class AllMyCompaniesTests(BackgroundCase):
    def test_schedule_holds_only_the_company_of_the_role(self):
        self.assign(self.company_a)
        result, text = self.scheduled()
        self.assertTrue(result.ok, result.detail)
        self.assertIn(PAY_A, text)
        self.assertNotIn(PAY_B, text)
        self.assertNotIn(PAY_C, text)

    def test_schedule_of_a_holder_in_two_companies_holds_exactly_two(self):
        self.assign(self.company_a)
        self.assign(self.company_b)
        result, text = self.scheduled()
        self.assertTrue(result.ok, result.detail)
        self.assertIn(PAY_A, text)
        self.assertIn(PAY_B, text)
        self.assertNotIn(PAY_C, text)

    def test_schedule_leaves_out_a_company_where_the_role_was_removed(self):
        self.assign(self.company_a)
        in_b = self.assign(self.company_b)
        in_b.delete()
        CompanyGroupAssignment.sync_user_group_membership(self.owner, self.role)
        result, text = self.scheduled()
        self.assertTrue(result.ok, result.detail)
        self.assertIn(PAY_A, text)
        self.assertNotIn(PAY_B, text)

    def test_schedule_without_a_role_anywhere_is_skipped(self):
        with self.assertLogs("report.delivery", level="WARNING"):
            result, text = self.scheduled()
        self.assertFalse(result.ok)
        self.assertEqual(text, "")

    def test_mailed_export_holds_only_the_company_of_the_role(self):
        self.assign(self.company_a)
        text = self.mailed_export()
        self.assertIn(PAY_A, text)
        self.assertNotIn(PAY_B, text)
        self.assertNotIn(PAY_C, text)

    def test_mailed_export_of_a_holder_in_two_companies_holds_exactly_two(self):
        self.assign(self.company_a)
        self.assign(self.company_b)
        text = self.mailed_export()
        self.assertIn(PAY_A, text)
        self.assertIn(PAY_B, text)
        self.assertNotIn(PAY_C, text)

    def test_superuser_keeps_every_company(self):
        self.owner = self.super_user
        result, text = self.scheduled()
        self.assertTrue(result.ok, result.detail)
        for needle in (PAY_A, PAY_B, PAY_C):
            self.assertIn(needle, text)


class OneCompanyTests(BackgroundCase):
    def test_schedule_for_one_company_never_holds_another(self):
        self.assign(self.company_a)
        self.assign(self.company_b)
        result, text = self.scheduled(self.company_b)
        self.assertTrue(result.ok, result.detail)
        self.assertIn(PAY_B, text)
        self.assertNotIn(PAY_A, text)
        self.assertNotIn(PAY_C, text)

    def test_stored_company_filter_cannot_leave_the_scope(self):
        self.assign(self.company_a)
        subscription = ReportSubscription.objects.create(
            report_slug="payslip-register",
            name="WP8 daily",
            frequency="daily",
            filters={
                "format": "xlsx",
                "period_preset": "all_time",
                "company_id": self.company_c.id,
            },
            owner=self.owner,
            company_id=self.company_a,
        )
        subscription.recipients_employees.set([self.employee])
        sent, patch = self.capture()
        with patch:
            result = deliver_subscription(subscription, force=True)
        self.assertTrue(result.ok, result.detail)
        self.assertNotIn(PAY_C, sent[0])
        self.assertNotIn("Company C", sent[0])

    def test_mailed_export_for_one_company_never_holds_another(self):
        self.assign(self.company_a)
        self.assign(self.company_b)
        text = self.mailed_export(self.company_b.id)
        self.assertIn(PAY_B, text)
        self.assertNotIn(PAY_A, text)
        self.assertNotIn(PAY_C, text)

    def test_mailed_export_without_the_role_in_that_company_is_not_built(self):
        self.assign(self.company_a)
        self.assertEqual(self.mailed_export(self.company_b.id), "")

    def test_the_selected_company_is_cleared_after_a_run(self):
        from horilla.horilla_middlewares import (
            current_company_ids,
            get_selected_company,
        )

        self.assign(self.company_a)
        self.scheduled()
        self.assertIsNone(get_selected_company())
        self.assertIsNone(current_company_ids.get())


class AccessMatrixGroupTests(BackgroundCase):
    def setUp(self):
        super().setUp()
        self.matrix_group = Group.objects.create(name="WP8 Report Readers")
        self.plain_group = Group.objects.create(name="WP8 Plain")
        # The permissions of the report are held in both companies, the group of the
        # matrix row in company A only. The report is closed to everybody else.
        self.assign(self.company_a)
        self.assign(self.company_b)
        self.assign(self.company_a, group=self.matrix_group)
        self.assign(self.company_b, group=self.plain_group)
        ReportAccess.objects.create(report_slug="payslip-register", can_view=False)
        ReportAccess.objects.create(
            report_slug="payslip-register",
            group=self.matrix_group,
            can_view=True,
            can_export=True,
            can_subscribe=True,
        )

    def test_group_row_counts_only_in_the_company_of_the_group(self):
        import report.metrics  # noqa: F401
        from report.access import user_can_view_report
        from report.registry import get_report

        definition = get_report("payslip-register")
        owner = type(self.owner).objects.get(pk=self.owner.pk)
        set_selected_company(self.company_a.id)
        self.assertTrue(
            user_can_view_report(owner, definition, company_id=self.company_a.id)
        )
        set_selected_company(self.company_b.id)
        self.assertFalse(
            user_can_view_report(owner, definition, company_id=self.company_b.id)
        )

    def test_group_row_on_the_screen(self):
        url = reverse("standard-report-data", args=["payslip-register"])
        url += "?period_preset=all_time"
        for company, status in ((self.company_a, 200), (self.company_b, 403)):
            client = self.client_as("employee")
            session = client.session
            session["selected_company"] = str(company.id)
            session.save()
            self.assertEqual(client.get(url).status_code, status, company)

    def test_group_row_in_a_schedule(self):
        result, text = self.scheduled(self.company_a)
        self.assertTrue(result.ok, result.detail)
        self.assertIn(PAY_A, text)
        with self.assertLogs("report.delivery", level="WARNING"):
            result, text = self.scheduled(self.company_b)
        self.assertFalse(result.ok)
        self.assertEqual(text, "")
