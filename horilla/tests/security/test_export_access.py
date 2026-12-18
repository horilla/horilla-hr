"""Quick export and employee-picker token: what legitimate users keep, what is refused.

Companion to the proofs in test_proof_g5 (FW-03, X-02, X-07). The positive tests
go through the real pages: a list view is drawn for the user, the export link it
carries is read from the HTML, and the export is posted to that link, exactly
as the browser does.
"""

from __future__ import annotations

import csv
import html
import io
import json
import re
from datetime import date
from unittest import mock

from django import forms
from django.core import signing
from django.urls import reverse

from employee.models import Employee, EmployeeNote
from horilla.export_safety import export_column_allowed, export_value_allowed
from horilla.horilla_middlewares import _thread_locals
from horilla.testkit.factories import (
    make_attendance,
    make_candidate,
    make_leave_request,
    make_leave_type,
    make_recruitment,
)
from horilla.tests.security.base import SecurityProofCase
from horilla_widgets.generic_ajax import (
    QUERYSET_TOKEN_SALT,
    dump_queryset,
    load_queryset,
)

EXPORT_ACTION = re.compile(r'action="([^"]*/export-list-view/[^"]*)"')


class ExportAccessTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.own_att = make_attendance(
            employee=cls.employee, attendance_date=date(2026, 11, 2)
        )
        cls.colleague_att = make_attendance(
            employee=cls.colleague, attendance_date=date(2026, 11, 3)
        )
        leave_type = make_leave_type("Export Annual")
        cls.own_leave = make_leave_request(
            employee=cls.employee,
            leave_type=leave_type,
            start_date=date(2026, 11, 9),
            end_date=date(2026, 11, 9),
            status="requested",
        )
        cls.colleague_leave = make_leave_request(
            employee=cls.colleague,
            leave_type=leave_type,
            start_date=date(2026, 11, 10),
            end_date=date(2026, 11, 10),
            status="requested",
        )
        leave_model = type(cls.own_leave)
        leave_model.objects.filter(pk=cls.own_leave.pk).update(
            description="OWN-LEAVE-SENTINEL"
        )
        leave_model.objects.filter(pk=cls.colleague_leave.pk).update(
            description="COLLEAGUE-LEAVE-SENTINEL"
        )
        cls.recruitment = make_recruitment(company=cls.company_a)
        cls.candidate = make_candidate(
            recruitment=cls.recruitment,
            email="export-cand@test.horilla",
            name="Exportable Candidate",
        )

    # -- helpers ------------------------------------------------------------

    def _export_link(self, client, url):
        page = client.get(url, **self.HTMX)
        self.assertEqual(page.status_code, 200, url)
        found = EXPORT_ACTION.search(page.content.decode())
        self.assertIsNotNone(found, f"no export link on {url}")
        link = html.unescape(found.group(1))
        self.assertIn("scope=", link, "the export link carries no signed scope")
        return link

    def _post(self, client, link, ids, columns, fmt="csv"):
        return client.post(
            link,
            {"ids": json.dumps(ids), "columns": json.dumps(columns), "format": fmt},
        )

    @staticmethod
    def _text(response):
        return response.content.decode("utf-8", errors="ignore")

    # -- legitimate exports through the list pages ---------------------------

    def test_employee_exports_own_attendance_from_my_attendance(self):
        client = self.client_as("employee")
        link = self._export_link(client, reverse("my-attendance-list"))
        r = self._post(
            client,
            link,
            [self.own_att.pk, self.colleague_att.pk],
            [["Employee", "employee_id"], ["Date", "attendance_date"]],
        )
        self.assertEqual(r.status_code, 200)
        text = self._text(r)
        self.assertIn("Employee Proof", text)
        self.assertNotIn("Colleague Proof", text)

    def test_employee_exports_own_leave_requests(self):
        client = self.client_as("employee")
        link = self._export_link(client, reverse("user-request-filter"))
        r = self._post(
            client,
            link,
            [self.own_leave.pk, self.colleague_leave.pk],
            [["Description", "description"]],
        )
        self.assertEqual(r.status_code, 200)
        text = self._text(r)
        self.assertIn("OWN-LEAVE-SENTINEL", text)
        self.assertNotIn("COLLEAGUE-LEAVE-SENTINEL", text)

    def test_hr_exports_everyones_leave_requests(self):
        client = self.client_as("hr_manager")
        link = self._export_link(client, reverse("request-filter"))
        r = self._post(
            client,
            link,
            [self.own_leave.pk, self.colleague_leave.pk],
            [["Description", "description"]],
        )
        text = self._text(r)
        self.assertIn("OWN-LEAVE-SENTINEL", text)
        self.assertIn("COLLEAGUE-LEAVE-SENTINEL", text)

    def test_hr_exports_the_employee_list(self):
        client = self.client_as("hr_manager")
        link = self._export_link(client, reverse("employees-list"))
        r = self._post(
            client,
            link,
            [self.employee.pk, self.colleague.pk],
            [["First name", "employee_first_name"], ["Email", "email"]],
        )
        self.assertEqual(r.status_code, 200)
        text = self._text(r)
        self.assertIn("employee@test.horilla", text)
        self.assertIn("colleague@test.horilla", text)

    def test_hr_exports_the_candidate_list_without_the_portal_hash(self):
        self.candidate.issue_portal_password("Export-Portal-1")
        self.candidate.refresh_from_db()
        client = self.client_as("hr_manager")
        link = self._export_link(client, reverse("list-candidate"))
        r = self._post(
            client,
            link,
            [self.candidate.pk],
            [["Name", "name"], ["Email", "email"], ["Pw", "portal_password"]],
        )
        text = self._text(r)
        self.assertIn("Exportable Candidate", text)
        self.assertNotIn(self.candidate.portal_password.split("$")[-1], text)

    # -- refused -------------------------------------------------------------

    def test_another_users_scope_is_not_honoured(self):
        """An HR page's export link, replayed by an employee, gives the employee nothing."""
        hr_link = self._export_link(
            self.client_as("hr_manager"), reverse("request-filter")
        )
        r = self._post(
            self.client_as("employee"),
            hr_link,
            [self.colleague_leave.pk],
            [["Description", "description"]],
        )
        self.assertNotIn("COLLEAGUE-LEAVE-SENTINEL", self._text(r))

    def test_scope_for_another_model_is_not_honoured(self):
        client = self.client_as("employee")
        link = self._export_link(client, reverse("my-attendance-list"))
        note = EmployeeNote.objects.create(
            employee_id=self.colleague,
            updated_by=self.hr,
            description="SCOPE-SWAP-NOTE",
        )
        swapped = re.sub(r"model=[^&]+", "model=employee.EmployeeNote", link)
        self.assertNotEqual(swapped, link)
        r = self._post(client, swapped, [note.pk], [["Note", "description"]])
        self.assertNotIn("SCOPE-SWAP-NOTE", self._text(r))

    def test_without_a_scope_only_view_permission_holders_get_rows(self):
        url = reverse("export-list", args=["x"]) + "?model=attendance.Attendance"
        columns = [["Employee", "employee_id"]]
        ids = [self.own_att.pk, self.colleague_att.pk]
        employee_text = self._text(
            self._post(self.client_as("employee"), url, ids, columns)
        )
        self.assertNotIn("Colleague Proof", employee_text)
        self.assertNotIn("Employee Proof", employee_text)
        hr_text = self._text(
            self._post(self.client_as("hr_manager"), url, ids, columns)
        )
        self.assertIn("Colleague Proof", hr_text)
        self.assertIn("Employee Proof", hr_text)

    def test_credential_models_are_never_exported(self):
        from horilla_meet.models import GoogleCredential

        cred = GoogleCredential.objects.create(
            employee_id=self.colleague,
            token="T",
            refresh_token="EXPORT-REFRESH",
            token_uri="https://oauth2.example.invalid/token",
            client_id="C",
            client_secret="S",
            scopes="calendar",
            expires_at="2027-01-01T00:00:00Z",
        )
        r = self._post(
            self.client_as("superuser"),
            reverse("export-list", args=["x"]) + "?model=horilla_meet.GoogleCredential",
            [cred.pk],
            [["r", "refresh_token"]],
        )
        self.assertNotIn("EXPORT-REFRESH", self._text(r))

    def test_csv_cells_are_neutralised(self):
        Employee.objects.filter(pk=self.colleague.pk).update(
            employee_last_name="=HYPERLINK(1)"
        )
        r = self._post(
            self.client_as("hr_manager"),
            reverse("export-list", args=["x"]) + "?model=employee.Employee",
            [self.colleague.pk],
            [["Last", "employee_last_name"]],
        )
        rows = list(csv.reader(io.StringIO(self._text(r))))
        self.assertEqual(rows[-1], ["'=HYPERLINK(1)"])

    # -- column rules --------------------------------------------------------

    def test_column_rules(self):
        for path in (
            "employee_first_name",
            "employee_work_info__department_id",
            "employee_work_info__reporting_manager_id__employee_first_name",
            "get_full_name",
            "employee_user_id",
        ):
            self.assertTrue(export_column_allowed(Employee, path), path)
        for path in (
            "google_credential__refresh_token",
            "google_credential__client_secret",
            "google_credential__client_id",
            "employee_user_id__email",
            "employee_user_id__password",
            "a__b__c__d__e__f__g",
            "_state__db",
            "api_key",
            "x__private_key",
            "signature",
        ):
            self.assertFalse(export_column_allowed(Employee, path), path)
        from leave.models import LeaveAllocationRequest
        from recruitment.models import Candidate

        self.assertFalse(export_column_allowed(Candidate, "portal_password"))
        self.assertTrue(
            export_column_allowed(LeaveAllocationRequest, "created_by__employee_get")
        )
        self.assertFalse(
            export_column_allowed(LeaveAllocationRequest, "created_by__email")
        )

    def test_runtime_walk_stops_at_users_and_credentials(self):
        self.assertTrue(export_value_allowed(self.employee_user, "employee_get"))
        self.assertFalse(export_value_allowed(self.employee_user, "email"))
        self.assertTrue(export_value_allowed(self.employee, "email"))


class PickerTokenTests(SecurityProofCase):
    def test_token_is_signed_json_without_a_query_object(self):
        token = dump_queryset(Employee.objects.filter(pk=self.colleague.pk), user_pk=1)
        payload = signing.loads(token, salt=QUERYSET_TOKEN_SALT)
        self.assertEqual(payload["v"], 2)
        self.assertEqual(payload["m"], "employee.employee")
        self.assertEqual(payload["u"], 1)
        self.assertEqual(payload["r"], [[self.colleague.pk, self.colleague.pk]])

    def test_round_trip_keeps_exactly_the_fields_rows(self):
        wanted = [self.employee.pk, self.colleague.pk, self.hr.pk]
        token = dump_queryset(Employee.objects.filter(pk__in=wanted))
        self.assertEqual(
            sorted(load_queryset(token).values_list("pk", flat=True)), sorted(wanted)
        )

    def test_many_scattered_ids_round_trip(self):
        scattered = sorted(Employee.objects.values_list("pk", flat=True))[::2]
        token = dump_queryset(Employee.objects.filter(pk__in=scattered))
        with mock.patch("horilla_widgets.generic_ajax.MAX_RANGE_CONDITIONS", 1):
            got = sorted(load_queryset(token).values_list("pk", flat=True))
        self.assertEqual(got, scattered)

    def test_picker_endpoint_serves_its_own_users_token(self):
        token = dump_queryset(
            Employee.objects.filter(pk=self.colleague.pk),
            user_pk=self.employee_user.pk,
        )
        r = self.client_as("employee").post(
            reverse("employee-picker-ids"), {"token": token}
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["ids"], [self.colleague.pk])

    def test_picker_endpoint_refuses_another_users_token(self):
        token = dump_queryset(
            Employee.objects.filter(pk=self.colleague.pk), user_pk=self.hr_user.pk
        )
        r = self.client_as("employee").post(
            reverse("employee-picker-ids"), {"token": token}
        )
        self.assertEqual(r.status_code, 400)

    def test_old_format_tokens_are_refused(self):
        token = signing.dumps(
            "b2xkLWZvcm1hdA==", salt=QUERYSET_TOKEN_SALT, compress=True
        )
        r = self.client_as("employee").post(
            reverse("employee-picker-ids"), {"token": token}
        )
        self.assertEqual(r.status_code, 400)

    def test_widget_issues_a_token_for_the_viewing_user(self):
        """The picker in a real form carries a token bound to whoever drew it."""
        from horilla_widgets.widgets.select_widgets import HorillaMultiSelectWidget

        colleague_pk = self.colleague.pk

        class _Form(forms.Form):
            people = forms.ModelMultipleChoiceField(
                queryset=Employee.objects.filter(pk=colleague_pk),
                widget=HorillaMultiSelectWidget(),
            )

        class _Request:
            user = self.employee_user
            session = {}
            GET = {}

        previous = getattr(_thread_locals, "request", None)
        _thread_locals.request = _Request()
        try:
            widget = _Form().fields["people"].widget
            context = widget.get_context("people", [], {})
        finally:
            _thread_locals.request = previous
        payload = signing.loads(context["picker_token"], salt=QUERYSET_TOKEN_SALT)
        self.assertEqual(payload["u"], self.employee_user.pk)
        self.assertEqual(payload["r"], [[colleague_pk, colleague_pk]])


class BankDetailsExportNeedsViewPermission(SecurityProofCase):
    """The export permission alone is not enough for bank details rows."""

    def test_export_permission_alone_gets_no_bank_rows(self):
        from django.contrib.auth.models import Permission
        from django.test import RequestFactory

        from employee.models import EmployeeBankDetails
        from horilla_views.views import _export_row_scope

        EmployeeBankDetails.objects.create(
            employee_id=self.colleague, bank_name="B", account_number="123456"
        )
        (
            self.employee_user.user_permissions.add(
                Permission.objects.get(codename="export_employeebankdetails")
            )
            if Permission.objects.filter(codename="export_employeebankdetails").exists()
            else None
        )
        req = RequestFactory().get("/x")
        req.user = type(self.employee_user).objects.get(pk=self.employee_user.pk)
        self.assertEqual(_export_row_scope(req, EmployeeBankDetails).count(), 0)
        req.user = self.hr_user
        self.assertEqual(_export_row_scope(req, EmployeeBankDetails).count(), 1)
