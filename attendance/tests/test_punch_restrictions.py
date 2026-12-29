"""The punch decision: locations, networks and treatments, each reaching the employees it is assigned to."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from attendance.methods.punch_restrictions import (
    MOBILE,
    NEITHER,
    NETWORK,
    OUTSIDE,
    UNVERIFIED,
    WEB,
    evaluate_punch,
)
from base.models import AllowedNetwork, EmployeePunchTreatment, PunchTreatment
from geofencing.models import GeoFencingScope, GeoLocation
from geofencing.tests.legacy_fixtures import fence, ip_rule
from geofencing.tests.people import Org, staff
from horilla.testkit import make_company

HQ = ("12.97", "77.59")  # inside the default fence's own coordinates
BRANCH = ("28.61", "77.20")  # a second site
FAR = ("40.0", "-74.0")  # inside nothing
HQ_IP = "203.0.113.10"  # in the company's default list
BRANCH_IP = "198.51.100.9"  # in an extra network
ELSEWHERE_IP = "192.0.2.50"


class EngineBase(TestCase):
    def setUp(self):
        self.company = make_company("Engine Co")
        self.other = make_company("Other Co", hq=False)
        self.org = Org()
        o = self.org
        self.ada = staff(
            self.company, "ada@e.test", "Ada", department=o.sales, shift=o.day
        )
        self.bob = staff(
            self.company, "bob@e.test", "Bob", department=o.ops, shift=o.night
        )
        self.cy = staff(self.company, "cy@e.test", "Cy")

    def decide(
        self, employee, where=HQ, ip=HQ_IP, channel=WEB, company=None, clock_out=False
    ):
        company = company or self.company
        lat, lon = where if where else (None, None)
        return evaluate_punch(
            employee,
            fence_company=company,
            ip_company=company,
            latitude=lat,
            longitude=lon,
            ip=ip,
            channel=channel,
            clock_out=clock_out,
        )

    def site(self, name="Branch", where=BRANCH, company=None, to=None, **extra):
        rule = GeoLocation.objects.create(
            company_id=company or self.company,
            name=name,
            latitude=float(where[0]),
            longitude=float(where[1]),
            radius_in_meters=100,
            **extra,
        )
        self.assign(rule, to)
        return rule

    def network(
        self,
        value="198.51.100.0/24",
        label="Branch Net",
        company=None,
        to=None,
        **extra,
    ):
        rule = AllowedNetwork.objects.create(
            company_id=company or self.company, label=label, network=value, **extra
        )
        self.assign(rule, to)
        return rule

    def treat(self, mode, *, to=None, company=None, **extra):
        rule = PunchTreatment.objects.create(
            company_id=company or self.company, mode=mode, **extra
        )
        self.assign(rule, to)
        return rule

    @staticmethod
    def assign(rule, to):
        """``to`` is ``{"departments": [...], "employees": [...]}`` and so on; None reaches the whole company."""
        for group, items in (to or {}).items():
            getattr(rule, group).set(items)


class WithoutAnythingNewTests(EngineBase):
    """Exactly the behaviour before locations, networks and treatments existed."""

    def test_nothing_switched_on_allows_everyone(self):
        self.assertTrue(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_by_default_any_one_active_restriction_is_enough(self):
        fence(self.company)
        ip_rule(self.company)
        self.assertTrue(self.decide(self.ada, HQ, HQ_IP).allowed)
        self.assertTrue(
            self.decide(self.ada, FAR, HQ_IP).allowed, "the network is right"
        )
        self.assertTrue(
            self.decide(self.ada, HQ, ELSEWHERE_IP).allowed, "the place is right"
        )
        self.assertEqual(self.decide(self.ada, FAR, ELSEWHERE_IP).reason, NEITHER)

    def test_every_restriction_that_is_on_must_be_met_when_the_treatment_says_so(self):
        fence(self.company)
        ip_rule(self.company)
        EmployeePunchTreatment.objects.create(
            employee_id=self.ada, mode=PunchTreatment.ALL
        )
        ada = type(self.ada).objects.get(pk=self.ada.pk)
        self.assertTrue(self.decide(ada, HQ, HQ_IP).allowed)
        self.assertEqual(self.decide(ada, FAR, HQ_IP).reason, OUTSIDE)
        self.assertEqual(self.decide(ada, HQ, ELSEWHERE_IP).reason, NETWORK)

    def test_failing_both_is_refused_for_the_network_first_when_every_restriction_must_be_met(
        self,
    ):
        fence(self.company)
        ip_rule(self.company)
        self.treat(PunchTreatment.ALL)
        self.assertEqual(self.decide(self.ada, FAR, ELSEWHERE_IP).reason, NETWORK)

    def test_a_treatment_set_for_the_employee_is_used_instead_of_the_default(self):
        fence(self.company)
        ip_rule(self.company)
        for mode, where, ip, allowed in (
            (PunchTreatment.NONE, FAR, ELSEWHERE_IP, True),
            (PunchTreatment.LOCATION_ONLY, HQ, ELSEWHERE_IP, True),
            (PunchTreatment.LOCATION_ONLY, FAR, HQ_IP, False),
            (PunchTreatment.NETWORK_ONLY, FAR, HQ_IP, True),
            (PunchTreatment.NETWORK_ONLY, HQ, ELSEWHERE_IP, False),
        ):
            with self.subTest(mode=mode, where=where, ip=ip):
                EmployeePunchTreatment.objects.update_or_create(
                    employee_id=self.ada, defaults={"mode": mode}
                )
                ada = type(self.ada).objects.get(pk=self.ada.pk)
                self.assertEqual(self.decide(ada, where, ip).allowed, allowed)

    def test_a_treatment_set_for_the_employee_beats_a_rule_that_reaches_them(self):
        fence(self.company)
        ip_rule(self.company)
        self.treat(PunchTreatment.NONE)
        EmployeePunchTreatment.objects.create(
            employee_id=self.ada, mode=PunchTreatment.ALL
        )
        ada = type(self.ada).objects.get(pk=self.ada.pk)
        self.assertEqual(self.decide(ada, FAR, HQ_IP).reason, OUTSIDE)
        self.assertTrue(
            self.decide(self.bob, FAR, ELSEWHERE_IP).allowed,
            "the rule still serves the others",
        )

    def test_a_missing_location_is_unverified_while_the_fence_is_on(self):
        fence(self.company)
        self.assertEqual(self.decide(self.ada, where=None).reason, UNVERIFIED)

    def test_a_coordinate_outside_the_globe_is_unverified_not_an_error(self):
        fence(self.company)
        for where in (("999", "77.59"), ("12.97", "-181"), ("abc", "def")):
            with self.subTest(where=where):
                self.assertEqual(self.decide(self.ada, where).reason, UNVERIFIED)

    def test_with_no_company_there_is_nothing_to_enforce(self):
        fence(None)
        decision = evaluate_punch(
            self.ada,
            fence_company=None,
            ip_company=None,
            latitude=FAR[0],
            longitude=FAR[1],
            ip=HQ_IP,
        )
        self.assertTrue(decision.allowed)

    def test_a_switched_off_fence_or_list_is_not_a_restriction(self):
        fence(self.company, start=False)
        ip_rule(self.company, enabled=False)
        self.assertTrue(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_the_mobile_channel_checks_the_network_too(self):
        fence(self.company)
        ip_rule(self.company)
        self.assertTrue(self.decide(self.ada, HQ, ELSEWHERE_IP, channel=MOBILE).allowed)
        self.assertTrue(self.decide(self.ada, FAR, HQ_IP, channel=MOBILE).allowed)
        self.assertEqual(
            self.decide(self.ada, FAR, ELSEWHERE_IP, channel=MOBILE).reason, NEITHER
        )

    def test_the_mobile_channel_is_left_out_when_the_company_says_so(self):
        fence(self.company)
        ip_rule(self.company)
        self.treat(PunchTreatment.DEFAULT_MODE, check_ip_on_mobile=False)
        self.assertTrue(self.decide(self.ada, HQ, ELSEWHERE_IP, channel=MOBILE).allowed)
        for ip in (HQ_IP, ELSEWHERE_IP):
            self.assertEqual(
                self.decide(self.ada, FAR, ip, channel=MOBILE).reason, OUTSIDE
            )


class LocationTests(EngineBase):
    def test_a_location_for_the_whole_company_restricts_everyone_to_it(self):
        self.site()
        for employee in (self.ada, self.bob, self.cy):
            self.assertTrue(self.decide(employee, BRANCH).allowed)
            self.assertEqual(self.decide(employee, FAR).reason, OUTSIDE)

    def test_it_stands_alone_without_any_default_fence(self):
        self.site()
        self.assertEqual(
            self.decide(self.ada, HQ).reason,
            OUTSIDE,
            "no default fence makes HQ a place too",
        )

    def test_next_to_the_default_fence_either_place_will_do(self):
        fence(self.company)
        self.site()
        self.assertTrue(self.decide(self.ada, HQ).allowed)
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)

    def test_an_assigned_location_restricts_only_the_people_it_reaches(self):
        self.site(to={"departments": [self.org.sales]})
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)
        self.assertTrue(
            self.decide(self.bob, FAR).allowed,
            "nothing reaches Bob: he is not restricted",
        )

    def test_with_a_default_fence_an_assigned_location_only_adds_a_place_for_its_people(
        self,
    ):
        fence(self.company)
        self.site(to={"employees": [self.ada]})
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)
        self.assertEqual(self.decide(self.bob, BRANCH).reason, OUTSIDE)
        self.assertTrue(self.decide(self.bob, HQ).allowed)

    def test_groups_that_narrow_work_for_a_location(self):
        self.site(to={"departments": [self.org.sales], "shifts": [self.org.day]})
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)
        self.assertTrue(self.decide(self.bob, FAR).allowed)

    def test_an_employee_can_be_reached_by_several_locations(self):
        other = ("19.07", "72.87")
        self.site("First", BRANCH, to={"employees": [self.ada]})
        self.site("Second", other, to={"departments": [self.org.sales]})
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)
        self.assertTrue(self.decide(self.ada, other).allowed)
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)

    def test_an_excluded_employee_is_not_restricted_by_the_location(self):
        rule = self.site(to={"departments": [self.org.sales]})
        rule.excluded_employees.add(self.ada)
        self.assertTrue(self.decide(self.ada, FAR).allowed)

    def test_an_inactive_location_restricts_nobody(self):
        self.site(is_active=False)
        self.assertTrue(self.decide(self.ada, FAR).allowed)

    def test_a_location_works_even_while_the_default_fence_is_switched_off(self):
        fence(self.company, start=False)
        self.site()
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)

    def test_the_default_fence_can_be_narrowed_to_some_of_the_company(self):
        default = fence(self.company)
        scope = GeoFencingScope.objects.create(fence=default, company_id=self.company)
        scope.departments.add(self.org.sales)
        self.assertEqual(
            self.decide(self.ada, FAR).reason,
            OUTSIDE,
            "Ada is in Sales: the default reaches her",
        )
        self.assertTrue(
            self.decide(self.bob, FAR).allowed,
            "Bob is in Operations: nothing reaches him",
        )
        self.assertTrue(self.decide(self.ada, HQ).allowed)

    def test_a_default_fence_narrowed_to_nobody_in_particular_still_covers_everyone(
        self,
    ):
        default = fence(self.company)
        GeoFencingScope.objects.create(fence=default, company_id=self.company)
        for employee in (self.ada, self.bob, self.cy):
            self.assertEqual(self.decide(employee, FAR).reason, OUTSIDE)

    def test_someone_can_be_left_out_of_the_default_fence(self):
        default = fence(self.company)
        scope = GeoFencingScope.objects.create(fence=default, company_id=self.company)
        scope.excluded_employees.add(self.bob)
        self.assertTrue(self.decide(self.bob, FAR).allowed)
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)

    def test_another_companys_location_does_not_reach_this_companys_employees(self):
        self.site(company=self.other)
        self.assertTrue(self.decide(self.ada, FAR).allowed)

    def test_the_global_default_fence_still_serves_a_company_without_its_own(self):
        fence(None)
        self.assertTrue(self.decide(self.ada, HQ).allowed)
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)


class NetworkTests(EngineBase):
    def test_a_network_for_the_whole_company_restricts_everyone_to_it(self):
        self.network()
        for employee in (self.ada, self.bob, self.cy):
            self.assertTrue(self.decide(employee, ip=BRANCH_IP).allowed)
            self.assertEqual(self.decide(employee, ip=ELSEWHERE_IP).reason, NETWORK)

    def test_it_needs_no_default_list(self):
        self.network()
        self.assertEqual(self.decide(self.ada, ip=HQ_IP).reason, NETWORK)

    def test_next_to_the_default_list_either_network_will_do(self):
        ip_rule(self.company)
        self.network()
        self.assertTrue(self.decide(self.ada, ip=HQ_IP).allowed)
        self.assertTrue(self.decide(self.ada, ip=BRANCH_IP).allowed)
        self.assertEqual(self.decide(self.ada, ip=ELSEWHERE_IP).reason, NETWORK)

    def test_an_assigned_network_restricts_only_the_people_it_reaches(self):
        self.network(to={"departments": [self.org.ops]})
        self.assertEqual(self.decide(self.bob, ip=ELSEWHERE_IP).reason, NETWORK)
        self.assertTrue(self.decide(self.bob, ip=BRANCH_IP).allowed)
        self.assertTrue(
            self.decide(self.ada, ip=ELSEWHERE_IP).allowed, "nothing reaches Ada"
        )

    def test_with_the_default_list_an_assigned_network_only_adds_an_address_for_its_people(
        self,
    ):
        ip_rule(self.company)
        self.network(to={"employees": [self.ada]})
        self.assertTrue(self.decide(self.ada, ip=BRANCH_IP).allowed)
        self.assertEqual(self.decide(self.bob, ip=BRANCH_IP).reason, NETWORK)

    def test_an_employee_can_be_reached_by_several_networks(self):
        self.network("198.51.100.0/24", "A", to={"employees": [self.ada]})
        self.network("192.0.2.0/24", "B", to={"departments": [self.org.sales]})
        self.assertTrue(self.decide(self.ada, ip=BRANCH_IP).allowed)
        self.assertTrue(self.decide(self.ada, ip=ELSEWHERE_IP).allowed)
        self.assertEqual(self.decide(self.ada, ip="10.9.9.9").reason, NETWORK)

    def test_an_excluded_employee_is_not_restricted_by_the_network(self):
        rule = self.network(to={"departments": [self.org.ops]})
        rule.excluded_employees.add(self.bob)
        self.assertTrue(self.decide(self.bob, ip=ELSEWHERE_IP).allowed)

    def test_an_inactive_network_restricts_nobody(self):
        self.network(is_active=False)
        self.assertTrue(self.decide(self.ada, ip=ELSEWHERE_IP).allowed)

    def test_a_network_works_even_while_the_default_list_is_switched_off(self):
        ip_rule(self.company, enabled=False)
        self.network()
        self.assertEqual(self.decide(self.ada, ip=ELSEWHERE_IP).reason, NETWORK)

    def test_another_companys_network_does_not_reach_this_companys_employees(self):
        self.network(company=self.other)
        self.assertTrue(self.decide(self.ada, ip=ELSEWHERE_IP).allowed)

    def test_an_unknown_address_is_refused_not_an_error(self):
        self.network()
        self.assertEqual(self.decide(self.ada, ip=None).reason, NETWORK)


class TreatmentTests(EngineBase):
    def setUp(self):
        super().setUp()
        fence(self.company)
        ip_rule(self.company)

    def test_any_one_met_restriction_is_enough(self):
        self.treat(PunchTreatment.ANY)
        self.assertTrue(self.decide(self.ada, HQ, ELSEWHERE_IP).allowed)
        self.assertTrue(self.decide(self.ada, FAR, HQ_IP).allowed)
        self.assertEqual(self.decide(self.ada, FAR, ELSEWHERE_IP).reason, NEITHER)

    def test_any_with_only_one_restriction_on_names_that_one(self):
        rule = self.company.attendance_allowed_ip
        rule.is_enabled = False
        rule.save()
        self.treat(PunchTreatment.ANY)
        self.assertEqual(self.decide(self.ada, FAR, HQ_IP).reason, OUTSIDE)

    def test_location_only_ignores_the_network(self):
        self.treat(PunchTreatment.LOCATION_ONLY)
        self.assertTrue(self.decide(self.ada, HQ, ELSEWHERE_IP).allowed)
        self.assertEqual(self.decide(self.ada, FAR, HQ_IP).reason, OUTSIDE)

    def test_network_only_ignores_the_location(self):
        self.treat(PunchTreatment.NETWORK_ONLY)
        self.assertTrue(self.decide(self.ada, FAR, HQ_IP).allowed)
        self.assertEqual(self.decide(self.ada, HQ, ELSEWHERE_IP).reason, NETWORK)

    def test_no_restriction_allows_everything(self):
        self.treat(PunchTreatment.NONE)
        self.assertTrue(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_an_inactive_treatment_is_ignored(self):
        self.treat(PunchTreatment.NONE, is_active=False)
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_the_employee_beats_a_group_beats_the_company(self):
        self.treat(PunchTreatment.ALL)  # the whole company
        self.treat(PunchTreatment.ANY, to={"departments": [self.org.sales]})  # sales
        self.treat(PunchTreatment.NONE, to={"employees": [self.ada]})  # Ada herself
        self.assertTrue(
            self.decide(self.ada, FAR, ELSEWHERE_IP).allowed, "her own treatment"
        )
        self.assertFalse(
            self.decide(self.cy, FAR, ELSEWHERE_IP).allowed, "the company's"
        )
        self.treat(PunchTreatment.ANY, to={"departments": [self.org.ops]})
        self.assertTrue(
            self.decide(self.bob, HQ, ELSEWHERE_IP).allowed, "his department's"
        )

    def test_between_equally_specific_treatments_the_strictest_wins(self):
        self.treat(PunchTreatment.NONE, to={"departments": [self.org.sales]})
        self.treat(PunchTreatment.ALL, to={"shifts": [self.org.day]})
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_a_treatment_assigned_to_other_people_does_not_apply(self):
        self.treat(PunchTreatment.NONE, to={"employees": [self.bob]})
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_an_excluded_employee_does_not_get_the_treatment(self):
        rule = self.treat(PunchTreatment.NONE, to={"departments": [self.org.sales]})
        rule.excluded_employees.add(self.ada)
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_another_companys_treatment_does_not_apply(self):
        self.treat(PunchTreatment.NONE, company=self.other)
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)

    def test_the_network_is_checked_on_mobile_unless_the_treatment_leaves_it_out(self):
        treatment = self.treat(PunchTreatment.ALL, check_ip_on_mobile=False)
        self.assertTrue(self.decide(self.ada, HQ, ELSEWHERE_IP, channel=MOBILE).allowed)
        treatment.check_ip_on_mobile = True
        treatment.save()
        self.assertEqual(
            self.decide(self.ada, HQ, ELSEWHERE_IP, channel=MOBILE).reason, NETWORK
        )
        self.assertTrue(self.decide(self.ada, HQ, HQ_IP, channel=MOBILE).allowed)

    def test_an_employee_we_cannot_identify_gets_only_what_covers_the_whole_company(
        self,
    ):
        self.treat(PunchTreatment.NONE, to={"employees": [self.ada]})
        decision = evaluate_punch(
            None,
            fence_company=self.company,
            ip_company=self.company,
            latitude=FAR[0],
            longitude=FAR[1],
            ip=ELSEWHERE_IP,
        )
        self.assertFalse(decision.allowed)


class LazyAddressTests(EngineBase):
    """The caller's address is worked out only when a network rule needs it."""

    def decide_with(self, lookup, channel=WEB):
        return evaluate_punch(
            self.ada,
            fence_company=self.company,
            ip_company=self.company,
            latitude=HQ[0],
            longitude=HQ[1],
            ip=lookup,
            channel=channel,
        )

    def test_a_company_with_no_network_rule_never_looks_the_address_up(self):
        fence(self.company)

        def boom():
            raise AssertionError("the address must not be read")

        self.assertTrue(self.decide_with(boom).allowed)

    def test_a_switched_off_list_never_looks_the_address_up(self):
        ip_rule(self.company, enabled=False)
        self.assertTrue(self.decide_with(lambda: 1 / 0).allowed)

    def test_a_network_that_does_not_reach_the_employee_never_looks_the_address_up(
        self,
    ):
        self.network(to={"employees": [self.bob]})
        self.assertTrue(self.decide_with(lambda: 1 / 0).allowed)

    def test_the_mobile_channel_without_the_network_check_never_looks_it_up(self):
        ip_rule(self.company)
        self.treat(PunchTreatment.DEFAULT_MODE, check_ip_on_mobile=False)
        self.assertTrue(self.decide_with(lambda: 1 / 0, channel=MOBILE).allowed)

    def test_a_network_that_reaches_the_employee_reads_it_once_and_uses_it(self):
        self.network()
        calls = []
        self.assertTrue(self.decide_with(lambda: calls.append(1) or BRANCH_IP).allowed)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.decide_with(lambda: ELSEWHERE_IP).reason, NETWORK)


class CostTests(EngineBase):
    def test_a_decision_costs_a_bounded_number_of_queries(self):
        for number in range(5):
            self.site(
                f"Site {number}",
                BRANCH,
                to={"employees": [self.ada], "departments": [self.org.sales]},
            )
            self.network(
                f"198.51.100.{number}",
                f"Net {number}",
                to={"departments": [self.org.sales]},
            )
        self.treat(PunchTreatment.ALL, to={"departments": [self.org.sales]})
        with CaptureQueriesContext(connection) as queries:
            self.decide(self.ada, BRANCH, "198.51.100.3")
        # assignments are read in bulk, so five sites and five networks cost no more than one each
        self.assertLessEqual(len(queries), 40, [q["sql"][:80] for q in queries])


class SeveralNetworksInOneRuleTests(EngineBase):
    """A rule can list several addresses and ranges: an address on any of them is on the network."""

    def test_an_address_on_any_entry_passes(self):
        self.network("198.51.100.0/24, 10.0.20.0/23, 203.0.113.9")
        for ip in ("198.51.100.7", "10.0.21.200", "203.0.113.9"):
            self.assertTrue(self.decide(self.ada, ip=ip).allowed, ip)

    def test_an_address_on_none_of_them_is_refused(self):
        self.network("198.51.100.0/24, 10.0.20.0/23, 203.0.113.9")
        for ip in ("10.0.22.1", "203.0.113.10", "127.0.0.1"):
            self.assertEqual(self.decide(self.ada, ip=ip).reason, NETWORK, ip)


class UnrestrictedOutTests(EngineBase):
    """A place or network that does not restrict checking out: only checking in has to be inside or on it."""

    def test_a_location_can_restrict_only_checking_in(self):
        self.site(unrestricted_out=True)
        self.assertEqual(
            self.decide(self.ada, FAR).reason,
            OUTSIDE,
            "checking in still has to be inside",
        )
        self.assertTrue(self.decide(self.ada, BRANCH).allowed)
        self.assertTrue(
            self.decide(self.ada, FAR, clock_out=True).allowed,
            "checking out may be from anywhere",
        )

    def test_a_location_that_restricts_both_ways_still_restricts_checking_out(self):
        self.site()
        self.assertEqual(self.decide(self.ada, FAR, clock_out=True).reason, OUTSIDE)
        self.assertTrue(self.decide(self.ada, BRANCH, clock_out=True).allowed)

    def test_when_one_place_restricts_checking_out_only_that_one_counts_for_it(self):
        self.site("Open Out", where=BRANCH, unrestricted_out=True)
        self.site("Strict", where=HQ)
        self.assertTrue(self.decide(self.ada, HQ, clock_out=True).allowed)
        self.assertEqual(
            self.decide(self.ada, BRANCH, clock_out=True).reason,
            OUTSIDE,
            "Open Out does not count",
        )
        self.assertTrue(
            self.decide(self.ada, BRANCH).allowed, "checking in: either place will do"
        )

    def test_the_default_fence_can_restrict_only_checking_in_through_its_scope(self):
        from geofencing.models import GeoFencingScope

        default = fence(self.company)
        GeoFencingScope.objects.create(
            fence=default, company_id=self.company, unrestricted_out=True
        )
        self.assertEqual(self.decide(self.ada, FAR).reason, OUTSIDE)
        self.assertTrue(self.decide(self.ada, FAR, clock_out=True).allowed)

    def test_a_network_can_restrict_only_checking_in(self):
        self.network(unrestricted_out=True)
        self.assertEqual(self.decide(self.ada, ip=ELSEWHERE_IP).reason, NETWORK)
        self.assertTrue(self.decide(self.ada, ip=BRANCH_IP).allowed)
        self.assertTrue(self.decide(self.ada, ip=ELSEWHERE_IP, clock_out=True).allowed)

    def test_the_default_list_can_restrict_only_checking_in(self):
        ip_rule(
            self.company,
            raw={"allowed_ips": ["203.0.113.0/24"], "unrestricted_out": True},
        )
        self.assertEqual(self.decide(self.ada, ip=ELSEWHERE_IP).reason, NETWORK)
        self.assertTrue(self.decide(self.ada, ip=ELSEWHERE_IP, clock_out=True).allowed)

    def test_the_default_list_without_the_flag_restricts_both_ways(self):
        ip_rule(self.company)
        self.assertEqual(
            self.decide(self.ada, ip=ELSEWHERE_IP, clock_out=True).reason, NETWORK
        )

    def test_a_place_that_is_open_for_checking_out_does_not_open_the_network(self):
        self.site(unrestricted_out=True)
        ip_rule(self.company)
        self.assertEqual(
            self.decide(self.ada, FAR, ELSEWHERE_IP, clock_out=True).reason, NETWORK
        )
        self.assertTrue(self.decide(self.ada, FAR, HQ_IP, clock_out=True).allowed)

    def test_the_mobile_check_out_follows_the_same_rule(self):
        self.site(unrestricted_out=True)
        self.assertEqual(self.decide(self.ada, FAR, channel=MOBILE).reason, OUTSIDE)
        self.assertTrue(
            self.decide(self.ada, FAR, channel=MOBILE, clock_out=True).allowed
        )

    def test_the_sites_listed_for_a_check_out_leave_out_the_ones_that_do_not_restrict_it(
        self,
    ):
        from attendance.methods.punch_restrictions import location_sites

        self.site("Open", unrestricted_out=True)
        self.site("Strict", where=HQ)
        self.assertEqual(
            [s[0] for s in location_sites(self.ada, self.company)], ["Open", "Strict"]
        )
        self.assertEqual(
            [s[0] for s in location_sites(self.ada, self.company, clock_out=True)],
            ["Strict"],
        )


class EmployeeWithNoCompanyTests(EngineBase):
    """An employee who belongs to no company is never restricted by a place or a network."""

    def setUp(self):
        super().setUp()
        from employee.models import Employee, EmployeeWorkInformation

        self.nobody = staff(self.company, "nobody@e.test", "Nobody")
        EmployeeWorkInformation.objects.filter(employee_id=self.nobody).update(
            company_id=None
        )
        self.nobody = Employee.objects.select_related("employee_work_info").get(
            pk=self.nobody.pk
        )

    def test_the_default_fence_does_not_restrict_them(self):
        fence(self.company)
        self.assertEqual(
            self.decide(self.ada, FAR).reason,
            OUTSIDE,
            "an employee of the company is restricted",
        )
        self.assertTrue(self.decide(self.nobody, FAR).allowed)

    def test_the_default_list_does_not_restrict_them(self):
        ip_rule(self.company)
        self.assertEqual(self.decide(self.ada, ip=ELSEWHERE_IP).reason, NETWORK)
        self.assertTrue(self.decide(self.nobody, ip=ELSEWHERE_IP).allowed)

    def test_no_location_or_network_reaches_them(self):
        self.site()
        self.network()
        self.assertTrue(self.decide(self.nobody, FAR, ELSEWHERE_IP).allowed)

    def test_they_are_not_restricted_on_mobile_or_when_checking_out(self):
        fence(self.company)
        self.assertTrue(self.decide(self.nobody, FAR, channel=MOBILE).allowed)
        self.assertTrue(self.decide(self.nobody, FAR, clock_out=True).allowed)

    def test_an_employee_with_a_company_is_restricted_as_before(self):
        fence(self.company)
        ip_rule(self.company)
        self.assertTrue(self.decide(self.ada, HQ, HQ_IP).allowed)
        self.assertFalse(self.decide(self.ada, FAR, ELSEWHERE_IP).allowed)
