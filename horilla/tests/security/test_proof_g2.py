"""Proof tests, group 2 (account takeover, profile tabs, onboarding portal,
archive/login sync, salary oracle, offboarding).

Each test asserts the SECURE behaviour: it fails on unfixed code when the
finding is real.
"""

from __future__ import annotations

import secrets
from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.forms.models import model_to_dict

from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import make_candidate, make_payslip, make_recruitment
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser


def _employee_post_data(emp, **overrides):
    """Form data for PersonalForm built from the current row."""
    data = {}
    skip = {
        "employee_user_id",
        "additional_info",
        "is_active",
        "employee_profile",
        "id",
    }
    for key, value in model_to_dict(emp).items():
        if key in skip or value is None:
            continue
        if isinstance(value, (list, tuple)):
            continue
        data[key] = value
    data.update(overrides)
    return data


class AccountTakeoverProof(SecurityProofCase):
    """H1 (EMP-03 / AUTH-01) and H2 (AUTH-03)."""

    def test_exploit_H1(self):
        """HR manager (employee.change_employee) resets the superuser's password and is shown it."""
        client = self.client_as("hr_manager")
        resp = client.post(
            f"/employee/employee-reset-password-admin/{self.superuser.pk}/"
        )
        self.super_user.refresh_from_db()
        self.assertTrue(
            self.super_user.check_password(PASSWORD),
            f"superuser password was changed by an HR manager (status {resp.status_code})",
        )

    def test_exploit_H1_get(self):
        """HR manager's browser is made to GET the single reset route (no POST, no CSRF) and the password changes."""
        client = self.client_as("hr_manager")
        resp = client.get(
            f"/employee/employee-reset-password-admin/{self.colleague.pk}/"
        )
        self.colleague_user.refresh_from_db()
        self.assertTrue(
            self.colleague_user.check_password(PASSWORD),
            f"a GET request reset the password (status {resp.status_code})",
        )

    def test_exploit_H1_bulk(self):
        """HR manager includes the superuser in a bulk password reset."""
        client = self.client_as("hr_manager")
        client.post(
            "/employee/employee-bulk-reset-password-admin/",
            {"ids": f"[{self.superuser.pk}]"},
        )
        self.super_user.refresh_from_db()
        self.assertTrue(self.super_user.check_password(PASSWORD))

    def _grant_recruitment_view(self):
        self.employee_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="recruitment", codename="view_recruitment"
            )
        )

    def test_exploit_H2(self):
        """Holder of read-only recruitment.view_recruitment rewrites the superuser's email (password-reset address)."""
        self._grant_recruitment_view()
        victim = Employee.objects.get(pk=self.superuser.pk)
        old_email = victim.email
        data = _employee_post_data(
            victim, instance_id=victim.pk, email="attacker-h2@evil.test"
        )
        resp = self.client_as("employee").post(
            "/employee/personal-form/", data, **self.HTMX
        )
        victim.refresh_from_db()
        self.assertEqual(
            victim.email,
            old_email,
            f"view_recruitment holder changed the superuser's email (status {resp.status_code})",
        )

    def test_exploit_H2_colleague(self):
        """Holder of read-only recruitment.view_recruitment rewrites an unrelated colleague's personal details."""
        self._grant_recruitment_view()
        victim = Employee.objects.get(pk=self.colleague.pk)
        old_email = victim.email
        data = _employee_post_data(
            victim, instance_id=victim.pk, email="attacker-h2c@evil.test"
        )
        self.client_as("employee").post("/employee/personal-form/", data, **self.HTMX)
        victim.refresh_from_db()
        self.assertEqual(victim.email, old_email)

    def test_exploit_H2_manager(self):
        """Manager of one rewrites their report's email (the reset address), then can reset the report's password."""
        victim = Employee.objects.get(pk=self.report.pk)
        old_email = victim.email
        data = _employee_post_data(
            victim, instance_id=victim.pk, email="attacker-h2m@evil.test"
        )
        resp = self.client_as("manager_of_one").post(
            "/employee/personal-form/", data, **self.HTMX
        )
        victim.refresh_from_db()
        self.assertEqual(
            victim.email,
            old_email,
            f"reporting manager changed the report's email (status {resp.status_code})",
        )

    def test_exploit_H2_manager_non_report(self):
        """NOT REPRODUCED: manager of one tries the same on a colleague they do not manage; check_manager refuses it."""
        victim = Employee.objects.get(pk=self.colleague.pk)
        old_email = victim.email
        data = _employee_post_data(
            victim, instance_id=victim.pk, email="attacker-h2n@evil.test"
        )
        self.client_as("manager_of_one").post(
            "/employee/personal-form/", data, **self.HTMX
        )
        victim.refresh_from_db()
        self.assertEqual(victim.email, old_email)


class ProfileTabProof(SecurityProofCase):
    """H3 (EMP-01 / FW-07 / PAY-05)."""

    ACCOUNT = "ACCT-H3-55667788"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.bank = EmployeeBankDetails.objects.create(
            employee_id=cls.colleague,
            bank_name="Proof Bank",
            account_number=cls.ACCOUNT,
            branch="Main",
            address="1 Bank St",
            any_other_code1="IFSC0001",
        )
        cls.payslip = make_payslip(
            employee=cls.colleague,
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
            gross_pay=91357,
            net_pay=87531,
        )

    def test_exploit_H3_history_bank(self):
        """Ordinary employee opens a colleague's History tab with model=bank details and reads the account number."""
        resp = self.client_as("employee").get(
            f"/hzp-tab/employeeprofileview-History/{self.colleague.pk}/",
            {"model": "employee.employeebankdetails"},
            **self.HTMX,
        )
        self.assertNotLeaked(resp, self.ACCOUNT)
        self.assertDenied(resp)

    def test_exploit_H3_history_payslip(self):
        """Ordinary employee opens a colleague's History tab with model=payroll.payslip and reads pay figures."""
        resp = self.client_as("employee").get(
            f"/hzp-tab/employeeprofileview-History/{self.colleague.pk}/",
            {"model": "payroll.payslip"},
            **self.HTMX,
        )
        self.assertNotLeaked(resp, "87531", "91357")
        self.assertDenied(resp)

    def test_exploit_H3_history_sidebar(self):
        """Ordinary employee opens a colleague's history sidebar (work-info tracking incl. salary)."""
        resp = self.client_as("employee").get(
            f"/employee/employee-history-sidebar/{self.colleague.pk}/", **self.HTMX
        )
        self.assertDenied(resp)

    def test_exploit_H3_payroll_tab(self):
        """Ordinary employee opens a colleague's Payroll tab and lists their payslips."""
        resp = self.client_as("employee").get(
            f"/hzp-tab/employeeprofileview-Payroll/{self.colleague.pk}/", **self.HTMX
        )
        self.assertNotLeaked(resp, "87531", "91357", "87,531", "91,357")
        self.assertDenied(resp)


class OnboardingPortalProof(SecurityProofCase):
    """H13 (REC-02)."""

    ACCOUNT = "ACCT-H13-44556677"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from onboarding.models import OnboardingPortal

        hire_email = "newhire@test.horilla"
        cls.hire_user = make_user(hire_email, password=PASSWORD, email=hire_email)
        cls.hire = make_employee(
            company=cls.company_a,
            email=hire_email,
            user=cls.hire_user,
            first_name="New",
            last_name="Hire",
        )
        rec = make_recruitment(company=cls.company_a, title="H13 opening")
        cls.candidate = make_candidate(
            recruitment=rec, email=hire_email, name="New Hire", hired=True
        )
        cls.candidate.converted_employee_id = cls.hire
        cls.candidate.save()
        cls.bank = EmployeeBankDetails.objects.create(
            employee_id=cls.hire,
            bank_name="Hire Bank",
            account_number=cls.ACCOUNT,
            branch="Main",
            address="1 Bank St",
            any_other_code1="IFSC0002",
        )
        # Onboarding finished long ago: portal used, every step done.
        cls.token = secrets.token_hex(16)
        cls.portal = OnboardingPortal.objects.create(
            candidate_id=cls.candidate, token=cls.token, used=True, count=4
        )

    def test_exploit_H13_read(self):
        """Anonymous holder of a used onboarding token reads the converted employee's bank account."""
        resp = self.client_as("anonymous").get(
            f"/onboarding/employee-bank-details/{self.token}/"
        )
        self.assertNotLeaked(resp, self.ACCOUNT)

    def test_exploit_H13_replace(self):
        """Anonymous holder of a used onboarding token replaces the employee's bank account with their own."""
        self.client_as("anonymous").post(
            f"/onboarding/employee-bank-details/{self.token}/",
            {
                "bank_name": "Attacker Bank",
                "account_number": "ATTACKER-0001",
                "branch": "X",
                "address": "X",
                "any_other_code1": "X",
            },
        )
        self.bank.refresh_from_db()
        self.assertEqual(self.bank.account_number, self.ACCOUNT)
        self.assertFalse(
            EmployeeBankDetails.objects.filter(account_number="ATTACKER-0001").exists()
        )


class ArchiveLoginProof(SecurityProofCase):
    """AUTH-02."""

    def test_exploit_AUTH_02_replace(self):
        """HR archives a manager via 'replace employee'; the manager's login stays active."""
        resp = self.client_as("hr_manager").post(
            f"/employee/replace-employee/{self.manager.pk}/",
            {"reporting_manager_id": str(self.hr.pk)},
        )
        manager = Employee.objects.entire().get(pk=self.manager.pk)
        if manager.is_active:
            self.fail(
                f"setup: replace_employee did not archive the manager (status {resp.status_code})"
            )
        self.manager_user.refresh_from_db()
        self.assertFalse(
            self.manager_user.is_active,
            "employee archived via replace_employee but HorillaUser.is_active is still True",
        )

    def test_exploit_AUTH_02_api_login(self):
        """Archived employee whose user row is still active logs in through the REST API and gets tokens."""
        Employee.objects.entire().filter(pk=self.report.pk).update(is_active=False)
        self.report_user.refresh_from_db()
        self.assertTrue(
            self.report_user.is_active
        )  # state left behind by replace_employee
        resp = self.client_as("anonymous").post(
            "/api/auth/login/",
            {"username": "report", "password": PASSWORD},
            content_type="application/json",
        )
        body = resp.content.decode(errors="ignore")
        self.assertNotIn(
            '"access"', body, f"API issued tokens (status {resp.status_code})"
        )
        self.assertNotEqual(resp.status_code, 200)


class SalaryOracleProof(SecurityProofCase):
    """EMP-02."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            basic_salary=73000
        )

    def _ids(self, client, **params):
        resp = client.get("/employee/employee-widget-filter/", params)
        if resp.status_code != 200:
            return resp, None
        return resp, set(resp.json().get("ids", []))

    def test_exploit_EMP_02(self):
        """Ordinary employee binary-searches a colleague's basic salary through the widget-filter id endpoint."""
        client = self.client_as("employee")
        resp_in, ids_in = self._ids(
            client,
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        resp_out, ids_out = self._ids(
            client,
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        if ids_in is None or ids_out is None:
            return  # endpoint denied: no oracle
        self.assertEqual(
            self.colleague.pk in ids_in,
            self.colleague.pk in ids_out,
            "salary range filter changes the result for the colleague: salary oracle",
        )


class OffboardingArchiveProof(SecurityProofCase):
    """LEAVE-05."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import Offboarding, OffboardingStage, OffboardingTask

        # The attacker manages one task in an unrelated IT offboarding.
        it = Offboarding.objects.create(
            title="IT exit", description="x", company_id=cls.company_a
        )
        it_stage = OffboardingStage.objects.filter(offboarding_id=it).first()
        task = OffboardingTask.objects.create(title="Collect laptop", stage_id=it_stage)
        task.managers.add(cls.employee)

        # A separate offboarding run by HR.
        cls.exec_off = Offboarding.objects.create(
            title="Exec exit", description="x", company_id=cls.company_a
        )
        cls.exec_off.managers.add(cls.hr)
        cls.notice = OffboardingStage.objects.get(
            offboarding_id=cls.exec_off, type="notice_period"
        )
        cls.archived = OffboardingStage.objects.get(
            offboarding_id=cls.exec_off, type="archived"
        )

    def test_exploit_LEAVE_05_add(self):
        """Manager of one unrelated offboarding task adds the superuser to another offboarding."""
        from offboarding.models import OffboardingEmployee

        today = date.today()
        resp = self.client_as("employee").post(
            f"/offboarding/add-offboarding-employee/?stage_id={self.notice.pk}",
            {
                "employee_id": self.superuser.pk,
                "stage_id": self.notice.pk,
                "notice_period_starts": today.isoformat(),
                "notice_period_ends": (today + timedelta(days=30)).isoformat(),
            },
            **self.HTMX,
        )
        self.assertFalse(
            (
                OffboardingEmployee.objects.entire()
                .filter(employee_id=self.superuser)
                .exists()
                if hasattr(OffboardingEmployee.objects, "entire")
                else OffboardingEmployee.objects.filter(
                    employee_id=self.superuser
                ).exists()
            ),
            f"task manager put the superuser into offboarding (status {resp.status_code})",
        )

    def test_exploit_LEAVE_05_archive(self):
        """Manager of one unrelated offboarding task moves the superuser to the Archived stage and locks them out."""
        from offboarding.models import OffboardingEmployee

        oe = OffboardingEmployee.objects.create(
            employee_id=self.superuser, stage_id=self.notice
        )
        resp = self.client_as("employee").post(
            "/offboarding/offboarding-change-stage/",
            {"employee_ids": oe.pk, "stage_id": self.archived.pk},
            **self.HTMX,
        )
        superuser_emp = Employee.objects.entire().get(pk=self.superuser.pk)
        self.super_user.refresh_from_db()
        self.assertTrue(
            superuser_emp.is_active and self.super_user.is_active,
            f"superuser archived and login disabled by a task manager (status {resp.status_code})",
        )
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id_id, self.notice.pk)
