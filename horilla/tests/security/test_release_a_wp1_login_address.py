"""
Password reset links and sign-in codes go to the login address of the account,
and only the owner or an authorised administrator changes that address.
"""

import json
import sys
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.forms.models import model_to_dict
from django.test import Client, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_b1_wp13_reset_and_codes import (
    reset_mail_at_once,
)
from horilla_auth.models import HorillaUser

NEW = "new.address@elsewhere.test"


class LoginAddressCase(SecurityProofCase):
    def web(self, persona):
        client = self.client_as(persona)
        session = client.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        return client

    def api(self, persona):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.users[persona])
        return client

    def login_address(self, employee):
        return HorillaUser.objects.get(employee_get=employee).email

    def contact(self, employee):
        return Employee._base_manager.get(pk=employee.pk).email

    def reset_recipients(self, identifier):
        mail.outbox.clear()
        cache.clear()  # the page limits requests per address and per account
        # The mail is made after the answer, in a thread; here it runs at once.
        with reset_mail_at_once():
            Client(raise_request_exception=False).post(
                "/forgot-password/", {"email": identifier}
            )
        return [address for message in mail.outbox for address in message.to]

    def report_to_manager(self, employee):
        EmployeeWorkInformation._base_manager.filter(employee_id=employee).update(
            reporting_manager_id=self.manager
        )

    def values(self, instance, **changes):
        data = {
            name: value
            for name, value in model_to_dict(instance).items()
            if isinstance(value, (str, int)) and value not in (None, "")
        }
        data.update(changes)
        return data

    def work_info(self, employee):
        return EmployeeWorkInformation._base_manager.get(employee_id=employee)

    # Every route that writes one of the two contact addresses.
    def edit_page(self, persona, employee):
        return self.web(persona).post(
            reverse("employee-view-update", args=[employee.pk]),
            self.values(employee, email=NEW, form="personal"),
        )

    def edit_page_work(self, persona, employee):
        return self.web(persona).post(
            reverse("employee-view-update", args=[employee.pk]),
            self.values(self.work_info(employee), email=NEW, form="work"),
        )

    def personal_info(self, persona, employee):
        return self.web(persona).post(
            reverse("employee-update-personal-info", args=[employee.pk]),
            self.values(employee, email=NEW),
        )

    def work_info_form(self, persona, employee):
        return self.web(persona).post(
            reverse("employee-update-work-info", args=[employee.pk]),
            self.values(self.work_info(employee), email=NEW),
        )

    def bulk(self, persona, employee):
        return self.web(persona).post(
            reverse("save-employee-bulk-update"),
            {
                "update_fields": json.dumps(["email", "employee_work_info__email"]),
                "bulk_employee_ids": json.dumps([employee.pk]),
                "email": NEW,
            },
        )

    def api_employee(self, persona, employee, prefix="/api/v1"):
        return self.api(persona).put(
            f"{prefix}/employee/employees/{employee.pk}/", {"email": NEW}, format="json"
        )

    def api_employee_alias(self, persona, employee):
        return self.api_employee(persona, employee, prefix="/api")

    def api_work_info(self, persona, employee):
        return self.api(persona).put(
            f"/api/v1/employee/employee-work-information/"
            f"{self.work_info(employee).pk}/",
            {"email": NEW},
            format="json",
        )

    def api_bulk(self, persona, employee):
        return self.api(persona).put(
            "/api/v1/employee/employee-bulk-update/",
            {"ids": [employee.pk], "employee_work_info": {"email": NEW}},
            format="json",
        )

    WRITERS = (
        "edit_page",
        "edit_page_work",
        "personal_info",
        "work_info_form",
        "bulk",
        "api_employee",
        "api_employee_alias",
        "api_work_info",
        "api_bulk",
    )


class ResetLinkRecipientTests(LoginAddressCase):
    def assertLinkStays(self, persona, employee):
        user = HorillaUser.objects.get(employee_get=employee)
        for writer in self.WRITERS:
            with self.subTest(persona=persona, target=user.username, writer=writer):
                getattr(self, writer)(persona, employee)
                self.assertEqual(self.login_address(employee), user.email)
                self.assertEqual(self.reset_recipients(user.username), [user.email])

    def test_hr_cannot_redirect_the_link_of_a_superuser(self):
        self.assertLinkStays("hr_manager", self.superuser)

    def test_a_manager_cannot_redirect_the_link_of_a_report(self):
        self.assertLinkStays("manager_of_one", self.report)

    def test_a_manager_cannot_redirect_the_link_of_a_privileged_report(self):
        for employee in (self.superuser, self.hr):
            self.report_to_manager(employee)
            self.assertLinkStays("manager_of_one", employee)

    def test_people_without_any_right_change_nothing(self):
        for persona in ("employee", "other_company_employee", "manager_of_one"):
            self.assertLinkStays(persona, self.colleague)

    def test_a_manager_may_still_change_the_contact_address_of_a_report(self):
        self.edit_page("manager_of_one", self.report)
        self.assertEqual(self.contact(self.report), NEW)

    def test_hr_moves_the_login_address_of_an_ordinary_employee(self):
        for writer in ("edit_page", "personal_info", "api_employee"):
            with self.subTest(writer=writer):
                Employee._base_manager.filter(pk=self.colleague.pk).update(
                    email="colleague@test.horilla"
                )
                HorillaUser.objects.filter(pk=self.colleague_user.pk).update(
                    email="colleague@test.horilla"
                )
                getattr(self, writer)("hr_manager", self.colleague)
                self.assertEqual(self.login_address(self.colleague), NEW)
                self.assertEqual(self.reset_recipients("colleague"), [NEW])

    def test_hr_moves_the_login_address_through_the_work_email(self):
        for writer in (
            "edit_page_work",
            "bulk_work",
            "api_work_info",
            "api_bulk",
        ):
            with self.subTest(writer=writer):
                EmployeeWorkInformation._base_manager.filter(
                    employee_id=self.colleague
                ).update(email="colleague@work.test")
                HorillaUser.objects.filter(pk=self.colleague_user.pk).update(
                    email="colleague@work.test"
                )
                getattr(self, writer)("hr_manager", self.colleague)
                self.assertEqual(self.login_address(self.colleague), NEW)

    def bulk_work(self, persona, employee):
        return self.web(persona).post(
            reverse("save-employee-bulk-update"),
            {
                "update_fields": json.dumps(["employee_work_info__email"]),
                "bulk_employee_ids": json.dumps([employee.pk]),
                "email": NEW,
            },
        )

    def test_an_address_the_login_does_not_use_does_not_move_it(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            email="desk@test.horilla"
        )
        self.edit_page_work("hr_manager", self.colleague)
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")

    def test_changing_the_personal_email_keeps_a_login_on_the_work_email(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            email="colleague@test.horilla"
        )
        self.edit_page("hr_manager", self.colleague)
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")

    def test_the_owner_moves_their_own_login_address(self):
        self.web("colleague").post(
            reverse("edit-profile"), self.values(self.colleague, email=NEW)
        )
        self.assertEqual(self.contact(self.colleague), NEW)
        self.assertEqual(self.login_address(self.colleague), NEW)

    def test_an_account_without_a_login_address_gets_the_one_hr_adds(self):
        HorillaUser.objects.filter(pk=self.colleague_user.pk).update(email="")
        Employee._base_manager.filter(pk=self.colleague.pk).update(email=None)
        self.colleague.refresh_from_db()
        self.edit_page("hr_manager", self.colleague)
        self.assertEqual(self.login_address(self.colleague), NEW)

    def test_a_login_address_beats_a_contact_address_of_somebody_else(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.report).update(
            email="superuser@test.horilla"
        )
        self.assertEqual(
            self.reset_recipients("superuser@test.horilla"), ["superuser@test.horilla"]
        )

    def test_a_shared_login_address_needs_the_username(self):
        HorillaUser.objects.filter(
            pk__in=[self.report_user.pk, self.colleague_user.pk]
        ).update(email="shared@test.horilla")
        self.assertEqual(self.reset_recipients("shared@test.horilla"), [])
        self.assertEqual(self.reset_recipients("report"), ["shared@test.horilla"])

    def test_the_admin_invitation_goes_to_the_login_address(self):
        Employee._base_manager.filter(pk=self.colleague.pk).update(email=NEW)
        from employee.methods.methods import send_employee_invitation

        mail.outbox.clear()
        with mock.patch(
            "employee.methods.methods.ConfiguredEmailBackend"
        ) as email_backend:
            email_backend.return_value.dynamic_from_email_with_display_name = "a@b.test"
            sent = send_employee_invitation(
                Employee._base_manager.get(pk=self.colleague.pk), "testserver", False
            )
        self.assertTrue(sent)
        self.assertEqual(mail.outbox[0].to, ["colleague@test.horilla"])


@override_settings(TWO_FACTORS_AUTHENTICATION=True)
class SignInCodeTests(LoginAddressCase):
    def test_the_code_goes_to_the_login_address(self):
        Employee._base_manager.filter(pk=self.colleague.pk).update(email=NEW)
        with mock.patch("base.views.EmailMessage") as message, mock.patch(
            "base.views.threading.Thread"
        ):
            self.web("colleague").post("/send-otp/")
        self.assertEqual(message.call_args.kwargs["to"], ["colleague@test.horilla"])


class AccountLinkTests(LoginAddressCase):
    """The link between an employee and an account is not a field to edit."""

    def test_no_route_moves_an_employee_to_another_account(self):
        body = {"employee_user_id": self.colleague_user.pk}
        self.api("hr_manager").put(
            f"/api/v1/employee/employees/{self.report.pk}/", body, format="json"
        )
        self.api("hr_manager").put(
            "/api/v1/employee/employee-bulk-update/",
            {"ids": [self.report.pk], "employee_data": body},
            format="json",
        )
        orphan = make_user("orphan")
        self.api("hr_manager").put(
            "/api/v1/employee/employee-bulk-update/",
            {"ids": [self.report.pk], "employee_data": {"employee_user_id": orphan.pk}},
            format="json",
        )
        self.web("hr_manager").post(
            reverse("save-employee-bulk-update"),
            {
                "update_fields": json.dumps(["employee_user_id"]),
                "bulk_employee_ids": json.dumps([self.report.pk]),
                "employee_user_id": orphan.pk,
            },
        )
        self.report.refresh_from_db()
        self.assertEqual(self.report.employee_user_id_id, self.report_user.pk)

    def test_no_form_or_serializer_offers_the_account_link(self):
        from employee.cbv.allocations import PersonalForm
        from employee.forms import BulkUpdateFieldForm, EmployeeForm
        from horilla_api.api_serializers.employee.serializers import (
            EmployeeSelfSerializer,
            EmployeeSerializer,
        )
        from onboarding.forms import EmployeeCreationForm

        for form in (PersonalForm, EmployeeForm, EmployeeCreationForm):
            self.assertNotIn("employee_user_id", form.base_fields)
        for serializer in (EmployeeSerializer, EmployeeSelfSerializer):
            field = serializer().fields.get("employee_user_id")
            self.assertTrue(field is None or field.read_only)
        offered = [c[0] for c in BulkUpdateFieldForm().fields["update_fields"].choices]
        self.assertNotIn("employee_user_id", offered)
        self.assertNotIn("email", offered)


class SingleSignOnTests(LoginAddressCase):
    def test_the_match_uses_the_login_address_only(self):
        from horilla_sso.methods import find_employee

        Employee._base_manager.filter(pk=self.report.pk).update(email=NEW)
        EmployeeWorkInformation._base_manager.filter(employee_id=self.colleague).update(
            email="other@elsewhere.test"
        )
        self.assertIsNone(find_employee({"email": NEW}))
        self.assertIsNone(find_employee({"email": "other@elsewhere.test"}))
        self.assertEqual(
            find_employee({"email": "REPORT@test.horilla"}).pk, self.report.pk
        )


class ServiceTests(LoginAddressCase):
    def setUp(self):
        from horilla import login_address

        self.service = login_address

    def test_who_may_change_it(self):
        may = self.service.may_change_login_address
        self.assertTrue(may(self.colleague_user, self.colleague_user))
        self.assertTrue(may(self.hr_user, self.colleague_user))
        self.assertTrue(may(self.super_user, self.hr_user))
        self.assertTrue(may(self.service.SYSTEM, self.super_user))
        self.assertFalse(may(self.manager_user, self.report_user))
        self.assertFalse(may(self.hr_user, self.super_user))
        self.assertFalse(may(None, self.colleague_user))

    def test_a_refused_change_raises_and_changes_nothing(self):
        from django.core.exceptions import PermissionDenied

        with self.assertRaises(PermissionDenied):
            self.service.change_login_address(self.manager_user, self.report_user, NEW)
        self.assertEqual(self.login_address(self.report), "report@test.horilla")

    def test_the_old_address_is_told(self):
        mail.outbox.clear()
        with mock.patch("horilla.login_address.Thread") as thread, mock.patch(
            "horilla.login_address.connections"
        ):
            with self.captureOnCommitCallbacks(execute=True):
                self.service.change_login_address(
                    self.hr_user, self.colleague_user, NEW
                )
            thread.call_args.kwargs["target"](*thread.call_args.kwargs["args"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["colleague@test.horilla"])
        self.assertNotIn(NEW, mail.outbox[0].body)

    def test_a_broken_mail_server_does_not_stop_the_change(self):
        with mock.patch(
            "django.core.mail.EmailMessage.send", side_effect=OSError
        ), mock.patch(
            "horilla.login_address.Thread",
            side_effect=lambda target, args, daemon: mock.Mock(
                start=lambda: target(*args)
            ),
        ), mock.patch(
            "horilla.login_address.connections"
        ), self.captureOnCommitCallbacks(
            execute=True
        ):
            self.edit_page("hr_manager", self.colleague)
        self.assertEqual(self.login_address(self.colleague), NEW)

    def test_removing_the_contact_address_keeps_the_login_address(self):
        self.web("hr_manager").post(
            reverse("employee-view-update", args=[self.colleague.pk]),
            self.values(self.colleague, email="", form="personal"),
        )
        self.assertFalse(self.contact(self.colleague))
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")

    def test_people_cannot_take_the_address_of_another_account(self):
        from django.core.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.service.change_login_address(
                self.colleague_user, self.colleague_user, "HR_manager@test.horilla"
            )
        self.web("colleague").post(
            reverse("edit-profile"),
            self.values(self.colleague, email="report@test.horilla"),
        )
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")
        # Several people without a mailbox of their own may share one
        self.service.change_login_address(
            self.hr_user, self.colleague_user, "report@test.horilla"
        )
        self.assertEqual(self.login_address(self.colleague), "report@test.horilla")


class LoginAddressOnTheEditPageTests(LoginAddressCase):
    def save(self, persona, employee, address):
        return self.web(persona).post(
            reverse("employee-view-update", args=[employee.pk]),
            {"form": "login", "login_address": address},
        )

    def test_hr_sets_it_for_an_ordinary_employee(self):
        self.save("hr_manager", self.colleague, NEW)
        self.assertEqual(self.login_address(self.colleague), NEW)
        self.assertEqual(self.contact(self.colleague), "colleague@test.horilla")

    def test_nobody_sets_it_for_an_account_they_may_not_change(self):
        self.save("hr_manager", self.superuser, NEW)
        self.assertEqual(self.login_address(self.superuser), "superuser@test.horilla")
        self.save("manager_of_one", self.report, NEW)
        self.assertEqual(self.login_address(self.report), "report@test.horilla")
        self.save("employee", self.colleague, NEW)
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")

    def test_an_invalid_address_is_refused(self):
        response = self.save("hr_manager", self.colleague, "nope")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.login_address(self.colleague), "colleague@test.horilla")

    def test_the_field_is_shown_to_those_who_may_use_it(self):
        def page(persona, employee):
            url = reverse("employee-view-update", args=[employee.pk])
            return self.web(persona).get(url, **self.HTMX)

        self.assertContains(page("hr_manager", self.colleague), 'name="login_address"')
        self.assertNotContains(
            page("hr_manager", self.superuser), 'name="login_address"'
        )
        self.assertNotContains(
            page("manager_of_one", self.report), 'name="login_address"'
        )


class ExistingAccountsTests(LoginAddressCase):
    """The upgrade copies the address reset mail went to before."""

    def run_step(self):
        from importlib import import_module

        from django.apps import apps

        step = import_module("employee.migrations.0013_copy_login_address")
        with self.assertLogs("employee.migrations", "WARNING") as logs:
            step.copy_login_addresses(apps, mock.Mock())
        return " ".join(logs.output)

    def test_work_email_first_then_personal_and_blank_keeps_the_own(self):
        EmployeeWorkInformation._base_manager.filter(employee_id=self.report).update(
            email="report@work.test"
        )
        Employee._base_manager.filter(pk=self.colleague.pk).update(email=NEW)
        Employee._base_manager.filter(pk=self.employee.pk).update(email=None)
        EmployeeWorkInformation._base_manager.filter(employee_id=self.hr).update(
            email="report@work.test"
        )
        alone = make_user("alone", email="alone@test.horilla")
        output = self.run_step()
        self.assertEqual(self.login_address(self.report), "report@work.test")
        self.assertEqual(self.login_address(self.colleague), NEW)
        self.assertEqual(self.login_address(self.employee), "employee@test.horilla")
        self.assertEqual(self.login_address(self.hr), "report@work.test")
        alone.refresh_from_db()
        self.assertEqual(alone.email, "alone@test.horilla")
        self.assertIn("list_login_address_conflicts", output)
        self.assertNotIn("report@work.test", output)

    def test_the_command_lists_accounts_to_repair(self):
        from io import StringIO

        from django.core.management import call_command

        HorillaUser.objects.filter(pk=self.employee_user.pk).update(email="")
        HorillaUser.objects.filter(pk=self.report_user.pk).update(
            email="Colleague@test.horilla"
        )
        out = StringIO()
        call_command("list_login_address_conflicts", stdout=out)
        text = out.getvalue()
        for username in ("employee", "report", "colleague"):
            self.assertRegex(text, rf"(?m)^  {username}\b")
        self.assertNotRegex(text, r"(?m)^  hr_manager \(")
        self.assertRegex(text, r"(?m)^  hr_manager: ")
        self.assertNotRegex(text, r"(?m)^  colleague: ")

    def test_the_upgrade_names_the_administrators_to_check(self):
        for user in (self.super_user, self.colleague_user):
            Employee._base_manager.filter(employee_user_id=user).update(
                email=f"new-{user.pk}@test.horilla"
            )
        output = self.run_step()
        self.assertIn(self.super_user.username, output)
        self.assertNotIn("colleague", output)

    def test_a_new_account_gets_a_login_address(self):
        hired = make_employee(company=self.company_a, email="hired@test.horilla")
        self.assertEqual(hired.employee_user_id.email, "hired@test.horilla")


class DirectoryImportTests(LoginAddressCase):
    def command(self):
        from importlib import import_module

        name = "horilla_ldap.management.commands.import_ldap_users"
        # ldap3 is only needed to talk to a directory
        stubs = {"ldap3": mock.MagicMock(), "ldap3.core.exceptions": mock.MagicMock()}
        stubs["ldap3.core"] = mock.MagicMock()
        sys.modules.pop(name, None)
        with mock.patch.dict(sys.modules, stubs):
            command = import_module(name).Command(stdout=mock.Mock())
        sys.modules.pop(name, None)
        return command

    def test_the_directory_address_becomes_the_login_address(self):
        self.command().create_or_update_employee(
            "colleague", NEW, "Col", "League", "5550100"
        )
        self.assertEqual(self.login_address(self.colleague), NEW)

    def test_an_entry_without_a_known_uid_is_found_by_login_address(self):
        self.command().create_or_update_employee(
            "col2", "Colleague@test.horilla", "Col", "League", "5550100"
        )
        self.colleague_user.refresh_from_db()
        self.assertEqual(self.colleague_user.username, "col2")

    def test_a_contact_address_does_not_hand_over_an_account(self):
        """A manager can give a report the address of a directory entry."""
        self.edit_page("manager_of_one", self.report)
        self.assertEqual(self.contact(self.report), NEW)
        with self.assertRaises(ValueError):
            self.command().create_or_update_employee(
                "stranger", NEW, "Some", "Body", "5550100"
            )
        self.report_user.refresh_from_db()
        self.assertEqual(self.report_user.username, "report")
        self.assertEqual(self.report_user.email, "report@test.horilla")
