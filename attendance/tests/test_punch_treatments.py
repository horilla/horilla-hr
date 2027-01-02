"""
The Punch Treatments page: every employee with their treatment, changed from the row or in bulk, filtered and
grouped; what is set there is what the punch decision then uses.
"""

import json

from django.urls import reverse

from attendance.methods.punch_restrictions import OUTSIDE, evaluate_punch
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

    def test_by_treatment_where_an_employee_with_none_set_has_the_default(self):
        self.set(self.ada, PunchTreatment.ALL)
        self.assertEqual(self.names(treatment="all"), {"Ada Employee"})
        self.assertEqual(self.names(treatment="any"), {"Bob Employee"})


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
        bulk = self.rows().context["bulk_path"]
        return "/" + bulk, "/" + bulk.replace("get-bulk-update", "post-bulk-update", 1)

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
        bulk = self.rows().context["bulk_path"]
        self.client.post(
            "/" + bulk.replace("get-bulk-update", "post-bulk-update", 1),
            {"instance_ids": json.dumps([self.ada.pk, self.nobody.pk]), "mode": "none"},
            **HX,
        )
        self.assertEqual(
            list(EmployeePunchTreatment.objects.values_list("employee_id", flat=True)),
            [self.ada.pk],
        )
