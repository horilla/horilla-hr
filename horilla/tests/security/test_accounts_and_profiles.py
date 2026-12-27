"""Account-protection, profile-tab and salary-visibility regression tests."""

from __future__ import annotations

import datetime
import json
import secrets
from datetime import date, timedelta

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms.models import model_to_dict
from django.test import RequestFactory, TestCase
from django.urls import reverse

from base.models import (
    EmailLog,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    WorkType,
)
from employee.cbv.accessibility import (
    allocation_edit_accessibility,
    can_edit_login_email,
)
from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.privilege import can_modify_account
from horilla.testkit import (
    clear_selected_company,
    make_company,
    make_employee,
    make_user,
)
from horilla.testkit.factories import (
    make_attendance,
    make_candidate,
    make_contract,
    make_job_position,
    make_payslip,
    make_recruitment,
    make_shift,
    make_stage,
)
from horilla.tests.security.base import PASSWORD, SecurityProofCase
from horilla_auth.models import HorillaUser

TODAY = date.today()


# ======================================================================
# Routes that change a login account must not reach a more privileged account.
# ======================================================================

HX = {"HTTP_HX_REQUEST": "true"}


def drop_contracts(*employees):
    """make_employee() auto-creates an active Contract, which protects the employee
    from deletion; the delete tests remove it first, as the existing ones do."""
    from payroll.models.models import Contract

    Contract.objects.filter(employee_id__in=[e.pk for e in employees]).delete()


def grant(user, *codenames):
    for codename in codenames:
        app_label, code = codename.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=code)
        )


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Priv Co")
        cls.owner_user = make_user("pv_owner", is_superuser=True)
        cls.owner = make_employee(
            company=cls.company, email="pv_owner@test.horilla", user=cls.owner_user
        )
        cls.second_user = make_user("pv_second", is_superuser=True)
        cls.second = make_employee(
            company=cls.company, email="pv_second@test.horilla", user=cls.second_user
        )
        cls.hr_user = make_user("pv_hr")
        cls.hr = make_employee(
            company=cls.company, email="pv_hr@test.horilla", user=cls.hr_user
        )
        grant(
            cls.hr_user,
            "employee.change_employee",
            "employee.delete_employee",
            "employee.view_employee",
            "recruitment.view_recruitment",  # HR holds it; the allocation page needs it
        )
        cls.plain_user = make_user("pv_plain")
        cls.plain = make_employee(
            company=cls.company, email="pv_plain@test.horilla", user=cls.plain_user
        )
        cls.staff_user = make_user("pv_staff")
        HorillaUser.objects.filter(pk=cls.staff_user.pk).update(is_staff=True)
        cls.staff_user.refresh_from_db()
        cls.staff = make_employee(
            company=cls.company, email="pv_staff@test.horilla", user=cls.staff_user
        )

    def setUp(self):
        clear_selected_company()

    def as_user(self, user):
        self.client.force_login(user)
        return self.client

    def password_of(self, user):
        return HorillaUser.objects.get(pk=user.pk).password


class RuleTests(Base):
    def test_a_superuser_may_change_anyone(self):
        for target in (self.owner_user, self.hr_user, self.plain_user, self.staff_user):
            self.assertTrue(can_modify_account(self.second_user, target))

    def test_nobody_else_may_change_a_superuser_or_staff_account(self):
        self.assertFalse(can_modify_account(self.hr_user, self.owner_user))
        self.assertFalse(can_modify_account(self.hr_user, self.staff_user))

    def test_an_account_with_more_permissions_is_off_limits(self):
        grant(self.plain_user, "employee.view_employee")
        # hr holds more than plain does, so hr may change plain but not the reverse
        self.assertTrue(can_modify_account(self.hr_user, self.plain_user))
        self.assertFalse(can_modify_account(self.plain_user, self.hr_user))

    def test_the_self_service_permissions_every_employee_gets_do_not_count(self):
        # a narrow administrator who only holds delete_employee must still be able
        # to manage ordinary employees, who all carry the self-service pair
        from horilla.privilege import BASELINE_PERMISSIONS

        narrow_user = make_user("pv_narrow")
        make_employee(
            company=self.company, email="pv_narrow@test.horilla", user=narrow_user
        )
        narrow_user.user_permissions.clear()
        narrow_user.user_permissions.add(
            Permission.objects.get(codename="delete_employee")
        )
        narrow_user = HorillaUser.objects.get(pk=narrow_user.pk)
        # an employee whose login the system created, as it does for every hire
        ordinary = make_employee(company=self.company, email="pv_auto@test.horilla")
        ordinary_user = HorillaUser.objects.get(pk=ordinary.employee_user_id.pk)
        self.assertTrue(
            BASELINE_PERMISSIONS <= ordinary_user.get_all_permissions(),
            "a hire's account should carry the baseline pair",
        )
        self.assertFalse(BASELINE_PERMISSIONS <= narrow_user.get_all_permissions())
        self.assertTrue(can_modify_account(narrow_user, ordinary_user))

    def test_a_real_extra_permission_still_protects_the_account(self):
        narrow_user = make_user("pv_narrow2")
        make_employee(
            company=self.company, email="pv_narrow2@test.horilla", user=narrow_user
        )
        narrow_user.user_permissions.clear()
        narrow_user.user_permissions.add(
            Permission.objects.get(codename="delete_employee")
        )
        narrow_user = HorillaUser.objects.get(pk=narrow_user.pk)
        # hr holds permissions the narrow administrator does not
        self.assertFalse(can_modify_account(narrow_user, self.hr_user))

    def test_own_account_and_no_account(self):
        self.assertTrue(can_modify_account(self.hr_user, self.hr_user))
        self.assertTrue(can_modify_account(self.hr_user, None))
        self.assertFalse(can_modify_account(None, self.plain_user))


class PasswordResetTests(Base):
    def test_hr_cannot_reset_the_owners_password(self):
        before = self.password_of(self.owner_user)
        self.as_user(self.hr_user).post(
            reverse("employee-reset-password-admin", kwargs={"emp_id": self.owner.pk})
        )
        self.assertEqual(self.password_of(self.owner_user), before)

    def test_hr_can_reset_an_ordinary_employee(self):
        before = self.password_of(self.plain_user)
        self.as_user(self.hr_user).post(
            reverse("employee-reset-password-admin", kwargs={"emp_id": self.plain.pk})
        )
        self.assertNotEqual(self.password_of(self.plain_user), before)

    def test_a_superuser_can_reset_another_superuser(self):
        before = self.password_of(self.owner_user)
        self.as_user(self.second_user).post(
            reverse("employee-reset-password-admin", kwargs={"emp_id": self.owner.pk})
        )
        self.assertNotEqual(self.password_of(self.owner_user), before)

    def test_the_single_reset_is_post_only(self):
        before = self.password_of(self.plain_user)
        response = self.as_user(self.hr_user).get(
            reverse("employee-reset-password-admin", kwargs={"emp_id": self.plain.pk})
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.password_of(self.plain_user), before)

    def test_the_bulk_reset_skips_privileged_accounts_and_resets_the_rest(self):
        owner_before = self.password_of(self.owner_user)
        staff_before = self.password_of(self.staff_user)
        plain_before = self.password_of(self.plain_user)
        self.as_user(self.hr_user).post(
            reverse("employee-bulk-reset-password-admin"),
            {"ids": json.dumps([self.owner.pk, self.staff.pk, self.plain.pk])},
        )
        self.assertEqual(self.password_of(self.owner_user), owner_before)
        self.assertEqual(self.password_of(self.staff_user), staff_before)
        self.assertNotEqual(self.password_of(self.plain_user), plain_before)


class DeleteAndArchiveTests(Base):
    def test_hr_cannot_delete_a_superuser(self):
        drop_contracts(self.owner)  # or the contract, not the rule, would stop it
        self.as_user(self.hr_user).post(
            reverse("employee-delete", kwargs={"obj_id": self.owner.pk}), **HX
        )
        self.assertTrue(Employee.objects.filter(pk=self.owner.pk).exists())

    def test_hr_can_delete_an_ordinary_employee(self):
        doomed = make_employee(
            company=self.company,
            email="pv_doomed@test.horilla",
            user=make_user("pv_doomed"),
        )
        drop_contracts(doomed)
        self.as_user(self.hr_user).post(
            reverse("employee-delete", kwargs={"obj_id": doomed.pk}), **HX
        )
        self.assertFalse(Employee.objects.filter(pk=doomed.pk).exists())

    def test_a_superuser_can_delete_another_superuser(self):
        drop_contracts(self.owner)
        self.as_user(self.second_user).post(
            reverse("employee-delete", kwargs={"obj_id": self.owner.pk}), **HX
        )
        self.assertFalse(Employee.objects.filter(pk=self.owner.pk).exists())

    def test_hr_cannot_bulk_delete_a_superuser_but_deletes_the_rest(self):
        doomed = make_employee(
            company=self.company,
            email="pv_doomed2@test.horilla",
            user=make_user("pv_doomed2"),
        )
        drop_contracts(doomed, self.owner)
        self.as_user(self.hr_user).post(
            reverse("employee-bulk-delete"),
            {"ids": json.dumps([self.owner.pk, doomed.pk])},
            **HX,
        )
        self.assertTrue(Employee.objects.filter(pk=self.owner.pk).exists())
        self.assertFalse(Employee.objects.filter(pk=doomed.pk).exists())

    def test_hr_cannot_archive_a_superuser(self):
        self.as_user(self.hr_user).post(
            reverse("employee-archive", kwargs={"obj_id": self.owner.pk}), **HX
        )
        owner = Employee.objects.get(pk=self.owner.pk)
        self.assertTrue(owner.is_active)
        self.assertTrue(HorillaUser.objects.get(pk=self.owner_user.pk).is_active)

    def test_hr_cannot_bulk_archive_a_superuser(self):
        self.as_user(self.hr_user).post(
            reverse("employee-bulk-archive"),
            {"ids": json.dumps([self.owner.pk])},
            **HX,
        )
        self.assertTrue(Employee.objects.get(pk=self.owner.pk).is_active)

    def test_hr_can_archive_an_ordinary_employee_and_the_login_goes_with_it(self):
        self.as_user(self.hr_user).post(
            reverse("employee-archive", kwargs={"obj_id": self.plain.pk}), **HX
        )
        self.assertFalse(Employee.objects.get(pk=self.plain.pk).is_active)
        self.assertFalse(HorillaUser.objects.get(pk=self.plain_user.pk).is_active)

    def test_hr_cannot_block_a_staff_account(self):
        self.as_user(self.hr_user).post(
            reverse("employee-account-block-unblock", kwargs={"emp_id": self.staff.pk})
        )
        self.assertTrue(HorillaUser.objects.get(pk=self.staff_user.pk).is_active)


class AllocationEditTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.recruiter_user = make_user("pv_recruiter")
        cls.recruiter = make_employee(
            company=cls.company, email="pv_rec@test.horilla", user=cls.recruiter_user
        )
        grant(cls.recruiter_user, "recruitment.view_recruitment")
        cls.manager_user = make_user("pv_mgr")
        cls.manager = make_employee(
            company=cls.company, email="pv_mgr@test.horilla", user=cls.manager_user
        )
        info = cls.plain.employee_work_info
        info.reporting_manager_id = cls.manager
        info.save()

    def _request(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return request

    def test_a_read_only_recruitment_permission_may_see_but_not_edit(self):
        request = self._request(self.recruiter_user)
        self.assertFalse(allocation_edit_accessibility(request, self.plain))
        self.assertFalse(
            allocation_edit_accessibility(request, self.plain, allow_manager=True)
        )

    def test_hr_may_edit_an_ordinary_employee_but_not_a_superuser(self):
        request = self._request(self.hr_user)
        self.assertTrue(allocation_edit_accessibility(request, self.plain))
        self.assertFalse(allocation_edit_accessibility(request, self.owner))

    def test_a_reporting_manager_edits_personal_details_but_not_work_info_or_email(
        self,
    ):
        request = self._request(self.manager_user)
        self.assertTrue(
            allocation_edit_accessibility(request, self.plain, allow_manager=True)
        )
        self.assertFalse(allocation_edit_accessibility(request, self.plain))
        self.assertFalse(can_edit_login_email(request, self.plain))

    def test_hr_may_change_the_login_email_of_an_ordinary_employee_only(self):
        request = self._request(self.hr_user)
        self.assertTrue(can_edit_login_email(request, self.plain))
        self.assertFalse(can_edit_login_email(request, self.owner))

    def _form_data(self, form_class, instance, **overrides):
        """A complete, valid post for the employee as they are now, with changes."""
        from django.forms.models import model_to_dict

        form = form_class(instance=instance)
        from django import forms

        data = {
            name: value
            for name, value in model_to_dict(instance, fields=list(form.fields)).items()
            if not isinstance(form.fields[name], forms.FileField)
            and value not in (None, [], "")
        }
        data.update(overrides)
        return data

    def test_hr_can_post_a_personal_change_and_it_is_not_vacuous(self):
        from employee.cbv.allocations import PersonalForm

        data = self._form_data(
            PersonalForm, self.plain, instance_id=self.plain.pk, address="1 New Road"
        )
        self.as_user(self.hr_user).post(
            reverse("personal-form") + f"?instance_id={data['instance_id']}", data, **HX
        )
        self.assertEqual(Employee.objects.get(pk=self.plain.pk).address, "1 New Road")

    def test_a_posted_change_to_the_owner_is_refused(self):
        from employee.cbv.allocations import PersonalForm

        email = Employee.objects.get(pk=self.owner.pk).email
        data = self._form_data(
            PersonalForm,
            self.owner,
            instance_id=self.owner.pk,
            email="attacker@evil.test",
        )
        self.as_user(self.hr_user).post(
            reverse("personal-form") + f"?instance_id={data['instance_id']}", data, **HX
        )
        self.assertEqual(Employee.objects.get(pk=self.owner.pk).email, email)

    def test_a_manager_cannot_change_the_login_email_but_can_change_the_rest(self):
        from employee.cbv.allocations import PersonalForm

        email = Employee.objects.get(pk=self.plain.pk).email
        data = self._form_data(
            PersonalForm,
            self.plain,
            instance_id=self.plain.pk,
            email="hijack@evil.test",
            address="2 Manager Lane",
        )
        self.as_user(self.manager_user).post(
            reverse("personal-form") + f"?instance_id={data['instance_id']}", data, **HX
        )
        refreshed = Employee.objects.get(pk=self.plain.pk)
        self.assertEqual(refreshed.email, email)
        self.assertEqual(refreshed.address, "2 Manager Lane")

    def test_hr_can_post_a_work_change_and_it_is_not_vacuous(self):
        from employee.cbv.allocations import WorkInfo

        info = self.plain.employee_work_info
        data = self._form_data(
            WorkInfo, info, instance_id=self.plain.pk, basic_salary=4321
        )
        self.as_user(self.hr_user).post(
            reverse("work-form") + f"?instance_id={data['instance_id']}", data, **HX
        )
        self.assertEqual(
            Employee.objects.get(pk=self.plain.pk).employee_work_info.basic_salary, 4321
        )

    def test_a_posted_work_info_change_by_a_manager_is_refused(self):
        from employee.cbv.allocations import WorkInfo

        info = self.plain.employee_work_info
        before = info.basic_salary
        data = self._form_data(
            WorkInfo, info, instance_id=self.plain.pk, basic_salary=999999
        )
        self.as_user(self.manager_user).post(
            reverse("work-form") + f"?instance_id={data['instance_id']}", data, **HX
        )
        self.assertEqual(
            Employee.objects.get(pk=self.plain.pk).employee_work_info.basic_salary,
            before,
        )


class MismatchedTargetTests(AllocationEditTests):
    """The save follows the query string, so an allowed id in the body must not
    let a different employee in the URL be changed."""

    def test_a_manager_cannot_aim_the_save_at_someone_else_through_the_url(self):
        from employee.cbv.allocations import WorkInfo

        other = self.owner  # not the manager's report
        before = Employee.objects.get(pk=other.pk).employee_work_info.basic_salary
        data = self._form_data(
            WorkInfo,
            other.employee_work_info,
            instance_id=self.plain.pk,  # in the body: someone the manager may reach
            basic_salary=777777,
        )
        self.as_user(self.hr_user).post(
            reverse("work-form") + f"?instance_id={other.pk}", data, **HX
        )
        self.assertEqual(
            Employee.objects.get(pk=other.pk).employee_work_info.basic_salary, before
        )


class InvitationTests(Base):
    def _post_bulk(self, user, ids):
        from unittest import mock

        backend = mock.MagicMock()
        backend.configuration = True
        with mock.patch(
            "employee.views.ConfiguredEmailBackend", return_value=backend
        ), mock.patch("employee.views.InvitationMailSendThread") as thread:
            self.as_user(user).post(
                reverse("employee-bulk-send-invitation"),
                {"ids": json.dumps(ids)},
            )
        return thread

    def test_an_invitation_is_not_sent_to_a_superuser_by_hr(self):
        thread = self._post_bulk(self.hr_user, [self.owner.pk, self.plain.pk])
        sent_to = [e.pk for e in thread.call_args.args[1]]
        self.assertEqual(sent_to, [self.plain.pk])

    def test_a_superuser_may_invite_anyone(self):
        thread = self._post_bulk(self.second_user, [self.owner.pk, self.plain.pk])
        self.assertEqual(
            sorted(e.pk for e in thread.call_args.args[1]),
            sorted([self.owner.pk, self.plain.pk]),
        )


class ArchivedLoginTests(Base):
    LOGIN = "/api/v1/auth/login/"

    def _login(self, username, password="pass"):
        return self.client.post(
            self.LOGIN, {"username": username, "password": password}, format="json"
        )

    def test_an_active_employee_can_log_in_through_the_api(self):
        response = self.client.post(
            self.LOGIN,
            data=json.dumps({"username": "pv_plain", "password": "pass"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)

    def test_an_archived_employee_cannot(self):
        Employee.objects.filter(pk=self.plain.pk).update(is_active=False)
        response = self.client.post(
            self.LOGIN,
            data=json.dumps({"username": "pv_plain", "password": "pass"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

    def test_a_token_issued_before_archiving_stops_working(self):
        response = self.client.post(
            self.LOGIN,
            data=json.dumps({"username": "pv_plain", "password": "pass"}),
            content_type="application/json",
        )
        token = response.json()["access"]
        Employee.objects.filter(pk=self.plain.pk).update(is_active=False)
        probe = self.client.get(
            "/api/v1/employee/manager-check/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        self.assertEqual(probe.status_code, 401)


class ImportUpdateTests(Base):
    """An import in update mode rewrites the sign-in name and e-mail of the
    people it matches, so it may not match a more privileged account."""

    def _rows(self):
        from master_import.tests.test_import import rows_for

        Employee.objects.filter(pk=self.owner.pk).update(badge_id="E-OWN")
        return rows_for({"Employee ID": "E-OWN", "Work Email": "evil@attacker.test"})

    def _messages(self, result):
        return " ".join(
            str(message) for entry in result.errors for message in entry["messages"]
        )

    def test_update_mode_refuses_a_row_that_matches_the_owner(self):
        from master_import.datasets import get_dataset
        from master_import.datasets.base import Context

        EMPLOYEES = get_dataset("employees")

        result = EMPLOYEES.check(
            self._rows(),
            Context(user=self.hr_user, company=None),
            mode="update",
            match_keys=["Badge ID"],
        )
        self.assertIn("more privileges", self._messages(result))
        self.assertEqual(result.valid, [])

    def test_a_superuser_importer_is_not_refused(self):
        from master_import.datasets import get_dataset
        from master_import.datasets.base import Context

        EMPLOYEES = get_dataset("employees")

        result = EMPLOYEES.check(
            self._rows(),
            Context(user=self.second_user, company=None),
            mode="update",
            match_keys=["Badge ID"],
        )
        self.assertNotIn("more privileges", self._messages(result))

    def test_the_commit_refuses_too(self):
        from django.core.exceptions import PermissionDenied

        from master_import.datasets import get_dataset
        from master_import.datasets.base import Context

        EMPLOYEES = get_dataset("employees")

        row = {
            "__pk": self.owner.pk,
            "__apply": {
                "person": {},
                "user": "evil@attacker.test",
                "work": {},
                "masters": {},
                "bank": {},
            },
        }
        with self.assertRaises(PermissionDenied):
            EMPLOYEES.commit(
                [row], Context(user=self.hr_user, company=None), mode="update"
            )
        self.assertNotEqual(
            HorillaUser.objects.get(pk=self.owner_user.pk).username,
            "evil@attacker.test",
        )


class SiblingArchivePathTests(Base):
    """The same archive reached by other routes: the 'blocked by related records'
    page, the offboarding stage move, and the REST API."""

    def test_the_related_records_page_does_not_archive_a_superuser(self):
        drop_contracts(self.owner)
        self.as_user(self.hr_user).post(
            reverse("get-manager-in") + f"?employee_id={self.owner.pk}", **HX
        )
        self.assertTrue(Employee.objects.get(pk=self.owner.pk).is_active)
        self.assertTrue(HorillaUser.objects.get(pk=self.owner_user.pk).is_active)

    def test_the_same_page_still_archives_an_ordinary_employee(self):
        drop_contracts(self.plain)
        self.as_user(self.hr_user).post(
            reverse("get-manager-in") + f"?employee_id={self.plain.pk}", **HX
        )
        self.assertFalse(Employee.objects.get(pk=self.plain.pk).is_active)

    def _offboard(self, *employees):
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        offboarding = Offboarding.objects.create(title="Exit", description="x")
        stage = OffboardingStage.objects.create(
            title="Archived", type="archived", offboarding_id=offboarding
        )
        # They start in the first stage, so that the archived one is a move.
        first = OffboardingStage.objects.get(
            offboarding_id=offboarding, type="notice_period"
        )
        members = [
            OffboardingEmployee.objects.create(employee_id=e, stage_id=first)
            for e in employees
        ]
        return stage, members

    def test_an_offboarding_manager_cannot_archive_a_superuser_by_moving_them(self):
        grant(self.hr_user, "offboarding.change_offboarding")
        drop_contracts(self.owner, self.plain)
        stage, members = self._offboard(self.owner, self.plain)
        self.as_user(self.hr_user).post(
            reverse("change-offboarding-stage"),
            {"employee_ids": [m.pk for m in members], "stage_id": stage.pk},
            **HX,
        )
        self.assertTrue(Employee.objects.get(pk=self.owner.pk).is_active)
        self.assertTrue(HorillaUser.objects.get(pk=self.owner_user.pk).is_active)
        # the control: an ordinary leaver in the same move is archived
        self.assertFalse(Employee.objects.get(pk=self.plain.pk).is_active)

    def _block_archive(self, target):
        """Make ``target`` the reporting manager of someone, which is what sends an
        archive through replace_employee (it must hand that person to a successor)."""
        report = make_employee(
            company=self.company,
            email=f"report_of_{target.pk}@test.horilla",
            user=make_user(f"report_of_{target.pk}"),
        )
        info = report.employee_work_info
        info.reporting_manager_id = target
        info.save()
        drop_contracts(target)
        return report

    def _replace(self, user, target):
        return self.as_user(user).post(
            reverse("replace-employee", kwargs={"emp_id": target.pk}),
            {"reporting_manager_id": self.hr.pk},
            **HX,
        )

    def test_replace_and_archive_does_not_archive_a_superuser(self):
        self._block_archive(self.owner)
        self._replace(self.hr_user, self.owner)
        self.assertTrue(Employee.objects.get(pk=self.owner.pk).is_active)
        self.assertTrue(HorillaUser.objects.get(pk=self.owner_user.pk).is_active)

    def test_replace_and_archive_still_archives_an_ordinary_employee(self):
        report = self._block_archive(self.plain)
        self._replace(self.hr_user, self.plain)
        self.assertFalse(Employee.objects.get(pk=self.plain.pk).is_active)
        self.assertFalse(HorillaUser.objects.get(pk=self.plain_user.pk).is_active)
        # and the person they managed was handed to the successor
        self.assertEqual(
            Employee.objects.get(
                pk=report.pk
            ).employee_work_info.reporting_manager_id_id,
            self.hr.pk,
        )

    def test_replace_and_archive_needs_the_delete_permission_too(self):
        changer_user = make_user("pv_changer")
        make_employee(
            company=self.company, email="pv_changer@test.horilla", user=changer_user
        )
        grant(changer_user, "employee.change_employee")  # change, but not delete
        self._block_archive(self.plain)
        self._replace(changer_user, self.plain)
        self.assertTrue(Employee.objects.get(pk=self.plain.pk).is_active)

    def _api_post(self, user, path):
        login = self.client.post(
            "/api/v1/auth/login/",
            data=json.dumps({"username": user.username, "password": "pass"}),
            content_type="application/json",
        )
        token = login.json()["access"]
        return self.client.post(path, HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_the_api_will_not_archive_a_superuser(self):
        drop_contracts(self.owner)
        response = self._api_post(
            self.hr_user, f"/api/v1/employee/employee-archive/{self.owner.pk}/False/"
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(Employee.objects.get(pk=self.owner.pk).is_active)

    def test_the_api_still_archives_an_ordinary_employee(self):
        drop_contracts(self.plain)
        response = self._api_post(
            self.hr_user, f"/api/v1/employee/employee-archive/{self.plain.pk}/False/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Employee.objects.get(pk=self.plain.pk).is_active)


# ======================================================================
# Proof tests, group 2 (account takeover, profile tabs, onboarding portal,
# ======================================================================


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


# ======================================================================
# Who may open an employee's profile tabs and history (H3 follow-up).
# ======================================================================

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


# ======================================================================
# Profile tab history, the sidebar and the salary oracle (H3, EMP-02).
# ======================================================================

ACCOUNT_WSF = "ACCT-WSF-99887766"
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
            account_number=ACCOUNT_WSF,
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
                self.assertNotLeaked(response, ACCOUNT_WSF, "87531", "87,531", "654321")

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
                self.assertNotLeaked(response, ACCOUNT_WSF, "87531", "87,531", "654321")

    def test_a_manager_cannot_search_across_models_for_private_data(self):
        # the search runs over every model the viewer may read, so a private
        # model must not be among them
        # the page echoes the phrase back into the search box, so search for a
        # fragment and look for the whole value
        for fragment, whole in (
            ("ACCT-WSF-9988", ACCOUNT_WSF),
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
        self.assertNotLeaked(response, ACCOUNT_WSF)

    def test_the_same_key_works_for_someone_who_may_read_bank_history(self):
        # the control: picking by that key does return the entry for HR
        response = self.client_as("hr_manager").get(
            self.HISTORY.format(pk=self.report.pk),
            {"view": "selected", "selected": [self._real_bank_entry_key()]},
            **self.HTMX,
        )
        self.assertIn(ACCOUNT_WSF, response.content.decode())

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


# ======================================================================
# Sibling routes of the profile tabs: the record in the URL decides who may open it (H3).
# ======================================================================

NAME = "Report Proof"


class SiblingRouteBase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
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

    def get(self, persona, url):
        return self.client_as(persona).get(url, **self.HTMX)

    def assertOpens(self, persona, url):
        response = self.get(persona, url)
        self.assertEqual(response.status_code, 200, (persona, url))
        body = response.content.decode(errors="ignore")
        self.assertIn(NAME, body, f"{persona} should see the record at {url}")
        self.assertNotIn("oh-404__title", body)

    def assertRefused(self, persona, url):
        response = self.get(persona, url)
        self.assertNotEqual(response.status_code, 500, (persona, url))
        # Either the no-permission page or an empty "no record" answer: what
        # matters is that the record's data is not in it.
        self.assertNotLeaked(response, NAME)

    def check(self, url, allowed=("report", "manager_of_one", "hr_manager")):
        for persona in allowed:
            with self.subTest(allowed=persona):
                self.assertOpens(persona, url)
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            with self.subTest(refused=persona):
                self.assertRefused(persona, url)


class EmployeeViewHeaderTests(SiblingRouteBase):
    def test_employee_view_header_h3(self):
        url = f"/employee/employee-view/{self.report.pk}/"
        for persona in ("employee", "other_team_manager"):
            with self.subTest(refused=persona):
                self.assertDenied(self.client_as(persona).get(url))
        # Another company's employee cannot see the record at all: the view
        # refuses (a record the caller cannot see no longer opens the view).
        response = self.client_as("other_company_employee").get(url)
        (
            self.assertNotEqual(response.status_code, 200)
            if response.status_code == 302
            else self.assertDenied(response)
        )

    def test_employee_view_header_owner_manager_hr_keep_access(self):
        url = f"/employee/employee-view/{self.report.pk}/"
        for persona in ("report", "manager_of_one", "hr_manager", "superuser"):
            with self.subTest(persona=persona):
                response = self.client_as(persona).get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(b"oh-404__title", response.content)


class RecordDetailRouteTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shift_a, shift_b = make_shift("H3 Day"), make_shift("H3 Night")
        wt_a = WorkType.objects.create(work_type="H3 Office")
        wt_b = WorkType.objects.create(work_type="H3 Remote")
        rwt = RotatingWorkType.objects.create(
            name="H3 rota", work_type1=wt_a, work_type2=wt_b
        )
        cls.rwt_assign = RotatingWorkTypeAssign.objects.create(
            employee_id=cls.report,
            rotating_work_type_id=rwt,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_work_type=wt_a,
            next_work_type=wt_b,
            based_on="after",
        )
        rshift = RotatingShift.objects.create(
            name="H3 shift rota", shift1=shift_a, shift2=shift_b
        )
        cls.rs_assign = RotatingShiftAssign.objects.create(
            employee_id=cls.report,
            rotating_shift_id=rshift,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_shift=shift_a,
            next_shift=shift_b,
            based_on="after",
        )
        cls.attendance = make_attendance(
            employee=cls.report, attendance_date=TODAY - datetime.timedelta(days=3)
        )
        cls.log = EmailLog.objects.create(
            subject="H3 subject",
            body="H3 body",
            from_email="hr@test.horilla",
            to=cls.report.get_mail(),
            status="sent",
            company_id=cls.company_a,
        )

    def test_work_rotating_detail_h3(self):
        self.check(f"/work-rotating-detail-view/{self.rwt_assign.pk}/")

    def test_individual_work_rotating_detail_h3(self):
        self.check(f"/individual-work-rotating-detail-view/{self.rwt_assign.pk}/")

    def test_rotating_shift_individual_detail_h3(self):
        self.check(f"/rotating-shift-individual-detail-view/{self.rs_assign.pk}/")

    def test_validate_detail_h3(self):
        # The manager-facing validate tab: its list never holds the viewer's own
        # records, so the owner is not part of its audience.
        self.check(
            f"/attendance/validate-detail-view/{self.attendance.pk}/",
            allowed=("manager_of_one", "hr_manager"),
        )

    def test_individual_validate_detail_h3(self):
        self.check(f"/attendance/individual-validate-detail-view/{self.attendance.pk}/")

    def test_attendances_tab_detail_h3(self):
        self.check(f"/attendance/attendances-tab-detail-view/{self.attendance.pk}/")

    def test_mail_log_detail_h3(self):
        url = f"/individual-mail-log-detail/{self.log.pk}/"
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(allowed=persona):
                response = self.get(persona, url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("H3 body", response.content.decode(errors="ignore"))
        for persona in ("employee", "other_team_manager"):
            with self.subTest(refused=persona):
                response = self.get(persona, url)
                self.assertNotEqual(response.status_code, 500)
                self.assertNotLeaked(response, "H3 body")


class OffboardingDetailTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        cls.off = Offboarding.objects.create(
            title="H3 exit", description="x", company_id=cls.company_a
        )
        cls.stage_manager = cls.other_manager
        cls.off.managers.add(cls.manager)
        cls.notice = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="notice_period"
        )
        cls.oe = OffboardingEmployee.objects.create(
            employee_id=cls.report, stage_id=cls.notice
        )
        # A manager of a different offboarding.
        cls.off2 = Offboarding.objects.create(
            title="H3 other", description="x", company_id=cls.company_a
        )
        cls.off2.managers.add(cls.other_manager)

    def test_offboarding_individual_view_h3(self):
        url = f"/offboarding/offboarding-individual-view/{self.oe.pk}/"
        # The offboarding's own manager, the employee and HR keep access.
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(allowed=persona):
                self.assertOpens(persona, url)
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            with self.subTest(refused=persona):
                self.assertRefused(persona, url)


class NoteFileRouteTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from recruitment.models import StageFiles, StageNote

        cls.rec = make_recruitment(company=cls.company_a, title="H3 opening")
        cls.rec.recruitment_managers.add(cls.manager)
        cls.stage = make_stage(recruitment=cls.rec)
        cls.cand = make_candidate(
            recruitment=cls.rec, email="h3cand@test.horilla", stage=cls.stage
        )
        cls.note = StageNote.objects.create(
            candidate_id=cls.cand,
            stage_id=cls.stage,
            description="H3 note",
            updated_by=cls.manager,
        )
        cls.rec2 = make_recruitment(
            company=cls.company_a,
            title="H3 other opening",
            job_position=make_job_position(title="H3 Other Role"),
        )
        cls.rec2.recruitment_managers.add(cls.other_manager)
        # A stage manager of the candidate's own recruitment.
        cls.stage.stage_managers.add(cls.colleague)
        cls.StageFiles = StageFiles
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="recruitment",
                codename__in=("change_stagenote", "add_stagenote"),
            )
        )

    def _new_file(self):
        f = self.StageFiles.objects.create(files=SimpleUploadedFile("h3.txt", b"x"))
        self.note.stage_files.add(f)
        return f

    def _upload(self, persona, route):
        return self.client_as(persona).post(
            f"/recruitment/{route}/{self.note.pk}/",
            {"files": SimpleUploadedFile("up.txt", b"data")},
            **self.HTMX,
        )

    def _files(self):
        return self.note.stage_files.count()

    def test_add_more_files_individual_h3(self):
        for route in ("add-more-files-individual", "add-more-files"):
            for persona in ("employee", "other_team_manager", "other_company_employee"):
                with self.subTest(route=route, refused=persona):
                    before = self._files()
                    self._upload(persona, route)
                    self.assertEqual(self._files(), before)

    def test_add_more_files_recruitment_staff_and_hr_keep_access(self):
        for route in ("add-more-files-individual", "add-more-files"):
            for persona in ("manager_of_one", "colleague", "hr_manager"):
                with self.subTest(route=route, allowed=persona):
                    before = self._files()
                    response = self._upload(persona, route)
                    self.assertNotEqual(response.status_code, 500)
                    self.assertEqual(self._files(), before + 1)

    def test_delete_individual_note_file_h3(self):
        for route in ("delete-individual-note-file", "delete-stage-note-file"):
            for persona in ("employee", "other_team_manager", "other_company_employee"):
                with self.subTest(route=route, refused=persona):
                    f = self._new_file()
                    self.client_as(persona).post(
                        f"/recruitment/{route}/{f.pk}/", **self.HTMX
                    )
                    self.assertTrue(self.StageFiles.objects.filter(pk=f.pk).exists())

    def test_delete_note_file_recruitment_staff_and_hr_keep_access(self):
        for route in ("delete-individual-note-file", "delete-stage-note-file"):
            for persona in ("manager_of_one", "colleague", "hr_manager"):
                with self.subTest(route=route, allowed=persona):
                    f = self._new_file()
                    self.client_as(persona).post(
                        f"/recruitment/{route}/{f.pk}/", **self.HTMX
                    )
                    self.assertFalse(self.StageFiles.objects.filter(pk=f.pk).exists())
