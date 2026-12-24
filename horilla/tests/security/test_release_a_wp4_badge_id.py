"""The badge ID field of the "add user to the device" form: who may ask, and what comes back."""

from django.contrib.auth.models import Permission
from django.urls import reverse

from base.models import BiometricAttendance
from employee.models import Employee
from horilla.tests.security.base import SecurityProofCase

HX = {"HTTP_HX_REQUEST": "true"}


class BadgeIdTests(SecurityProofCase):
    def setUp(self):
        for company in (None, self.company_a, self.company_b):
            BiometricAttendance.objects.update_or_create(
                company_id=company, defaults={"is_installed": True}
            )
        self.set_badge(self.colleague, "BADGE-77")
        self.set_badge(self.employee, "BADGE-12")
        self.set_badge(self.other, "BADGE-99")

    def set_badge(self, employee, badge_id):
        Employee._base_manager.filter(pk=employee.pk).update(badge_id=badge_id)

    def ask(self, persona, employee):
        return self.client_as(persona).get(
            reverse("find-employee-badge-id"),
            {"employee": getattr(employee, "pk", employee)},
            **HX,
        )

    def allow_device_users(self, user):
        user.user_permissions.add(
            Permission.objects.get(codename="add_biometricemployees")
        )

    def test_somebody_elses_badge_id_is_not_given(self):
        for persona in ("employee", "manager_of_one", "hr_manager", "payroll_manager"):
            response = self.ask(persona, self.colleague)
            self.assertEqual(404, response.status_code, persona)
            self.assertNotContains(response, "BADGE-77", status_code=404)
        self.assertEqual(b"", self.ask("anonymous", self.colleague).content)

    def test_who_adds_device_users_gets_the_field_filled_in(self):
        self.allow_device_users(self.hr_user)
        for persona in ("hr_manager", "superuser"):
            response = self.ask(persona, self.colleague)
            self.assertContains(response, 'value="BADGE-77"')
            self.assertContains(response, 'id="id_user_id"')

    def test_the_permission_does_not_reach_another_company(self):
        self.allow_device_users(self.other_user)
        self.assertEqual(
            404, self.ask("other_company_employee", self.colleague).status_code
        )

    def test_own_badge_id(self):
        self.assertContains(self.ask("employee", self.employee), 'value="BADGE-12"')

    def test_an_id_that_does_not_exist_is_not_found(self):
        for value in (99999999, "abc", "1 or 1", "-1", "²"):
            self.assertEqual(404, self.ask("superuser", value).status_code, value)

    def test_no_employee_chosen_gives_an_empty_field(self):
        self.assertContains(self.ask("superuser", ""), 'value=""')

    def test_the_badge_id_is_text(self):
        self.set_badge(self.colleague, '"><b id="x">1</b>')
        response = self.ask("superuser", self.colleague)
        self.assertNotContains(response, '<b id="x">')
        self.assertContains(response, "&lt;b id=")
