"""
Every treatment, end to end, on the real punch endpoints: the browser's clock in and clock out, and the
mobile punch check, with a fence and an IP list both switched on and an employee set to each treatment.

The browser checks the place and the network; so does the mobile app, unless the company leaves the network out
for it, and then only the place counts there.
"""

from django.contrib.messages import get_messages
from django.urls import reverse

from attendance.models import AttendanceActivity
from base.models import EmployeePunchTreatment, PunchTreatment
from geofencing.models import GeoFencing
from geofencing.tests.legacy_fixtures import INSIDE, OUTSIDE, fence, ip_rule
from geofencing.tests.test_legacy_contract import OFFICE_IP, OTHER_IP, LegacyBase

ALL, ANY, LOCATION, NETWORK, NONE = (
    PunchTreatment.ALL,
    PunchTreatment.ANY,
    PunchTreatment.LOCATION_ONLY,
    PunchTreatment.NETWORK_ONLY,
    PunchTreatment.NONE,
)


def web_allows(mode, place_ok, network_ok):
    return {
        NONE: True,
        ALL: place_ok and network_ok,
        ANY: place_ok or network_ok,
        LOCATION: place_ok,
        NETWORK: network_ok,
    }[mode]


def mobile_allows(mode, place_ok):
    """The network is left out on mobile, so only what is left of the treatment counts."""
    return {
        NONE: True,
        ALL: place_ok,
        ANY: place_ok,
        LOCATION: place_ok,
        NETWORK: True,
    }[mode]


class TreatmentEndToEndTests(LegacyBase):
    def setUp(self):
        super().setUp()
        fence(self.acme)
        ip_rule(self.acme)

    def treat(self, mode):
        EmployeePunchTreatment.objects.update_or_create(
            employee_id=self.employee, defaults={"mode": mode}
        )
        self.user = type(self.user).objects.get(pk=self.user.pk)
        self.client.force_login(self.user)

    def clock_out(self, where, ip):
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        params = {"latitude": where[0], "longitude": where[1], "accuracy": 10}
        response = self.client.post(
            reverse("clock-out"), params, HTTP_HX_REQUEST="true", REMOTE_ADDR=ip
        )
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_clocking_in_on_the_web_follows_the_treatment(self):
        for mode in (ALL, ANY, LOCATION, NETWORK, NONE):
            for place, place_ok in ((INSIDE, True), (OUTSIDE, False)):
                for ip, network_ok in ((OFFICE_IP, True), (OTHER_IP, False)):
                    with self.subTest(mode=mode, place=place_ok, network=network_ok):
                        AttendanceActivity.objects.all().delete()
                        self.treat(mode)
                        _, recorded = self.punch(place, ip)
                        self.assertEqual(
                            recorded, web_allows(mode, place_ok, network_ok)
                        )

    def test_clocking_out_on_the_web_follows_the_treatment(self):
        for mode in (ALL, ANY, LOCATION, NETWORK, NONE):
            for place, place_ok in ((INSIDE, True), (OUTSIDE, False)):
                for ip, network_ok in ((OFFICE_IP, True), (OTHER_IP, False)):
                    with self.subTest(mode=mode, place=place_ok, network=network_ok):
                        AttendanceActivity.objects.all().delete()
                        self.treat(NONE)
                        _, recorded = self.punch(INSIDE, OFFICE_IP)
                        self.assertTrue(
                            recorded, "clocked in first, with nothing in the way"
                        )
                        self.treat(mode)
                        self.clock_out(place, ip)
                        closed = AttendanceActivity.objects.filter(
                            clock_out__isnull=False
                        ).exists()
                        self.assertEqual(closed, web_allows(mode, place_ok, network_ok))

    def test_the_mobile_punch_follows_the_treatment(self):
        # the request of ``api_denial`` comes from an address outside the network
        for mode in (ALL, ANY, LOCATION, NETWORK, NONE):
            for place, place_ok in ((INSIDE, True), (OUTSIDE, False)):
                with self.subTest(mode=mode, place=place_ok):
                    self.treat(mode)
                    denial = self.api_denial(place)
                    self.assertEqual(denial is None, web_allows(mode, place_ok, False))
                    if denial is not None:
                        self.assertEqual(denial.status_code, 400)

    def test_the_mobile_punch_when_the_company_leaves_the_network_out(self):
        PunchTreatment.objects.create(company_id=self.acme, check_ip_on_mobile=False)
        for mode in (ALL, ANY, LOCATION, NETWORK, NONE):
            for place, place_ok in ((INSIDE, True), (OUTSIDE, False)):
                with self.subTest(mode=mode, place=place_ok):
                    self.treat(mode)
                    denial = self.api_denial(place)
                    self.assertEqual(denial is None, mobile_allows(mode, place_ok))
                    if denial is not None:
                        self.assertEqual(denial.status_code, 400)

    def test_an_employee_with_no_treatment_is_treated_as_any_one_restriction_is_enough(
        self,
    ):
        self.assertEqual(EmployeePunchTreatment.objects.count(), 0)
        for place, place_ok in ((INSIDE, True), (OUTSIDE, False)):
            for ip, network_ok in ((OFFICE_IP, True), (OTHER_IP, False)):
                with self.subTest(place=place_ok, network=network_ok):
                    AttendanceActivity.objects.all().delete()
                    _, recorded = self.punch(place, ip)
                    self.assertEqual(recorded, web_allows(ANY, place_ok, network_ok))


class UnrestrictedOutEndToEndTests(LegacyBase):
    """With the toggle on, only checking in has to be inside the place and on the network."""

    treat = TreatmentEndToEndTests.treat
    clock_out = TreatmentEndToEndTests.clock_out

    def setUp(self):
        super().setUp()
        fence(self.acme)
        ip_rule(self.acme)
        from base.models import AttendanceAllowedIP
        from geofencing.models import GeoFencingScope

        self.fence_row = GeoFencing.objects.get(company_id=self.acme)
        GeoFencingScope.objects.create(
            fence=self.fence_row, company_id=self.acme, unrestricted_out=True
        )
        rule = AttendanceAllowedIP.objects.get(company_id=self.acme)
        rule.additional_data = {**rule.additional_data, "unrestricted_out": True}
        rule.save()
        self.treat(ALL)

    def api_denial_for(self, where, clock_out):
        from rest_framework.parsers import JSONParser
        from rest_framework.request import Request
        from rest_framework.test import APIRequestFactory, force_authenticate

        from horilla_api.api_views.attendance.views import geofence_denial

        raw = APIRequestFactory().post(
            "/", {"latitude": where[0], "longitude": where[1]}, format="json"
        )
        force_authenticate(raw, user=self.user)
        return geofence_denial(
            Request(raw, parsers=[JSONParser()]), clock_out=clock_out
        )

    def test_checking_in_is_still_refused_from_the_wrong_place_and_network(self):
        _, recorded = self.punch(OUTSIDE, OTHER_IP)
        self.assertFalse(recorded)

    def test_checking_out_on_the_web_is_allowed_from_anywhere(self):
        _, recorded = self.punch(INSIDE, OFFICE_IP)
        self.assertTrue(recorded)
        self.clock_out(OUTSIDE, OTHER_IP)
        self.assertTrue(
            AttendanceActivity.objects.filter(clock_out__isnull=False).exists()
        )

    def test_checking_out_on_mobile_is_allowed_from_anywhere_but_checking_in_is_not(
        self,
    ):
        self.assertIsNotNone(self.api_denial_for(OUTSIDE, clock_out=False))
        self.assertIsNone(self.api_denial_for(OUTSIDE, clock_out=True))

    def test_without_the_toggle_checking_out_is_restricted_as_before(self):
        from geofencing.models import GeoFencingScope

        GeoFencingScope.objects.filter(fence=self.fence_row).update(
            unrestricted_out=False
        )
        self.assertIsNotNone(self.api_denial_for(OUTSIDE, clock_out=True))
