"""Who may open an employee's profile tabs and history (H3 follow-up).

The target is ``report``. Allowed: ``report`` (own profile), ``manager_of_one``
(their real reporting manager, where the tab's rule includes managers), HR
with the permission, the superuser. Refused: ``employee`` (unrelated) and
``other_team_manager`` (reporting manager of someone else).
"""

from __future__ import annotations

from datetime import date

from django.contrib.auth.models import Permission

from employee.models import EmployeeBankDetails, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import make_contract, make_payslip
from horilla.tests.security.base import PASSWORD, SecurityProofCase

ACCOUNT = "ACCT-TABS-90817263"
NET_PAY = 64297
SALARY_BEFORE = 1111
SALARY_AFTER = 7654321
# The no-permission page (templates/decorator_404.html).
DENIED_MARKERS = ("oh-404__title", "you don't have permission to the feature")


class ProfileTabAccessTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # A manager of another team: manages ``colleague``, not ``report``.
        cls.other_manager_user = make_user("other_team_manager", password=PASSWORD)
        cls.other_manager = make_employee(
            company=cls.company_a,
            email="other_team_manager@test.horilla",
            first_name="Other",
            last_name="Manager",
            user=cls.other_manager_user,
        )
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            reporting_manager_id=cls.other_manager
        )
        cls.users["other_team_manager"] = cls.other_manager_user
        # HR here may also read payroll records.
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="payroll",
                codename__in=("view_payslip", "view_contract"),
            )
        )

        cls.bank = EmployeeBankDetails.objects.create(
            employee_id=cls.report,
            bank_name="Tabs Bank",
            account_number=ACCOUNT,
            branch="Main",
            address="1 Bank St",
            any_other_code1="IFSC0009",
        )
        cls.payslip = make_payslip(
            employee=cls.report,
            start_date=date(2026, 10, 1),
            end_date=date(2026, 10, 31),
            gross_pay=NET_PAY + 1000,
            net_pay=NET_PAY,
        )
        cls.contract = make_contract(
            employee=cls.report, start_date=date(2026, 1, 1), name="Tabs Contract"
        )
        work_info = EmployeeWorkInformation.objects.get(employee_id=cls.report)
        work_info.basic_salary = SALARY_BEFORE
        work_info.save()
        work_info.basic_salary = SALARY_AFTER
        work_info.save()

    # helpers

    def tab(self, persona, title, **params):
        return self.client_as(persona).get(
            f"/hzp-tab/employeeprofileview-{title}/{self.report.pk}/",
            params,
            **self.HTMX,
        )

    def assertAllowed(self, response):
        self.assertEqual(response.status_code, 200)
        body = response.content.decode(errors="ignore").lower()
        for marker in DENIED_MARKERS:
            self.assertNotIn(marker, body)

    def assertNoPay(self, response):
        self.assertNotLeaked(
            response, str(NET_PAY), f"{NET_PAY:,}", ACCOUNT, str(SALARY_AFTER)
        )

    # About tab: bank details and contract

    def test_about_tab_own_profile_shows_bank_details(self):
        response = self.tab("report", "About")
        self.assertAllowed(response)
        self.assertIn(ACCOUNT, response.content.decode())

    def test_about_tab_hr_sees_bank_details(self):
        response = self.tab("hr_manager", "About")
        self.assertAllowed(response)
        self.assertIn(ACCOUNT, response.content.decode())

    def test_about_tab_reporting_manager_opens_it_without_bank_details(self):
        response = self.tab("manager_of_one", "About")
        self.assertAllowed(response)
        self.assertNotLeaked(response, ACCOUNT)

    def test_about_tab_refused_to_unrelated_users(self):
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            with self.subTest(persona=persona):
                response = self.tab(persona, "About")
                self.assertDenied(response)
                self.assertNoPay(response)

    # Payroll tab: payslips

    def test_payroll_tab_own_profile_lists_payslips(self):
        self.assertAllowed(self.tab("report", "Payroll"))

    def test_payroll_tab_hr_with_permission(self):
        self.assertAllowed(self.tab("hr_manager", "Payroll"))
        # A tab opens only for a person who may open the profile itself.
        self.assertDenied(self.tab("payroll_manager", "Payroll"))
        self.payroll_user.user_permissions.add(
            Permission.objects.get(
                codename="view_employee", content_type__app_label="employee"
            )
        )
        self.assertAllowed(self.tab("payroll_manager", "Payroll"))
        self.assertAllowed(self.tab("superuser", "Payroll"))

    def test_payroll_tab_refused_to_others(self):
        # The Payroll tab's rule leaves reporting managers out.
        for persona in ("employee", "other_team_manager", "manager_of_one"):
            with self.subTest(persona=persona):
                response = self.tab(persona, "Payroll")
                self.assertDenied(response)
                self.assertNoPay(response)

    def test_payroll_tab_own_route_refused_to_others(self):
        response = self.client_as("employee").get(
            f"/payroll/individual-payslip-tab-list/{self.report.pk}/", **self.HTMX
        )
        self.assertDenied(response)
        self.assertNoPay(response)
        self.assertAllowed(
            self.client_as("report").get(
                f"/payroll/individual-payslip-tab-list/{self.report.pk}/",
                **self.HTMX,
            )
        )

    # History tab: bank details, payslip, contract, work information

    def test_history_tab_own_profile(self):
        for model in (
            "employee.employeebankdetails",
            "payroll.payslip",
            "payroll.contract",
            "employee.employeeworkinformation",
        ):
            with self.subTest(model=model):
                self.assertAllowed(self.tab("report", "History", model=model))

    def test_history_tab_own_profile_shows_salary_changes(self):
        response = self.tab(
            "report", "History", model="employee.employeeworkinformation"
        )
        self.assertAllowed(response)
        self.assertIn(str(SALARY_AFTER), response.content.decode())

    def test_history_tab_hr_with_permission(self):
        for model in (
            "employee.employeebankdetails",
            "payroll.payslip",
            "payroll.contract",
            "employee.employeeworkinformation",
        ):
            with self.subTest(model=model):
                self.assertAllowed(self.tab("hr_manager", "History", model=model))
                self.assertAllowed(self.tab("superuser", "History", model=model))

    def test_history_tab_reporting_manager_sees_work_history_without_salary(self):
        response = self.tab(
            "manager_of_one", "History", model="employee.employeeworkinformation"
        )
        self.assertAllowed(response)
        self.assertNotLeaked(response, str(SALARY_AFTER))

    def test_history_tab_reporting_manager_refused_bank_and_payroll_models(self):
        for model in (
            "employee.employeebankdetails",
            "payroll.payslip",
            "payroll.contract",
        ):
            with self.subTest(model=model):
                response = self.tab("manager_of_one", "History", model=model)
                self.assertDenied(response)
                self.assertNoPay(response)

    def test_history_tab_reporting_manager_search_skips_salary(self):
        hr = self.tab("hr_manager", "History", search="salary")
        self.assertAllowed(hr)
        self.assertIn(str(SALARY_AFTER), hr.content.decode())
        response = self.tab("manager_of_one", "History", search="salary")
        self.assertAllowed(response)
        self.assertNotLeaked(response, str(SALARY_AFTER))

    def test_history_tab_refused_to_unrelated_users(self):
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            for model in (
                "employee.employeebankdetails",
                "payroll.payslip",
                "payroll.contract",
                "employee.employeeworkinformation",
            ):
                with self.subTest(persona=persona, model=model):
                    response = self.tab(persona, "History", model=model)
                    self.assertDenied(response)
                    self.assertNoPay(response)

    # History sidebar (work information) and the generic history route

    def sidebar(self, persona):
        return self.client_as(persona).get(
            f"/employee/employee-history-sidebar/{self.report.pk}/", **self.HTMX
        )

    def test_history_sidebar(self):
        own = self.sidebar("report")
        self.assertAllowed(own)
        self.assertIn(str(SALARY_AFTER), own.content.decode())
        hr = self.sidebar("hr_manager")
        self.assertAllowed(hr)
        self.assertIn(str(SALARY_AFTER), hr.content.decode())
        manager = self.sidebar("manager_of_one")
        self.assertAllowed(manager)
        self.assertNotLeaked(manager, str(SALARY_AFTER))
        for persona in ("employee", "other_team_manager"):
            with self.subTest(persona=persona):
                response = self.sidebar(persona)
                self.assertDenied(response)
                self.assertNotLeaked(response, str(SALARY_AFTER))

    def test_generic_history_bank_details(self):
        url = f"/generic-history/{self.bank.pk}/"
        params = {"model": "employee.EmployeeBankDetails"}

        def get(persona):
            return self.client_as(persona).get(url, params, **self.HTMX)

        for persona in ("report", "hr_manager"):
            with self.subTest(persona=persona):
                response = get(persona)
                self.assertAllowed(response)
                self.assertIn("generic-history-container", response.content.decode())
        for persona in ("manager_of_one", "employee", "other_team_manager"):
            with self.subTest(persona=persona):
                response = get(persona)
                self.assertNotLeaked(response, ACCOUNT, "generic-history-container")

    # A tab whose rule fails closed, and an unknown tab

    def test_unknown_tab_is_404(self):
        response = self.client_as("superuser").get(
            f"/hzp-tab/employeeprofileview-NoSuchTab/{self.report.pk}/", **self.HTMX
        )
        self.assertEqual(response.status_code, 404)

    def test_unknown_employee_is_404(self):
        response = self.client_as("superuser").get(
            "/hzp-tab/employeeprofileview-About/999999/", **self.HTMX
        )
        self.assertEqual(response.status_code, 404)

    # The routes a tab loads its lists from carry the tab's rule too

    def test_tab_sub_routes_follow_the_tab_rule(self):
        routes = (
            "/employee-worktype-tab-list/{pk}/",
            "/shift-request-individual-tab-view/{pk}/",
            "/employee/employee-document-tab-list/{pk}/",
            "/pms/individual-performance-tab-list/{pk}/",
            "/asset/assets-tab-list-view/{pk}/",
            "/attendance/all-attendances-individual-tab/{pk}/",
            "/attendance/attendance-overtime-individual-tab/{pk}/",
            "/payroll/allowance-tab-list/{pk}/",
            "/payroll/individual-payslip-tab-list/{pk}/",
            "/attendance/individual-panalty-list-view/{pk}/",
        )
        for route in routes:
            url = route.format(pk=self.report.pk)
            with self.subTest(url=url):
                self.assertDenied(self.client_as("employee").get(url, **self.HTMX))
                self.assertDenied(
                    self.client_as("other_team_manager").get(url, **self.HTMX)
                )
                self.assertAllowed(self.client_as("report").get(url, **self.HTMX))


class HistoryOwnerHiddenModels(SecurityProofCase):
    """Anonymous feedback history names its author, so the recipient never sees it."""

    def test_owner_gets_no_history_of_anonymous_feedback(self):
        from horilla_views.history_access import history_scope
        from pms.models import AnonymousFeedback

        self.assertIsNone(
            history_scope(self.employee_user, self.employee, AnonymousFeedback)
        )
