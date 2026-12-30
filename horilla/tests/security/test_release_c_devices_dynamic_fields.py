"""
A dynamic field takes its own permission, a record model and an open form.

The app is optional: these tests run where it is installed.
"""

from unittest import mock, skipUnless

from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.urls import reverse

from employee.forms import EmployeeForm
from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.tests.security.base import SecurityProofCase

EMPLOYEE = "employee.models.Employee"
HTMX = {"HTTP_HX_REQUEST": "true"}


@skipUnless(apps.is_installed("dynamic_fields"), "dynamic_fields is not installed")
class DynamicFieldCase(SecurityProofCase):
    def setUp(self):
        from dynamic_fields.models import DynamicField

        self.model = DynamicField
        # the table change itself is not part of these rules
        patch = mock.patch("dynamic_fields.models.call_command")
        self.command = patch.start()
        self.addCleanup(patch.stop)

    def client_with(self, *permissions):
        from django.contrib.auth.models import Permission

        user = self.employee.employee_user_id
        user.user_permissions.set(
            Permission.objects.filter(
                codename__in=[name.split(".")[1] for name in permissions]
            )
        )
        return self.client_as("employee")


class PermissionTests(DynamicFieldCase):
    def add(self, client, model=EMPLOYEE, name="Grade"):
        self.command.reset_mock()
        client.post(
            f"{reverse('add-dynamic-field')}?df_model_path={model}",
            {"verbose_name": name, "type": "1"},
            **HTMX,
        )
        return self.command.called

    def test_adding_takes_the_permission_of_the_app(self):
        client = self.client_with("horilla_automations.change_mailautomation")
        self.assertFalse(self.add(client))
        self.assertFalse(self.add(self.client_with("dynamic_fields.view_dynamicfield")))
        self.assertTrue(self.add(self.client_with("dynamic_fields.add_dynamicfield")))

    def test_only_a_record_model_gets_a_field(self):
        client = self.client_as("superuser")
        user_model = type(self.superuser.employee_user_id)
        for model in (
            f"{user_model.__module__}.{user_model.__name__}",
            "django.contrib.auth.models.Group",
            "django.contrib.sessions.models.Session",
            "base.models.DynamicEmailConfiguration",
            "dynamic_fields.models.DynamicField",
            "no.such.Model",
            "",
        ):
            with self.subTest(model=model):
                self.assertFalse(self.add(client, model))
        self.assertTrue(self.add(client, "leave.models.LeaveRequest"))

    def test_the_rule_holds_for_every_way_to_validate(self):
        with self.assertRaises(ValidationError):
            self.model(
                model="django.contrib.auth.models.Group", verbose_name="A", type="1"
            ).clean()
        self.model(model=EMPLOYEE, verbose_name="A", type="1").clean()

    def test_editing_and_removing_take_their_own_permissions(self):
        row = self.model.objects.create(model=EMPLOYEE, verbose_name="Grade", type="1")
        edit = f"{reverse('edit-verbose-name', args=[row.pk])}?df_model_path={EMPLOYEE}"
        remove = reverse("remove-dynamic-field")

        def state(client):
            client.post(edit, {"verbose_name": "Level"}, **HTMX)
            client.post(remove, {"pk": row.pk})
            row.refresh_from_db()
            result = row.verbose_name, row.remove_column
            self.model.objects.filter(pk=row.pk).update(
                verbose_name="Grade", remove_column=False
            )
            return result

        for permissions, expected in (
            (["horilla_automations.change_mailautomation"], ("Grade", False)),
            (["dynamic_fields.add_dynamicfield"], ("Grade", False)),
            (["dynamic_fields.change_dynamicfield"], ("Level", False)),
            (["dynamic_fields.delete_dynamicfield"], ("Grade", True)),
        ):
            with self.subTest(permissions=permissions):
                self.assertEqual(state(self.client_with(*permissions)), expected)

    def test_removing_an_unknown_field_is_no_server_error(self):
        client = self.client_as("superuser")
        for value in ("", "x", "99999"):
            response = client.post(reverse("remove-dynamic-field"), {"pk": value})
            self.assertEqual(response.status_code, 404)


class FormTests(DynamicFieldCase):
    def setUp(self):
        super().setUp()
        self.model.objects.create(model=EMPLOYEE, verbose_name="Grade", type="1")

    def as_user(self, person):
        request = mock.Mock(user=person.employee_user_id, session={}, GET={})
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)

    def test_a_form_with_a_field_list_stays_as_it_is(self):
        class ShortForm(forms.ModelForm):
            class Meta:
                model = Employee
                fields = ["phone"]

        class OpenForm(ShortForm):
            dynamic_fields = True

        for _time in range(2):
            self.assertEqual(list(ShortForm().fields), ["phone"])
            form = OpenForm()
            self.assertEqual(list(form.fields), ["phone", "hdf_grade"])
            self.assertEqual(form._meta.fields, ["phone", "hdf_grade"])
        self.assertEqual(ShortForm._meta.fields, ["phone"])
        self.assertEqual(OpenForm._meta.fields, ["phone"])

    def test_the_forms_that_make_a_record_show_it(self):
        from helpdesk.forms import TicketForm
        from leave.forms import LeaveRequestCreationForm, UserLeaveRequestForm
        from recruitment.forms import (
            AddCandidateForm,
            ApplicationForm,
            CandidateCreationForm,
            StageChangeForm,
        )

        for path in (
            "recruitment.models.Candidate",
            "leave.models.LeaveRequest",
            "helpdesk.models.Ticket",
        ):
            self.model.objects.create(model=path, verbose_name="Grade", type="1")
        self.as_user(self.superuser)
        for form in (
            TicketForm,
            LeaveRequestCreationForm,
            CandidateCreationForm,
        ):
            with self.subTest(form=form.__name__):
                self.assertIn("hdf_grade", form().fields)
        for form in (UserLeaveRequestForm, AddCandidateForm):
            self.assertTrue(form.dynamic_fields)
        # the page for applicants and the forms for one change stay as they are
        for form in (ApplicationForm, StageChangeForm):
            with self.subTest(form=form.__name__):
                self.assertNotIn("hdf_grade", form().fields)

    def test_the_own_personnel_record_shows_it_read_only(self):
        self.as_user(self.employee)
        form = EmployeeForm(instance=self.employee)
        self.assertTrue(form.fields["hdf_grade"].disabled)
        self.assertFalse(form.fields["phone"].disabled)

    def test_whoever_keeps_the_record_can_fill_it(self):
        self.as_user(self.hr)
        self.assertFalse(
            EmployeeForm(instance=self.employee).fields["hdf_grade"].disabled
        )
        self.as_user(self.superuser)
        self.assertFalse(
            EmployeeForm(instance=self.superuser).fields["hdf_grade"].disabled
        )
        self.assertFalse(EmployeeForm().fields["hdf_grade"].disabled)
