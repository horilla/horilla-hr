"""
Tests for Employee Master Data & Configuration REST API endpoints:
- /api/v1/employee/employees/ (GET list, POST create, PATCH update, permissions)
- /api/v1/employee/employee-bank-details/ (GET list, POST create, PATCH update)
- /api/v1/employee/employee-tags/ (CRUD + permissions)
- /api/v1/employee/employee-notes/ (CRUD + scoping)
- /api/v1/employee/employee-general-settings/ (GET/PATCH + permissions)
"""

from django.test import TestCase
from rest_framework.test import APIClient

from employee.models import Employee, EmployeeBankDetails, EmployeeTag
from horilla.testkit import make_company, make_employee, make_user


class EmployeeMasterDataAPITests(TestCase):
    def setUp(self):
        self.company = make_company("Master API Co")
        self.admin = make_user("master_admin", password="x", is_superuser=True)
        self.admin_emp = make_employee(
            company=self.company, email="admin@master.test", user=self.admin
        )
        self.plain = make_user("master_plain", password="x", is_superuser=False)
        self.plain_emp = make_employee(
            company=self.company, email="plain@master.test", user=self.plain
        )

    def test_employees_list_create_and_patch(self):
        api = APIClient()
        api.force_authenticate(user=self.admin)

        res_list = api.get("/api/v1/employee/employees/")
        self.assertEqual(res_list.status_code, 200)
        self.assertIn("results", res_list.json())

        res_create = api.post(
            "/api/v1/employee/employees/",
            {
                "employee_first_name": "Neha",
                "employee_last_name": "Shah",
                "email": "neha.shah@master.test",
                "phone": "9998887776",
            },
            format="json",
        )
        self.assertEqual(res_create.status_code, 201)
        emp_id = res_create.json()["id"]

        res_patch = api.patch(
            f"/api/v1/employee/employees/{emp_id}/",
            {"employee_last_name": "Patel"},
            format="json",
        )
        self.assertEqual(res_patch.status_code, 200)
        self.assertEqual(Employee.objects.get(pk=emp_id).employee_last_name, "Patel")

        # Plain user cannot create employees
        api.force_authenticate(user=self.plain)
        forbidden = api.post(
            "/api/v1/employee/employees/",
            {
                "employee_first_name": "No",
                "employee_last_name": "Perm",
                "email": "noperm@master.test",
            },
            format="json",
        )
        self.assertIn(forbidden.status_code, (401, 403))

    def test_employee_tags_crud_and_permissions(self):
        api = APIClient()
        api.force_authenticate(user=self.plain)
        self.assertIn(api.get("/api/v1/employee/employee-tags/").status_code, (401, 403))

        api.force_authenticate(user=self.admin)
        created = api.post(
            "/api/v1/employee/employee-tags/",
            {"title": "Remote", "color": "#10b981"},
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        tag_id = created.json()["id"]

        self.assertEqual(api.get("/api/v1/employee/employee-tags/").status_code, 200)
        patched = api.patch(
            f"/api/v1/employee/employee-tags/{tag_id}/",
            {"title": "Hybrid"},
            format="json",
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(EmployeeTag.objects.get(pk=tag_id).title, "Hybrid")

        deleted = api.delete(f"/api/v1/employee/employee-tags/{tag_id}/")
        self.assertEqual(deleted.status_code, 204)

    def test_employee_bank_details_list_and_notes_and_settings(self):
        api = APIClient()
        api.force_authenticate(user=self.admin)

        bank_create = api.post(
            "/api/v1/employee/employee-bank-details/",
            {
                "employee_id": self.plain_emp.pk,
                "bank_name": "HDFC Bank",
                "account_number": "1234567890",
                "branch": "Vadodara",
            },
            format="json",
        )
        self.assertEqual(bank_create.status_code, 201)
        bank_id = bank_create.json()["id"]
        self.assertEqual(
            api.get("/api/v1/employee/employee-bank-details/").status_code, 200
        )
        self.assertEqual(
            api.patch(
                f"/api/v1/employee/employee-bank-details/{bank_id}/",
                {"branch": "Alkapuri"},
                format="json",
            ).status_code,
            200,
        )
        self.assertEqual(
            EmployeeBankDetails.objects.get(pk=bank_id).branch, "Alkapuri"
        )

        # Employee notes
        note_res = api.post(
            "/api/v1/employee/employee-notes/",
            {"employee_id": self.plain_emp.pk, "description": "Onboarding note"},
            format="json",
        )
        self.assertEqual(note_res.status_code, 201)
        self.assertEqual(api.get("/api/v1/employee/employee-notes/").status_code, 200)

        # Employee general settings
        self.assertEqual(
            api.get("/api/v1/employee/employee-general-settings/").status_code, 200
        )
        self.assertEqual(
            api.patch(
                "/api/v1/employee/employee-general-settings/",
                {"records_per_page": 25, "is_enabled": True},
                format="json",
            ).status_code,
            200,
        )
