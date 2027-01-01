"""
Tests for Employee Master Data & Configuration REST API endpoints:
- /api/v1/employee/employees/ (GET list, POST create, PATCH update, permissions)
- /api/v1/employee/employee-bank-details/ (GET list, POST create, PATCH update)
- /api/v1/employee/employee-tags/ (CRUD + permissions)
- /api/v1/employee/employee-notes/ (CRUD + scoping)
- /api/v1/employee/employee-general-settings/ (GET/PATCH + permissions)
"""

from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from employee.models import Employee, EmployeeBankDetails, EmployeeNote, EmployeeTag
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

    def test_employee_note_subject_cannot_read_edit_or_delete_own_notes(self):
        note = EmployeeNote.objects.create(
            employee_id=self.plain_emp,
            description="Performance warning",
            updated_by=self.admin_emp,
        )

        # Subject of the note cannot list, retrieve, edit, or delete it
        api = APIClient()
        api.force_authenticate(user=self.plain)
        list_res = api.get("/api/v1/employee/employee-notes/")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.json()["results"], [])

        self.assertEqual(
            api.get(f"/api/v1/employee/employee-notes/{note.pk}/").status_code, 404
        )
        self.assertEqual(
            api.patch(
                f"/api/v1/employee/employee-notes/{note.pk}/",
                {"description": "Rewritten by subject"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            api.put(
                f"/api/v1/employee/employee-notes/{note.pk}/",
                {"employee_id": self.plain_emp.pk, "description": "Rewritten"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            api.delete(f"/api/v1/employee/employee-notes/{note.pk}/").status_code, 403
        )
        note.refresh_from_db()
        self.assertEqual(note.description, "Performance warning")

        # Even a non-superuser user with note permissions cannot view/edit/delete
        # notes written about themselves (matching web UI note_accessibility).
        hr_user = make_user("hr_note_user", password="x", is_superuser=False)
        hr_emp = make_employee(
            company=self.company, email="hr_note@master.test", user=hr_user
        )
        perms = Permission.objects.filter(
            content_type__app_label="employee",
            codename__in=[
                "view_employeenote",
                "change_employeenote",
                "delete_employeenote",
            ],
        )
        hr_user.user_permissions.add(*perms)
        own_note = EmployeeNote.objects.create(
            employee_id=hr_emp,
            description="Private HR review",
            updated_by=self.admin_emp,
        )
        api.force_authenticate(user=hr_user)
        hr_list = api.get("/api/v1/employee/employee-notes/").json()["results"]
        self.assertNotIn(own_note.pk, [item["id"] for item in hr_list])
        self.assertEqual(
            api.get(f"/api/v1/employee/employee-notes/{own_note.pk}/").status_code,
            404,
        )
        self.assertEqual(
            api.patch(
                f"/api/v1/employee/employee-notes/{own_note.pk}/",
                {"description": "Tampered"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            api.delete(f"/api/v1/employee/employee-notes/{own_note.pk}/").status_code,
            403,
        )

    def test_employee_note_updated_by_always_set_from_request_user(self):
        # Set up reporting manager for plain_emp
        manager_user = make_user("note_manager", password="x", is_superuser=False)
        manager_emp = make_employee(
            company=self.company, email="mgr@master.test", user=manager_user
        )
        wi = self.plain_emp.employee_work_info
        wi.reporting_manager_id = manager_emp
        wi.save()

        api = APIClient()
        api.force_authenticate(user=self.admin)

        # Client tries to spoof updated_by as plain_emp; server must override with admin_emp
        res = api.post(
            "/api/v1/employee/employee-notes/",
            {
                "employee_id": self.plain_emp.pk,
                "description": "Created by admin",
                "updated_by": self.plain_emp.pk,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        note = EmployeeNote.objects.get(pk=res.json()["id"])
        self.assertEqual(note.updated_by_id, self.admin_emp.pk)

        # Manager updates note and tries to spoof updated_by; server sets manager_emp
        api.force_authenticate(user=manager_user)
        patch_res = api.patch(
            f"/api/v1/employee/employee-notes/{note.pk}/",
            {"description": "Updated by manager", "updated_by": self.plain_emp.pk},
            format="json",
        )
        self.assertEqual(patch_res.status_code, 200)
        note.refresh_from_db()
        self.assertEqual(note.updated_by_id, manager_emp.pk)
