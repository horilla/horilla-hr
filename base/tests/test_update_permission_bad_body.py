"""A malformed body sent to update_permission is rejected without changing permissions."""

import json

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user


class UpdatePermissionBodyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Perm Body Co")
        cls.user = make_user("perm-body-admin", is_superuser=True)
        make_employee(
            company=company, email="perm-body-admin@test.horilla", user=cls.user
        )
        cls.staff = make_employee(company=company, email="perm-body-staff@test.horilla")
        cls.staff.employee_user_id.user_permissions.add(
            Permission.objects.get(codename="view_worktype")
        )

    def setUp(self):
        self.client.force_login(self.user)

    def _post(self, body, content_type="application/json"):
        return self.client.post(
            reverse("update-user-permission"),
            data=body,
            content_type=content_type,
            HTTP_HX_REQUEST="true",
        )

    def _codenames(self):
        return set(
            self.staff.employee_user_id.user_permissions.values_list(
                "codename", flat=True
            )
        )

    def test_invalid_body_returns_400_and_changes_nothing(self):
        cases = {
            "form encoded": (
                f"employee={self.staff.pk}",
                "application/x-www-form-urlencoded",
            ),
            "empty": ("", "application/json"),
            "list": ("[1]", "application/json"),
            "missing codename": (
                json.dumps(
                    {"employee": self.staff.pk, "permissions": [{"checked": True}]}
                ),
                "application/json",
            ),
            "missing checked": (
                json.dumps(
                    {
                        "employee": self.staff.pk,
                        "permissions": [{"codename": "view_worktype"}],
                    }
                ),
                "application/json",
            ),
            "non numeric employee": ('{"employee": "abc"}', "application/json"),
        }
        before = self._codenames()

        for name, (body, content_type) in cases.items():
            with self.subTest(name):
                response = self._post(body, content_type)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(self._codenames(), before)

    def test_valid_body_updates_permissions(self):
        response = self._post(
            json.dumps(
                {
                    "employee": self.staff.pk,
                    "permissions": [
                        {"codename": "view_worktype", "checked": False},
                        {"codename": "add_worktype", "checked": True},
                    ],
                }
            )
        )

        self.assertEqual(response.status_code, 200)
        codenames = self._codenames()
        self.assertIn("add_worktype", codenames)
        self.assertNotIn("view_worktype", codenames)
