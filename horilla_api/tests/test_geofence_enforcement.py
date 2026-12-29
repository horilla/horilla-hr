"""
The punch restriction must fail *closed* on the punch endpoints.

``ClockInAPIView``/``ClockOutAPIView`` previously wrapped the whole fence
check in a bare ``except: pass``. A missing company, an absent ``geo_fencing``
relation, or a geopy timeout inside the location check therefore allowed the
punch -- the exact case the fence exists to prevent. These tests pin the
corrected behaviour: a restriction that is *on* but cannot be evaluated denies.

Deliberately unit tests over ``geofence_denial`` rather than end-to-end
endpoint tests: the call sites are two lines each, while every branch that
matters lives in the helper, and driving clock-in end to end would drag in
shifts, schedules and work-info fixtures that prove nothing extra here.

The decision itself is ``attendance.methods.punch_restrictions.evaluate_punch``, patched here so these
tests cover only what this endpoint does with it: the contract against real fences and real requests is
``geofencing.tests.test_legacy_contract``, and the decision matrix is ``attendance.tests.test_punch_restrictions``.

Note that ``geofencing`` *is* installed, though not from settings -- it is
appended to INSTALLED_APPS as an import side effect in
``horilla_api/__init__.py``. The enforcement path this covers is live.
"""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from attendance.methods.punch_restrictions import (
    ALLOWED,
    NEITHER,
    NETWORK,
    OUTSIDE,
    UNVERIFIED,
    PunchDecision,
)
from horilla_api.api_views.attendance.views import geofence_denial

EVALUATE = "attendance.methods.punch_restrictions.evaluate_punch"


class _Req:
    """Minimal stand-in for the DRF request the helper reads."""

    def __init__(self, company, data=None):
        self.user = SimpleNamespace(
            id=7,
            employee_get=SimpleNamespace(get_company=lambda: company),
        )
        self.data = (
            data if data is not None else {"latitude": "12.97", "longitude": "77.59"}
        )
        self.META = {"REMOTE_ADDR": "203.0.113.10"}


class FailClosedTests(SimpleTestCase):
    def test_a_check_that_raises_denies_the_punch(self):
        """The regression: an erroring check must NOT allow the punch."""
        with patch(EVALUATE, side_effect=RuntimeError("geopy timeout")):
            denial = geofence_denial(_Req(object()))
        self.assertIsNotNone(denial, "an unevaluable restriction must deny the punch")
        self.assertEqual(denial.status_code, 503)

    def test_an_allowed_decision_lets_the_punch_go_on(self):
        with patch(EVALUATE, return_value=ALLOWED):
            self.assertIsNone(geofence_denial(_Req(object())))

    def test_no_employee_has_nothing_to_enforce(self):
        no_employee = SimpleNamespace(user=SimpleNamespace(id=1), data={}, META={})
        with patch(EVALUATE) as evaluate:
            self.assertIsNone(geofence_denial(no_employee))
        evaluate.assert_not_called()

    def test_an_employee_without_a_company_has_only_the_check_in_switch(self):
        with patch(EVALUATE, return_value=ALLOWED) as evaluate:
            self.assertIsNone(geofence_denial(_Req(None)))
        self.assertIsNone(evaluate.call_args.kwargs["fence_company"])
        self.assertIsNone(evaluate.call_args.kwargs["ip_company"])


class DenialShapeTests(SimpleTestCase):
    """What the app receives for each way a punch can be refused."""

    def refuse(self, reason, data=None):
        with patch(EVALUATE, return_value=PunchDecision(False, reason)):
            return geofence_denial(_Req(object(), data))

    def test_outside_is_the_400_the_app_already_handles(self):
        denial = self.refuse(OUTSIDE)
        self.assertEqual(
            (denial.status_code, denial.data),
            (400, {"message": "Outside the geofence"}),
        )

    def test_a_missing_coordinate_returns_the_serializers_errors(self):
        denial = self.refuse(UNVERIFIED, data={})
        self.assertEqual(denial.status_code, 400)
        self.assertEqual(set(denial.data), {"latitude", "longitude"})

    def test_a_well_formed_but_unverifiable_location_is_the_503_it_always_was(self):
        denial = self.refuse(UNVERIFIED)
        self.assertEqual(denial.status_code, 503)
        self.assertIn("error", denial.data)

    def test_a_network_or_combined_refusal_is_a_400_with_a_message(self):
        for reason in (NETWORK, NEITHER):
            with self.subTest(reason=reason):
                denial = self.refuse(reason)
                self.assertEqual(denial.status_code, 400)
                self.assertIn("message", denial.data)

    def test_an_unknown_reason_refuses_rather_than_guesses(self):
        denial = self.refuse("something-new")
        self.assertEqual(denial.status_code, 400)

    def test_the_mobile_channel_is_what_is_asked_for(self):
        with patch(EVALUATE, return_value=ALLOWED) as evaluate:
            geofence_denial(_Req(object()))
        self.assertEqual(evaluate.call_args.kwargs["channel"], "mobile")
        self.assertEqual(evaluate.call_args.kwargs["latitude"], "12.97")
        self.assertEqual(evaluate.call_args.kwargs["ip"](), "203.0.113.10")
