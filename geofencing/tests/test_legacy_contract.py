"""
What geofencing and the IP allow-list do today, pinned against rows written the way a deployment that
already uses them has them.

Multiple locations, IP rules and assignments are built on top of these rows. Nothing here may change:
a company with only the old rows must be treated exactly as before, and reading them must never
alter them. Rows come from ``legacy_fixtures`` (written without ``save()``, as legacy rows were).
"""

from types import SimpleNamespace

from django.contrib.messages import get_messages
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory, force_authenticate

from attendance.models import AttendanceActivity, AttendanceGeneralSetting
from base.models import AttendanceAllowedIP, PunchTreatment
from geofencing.models import GeoFencing
from geofencing.tests.legacy_fixtures import INSIDE, OUTSIDE, fence, ip_rule, snapshot
from horilla.testkit import make_company, make_employee, make_user

OFFICE_IP = "203.0.113.10"  # inside 203.0.113.0/24, the default allow-list
OTHER_IP = "198.51.100.77"
NOT_AUTHORIZED = "network is not authorized"
OUTSIDE_FENCE = "outside the permitted work location"
NO_LOCATION = "Could not verify your location"


@override_settings(PAIR_PUNCHES=True)
class LegacyBase(TestCase):
    def setUp(self):
        self.acme = make_company("Acme")
        self.globex = make_company("Globex", hq=False)
        # a user who can see several companies, so "all companies" can be selected
        self.user = make_user("legacy-user", is_superuser=True)
        self.employee = make_employee(
            company=self.acme, email="legacy@test.horilla", user=self.user
        )
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.client.force_login(self.user)
        for company in (None, self.acme):
            AttendanceGeneralSetting.objects.entire().update_or_create(
                company_id=company, defaults={"enable_check_in": True}
            )

    def punch(self, where=INSIDE, ip=OFFICE_IP, selected=None):
        """Clock in from a browser: the messages the employee sees, and whether a punch was recorded."""
        session = self.client.session
        session["selected_company"] = "all" if selected == "all" else str(self.acme.pk)
        session.save()
        before = AttendanceActivity.objects.count()
        params = (
            {"latitude": where[0], "longitude": where[1], "accuracy": 10}
            if where
            else {}
        )
        response = self.client.post(
            reverse("clock-in"), params, HTTP_HX_REQUEST="true", REMOTE_ADDR=ip
        )
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        return messages, AttendanceActivity.objects.count() > before

    def api_denial(self, where=INSIDE):
        """The mobile punch endpoints' fence check, driven through a real DRF request."""
        from horilla_api.api_views.attendance.views import geofence_denial

        raw = APIRequestFactory().post(
            "/", {"latitude": where[0], "longitude": where[1]}, format="json"
        )
        force_authenticate(raw, user=self.user)
        return geofence_denial(Request(raw, parsers=[JSONParser()]))


class FenceResolutionTests(LegacyBase):
    def test_a_company_uses_its_own_fence_whatever_the_global_one_says(self):
        fence(None, radius=500)
        own = fence(self.acme, radius=50)
        self.assertEqual(GeoFencing.for_company(self.acme), own)

    def test_a_switched_off_company_fence_still_overrides_an_enabled_global_one(self):
        fence(None, start=True)
        off = fence(self.globex, start=False)
        self.assertEqual(GeoFencing.for_company(self.globex), off)
        self.assertFalse(GeoFencing.for_company(self.globex).start)

    def test_a_company_without_a_fence_falls_back_to_the_global_one(self):
        global_fence = fence(None)
        self.assertEqual(GeoFencing.for_company(self.globex), global_fence)

    def test_no_fence_at_all_is_none(self):
        self.assertIsNone(GeoFencing.for_company(self.acme))
        self.assertIsNone(GeoFencing.for_company(None))


class MobileConfigContractTests(LegacyBase):
    """The JSON the app already parses, key for key. Newer keys are added beside them, never in their place."""

    NEW_KEYS = ("geofences", "location_required")

    def block(self):
        from horilla_api.api_views.mobile.views import _geofence_block

        return {
            k: v
            for k, v in _geofence_block(self.employee).items()
            if k not in self.NEW_KEYS
        }

    def test_an_enabled_fence_reports_its_centre_and_radius(self):
        fence(self.acme, radius=120, latitude=12.97, longitude=77.59)
        self.assertEqual(
            self.block(),
            {
                "enabled": True,
                "latitude": 12.97,
                "longitude": 77.59,
                "radius_in_meters": 120,
            },
        )

    def test_a_switched_off_or_missing_fence_reports_only_enabled_false(self):
        self.assertEqual(self.block(), {"enabled": False})
        fence(self.acme, start=False)
        self.assertEqual(self.block(), {"enabled": False})

    def test_the_global_fence_is_reported_to_a_company_without_its_own(self):
        fence(None, radius=300)
        self.assertEqual(self.block()["radius_in_meters"], 300)


class WebFenceContractTests(LegacyBase):
    def test_inside_the_fence_the_punch_is_recorded(self):
        fence(self.acme)
        messages, recorded = self.punch(INSIDE)
        self.assertTrue(recorded, messages)
        self.assertFalse([m for m in messages if OUTSIDE_FENCE in m])

    def test_outside_the_fence_the_punch_is_refused(self):
        fence(self.acme)
        messages, recorded = self.punch(OUTSIDE)
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if OUTSIDE_FENCE in m], messages)

    def test_a_punch_with_no_location_is_refused_while_the_fence_is_on(self):
        fence(self.acme)
        messages, recorded = self.punch(where=None)
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if NO_LOCATION in m], messages)

    def test_a_switched_off_fence_blocks_nobody(self):
        fence(self.acme, start=False)
        messages, recorded = self.punch(OUTSIDE)
        self.assertTrue(recorded, messages)

    def test_with_all_companies_selected_the_employees_own_company_fence_applies(self):
        fence(self.acme)
        messages, recorded = self.punch(OUTSIDE, selected="all")
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if OUTSIDE_FENCE in m], messages)


class WebIpContractTests(LegacyBase):
    def test_an_address_in_the_list_may_punch(self):
        ip_rule(self.acme)
        self.assertTrue(self.punch(ip=OFFICE_IP)[1])

    def test_an_address_outside_the_list_is_refused(self):
        ip_rule(self.acme)
        messages, recorded = self.punch(ip=OTHER_IP)
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if NOT_AUTHORIZED in m], messages)

    def test_a_single_address_in_the_list_matches_exactly_that_address(self):
        ip_rule(self.acme, allowed=("198.51.100.77",))
        self.assertTrue(self.punch(ip="198.51.100.77")[1])

    def test_a_single_address_in_the_list_does_not_match_its_neighbour(self):
        ip_rule(self.acme, allowed=("198.51.100.77",))
        self.assertFalse(self.punch(ip="198.51.100.78")[1])

    def test_an_enabled_rule_with_nothing_in_its_list_refuses_everyone(self):
        for raw in ({"allowed_ips": []}, {}, None):
            with self.subTest(additional_data=raw):
                AttendanceAllowedIP.objects.entire().delete()
                ip_rule(self.acme, raw=raw)
                messages, recorded = self.punch(ip=OFFICE_IP)
                self.assertFalse(recorded)
                self.assertTrue([m for m in messages if NOT_AUTHORIZED in m], messages)

    def test_an_entry_that_is_not_an_address_is_skipped_not_fatal(self):
        ip_rule(self.acme, allowed=("not-an-ip", "203.0.113.0/24"))
        self.assertTrue(self.punch(ip=OFFICE_IP)[1])

    def test_no_rule_row_at_all_allows_any_address(self):
        self.assertTrue(self.punch(ip=OTHER_IP)[1])

    def test_a_switched_off_rule_allows_any_address(self):
        ip_rule(self.acme, enabled=False)
        self.assertTrue(self.punch(ip=OTHER_IP)[1])

    def test_with_all_companies_selected_the_rule_without_a_company_applies(self):
        ip_rule(None)
        messages, recorded = self.punch(ip=OTHER_IP, selected="all")
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if NOT_AUTHORIZED in m], messages)
        self.assertTrue(self.punch(ip=OFFICE_IP, selected="all")[1])


class FenceAndIpTogetherTests(LegacyBase):
    """
    With both switched on and the treatment "every restriction must be met" (what such a company had before
    treatments existed) the address and the place both need to be right.
    """

    def setUp(self):
        super().setUp()
        fence(self.acme)
        ip_rule(self.acme)
        PunchTreatment.objects.create(company_id=self.acme, mode=PunchTreatment.ALL)

    def test_right_address_and_right_place_may_punch(self):
        self.assertTrue(self.punch(INSIDE, OFFICE_IP)[1])

    def test_right_place_on_the_wrong_network_is_refused_for_the_network(self):
        messages, recorded = self.punch(INSIDE, OTHER_IP)
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if NOT_AUTHORIZED in m], messages)

    def test_right_network_in_the_wrong_place_is_refused_for_the_place(self):
        messages, recorded = self.punch(OUTSIDE, OFFICE_IP)
        self.assertFalse(recorded)
        self.assertTrue([m for m in messages if OUTSIDE_FENCE in m], messages)


class FenceAndIpTogetherByDefaultTests(LegacyBase):
    """Employees with no treatment of their own: any one active restriction is enough."""

    def setUp(self):
        super().setUp()
        fence(self.acme)
        ip_rule(self.acme)

    def test_the_right_place_on_the_wrong_network_may_punch(self):
        self.assertTrue(self.punch(INSIDE, OTHER_IP)[1])

    def test_the_right_network_in_the_wrong_place_may_punch(self):
        self.assertTrue(self.punch(OUTSIDE, OFFICE_IP)[1])

    def test_the_wrong_place_on_the_wrong_network_is_refused(self):
        self.assertFalse(self.punch(OUTSIDE, OTHER_IP)[1])


class ApiFenceContractTests(LegacyBase):
    """The mobile punch endpoints' decision: None lets the punch go on, a response stops it."""

    def test_inside_the_fence_the_punch_goes_on(self):
        fence(self.acme)
        self.assertIsNone(self.api_denial(INSIDE))

    def test_outside_the_fence_the_punch_is_stopped_with_a_400(self):
        fence(self.acme)
        denial = self.api_denial(OUTSIDE)
        self.assertEqual(denial.status_code, 400)

    def test_no_fence_or_a_switched_off_one_stops_nobody(self):
        self.assertIsNone(self.api_denial(OUTSIDE))
        fence(self.acme, start=False)
        self.assertIsNone(self.api_denial(OUTSIDE))

    def test_the_api_checks_the_ip_allow_list(self):
        """The allow-list counts for the app too, unless the company leaves the app out."""
        ip_rule(self.acme, allowed=("192.0.2.1",))
        self.assertEqual(self.api_denial(INSIDE).status_code, 400)
        PunchTreatment.objects.create(company_id=self.acme, check_ip_on_mobile=False)
        self.assertIsNone(self.api_denial(INSIDE))


class ReadingNeverChangesRowsTests(LegacyBase):
    def test_every_check_leaves_the_existing_rows_untouched(self):
        fence(None, radius=500)
        fence(self.acme)
        fence(self.globex, start=False)
        ip_rule(self.acme)
        ip_rule(None, enabled=False, raw={})
        before = snapshot()
        self.assertEqual(len(before["geofencing_geofencing"]), 3)
        self.assertEqual(len(before["base_attendanceallowedip"]), 2)

        for company in (None, self.acme, self.globex):
            GeoFencing.for_company(company)
        self.punch(INSIDE, OFFICE_IP)
        self.punch(OUTSIDE, OTHER_IP)
        self.punch(INSIDE, OFFICE_IP, selected="all")
        self.api_denial(INSIDE)
        self.api_denial(OUTSIDE)
        from horilla_api.api_views.mobile.views import _geofence_block

        _geofence_block(self.employee)

        self.assertEqual(snapshot(), before)


class MobileSitesTests(LegacyBase):
    """The newer keys: every place the employee may punch from, and whether the app should check them."""

    def block(self):
        from horilla_api.api_views.mobile.views import _geofence_block

        return _geofence_block(self.employee)

    def site(self, name="Branch", **extra):
        from geofencing.models import GeoLocation

        return GeoLocation.objects.create(
            company_id=self.acme,
            name=name,
            latitude=28.6,
            longitude=77.2,
            radius_in_meters=80,
            **extra
        )

    def test_a_company_with_only_the_old_fence_lists_just_that_fence(self):
        fence(self.acme, radius=120, latitude=12.97, longitude=77.59)
        block = self.block()
        self.assertEqual(
            block["geofences"],
            [
                {
                    "name": "Default Location",
                    "latitude": 12.97,
                    "longitude": 77.59,
                    "radius_in_meters": 120,
                    "unrestricted_out": False,
                }
            ],
        )
        self.assertTrue(block["location_required"])

    def test_nothing_set_up_lists_nothing_and_requires_nothing(self):
        block = self.block()
        self.assertEqual(
            (block["geofences"], block["location_required"], block["enabled"]),
            ([], False, False),
        )

    def test_every_place_that_reaches_the_employee_is_listed(self):
        fence(self.acme)
        self.site("Branch")
        names = [g["name"] for g in self.block()["geofences"]]
        self.assertEqual(names, ["Default Location", "Branch"])

    def test_a_place_that_does_not_reach_the_employee_is_not_listed(self):
        rule = self.site("Elsewhere")
        rule.excluded_employees.add(self.employee)
        self.assertEqual(self.block()["geofences"], [])

    def test_an_employee_reached_only_by_extra_places_still_has_them_listed_while_the_old_keys_stay_off(
        self,
    ):
        self.site("Branch")
        block = self.block()
        self.assertEqual(len(block["geofences"]), 1)
        self.assertTrue(block["location_required"])
        self.assertFalse(
            block["enabled"],
            "an app that reads only the old keys must not block a punch the server allows",
        )

    def test_a_default_narrowed_away_from_the_employee_is_not_listed_or_reported_in_the_old_keys(
        self,
    ):
        from geofencing.models import GeoFencingScope

        default = fence(self.acme)
        scope = GeoFencingScope.objects.create(fence=default, company_id=self.acme)
        scope.excluded_employees.add(self.employee)
        block = self.block()
        self.assertEqual(block["geofences"], [])
        self.assertEqual(block["enabled"], False)

    def test_the_treatment_decides_whether_the_app_checks_the_places(self):
        from base.models import EmployeePunchTreatment

        fence(self.acme)
        expected = {
            PunchTreatment.ALL: True,
            PunchTreatment.ANY: True,
            PunchTreatment.LOCATION_ONLY: True,
            PunchTreatment.NETWORK_ONLY: False,
            PunchTreatment.NONE: False,
        }
        for mode, required in expected.items():
            with self.subTest(mode=mode):
                EmployeePunchTreatment.objects.update_or_create(
                    employee_id=self.employee, defaults={"mode": mode}
                )
                self.employee = type(self.employee).objects.get(pk=self.employee.pk)
                block = self.block()
                self.assertEqual(block["location_required"], required)
                self.assertEqual(
                    len(block["geofences"]), 1, "the places are listed either way"
                )

    def test_a_place_that_does_not_restrict_checking_out_says_so(self):
        self.site("Open Out", unrestricted_out=True)
        self.site("Strict")
        flags = {g["name"]: g["unrestricted_out"] for g in self.block()["geofences"]}
        self.assertEqual(flags, {"Open Out": True, "Strict": False})
