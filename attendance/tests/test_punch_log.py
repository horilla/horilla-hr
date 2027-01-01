"""Every punch is written to PunchLog with the employee, the timestamp and the code (0 in, 1 out)."""

import json
from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.methods.utils import Request
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceGeneralSetting,
    PunchChange,
    PunchLog,
)
from attendance.scheduler import auto_punch_out
from attendance.views.clock_in_out import clock_in, clock_out
from geofencing.tests.test_legacy_contract import LegacyBase
from horilla.testkit import make_employee, make_user

TODAY = date.today()


def any_time_today(case):
    """These tests use the hours of today, also the ones that are still to come."""
    patcher = patch("attendance.views.views.has_happened", return_value=True)
    patcher.start()
    case.addCleanup(patcher.stop)


def stamp(hour, minute=0):
    return timezone.make_aware(datetime.combine(TODAY, time(hour, minute)))


class PunchLogTests(LegacyBase):
    def rows(self):
        return list(
            PunchLog.objects.filter(employee_id=self.employee)
            .order_by("punch_time", "id")
            .values_list("punch_code", "source")
        )

    def device(self, call, at, source="biometric"):
        call(
            Request(
                user=self.user, date=TODAY, time=at.time(), datetime=at, source=source
            )
        )

    def test_a_browser_check_in_and_out_are_logged(self):
        self.punch()
        self.client.post(reverse("clock-out"), HTTP_HX_REQUEST="true")
        self.assertEqual(self.rows(), [(0, "web"), (1, "web")])

    def test_the_timestamp_is_the_time_of_the_punch(self):
        before = timezone.now()
        self.punch()
        log = PunchLog.objects.get()
        self.assertEqual(log.employee_id, self.employee)
        self.assertTrue(before <= log.punch_time <= timezone.now())

    def test_a_second_click_on_an_open_punch_adds_nothing(self):
        self.punch()
        self.punch()
        self.assertEqual(self.rows(), [(0, "web")])

    def test_a_check_out_with_nothing_open_adds_nothing(self):
        self.client.post(reverse("clock-out"), HTTP_HX_REQUEST="true")
        self.assertEqual(PunchLog.objects.count(), 0)

    def test_the_mobile_api_punches_are_logged(self):
        api = APIClient()
        api.force_authenticate(self.user)
        api.post("/api/v1/attendance/clock-in/", {}, format="json")
        api.post("/api/v1/attendance/clock-out/", {}, format="json")
        self.assertEqual(self.rows(), [(0, "api"), (1, "api")])
        self.assertTrue(
            all(not timezone.is_naive(row.punch_time) for row in PunchLog.objects.all())
        )

    def test_biometric_punches_keep_the_time_of_the_device(self):
        self.device(clock_in, stamp(9, 5))
        self.device(clock_out, stamp(17, 30))
        logs = list(PunchLog.objects.order_by("punch_time"))
        self.assertEqual(
            [(log.punch_code, log.source) for log in logs],
            [(0, "biometric"), (1, "biometric")],
        )
        self.assertEqual([log.punch_time for log in logs], [stamp(9, 5), stamp(17, 30)])

    def test_every_punch_of_the_day_is_kept(self):
        self.device(clock_in, stamp(9, 0))
        self.device(clock_out, stamp(12, 0))
        self.device(clock_in, stamp(13, 0))
        self.device(clock_out, stamp(18, 0))
        self.assertEqual([code for code, _ in self.rows()], [0, 1, 0, 1])

    def test_an_imported_punch_is_marked_as_an_import(self):
        self.device(clock_in, stamp(9, 0), source="import")
        self.assertEqual(self.rows(), [(0, "import")])

    def test_the_automatic_check_out_is_logged_as_automatic(self):
        from base.models import EmployeeShiftSchedule
        from base.tests.test_shift_resolver import make_shift

        shift = make_shift(
            "Auto Out",
            (
                "monday",
                "tuesday",
                "wednesday",
                "thursday",
                "friday",
                "saturday",
                "sunday",
            ),
        )
        EmployeeShiftSchedule.objects.filter(shift_id=shift).update(
            is_auto_punch_out_enabled=True, auto_punch_out_time=time(0, 1)
        )
        work_info = self.employee.employee_work_info
        work_info.shift_id = shift
        work_info.save()
        self.device(clock_in, stamp(9, 0))
        auto_punch_out()
        self.assertIn((1, "auto"), self.rows())

    def test_a_failed_log_does_not_stop_the_punch(self):
        with patch(
            "attendance.views.clock_in_out.PunchLog.record",
            side_effect=RuntimeError("boom"),
        ):
            _messages, recorded = self.punch()
        self.assertTrue(recorded)
        self.assertEqual(PunchLog.objects.count(), 0)

    def test_a_naive_time_is_read_in_the_current_time_zone(self):
        log = PunchLog.record(
            self.employee, datetime.combine(TODAY, time(8, 0)), PunchLog.IN, "api"
        )
        self.assertFalse(timezone.is_naive(log.punch_time))


class PunchLogPageTests(LegacyBase):
    """The Check-in / Check-out Log page, in Horilla's tab view: a tab for the individual punches and one for the paired activity."""

    def setUp(self):
        super().setUp()
        self.other = make_employee(
            company=self.acme, email="other@test.horilla", user=make_user("log-other")
        )
        PunchLog.record(self.employee, stamp(9), PunchLog.IN, source="api")
        PunchLog.record(self.employee, stamp(17), PunchLog.OUT, source="web")
        PunchLog.record(self.other, stamp(10), PunchLog.IN, source="biometric")

    def select_company(self):
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()

    def test_the_page_opens_horillas_tab_view_with_the_two_tabs(self):
        self.select_company()
        page = self.client.get(reverse("attendance-activity-view"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, reverse("attendance-log-tabs"))
        tabs = self.client.get(reverse("attendance-log-tabs"), HTTP_HX_REQUEST="true")
        self.assertEqual(tabs.status_code, 200)
        self.assertContains(tabs, "Punch Logs")
        self.assertContains(tabs, "Attendance Activity")
        self.assertLess(
            tabs.content.decode().index("Attendance Activity"),
            tabs.content.decode().index("Punch Logs"),
        )
        self.assertContains(tabs, reverse("punch-log-tab-shell"))
        self.assertContains(tabs, reverse("attendance-activity-tab-shell"))

    def test_each_tab_has_its_own_nav_and_list_container(self):
        shell = self.client.get(reverse("punch-log-tab-shell"), HTTP_HX_REQUEST="true")
        self.assertContains(shell, reverse("punch-log-nav-view"))
        self.assertContains(shell, 'id="punchLogListContainer"')
        shell = self.client.get(
            reverse("attendance-activity-tab-shell"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(shell, reverse("attendance-nav-view"))
        self.assertContains(shell, 'id="listContainer"')

    def test_the_log_lists_each_punch_with_its_source(self):
        self.select_company()
        page = self.client.get(reverse("punch-log-search"), HTTP_HX_REQUEST="true")
        self.assertEqual(page.status_code, 200)
        for text in ("Check In", "Check Out", "Mobile API", "Web", "Biometric"):
            self.assertContains(page, text)

    def test_the_log_rows_can_be_bulk_selected(self):
        self.select_company()
        page = self.client.get(reverse("punch-log-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "bulk-list-table-row")

    def test_search_and_filters_narrow_the_log(self):
        self.select_company()
        url = reverse("punch-log-search")
        only_web = self.client.get(url, {"source": "web"}, HTTP_HX_REQUEST="true")
        self.assertContains(only_web, "Web")
        self.assertNotContains(only_web, "Mobile API")
        none = self.client.get(
            url, {"search": "nobody-by-this-name"}, HTTP_HX_REQUEST="true"
        )
        self.assertNotContains(none, "Mobile API")

    def test_an_employee_sees_only_their_own_punches(self):
        self.select_company()
        self.client.force_login(self.other.employee_user_id)
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        page = self.client.get(reverse("punch-log-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Biometric")
        self.assertNotContains(page, "Mobile API")


class PunchPlaceTests(LegacyBase):
    """Where each punch was made: the geofence title, a biometric device's location, and the mobile geotag."""

    def track_gps(self):
        AttendanceGeneralSetting.objects.update_or_create(
            company_id=self.acme, defaults={"enable_gps_tracking": True}
        )

    def logs(self):
        return list(PunchLog.objects.order_by("punch_time", "id"))

    def test_a_web_punch_inside_a_fence_keeps_the_fence_title_and_the_geotag(self):
        from geofencing.tests.legacy_fixtures import INSIDE, fence

        fence(self.acme, start=True)
        self.track_gps()
        self.punch(where=INSIDE)
        log = PunchLog.objects.get()
        self.assertEqual(log.location, "Default Location")
        self.assertEqual(
            (log.latitude, log.longitude), (float(INSIDE[0]), float(INSIDE[1]))
        )
        self.assertTrue(log.geotag)

    def test_a_named_site_gives_its_own_title(self):
        from geofencing.models import GeoLocation

        GeoLocation.objects.create(
            company_id=self.acme,
            name="Head Office",
            latitude=28.6,
            longitude=77.2,
            radius_in_meters=80,
        )
        self.punch(where=(28.6, 77.2))
        self.assertEqual(PunchLog.objects.get().location, "Head Office")

    def test_without_gps_tracking_the_place_is_kept_and_the_coordinates_are_not(self):
        from geofencing.tests.legacy_fixtures import INSIDE, fence

        fence(self.acme, start=True)
        self.punch(where=INSIDE)
        log = PunchLog.objects.get()
        self.assertEqual(log.location, "Default Location")
        self.assertEqual((log.latitude, log.longitude), (None, None))

    def test_without_geofencing_only_the_geotag_is_kept(self):
        self.track_gps()
        self.punch(where=(10.0, 20.0))
        log = PunchLog.objects.get()
        self.assertEqual(log.location, "")
        self.assertEqual((log.latitude, log.longitude), (10.0, 20.0))

    def test_a_punch_without_coordinates_has_no_place(self):
        self.client.post(reverse("clock-in"), HTTP_HX_REQUEST="true")
        log = PunchLog.objects.get()
        self.assertEqual((log.location, log.latitude, log.longitude), ("", None, None))

    def test_the_mobile_app_geotag_is_kept(self):
        self.track_gps()
        api = APIClient()
        api.force_authenticate(self.user)
        api.post(
            "/api/v1/attendance/clock-in/",
            {"latitude": 12.9716, "longitude": 77.5946},
            format="json",
        )
        api.post(
            "/api/v1/attendance/clock-out/",
            {"latitude": 12.9717, "longitude": 77.5947},
            format="json",
        )
        first, second = self.logs()
        self.assertEqual((first.latitude, first.longitude), (12.9716, 77.5946))
        self.assertEqual((second.latitude, second.longitude), (12.9717, 77.5947))
        self.assertEqual(first.geotag, "12.971600, 77.594600")

    def test_a_biometric_punch_keeps_the_device_location_or_its_name(self):
        from types import SimpleNamespace

        for device, expected in (
            (SimpleNamespace(location="Main Gate", name="Gate Device"), "Main Gate"),
            (SimpleNamespace(location="", name="Gate Device"), "Gate Device"),
        ):
            with self.subTest(device=device):
                PunchLog.objects.all().delete()
                AttendanceActivity.objects.all().delete()
                clock_in(
                    Request(
                        user=self.user,
                        date=TODAY,
                        time=stamp(9).time(),
                        datetime=stamp(9),
                        device=device,
                    )
                )
                self.assertEqual(PunchLog.objects.get().location, expected)

    def test_the_biometric_device_has_an_optional_location(self):
        from biometric.models import BiometricDevices

        field = BiometricDevices._meta.get_field("location")
        self.assertTrue(field.blank)
        self.assertEqual(field.default, "")

    def test_the_table_lists_location_and_geotag(self):
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        PunchLog.record(
            self.employee,
            stamp(9),
            PunchLog.IN,
            "api",
            {"location": "Branch Two", "latitude": 1.5, "longitude": 2.5},
        )
        page = self.client.get(reverse("punch-log-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Branch Two")
        self.assertContains(page, "1.500000, 2.500000")
        only = self.client.get(
            reverse("punch-log-search"), {"location": "nowhere"}, HTTP_HX_REQUEST="true"
        )
        self.assertNotContains(only, "Branch Two")


class PunchLogGroupAndDefaultTests(LegacyBase):
    """The Punch Logs tab opens on today's punches and can be grouped by several fields."""

    def nav(self):
        return self.client.get(reverse("punch-log-nav-view"), HTTP_HX_REQUEST="true")

    def test_the_filter_opens_on_todays_date(self):
        page = self.nav().content.decode()
        self.assertEqual(page.count(f'value="{TODAY.isoformat()}"'), 2)  # from and till

    def test_the_list_shows_only_today_until_dates_are_chosen(self):
        PunchLog.record(
            self.employee, stamp(9) - timedelta(days=3), PunchLog.IN, "import"
        )
        PunchLog.record(self.employee, stamp(10), PunchLog.OUT, "web")
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        page = self.client.get(reverse("punch-log-search"), HTTP_HX_REQUEST="true")
        self.assertContains(page, "Web")
        self.assertNotContains(page, "Import")

    def test_the_first_load_with_empty_dates_still_shows_only_today(self):
        PunchLog.record(
            self.employee, stamp(9) - timedelta(days=3), PunchLog.IN, "import"
        )
        PunchLog.record(self.employee, stamp(10), PunchLog.OUT, "web")
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        first = {
            "default_filter": "on",
            "filter_applied": "on",
            "date_from": "",
            "date_till": "",
        }
        page = self.client.get(
            reverse("punch-log-search"), first, HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "Web")
        self.assertNotContains(page, "Import")

    def test_the_dates_can_be_cleared_to_see_every_day(self):
        PunchLog.record(self.employee, stamp(9) - timedelta(days=3), PunchLog.IN, "web")
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        url = reverse("punch-log-search")
        today_only = self.client.get(
            url, {"date_from": TODAY, "date_till": TODAY}, HTTP_HX_REQUEST="true"
        )
        self.assertNotContains(today_only, "Check In")
        everything = self.client.get(
            url, {"date_from": "", "date_till": ""}, HTTP_HX_REQUEST="true"
        )
        self.assertContains(everything, "Check In")

    def test_the_nav_offers_nested_group_by(self):
        page = self.nav()
        for label in ("Employee", "Source", "Location", "Department"):
            self.assertContains(page, label)
        self.assertContains(page, "nestedGroupByLevels")

    def test_the_log_can_be_grouped(self):
        PunchLog.record(self.employee, stamp(9), PunchLog.IN, "web")
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        page = self.client.get(
            reverse("punch-log-search"),
            {"field": "source", "nested_fields": "source"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.status_code, 200)


class PunchLogBulkDeleteTests(LegacyBase):
    """The Punch Logs tab deletes the ticked punches, for people who may delete them."""

    def setUp(self):
        super().setUp()
        self.logs = [
            PunchLog.record(self.employee, stamp(9 + i), PunchLog.IN, source="api")
            for i in range(3)
        ]
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()

    def delete(self, ids):
        return self.client.post(
            reverse("punch-log-bulk-delete"), {"ids": json.dumps(ids)}
        )

    def test_selected_punches_are_deleted_and_others_kept(self):
        self.delete([self.logs[0].pk, self.logs[1].pk])
        self.assertEqual(
            list(PunchLog.objects.values_list("pk", flat=True)), [self.logs[2].pk]
        )

    def test_the_nav_offers_delete_only_with_the_permission(self):
        nav = self.client.get(reverse("punch-log-nav-view"), HTTP_HX_REQUEST="true")
        self.assertContains(nav, "deletePunchLogNav")

    def test_without_the_permission_nothing_is_deleted(self):
        user = make_user("log-nodelete")
        make_employee(company=self.acme, email="nd@test.horilla", user=user)
        self.client.force_login(type(user).objects.get(pk=user.pk))
        self.delete([self.logs[0].pk])
        self.assertEqual(PunchLog.objects.count(), 3)


class IndividualPunchOnlyTests(LegacyBase):
    """With pairing off (the default) a web punch is a Punch Log that is paired, live, into activity and attendance."""

    def setUp(self):
        super().setUp()
        self.company = self.acme

    def punch(self, name):
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        return self.client.post(reverse(name), HTTP_HX_REQUEST="true")

    @override_settings(PAIR_PUNCHES=False)
    def test_web_punches_are_logged_and_paired_live(self):
        self.punch("clock-in")
        self.assertEqual(AttendanceActivity.objects.count(), 1)
        self.assertEqual(PunchLog.objects.get().pair_status, "open")
        self.assertIsNone(Attendance.objects.get().attendance_clock_out)
        PunchLog.objects.all().update(punch_time=timezone.now() - timedelta(minutes=5))
        self.punch("clock-out")
        self.assertEqual(
            list(PunchLog.objects.order_by("id").values_list("punch_code", flat=True)),
            [PunchLog.IN, PunchLog.OUT],
        )
        self.assertEqual(
            sorted(PunchLog.objects.values_list("pair_status", flat=True)),
            ["paired", "paired"],
        )
        self.assertEqual(AttendanceActivity.objects.count(), 1)
        self.assertIsNotNone(AttendanceActivity.objects.get().clock_out)
        self.assertIsNotNone(Attendance.objects.get().attendance_clock_out)

    @override_settings(PAIR_PUNCHES=False)
    def test_the_button_state_follows_the_latest_punch(self):
        from attendance.templatetags.attendancefilters import is_clocked_in

        self.assertFalse(is_clocked_in(self.user))
        self.punch("clock-in")
        self.assertTrue(is_clocked_in(self.user))
        PunchLog.objects.all().update(punch_time=timezone.now() - timedelta(minutes=5))
        self.punch("clock-out")
        self.assertFalse(is_clocked_in(self.user))


class ComputeActivityTests(LegacyBase):
    """Compute Activity pairs the individual punches into activity and flags what has no pair."""

    def setUp(self):
        super().setUp()
        any_time_today(self)
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()

    def put(self, hour, code, minute=0):
        return PunchLog.record(self.employee, stamp(hour, minute), code, source="web")

    def compute(self, ids=None):
        return self.client.post(
            reverse("punch-log-compute-activity"), {"ids": json.dumps(ids or [])}
        )

    def statuses(self):
        return [p.pair_status for p in PunchLog.objects.order_by("punch_time", "id")]

    def test_in_then_out_is_a_pair_and_the_trailing_in_is_open(self):
        self.put(9, PunchLog.IN)
        self.put(13, PunchLog.OUT)
        self.put(14, PunchLog.IN)
        self.compute()
        self.assertEqual(self.statuses(), ["paired", "paired", "open"])
        self.assertEqual(AttendanceActivity.objects.count(), 2)
        self.assertIsNone(
            AttendanceActivity.objects.order_by("in_datetime").last().clock_out
        )
        self.assertEqual(Attendance.objects.count(), 0)

    def test_an_in_followed_by_another_in_is_a_conflict(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.put(12, PunchLog.OUT)
        self.compute()
        self.assertEqual(self.statuses(), ["conflict", "paired", "paired"])
        self.assertEqual(AttendanceActivity.objects.count(), 2)

    def test_an_out_with_nothing_open_is_a_conflict_unless_it_is_the_last_punch(self):
        self.put(8, PunchLog.OUT)
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.OUT)
        self.put(11, PunchLog.OUT)
        self.compute()
        self.assertEqual(self.statuses(), ["conflict", "paired", "paired", "unpaired"])
        self.assertEqual(
            AttendanceActivity.objects.count(), 3
        )  # the pair, and one row each for the two strays
        shown = sorted(str(a.check_in_shown) for a in AttendanceActivity.objects.all())
        self.assertEqual(shown.count("None"), 2)  # a stray check out has no check in

    def test_computing_again_gives_the_same_result_without_duplicates(self):
        self.put(9, PunchLog.IN)
        self.put(13, PunchLog.OUT)
        self.compute()
        self.compute()
        self.assertEqual(AttendanceActivity.objects.count(), 1)
        self.assertEqual(self.statuses(), ["paired", "paired"])

    def test_the_list_shows_the_pairing(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.compute()
        page = self.client.get(
            reverse("punch-log-search") + "?date_from=&date_till=",
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "Conflict")

    def test_a_conflict_can_be_fixed_by_changing_the_direction(self):
        self.put(9, PunchLog.IN)
        bad = self.put(10, PunchLog.IN)
        self.compute()
        first = PunchLog.objects.get(pair_status="conflict")
        page = self.client.get(
            reverse("punch-log-resolve", args=[first.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "Resolve Punch")
        local = timezone.localtime(first.punch_time).strftime("%Y-%m-%dT%H:%M:%S")
        self.client.post(
            reverse("punch-log-resolve", args=[first.pk]),
            {"action": "save", "punch_code": PunchLog.IN, "punch_time": local},
        )
        self.assertEqual(sorted(self.statuses()), ["conflict", "open"])
        self.client.post(
            reverse("punch-log-resolve", args=[bad.pk]),
            {
                "action": "save",
                "punch_code": PunchLog.OUT,
                "punch_time": timezone.localtime(bad.punch_time).strftime(
                    "%Y-%m-%dT%H:%M:%S"
                ),
            },
        )
        self.assertEqual(self.statuses(), ["paired", "paired"])

    def test_the_timeline_lists_the_day_and_a_switch_pairs_it(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.compute()
        first = PunchLog.objects.get(pair_status="conflict")
        page = self.client.get(
            reverse("punch-log-resolve", args=[first.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertEqual(len(page.context["data"]["punches"]), 2)
        self.assertContains(page, "Another Punch Follows With No Check Out")
        second = PunchLog.objects.exclude(pk=first.pk).get()
        again = self.client.post(
            reverse("punch-log-resolve", args=[second.pk]),
            {"action": "flip", "focus": first.pk},
        )
        self.assertEqual(self.statuses(), ["paired", "paired"])
        self.assertEqual(
            [p["status"] for p in again.context["data"]["punches"]],
            ["paired", "paired"],
        )

    def test_the_timeline_saves_staged_edits_in_one_go(self):
        self.put(9, PunchLog.IN)
        self.put(11, PunchLog.IN)
        self.compute()
        first = PunchLog.objects.order_by("punch_time").first()
        out = (
            timezone.localtime(first.punch_time)
            .replace(hour=10)
            .strftime("%Y-%m-%dT%H:%M:%S")
        )
        ops = [{"op": "add", "code": PunchLog.OUT, "time": out}]
        page = self.client.post(
            reverse("punch-log-resolve", args=[first.pk]),
            {"action": "batch", "ops": json.dumps(ops)},
        )
        self.assertEqual(self.statuses(), ["paired", "paired", "open"])
        self.assertEqual(len(page.context["data"]["punches"]), 3)

    def test_the_timeline_batch_can_move_switch_and_remove(self):
        a = self.put(9, PunchLog.IN)
        b = self.put(10, PunchLog.IN)
        c = self.put(11, PunchLog.OUT)
        self.compute()
        ops = [
            {"op": "delete", "id": a.pk},
            {
                "op": "update",
                "id": b.pk,
                "code": PunchLog.IN,
                "time": timezone.localtime(b.punch_time).strftime("%Y-%m-%dT%H:%M:%S"),
            },
        ]
        self.client.post(
            reverse("punch-log-resolve", args=[b.pk]),
            {"action": "batch", "ops": json.dumps(ops)},
        )
        self.assertEqual(self.statuses(), ["paired", "paired"])
        self.assertFalse(PunchLog.objects.filter(pk=a.pk).exists())

    def test_a_bad_batch_changes_nothing(self):
        a = self.put(9, PunchLog.IN)
        ops = [{"op": "update", "id": a.pk, "code": 5, "time": "2020-01-01T00:00:00"}]
        self.client.post(
            reverse("punch-log-resolve", args=[a.pk]),
            {"action": "batch", "ops": json.dumps(ops)},
        )
        a.refresh_from_db()
        self.assertEqual(a.punch_code, PunchLog.IN)

    def test_an_added_punch_can_be_removed_without_delete_permission(self):
        self.put(9, PunchLog.IN)
        added = PunchLog.record(self.employee, stamp(10), PunchLog.OUT, source="import")
        PunchChange.note(self.employee, PunchChange.ADDED, added)
        url = reverse("punch-log-resolve", args=[added.pk])
        with patch(
            "django.contrib.auth.models.PermissionsMixin.has_perm",
            lambda u, p, obj=None: p != "attendance.delete_punchlog",
        ):
            self.client.post(url, {"action": "delete"})
        self.assertFalse(PunchLog.objects.filter(pk=added.pk).exists())

    def test_a_pair_across_midnight_shows_both_halves(self):
        from base.tests.test_shift_resolver import make_shift

        info = self.employee.employee_work_info
        info.shift_id = make_shift(
            "Night",
            [
                "monday",
                "tuesday",
                "wednesday",
                "thursday",
                "friday",
                "saturday",
                "sunday",
            ],
            time(22, 0),
            time(6, 0),
        )
        info.save()
        PunchLog.record(
            self.employee, stamp(23, 50) - timedelta(days=1), PunchLog.IN, source="web"
        )
        out = PunchLog.record(self.employee, stamp(0, 10), PunchLog.OUT, source="web")
        self.compute()
        page = self.client.get(
            reverse("punch-log-resolve", args=[out.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertEqual(len(page.context["data"]["punches"]), 2)
        self.assertEqual(
            [p["status"] for p in page.context["data"]["punches"]], ["paired", "paired"]
        )

    def test_a_conflicting_punch_can_be_removed(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.put(11, PunchLog.OUT)
        self.compute()
        stray = PunchLog.objects.get(pair_status="conflict")
        self.client.post(
            reverse("punch-log-resolve", args=[stray.pk]), {"action": "delete"}
        )
        self.assertEqual(self.statuses(), ["paired", "paired"])
        self.assertEqual(AttendanceActivity.objects.count(), 1)

    def test_only_a_punch_without_a_pair_shows_the_resolve_button(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.put(11, PunchLog.OUT)
        self.compute()
        page = self.client.get(
            reverse("punch-log-search") + "?date_from=&date_till=",
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.content.decode().count("punch-log-resolve"), 1)


class ActivityPairingShownTests(ComputeActivityTests):
    """The Attendance Activity tab shows the pairing of each activity and the punches still waiting."""

    def test_a_duplicate_in_gets_a_conflict_activity_of_its_own(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.put(12, PunchLog.OUT)
        self.compute()
        self.assertEqual(AttendanceActivity.objects.count(), 2)
        flags = sorted(str(a.pairing) for a in AttendanceActivity.objects.all())
        self.assertTrue(
            any("Conflict" in f for f in flags) and any("Paired" in f for f in flags)
        )

    def test_a_clean_pair_is_paired_and_an_activity_made_elsewhere_is_not_computed(
        self,
    ):
        self.put(9, PunchLog.IN)
        self.put(12, PunchLog.OUT)
        self.compute()
        self.assertIn("Paired", str(AttendanceActivity.objects.get().pairing))
        other = AttendanceActivity.objects.create(
            employee_id=self.employee, clock_in=time(8, 0)
        )
        self.assertIn("Not Computed", str(other.pairing))

    def test_the_list_counts_the_punches_waiting_for_a_pair(self):
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        page = self.client.get(
            reverse("attendance-activity-search"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "Not Computed")
        self.assertContains(page, "Punches Waiting For A Pair")

    def test_the_activity_list_opens_on_today_and_shows_every_day_once_cleared(self):
        from datetime import date

        old = AttendanceActivity.objects.create(
            employee_id=self.employee,
            attendance_date=date.today() - timedelta(days=3),
            clock_in_date=date.today() - timedelta(days=3),
            clock_in=time(8, 0),
        )
        new = AttendanceActivity.objects.create(
            employee_id=self.employee,
            attendance_date=date.today(),
            clock_in_date=date.today(),
            clock_in=time(9, 0),
        )
        page = self.client.get(
            reverse("attendance-activity-search"), HTTP_HX_REQUEST="true"
        )
        ids = [a.pk for a in page.context["queryset"]]
        self.assertIn(new.pk, ids)
        self.assertNotIn(old.pk, ids)
        page = self.client.get(
            reverse("attendance-activity-search"),
            {"attendance_date_from": "", "attendance_date_till": ""},
            HTTP_HX_REQUEST="true",
        )
        self.assertIn(old.pk, [a.pk for a in page.context["queryset"]])

    def test_activity_row_offers_resolve_only_for_a_punch_that_needs_it(self):
        """A conflict activity row links to the same Resolve view; a clean pair does not."""
        self.put(9, PunchLog.IN)
        self.put(10, PunchLog.IN)
        self.put(12, PunchLog.OUT)
        self.compute()
        page = self.client.get(
            reverse("attendance-activity-search"),
            {"attendance_date_from": "", "attendance_date_till": ""},
            HTTP_HX_REQUEST="true",
        )
        flagged = PunchLog.objects.get(pair_status=PunchLog.CONFLICT)
        self.assertContains(
            page, reverse("punch-log-resolve", args=[flagged.pk]), count=1
        )

    def test_the_resolve_preview_gets_the_window_cuts_and_whether_punches_follow(self):
        """The editor pairs in shift windows as the server does: it is told where they end and if more punches follow."""
        first = self.put(9, PunchLog.IN)
        self.put(10, PunchLog.OUT)
        PunchLog.record(
            self.employee, stamp(9) + timedelta(days=2), PunchLog.IN, source="web"
        )
        self.compute()
        page = self.client.get(
            reverse("punch-log-resolve", args=[first.pk]), HTTP_HX_REQUEST="true"
        )
        data = page.context["data"]
        self.assertTrue(data["after"])
        self.assertTrue(
            any(cut.endswith("T00:00:00") for cut in data["cuts"])
        )  # no shift: calendar days


class RegularizeTests(LegacyBase):
    """Validate on an attendance opens the punch timeline, where it can be validated as it is or regularized first."""

    def setUp(self):
        super().setUp()
        any_time_today(self)
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.worker = make_employee(company=self.acme, email="worker@test.horilla")
        PunchLog.record(self.worker, stamp(9), PunchLog.IN, source="web")
        self.out = PunchLog.record(self.worker, stamp(17), PunchLog.OUT, source="web")
        from attendance.methods.punch_pairing import pair_live

        pair_live(self.worker, self.out.punch_time)
        self.attendance = Attendance.objects.get(employee_id=self.worker)

    def url(self):
        return reverse("attendance-regularize", args=[self.attendance.pk])

    def test_the_timeline_lists_the_punches_and_offers_validate(self):
        page = self.client.get(self.url(), HTTP_HX_REQUEST="true")
        data = page.context["data"]
        self.assertEqual(len(data["punches"]), 2)
        self.assertEqual(
            data["validate"],
            reverse("validate-this-attendance", args=[self.attendance.pk]),
        )
        self.assertContains(page, "prx-validate")

    def test_saving_a_changed_punch_updates_the_attendance(self):
        ops = [
            {
                "op": "update",
                "id": self.out.pk,
                "code": PunchLog.OUT,
                "time": stamp(18).strftime("%Y-%m-%dT%H:%M:%S"),
            }
        ]
        self.client.post(
            self.url(),
            {"action": "batch", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )
        self.attendance.refresh_from_db()
        self.assertEqual(self.attendance.attendance_clock_out, time(18, 0))
        self.assertEqual(self.attendance.attendance_worked_hour, "09:00")

    def test_a_missing_check_out_can_be_added_by_whoever_may_change_the_attendance(
        self,
    ):
        PunchLog.objects.filter(pk=self.out.pk).delete()
        ops = [
            {
                "op": "add",
                "code": PunchLog.OUT,
                "time": stamp(16).strftime("%Y-%m-%dT%H:%M:%S"),
            }
        ]
        self.client.post(
            self.url(),
            {"action": "batch", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )
        self.attendance.refresh_from_db()
        self.assertEqual(self.attendance.attendance_clock_out, time(16, 0))

    def test_your_own_attendance_cannot_be_validated_here(self):
        user = make_user("plain-regularizer")
        make_employee(company=self.acme, email="plain@test.horilla", user=user)
        from django.contrib.auth.models import Permission

        user.user_permissions.add(Permission.objects.get(codename="change_attendance"))
        own = Attendance.objects.create(
            employee_id=user.employee_get,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        self.client.force_login(type(user).objects.get(pk=user.pk))
        page = self.client.get(
            reverse("attendance-regularize", args=[own.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertNotIn("prx-validate", page.content.decode())


class OpenAttendanceNotValidatedTests(LegacyBase):
    """An attendance with no check-out is not validated until it is paired."""

    def setUp(self):
        super().setUp()
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.worker = make_employee(company=self.acme, email="openworker@test.horilla")
        self.open = Attendance.objects.create(
            employee_id=self.worker,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
            attendance_validated=True,
        )

    def ids(self, name):
        page = self.client.get(reverse(name), HTTP_HX_REQUEST="true")
        return (
            [a.pk for a in page.context["queryset"]]
            if "queryset" in page.context
            else None
        )

    def test_validate_is_refused_while_the_check_out_is_missing(self):
        self.open.attendance_validated = False
        self.open.save()
        response = self.client.post(
            reverse("validate-this-attendance", args=[self.open.pk])
        )
        self.assertNotEqual(response.status_code, 405)
        self.open.refresh_from_db()
        self.assertFalse(self.open.attendance_validated)

    def test_an_open_attendance_is_listed_to_validate_and_not_as_validated(self):
        closed_worker = make_employee(
            company=self.acme, email="closedworker@test.horilla"
        )
        Attendance.objects.create(
            employee_id=closed_worker,
            attendance_date=TODAY,
            attendance_clock_in=time(9, 0),
            attendance_clock_out=time(17, 0),
            minimum_hour="08:00",
            attendance_validated=True,
        )
        to_validate = self.client.get(
            reverse("validate-attendance-tab"), HTTP_HX_REQUEST="true"
        )
        validated = self.client.get(
            reverse("validated-attendance-tab"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(
            to_validate, reverse("attendance-regularize", args=[self.open.pk])
        )
        self.assertContains(to_validate, 'data-total-count="1"')
        self.assertContains(validated, 'data-total-count="1"')  # the closed one only

    def test_the_timeline_shows_validate_disabled_for_an_open_attendance(self):
        page = self.client.get(
            reverse("attendance-regularize", args=[self.open.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertTrue(page.context["data"]["open"])
        self.assertContains(page, "Check-Out Is Missing")


class ConflictNeverValidatedTests(LegacyBase):
    """A day with a conflicting punch is never validated; it can be once the conflict is resolved."""

    def setUp(self):
        super().setUp()
        any_time_today(self)
        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        self.worker = make_employee(
            company=self.acme, email="conflict-worker@test.horilla"
        )
        self.stray = PunchLog.record(self.worker, stamp(9), PunchLog.IN, source="web")
        PunchLog.record(
            self.worker, stamp(10), PunchLog.IN, source="web"
        )  # the first check in never got its check out
        out = PunchLog.record(self.worker, stamp(17), PunchLog.OUT, source="web")
        from attendance.methods.punch_pairing import pair_live

        pair_live(self.worker, out.punch_time)
        self.attendance = Attendance.objects.get(employee_id=self.worker)

    def validated(self):
        self.attendance.refresh_from_db()
        return self.attendance.attendance_validated

    def test_the_day_has_a_conflict_and_is_not_validated(self):
        self.assertEqual(self.attendance.punch_problems(), 1)
        self.assertFalse(self.validated())

    def test_validate_is_refused(self):
        response = self.client.post(
            reverse("validate-this-attendance", args=[self.attendance.pk])
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertFalse(self.validated())

    def test_bulk_validate_is_refused(self):
        self.client.post(
            reverse("validate-bulk-attendance"),
            {"ids": json.dumps([self.attendance.pk])},
            HTTP_HX_REQUEST="true",
        )
        self.assertFalse(self.validated())

    def test_the_timeline_reports_the_conflict_so_validate_stays_off(self):
        page = self.client.get(
            reverse("attendance-regularize", args=[self.attendance.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.context["data"]["problems"], 1)
        self.assertContains(page, "Resolve The Conflicting Punches Before Validating")

    def test_once_the_conflict_is_removed_it_can_be_validated(self):
        url = reverse("attendance-regularize", args=[self.attendance.pk])
        self.client.post(
            url,
            {
                "action": "batch",
                "ops": json.dumps([{"op": "delete", "id": self.stray.pk}]),
            },
            HTTP_HX_REQUEST="true",
        )
        self.attendance.refresh_from_db()
        self.assertEqual(self.attendance.punch_problems(), 0)
        page = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertEqual(page.context["data"]["problems"], 0)
        response = self.client.post(
            reverse("validate-this-attendance", args=[self.attendance.pk])
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertTrue(self.validated())


class CombineAcrossTheWindowTests(LegacyBase):
    """A night shift pair the afternoon cut tore apart can be combined from the editor."""

    def setUp(self):
        super().setUp()
        any_time_today(self)
        from base.tests.test_shift_resolver import make_shift

        session = self.client.session
        session["selected_company"] = str(self.acme.pk)
        session.save()
        every = (
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        )
        night = make_shift("Night Combine", every, time(22, 0), time(6, 0))
        self.worker = make_employee(
            company=self.acme, email="night-combine@test.horilla", shift=night
        )
        self.saturday = date(2026, 10, 31)
        self.sunday = self.saturday + timedelta(days=1)
        self.monday = self.sunday + timedelta(days=1)

        def at(day, hour, minute=0):
            return timezone.make_aware(datetime.combine(day, time(hour, minute)))

        # 13:43 and 15:18 are one session the 14:00 hand-over cut in two; Sunday's night shift is a clean pair
        self.checkin = PunchLog.record(
            self.worker, at(self.sunday, 13, 43), PunchLog.IN, source="web"
        )
        self.checkout = PunchLog.record(
            self.worker, at(self.sunday, 15, 18), PunchLog.OUT, source="web"
        )
        PunchLog.record(self.worker, at(self.sunday, 22, 0), PunchLog.IN, source="web")
        PunchLog.record(self.worker, at(self.monday, 6, 0), PunchLog.OUT, source="web")
        from attendance.methods.punch_pairing import pair_employee

        pair_employee(self.worker, attendance=True)
        self.attendance = Attendance.objects.get(
            employee_id=self.worker, attendance_date=self.sunday
        )

    def url(self):
        return reverse("attendance-regularize", args=[self.attendance.pk])

    def post(self, ops):
        return self.client.post(
            self.url(),
            {"action": "batch", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )

    def test_the_orphan_check_out_offers_the_check_in_left_open_the_day_before(self):
        join = self.client.get(self.url(), HTTP_HX_REQUEST="true").context["data"][
            "join"
        ]
        self.assertEqual(join["before"]["punch"], self.checkout.pk)
        self.assertEqual(join["before"]["with"], self.checkin.pk)
        self.assertEqual(join["before"]["day"], self.saturday.isoformat())

    def test_handing_the_check_out_to_that_day_pairs_it_and_cleans_both_days(self):
        self.post(
            [{"op": "assign", "id": self.checkout.pk, "day": self.saturday.isoformat()}]
        )
        self.assertEqual(
            PunchLog.objects.get(pk=self.checkout.pk).assigned_day, self.saturday
        )
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {"paired"}
        )
        self.attendance.refresh_from_db()
        self.assertEqual(self.attendance.punch_problems(), 0)
        self.assertEqual(
            Attendance.objects.get(
                employee_id=self.worker, attendance_date=self.saturday
            ).punch_problems(),
            0,
        )

    def test_a_day_more_than_one_away_is_refused(self):
        self.post(
            [
                {
                    "op": "assign",
                    "id": self.checkout.pk,
                    "day": (self.sunday - timedelta(days=3)).isoformat(),
                }
            ]
        )
        self.assertIsNone(PunchLog.objects.get(pk=self.checkout.pk).assigned_day)

    def test_moving_the_punch_in_time_gives_its_day_back_to_the_window(self):
        PunchLog.objects.filter(pk=self.checkout.pk).update(assigned_day=self.saturday)
        moved = timezone.make_aware(
            datetime.combine(self.sunday, time(15, 30))
        ).strftime("%Y-%m-%dT%H:%M:%S")
        opening = datetime.combine(self.sunday, time(14, 30)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        )  # the day's own check in, so it is no longer in conflict
        self.post(
            [
                {
                    "op": "update",
                    "id": self.checkout.pk,
                    "code": PunchLog.OUT,
                    "time": moved,
                },
                {"op": "add", "code": PunchLog.IN, "time": opening},
            ]
        )
        self.assertIsNone(PunchLog.objects.get(pk=self.checkout.pk).assigned_day)

    def test_a_punch_handed_to_a_day_is_grouped_with_that_day_in_the_editor(self):
        PunchLog.objects.filter(pk=self.checkout.pk).update(assigned_day=self.saturday)
        from attendance.methods.punch_pairing import pair_employee

        pair_employee(self.worker, attendance=True)
        saturday = Attendance.objects.get(
            employee_id=self.worker, attendance_date=self.saturday
        )
        punches = self.client.get(
            reverse("attendance-regularize", args=[saturday.pk]), HTTP_HX_REQUEST="true"
        ).context["data"]["punches"]
        handed = next(p for p in punches if p["id"] == self.checkout.pk)
        self.assertEqual(handed["day"], self.saturday.isoformat())
        self.assertTrue(handed["group_at"])
        self.assertLess(
            handed["group_at"], handed["time"]
        )  # inside the window of the day before the cut


class ArchiveInTheEditorTests(RegularizeTests):
    """Deleting or editing a device punch in the editor archives it, so the next fetch cannot bring it back."""

    def device_punch(self, hour, code):
        return PunchLog.record(self.worker, stamp(hour), code, source="biometric")

    def post(self, ops):
        return self.client.post(
            reverse("attendance-regularize", args=[self.attendance.pk]),
            {"action": "batch", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )

    def test_a_deleted_device_punch_is_archived_and_a_fetch_does_not_return_it(self):
        stray = self.device_punch(12, PunchLog.IN)
        self.post([{"op": "delete", "id": stray.pk}])
        self.assertFalse(PunchLog.objects.filter(pk=stray.pk).exists())
        self.assertTrue(PunchLog.with_archived.get(pk=stray.pk).is_archived)
        self.assertEqual(
            PunchLog.record_batch(
                [(self.worker.pk, stray.punch_time, PunchLog.IN, None, None)]
            ),
            [],
        )

    def test_editing_a_device_punch_keeps_the_original_so_a_fetch_cannot_add_it_back(
        self,
    ):
        original = self.device_punch(12, PunchLog.OUT)
        moved = stamp(13).strftime("%Y-%m-%dT%H:%M:%S")
        # the 17:00 check out goes too, so the day is a clean pair and the edit is saved
        self.post(
            [
                {
                    "op": "update",
                    "id": original.pk,
                    "code": PunchLog.OUT,
                    "time": moved,
                },
                {"op": "delete", "id": self.out.pk},
            ]
        )
        self.assertEqual(
            PunchLog.record_batch(
                [(self.worker.pk, stamp(12), PunchLog.OUT, None, None)]
            ),
            [],
        )
        self.assertEqual(PunchLog.objects.filter(punch_time=stamp(12)).count(), 0)
        self.assertEqual(
            PunchLog.with_archived.filter(
                punch_time=stamp(12), archived_at__isnull=False
            ).count(),
            1,
        )

    def test_bulk_delete_archives_too(self):
        stray = self.device_punch(12, PunchLog.IN)
        self.client.post(
            reverse("punch-log-bulk-delete"),
            {"ids": json.dumps([stray.pk])},
            HTTP_HX_REQUEST="true",
        )
        self.assertTrue(PunchLog.with_archived.get(pk=stray.pk).is_archived)


class ComputePreviewTests(RegularizeTests):
    """Compute Activity shows what it would do first and writes nothing until it is confirmed."""

    def setUp(self):
        super().setUp()
        PunchLog.objects.update(activity=None, pair_status="")
        AttendanceActivity.objects.all().delete()

    def post(self, **extra):
        return self.client.post(
            reverse("punch-log-compute-activity"), extra, HTTP_HX_REQUEST="true"
        )

    def test_the_preview_reports_and_writes_nothing(self):
        data = self.post(preview=1).json()
        self.assertTrue(data["changed"])
        self.assertIn("Confirm And Compute", data["confirm"])
        self.assertIn("Activity", data["html"])
        self.assertEqual(AttendanceActivity.objects.count(), 0)
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {""}
        )

    def test_confirming_pairs_the_punches(self):
        self.post()
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {"paired"}
        )

    def test_a_second_preview_has_nothing_to_change(self):
        self.post()
        data = self.post(preview=1).json()
        self.assertFalse(data["changed"])
        self.assertEqual(data["title"], "Nothing To Change")


class ShiftGroupsAndRibbonTests(CombineAcrossTheWindowTests):
    """The editor says which shift each stretch of punches belongs to, and offers the days around the one shown."""

    def data(self):
        return self.client.get(self.url(), HTTP_HX_REQUEST="true").context["data"]

    def test_each_stretch_between_the_cuts_is_named_with_its_shift_and_day(self):
        data = self.data()
        self.assertEqual(len(data["groups"]), len(data["cuts"]) + 1)
        sunday = [g for g in data["groups"] if g["day"] == self.sunday.isoformat()][0]
        self.assertEqual(
            (sunday["shift"], sunday["start"], sunday["end"], sunday["night"]),
            ("Night Combine", "22:00", "06:00", True),
        )
        self.assertIn(self.saturday.isoformat(), {g["day"] for g in data["groups"]})

    def test_the_ribbon_lists_the_days_with_what_each_holds(self):
        ribbon = self.data()["ribbon"]
        days = {d["date"]: d for d in ribbon["days"]}
        self.assertEqual(len(ribbon["days"]), 14)
        self.assertTrue(days[self.sunday.isoformat()]["current"])
        self.assertEqual(days[self.sunday.isoformat()]["state"], "conflict")
        self.assertTrue(
            days[self.sunday.isoformat()]["url"].startswith(
                "/attendance/attendance-regularize/"
            )
        )
        self.assertEqual(
            days[(self.sunday - timedelta(days=8)).isoformat()]["state"], "empty"
        )

    def test_a_clean_day_is_ready_to_validate_and_a_day_of_loose_punches_opens_the_resolver(
        self,
    ):
        self.post(
            [{"op": "assign", "id": self.checkout.pk, "day": self.saturday.isoformat()}]
        )
        days = {d["date"]: d for d in self.data()["ribbon"]["days"]}
        self.assertIn(days[self.saturday.isoformat()]["state"], ("clean", "validated"))
        PunchLog.record(
            self.worker,
            timezone.make_aware(
                datetime.combine(self.sunday - timedelta(days=4), time(10, 0))
            ),
            PunchLog.IN,
            source="web",
        )
        days = {d["date"]: d for d in self.data()["ribbon"]["days"]}
        loose = days[(self.sunday - timedelta(days=4)).isoformat()]
        self.assertEqual(loose["state"], "punches")
        self.assertTrue(loose["url"].startswith("/attendance/punch-log-resolve/"))

    def test_paging_gives_the_days_before_and_after(self):
        earlier = self.client.get(
            reverse("attendance-regularize-days", args=[self.worker.pk]),
            {
                "end": (self.sunday - timedelta(days=7)).isoformat(),
                "current": self.sunday.isoformat(),
            },
        ).json()
        self.assertEqual(earlier["end"], (self.sunday - timedelta(days=7)).isoformat())
        self.assertFalse(any(d["current"] for d in earlier["days"]))
        self.assertTrue(earlier["newer"])
        self.assertTrue(
            earlier["older"]
        )  # an empty calendar stretch is still scrolled through

    def test_the_strip_stops_a_year_back(self):
        url = reverse("attendance-regularize-days", args=[self.worker.pk])
        far = self.client.get(
            url,
            {
                "end": (timezone.localdate() - timedelta(days=360)).isoformat(),
                "current": self.sunday.isoformat(),
            },
        ).json()
        self.assertFalse(far["older"])
        self.assertEqual(
            self.client.get(
                reverse("attendance-regularize-days", args=[self.worker.pk]),
                {"end": "nope", "current": "x"},
            ).status_code,
            400,
        )
