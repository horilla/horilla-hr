"""Profile tab history, the sidebar and the salary oracle (H3, EMP-02).

Written against behaviour, not internals, so they hold for whichever implementation
serves the tabs: what a colleague, a reporting manager and HR can read through the
History and Payroll tabs and the history sidebar, and what the salary range filter
reveals, each with a control for the people who are meant to get through. (The
every-registered-tab test lives in test_profile_tabs_access.)
"""

from datetime import date, timedelta

from django.urls import reverse

from employee.models import EmployeeBankDetails, EmployeeWorkInformation
from horilla.testkit.factories import make_payslip
from horilla.tests.security.base import SecurityProofCase

ACCOUNT = "ACCT-WSF-99887766"
PAY = 87531


class HistoryAndPayrollTabTests(SecurityProofCase):
    HISTORY = "/hzp-tab/employeeprofileview-History/{pk}/"
    PAYROLL = "/hzp-tab/employeeprofileview-Payroll/{pk}/"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        EmployeeBankDetails.objects.create(
            employee_id=cls.report,
            bank_name="WsfBank",
            account_number=ACCOUNT,
            branch="B",
            country="C",
            any_other_code1="X",
        )
        today = date.today()
        make_payslip(
            employee=cls.report,
            start_date=today - timedelta(days=30),
            end_date=today,
            gross_pay=PAY,
            net_pay=PAY - 1000,
        )
        # a salary change, so the work-information history has something to hide
        info = EmployeeWorkInformation.objects.get(employee_id=cls.report)
        info.basic_salary = 123456
        info.save()
        info.basic_salary = 654321
        info.save()

    def _history(self, persona, target=None, **params):
        target = target or self.report
        return self.client_as(persona).get(
            self.HISTORY.format(pk=target.pk), params, **self.HTMX
        )

    def test_a_plain_employee_gets_no_history_of_a_colleague(self):
        for model in ("employee.employeebankdetails", "payroll.payslip", ""):
            with self.subTest(model=model):
                response = self._history("employee", model=model)
                self.assertNotLeaked(response, ACCOUNT, "87531", "87,531", "654321")

    def test_a_manager_reads_reports_history_but_not_bank_or_pay(self):
        response = self._history("manager_of_one", model="leave.leaverequest")
        self.assertEqual(response.status_code, 200)
        for model in (
            "employee.employeebankdetails",
            "payroll.payslip",
            "employee.employeeworkinformation",
        ):
            with self.subTest(model=model):
                response = self._history("manager_of_one", model=model)
                self.assertNotLeaked(response, ACCOUNT, "87531", "87,531", "654321")

    def test_a_manager_cannot_search_across_models_for_private_data(self):
        # the search runs over every model the viewer may read, so a private
        # model must not be among them
        # the page echoes the phrase back into the search box, so search for a
        # fragment and look for the whole value
        for fragment, whole in (
            ("ACCT-WSF-9988", ACCOUNT),
            ("WsfBa", "WsfBank"),
            ("6543", "654321"),
            ("8753", "87531"),
        ):
            with self.subTest(fragment=fragment):
                response = self._history("manager_of_one", search=fragment)
                self.assertNotLeaked(response, whole)

    def test_the_search_does_find_it_for_someone_who_may_see_it(self):
        # the control for the test above: the same search is not simply empty
        response = self._history("hr_manager", search="6543")
        self.assertIn("654321", response.content.decode())

    def _real_bank_entry_key(self):
        # a real entry key (the earlier version used an invented one, which proved
        # nothing: an invented key finds nothing for anybody)
        from employee.history import get_employee_model_history

        entries, _status = get_employee_model_history(
            self.report, "employee.employeebankdetails"
        )
        self.assertTrue(entries, "the fixture has no bank history to pick")
        return entries[0]["entry_key"]

    def test_a_manager_cannot_pick_private_entries_by_key(self):
        response = self.client_as("manager_of_one").get(
            self.HISTORY.format(pk=self.report.pk),
            {"view": "selected", "selected": [self._real_bank_entry_key()]},
            **self.HTMX,
        )
        self.assertNotLeaked(response, ACCOUNT)

    def test_the_same_key_works_for_someone_who_may_read_bank_history(self):
        # the control: picking by that key does return the entry for HR
        response = self.client_as("hr_manager").get(
            self.HISTORY.format(pk=self.report.pk),
            {"view": "selected", "selected": [self._real_bank_entry_key()]},
            **self.HTMX,
        )
        self.assertIn(ACCOUNT, response.content.decode())

    def test_hr_with_the_history_permission_sees_work_information(self):
        response = self._history("hr_manager", model="employee.employeeworkinformation")
        self.assertEqual(response.status_code, 200)
        self.assertIn("654321", response.content.decode())

    def test_the_payroll_tab_is_not_served_to_a_colleague(self):
        response = self.client_as("employee").get(
            self.PAYROLL.format(pk=self.report.pk), **self.HTMX
        )
        self.assertNotLeaked(response, "87531", "87,531")
        self.assertDenied(response)

    def test_the_payroll_tab_is_served_to_payroll(self):
        response = self.client_as("payroll_manager").get(
            self.PAYROLL.format(pk=self.report.pk), **self.HTMX
        )
        self.assertEqual(response.status_code, 200)


class HistorySidebarTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        info = EmployeeWorkInformation.objects.get(employee_id=cls.report)
        info.basic_salary = 123456
        info.save()
        info.basic_salary = 654321
        info.save()

    def _sidebar(self, persona, target):
        return self.client_as(persona).get(
            reverse("employee-history-sidebar", kwargs={"pk": target.pk}), **self.HTMX
        )

    def test_a_plain_employee_is_refused(self):
        self.assertDenied(self._sidebar("employee", self.colleague))

    def test_a_manager_gets_the_feed_without_the_salary_changes(self):
        # the report's salary was changed 123456 -> 654321 in the fixture
        response = self._sidebar("manager_of_one", self.report)
        self.assertNotLeaked(response, "654321", "123456")

    def test_hr_does_see_the_salary_changes(self):
        # the control for the test above: the fixture really has them in the feed
        response = self._sidebar("hr_manager", self.report)
        self.assertIn("654321", response.content.decode())

    def test_hr_with_the_history_permission_gets_it(self):
        response = self._sidebar("hr_manager", self.colleague)
        self.assertEqual(response.status_code, 200)


class SalaryOracleTests(SecurityProofCase):
    def _ids(self, persona, **params):
        response = self.client_as(persona).get(
            reverse("employee-widget-filter"), params, **self.HTMX
        )
        return response, (
            set(response.json().get("ids", [])) if response.status_code == 200 else None
        )

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            basic_salary=72000
        )

    def test_a_plain_employee_cannot_use_the_range_as_an_oracle(self):
        response, inside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        # the endpoint must still answer (a crash would also "close" the oracle)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        _r, outside = self._ids(
            "employee",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertEqual(inside, outside)

    def test_other_filters_still_work_for_a_plain_employee(self):
        # removing the salary filters must not break the filter set for everyone else
        response, ids = self._ids("employee", search="Colleague")
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.colleague.pk, ids)

    def test_with_no_request_in_scope_the_salary_filters_do_nothing(self):
        # fail closed: no signed-in user with the permission means no oracle
        from types import SimpleNamespace
        from unittest import mock

        from employee.filters import EmployeeFilter

        def ids(low, high):
            data = {
                "employee_work_info__basic_salary__gte": low,
                "employee_work_info__basic_salary__lt": high,
            }
            with mock.patch(
                "employee.filters._thread_locals", SimpleNamespace(request=None)
            ):
                return set(EmployeeFilter(data=data).qs.values_list("id", flat=True))

        self.assertEqual(ids(70000, 75000), ids(80000, 90000))

    def test_hr_can_still_filter_by_salary(self):
        _r, inside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=70000,
            employee_work_info__basic_salary__lt=75000,
        )
        _r, outside = self._ids(
            "hr_manager",
            employee_work_info__basic_salary__gte=80000,
            employee_work_info__basic_salary__lt=90000,
        )
        self.assertIn(self.colleague.pk, inside)
        self.assertNotIn(self.colleague.pk, outside)
