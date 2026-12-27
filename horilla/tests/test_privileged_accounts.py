"""Routes that change a login account must not reach a more privileged account.

Stock groups such as Recruiter and Payroll Manager hold ``employee.change_employee``,
so before this, anyone holding it could reset the superuser's password (which the
page then shows), delete or archive the owner, or rewrite the owner's e-mail through
an import or the allocation forms. Each test has an attacker (a non-superuser with
the permission the route asks for) and a control (an ordinary employee as target,
or a superuser as actor) so a refusal cannot be mistaken for a broken request.
"""

import json
from datetime import timedelta

from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse

from employee.cbv.accessibility import (
    allocation_edit_accessibility,
    can_edit_login_email,
)
from employee.models import Employee
from horilla.privilege import can_modify_account
from horilla.testkit import (
    clear_selected_company,
    make_company,
    make_employee,
    make_user,
)
from horilla_auth.models import HorillaUser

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
