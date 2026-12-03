"""
The Punch Restrictions settings: a Create button and the instances created (no standing form), the three-step
form, the company that every rule must have, the optional groups and employees, the company defaults edited
in place, who may use them, and company isolation.
"""

import json
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from attendance.methods.punch_restrictions import evaluate_punch
from attendance.views.punch_restrictions import _rule_entries
from base.models import AllowedNetwork, AttendanceAllowedIP, Department, PunchTreatment
from geofencing.models import GeoFencing, GeoFencingScope, GeoLocation
from geofencing.tests.legacy_fixtures import fence, ip_rule, snapshot
from geofencing.tests.people import Org, staff
from horilla.testkit import make_company, make_employee, make_user
from horilla_auth.models import HorillaUser

HX = {"HTTP_HX_REQUEST": "true"}
GEOFENCING, IP, TREATMENTS = (
    reverse(n)
    for n in ("geofencing-settings", "ip-restriction-settings", "punch-treatments")
)


class SettingsBase(TestCase):
    def setUp(self):
        self.company = make_company("Settings Co")
        self.other = make_company("Other Co", hq=False)
        self.admin = make_user("settings_admin", password="x", is_superuser=True)
        make_employee(company=self.company, email="admin@s.test", user=self.admin)
        self.org = Org()
        o = self.org
        self.ada = staff(
            self.company, "ada@s.test", "Ada", department=o.sales, shift=o.day
        )
        self.bob = staff(
            self.company, "bob@s.test", "Bob", department=o.ops, shift=o.night
        )
        self.zed = staff(self.other, "zed@s.test", "Zed", department=o.sales)
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(self.admin)
        self.select(self.company)

    def listing(self, kind):
        """The list of one kind, as the page loads it."""
        return self.client.get(reverse("punch-rule-list", args=[kind]), **HX)

    def select(self, company):
        session = self.client.session
        session["selected_company"] = "all" if company is None else str(company.pk)
        session.save()

    def form(self, kind, pk=None):
        return reverse("punch-rule-form", args=[kind] if pk is None else [kind, pk])

    def save(self, kind, data, pk=None):
        return self.client.post(self.form(kind, pk), data, **HX)

    def delete(self, kind, pk):
        return self.client.post(reverse("punch-rule-delete", args=[kind, pk]), **HX)

    def location(self, **extra):
        return {
            "company_id": self.company.pk,
            "name": "Branch",
            "latitude": "28.61",
            "longitude": "77.20",
            "radius_in_meters": "150",
            "is_active": "on",
            **extra,
        }

    def network(self, **extra):
        return {
            "company_id": self.company.pk,
            "label": "Branch Wi-Fi",
            "network": "198.51.100.0/24",
            "is_active": "on",
            **extra,
        }

    def treatment(self, **extra):
        return {
            "company_id": self.company.pk,
            "mode": PunchTreatment.ANY,
            "is_active": "on",
            **extra,
        }


class PageTests(SettingsBase):
    def test_each_page_is_a_create_button_and_a_list_with_no_standing_form(self):
        for url, kind in (
            (GEOFENCING, "location"),
            (IP, "network"),
            (TREATMENTS, "treatment"),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'id="punch-section-{kind}"')
                if kind == "treatment":
                    # the employees with their treatment, not a list of entries to create
                    self.assertContains(response, reverse("punch-treatment-nav"))
                    self.assertContains(response, reverse("punch-treatment-list"))
                    continue
                self.assertContains(
                    response,
                    reverse("punch-rule-nav", args=[kind]),
                    msg_prefix="the Horilla nav bar",
                )
                self.assertContains(
                    response,
                    reverse("punch-rule-list", args=[kind]),
                    msg_prefix="the Horilla list view",
                )
                nav = self.client.get(reverse("punch-rule-nav", args=[kind]), **HX)
                self.assertContains(
                    nav,
                    reverse("punch-rule-form", args=[kind]),
                    msg_prefix="the Create button",
                )
                for other in {"location", "network", "treatment"} - {kind}:
                    self.assertNotContains(response, f'id="punch-section-{other}"')

    def test_a_change_reloads_only_the_list_not_the_page(self):
        body = self.client.get(GEOFENCING).content.decode()
        self.assertIn("punchListChanged", body, "the page listens for it")
        self.assertIn(
            "reload-record",
            self.listing("location").content.decode(),
            "the list can reload itself",
        )
        response = self.save("location", self.location())
        self.assertEqual(response["HX-Trigger"], "punchListChanged")
        self.assertNotIn("HX-Refresh", response)
        self.assertEqual(response.content, b"")

    def test_removing_an_entry_does_it_too(self):
        self.save("location", self.location())
        response = self.delete("location", GeoLocation.objects.get().pk)
        self.assertEqual(response["HX-Trigger"], "punchListChanged")
        self.assertNotIn("HX-Refresh", response)

    def test_the_old_default_forms_are_gone_from_the_pages(self):
        self.assertNotContains(self.client.get(GEOFENCING), reverse("geo-config"))
        ip = self.client.get(IP)
        self.assertNotContains(ip, reverse("enable-ip-restriction"))
        self.assertNotContains(ip, reverse("create-allowed-ip"))

    def test_the_attendance_rules_page_carries_neither_card(self):
        response = self.client.get(reverse("attendance-rule-view"))
        self.assertNotContains(response, reverse("enable-ip-restriction"))
        self.assertNotContains(response, reverse("geo-config"))
        self.assertContains(response, "Check In/Check Out")

    def test_the_menu_links_to_the_three_pages(self):
        response = self.client.get(reverse("attendance-rule-view"))
        for url in (GEOFENCING, IP, TREATMENTS):
            self.assertContains(response, f'href="{url}"')

    def test_created_instances_are_listed_with_company_details_and_who_they_reach(self):
        rule = GeoLocation.objects.create(
            company_id=self.company,
            name="Branch",
            latitude=28.61,
            longitude=77.2,
            radius_in_meters=150,
        )
        rule.departments.add(self.org.sales)
        rule.employees.add(self.bob)
        response = self.listing("location")
        for text in ("Branch", "Settings Co", "28.61, 77.2", "150 m"):
            self.assertContains(response, text)
        self.assertContains(
            response, "2 Employees", msg_prefix="Ada (the department) and Bob (picked)"
        )
        self.assertEqual(
            _rule_entries("location", self.company)[0]["applies_to"].strip(),
            "Departments: Sales · Employees: Bob Employee",
        )
        self.assertContains(
            response, "fixed-table", msg_prefix="drawn by the Horilla list view"
        )

    def test_a_rule_that_reaches_the_whole_company_names_the_company_not_a_phrase(self):
        GeoLocation.objects.create(
            company_id=self.company,
            name="Plain",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        self.assertEqual(
            _rule_entries("location", self.company)[0]["applies_to"], "Settings Co"
        )
        self.assertNotContains(self.listing("location"), "Whole Company")

    def test_the_company_defaults_are_listed_as_default_rows(self):
        fence(self.company, radius=250)
        ip_rule(self.company, allowed=("203.0.113.0/24", "198.51.100.7"))
        geo = self.listing("location")
        self.assertContains(geo, "Default Location")
        self.assertContains(geo, "250 m")
        ip = self.listing("network")
        self.assertContains(ip, "Default IP List")
        self.assertContains(ip, "203.0.113.0/24, 198.51.100.7")

    def test_an_empty_switched_off_default_ip_list_is_not_listed(self):
        ip_rule(self.company, enabled=False, allowed=())
        self.assertNotContains(self.listing("network"), "Default IP List")

    def test_only_the_selected_companys_rules_are_listed_and_all_lists_everyone(self):
        GeoLocation.objects.create(
            company_id=self.company,
            name="Mine",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        GeoLocation.objects.create(
            company_id=self.other,
            name="Theirs",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        listed = self.listing("location")
        self.assertContains(listed, "Mine")
        self.assertNotContains(listed, "Theirs")
        self.select(None)
        everyone = self.listing("location")
        self.assertContains(everyone, "Mine")
        self.assertContains(everyone, "Theirs")

    def test_a_user_without_the_permissions_cannot_open_any_page(self):
        plain = make_user("plain_user", password="x")
        make_employee(company=self.company, email="plain@s.test", user=plain)
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(plain)
        self.select(self.company)
        for url in (GEOFENCING, IP, TREATMENTS):
            self.assertEqual(self.client.get(url).status_code, 302, url)
        for kind in ("location", "network", "treatment"):
            self.assertEqual(self.listing(kind).status_code, 403, kind)

    def test_a_user_with_only_the_attendance_permission_gets_ip_and_treatments_not_geofencing(
        self,
    ):
        user = make_user("attendance_user", password="x")
        make_employee(company=self.company, email="att@s.test", user=user)
        user.user_permissions.add(
            Permission.objects.get(
                codename="add_attendance", content_type__app_label="attendance"
            )
        )
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(type(user).objects.get(pk=user.pk))
        self.select(self.company)
        self.assertEqual(self.client.get(IP).status_code, 200)
        self.assertEqual(self.client.get(TREATMENTS).status_code, 200)
        self.assertEqual(self.client.get(GEOFENCING).status_code, 302)
        self.assertEqual(self.listing("network").status_code, 200)
        self.assertEqual(self.listing("location").status_code, 403)

    def test_the_applies_to_column_counts_the_employees_reached(self):
        GeoLocation.objects.create(
            company_id=self.company,
            name="Plain",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        everyone = _rule_entries("location", self.company)[0]["reach"]
        self.assertEqual(everyone, 3, "the admin, Ada and Bob; Zed is another company")
        self.assertContains(self.listing("location"), "3 Employees")

    def test_one_employee_is_counted_in_the_singular(self):
        rule = GeoLocation.objects.create(
            company_id=self.company,
            name="One",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        rule.employees.add(self.ada)
        listed = self.listing("location")
        self.assertContains(listed, "1 Employee")
        self.assertNotContains(listed, "1 Employees")

    def test_a_default_row_counts_the_companys_employees(self):
        fence(self.company)
        self.assertContains(self.listing("location"), "3 Employees")

    def test_a_row_opens_its_form_on_click_and_has_the_standard_action_buttons(self):
        rule = GeoLocation.objects.create(
            company_id=self.company,
            name="Click",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        body = self.listing("location").content.decode()
        self.assertIn(
            f'hx-get="{reverse("punch-rule-form", args=["location", rule.pk])}"', body
        )
        self.assertIn('hx-trigger="click"', body)
        self.assertIn("oh-btn oh-btn--light-bkg oh-btn--sq-sm", body)
        self.assertIn("oh-btn oh-btn--danger oh-btn--sq-sm", body)
        self.assertIn(
            "event.stopPropagation()",
            body,
            "an action button does not also open the row",
        )

    def test_a_default_row_opens_the_default_form(self):
        default = fence(self.company)
        body = self.listing("location").content.decode()
        self.assertIn(
            reverse("punch-default-form", args=["location", default.pk]), body
        )

    def test_an_unknown_kind_has_no_list(self):
        self.assertEqual(self.listing("nonsense").status_code, 404)


class WizardTests(SettingsBase):
    def test_the_form_has_three_steps_with_the_company_required_and_the_rest_optional(
        self,
    ):
        response = self.client.get(self.form("location"), **HX)
        self.assertEqual(response.status_code, 200)
        for text in (
            'data-step-tab="1"',
            'data-step-tab="2"',
            'data-step-tab="3"',
            "Details",
            "Applies To",
            "Employees",
        ):
            self.assertContains(response, text)
        form = response.context["form"]
        self.assertTrue(form.fields["company_id"].required)
        for name in (
            "departments",
            "job_positions",
            "job_roles",
            "shifts",
            "work_types",
            "employees",
        ):
            self.assertFalse(form.fields[name].required, name)

    def test_the_company_is_on_the_applies_to_step_not_on_the_details_step(self):
        for kind in ("location", "network", "treatment"):
            with self.subTest(kind=kind):
                body = self.client.get(self.form(kind), **HX).content.decode()
                first, second, third = (
                    body.index(f'data-step-panel="{n}"') for n in (1, 2, 3)
                )
                company_at = body.index('name="company_id"')
                self.assertTrue(
                    second < company_at < third, "the company field sits in step 2"
                )
                self.assertNotIn('name="company_id"', body[first:second])

    def test_the_company_is_a_single_choice_not_a_multiple_choice(self):
        body = self.client.get(self.form("network"), **HX).content.decode()
        select = body[body.index('<select name="company_id"') :]
        self.assertNotIn("multiple", select[: select.index(">")])

    def test_a_locked_company_is_drawn_as_a_disabled_input_with_its_borders(self):
        response = self.client.get(self.form("location"), **HX)
        self.assertRegex(
            response.content.decode(), r'<select name="company_id"[^>]*disabled'
        )
        self.assertContains(response, "select:disabled")
        self.assertContains(response, "border: 1px solid #d1d5db")

    def test_the_exclusion_help_text_is_always_shown(self):
        body = self.client.get(self.form("location"), **HX).content.decode()
        self.assertIn("employees can only be excluded from the groups chosen", body)
        self.assertNotIn("note.style.display", body, "nothing hides or shows it")

    def test_every_kind_offers_the_same_five_groups_and_the_employee_table(self):
        for kind in ("location", "network", "treatment"):
            with self.subTest(kind=kind):
                response = self.client.get(self.form(kind), **HX)
                for name in (
                    "company_id",
                    "departments",
                    "job_positions",
                    "job_roles",
                    "shifts",
                    "work_types",
                ):
                    self.assertContains(response, f'name="{name}"')
                self.assertContains(response, "data-pick-body")
                self.assertContains(response, reverse("punch-rule-employees"))

    def test_the_selected_company_is_fixed_and_the_only_one_offered(self):
        form = self.client.get(self.form("network"), **HX).context["form"]
        field = form.fields["company_id"]
        self.assertEqual(form.initial["company_id"], self.company.pk)
        self.assertTrue(field.disabled)
        self.assertEqual(list(field.queryset), [self.company])

    def test_the_form_uses_the_payroll_form_look(self):
        response = self.client.get(self.form("location"), **HX)
        for text in (
            "oh-steps__step",
            "oh-steps__hint",
            "oh-component-form__heading",
            "oh-step-nav",
            "oh-applies__table",
            "chevron-forward-outline",
        ):
            self.assertContains(response, text)

    def test_with_all_companies_selected_no_company_is_chosen_for_you_and_any_can_be_picked(
        self,
    ):
        self.select(None)
        form = self.client.get(self.form("network"), **HX).context["form"]
        field = form.fields["company_id"]
        self.assertNotIn("company_id", form.initial)
        self.assertFalse(field.disabled)
        self.assertEqual(set(field.queryset), {self.company, self.other})

    def test_every_group_option_says_which_companies_it_belongs_to(self):
        mine = Department.objects.create(department="Mine Only")
        mine.company_id.add(self.company)
        response = self.client.get(self.form("location"), **HX)
        self.assertRegex(
            response.content.decode(),
            rf'data-companies="{self.company.pk}"\s*>Mine Only',
        )

    def test_editing_keeps_the_company_and_lists_the_employees_already_picked(self):
        self.save("location", self.location(employees=[self.ada.pk]))
        rule = GeoLocation.objects.get()
        response = self.client.get(self.form("location", rule.pk), **HX)
        self.assertTrue(response.context["form"].fields["company_id"].disabled)
        self.assertContains(response, f'name="employees" value="{self.ada.pk}"')

    def test_the_exclusion_input_is_there_but_switched_off_until_a_group_is_chosen(
        self,
    ):
        response = self.client.get(self.form("location"), **HX)
        self.assertContains(response, "data-exclusion")
        self.assertRegex(
            response.content.decode(),
            r'<select[^>]*name="excluded_employees"[^>]*disabled',
        )
        self.assertContains(
            response, "employees can only be excluded from the groups chosen"
        )

    def test_editing_a_rule_with_a_group_has_the_exclusion_input_on_and_its_choices_drawn(
        self,
    ):
        self.save("location", self.location(departments=[self.org.sales.pk]))
        rule = GeoLocation.objects.get()
        rule.excluded_employees.add(self.ada)
        body = self.client.get(self.form("location", rule.pk), **HX).content.decode()
        self.assertNotRegex(body, r'<select[^>]*name="excluded_employees"[^>]*disabled')
        self.assertIn("Ada Employee", body[body.index('name="excluded_employees"') :])

    def test_the_employee_table_has_a_select_all_box(self):
        self.assertContains(
            self.client.get(self.form("location"), **HX), "data-pick-all"
        )

    def test_the_form_needs_an_htmx_request(self):
        self.assertNotEqual(self.client.get(self.form("network")).status_code, 200)

    def test_an_unknown_kind_is_not_found(self):
        self.assertEqual(
            self.client.get("/attendance/punch-rule/bogus/", **HX).status_code, 404
        )


class CreateTests(SettingsBase):
    def test_a_rule_with_nothing_assigned_is_saved_to_its_company_alone(self):
        response = self.save("location", self.location())
        self.assertEqual(response["HX-Trigger"], "punchListChanged")
        rule = GeoLocation.objects.get()
        self.assertEqual(
            (rule.company_id, rule.name, rule.radius_in_meters),
            (self.company, "Branch", 150),
        )
        self.assertFalse(rule.is_assigned())

    def test_the_company_is_always_required(self):
        self.select(
            None
        )  # with a company selected it is fixed; with all of them selected it must be chosen
        for kind, data in (
            ("location", self.location()),
            ("network", self.network()),
            ("treatment", self.treatment()),
        ):
            with self.subTest(kind=kind):
                data.pop("company_id")
                response = self.save(kind, data)
                self.assertContains(response, "This field is required")
                self.assertTrue(response.context["form"].errors["company_id"])
        self.assertFalse(
            GeoLocation.objects.exists()
            or AllowedNetwork.objects.entire().exists()
            or PunchTreatment.objects.entire().exists()
        )

    def test_with_all_companies_selected_any_company_can_be_chosen(self):
        self.select(None)
        self.save("network", self.network(company_id=self.other.pk))
        self.assertEqual(AllowedNetwork.objects.entire().get().company_id, self.other)

    def test_the_selected_company_is_filled_in_even_when_the_post_leaves_it_out(self):
        data = self.network()
        data.pop("company_id")
        self.save("network", data)
        self.assertEqual(AllowedNetwork.objects.entire().get().company_id, self.company)

    def test_all_five_groups_and_employees_are_saved_with_it(self):
        o = self.org
        self.save(
            "location",
            self.location(
                departments=[o.sales.pk],
                job_positions=[o.rep.pk],
                job_roles=[o.field.pk],
                shifts=[o.day.pk],
                work_types=[o.office.pk],
                employees=[self.ada.pk, self.bob.pk],
            ),
        )
        rule = GeoLocation.objects.get()
        self.assertEqual(list(rule.departments.all()), [o.sales])
        self.assertEqual(list(rule.job_positions.all()), [o.rep])
        self.assertEqual(list(rule.job_roles.all()), [o.field])
        self.assertEqual(list(rule.shifts.all()), [o.day])
        self.assertEqual(list(rule.work_types.all()), [o.office])
        self.assertEqual(
            {e.pk for e in rule.employees.all()}, {self.ada.pk, self.bob.pk}
        )
        self.assertTrue(rule.is_assigned())

    def test_the_groups_and_employees_can_each_be_left_out(self):
        self.save("location", self.location(shifts=[self.org.night.pk]))
        rule = GeoLocation.objects.get()
        self.assertEqual(list(rule.shifts.all()), [self.org.night])
        self.assertFalse(rule.departments.exists() or rule.employees.exists())

    def test_nothing_can_be_made_for_another_company_than_the_one_selected(self):
        for kind, data in (
            ("location", self.location(company_id=self.other.pk)),
            ("network", self.network(company_id=self.other.pk)),
            ("treatment", self.treatment(company_id=self.other.pk)),
        ):
            with self.subTest(kind=kind):
                response = self.save(kind, data)
                self.assertContains(
                    response, "You can only create entries for the selected company"
                )
        self.assertFalse(
            GeoLocation.objects.exists()
            or AllowedNetwork.objects.entire().exists()
            or PunchTreatment.objects.entire().exists()
        )

    def test_a_group_of_another_company_is_refused(self):
        theirs = Department.objects.create(department="Theirs Only")
        theirs.company_id.add(self.other)
        response = self.save("location", self.location(departments=[theirs.pk]))
        self.assertTrue(
            response.context["form"].errors["departments"],
            "refused: it is not among this company's groups",
        )
        self.assertFalse(GeoLocation.objects.exists())

    def test_a_group_of_the_chosen_company_or_of_no_company_is_accepted(self):
        mine = Department.objects.create(department="Mine Only")
        mine.company_id.add(self.company)
        shared = Department.objects.create(department="Shared")
        shared.company_id.add(self.company, self.other)
        self.save(
            "location",
            self.location(departments=[mine.pk, shared.pk, self.org.sales.pk]),
        )
        self.assertEqual(GeoLocation.objects.get().departments.count(), 3)

    def test_with_all_companies_selected_the_groups_must_still_belong_to_the_company_chosen(
        self,
    ):
        self.select(None)
        theirs = Department.objects.create(department="Theirs Only")
        theirs.company_id.add(self.other)
        response = self.save(
            "network", self.network(company_id=self.company.pk, departments=[theirs.pk])
        )
        self.assertContains(response, "Not available to Settings Co")
        self.assertFalse(AllowedNetwork.objects.entire().exists())

    def test_employees_of_another_company_are_refused(self):
        response = self.save("location", self.location(employees=[self.zed.pk]))
        self.assertContains(response, "Pick employees of the chosen company only")
        self.assertFalse(GeoLocation.objects.exists())

    def test_coordinates_out_of_range_are_refused(self):
        for field, value in (
            ("latitude", "95"),
            ("longitude", "-200"),
            ("radius_in_meters", "0"),
        ):
            with self.subTest(field=field):
                self.save("location", self.location(**{field: value}))
        self.assertFalse(GeoLocation.objects.exists())

    def test_a_network_that_is_not_an_address_or_range_is_refused(self):
        response = self.save("network", self.network(network="not-an-ip"))
        self.assertContains(response, "Invalid IP address or network prefix")
        self.assertFalse(AllowedNetwork.objects.entire().exists())

    def test_creating_a_network_leaves_the_companys_default_list_alone(self):
        ip_rule(self.company, enabled=True, allowed=("203.0.113.0/24", "198.51.100.7"))
        before = snapshot()
        self.save("network", self.network())
        self.assertEqual(snapshot(), before)

    def test_a_treatment_is_saved_with_its_mode_and_the_mobile_switch(self):
        self.save(
            "treatment",
            self.treatment(
                mode=PunchTreatment.NONE,
                check_ip_on_mobile="on",
                departments=[self.org.sales.pk],
            ),
        )
        treatment = PunchTreatment.objects.entire().get()
        self.assertEqual((treatment.mode, treatment.check_ip_on_mobile), ("none", True))
        self.assertTrue(treatment.applies_to(self.ada))
        self.assertFalse(treatment.applies_to(self.bob))

    def test_employees_can_be_excluded_from_the_groups_chosen(self):
        self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk], excluded_employees=[self.ada.pk]
            ),
        )
        rule = GeoLocation.objects.get()
        self.assertEqual(list(rule.excluded_employees.all()), [self.ada])
        self.assertFalse(rule.applies_to(self.ada))

    def test_someone_can_be_left_out_of_the_whole_company_with_no_group(self):
        self.save("location", self.location(excluded_employees=[self.ada.pk]))
        rule = GeoLocation.objects.get()
        self.assertFalse(rule.applies_to(self.ada))
        self.assertTrue(
            rule.applies_to(self.bob), "everyone else in the company is still reached"
        )

    def test_nobody_can_be_picked_and_excluded_at_once(self):
        response = self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk],
                employees=[self.ada.pk],
                excluded_employees=[self.ada.pk],
            ),
        )
        self.assertContains(response, "Picked and excluded at once: Ada Employee")
        self.assertFalse(GeoLocation.objects.exists())

    def test_only_the_chosen_companys_employees_can_be_excluded(self):
        response = self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk], excluded_employees=[self.zed.pk]
            ),
        )
        self.assertContains(response, "Pick employees of the chosen company only")
        self.assertFalse(GeoLocation.objects.exists())

    def test_editing_can_change_and_clear_the_exclusions(self):
        self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk, self.org.ops.pk],
                excluded_employees=[self.ada.pk],
            ),
        )
        rule = GeoLocation.objects.get()
        self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk, self.org.ops.pk],
                excluded_employees=[self.bob.pk],
            ),
            pk=rule.pk,
        )
        self.assertEqual(list(rule.excluded_employees.all()), [self.bob])
        self.save(
            "location", self.location(departments=[self.org.sales.pk]), pk=rule.pk
        )
        self.assertEqual(list(rule.excluded_employees.all()), [])

    def test_the_list_says_who_is_left_out(self):
        self.save(
            "location",
            self.location(
                departments=[self.org.sales.pk], excluded_employees=[self.ada.pk]
            ),
        )
        self.assertEqual(
            _rule_entries("location", self.company)[0]["applies_to"],
            "Departments: Sales · Excluding: Ada Employee",
        )
        self.assertContains(self.listing("location"), "0 Employees")

    def test_a_saved_treatment_is_what_the_punch_decision_then_uses(self):
        fence(self.company)
        decide = lambda: evaluate_punch(
            self.ada,
            fence_company=self.company,
            ip_company=self.company,
            latitude="40.0",
            longitude="-74.0",
        ).allowed
        self.assertFalse(decide())
        self.save("treatment", self.treatment(mode=PunchTreatment.NONE))
        self.assertTrue(decide())

    def test_a_saved_location_is_what_the_punch_decision_then_uses(self):
        self.save("location", self.location(departments=[self.org.sales.pk]))
        decide = lambda employee, where: evaluate_punch(
            employee,
            fence_company=self.company,
            ip_company=self.company,
            latitude=where[0],
            longitude=where[1],
        ).allowed
        self.assertFalse(decide(self.ada, ("40.0", "-74.0")))
        self.assertTrue(decide(self.ada, ("28.61", "77.20")))
        self.assertTrue(
            decide(self.bob, ("40.0", "-74.0")), "the location does not reach Bob"
        )


class EditAndDeleteTests(SettingsBase):
    def test_editing_changes_the_row_in_place_and_keeps_its_company(self):
        self.save("location", self.location())
        rule = GeoLocation.objects.get()
        self.save(
            "location",
            self.location(name="Renamed", radius_in_meters="300"),
            pk=rule.pk,
        )
        rule.refresh_from_db()
        self.assertEqual(
            (rule.name, rule.radius_in_meters, rule.company_id),
            ("Renamed", 300, self.company),
        )
        self.assertEqual(GeoLocation.objects.count(), 1)

    def test_a_rule_cannot_be_moved_to_another_company_by_editing_it(self):
        self.save("location", self.location())
        rule = GeoLocation.objects.get()
        response = self.save(
            "location",
            self.location(name="Moved", company_id=self.other.pk),
            pk=rule.pk,
        )
        self.assertContains(
            response, "You can only create entries for the selected company"
        )
        rule.refresh_from_db()
        self.assertEqual((rule.name, rule.company_id), ("Branch", self.company))

    def test_editing_can_change_and_clear_the_groups_and_employees(self):
        self.save(
            "location",
            self.location(departments=[self.org.sales.pk], employees=[self.ada.pk]),
        )
        rule = GeoLocation.objects.get()
        self.save("location", self.location(shifts=[self.org.night.pk]), pk=rule.pk)
        self.assertEqual(list(rule.departments.all()), [])
        self.assertEqual(list(rule.shifts.all()), [self.org.night])
        self.assertEqual(list(rule.employees.all()), [])

    def test_deleting_removes_the_rule_but_never_the_company_defaults(self):
        legacy_fence, legacy_ip = fence(self.company), ip_rule(self.company)
        self.save("location", self.location())
        self.save("network", self.network())
        before = snapshot()
        self.delete("location", GeoLocation.objects.get().pk)
        self.delete("network", AllowedNetwork.objects.entire().get().pk)
        self.assertFalse(
            GeoLocation.objects.exists() or AllowedNetwork.objects.entire().exists()
        )
        self.assertEqual(snapshot(), before)

    def test_a_change_asks_the_page_to_reload_whatever_the_request_swaps(self):
        self.assertEqual(
            self.save("network", self.network())["HX-Trigger"], "punchListChanged"
        )
        self.assertEqual(
            self.delete("network", AllowedNetwork.objects.entire().get().pk)[
                "HX-Trigger"
            ],
            "punchListChanged",
        )

    def test_a_rule_of_another_company_is_not_found_while_a_company_is_selected(self):
        theirs = GeoLocation.objects.create(
            company_id=self.other,
            name="Theirs",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        self.assertEqual(
            self.client.get(self.form("location", theirs.pk), **HX).status_code, 404
        )
        self.assertEqual(self.delete("location", theirs.pk).status_code, 404)
        self.assertTrue(GeoLocation.objects.filter(pk=theirs.pk).exists())

    def test_with_all_companies_selected_any_rule_can_be_reached(self):
        theirs = GeoLocation.objects.create(
            company_id=self.other,
            name="Theirs",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        self.select(None)
        self.assertEqual(
            self.client.get(self.form("location", theirs.pk), **HX).status_code, 200
        )


class AccessTests(SettingsBase):
    def setUp(self):
        super().setUp()
        self.plain = make_user("nobody", password="x")
        make_employee(company=self.company, email="nobody@s.test", user=self.plain)
        HorillaUser.objects.update(is_new_employee=False)

    def test_a_user_without_the_permission_cannot_open_the_form_or_save_or_delete(self):
        rule = AllowedNetwork.objects.create(
            company_id=self.company, label="n", network="203.0.113.0/24"
        )
        self.client.force_login(self.plain)
        self.select(self.company)
        self.assertEqual(self.client.get(self.form("network"), **HX).status_code, 403)
        self.assertEqual(self.save("network", self.network()).status_code, 403)
        self.assertEqual(self.delete("network", rule.pk).status_code, 403)
        self.assertEqual(AllowedNetwork.objects.entire().count(), 1)

    def test_the_employee_table_needs_the_permission_too(self):
        self.client.force_login(self.plain)
        self.select(self.company)
        response = self.client.post(
            reverse("punch-rule-employees"),
            {"kind": "network", "company": self.company.pk},
        )
        self.assertEqual(response.status_code, 403)


class EmployeeTableTests(SettingsBase):
    def rows(self, **data):
        data = {"kind": "location", "company": self.company.pk, **data}
        return self.client.post(reverse("punch-rule-employees"), data)

    def test_it_lists_the_chosen_companys_employees_only(self):
        body = self.rows().content.decode()
        for name in ("Ada Employee", "Bob Employee"):
            self.assertIn(name, body)
        self.assertNotIn("Zed Employee", body)

    def test_with_nothing_picked_the_whole_company_is_reached(self):
        response = self.rows()
        self.assertEqual(response["X-Reached"], response["X-Total"])
        body = response.content.decode()
        self.assertIn("Settings Co", body, "the pill names the company")
        self.assertNotIn("Whole Company", body)

    def test_picked_groups_mark_who_they_match_and_count_them(self):
        response = self.rows(departments=[self.org.sales.pk])
        self.assertEqual(response["X-Reached"], "1")
        body = response.content.decode()
        self.assertEqual(
            body.count("Via Department"), 2, "the pill and its tooltip name the group"
        )
        self.assertEqual(
            body.count("data-locked"),
            1,
            "a row reached through the groups is locked in",
        )
        self.assertNotIn("Settings Co", body)

    def test_the_pill_names_every_group_that_reaches_the_employee(self):
        body = self.rows(
            departments=[self.org.sales.pk], shifts=[self.org.day.pk]
        ).content.decode()
        self.assertIn("Via Department, Shift", body)

    def test_with_no_group_every_row_starts_ticked_and_can_be_unticked(self):
        body = self.rows().content.decode()
        self.assertEqual(body.count("data-everyone"), body.count("data-pick-box"))
        self.assertEqual(body.count(" checked"), body.count("data-pick-box"))
        self.assertNotIn("disabled", body)

    def test_unticked_rows_are_left_out_of_the_count_and_can_be_ticked_again(self):
        response = self.rows(excluded=[self.ada.pk])
        self.assertEqual(int(response["X-Reached"]), int(response["X-Total"]) - 1)
        body = response.content.decode()
        row = body[body.index(f'data-pk="{self.ada.pk}"') :]
        row = row[: row.index("</tr>")]
        self.assertNotIn(" checked", row)
        self.assertNotIn("disabled", row)
        self.assertIn("data-left-pill", row)

    def test_leaving_out_a_stranger_changes_nothing(self):
        response = self.rows(excluded=[self.zed.pk])
        self.assertEqual(response["X-Reached"], response["X-Total"])

    def test_picked_employees_with_no_group_keep_the_old_behaviour(self):
        body = self.rows(named=[self.ada.pk]).content.decode()
        self.assertNotIn("data-everyone", body)

    def test_groups_narrow_each_other(self):
        self.assertEqual(
            self.rows(departments=[self.org.sales.pk], shifts=[self.org.night.pk])[
                "X-Reached"
            ],
            "0",
        )
        self.assertEqual(
            self.rows(departments=[self.org.sales.pk], shifts=[self.org.day.pk])[
                "X-Reached"
            ],
            "1",
        )

    def test_excluded_employees_are_left_out_of_the_count_and_shown_as_excluded(self):
        response = self.rows(
            departments=[self.org.sales.pk, self.org.ops.pk], excluded=[self.ada.pk]
        )
        self.assertEqual(response["X-Reached"], "1", "Bob only: Ada is left out")
        body = response.content.decode()
        self.assertEqual(body.count("data-excluded"), 1)
        self.assertEqual(body.count("Via Department"), 2)

    def test_an_excluded_row_cannot_be_ticked(self):
        body = self.rows(
            departments=[self.org.sales.pk], excluded=[self.ada.pk]
        ).content.decode()
        row = body[body.index("data-excluded") :]
        self.assertIn("disabled", row[: row.index("</td>")])

    def test_the_employees_the_groups_reach_are_offered_to_leave_out(self):
        response = self.rows(matched_json=1, departments=[self.org.sales.pk])
        people = response.json()
        self.assertEqual([p["id"] for p in people["results"]], [self.ada.pk])
        self.assertIn("Ada Employee", people["results"][0]["text"])
        self.assertFalse(people["more"])

    def test_the_offer_comes_a_page_at_a_time_and_says_when_there_is_more(self):
        groups = {"departments": [self.org.sales.pk, self.org.ops.pk]}
        with patch("attendance.views.punch_restrictions.MATCHED_LIMIT", 1):
            first = self.rows(matched_json=1, **groups).json()
            second = self.rows(matched_json=1, page=2, **groups).json()
            beyond = self.rows(matched_json=1, page=3, **groups).json()
        self.assertEqual((len(first["results"]), first["more"]), (1, True))
        self.assertEqual((len(second["results"]), second["more"]), (1, False))
        self.assertNotEqual(first["results"][0]["id"], second["results"][0]["id"])
        self.assertEqual(beyond, {"results": [], "more": False})

    def test_the_offer_is_searched_on_the_server(self):
        groups = {"departments": [self.org.sales.pk, self.org.ops.pk]}
        self.assertEqual(
            [
                p["id"]
                for p in self.rows(matched_json=1, q="Bob", **groups).json()["results"]
            ],
            [self.bob.pk],
        )
        self.assertEqual(
            [
                p["id"]
                for p in self.rows(matched_json=1, q="nobody", **groups).json()[
                    "results"
                ]
            ],
            [],
        )

    def test_the_offer_can_be_narrowed_to_given_employees(self):
        groups = {"departments": [self.org.sales.pk, self.org.ops.pk]}
        got = self.rows(
            matched_json=1, only=f"{self.ada.pk},{self.zed.pk}", **groups
        ).json()
        self.assertEqual(
            [p["id"] for p in got["results"]], [self.ada.pk], "Zed is another company"
        )

    def test_the_excluded_employees_picker_loads_by_ajax(self):
        body = self.client.get(self.form("location"), **HX).content.decode()
        self.assertIn("ajax: {", body)
        self.assertIn("matched_json: 1", body)
        self.assertIn("exclusionAjax", body)

    def test_select_all_ticks_everyone_not_already_reached_or_excluded(self):
        ids = set(self.rows(ids_only=1, departments=[self.org.sales.pk]).json()["ids"])
        self.assertNotIn(self.ada.pk, ids, "reached through the groups already")
        self.assertIn(self.bob.pk, ids)
        ids = set(
            self.rows(
                ids_only=1, departments=[self.org.sales.pk], excluded=[self.ada.pk]
            ).json()["ids"]
        )
        self.assertNotIn(self.ada.pk, ids, "excluded rows cannot be ticked")
        ids = set(self.rows(ids_only=1, excluded=[self.ada.pk]).json()["ids"])
        self.assertIn(
            self.ada.pk, ids, "with no group, a row left out can be ticked again"
        )
        self.assertIn(self.bob.pk, ids)

    def test_select_all_with_no_groups_offers_the_whole_company_narrowed_by_the_search(
        self,
    ):
        ids = set(self.rows(ids_only=1).json()["ids"])
        self.assertIn(self.ada.pk, ids)
        self.assertIn(self.bob.pk, ids)
        self.assertNotIn(self.zed.pk, ids, "another company")
        narrowed = set(self.rows(ids_only=1, q="Bob").json()["ids"])
        self.assertEqual(narrowed, {self.bob.pk})

    def test_ticked_employees_are_added_to_the_count(self):
        response = self.rows(departments=[self.org.sales.pk], named=[self.bob.pk])
        self.assertEqual(response["X-Reached"], "2")

    def test_ticking_alone_reaches_only_those_ticked(self):
        self.assertEqual(self.rows(named=[self.ada.pk])["X-Reached"], "1")

    def test_a_search_narrows_the_rows_but_not_the_count(self):
        response = self.rows(q="Ada")
        self.assertIn("Ada Employee", response.content.decode())
        self.assertNotIn("Bob Employee", response.content.decode())
        self.assertEqual(response["X-Total"], self.rows()["X-Total"])

    def test_it_loads_in_pages(self):
        with patch("attendance.views.punch_restrictions.PAGE_SIZE", 1):
            first = self.rows(page=1)
            self.assertEqual(first["X-Next"], "2")
            last = self.rows(page=int(first["X-Total"]))
            self.assertEqual(last["X-Next"], "")

    def test_the_count_alone_can_be_asked_for(self):
        response = self.rows(count_only=1, departments=[self.org.sales.pk])
        self.assertEqual(response.content, b"")
        self.assertEqual(response["X-Reached"], "1")

    def test_another_companys_employees_are_not_listed_while_a_company_is_selected(
        self,
    ):
        response = self.rows(company=self.other.pk)
        self.assertEqual(response["X-Total"], "0")
        self.assertNotIn("Zed", response.content.decode())

    def test_with_all_companies_selected_any_companys_employees_can_be_listed(self):
        self.select(None)
        self.assertIn("Zed Employee", self.rows(company=self.other.pk).content.decode())

    def test_no_company_gives_an_empty_table_that_says_why(self):
        response = self.client.post(
            reverse("punch-rule-employees"), {"kind": "location", "company": ""}
        )
        self.assertEqual(response["X-Total"], "0")
        self.assertIn(
            "Choose A Company To See Its Employees.", response.content.decode()
        )

    def test_no_company_still_answers_every_json_question_with_json(self):
        for extra, key in (({"ids_only": 1}, "ids"), ({"matched_json": 1}, "results")):
            response = self.client.post(
                reverse("punch-rule-employees"),
                {"kind": "location", "company": "", **extra},
            )
            self.assertEqual(response.json()[key], [])

    def test_no_company_gives_an_empty_count(self):
        response = self.client.post(
            reverse("punch-rule-employees"),
            {"kind": "location", "company": "", "count_only": 1},
        )
        self.assertEqual((response.content, response["X-Total"]), (b"", "0"))

    def test_the_employee_table_only_takes_post(self):
        self.assertEqual(
            self.client.get(reverse("punch-rule-employees")).status_code, 405
        )


class UnrestrictedOutSettingsTests(SettingsBase):
    """The toggle: only checking in has to be inside the place or on the network."""

    def test_it_is_off_by_default_on_every_kind_of_entry(self):
        self.save("location", self.location())
        self.save("network", self.network())
        self.assertFalse(GeoLocation.objects.get().unrestricted_out)
        self.assertFalse(AllowedNetwork.objects.get().unrestricted_out)

    def test_the_form_offers_it(self):
        for kind in ("location", "network"):
            with self.subTest(kind=kind):
                self.assertContains(
                    self.client.get(self.form(kind), **HX), 'name="unrestricted_out"'
                )

    def test_a_location_saves_it_and_the_list_says_so(self):
        self.save("location", self.location(unrestricted_out="on"))
        self.assertTrue(GeoLocation.objects.get().unrestricted_out)
        self.assertContains(self.listing("location"), "Unrestricted Check Out")

    def test_a_network_saves_it_and_the_list_says_so(self):
        self.save("network", self.network(unrestricted_out="on"))
        self.assertTrue(AllowedNetwork.objects.get().unrestricted_out)
        self.assertContains(self.listing("network"), "Unrestricted Check Out")

    def test_it_can_be_switched_off_again(self):
        self.save("location", self.location(unrestricted_out="on"))
        rule = GeoLocation.objects.get()
        self.save("location", self.location(), pk=rule.pk)
        self.assertFalse(GeoLocation.objects.get().unrestricted_out)

    @patch("geofencing.models.Nominatim")
    def test_the_default_location_keeps_it_on_its_scope_row(self, nominatim):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        data = {
            "latitude": "12.97",
            "longitude": "77.59",
            "radius_in_meters": "100",
            "start": "on",
            "company_id": self.company.pk,
            "unrestricted_out": "on",
        }
        self.client.post(
            reverse("punch-default-form", args=["location", default.pk]), data, **HX
        )
        scope = GeoFencingScope.objects.get(fence=default)
        self.assertTrue(scope.unrestricted_out)
        self.assertContains(self.listing("location"), "Unrestricted Check Out")
        del data["unrestricted_out"]
        self.client.post(
            reverse("punch-default-form", args=["location", default.pk]), data, **HX
        )
        self.assertFalse(
            GeoFencingScope.objects.filter(fence=default).exists(),
            "back to the original row alone",
        )

    def test_the_default_list_keeps_it_in_its_additional_data(self):
        default = ip_rule(self.company)
        url = reverse("punch-default-form", args=["network", default.pk])
        self.client.post(
            url,
            {
                "addresses": "203.0.113.0/24",
                "is_enabled": "on",
                "unrestricted_out": "on",
            },
            **HX,
        )
        default = AttendanceAllowedIP.objects.get(pk=default.pk)
        self.assertTrue(default.additional_data["unrestricted_out"])
        self.assertEqual(
            default.additional_data["allowed_ips"],
            ["203.0.113.0/24"],
            "the addresses are untouched",
        )
        self.assertContains(self.listing("network"), "Unrestricted Check Out")
        self.assertContains(self.client.get(url, **HX), "checked")


@patch("geofencing.models.Nominatim")
class DefaultRowTests(SettingsBase):
    """The company's own fence and IP list: listed as Default rows and edited in place."""

    def edit(self, kind, pk, data=None):
        url = reverse("punch-default-form", args=[kind, pk])
        return (
            self.client.post(url, data, **HX)
            if data is not None
            else self.client.get(url, **HX)
        )

    def test_the_default_fence_is_edited_in_place(self, nominatim):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company, radius=100)
        self.assertContains(self.edit("location", default.pk), "Latitude")
        response = self.edit(
            "location",
            default.pk,
            {
                "latitude": "13.0",
                "longitude": "77.6",
                "radius_in_meters": "400",
                "start": "on",
            },
        )
        self.assertEqual(response["HX-Trigger"], "punchListChanged")
        default.refresh_from_db()
        self.assertEqual(
            (default.latitude, default.radius_in_meters, default.start),
            (13.0, 400, True),
        )
        self.assertEqual(default.company_id, self.company)

    def test_the_default_location_opens_the_same_three_steps_as_any_other(
        self, nominatim
    ):
        default = fence(self.company)
        body = self.edit("location", default.pk).content.decode()
        for step in (1, 2, 3):
            self.assertIn(f'data-step-tab="{step}"', body)
        self.assertIn(
            reverse("punch-default-form", args=["location", default.pk]),
            body,
            "it saves back to the default",
        )
        self.assertRegex(
            body, r'<select name="company_id"[^>]*disabled', "its company is fixed"
        )
        self.assertIn(
            'name="departments"', body, "it can be narrowed like any other location"
        )
        self.assertIn('name="excluded_employees"', body)
        self.assertNotIn("data-readonly", body)

    def test_the_default_location_can_be_narrowed_to_groups_and_employees(
        self, nominatim
    ):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        data = {
            "latitude": "12.97",
            "longitude": "77.59",
            "radius_in_meters": "100",
            "start": "on",
            "company_id": self.company.pk,
            "departments": [self.org.sales.pk],
            "employees": [self.bob.pk],
        }
        self.assertEqual(
            self.edit("location", default.pk, data)["HX-Trigger"], "punchListChanged"
        )
        scope = GeoFencingScope.objects.get(fence=default)
        self.assertEqual(list(scope.departments.all()), [self.org.sales])
        self.assertEqual(list(scope.employees.all()), [self.bob])
        self.assertTrue(scope.applies_to(self.ada) and scope.applies_to(self.bob))
        self.assertContains(self.listing("location"), "2 Employees")

    def test_widening_the_default_location_again_drops_its_scope(self, nominatim):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        scope = GeoFencingScope.objects.create(fence=default, company_id=self.company)
        scope.departments.add(self.org.sales)
        data = {
            "latitude": "12.97",
            "longitude": "77.59",
            "radius_in_meters": "100",
            "start": "on",
            "company_id": self.company.pk,
        }
        self.edit("location", default.pk, data)
        self.assertFalse(
            GeoFencingScope.objects.filter(fence=default).exists(),
            "back to the whole company, as it was",
        )
        self.assertEqual(GeoFencing.objects.get(pk=default.pk).radius_in_meters, 100)

    def test_the_default_location_keeps_its_scope_when_only_people_are_left_out(
        self, nominatim
    ):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        data = {
            "latitude": "12.97",
            "longitude": "77.59",
            "radius_in_meters": "100",
            "start": "on",
            "company_id": self.company.pk,
            "excluded_employees": [self.ada.pk],
        }
        self.edit("location", default.pk, data)
        self.assertEqual(
            list(GeoFencingScope.objects.get(fence=default).excluded_employees.all()),
            [self.ada],
        )

    def test_a_default_location_cannot_be_moved_to_another_company(self, nominatim):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        data = {
            "latitude": "12.97",
            "longitude": "77.59",
            "radius_in_meters": "100",
            "start": "on",
            "company_id": self.other.pk,
        }
        self.edit("location", default.pk, data)
        default.refresh_from_db()
        self.assertEqual(default.company_id, self.company)

    def test_the_global_default_without_a_company_stays_read_only_in_steps_two_and_three(
        self, nominatim
    ):
        self.select(None)
        default = fence(None)
        body = self.edit("location", default.pk).content.decode()
        self.assertIn("data-readonly", body)
        self.assertNotIn('name="departments"', body)

    def test_an_ip_default_opens_the_three_steps_with_the_company_and_employees_read_only(
        self, nominatim
    ):
        default = ip_rule(self.company)
        body = self.edit("network", default.pk).content.decode()
        for step in (1, 2, 3):
            self.assertIn(f'data-step-tab="{step}"', body)
        self.assertIn("data-readonly", body)
        self.assertNotIn('name="departments"', body)

    def test_the_default_employee_table_lists_everyone_ticked_and_locked(
        self, nominatim
    ):
        response = self.client.post(
            reverse("punch-rule-employees"),
            {"kind": "location", "company": self.company.pk, "readonly": 1},
        )
        body = response.content.decode()
        self.assertEqual(body.count("data-pick-box"), body.count(" checked disabled"))
        self.assertNotIn("data-everyone", body)

    def test_the_default_fence_can_be_switched_off(self, nominatim):
        nominatim.return_value.reverse.return_value = MagicMock()
        default = fence(self.company)
        self.edit(
            "location",
            default.pk,
            {"latitude": "12.97", "longitude": "77.59", "radius_in_meters": "100"},
        )
        default.refresh_from_db()
        self.assertFalse(default.start)

    def test_a_default_fence_with_a_nonsense_place_is_refused(self, nominatim):
        nominatim.return_value.reverse.side_effect = Exception("no such place")
        default = fence(self.company, radius=100)
        self.edit(
            "location",
            default.pk,
            {
                "latitude": "999",
                "longitude": "77.6",
                "radius_in_meters": "400",
                "start": "on",
            },
        )
        default.refresh_from_db()
        self.assertEqual(default.radius_in_meters, 100)

    def test_the_default_ip_list_is_edited_in_place(self, nominatim):
        default = ip_rule(self.company, enabled=False, allowed=("203.0.113.0/24",))
        self.assertContains(self.edit("network", default.pk), "203.0.113.0/24")
        self.edit(
            "network",
            default.pk,
            {
                "addresses": "198.51.100.7\n192.0.2.0/24\n198.51.100.7",
                "is_enabled": "on",
            },
        )
        default.refresh_from_db()
        self.assertEqual(
            default.additional_data["allowed_ips"], ["198.51.100.7", "192.0.2.0/24"]
        )
        self.assertTrue(default.is_enabled)

    def test_an_address_that_is_not_valid_is_refused(self, nominatim):
        default = ip_rule(self.company, allowed=("203.0.113.0/24",))
        response = self.edit(
            "network", default.pk, {"addresses": "nonsense", "is_enabled": "on"}
        )
        self.assertContains(response, "Invalid IP address or network prefix")
        default.refresh_from_db()
        self.assertEqual(default.additional_data["allowed_ips"], ["203.0.113.0/24"])

    def test_deleting_the_default_fence_removes_it(self, nominatim):
        default = fence(self.company)
        response = self.client.post(
            reverse("punch-default-delete", args=["location", default.pk]), **HX
        )
        self.assertEqual(response["HX-Trigger"], "punchListChanged")
        self.assertFalse(GeoFencing.objects.filter(pk=default.pk).exists())

    def test_deleting_the_default_ip_list_empties_and_switches_it_off_but_keeps_the_row(
        self, nominatim
    ):
        default = ip_rule(self.company, enabled=True, allowed=("203.0.113.0/24",))
        self.client.post(
            reverse("punch-default-delete", args=["network", default.pk]), **HX
        )
        default = AttendanceAllowedIP.objects.get(pk=default.pk)
        self.assertEqual(
            (default.additional_data["allowed_ips"], default.is_enabled), ([], False)
        )

    def test_another_companys_default_is_not_found_while_a_company_is_selected(
        self, nominatim
    ):
        theirs = fence(self.other)
        self.assertEqual(self.edit("location", theirs.pk).status_code, 404)
        self.assertEqual(
            self.client.post(
                reverse("punch-default-delete", args=["location", theirs.pk]), **HX
            ).status_code,
            404,
        )

    def test_the_default_forms_need_the_permission(self, nominatim):
        default = ip_rule(self.company)
        plain = make_user("no_perm", password="x")
        make_employee(company=self.company, email="np@s.test", user=plain)
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(plain)
        self.select(self.company)
        self.assertEqual(self.edit("network", default.pk).status_code, 403)


class NoCompanyHelpTests(SettingsBase):
    """The form says that employees with no company are never restricted."""

    def test_the_form_says_so_on_the_company_step_and_the_employee_step(self):
        for kind in ("location", "network"):
            with self.subTest(kind=kind):
                body = self.client.get(self.form(kind), **HX).content.decode()
                self.assertEqual(
                    body.count("Employees With No Company Are Never Restricted"), 2
                )
                self.assertIn("So They Are Not Listed", body)

    def test_the_default_forms_say_so_too(self):
        default = fence(self.company)
        body = self.client.get(
            reverse("punch-default-form", args=["location", default.pk]), **HX
        ).content.decode()
        self.assertIn("Employees With No Company Are Never Restricted", body)

    def test_an_employee_with_no_company_is_not_listed_or_counted(self):
        from employee.models import EmployeeWorkInformation

        nobody = staff(self.company, "nobody@s.test", "Nobody")
        EmployeeWorkInformation.objects.filter(employee_id=nobody).update(
            company_id=None
        )
        self.select(None)
        for company in (self.company, self.other):
            body = self.client.post(
                reverse("punch-rule-employees"),
                {"kind": "location", "company": company.pk},
            ).content.decode()
            self.assertNotIn("Nobody Employee", body)
        GeoLocation.objects.create(
            company_id=self.company,
            name="Plain",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        self.assertEqual(
            _rule_entries("location", None)[0]["reach"],
            3,
            "the admin, Ada and Bob only",
        )


@patch("geofencing.models.Nominatim")
class GeolocationBulkTests(SettingsBase):
    """Pick several locations in the list and switch them on or off together."""

    def setUp(self):
        super().setUp()
        self.mine = GeoLocation.objects.create(
            company_id=self.company,
            name="Mine",
            latitude=1,
            longitude=1,
            radius_in_meters=5,
        )
        self.also = GeoLocation.objects.create(
            company_id=self.company,
            name="Also",
            latitude=2,
            longitude=2,
            radius_in_meters=5,
        )
        self.theirs = GeoLocation.objects.create(
            company_id=self.other,
            name="Theirs",
            latitude=3,
            longitude=3,
            radius_in_meters=5,
        )

    def paths(self):
        response = self.listing("location")
        session = self.client.session.session_key
        return (
            "/" + response.context["bulk_path"],
            f"/post-bulk-update-punch-rules-location-{session}/",
        )

    def pick(self, *tokens, **extra):
        _, post = self.paths()
        return self.client.post(
            post, {"instance_ids": json.dumps(list(tokens)), **extra}, **HX
        )

    def test_the_locations_list_offers_selecting_and_updating(self, nominatim):
        body = self.listing("location").content.decode()
        self.assertIn("select_punch-rules-location", body, "the Select button")
        self.assertIn("bulk_udate_punch-rules-location", body, "the Update button")
        self.assertIn("list-table-row", body, "a tick box on each row")

    def test_the_treatment_list_does_not(self, nominatim):
        body = self.listing("treatment").content.decode()
        self.assertNotIn("bulk_udate_punch-rules-treatment", body)

    def test_the_form_keeps_only_the_active_status(self, nominatim):
        form_path, _ = self.paths()
        body = self.client.post(
            form_path,
            {"instance_ids": json.dumps([str(self.mine.pk), str(self.also.pk)])},
            **HX,
        ).content.decode()
        self.assertIn('name="is_active"', body)
        for other in (
            'name="name"',
            'name="latitude"',
            'name="longitude"',
            'name="radius_in_meters"',
            'name="company_id"',
        ):
            self.assertNotIn(other, body)
        self.assertIn("(2 Selected)", body)
        self.assertIn("oh-modal__close--custom", body, "it can be closed")

    def test_the_status_chosen_goes_to_every_row_picked(self, nominatim):
        self.pick(str(self.mine.pk), str(self.also.pk), is_active="false")
        self.assertEqual(
            list(
                GeoLocation.objects.entire()
                .filter(company_id=self.company)
                .values_list("is_active", flat=True)
            ),
            [False, False],
        )
        self.pick(str(self.mine.pk), is_active="true")
        self.assertTrue(GeoLocation.objects.get(pk=self.mine.pk).is_active)
        self.assertFalse(
            GeoLocation.objects.get(pk=self.also.pk).is_active,
            "the one not picked stays as it was",
        )

    def test_a_company_default_in_the_selection_is_switched_too(self, nominatim):
        default = fence(self.company)
        self.pick(f"default-{default.pk}", is_active="false")
        self.assertFalse(GeoFencing.objects.get(pk=default.pk).start)
        self.pick(f"default-{default.pk}", is_active="true")
        self.assertTrue(GeoFencing.objects.get(pk=default.pk).start)

    def test_another_companys_rows_are_left_alone_while_a_company_is_selected(
        self, nominatim
    ):
        self.pick(str(self.mine.pk), str(self.theirs.pk), is_active="false")
        self.assertFalse(GeoLocation.objects.get(pk=self.mine.pk).is_active)
        self.assertTrue(GeoLocation.objects.entire().get(pk=self.theirs.pk).is_active)

    def test_all_companies_may_switch_any_row(self, nominatim):
        self.select(None)
        self.pick(str(self.theirs.pk), is_active="false")
        self.assertFalse(GeoLocation.objects.entire().get(pk=self.theirs.pk).is_active)

    def test_a_status_that_is_not_yes_or_no_changes_nothing(self, nominatim):
        self.pick(str(self.mine.pk), is_active="maybe")
        self.assertTrue(GeoLocation.objects.get(pk=self.mine.pk).is_active)

    def test_nothing_picked_changes_nothing(self, nominatim):
        self.pick(is_active="false")
        self.assertEqual(
            GeoLocation.objects.entire()
            .filter(company_id=self.company, is_active=True)
            .count(),
            2,
        )

    def test_the_select_button_picks_every_row_including_the_default(self, nominatim):
        default = fence(self.company)
        listed = (
            self.client.get(self.paths()[0].replace("get-bulk-update", "x"), **HX)
            if False
            else None
        )
        response = self.client.get(
            reverse("punch-rule-list", args=["location"]), {"select_all": "true"}, **HX
        )
        ids = json.loads(response.content)
        self.assertEqual(
            set(map(str, ids)),
            {str(self.mine.pk), str(self.also.pk), f"default-{default.pk}"},
        )

    def test_someone_without_the_permission_cannot_change_anything(self, nominatim):
        plain = make_user("bulk_plain", password="x")
        make_employee(company=self.company, email="bulk_plain@s.test", user=plain)
        HorillaUser.objects.update(is_new_employee=False)
        self.client.force_login(plain)
        self.select(self.company)
        self.assertEqual(self.listing("location").status_code, 403)


class NetworkBulkTests(SettingsBase):
    """Pick several networks in the list and switch them on or off together."""

    def setUp(self):
        super().setUp()
        self.mine = AllowedNetwork.objects.create(
            company_id=self.company, label="Mine", network="10.0.20.0/23"
        )
        self.also = AllowedNetwork.objects.create(
            company_id=self.company, label="Also", network="203.0.113.0/24"
        )
        self.theirs = AllowedNetwork.objects.create(
            company_id=self.other, label="Theirs", network="198.51.100.0/24"
        )

    def post_path(self):
        session = self.client.session.session_key
        return f"/post-bulk-update-punch-rules-network-{session}/"

    def pick(self, *tokens, **extra):
        self.listing("network")
        return self.client.post(
            self.post_path(), {"instance_ids": json.dumps(list(tokens)), **extra}, **HX
        )

    def test_the_networks_list_offers_selecting_and_updating(self):
        body = self.listing("network").content.decode()
        self.assertIn("select_punch-rules-network", body, "the Select button")
        self.assertIn("bulk_udate_punch-rules-network", body, "the Update button")

    def test_the_status_chosen_goes_to_every_row_picked(self):
        self.pick(str(self.mine.pk), str(self.also.pk), is_active="false")
        self.assertEqual(
            list(
                AllowedNetwork.objects.entire()
                .filter(company_id=self.company)
                .values_list("is_active", flat=True)
            ),
            [False, False],
        )
        self.pick(str(self.mine.pk), is_active="true")
        self.assertTrue(AllowedNetwork.objects.get(pk=self.mine.pk).is_active)
        self.assertFalse(AllowedNetwork.objects.get(pk=self.also.pk).is_active)

    def test_a_company_default_list_in_the_selection_is_switched_too(self):
        default = ip_rule(self.company, allowed=("10.0.20.0/23",))
        self.pick(f"default-{default.pk}", is_active="false")
        self.assertFalse(AttendanceAllowedIP.objects.get(pk=default.pk).is_enabled)
        self.pick(f"default-{default.pk}", is_active="true")
        self.assertTrue(AttendanceAllowedIP.objects.get(pk=default.pk).is_enabled)

    def test_another_companys_rows_are_left_alone_while_a_company_is_selected(self):
        self.pick(str(self.mine.pk), str(self.theirs.pk), is_active="false")
        self.assertFalse(AllowedNetwork.objects.get(pk=self.mine.pk).is_active)
        self.assertTrue(
            AllowedNetwork.objects.entire().get(pk=self.theirs.pk).is_active
        )

    def test_the_select_button_picks_every_row_including_the_default(self):
        default = ip_rule(self.company, allowed=("10.0.20.0/23",))
        response = self.client.get(
            reverse("punch-rule-list", args=["network"]), {"select_all": "true"}, **HX
        )
        self.assertEqual(
            set(map(str, json.loads(response.content))),
            {str(self.mine.pk), str(self.also.pk), f"default-{default.pk}"},
        )


class NetworkEntryTests(SettingsBase):
    """Typing the network in, right and wrong: an address, a range, or an address with its mask."""

    RIGHT = {
        "10.0.20.65": "one address",
        "10.0.20.0/23": "a range",
        "10.0.20.65/23": "an address with its prefix (covers the range it sits in)",
        "10.0.20.0/255.255.254.0": "a range written with the subnet mask",
        "fe80::c06:2bcc:da3d:4304": "an IPv6 address",
        "10.0.20.0/23, 203.0.113.9": "several, separated by a comma",
    }
    WRONG = [
        "10.0.20.0/33",
        "300.1.1.1",
        "abc",
        "10.0.20.65 / 23",
        "10.0.20.1-10.0.21.254",
        "",
        "10.0.20.0/23, abc",
        "10.0.20.0/23, 300.1.1.1",
    ]

    def test_each_right_way_of_writing_it_is_accepted(self):
        for value, what in self.RIGHT.items():
            with self.subTest(value=value, what=what):
                AllowedNetwork.objects.all().delete()
                response = self.save("network", self.network(network=value))
                self.assertEqual(response["HX-Trigger"], "punchListChanged")
                self.assertEqual(AllowedNetwork.objects.get().network, value)

    def test_each_wrong_one_is_refused_with_the_reason_and_nothing_is_saved(self):
        for value in self.WRONG:
            with self.subTest(value=value):
                response = self.save("network", self.network(network=value))
                self.assertContains(
                    response,
                    "Invalid IP address or network prefix" if value else "required",
                )
                self.assertFalse(AllowedNetwork.objects.exists())

    def test_several_entries_are_tidied_and_kept_in_one_rule(self):
        self.save(
            "network",
            self.network(network="10.0.20.65,203.0.113.0/24 ,  10.0.20.65 ,fe80::1"),
        )
        self.assertEqual(
            AllowedNetwork.objects.get().network,
            "10.0.20.65, 203.0.113.0/24, fe80::1",
            "spaces tidied, repeats dropped",
        )

    def test_an_empty_entry_between_commas_is_refused(self):
        for value in ("10.0.20.65,,203.0.113.9", "10.0.20.65,", ",10.0.20.65"):
            with self.subTest(value=value):
                response = self.save("network", self.network(network=value))
                self.assertContains(response, "Remove The Empty Entry")
                self.assertFalse(AllowedNetwork.objects.exists())

    def test_the_wrong_entry_in_a_list_is_named(self):
        response = self.save(
            "network", self.network(network="10.0.20.0/23, nonsense, 203.0.113.9")
        )
        self.assertContains(response, "Invalid IP address or network prefix: nonsense")

    def test_the_form_asks_the_page_to_check_the_list_as_it_is_typed(self):
        body = self.client.get(
            reverse("punch-rule-form", args=["network"]), **HX
        ).content.decode()
        self.assertIn("data-ip-list", body)
        self.assertIn("validAddress", body, "the checking script is on the page")

    def test_the_users_own_network_covers_their_machine_and_gateway_but_not_the_next_range(
        self,
    ):
        import ipaddress

        covered = ipaddress.ip_network("10.0.20.65/23", strict=False)
        for inside in ("10.0.20.65", "10.0.20.1", "10.0.21.254"):
            self.assertIn(ipaddress.ip_address(inside), covered)
        for outside in ("10.0.19.255", "10.0.22.1", "172.27.192.1", "192.168.0.10"):
            self.assertNotIn(ipaddress.ip_address(outside), covered)

    def test_the_default_list_takes_the_range_and_refuses_a_wrong_line(self):
        default = ip_rule(self.company, allowed=())
        url = reverse("punch-default-form", args=["network", default.pk])
        self.client.post(
            url, {"addresses": "10.0.20.0/23\n203.0.113.9", "is_enabled": "on"}, **HX
        )
        self.assertEqual(
            AttendanceAllowedIP.objects.get(pk=default.pk).additional_data[
                "allowed_ips"
            ],
            ["10.0.20.0/23", "203.0.113.9"],
        )
        response = self.client.post(
            url, {"addresses": "10.0.20.0/23\nnonsense", "is_enabled": "on"}, **HX
        )
        self.assertContains(response, "Invalid IP address or network prefix: nonsense")
        self.assertEqual(
            AttendanceAllowedIP.objects.get(pk=default.pk).additional_data[
                "allowed_ips"
            ],
            ["10.0.20.0/23", "203.0.113.9"],
        )


class YourAddressHintTests(SettingsBase):
    """The IP Restriction page tells the admin the address the server sees, to be entered as the office network."""

    def test_the_page_shows_the_address_the_server_sees(self):
        response = self.client.get(
            reverse("ip-restriction-settings"), REMOTE_ADDR="203.0.113.77"
        )
        self.assertContains(response, "203.0.113.77")
        self.assertContains(response, "HORILLA_TRUSTED_PROXIES")
