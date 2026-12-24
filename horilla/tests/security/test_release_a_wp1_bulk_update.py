"""The bulk update writes the fields of its form, with their own permissions."""

import json

from django.contrib.auth.models import Permission
from django.urls import reverse
from rest_framework.test import APIClient

from employee.models import Employee, EmployeeBankDetails, EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase

API = "/api/v1/employee/employee-bulk-update/"


class BulkUpdateCase(SecurityProofCase):
    def setUp(self):
        # Holds the permission on employees, but not on work or bank records.
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="change_employee"),
            Permission.objects.get(codename="view_employee"),
        )

    def web(self, persona):
        client = self.client_as(persona)
        session = client.session
        session["selected_company"] = str(self.company_a.pk)
        session.save()
        return client

    def post(self, persona, employees, **values):
        """The bulk update page: names as offered, values under the last part."""
        return self.web(persona).post(
            reverse("save-employee-bulk-update"),
            {
                "update_fields": json.dumps(list(values)),
                "bulk_employee_ids": json.dumps([e.pk for e in employees]),
                **{name.split("__")[-1]: value for name, value in values.items()},
            },
        )

    def post_list(self, persona, employees, **values):
        """The bulk update of the employee list (class view)."""
        client = self.web(persona)
        page = client.get("/employee/employees-list/", **self.HTMX)
        path = "/" + page.context["bulk_path"].replace("get-bulk", "post-bulk", 1)
        return client.post(
            path,
            {"instance_ids": json.dumps([e.pk for e in employees]), **values},
            **self.HTMX,
        )

    def put(self, persona, employees, prefix=API, **body):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.users[persona])
        return client.put(
            prefix, {"ids": [e.pk for e in employees], **body}, format="json"
        )

    def employee_row(self, employee):
        return Employee._base_manager.get(pk=employee.pk)

    def work(self, employee):
        return EmployeeWorkInformation._base_manager.get(employee_id=employee)

    def bank(self, employee):
        return EmployeeBankDetails._base_manager.filter(employee_id=employee).first()


class FieldTests(BulkUpdateCase):
    def test_a_field_the_form_does_not_offer_is_refused(self):
        for name, value in (
            ("is_active", "False"),
            ("badge_id", "X-1"),
            ("employee_first_name", "Renamed"),
            ("is_from_onboarding", "True"),
            ("employee_bank_details__account_number", "12345678"),
            ("employee_work_info__employee_id", self.report.pk),
        ):
            with self.subTest(field=name):
                self.post("hr_manager", [self.colleague], **{name: value, "city": "X"})
                row = self.employee_row(self.colleague)
                self.assertTrue(row.is_active)
                self.assertNotEqual(row.badge_id, "X-1")
                self.assertEqual(row.employee_first_name, "Colleague")
                self.assertFalse(row.is_from_onboarding)
                bank = self.bank(self.colleague)
                self.assertFalse(bank and bank.account_number)
                self.assertNotEqual(row.city, "X", "nothing of the request is saved")

    def test_the_api_refuses_them_too(self):
        for prefix in (API, API.replace("/v1", "")):
            for name, value in (
                ("is_from_onboarding", True),
                ("additional_info", {"a": 1}),
                ("employee_user_id", self.report_user.pk),
            ):
                with self.subTest(prefix=prefix, field=name):
                    response = self.put(
                        "hr_manager",
                        [self.colleague],
                        prefix=prefix,
                        employee_data={name: value},
                    )
                    self.assertEqual(response.status_code, 400)
            self.put(
                "hr_manager",
                [self.colleague],
                prefix=prefix,
                employee_data={"is_active": False},
            )
        row = self.employee_row(self.colleague)
        self.assertTrue(row.is_active)
        self.assertFalse(row.is_from_onboarding)
        self.assertIsNone(row.additional_info)
        self.assertEqual(row.employee_user_id_id, self.colleague_user.pk)

    def test_values_pass_through_the_form_field(self):
        for name, value in (
            ("gender", "unknown"),
            ("dob", "not a date"),
            ("employee_work_info__email", "nope"),
            ("employee_work_info__department_id", "999999"),
        ):
            with self.subTest(field=name):
                response = self.post("hr_manager", [self.colleague], **{name: value})
                self.assertEqual(response.status_code, 302)
        response = self.put(
            "hr_manager", [self.colleague], employee_data={"gender": "unknown"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertNotEqual(self.employee_row(self.colleague).gender, "unknown")
        self.assertNotEqual(self.work(self.colleague).email, "nope")


class PermissionTests(BulkUpdateCase):
    def test_work_and_bank_fields_need_their_own_permission(self):
        self.post("employee", [self.colleague], employee_work_info__location="Moved")
        self.post(
            "employee", [self.colleague], employee_bank_details__bank_name="Moved"
        )
        self.post_list(
            "employee",
            [self.colleague],
            employee_work_info__location="Moved",
            employee_bank_details__bank_name="Moved",
        )
        response = self.put(
            "employee", [self.colleague], employee_work_info={"location": "Moved"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertNotEqual(self.work(self.colleague).location, "Moved")
        bank = self.bank(self.colleague)
        self.assertNotEqual(bank and bank.bank_name, "Moved")

    def test_the_employee_permission_is_enough_for_employee_fields(self):
        self.post("employee", [self.colleague], city="Kochi")
        self.assertEqual(self.employee_row(self.colleague).city, "Kochi")
        self.post_list("employee", [self.colleague], city="Paris")
        self.assertEqual(self.employee_row(self.colleague).city, "Paris")
        self.put("employee", [self.colleague], employee_data={"city": "Rome"})
        self.assertEqual(self.employee_row(self.colleague).city, "Rome")

    def test_nobody_updates_in_bulk_without_the_permission(self):
        for persona in ("colleague", "manager_of_one", "other_company_employee"):
            self.post(persona, [self.report], city="Kochi")
            self.put(persona, [self.report], employee_data={"city": "Kochi"})
        self.assertNotEqual(self.employee_row(self.report).city, "Kochi")

    def test_the_form_offers_only_what_the_user_may_write(self):
        from employee.bulk_update import offered_fields

        self.assertIn("employee_bank_details__branch", offered_fields(self.hr_user))
        offered = offered_fields(self.employee_user)
        self.assertIn("city", offered)
        self.assertFalse([name for name in offered if "__" in name])


class AccountTests(BulkUpdateCase):
    def test_accounts_with_more_privileges_are_skipped(self):
        both = [self.superuser, self.colleague]
        self.post("hr_manager", both, employee_work_info__location="Post")
        self.assertNotEqual(self.work(self.superuser).location, "Post")
        self.assertEqual(self.work(self.colleague).location, "Post")
        self.post_list("hr_manager", both, employee_work_info__location="List")
        self.assertNotEqual(self.work(self.superuser).location, "List")
        self.assertEqual(self.work(self.colleague).location, "List")
        response = self.put("hr_manager", both, employee_work_info={"location": "Put"})
        self.assertEqual(response.data["skipped"], [self.superuser.pk])
        self.assertNotEqual(self.work(self.superuser).location, "Put")
        self.assertEqual(self.work(self.colleague).location, "Put")

    def test_a_superuser_updates_everybody(self):
        self.post("superuser", [self.hr, self.superuser], city="Kochi")
        self.assertEqual(self.employee_row(self.hr).city, "Kochi")
        self.assertEqual(self.employee_row(self.superuser).city, "Kochi")


class SavingTests(BulkUpdateCase):
    def test_a_change_leaves_a_history_row(self):
        history = EmployeeWorkInformation.history.filter(
            employee_id=self.colleague.pk, location="Kochi"
        )
        self.post("hr_manager", [self.colleague], employee_work_info__location="Kochi")
        self.assertEqual(history.count(), 1)

    def test_bank_details_are_created_when_missing(self):
        EmployeeBankDetails._base_manager.filter(employee_id=self.colleague).delete()
        self.post(
            "hr_manager", [self.colleague], employee_bank_details__bank_name="Bank"
        )
        self.assertEqual(self.bank(self.colleague).bank_name, "Bank")

    def test_one_record_that_cannot_be_saved_does_not_stop_the_rest(self):
        Employee._base_manager.filter(pk=self.report.pk).update(phone="x")
        response = self.put(
            "hr_manager",
            [self.report, self.colleague],
            employee_data={"city": "Kochi"},
        )
        self.assertEqual(response.data["failed"], [self.report.pk])
        self.assertEqual(self.employee_row(self.colleague).city, "Kochi")
        self.assertNotEqual(self.employee_row(self.report).city, "Kochi")
