"""
Taking a person out of a group takes the group's permissions away, and a
request by WhatsApp is taken only from somebody who may still sign in.
"""

import contextlib
import hashlib
import hmac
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


class WhatsAppWebhook(SecurityProofCase):
    """The webhook as Meta calls it, signed, for every kind of message."""

    NUMBER = "9110000001"
    SECRET = "synthetic-app-secret"

    def setUp(self):
        from whatsapp.models import WhatsappCredientials

        IntegrationApps.objects.update_or_create(
            app_label="whatsapp", company=None, defaults={"is_enabled": True}
        )
        with mock.patch("requests.post"), mock.patch("requests.get"):
            WhatsappCredientials.objects.create(
                meta_token="t",
                meta_business_id="1",
                meta_phone_number_id="1",
                meta_phone_number="1",
                meta_webhook_token="w",
                meta_app_secret=self.SECRET,
            )
        Employee._base_manager.filter(pk=self.employee.pk).update(
            phone=self.NUMBER, employee_profile="employee/profile/synthetic.png"
        )
        self.count = 0

    def messages(self):
        text = lambda body: {"type": "text", "text": {"body": body}}  # noqa: E731
        return {
            "keyword": text("shift"),
            "greeting": text("hi"),
            "image": text("image"),
            "document": text("document"),
            "button": {"type": "button", "button": {"text": "leave"}},
            "flow": {
                "type": "interactive",
                "interactive": {
                    "nfm_reply": {
                        "response_json": json.dumps({"type": "shift_request"})
                    }
                },
            },
        }

    def deliver(self, message, number=None):
        """Returns (status, what was sent back: a list of (function, arguments))."""
        from whatsapp import views

        self.count += 1
        raw = json.dumps(
            {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "metadata": {},
                                    "contacts": [{"profile": {"name": "x"}}],
                                    "messages": [
                                        {
                                            "id": f"{self.id()}-{self.count}",
                                            "from": number or self.NUMBER,
                                            **message,
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ],
            }
        ).encode()
        signature = (
            "sha256=" + hmac.new(self.SECRET.encode(), raw, hashlib.sha256).hexdigest()
        )
        sent = []
        names = (
            "send_text_message",
            "send_template_message",
            "send_flow_message",
            "send_image_message",
            "send_document_message",
            "shift_create",
        )
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(
                    mock.patch.object(
                        views,
                        name,
                        side_effect=lambda *args, _name=name: sent.append(
                            (_name, args)
                        ),
                    )
                )
            response = self.client_as(None).post(
                "/whatsapp/",
                raw,
                content_type="application/json",
                HTTP_X_HUB_SIGNATURE_256=signature,
            )
        return response.status_code, sent

    def assertOnlyTheRefusal(self, number=None):
        from whatsapp.utils import NOT_AN_ACTIVE_EMPLOYEE

        for kind, message in self.messages().items():
            with self.subTest(kind=kind):
                status, sent = self.deliver(message, number)
                self.assertEqual(status, 200)
                self.assertEqual(
                    sent,
                    [
                        (
                            "send_text_message",
                            (number or self.NUMBER, NOT_AN_ACTIVE_EMPLOYEE),
                        )
                    ],
                )

    def test_an_archived_employee_gets_only_the_refusal(self):
        Employee._base_manager.filter(pk=self.employee.pk).update(is_active=False)
        self.assertOnlyTheRefusal()

    def test_an_employee_whose_login_is_off_gets_only_the_refusal(self):
        HorillaUser.objects.filter(pk=self.employee_user.pk).update(is_active=False)
        self.assertOnlyTheRefusal()

    def test_an_unknown_number_gets_the_refusal_and_no_server_error(self):
        self.assertOnlyTheRefusal(number="9000000000")

    def test_a_number_of_two_active_employees_is_served_to_neither(self):
        from whatsapp.utils import SHARED_NUMBER

        Employee._base_manager.filter(pk=self.colleague.pk).update(phone=self.NUMBER)
        for kind, message in self.messages().items():
            with self.subTest(kind=kind):
                status, sent = self.deliver(message)
                self.assertEqual(status, 200)
                self.assertEqual(
                    sent, [("send_text_message", (self.NUMBER, str(SHARED_NUMBER)))]
                )
        # Somebody who left does not count.
        Employee._base_manager.filter(pk=self.colleague.pk).update(is_active=False)
        _status, sent = self.deliver(self.messages()["flow"])
        self.assertIn("shift_create", [name for name, _args in sent])

    def test_an_active_employee_is_served_as_before(self):
        expected = {
            "keyword": "send_flow_message",
            "greeting": "send_template_message",
            "image": "send_image_message",
            "document": "send_document_message",
            "button": "send_flow_message",
            "flow": "shift_create",
        }
        for kind, message in self.messages().items():
            with self.subTest(kind=kind):
                status, sent = self.deliver(message)
                self.assertLess(status, 500)
                self.assertIn(expected[kind], [name for name, _args in sent])
                self.assertNotIn(
                    "does not belong", " ".join(str(args) for _name, args in sent)
                )

    def test_the_flow_message_itself_is_not_built_for_somebody_who_left(self):
        from whatsapp import utils

        Employee._base_manager.filter(pk=self.employee.pk).update(is_active=False)
        with mock.patch.object(utils, "send_text_message") as text, mock.patch.object(
            utils, "get_meta_details_from_number"
        ), mock.patch.object(utils, "flow_message_details") as details:
            utils.send_flow_message(self.NUMBER, "shift")
        details.assert_not_called()
        text.assert_called_once_with(self.NUMBER, utils.NOT_AN_ACTIVE_EMPLOYEE)
