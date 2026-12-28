"""With "All my companies" selected a permission counts in the company it is held in."""

import json

from django.contrib.auth.models import Permission
from django.urls import reverse

from base.models import Company, CompanyGroupAssignment, Department
from employee.models import Employee, EmployeeBankDetails
from horilla.company_scope import (
    holds_permission_on,
    may_write_company,
    record_company_ids,
    work_where_held,
    writable_company_ids,
)
from horilla.horilla_middlewares import current_company_ids, set_selected_company
from horilla.tests.security.test_release_a_company_roles import BANK, CompanyRoleCase
from horilla_auth.models import HorillaUser

BANK_ALL = ("view_employeebankdetails", *BANK)


class EmployeeRecordTests(CompanyRoleCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_role.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="employee", codename__in=BANK_ALL
            )
        )
        for employee, number in ((cls.colleague, "ACC-A-1"), (cls.other, "ACC-B-1")):
            EmployeeBankDetails.objects.create(
                employee_id=employee, bank_name="Bank", account_number=number
            )

    def reach(self, client, employee):
        """What the edit page shows and changes of this employee."""
        url = reverse("employee-view-update", args=[employee.pk])
        number = EmployeeBankDetails.objects.get(employee_id=employee).account_number
        shown = number.encode() in client.get(url).content
        client.post(
            url,
            {
                "form": "personal",
                "employee_first_name": "Changed",
                "employee_last_name": "Person",
                "email": employee.email,
                "phone": "9999999999",
                "badge_id": employee.badge_id or "X-1",
            },
        )
        name = Employee._base_manager.get(pk=employee.pk).employee_first_name
        return shown, name == "Changed"

    def test_a_role_in_one_company_does_not_open_records_of_another(self):
        for selected in ("all", self.company_b):
            with self.subTest(selected=str(selected)):
                self.assertEqual(
                    self.reach(self.selected(selected), self.other), (False, False)
                )

    def test_control_the_role_works_in_its_own_company(self):
        for selected in ("all", self.company_a):
            with self.subTest(selected=str(selected)):
                self.assertEqual(
                    self.reach(self.selected(selected), self.colleague), (True, True)
                )

    def test_a_page_lists_the_companies_the_permission_is_held_in(self):
        """The view permission is held in both, the bank permission in one."""
        client = self.selected("all")
        page = client.get(reverse("employees-list"), **self.HTMX).content.decode()
        self.assertIn("A-1", page)
        self.assertIn("B-1", page)

    def test_the_bulk_archive_leaves_out_the_other_company(self):
        self.selected("all").post(
            reverse("employee-bulk-archive") + "?is_active=False",
            {
                "ids": json.dumps([self.other.pk, self.colleague.pk]),
                "is_active": "False",
            },
            **self.HTMX,
        )
        self.assertTrue(Employee._base_manager.get(pk=self.other.pk).is_active)

    def test_the_own_record_stays_open_in_the_other_company(self):
        """Somebody who works in B and has a role in A sees the own profile."""
        work = self.adm.employee_work_info
        type(work)._base_manager.filter(pk=work.pk).update(company_id=self.company_b)
        url = reverse("employee-profile", args=[self.adm.pk])
        page = self.selected("all").get(url, **self.HTMX)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "adm@test.horilla")


class ScopeFunctionsTests(CompanyRoleCase):
    def setUp(self):
        self.user = HorillaUser.objects.get(pk=self.adm_user.pk)
        set_selected_company("all")
        self.addCleanup(set_selected_company, None)
        self.addCleanup(current_company_ids.set, None)

    def test_the_permission_is_asked_for_the_company_of_the_record(self):
        change = "employee.change_employee"
        self.assertTrue(self.user.has_perm(change))
        self.assertTrue(holds_permission_on(self.user, change, self.colleague))
        self.assertFalse(holds_permission_on(self.user, change, self.other))
        self.assertTrue(
            holds_permission_on(self.user, "employee.view_employee", self.other)
        )

    def test_the_company_of_a_record_that_is_not_saved_yet(self):
        bank = EmployeeBankDetails(employee_id=self.other, bank_name="x")
        self.assertEqual(record_company_ids(bank), {self.company_b.pk})
        self.assertEqual(record_company_ids(Department(department="x")), set())

    def test_a_page_works_where_its_permission_is_held(self):
        work_where_held(self.user, "employee.change_employee")
        people = set(Employee.objects.values_list("pk", flat=True))
        self.assertIn(self.colleague.pk, people)
        self.assertNotIn(self.other.pk, people)
        self.assertTrue(self.user.has_perm("employee.change_employee"))

    def test_nothing_changes_with_one_company_selected(self):
        set_selected_company(self.company_a.pk)
        work_where_held(self.user, "employee.change_employee")
        self.assertIsNone(current_company_ids.get())

    def test_the_companies_a_person_may_write_for(self):
        third = Company.objects.create(company="Third")
        both = {self.company_a.pk, self.company_b.pk}
        self.assertEqual(writable_company_ids(self.user), both)
        self.assertTrue(may_write_company(self.user, self.company_b))
        self.assertFalse(may_write_company(self.user, third))
        self.assertFalse(may_write_company(self.user, None))
        self.assertTrue(may_write_company(self.super_user, None))
        set_selected_company(self.company_a.pk)
        self.assertFalse(may_write_company(self.user, self.company_b))

    def test_with_one_company_its_hr_writes_for_all_companies(self):
        """An installation of one company works as before."""
        type(self.other.employee_work_info)._base_manager.filter(
            company_id=self.company_b
        ).update(company_id=None)
        CompanyGroupAssignment.objects.filter(company=self.company_b).delete()
        Company.objects.exclude(pk=self.company_a.pk).delete()
        self.assertEqual(Company.objects.count(), 1)
        for selected in ("all", self.company_a.pk):
            set_selected_company(selected)
            self.assertTrue(may_write_company(self.user, None))
