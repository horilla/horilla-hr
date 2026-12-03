"""
The models locations, IP networks and treatments are built from: the company they always belong to, the five
optional groups and the employees they can be assigned to, validation, and the promise that the tables that
already hold data are left exactly as they were.
"""

from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from base.models import AllowedNetwork, PunchTreatment
from geofencing.models import GeoLocation
from geofencing.tests.legacy_fixtures import fence, ip_rule
from geofencing.tests.people import Org, staff
from horilla.testkit import make_company


def site(company, name="Branch", **extra):
    values = {"latitude": 12.9, "longitude": 77.6, "radius_in_meters": 80}
    values.update(extra)
    return GeoLocation.objects.create(company_id=company, name=name, **values)


class ReachTests(TestCase):
    """Who a rule reaches: the whole company, named employees, groups that narrow, and any mix."""

    def setUp(self):
        self.company = make_company("Reach Co")
        self.other = make_company("Other Co", hq=False)
        self.org = Org()
        o = self.org
        self.ada = staff(
            self.company,
            "ada@r.test",
            "Ada",
            department=o.sales,
            position=o.rep,
            role=o.field,
            shift=o.day,
            work_type=o.office,
        )
        self.bob = staff(
            self.company,
            "bob@r.test",
            "Bob",
            department=o.sales,
            position=o.lead,
            role=o.desk,
            shift=o.night,
            work_type=o.office,
        )
        self.cy = staff(
            self.company,
            "cy@r.test",
            "Cy",
            department=o.ops,
            position=o.lead,
            role=o.desk,
            shift=o.night,
            work_type=o.remote,
        )
        self.bare = staff(self.company, "bare@r.test", "Bare")  # in no group at all
        self.stranger = staff(
            self.other, "stranger@r.test", "Stranger", department=o.sales
        )

    def reached(self, rule):
        return {
            e.get_full_name()
            for e in (self.ada, self.bob, self.cy, self.bare, self.stranger)
            if rule.applies_to(e)
        }

    def test_a_rule_with_nothing_assigned_reaches_the_whole_company_and_only_it(self):
        rule = site(self.company)
        self.assertFalse(rule.is_assigned())
        self.assertEqual(
            rule.applies_to_summary(), "Reach Co", "it applies to the company itself"
        )
        self.assertEqual(len(self.reached(rule)), 4)
        self.assertFalse(
            rule.applies_to(self.stranger),
            "an employee of another company is never reached",
        )

    def test_named_employees_alone_reach_only_them(self):
        rule = site(self.company)
        rule.employees.add(self.ada, self.bare)
        self.assertEqual(self.reached(rule), {"Ada Employee", "Bare Employee"})

    def test_each_group_on_its_own_reaches_the_members(self):
        o = self.org
        for field, value, expected in (
            ("departments", o.sales, {"Ada Employee", "Bob Employee"}),
            ("job_positions", o.lead, {"Bob Employee", "Cy Employee"}),
            ("job_roles", o.field, {"Ada Employee"}),
            ("shifts", o.night, {"Bob Employee", "Cy Employee"}),
            ("work_types", o.remote, {"Cy Employee"}),
        ):
            with self.subTest(group=field):
                rule = site(self.company, name=f"By {field}")
                getattr(rule, field).add(value)
                self.assertEqual(self.reached(rule), expected)

    def test_groups_narrow_each_other_an_employee_must_match_every_group_filled_in(
        self,
    ):
        rule = site(self.company)
        rule.departments.add(self.org.sales)
        rule.shifts.add(self.org.night)
        self.assertEqual(self.reached(rule), {"Bob Employee"})

    def test_several_values_of_one_group_are_alternatives(self):
        rule = site(self.company)
        rule.departments.add(self.org.sales, self.org.ops)
        self.assertEqual(
            self.reached(rule), {"Ada Employee", "Bob Employee", "Cy Employee"}
        )

    def test_a_named_employee_is_reached_even_outside_the_groups(self):
        rule = site(self.company)
        rule.departments.add(self.org.ops)
        rule.employees.add(self.ada)
        self.assertEqual(self.reached(rule), {"Cy Employee", "Ada Employee"})

    def test_an_employee_can_be_reached_by_many_rules(self):
        first = site(self.company, "First")
        first.employees.add(self.ada)
        second = site(self.company, "Second")
        second.departments.add(self.org.sales)
        third = site(self.company, "Third")
        third.shifts.add(self.org.night)
        names = {
            s.name
            for s in GeoLocation.objects.entire().prefetch_related(
                *GeoLocation.ASSIGNMENTS
            )
            if s.applies_to(self.ada)
        }
        self.assertEqual(names, {"First", "Second"})

    def test_an_employee_without_work_information_is_reached_by_nothing(self):
        from employee.models import EmployeeWorkInformation

        rule = site(self.company)
        EmployeeWorkInformation.objects.filter(employee_id=self.bare).delete()
        self.assertFalse(rule.applies_to(type(self.bare).objects.get(pk=self.bare.pk)))

    def test_the_summary_lists_each_group_filled_in(self):
        rule = site(self.company)
        rule.departments.add(self.org.sales)
        rule.work_types.add(self.org.office)
        rule.employees.add(self.cy)
        summary = rule.applies_to_summary()
        for text in ("Departments: Sales", "Work Types: Office", "Employees: "):
            self.assertIn(text, summary)

    def test_an_excluded_employee_is_never_reached(self):
        rule = site(self.company)
        rule.departments.add(self.org.sales)
        rule.excluded_employees.add(self.bob)
        self.assertEqual(self.reached(rule), {"Ada Employee"})

    def test_exclusion_beats_being_named(self):
        rule = site(self.company)
        rule.employees.add(self.ada, self.bob)
        rule.excluded_employees.add(self.bob)
        self.assertEqual(self.reached(rule), {"Ada Employee"})

    def test_a_rule_with_only_exclusions_reaches_the_rest_of_the_company(self):
        rule = site(self.company)
        rule.excluded_employees.add(self.cy)
        self.assertEqual(
            self.reached(rule), {"Ada Employee", "Bob Employee", "Bare Employee"}
        )
        self.assertFalse(
            rule.is_assigned(), "leaving people out does not narrow it to anyone"
        )

    def test_the_summary_names_who_is_left_out(self):
        rule = site(self.company)
        rule.departments.add(self.org.sales)
        rule.excluded_employees.add(self.bob)
        self.assertIn("Excluding: Bob Employee", rule.applies_to_summary())

    def test_a_rule_that_only_leaves_people_out_still_names_the_company(self):
        rule = site(self.company)
        rule.excluded_employees.add(self.cy)
        self.assertEqual(rule.applies_to_summary(), "Reach Co · Excluding: Cy Employee")

    def test_networks_and_treatments_reach_employees_the_same_way(self):
        network = AllowedNetwork.objects.create(
            company_id=self.company, label="n", network="198.51.100.0/24"
        )
        network.job_roles.add(self.org.desk)
        treatment = PunchTreatment.objects.create(
            company_id=self.company, mode=PunchTreatment.ANY
        )
        treatment.employees.add(self.bare)
        self.assertEqual(self.reached(network), {"Bob Employee", "Cy Employee"})
        self.assertEqual(self.reached(treatment), {"Bare Employee"})


class ValidationTests(TestCase):
    def setUp(self):
        self.company = make_company("Valid Co")

    def test_a_location_is_checked_offline_with_ranges(self):
        good = GeoLocation(
            company_id=self.company,
            name="Ok",
            latitude=-90,
            longitude=180,
            radius_in_meters=1,
        )
        good.full_clean()
        for field, value in (
            ("latitude", 91),
            ("latitude", -91),
            ("longitude", 181),
            ("radius_in_meters", 0),
        ):
            with self.subTest(field=field, value=value):
                bad = GeoLocation(
                    company_id=self.company,
                    name="Bad",
                    latitude=12,
                    longitude=77,
                    radius_in_meters=50,
                )
                setattr(bad, field, value)
                with self.assertRaises(ValidationError) as caught:
                    bad.full_clean()
                self.assertIn(field, caught.exception.message_dict)

    def test_saving_a_location_never_asks_the_online_geocoder(self):
        with patch("geofencing.models.Nominatim") as geocoder:
            site(self.company)
        geocoder.assert_not_called()

    def test_a_network_is_an_address_or_a_range(self):
        for value in ("203.0.113.5", "203.0.113.0/24", "2001:db8::/32", "2001:db8::1"):
            with self.subTest(value=value):
                AllowedNetwork(
                    company_id=self.company, label="n", network=value
                ).full_clean()
        for value in ("not-an-ip", "300.1.1.1", "203.0.113.0/99"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    AllowedNetwork(
                        company_id=self.company, label="n", network=value
                    ).full_clean()

    def test_a_treatment_starts_as_any_one_active_restriction_is_enough(self):
        treatment = PunchTreatment.objects.create(company_id=self.company)
        self.assertEqual(treatment.mode, PunchTreatment.ANY)
        self.assertEqual(PunchTreatment.DEFAULT_MODE, PunchTreatment.ANY)
        self.assertFalse(treatment.check_ip_on_mobile)
        self.assertFalse(treatment.is_assigned())

    def test_the_company_is_required_by_the_database_itself(self):
        for create in (
            lambda: GeoLocation.objects.create(
                name="x", latitude=1, longitude=1, radius_in_meters=5
            ),
            lambda: AllowedNetwork.objects.create(label="x", network="203.0.113.0/24"),
            lambda: PunchTreatment.objects.create(mode="all"),
        ):
            with self.subTest():
                with self.assertRaises(IntegrityError), transaction.atomic():
                    create()


class ExistingDataIsLeftAloneTests(TestCase):
    """The tables that already hold data keep exactly the columns they have."""

    LEGACY_COLUMNS = {
        "geofencing_geofencing": {
            "id": "bigint",
            "latitude": "double precision",
            "longitude": "double precision",
            "radius_in_meters": "integer",
            "start": "boolean",
            "company_id_id": "bigint",
        },
        "base_attendanceallowedip": {
            "id": "bigint",
            "is_enabled": "boolean",
            "additional_data": "jsonb",
            "company_id_id": "bigint",
        },
    }

    def test_the_legacy_tables_have_no_new_columns_and_no_changed_ones(self):
        with connection.cursor() as cursor:
            for table, expected in self.LEGACY_COLUMNS.items():
                cursor.execute(
                    "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = %s",
                    [table],
                )
                self.assertEqual(dict(cursor.fetchall()), expected, table)

    def test_removing_a_rule_never_touches_the_legacy_rows(self):
        company = make_company("Delete Co")
        legacy_fence, legacy_ip = fence(company), ip_rule(company)
        rule_site = site(company)
        network = AllowedNetwork.objects.create(
            company_id=company, label="n", network="203.0.113.0/24"
        )
        rule_site.delete()
        network.delete()
        self.assertTrue(type(legacy_fence).objects.filter(pk=legacy_fence.pk).exists())
        self.assertTrue(type(legacy_ip).objects.filter(pk=legacy_ip.pk).exists())

    def test_removing_a_company_removes_only_its_own_rules(self):
        mine, theirs = make_company("Mine Co"), make_company("Theirs Co", hq=False)
        gone, kept = site(mine, "Gone"), site(theirs, "Kept")
        mine.delete()
        self.assertFalse(GeoLocation.objects.entire().filter(pk=gone.pk).exists())
        self.assertTrue(GeoLocation.objects.entire().filter(pk=kept.pk).exists())
