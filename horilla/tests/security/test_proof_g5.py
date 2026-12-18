"""Proofs for C1, C3, FW-03 / X-02, FW-05 and X-07 / FW-14 (security review 2026-12-10).

Each test asserts the SECURE behaviour, end to end through the real route. On
the unfixed code a failing test is the proof that the finding is real.
"""

from __future__ import annotations

import base64
import json
import pickle
from datetime import date

from django.core import signing
from rest_framework_simplejwt.tokens import AccessToken

from base.models import Holidays
from employee.models import EmployeeNote
from horilla.testkit import make_user
from horilla.testkit.factories import make_attendance, make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser

# ---------------------------------------------------------------------------
# Harmless pickle sentinel for X-07: unpickling it calls _record_unpickle(),
# which only flips a flag in this module. No command is executed.
# ---------------------------------------------------------------------------
SENTINEL_CALLS: list[str] = []


def _record_unpickle(tag):
    SENTINEL_CALLS.append(tag)
    return tag


class _Sentinel:
    def __reduce__(self):
        return (_record_unpickle, ("x07-sentinel",))


def _hash_needles(user):
    """The stored hash, plus its digest part (survives any URL/JSON quoting of '$')."""
    user.refresh_from_db()
    pw = user.password
    return [pw, pw.split("$")[-1]]


class G5Proofs(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # A user who created HR data (stands in for HR/admin). Its password hash
        # is the needle the group-by tests look for; its row the C1 test protects.
        cls.creator = make_user("holiday_creator", password="Creator-Secret-123")
        cls.holiday_a = Holidays.objects.create(
            name="Proof Day A",
            start_date=date(2026, 1, 26),
            end_date=date(2026, 1, 26),
            company_id=cls.company_a,
        )
        cls.holiday_b = Holidays.objects.create(
            name="Proof Day B",
            start_date=date(2026, 8, 15),
            end_date=date(2026, 8, 15),
            company_id=cls.company_a,
        )
        Holidays.objects.filter(pk__in=[cls.holiday_a.pk, cls.holiday_b.pk]).update(
            created_by=cls.creator
        )

    # ------------------------------------------------------------------ C1
    def test_exploit_C1_sortby_delete(self):
        """Employee opens holiday-filter/?sortby=delete and every holiday row is deleted."""
        ids = [self.holiday_a.pk, self.holiday_b.pk]
        self.client_as("employee").get(
            "/holiday-filter/", {"sortby": "delete"}, **self.HTMX
        )
        self.assertEqual(
            Holidays._base_manager.filter(pk__in=ids).count(),
            2,
            "sortby=delete deleted holiday rows",
        )

    def test_exploit_C1_created_by_delete(self):
        """Employee opens holiday-filter/?sortby=created_by__delete and the creator's user account is deleted."""
        self.client_as("employee").get(
            "/holiday-filter/", {"sortby": "created_by__delete"}, **self.HTMX
        )
        self.assertTrue(
            HorillaUser.objects.filter(pk=self.creator.pk).exists(),
            "sortby=created_by__delete deleted the creator's user account",
        )

    # ------------------------------------------------------------------ C3
    def test_exploit_C3_web_fbv_group_by(self):
        """Report groups own attendance by the manager's password field and reads the manager's hash."""
        make_attendance(employee=self.report, attendance_date=date(2026, 12, 1))
        r = self.client_as("report").get(
            "/attendance/filter-own-attendance/",
            {
                "field": "employee_id__employee_work_info__reporting_manager_id__"
                "employee_user_id__password"
            },
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, "view crashed; proof inconclusive")
        self.assertNotLeaked(r, *_hash_needles(self.manager_user))

    def test_exploit_C3_generic_list_field(self):
        """Employee groups the holiday list by created_by__password and reads the creator's hash."""
        r = self.client_as("employee").get(
            "/holiday-filter/",
            {"field": "created_by__password", "filter_applied": "on"},
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, "view crashed; proof inconclusive")
        self.assertNotLeaked(r, *_hash_needles(self.creator))

    def test_exploit_C3_generic_list_nested_fields(self):
        """Employee nested-groups the holiday list by created_by__password and reads the creator's hash."""
        r = self.client_as("employee").get(
            "/holiday-filter/",
            {"nested_fields": "created_by__password", "filter_applied": "on"},
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, "view crashed; proof inconclusive")
        self.assertNotLeaked(r, *_hash_needles(self.creator))

    def test_exploit_C3_api_groupby_field(self):
        """Report calls the ticket API with groupby_field=...manager...__password and reads the manager's hash."""
        from helpdesk.models import Ticket, TicketType

        ttype = TicketType.objects.create(
            title="Proof", type="suggestion", prefix="PRF"
        )
        Ticket.objects.create(
            title="Proof ticket",
            employee_id=self.report,
            ticket_type=ttype,
            description="proof",
            priority="low",
            assigning_type="employee",
            raised_on=str(self.manager.pk),
        )
        token = str(AccessToken.for_user(self.report_user))
        from django.test import Client

        r = Client().get(
            "/api/v1/helpdesk/ticket/",
            {
                "groupby_field": "employee_id__employee_work_info__"
                "reporting_manager_id__employee_user_id__password"
            },
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        self.assertNotEqual(r.status_code, 500, "view crashed; proof inconclusive")
        self.assertNotLeaked(r, *_hash_needles(self.manager_user))

    # ------------------------------------------------------- FW-03 / X-02
    def _export(self, persona, model, ids, columns):
        return self.client_as(persona).post(
            f"/export-list-view/x/?model={model}",
            {"ids": json.dumps(ids), "columns": json.dumps(columns), "format": "csv"},
        )

    def test_exploit_FW03_employee_exports_colleague_notes(self):
        """Ordinary employee exports a colleague's private HR notes via ?model=employee.EmployeeNote."""
        note = EmployeeNote.objects.create(
            employee_id=self.colleague,
            updated_by=self.hr,
            description="FW03-PRIVATE-NOTE-SENTINEL",
        )
        r = self._export(
            "employee",
            "employee.EmployeeNote",
            [note.pk],
            [["Note", "description"], ["Who", "employee_id"]],
        )
        self.assertNotLeaked(r, "FW03-PRIVATE-NOTE-SENTINEL")

    def test_exploit_X02_google_refresh_token_exportable(self):
        """HR exports Employee with google_credential__refresh_token/client_secret columns."""
        from horilla_meet.models import GoogleCredential

        GoogleCredential.objects.create(
            employee_id=self.colleague,
            token="X02-ACCESS-SENTINEL",
            refresh_token="X02-REFRESH-SENTINEL",
            token_uri="https://oauth2.example.invalid/token",
            client_id="X02-CLIENT-ID",
            client_secret="X02-CLIENT-SECRET-SENTINEL",
            scopes="calendar",
            expires_at="2027-01-01T00:00:00Z",
        )
        r = self._export(
            "hr_manager",
            "employee.Employee",
            [self.colleague.pk],
            [
                ["a", "google_credential__refresh_token"],
                ["b", "google_credential__client_secret"],
                ["c", "google_credential__token"],
            ],
        )
        self.assertNotLeaked(
            r,
            "X02-REFRESH-SENTINEL",
            "X02-CLIENT-SECRET-SENTINEL",
            "X02-ACCESS-SENTINEL",
        )

    def test_exploit_X02_candidate_portal_password_exportable(self):
        """HR exports recruitment.Candidate with the portal_password column and gets the hash."""
        rec = make_recruitment(company=self.company_a)
        cand = make_candidate(recruitment=rec, email="cand-x02@test.horilla")
        cand.issue_portal_password("Cand-Portal-Pass-1")
        cand.refresh_from_db()
        self.assertTrue(cand.portal_password)
        r = self._export(
            "hr_manager",
            "recruitment.Candidate",
            [cand.pk],
            [["pw", "portal_password"]],
        )
        self.assertNotLeaked(
            r, cand.portal_password, cand.portal_password.split("$")[-1]
        )

    # ------------------------------------------------------------------ FW-05
    def test_exploit_FW05_view_id_reflected(self):
        """NOT REPRODUCED: ?view_id=<script> on a generic list is never rendered, because HorillaListView.get_context_data always calls reverse("export-list", short_id=view_id) (slug-only route), which raises NoReverseMatch for any non-slug value; login_required turns that into the went_wrong 404 page. Slug characters alone cannot leave the id/CSS/JS-string contexts."""
        payload = '"><script>alert("fw05")</script>'
        for url in ("/attendance/my-attendance-list/",):
            with self.subTest(url=url):
                r = self.client_as("employee").get(
                    url, {"view_id": payload}, **self.HTMX
                )
                self.assertNotIn('<script>alert("fw05")</script>', r.content.decode())
                self.assertNotIn('id=""><script>', r.content.decode())

    # --------------------------------------------------------- X-07 / FW-14
    def test_exploit_X07_picker_token_unpickles(self):
        """Employee posts a validly signed token whose payload is a pickle; the server must not unpickle it."""
        SENTINEL_CALLS.clear()
        payload = base64.b64encode(pickle.dumps(_Sentinel())).decode("ascii")
        from horilla_widgets.generic_ajax import QUERYSET_TOKEN_SALT

        token = signing.dumps(payload, salt=QUERYSET_TOKEN_SALT, compress=True)
        r = self.client_as("employee").post(
            "/horilla-widget/employee-picker-ids/", {"token": token}
        )
        self.assertIn(r.status_code, (400, 403), f"status {r.status_code}")
        self.assertEqual(
            SENTINEL_CALLS,
            [],
            "the signed token was passed to pickle.loads: the sentinel callable ran",
        )
