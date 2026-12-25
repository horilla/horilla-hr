"""A role counts in the company it was given for, also with several companies selected."""

import io
import json
from types import SimpleNamespace

import pandas as pd
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from base.forms import find_reset_user
from base.models import CompanyGroupAssignment
from employee.cbv.accessibility import allocation_edit_accessibility
from employee.methods.methods import bulk_create_user_import
from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.horilla_middlewares import set_selected_company
from horilla.login_address import may_change_login_address
from horilla.privilege import can_modify_employee_account, holds_permission_over
from horilla.testkit import make_employee, make_user
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser
from master_import.models import ImportJob
from offboarding.models import Offboarding, OffboardingEmployee, OffboardingStage

HR = (
    "view_employee",
    "add_employee",
    "change_employee",
    "delete_employee",
    "add_employeeworkinformation",
    "change_employeeworkinformation",
)
BANK = ("add_employeebankdetails", "change_employeebankdetails")


def workbook(row):
    buffer = io.BytesIO()
    pd.DataFrame([row]).to_excel(buffer, index=False)
    return SimpleUploadedFile("people.xlsx", buffer.getvalue())


class CompanyRoleCase(SecurityProofCase):
    """``adm`` has the HR role in company A and may only look in company B."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr_role = cls.role("hr role", *HR)
        cls.view_role = cls.role("view role", "view_employee")
        cls.adm_user = make_user("adm", password=PASSWORD)
        cls.adm = make_employee(
            company=cls.company_a,
            email="adm@test.horilla",
            first_name="Adm",
            user=cls.adm_user,
        )
        cls.users["adm"] = cls.adm_user
        cls.assign(cls.company_a, cls.hr_role)
        cls.assign(cls.company_b, cls.view_role)
        for badge, employee in (("A-1", cls.colleague), ("B-1", cls.other)):
            Employee._base_manager.filter(pk=employee.pk).update(badge_id=badge)

    @staticmethod
    def role(name, *codenames):
        group = Group.objects.create(name=name)
        group.permissions.add(
            *Permission.objects.filter(
                content_type__app_label="employee", codename__in=codenames
            )
        )
        return group

    @classmethod
    def assign(cls, company, group):
        CompanyGroupAssignment.objects.filter(
            user=cls.adm_user, company=company
        ).delete()
        CompanyGroupAssignment.objects.create(
            user=cls.adm_user, company=company, group=group
        )

    def selected(self, company, persona="adm"):
        client = self.client_as(persona)
        client.get("/")
        session = client.session
        session["selected_company"] = str(getattr(company, "pk", company))
        session.save()
        return client

    def account(self, employee):
        return HorillaUser.objects.get(pk=employee.employee_user_id_id)


class AccountRoutesTests(CompanyRoleCase):
    def changed(self, client, employee):
        """The routes that changed the account or archived the employee."""
        account = self.account(employee)

        def state():
            now = self.account(employee)
            active = Employee._base_manager.get(pk=employee.pk).is_active
            return now.email, now.password, now.is_active, active

        routes = {
            "login address": (
                "employee-view-update",
                {"form": "login", "login_address": "new@x.test"},
            ),
            "reset": ("employee-reset-password-admin", {}),
            "block": ("employee-account-block-unblock", {}),
            "archive": ("employee-archive", {}),
        }
        found = []
        for name, (route, data) in routes.items():
            before = state()
            client.post(reverse(route, args=[employee.pk]), data, **self.HTMX)
            if state() != before:
                found.append(name)
            HorillaUser.objects.filter(pk=account.pk).update(
                email=account.email, password=account.password, is_active=True
            )
            Employee._base_manager.filter(pk=employee.pk).update(is_active=True)
        return found

    def test_a_role_in_one_company_does_not_reach_accounts_of_another(self):
        self.assertEqual(self.changed(self.selected("all"), self.other), [])

    def test_control_the_role_reaches_its_own_company(self):
        every = ["login address", "reset", "block", "archive"]
        for company in (self.company_a, "all"):
            with self.subTest(selected=str(company)):
                client = self.selected(company)
                self.assertEqual(self.changed(client, self.colleague), every)

    def test_control_the_role_in_both_companies_reaches_both(self):
        self.assign(self.company_b, self.hr_role)
        self.assertEqual(len(self.changed(self.selected("all"), self.other)), 4)

    def test_the_rule_itself(self):
        def may(employee):
            return can_modify_employee_account(
                HorillaUser.objects.get(pk=self.adm_user.pk),
                Employee._base_manager.get(pk=employee.pk),
                "employee.change_employee",
            )

        self.assertTrue(may(self.colleague))
        self.assertFalse(may(self.other))
        # Somebody without a company can be managed by any administrator
        EmployeeWorkInformation._base_manager.filter(employee_id=self.other).update(
            company_id=None
        )
        self.assertTrue(may(self.other))

    def test_somebody_without_a_login_account_counts_too(self):
        for employee in (self.other, self.colleague):
            Employee._base_manager.filter(pk=employee.pk).update(employee_user_id=None)
        client = self.selected("all")
        for employee, active in ((self.other, True), (self.colleague, False)):
            with self.subTest(employee=str(employee)):
                client.post(
                    reverse("employee-bulk-archive") + "?is_active=False",
                    {"ids": json.dumps([employee.pk]), "is_active": "False"},
                    **self.HTMX,
                )
                now = Employee._base_manager.get(pk=employee.pk)
                self.assertEqual(now.is_active, active)

    def test_an_account_without_an_employee_is_for_superusers(self):
        account = HorillaUser.objects.create_user("bare", "bare@test.horilla", PASSWORD)
        permission = "employee.change_employee"
        self.assertFalse(holds_permission_over(self.hr_user, permission, None))
        self.assertFalse(may_change_login_address(self.hr_user, account))
        self.assertTrue(may_change_login_address(self.super_user, account))
        self.assertTrue(may_change_login_address(account, account))

    def test_the_allocation_forms_use_the_company_of_the_person(self):
        self.hr_role.permissions.add(
            Permission.objects.get(
                content_type__app_label="recruitment", codename="view_recruitment"
            )
        )
        request = SimpleNamespace(user=HorillaUser.objects.get(pk=self.adm_user.pk))
        set_selected_company("all")
        self.addCleanup(set_selected_company, None)
        self.assertFalse(allocation_edit_accessibility(request, self.other))
        self.assertTrue(allocation_edit_accessibility(request, self.colleague))


class LeaverStageTests(CompanyRoleCase):
    """A leaver moved to a normal stage gets the login back."""

    def setUp(self):
        self.process = Offboarding.objects.create(
            title="Exit", description="x", company_id=self.company_a
        )
        self.normal = OffboardingStage.objects.create(
            title="Handover", type="handover", offboarding_id=self.process
        )
        self.archived = OffboardingStage.objects.create(
            title="Gone", type="archived", offboarding_id=self.process
        )

    def restored(self, client, employee, stage):
        leaver = OffboardingEmployee.objects.create(
            employee_id=employee, stage_id=stage
        )
        Employee._base_manager.filter(pk=employee.pk).update(is_active=False)
        HorillaUser.objects.filter(pk=employee.employee_user_id_id).update(
            is_active=False
        )
        client.post(
            reverse("offboarding-change-stage"),
            {"employee_ids": leaver.pk, "stage_id": self.normal.pk},
            **self.HTMX,
        )
        OffboardingEmployee.objects.filter(pk=leaver.pk).delete()
        return self.account(employee).is_active

    def test_a_stronger_account_stays_closed(self):
        self.hr_role.permissions.add(
            *Permission.objects.filter(content_type__app_label="offboarding")
        )
        client = self.selected(self.company_a)
        self.assertFalse(self.restored(client, self.superuser, self.archived))
        self.assertTrue(self.restored(client, self.colleague, self.archived))

    def test_a_manager_of_the_process_opens_no_login(self):
        """Also of somebody who was archived elsewhere, whatever their stage is."""
        self.process.managers.add(self.employee)
        client = self.selected(self.company_a, "employee")
        other_stage = OffboardingStage.objects.create(
            title="Talk", type="interview", offboarding_id=self.process
        )
        self.assertFalse(self.restored(client, self.colleague, other_stage))


class ImportCompanyTests(CompanyRoleCase):
    def wizard(self, client, row, mode="update"):
        """Run a sheet through the wizard. The job, or None when it was refused."""
        before = set(ImportJob.objects.values_list("pk", flat=True))
        client.post(
            reverse("master-import-upload"),
            {"dataset": "employees", "mode": mode, "file": workbook(row)},
        )
        job = ImportJob.objects.exclude(pk__in=before).first()
        if job is None:
            return None
        self.finish(client, job, row)
        return job

    def finish(self, client, job, row):
        mapping = {f"map__{key}": key for key in row}
        client.post(
            reverse("master-import-map", args=[job.pk]),
            {**mapping, "match": "Badge ID"},
        )
        checked = client.post(reverse("master-import-check", args=[job.pk]))
        client.post(reverse("master-import-run", args=[job.pk]))
        job.refresh_from_db()
        return checked

    def test_an_update_needs_one_selected_company(self):
        row = {"Badge ID": "B-1", "Email": "new@x.test"}
        self.assertIsNone(self.wizard(self.selected("all"), row))
        self.assertEqual(
            self.account(self.other).email, "other_company_employee@test.horilla"
        )

    def test_a_job_started_in_one_company_does_not_run_for_all(self):
        client = self.selected(self.company_a)
        row = {"Badge ID": "B-1", "Email": "new@x.test"}
        job = self.wizard(client, row)
        self.assertEqual(
            self.account(self.other).email, "other_company_employee@test.horilla"
        )
        ImportJob.objects.filter(pk=job.pk).update(status=ImportJob.UPLOADED)
        job.refresh_from_db()
        response = self.finish(self.selected("all"), job, row)
        self.assertRedirects(
            response, reverse("master-import"), fetch_redirect_response=False
        )
        self.assertEqual(
            self.account(self.other).email, "other_company_employee@test.horilla"
        )

    def test_bank_rights_of_one_company_do_not_count_in_another(self):
        self.assign(self.company_a, self.role("hr and bank", *HR, *BANK))
        self.assign(self.company_b, self.hr_role)
        EmployeeBankDetails.objects.create(
            employee_id=self.other, bank_name="Old Bank", account_number="OLD111"
        )
        row = {"Badge ID": "B-1", "Account Number": "NEW999"}
        for company in ("all", self.company_b):
            with self.subTest(selected=str(company)):
                self.wizard(self.selected(company), row)
                bank = EmployeeBankDetails.objects.get(employee_id=self.other)
                self.assertEqual(bank.account_number, "OLD111")

    def test_nobody_is_created_with_all_companies_selected(self):
        row = {
            "Badge ID": "N-1",
            "First Name": "New",
            "Email": "new@x.test",
            "Company": self.company_b.company,
        }
        self.assertIsNone(self.wizard(self.selected("all"), row, "create"))
        self.selected("all").post(
            reverse("work-info-import"), {"file": workbook(row)}, **self.HTMX
        )
        self.assertFalse(Employee._base_manager.filter(badge_id="N-1").exists())

    def test_the_page_says_what_to_do(self):
        text = "Select one company at the top of the page before you import."
        page = reverse("master-import") + "?dataset=employees"
        self.assertContains(self.selected("all").get(page), text)
        self.assertNotContains(self.selected(self.company_a).get(page), text)
        answer = self.selected("all").post(
            reverse("work-info-import"),
            {"file": workbook({"Badge ID": "N-1"})},
            **self.HTMX,
        )
        self.assertContains(answer, text)

    def test_control_one_selected_company_imports(self):
        row = {"Badge ID": "A-1", "Email": "new@x.test"}
        self.wizard(self.selected(self.company_a), row)
        self.assertEqual(self.account(self.colleague).email, "new@x.test")

    def test_control_a_superuser_imports_for_all_companies(self):
        row = {"Badge ID": "B-1", "Email": "new@x.test"}
        self.wizard(self.selected("all", "superuser"), row)
        self.assertEqual(self.account(self.other).email, "new@x.test")

    @override_settings(COMPANY_SCOPED_PERMISSIONS=False)
    def test_control_without_company_roles_nothing_has_to_be_selected(self):
        self.adm_user.groups.add(self.hr_role)
        row = {"Badge ID": "B-1", "Email": "new@x.test"}
        self.assertIsNotNone(self.wizard(self.selected("all"), row))


class ImportedUsernameTests(CompanyRoleCase):
    HEADERS = (
        "Badge ID,First Name,Last Name,Phone,Email,Gender,Department,Job Position,"
        "Job Role,Work Type,Shift,Employee Type,Reporting Manager,Company,Location,"
        "Date Joining,Contract End Date,Basic Salary,Salary Hour"
    ).split(",")

    def send(self, username):
        self.hr_role.permissions.add(
            Permission.objects.get(
                content_type__app_label="horilla_auth", codename="add_horillauser"
            )
        )
        row = {
            **dict.fromkeys(self.HEADERS),
            "Badge ID": "OLD-1",
            "First Name": "Olga",
            "Email": "olga@test.horilla",
            "Company": self.company_a.company,
            "Username": username,
        }
        self.selected(self.company_a).post(
            reverse("work-info-import"), {"file": workbook(row)}, **self.HTMX
        )
        return Employee._base_manager.filter(badge_id="OLD-1").first()

    def test_a_new_person_does_not_get_an_existing_account(self):
        HorillaUser.objects.create_superuser("root", "root@test.horilla", PASSWORD)
        HorillaUser.objects.create_user("1234", "number@test.horilla", PASSWORD)
        for username in ("root", 1234, "Colleague@Test.Horilla"):
            with self.subTest(username=username):
                self.assertIsNone(self.send(username))

    def test_control_a_free_username_is_used(self):
        self.assertEqual(self.send("olga").employee_user_id.username, "olga")

    def test_the_accounts_are_checked_again_when_they_are_made(self):
        row = {"Username": "employee", "Email": "olga@test.horilla", "Phone": "1"}
        with self.assertRaises(ValidationError):
            bulk_create_user_import([row])


class UsernameAndAddressTests(CompanyRoleCase):
    def rename(self, username):
        self.selected(self.company_a, "employee").post(
            reverse("change-username"),
            {"old_username": "employee", "username": username, "password": PASSWORD},
        )
        return HorillaUser.objects.get(pk=self.employee_user.pk).username

    def test_a_username_cannot_be_the_login_address_of_somebody_else(self):
        for address in ("colleague@test.horilla", "Colleague@Test.Horilla"):
            with self.subTest(address=address):
                self.assertEqual(self.rename(address), "employee")
                self.assertEqual(find_reset_user(address), self.colleague_user)

    def test_control_the_own_address_may_be_the_username(self):
        own = HorillaUser.objects.get(pk=self.employee_user.pk).email
        self.assertEqual(self.rename(own), own)

    def work_email(self, client, address):
        info = EmployeeWorkInformation._base_manager.get(employee_id=self.colleague)
        client.post(
            reverse("employee-view-update", args=[self.colleague.pk]),
            {
                "form": "work",
                "email": address,
                "company_id": info.company_id_id,
                "basic_salary": 0,
                "salary_hour": 0,
            },
        )
        info.refresh_from_db()
        self.assertEqual(info.email, address)
        return self.account(self.colleague).email

    def test_the_first_work_email_becomes_the_login_address(self):
        client = self.selected(self.company_a)
        self.assertEqual(self.work_email(client, "c@work.test"), "c@work.test")

    def test_the_first_work_email_leaves_a_login_address_of_its_own(self):
        HorillaUser.objects.filter(pk=self.colleague_user.pk).update(email="own@x.test")
        client = self.selected(self.company_a)
        self.assertEqual(self.work_email(client, "c@work.test"), "own@x.test")

    def test_the_first_work_email_entered_by_a_manager_does_not_move_it(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            reporting_manager_id=self.employee
        )
        before = self.account(self.colleague).email
        client = self.selected(self.company_a, "employee")
        self.assertEqual(self.work_email(client, "c@work.test"), before)
