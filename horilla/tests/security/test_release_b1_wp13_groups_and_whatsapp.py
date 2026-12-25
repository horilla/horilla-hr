"""
Taking a person out of a group takes the group's permissions away, and a
request by WhatsApp is taken only from somebody who may still sign in.
"""

import json
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.test import override_settings
from django.urls import reverse

from base.models import CompanyGroupAssignment, IntegrationApps
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser


@override_settings(COMPANY_SCOPED_PERMISSIONS=True)
class LeavingAGroup(SecurityProofCase):
    def setUp(self):
        self.group = Group.objects.create(name="Payslip readers")
        self.other_group = Group.objects.create(name="Other group")
        self.group.permissions.add(Permission.objects.get(codename="view_payslip"))
        for user, group in (
            (self.employee_user, self.group),
            (self.employee_user, self.other_group),
            (self.colleague_user, self.group),
        ):
            CompanyGroupAssignment.objects.create(
                user=user, company=self.company_a, group=group
            )
            CompanyGroupAssignment.sync_user_group_membership(user, group)

    def assignments(self, user):
        return set(
            CompanyGroupAssignment.objects.filter(user=user).values_list(
                "group__name", flat=True
            )
        )

    def test_the_clear_route_removes_the_assignments_too(self):
        response = self.client_as("superuser").post(
            reverse("employee-user-group-assign-delete", args=[self.employee_user.pk])
        )
        self.assertLess(response.status_code, 400)
        self.assertEqual(self.employee_user.groups.count(), 0)
        self.assertEqual(self.assignments(self.employee_user), set())
        fresh = HorillaUser.objects.get(pk=self.employee_user.pk)
        self.assertFalse(fresh.has_perm("payroll.view_payslip"))

    def test_emptying_the_groups_box_removes_the_assignments(self):
        self.employee_user.groups.clear()
        self.assertEqual(self.assignments(self.employee_user), set())

    def test_removing_one_group_removes_only_that_assignment(self):
        self.employee_user.groups.remove(self.group)
        self.assertEqual(self.assignments(self.employee_user), {"Other group"})

    def test_removing_a_member_from_the_group_side_does_the_same(self):
        self.group.user_set.remove(self.employee_user)
        self.assertEqual(self.assignments(self.employee_user), {"Other group"})
        self.group.user_set.clear()
        self.assertEqual(self.assignments(self.colleague_user), set())

    def test_other_people_keep_their_groups(self):
        self.employee_user.groups.clear()
        self.assertEqual(self.assignments(self.colleague_user), {"Payslip readers"})
        self.assertTrue(self.colleague_user.groups.filter(pk=self.group.pk).exists())

    def test_an_assignment_still_puts_the_person_in_the_group(self):
        CompanyGroupAssignment.objects.create(
            user=self.report_user, company=self.company_a, group=self.group
        )
        CompanyGroupAssignment.sync_user_group_membership(self.report_user, self.group)
        self.assertTrue(self.report_user.groups.filter(pk=self.group.pk).exists())
        self.assertEqual(self.assignments(self.report_user), {"Payslip readers"})


class WhatsAppRequests(SecurityProofCase):
    NUMBER = "9110000001"
    FLOW = json.dumps({"type": "shift_request"})

    def setUp(self):
        IntegrationApps.objects.update_or_create(
            app_label="whatsapp", company=None, defaults={"is_enabled": True}
        )
        Employee._base_manager.filter(pk=self.employee.pk).update(phone=self.NUMBER)

    def send(self):
        from whatsapp import views

        with mock.patch.object(
            views, "shift_create", return_value="Shift request created successfully"
        ) as create, mock.patch.object(views, "send_text_message") as reply:
            views.flow_conversion(self.NUMBER, self.FLOW)
        return create, reply

    def test_an_archived_employee_cannot_file_a_request(self):
        Employee._base_manager.filter(pk=self.employee.pk).update(is_active=False)
        create, reply = self.send()
        create.assert_not_called()
        self.assertNotIn("created", str(reply.call_args))

    def test_an_employee_whose_login_is_switched_off_cannot_either(self):
        HorillaUser.objects.filter(pk=self.employee_user.pk).update(is_active=False)
        create, _reply = self.send()
        create.assert_not_called()

    def test_an_active_employee_files_a_request_as_before(self):
        create, reply = self.send()
        create.assert_called_once()
        self.assertEqual(create.call_args.args[0].pk, self.employee.pk)
        self.assertIn("created", str(reply.call_args))
