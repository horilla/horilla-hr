"""
The mobile clock in and clock out decide "already clocked in?" the way the web does: from the employee's last
attendance and whether its last activity is still open. An attendance row with a clock-out time but no
clock-out date (as the demo data has) is not an open punch.
"""

from django.urls import reverse
from rest_framework.test import APIClient

from attendance.models import Attendance, AttendanceActivity
from geofencing.tests.test_legacy_contract import LegacyBase

CLOCK_IN = "/api/v1/attendance/clock-in/"
CLOCK_OUT = "/api/v1/attendance/clock-out/"


class ClockStateTests(LegacyBase):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def web_in(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")

    def web_out(self):
        self.client.post(reverse("clock-out"), HTTP_HX_REQUEST="true")

    def open_activities(self):
        return AttendanceActivity.objects.filter(
            employee_id=self.employee, clock_out__isnull=True
        ).count()

    def make_it_look_like_the_demo_data(self):
        """Clock-out time kept, clock-out date forgotten: the attendance row looks open to ``check_online``."""
        Attendance.objects.filter(employee_id=self.employee).update(
            attendance_clock_out_date=None
        )

    def test_clocking_in_works_from_the_mobile_api_when_nothing_is_open(self):
        response = self.api.post(CLOCK_IN, {}, format="json")
        self.assertEqual(
            (response.status_code, response.json()["message"]), (200, "Clocked-In")
        )
        self.assertEqual(self.open_activities(), 1)

    def test_a_punch_that_is_open_stops_a_second_clock_in(self):
        self.web_in()
        response = self.api.post(CLOCK_IN, {}, format="json")
        self.assertEqual(
            (response.status_code, response.json()["message"]),
            (400, "Already clocked-in"),
        )

    def test_a_punch_that_is_open_can_be_clocked_out_from_the_mobile_api(self):
        self.web_in()
        response = self.api.post(CLOCK_OUT, {}, format="json")
        self.assertEqual(
            (response.status_code, response.json()["message"]), (200, "Clocked-Out")
        )
        self.assertEqual(self.open_activities(), 0)

    def test_a_row_with_no_clock_out_date_but_every_activity_closed_does_not_block_the_clock_in(
        self,
    ):
        self.web_in()
        self.web_out()
        self.assertEqual(self.open_activities(), 0)
        self.make_it_look_like_the_demo_data()
        response = self.api.post(CLOCK_IN, {}, format="json")
        self.assertEqual(
            (response.status_code, response.json()["message"]), (200, "Clocked-In")
        )

    def test_the_web_and_the_mobile_api_agree_on_the_same_data(self):
        self.web_in()
        self.web_out()
        self.make_it_look_like_the_demo_data()
        # the web takes the clock in...
        before = AttendanceActivity.objects.filter(employee_id=self.employee).count()
        self.web_in()
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.employee).count(),
            before + 1,
        )
        # ...and so, from there, does the mobile clock out
        self.assertEqual(self.api.post(CLOCK_OUT, {}, format="json").status_code, 200)
        self.assertEqual(self.open_activities(), 0)

    def test_clocking_out_with_nothing_open_is_refused_even_if_a_row_looks_open(self):
        self.web_in()
        self.web_out()
        self.make_it_look_like_the_demo_data()
        response = self.api.post(CLOCK_OUT, {}, format="json")
        self.assertEqual(
            (response.status_code, response.json()["message"]),
            (400, "Already clocked-out"),
        )


class DoubleClickTests(LegacyBase):
    """A second click while the first is still being checked must not record a second check in."""

    def activities(self):
        return AttendanceActivity.objects.filter(employee_id=self.employee).count()

    def test_a_second_check_in_while_one_is_open_records_nothing_more(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        self.assertEqual(self.activities(), 1)
        response = self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.activities(), 1, "no second activity")
        self.assertEqual(
            Attendance.objects.filter(employee_id=self.employee).count(), 1
        )

    def test_the_second_answer_draws_the_button_as_it_now_is(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        response = self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        self.assertContains(
            response, "check checkout", msg_prefix="the button now offers the check out"
        )

    def test_checking_in_again_after_checking_out_still_works(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        self.client.post(reverse("clock-out"), HTTP_HX_REQUEST="true")
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        self.assertEqual(self.activities(), 2)

    def test_the_button_is_switched_off_and_spins_while_it_is_checked(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        body = self.client.post(
            reverse("clock-out"), HTTP_HX_REQUEST="true"
        ).content.decode()
        self.assertIn("clock-btn", body)
        self.assertIn("is-loading", body)
        self.assertIn("setClockBusy", body)
        self.assertIn("clock-spinner", body, "a spinner inside the button")
        self.assertIn("btn.disabled = !!on", body, "and the button is disabled with it")
        self.assertIn(
            "htmx:beforeRequest",
            body,
            "a second request from a busy button is cancelled",
        )
        self.assertIn(
            "htmx:afterRequest",
            body,
            "and the button comes back when the request is over",
        )


class RefusalWithoutReloadTests(LegacyBase):
    """A refused check in or out is shown in place, without a redirect that reloads the whole page."""

    def setUp(self):
        super().setUp()
        from geofencing.tests.legacy_fixtures import fence

        fence(self.acme)

    def refused_in(self):
        return self.client.post(
            reverse("clock-in"),
            {"latitude": "40.0", "longitude": "-74.0", "accuracy": "10"},
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR="203.0.113.10",
        )

    def test_a_refused_check_in_is_a_plain_answer_not_a_redirect(self):
        response = self.refused_in()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("HX-Redirect", response)
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.employee).count(), 0
        )

    def test_it_draws_the_button_again_and_asks_for_the_message(self):
        response = self.refused_in()
        self.assertContains(
            response, "check checkin", msg_prefix="still offering the check in"
        )
        self.assertContains(response, "reloadMessagesButton")

    def test_the_reason_is_kept_for_the_toast(self):
        from django.contrib.messages import get_messages

        response = self.refused_in()
        texts = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(
            [t for t in texts if "outside the permitted work location" in t], texts
        )

    def test_a_refused_check_out_does_the_same_and_keeps_the_punch_open(self):
        from geofencing.models import GeoFencing

        GeoFencing.objects.filter(company_id=self.acme).update(start=False)
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        GeoFencing.objects.filter(company_id=self.acme).update(start=True)
        response = self.client.post(
            reverse("clock-out"),
            {"latitude": "40.0", "longitude": "-74.0", "accuracy": "10"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("HX-Redirect", response)
        self.assertContains(response, "check checkout")
        self.assertEqual(
            AttendanceActivity.objects.filter(
                employee_id=self.employee, clock_out__isnull=True
            ).count(),
            1,
        )


class RefusalCauseTests(LegacyBase):
    """A refused punch says what was wrong: the network (with the address the server saw), the location, or both."""

    def setUp(self):
        super().setUp()
        from base.models import AllowedNetwork, EmployeePunchTreatment, PunchTreatment
        from geofencing.tests.legacy_fixtures import fence

        fence(self.acme)
        AllowedNetwork.objects.create(
            company_id=self.acme, label="Office", network="198.51.100.0/24"
        )
        EmployeePunchTreatment.objects.create(
            employee_id=self.employee, mode=PunchTreatment.ALL
        )

    def messages_for(self, ip, **query):
        from django.contrib.messages import get_messages

        response = self.client.post(
            reverse("clock-in"), query, HTTP_HX_REQUEST="true", REMOTE_ADDR=ip
        )
        return " | ".join(str(m) for m in get_messages(response.wsgi_request))

    def test_a_wrong_network_names_the_address_the_server_saw(self):
        text = self.messages_for(
            "203.0.113.10", latitude="40.7128", longitude="-74.0060", accuracy="10"
        )
        self.assertIn("network is not authorized", text)
        self.assertIn("the server sees 203.0.113.10", text)

    def test_a_browser_that_blocks_location_is_told_to_allow_it(self):
        text = self.messages_for("198.51.100.5", geo_error="denied")
        self.assertIn("blocking location access", text)
        self.assertNotIn("network", text, "the network was fine")

    def test_a_page_that_is_not_secure_is_told_to_use_https(self):
        self.assertIn("HTTPS", self.messages_for("198.51.100.5", geo_error="insecure"))

    def test_a_device_that_cannot_find_itself_is_told_so(self):
        self.assertIn(
            "could not find its location",
            self.messages_for("198.51.100.5", geo_error="unavailable"),
        )
        self.assertIn(
            "took too long", self.messages_for("198.51.100.5", geo_error="timeout")
        )

    def test_without_a_reported_reason_the_general_message_remains(self):
        self.assertIn(
            "Could not verify your location", self.messages_for("198.51.100.5")
        )

    def test_when_both_fail_both_are_named_and_the_rule_is_explained(self):
        text = self.messages_for("203.0.113.10", geo_error="denied")
        self.assertIn("network is not authorized", text)
        self.assertIn("blocking location access", text)
        self.assertIn("Every Active Restriction", text)

    def test_the_page_reports_why_it_has_no_location(self):
        body = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
        ).content.decode()
        for needle in (
            'geo_error: "insecure"',
            "denied",
            "unavailable",
            "timeout",
            "isSecureContext",
        ):
            self.assertIn(needle, body)

    def test_a_refused_network_lists_the_networks_that_would_have_worked(self):
        from base.models import AllowedNetwork

        AllowedNetwork.objects.create(
            company_id=self.acme,
            label="Second",
            network="192.0.2.0/24, 198.51.100.0/24",
        )
        text = self.messages_for(
            "203.0.113.10", latitude="40.7128", longitude="-74.0060", accuracy="10"
        )
        self.assertIn("the server sees 203.0.113.10", text)
        self.assertIn(
            "Allowed networks: 198.51.100.0/24, 192.0.2.0/24.", text, "each listed once"
        )

    def test_no_list_is_shown_when_the_failure_is_only_the_location(self):
        self.assertNotIn(
            "Allowed networks", self.messages_for("198.51.100.5", geo_error="denied")
        )

    def test_the_header_shows_an_info_icon_with_the_address_the_server_sees(self):
        body = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
        ).content.decode()
        self.assertIn("clock-ip-info", body)
        self.assertIn("Your Public IPv4", body)
        self.assertIn("<strong>198.51.100.5</strong>", body)

    def test_an_ipv6_address_is_labelled_as_such(self):
        body = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="2001:db8::1"
        ).content.decode()
        self.assertIn("Your Public IPv6", body)
        self.assertIn("<strong>2001:db8::1</strong>", body)

    def test_the_icon_only_shows_what_applies_to_the_person(self):
        from base.models import AllowedNetwork, EmployeePunchTreatment, PunchTreatment

        def body():
            return self.client.post(
                reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
            ).content.decode()

        EmployeePunchTreatment.objects.filter(employee_id=self.employee).update(
            mode=PunchTreatment.LOCATION_ONLY
        )
        page = body()
        self.assertIn("data-location-status data-url", page, "the place applies")
        self.assertNotIn(
            "Your Public IPv4",
            page,
            "a treatment that ignores networks hides the address",
        )
        EmployeePunchTreatment.objects.filter(employee_id=self.employee).update(
            mode=PunchTreatment.NETWORK_ONLY
        )
        page = body()
        self.assertIn("Your Public IPv4", page)
        self.assertNotIn(
            "data-location-status data-url",
            page,
            "a treatment that ignores places hides the location",
        )
        EmployeePunchTreatment.objects.filter(employee_id=self.employee).update(
            mode=PunchTreatment.NONE
        )
        self.assertNotIn('class="clock-ip-info"', body(), "no restriction at all")
        EmployeePunchTreatment.objects.filter(employee_id=self.employee).update(
            mode=PunchTreatment.ALL
        )
        AllowedNetwork.objects.all().delete()
        page = body()
        self.assertNotIn("Your Public IPv4", page, "no network rule at all")
        self.assertIn("data-location-status data-url", page)

    def test_the_icon_sits_inside_the_button_and_names_the_treatment(self):
        body = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
        ).content.decode()
        button = body[body.index("<button") : body.index("</button>")]
        self.assertIn("clock-ip-info", button, "inside the button, with its label")
        self.assertIn("Every Active Restriction Must Be Met", button)
        self.assertNotIn(
            '<span class="clock-ip',
            body,
            "built from divs: the buttons show and hide their spans",
        )

    def test_the_icon_says_whether_the_address_is_on_an_allowed_network(self):
        on = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
        ).content.decode()
        self.assertIn("On An Allowed Network", on)
        self.assertNotIn("Not On An Allowed Network", on)
        off = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="203.0.113.5"
        ).content.decode()
        self.assertIn("Not On An Allowed Network", off)

    def test_the_icon_has_a_location_line_when_an_active_place_applies(self):
        body = self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", REMOTE_ADDR="198.51.100.5"
        ).content.decode()
        self.assertIn("data-location-status data-url", body)
        self.assertIn(reverse("punch-status"), body)


class PunchStatusTests(LegacyBase):
    """The icon's location line: where a position stands against the person's active places."""

    def setUp(self):
        super().setUp()
        from geofencing.tests.legacy_fixtures import fence

        self.fence = fence(self.acme)

    def ask(self, **query):
        return self.client.get(reverse("punch-status"), query).json()

    def test_a_position_inside_a_place_is_inside_with_its_name_and_distance(self):
        answer = self.ask(latitude=self.fence.latitude, longitude=self.fence.longitude)
        self.assertEqual(
            (answer["has_position"], answer["inside"], answer["site"]),
            (True, True, "Default Location"),
        )
        self.assertLessEqual(answer["distance_m"], 1)

    def test_a_position_outside_is_outside_with_the_nearest_place_and_how_far(self):
        answer = self.ask(latitude="40.0", longitude="-74.0")
        self.assertEqual(
            (answer["inside"], answer["site"]), (False, "Default Location")
        )
        self.assertGreater(answer["distance_m"], self.fence.radius_in_meters)

    def test_no_or_unusable_coordinates_say_there_is_no_position(self):
        for query in (
            {},
            {"latitude": "abc", "longitude": "1"},
            {"latitude": "999", "longitude": "1"},
        ):
            with self.subTest(query=query):
                answer = self.ask(**query)
                self.assertEqual(
                    (answer["has_position"], answer["inside"]), (False, None)
                )

    def test_someone_not_signed_in_is_sent_to_log_in(self):
        self.client.logout()
        self.assertEqual(self.client.get(reverse("punch-status")).status_code, 302)


class PunchSubmissionTests(LegacyBase):
    """A browser punch is a POST with a clean position in its body; anything else cannot pass a location rule."""

    def setUp(self):
        super().setUp()
        from geofencing.tests.legacy_fixtures import INSIDE, fence

        fence(self.acme)
        self.inside = {
            "latitude": str(INSIDE[0]),
            "longitude": str(INSIDE[1]),
            "accuracy": "10",
        }

    def punch(self, data=None, url=None, **extra):
        from django.contrib.messages import get_messages

        before = AttendanceActivity.objects.count()
        response = self.client.post(
            url or reverse("clock-in"), data or {}, HTTP_HX_REQUEST="true", **extra
        )
        text = " | ".join(str(m) for m in get_messages(response.wsgi_request))
        return text, AttendanceActivity.objects.count() > before

    def test_a_clean_position_is_accepted(self):
        self.assertTrue(self.punch(self.inside)[1])

    def test_a_link_cannot_punch(self):
        for name in ("clock-in", "clock-out"):
            query = "?latitude=%s&longitude=%s&accuracy=10" % (
                self.inside["latitude"],
                self.inside["longitude"],
            )
            response = self.client.get(reverse(name) + query, HTTP_HX_REQUEST="true")
            self.assertEqual(response.status_code, 405)
        self.assertEqual(AttendanceActivity.objects.count(), 0)

    def test_a_position_in_the_address_is_not_read(self):
        query = "?latitude=%s&longitude=%s&accuracy=10" % (
            self.inside["latitude"],
            self.inside["longitude"],
        )
        text, punched = self.punch(url=reverse("clock-in") + query)
        self.assertFalse(punched)
        self.assertIn("Could not verify your location", text)

    def test_a_malformed_or_impossible_position_is_dropped(self):
        bad = [
            "abc",
            "1e2",
            " 12.97",
            "12.97 ",
            "12,97",
            "12.97;",
            "nan",
            "inf",
            "-inf",
            "91",
            "-91",
            "",
            "0x10",
            "1" * 40,
        ]
        for value in bad:
            text, punched = self.punch({**self.inside, "latitude": value})
            self.assertFalse(punched, f"latitude {value!r}")
            self.assertIn("not valid", text)
        self.assertFalse(self.punch({**self.inside, "longitude": "181"})[1])
        self.assertFalse(
            self.punch({"latitude": self.inside["latitude"], "accuracy": "10"})[1],
            "no longitude",
        )
        self.assertFalse(
            self.punch({"latitude": "0", "longitude": "0", "accuracy": "10"})[1],
            "null island",
        )
        self.assertEqual(AttendanceActivity.objects.count(), 0)

    def test_the_accuracy_must_be_sent_and_good_enough(self):
        no_accuracy = {k: v for k, v in self.inside.items() if k != "accuracy"}
        for data in (
            no_accuracy,
            {**self.inside, "accuracy": "5000"},
            {**self.inside, "accuracy": "abc"},
            {**self.inside, "accuracy": "-1"},
            {**self.inside, "accuracy": "1e9"},
        ):
            text, punched = self.punch(data)
            self.assertFalse(punched, data)
            self.assertIn("closely enough", text)
        self.assertEqual(AttendanceActivity.objects.count(), 0)

    def test_the_accuracy_limit_is_a_setting(self):
        from django.test import override_settings

        data = {**self.inside, "accuracy": "300"}
        with override_settings(HORILLA_PUNCH_MAX_ACCURACY_M=100):
            self.assertFalse(self.punch(data)[1])
        with override_settings(HORILLA_PUNCH_MAX_ACCURACY_M=500):
            self.assertTrue(self.punch(data)[1])

    def test_an_unknown_reason_for_no_position_is_not_echoed(self):
        text, punched = self.punch({"geo_error": "<script>alert(1)</script>"})
        self.assertFalse(punched)
        self.assertNotIn("script", text)

    def test_a_check_out_is_held_to_the_same_rules(self):
        self.punch(self.inside)
        text, _ = self.punch(
            {**self.inside, "latitude": "abc"}, url=reverse("clock-out")
        )
        self.assertIn("not valid", text)
        self.assertEqual(self.open_activities(), 1)

    def open_activities(self):
        return AttendanceActivity.objects.filter(
            employee_id=self.employee, clock_out__isnull=True
        ).count()

    def test_a_missing_csrf_token_is_refused(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)
        response = strict.post(reverse("clock-in"), self.inside, HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(AttendanceActivity.objects.count(), 0)


class ShowMyIpTests(LegacyBase):
    """The info popover offers "Show My IP" to someone no network rule applies to; the address comes on request."""

    def setUp(self):
        super().setUp()
        from geofencing.tests.legacy_fixtures import fence

        fence(
            self.acme
        )  # a place applies, so the icon is there, but no network rule does

    def button(self, **extra):
        return self.client.post(
            reverse("clock-in"), HTTP_HX_REQUEST="true", **extra
        ).content.decode()

    def test_the_button_is_offered_without_a_network_rule_and_the_address_is_not_printed(
        self,
    ):
        body = self.button(REMOTE_ADDR="198.51.100.77")
        self.assertIn("Show My IP", body)
        self.assertIn("data-ip-row", body)
        self.assertIn(reverse("my-ip"), body)
        self.assertNotIn(
            "198.51.100.77",
            body,
            "the address is fetched when asked for, not written into the page",
        )

    def test_the_button_is_not_offered_where_the_address_is_already_shown(self):
        from base.models import AllowedNetwork

        AllowedNetwork.objects.create(
            company_id=self.acme, label="Office", network="198.51.100.0/24"
        )
        body = self.button(REMOTE_ADDR="198.51.100.5")
        self.assertNotIn("Show My IP", body)
        self.assertIn("198.51.100.5", body)

    def test_the_address_the_server_sees_is_returned(self):
        response = self.client.get(reverse("my-ip"), REMOTE_ADDR="198.51.100.77")
        self.assertEqual(response.json(), {"ip": "198.51.100.77"})

    def test_a_forwarded_header_from_an_untrusted_caller_is_not_believed(self):
        response = self.client.get(
            reverse("my-ip"),
            REMOTE_ADDR="198.51.100.77",
            HTTP_X_FORWARDED_FOR="10.1.1.1",
        )
        self.assertEqual(response.json()["ip"], "198.51.100.77")

    def test_signing_in_is_required(self):
        from django.test import Client

        response = Client().get(reverse("my-ip"), REMOTE_ADDR="198.51.100.77")
        self.assertEqual(response.status_code, 302)
