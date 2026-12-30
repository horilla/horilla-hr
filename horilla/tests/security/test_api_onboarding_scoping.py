"""Positive and negative checks for the WS-I/WS-L fixes: the legitimate actor
still succeeds, an unrelated one is refused.

Covers the bank-details API (employee fixed on update), anonymous feedback
(author hidden, detail scoped), the candidate serializer, the onboarding
portal link (expiry, completion, masking, mail log), the employee filter's
sensitive fields and offboarding add/move scoping.
"""

from __future__ import annotations

import secrets
from datetime import date, timedelta

from django.test import override_settings
from django.utils import timezone

from base.email_redaction import REDACTED, redact_credential_body
from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import PASSWORD, SecurityProofCase


def api_client(user):
    """API client carrying a real JWT, so the tenant-scoping auth class runs."""
    from rest_framework.test import APIClient
    from rest_framework_simplejwt.tokens import RefreshToken

    client = APIClient()
    client.credentials(
        HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}"
    )
    return client


class BankDetailsApiTests(SecurityProofCase):
    def _bank(self, employee, number):
        return EmployeeBankDetails.objects.create(
            employee_id=employee,
            bank_name="Bank",
            account_number=number,
            branch="B",
            country="C",
            any_other_code1="X",
        )

    def _payload(self, employee, **extra):
        data = {
            "employee_id": employee.id,
            "bank_name": "New Bank",
            "account_number": "ACC-NEW",
            "branch": "B",
            "country": "C",
            "any_other_code1": "X",
        }
        data.update(extra)
        return data

    def test_owner_updates_own_record(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.employee),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        bank.refresh_from_db()
        self.assertEqual(bank.bank_name, "New Bank")

    def test_owner_cannot_move_record(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)
        bank.refresh_from_db()
        self.assertEqual(bank.employee_id, self.employee)

    def test_manager_updates_report_but_cannot_move_it(self):
        bank = self._bank(self.report, "ACC-REPORT")
        client = api_client(self.manager_user)
        resp = client.put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.report),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        resp = client.put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.manager),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)
        bank.refresh_from_db()
        self.assertEqual(bank.employee_id, self.report)

    def test_unrelated_employee_refused(self):
        bank = self._bank(self.colleague, "ACC-COLL")
        resp = api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 403)

    def test_permission_holder_may_reassign(self):
        bank = self._bank(self.employee, "ACC-OWN")
        resp = api_client(self.hr_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            self._payload(self.colleague),
            format="json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)


class AnonymousFeedbackApiTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from pms.models import AnonymousFeedback

        cls.feedback = AnonymousFeedback.objects.create(
            feedback_subject="About employee",
            based_on="employee",
            employee_id=cls.employee,
            anonymous_feedback_id=str(cls.colleague_user.id),
        )

    def test_recipient_reads_without_author(self):
        client = api_client(self.employee_user)
        resp = client.get(f"/api/pms/anonymous-feedback/{self.feedback.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("anonymous_feedback_id", resp.json())
        resp = client.get("/api/pms/anonymous-feedback/")
        ids = [item["id"] for item in resp.json()["results"]]
        self.assertIn(self.feedback.pk, ids)

    def test_author_sees_own_feedback(self):
        resp = api_client(self.colleague_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("anonymous_feedback_id", resp.json())

    def test_unrelated_employee_refused(self):
        resp = api_client(self.report_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 404)
        resp = api_client(self.report_user).get("/api/pms/anonymous-feedback/")
        self.assertEqual(resp.json()["results"], [])

    def test_permission_holder_reads_the_feedback_without_the_author(self):
        resp = api_client(self.hr_user).get(
            f"/api/pms/anonymous-feedback/{self.feedback.pk}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["id"], self.feedback.pk)
        self.assertNotIn("anonymous_feedback_id", resp.json())


class CandidateSerializerTests(SecurityProofCase):
    def test_portal_password_hash_never_returned(self):
        rec = make_recruitment(company=self.company_a, title="Serializer opening")
        cand = make_candidate(recruitment=rec, email="cand@test.horilla")
        cand.issue_portal_password("Secret-123")
        resp = api_client(self.super_user).get(f"/api/recruitment/candidate/{cand.pk}/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertNotIn("portal_password", resp.json())
        self.assertIn("email", resp.json())

    def test_recruitment_detail_follows_list_scope(self):
        rec = make_recruitment(company=self.company_a, title="Scoped opening")
        self.assertEqual(
            api_client(self.employee_user)
            .get(f"/api/recruitment/recruitment/{rec.pk}/")
            .status_code,
            404,
        )
        self.assertEqual(
            api_client(self.hr_user)
            .get(f"/api/recruitment/recruitment/{rec.pk}/")
            .status_code,
            200,
        )


class OnboardingPortalTests(SecurityProofCase):
    ACCOUNT = "ACCT-PORTAL-99887766"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        email = "portalhire@test.horilla"
        cls.hire_user = make_user(email, password=PASSWORD, email=email)
        cls.hire = make_employee(
            company=cls.company_a,
            email=email,
            user=cls.hire_user,
            first_name="Portal",
            last_name="Hire",
        )
        rec = make_recruitment(company=cls.company_a, title="Portal opening")
        cls.candidate = make_candidate(
            recruitment=rec, email=email, name="Portal Hire", hired=True
        )
        cls.candidate.converted_employee_id = cls.hire
        cls.candidate.save()

    def _portal(self, **kw):
        from onboarding.models import OnboardingPortal

        token = secrets.token_hex(15)
        # The steps up to the bank details are done: the portal made this account.
        kw = {
            "candidate_id": self.candidate,
            "count": 3,
            "account_id": self.hire_user,
            **kw,
        }
        return OnboardingPortal.objects.create(token=token, **kw)

    def _bank_post(self, token):
        return self.client_as("anonymous").post(
            f"/onboarding/employee-bank-details/{token}/",
            {
                "bank_name": "Hire Bank",
                "account_number": self.ACCOUNT,
                "branch": "Main",
                "address": "1 Bank St",
                "any_other_code1": "IFSC1",
            },
        )

    def test_open_portal_saves_bank_details_once(self):
        portal = self._portal()
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        self._bank_post(portal.token)
        self.assertTrue(
            EmployeeBankDetails.objects.filter(
                employee_id=self.hire, account_number=self.ACCOUNT
            ).exists()
        )
        portal.refresh_from_db()
        self.assertTrue(portal.used)
        # Completed: the link is dead for reads and writes.
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertNotIn(self.ACCOUNT, resp.content.decode())
        self.client_as("anonymous").post(
            f"/onboarding/employee-bank-details/{portal.token}/",
            {
                "bank_name": "X",
                "account_number": "OTHER-1",
                "branch": "X",
                "address": "X",
                "any_other_code1": "X",
            },
        )
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number="OTHER-1").exists()
        )

    def test_existing_account_number_is_masked(self):
        EmployeeBankDetails.objects.create(
            employee_id=self.hire,
            bank_name="Hire Bank",
            account_number=self.ACCOUNT,
            branch="Main",
            any_other_code1="I",
        )
        portal = self._portal()
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertNotIn(self.ACCOUNT, body)
        self.assertIn(self.ACCOUNT[-4:], body)

    def test_expired_portal_refused(self):
        portal = self._portal()
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=15)
        )
        for path in ("employee-bank-details", "user-creation", "profile-view"):
            resp = self.client_as("anonymous").get(
                f"/onboarding/{path}/{portal.token}/"
            )
            self.assertTemplateUsed(resp, "404.html")
        self._bank_post(portal.token)
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number=self.ACCOUNT).exists()
        )

    @override_settings(ONBOARDING_PORTAL_TOKEN_DAYS=30)
    def test_expiry_is_configurable(self):
        portal = self._portal()
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=15)
        )
        portal.refresh_from_db()
        self.assertTrue(portal.is_open())

    def test_reissue_restarts_expiry(self):
        portal = self._portal(used=True)
        type(portal).objects.filter(pk=portal.pk).update(
            created_at=timezone.now() - timedelta(days=40)
        )
        portal.refresh_from_db()
        self.assertFalse(portal.is_open())
        portal.issue_token(secrets.token_hex(15))
        portal.save()
        portal.refresh_from_db()
        self.assertTrue(portal.is_open())
        self.assertEqual(portal.count, 0)

    def test_fresh_portal_first_step_works(self):
        candidate = make_candidate(
            recruitment=self.candidate.recruitment_id, email="fresh@cand.test"
        )
        portal = self._portal(candidate_id=candidate, count=0, account_id=None)
        resp = self.client_as("anonymous").get(
            f"/onboarding/user-creation/{portal.token}/"
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateNotUsed(resp, "404.html")

    def test_mail_log_redacts_portal_link(self):
        body = '<a href="https://hr.example/onboarding/user-creation/abcdef0123/">Start</a>'
        logged = redact_credential_body("Congratulations on your selection!", body)
        self.assertNotIn("abcdef0123", logged)
        self.assertIn(REDACTED, logged)


class SalaryFilterTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            basic_salary=73000
        )

    def _ids(self, persona, **params):
        resp = self.client_as(persona).get("/employee/employee-widget-filter/", params)
        self.assertEqual(resp.status_code, 200)
        return set(resp.json()["ids"])

    def test_permission_holder_filters_by_salary(self):
        inside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        outside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertIn(self.colleague.pk, inside)
        self.assertNotIn(self.colleague.pk, outside)

    def test_salary_filter_ignored_without_permission(self):
        inside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        outside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertEqual(inside, outside)


class OffboardingScopeTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import Offboarding, OffboardingStage

        cls.off = Offboarding.objects.create(
            title="Team exit", description="x", company_id=cls.company_a
        )
        cls.off.managers.add(cls.manager)
        cls.notice = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="notice_period"
        )
        cls.handover = OffboardingStage.objects.create(
            title="Handover", type="handover", offboarding_id=cls.off
        )
        cls.archived = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="archived"
        )

    def _add(self, persona, employee):
        today = date.today()
        return self.client_as(persona).post(
            f"/offboarding/add-offboarding-employee/?stage_id={self.notice.pk}",
            {
                "employee_id": employee.pk,
                "stage_id": self.notice.pk,
                "notice_period_starts": today.isoformat(),
                "notice_period_ends": (today + timedelta(days=30)).isoformat(),
            },
            **self.HTMX,
        )

    def _exists(self, employee):
        from offboarding.models import OffboardingEmployee

        return OffboardingEmployee.objects.filter(employee_id=employee).exists()

    def test_offboarding_manager_adds_regular_employee(self):
        self._add("manager_of_one", self.report)
        self.assertTrue(self._exists(self.report))

    def test_offboarding_manager_cannot_add_superuser(self):
        self._add("manager_of_one", self.superuser)
        self.assertFalse(self._exists(self.superuser))

    def test_unrelated_employee_cannot_add(self):
        self._add("employee", self.colleague)
        self.assertFalse(self._exists(self.colleague))

    def test_permission_holder_adds(self):
        self._add("hr_manager", self.colleague)
        self.assertTrue(self._exists(self.colleague))

    def _move(self, persona, oe, stage):
        return self.client_as(persona).post(
            "/offboarding/offboarding-change-stage/",
            {"employee_ids": oe.pk, "stage_id": stage.pk},
            **self.HTMX,
        )

    def test_manager_moves_between_ordinary_stages_but_not_to_archived(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=self.notice
        )
        self._move("manager_of_one", oe, self.handover)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.handover)
        self._move("manager_of_one", oe, self.archived)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.handover)
        self.assertTrue(Employee.objects.entire().get(pk=self.report.pk).is_active)

    def test_permission_holder_archives(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.colleague, stage_id=self.notice
        )
        self._move("hr_manager", oe, self.archived)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.archived)
        self.assertFalse(Employee.objects.entire().get(pk=self.colleague.pk).is_active)

    def test_unrelated_employee_cannot_move(self):
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.colleague, stage_id=self.notice
        )
        self._move("employee", oe, self.handover)
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, self.notice)
