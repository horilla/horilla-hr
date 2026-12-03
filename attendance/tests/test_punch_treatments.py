"""
The Punch Treatments page: every employee with their treatment, changed from the row or in bulk, filtered and
grouped; what is set there is what the punch decision then uses.
"""

import json

from django.contrib.auth.models import Permission
from django.urls import reverse

from attendance.methods.punch_restrictions import OUTSIDE, evaluate_punch
from attendance.punch_filters import PunchEmployeeFilter
from attendance.tests.test_punch_restrictions_settings import HX, SettingsBase
from base.models import AllowedNetwork, EmployeePunchTreatment, PunchTreatment
from employee.models import Employee
from geofencing.models import GeoLocation
from geofencing.tests.legacy_fixtures import fence, ip_rule
from horilla.testkit import make_employee, make_user
from horilla_auth.models import HorillaUser

LIST = reverse("punch-treatment-list")
ANY_TEXT = "Any One Active Restriction Is Enough"


class TreatmentBase(SettingsBase):
    def rows(self, **params):
        return self.client.get(LIST, params, **HX)

    def set(self, employee, mode):
        return self.client.post(
            reverse("punch-treatment-set", args=[employee.pk]), {"mode": mode}, **HX
        )


class ListTests(TreatmentBase):
    def test_it_lists_the_selected_companys_active_employees_with_the_default_treatment(
        self,
    ):
        body = self.rows().content.decode()
        for name in ("Ada Employee", "Bob Employee"):
            self.assertIn(name, body)
        self.assertNotIn("Zed Employee", body, "another company")
        self.assertIn(
            f'<option value="any" selected>{ANY_TEXT}</option>',
            body.replace("\n", "").replace("    ", ""),
        )

    def test_all_companies_lists_everyone(self):
        self.select(None)
        self.assertContains(self.rows(), "Zed Employee")

    def test_an_employee_who_left_is_not_listed(self):
        Employee.objects.filter(pk=self.bob.pk).update(is_active=False)
        self.assertNotContains(self.rows(), "Bob Employee")

    def test_the_columns_are_name_badge_department_and_treatment(self):
        body = self.rows().content.decode()
        for heading in ("Name", "Badge ID", "Department", "Treatment"):
            self.assertIn(heading, body)

    def test_a_row_shows_the_treatment_that_was_set(self):
        self.set(self.ada, PunchTreatment.NONE)
        body = (
            self.rows(name_or_badge="Ada")
            .content.decode()
            .replace("\n", "")
            .replace("    ", "")
        )
        self.assertIn('<option value="none" selected>No Restriction</option>', body)

    def test_it_is_paged(self):
        for number in range(25):
            make_employee(company=self.company, email=f"extra{number}@s.test")
        page = self.rows()
        self.assertEqual(page.context["queryset"].paginator.per_page, 20)
        self.assertGreater(page.context["queryset"].paginator.num_pages, 1)
        second = self.rows(page=2)
        self.assertEqual(second.status_code, 200)

    def test_the_page_mounts_the_nav_and_the_list(self):
        response = self.client.get(reverse("punch-treatments"))
        self.assertContains(response, reverse("punch-treatment-nav"))
        self.assertContains(response, reverse("punch-treatment-list"))
        self.assertContains(response, 'id="listContainer"')

    def test_nobody_without_the_permission_may_open_it(self):
        plain = make_user("plain_t", password="x")
        make_employee(company=self.company, email="plain_t@s.test", user=plain)
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(plain)
        self.select(self.company)
        self.assertEqual(self.rows().status_code, 403)
        self.assertEqual(
            self.client.get(reverse("punch-treatment-nav"), **HX).status_code, 403
        )
        self.assertEqual(self.set(self.ada, "all").status_code, 403)

    def test_the_geolocation_permission_alone_is_not_enough(self):
        user = make_user("geo_only", password="x")
        make_employee(company=self.company, email="geo_only@s.test", user=user)
        user.user_permissions.add(Permission.objects.get(codename="add_geofencing"))
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(type(user).objects.get(pk=user.pk))
        self.select(self.company)
        self.assertEqual(self.rows().status_code, 403)


class FilterTests(TreatmentBase):
    def names(self, **params):
        body = self.rows(**params).content.decode()
        return {
            name
            for name in ("Ada Employee", "Bob Employee", "Zed Employee")
            if name in body
        }

    def test_by_name_or_badge(self):
        self.select(None)
        self.assertEqual(self.names(name_or_badge="Ada"), {"Ada Employee"})
        self.assertEqual(
            self.names(name_or_badge="Ada, Zed"), {"Ada Employee", "Zed Employee"}
        )

    def test_by_department(self):
        self.assertEqual(
            self.names(employee_work_info__department_id=self.org.sales.pk),
            {"Ada Employee"},
        )
        self.assertEqual(
            self.names(employee_work_info__department_id=self.org.ops.pk),
            {"Bob Employee"},
        )

    def test_by_shift(self):
        self.assertEqual(
            self.names(employee_work_info__shift_id=self.org.night.pk), {"Bob Employee"}
        )

    def test_by_employee(self):
        self.assertEqual(self.names(employee_id=self.bob.pk), {"Bob Employee"})

    def test_by_treatment_where_an_employee_with_none_set_has_the_default(self):
        self.set(self.ada, PunchTreatment.ALL)
        self.assertEqual(self.names(treatment="all"), {"Ada Employee"})
        self.assertEqual(self.names(treatment="any"), {"Bob Employee"})

    def test_every_pick_list_is_searched_on_the_server(self):
        ajax = PunchEmployeeFilter.ajax_fields
        for field in (
            "employee_id",
            "employee_work_info__company_id",
            "employee_work_info__department_id",
            "employee_work_info__job_position_id",
            "employee_work_info__job_role_id",
            "employee_work_info__shift_id",
            "employee_work_info__work_type_id",
        ):
            with self.subTest(field=field):
                self.assertIn(field, ajax)
                self.assertTrue(ajax[field]["key"].startswith("punch-"))

    def test_the_nav_offers_the_search_and_the_filter_as_a_panel_only(self):
        response = self.client.get(reverse("punch-treatment-nav"), **HX)
        self.assertContains(response, "modernFilterPanel")
        self.assertNotContains(
            response,
            "data-max-levels",
            msg_prefix="only search and filter, no grouping",
        )


class SetTests(TreatmentBase):
    def test_one_employee_can_be_given_a_treatment_from_the_row(self):
        response = self.set(self.ada, PunchTreatment.LOCATION_ONLY)
        self.assertEqual(response.status_code, 200)
        self.assertIn("punchTreatmentSaved", response["HX-Trigger"])
        self.assertEqual(
            EmployeePunchTreatment.objects.get(employee_id=self.ada).mode,
            PunchTreatment.LOCATION_ONLY,
        )

    def test_changing_it_again_updates_the_same_record(self):
        self.set(self.ada, PunchTreatment.ALL)
        self.set(self.ada, PunchTreatment.NONE)
        self.assertEqual(
            EmployeePunchTreatment.objects.filter(employee_id=self.ada).count(), 1
        )
        self.assertEqual(
            EmployeePunchTreatment.objects.get(employee_id=self.ada).mode,
            PunchTreatment.NONE,
        )

    def test_a_treatment_that_is_not_in_the_list_is_refused(self):
        self.assertEqual(self.set(self.ada, "whatever").status_code, 400)
        self.assertFalse(EmployeePunchTreatment.objects.exists())

    def test_another_companys_employee_cannot_be_changed_while_a_company_is_selected(
        self,
    ):
        self.assertEqual(self.set(self.zed, PunchTreatment.NONE).status_code, 404)
        self.assertFalse(EmployeePunchTreatment.objects.exists())
        self.select(None)
        self.assertEqual(self.set(self.zed, PunchTreatment.NONE).status_code, 200)

    def test_it_only_takes_post(self):
        self.assertEqual(
            self.client.get(
                reverse("punch-treatment-set", args=[self.ada.pk]), **HX
            ).status_code,
            405,
        )

    def test_what_is_set_is_what_the_punch_decision_uses(self):
        fence(self.company)
        ip_rule(self.company)
        where = ("40.0", "-74.0")
        ada = Employee.objects.get(pk=self.ada.pk)

        def punch(employee):
            return evaluate_punch(
                employee,
                fence_company=self.company,
                ip_company=self.company,
                latitude=where[0],
                longitude=where[1],
                ip="203.0.113.10",
            )

        self.assertTrue(
            punch(ada).allowed, "by default the network being right is enough"
        )
        self.set(self.ada, PunchTreatment.ALL)
        self.assertEqual(punch(Employee.objects.get(pk=self.ada.pk)).reason, OUTSIDE)
        self.set(self.ada, PunchTreatment.NONE)
        self.assertTrue(punch(Employee.objects.get(pk=self.ada.pk)).allowed)


class BulkTests(TreatmentBase):
    def paths(self):
        response = self.rows()
        session = self.client.session.session_key
        return (
            "/" + response.context["bulk_path"],
            f"/post-bulk-update-punch-employee-treatments-{session}/",
        )

    def test_the_update_button_is_among_the_select_buttons(self):
        body = self.rows().content.decode()
        self.assertIn("bulk_udate_punch-employee-treatments", body)
        self.assertNotIn("punchBulkTreatment", body, "no separate action for it")

    def test_the_form_names_how_many_are_selected_and_can_be_closed(self):
        form_path, _ = self.paths()
        response = self.client.post(
            form_path, {"instance_ids": json.dumps([self.ada.pk, self.bob.pk])}, **HX
        )
        body = response.content.decode()
        self.assertIn("(2 Employees)", body)
        self.assertIn("oh-modal__close--custom", body)
        for label in dict(PunchTreatment.MODE_CHOICES).values():
            self.assertIn(str(label), body)

    def test_the_treatment_chosen_goes_to_every_employee_selected(self):
        _, post_path = self.paths()
        response = self.client.post(
            post_path,
            {
                "instance_ids": json.dumps([self.ada.pk, self.bob.pk]),
                "mode": PunchTreatment.NONE,
            },
            **HX,
        )
        self.assertIn("reload-record", response.content.decode())
        self.assertEqual(
            set(EmployeePunchTreatment.objects.values_list("employee_id", "mode")),
            {(self.ada.pk, PunchTreatment.NONE), (self.bob.pk, PunchTreatment.NONE)},
        )

    def test_those_who_already_had_one_are_changed_not_doubled(self):
        self.set(self.ada, PunchTreatment.ALL)
        _, post_path = self.paths()
        self.client.post(
            post_path,
            {
                "instance_ids": json.dumps([self.ada.pk, self.bob.pk]),
                "mode": "location",
            },
            **HX,
        )
        self.assertEqual(EmployeePunchTreatment.objects.count(), 2)
        self.assertEqual(
            set(EmployeePunchTreatment.objects.values_list("mode", flat=True)),
            {"location"},
        )

    def test_another_companys_employees_in_the_selection_are_left_alone(self):
        _, post_path = self.paths()
        self.client.post(
            post_path,
            {"instance_ids": json.dumps([self.ada.pk, self.zed.pk]), "mode": "none"},
            **HX,
        )
        self.assertEqual(
            list(EmployeePunchTreatment.objects.values_list("employee_id", flat=True)),
            [self.ada.pk],
        )

    def test_a_treatment_that_is_not_in_the_list_changes_nothing(self):
        _, post_path = self.paths()
        self.client.post(
            post_path,
            {"instance_ids": json.dumps([self.ada.pk]), "mode": "bogus"},
            **HX,
        )
        self.assertFalse(EmployeePunchTreatment.objects.exists())

    def test_nothing_selected_changes_nothing(self):
        _, post_path = self.paths()
        self.client.post(post_path, {"instance_ids": "[]", "mode": "none"}, **HX)
        self.assertFalse(EmployeePunchTreatment.objects.exists())


class EmployeeWithNoCompanyListTests(TreatmentBase):
    """Nobody without a company is listed: no place or network can reach them."""

    def setUp(self):
        super().setUp()
        from employee.models import EmployeeWorkInformation
        from geofencing.tests.people import staff

        self.nobody = staff(self.company, "nobody@s.test", "Nobody")
        EmployeeWorkInformation.objects.filter(employee_id=self.nobody).update(
            company_id=None
        )

    def test_the_treatment_list_does_not_show_them(self):
        self.select(None)
        body = self.rows().content.decode()
        self.assertIn("Ada Employee", body)
        self.assertNotIn("Nobody Employee", body)

    def test_a_treatment_cannot_be_set_for_them(self):
        self.select(None)
        self.assertEqual(self.set(self.nobody, PunchTreatment.NONE).status_code, 404)
        self.assertFalse(EmployeePunchTreatment.objects.exists())

    def test_a_bulk_update_leaves_them_out(self):
        self.select(None)
        response = self.rows()
        session = self.client.session.session_key
        self.client.post(
            f"/post-bulk-update-punch-employee-treatments-{session}/",
            {"instance_ids": json.dumps([self.ada.pk, self.nobody.pk]), "mode": "none"},
            **HX,
        )
        self.assertEqual(
            list(EmployeePunchTreatment.objects.values_list("employee_id", flat=True)),
            [self.ada.pk],
        )

    def test_the_employee_picker_of_the_filter_does_not_offer_them(self):
        from attendance.punch_filters import PunchEmployeeFilter

        queryset = PunchEmployeeFilter.ajax_fields["employee_id"]["queryset_fn"](None)
        self.assertNotIn(self.nobody.pk, set(queryset.values_list("pk", flat=True)))
        self.assertIn(self.ada.pk, set(queryset.values_list("pk", flat=True)))
