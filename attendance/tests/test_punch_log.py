"""Every punch is written to PunchLog with the employee, the timestamp and the code (0 in, 1 out)."""

from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.methods.utils import Request
from attendance.models import AttendanceActivity, PunchLog
from attendance.scheduler import auto_punch_out
from attendance.views.clock_in_out import clock_in, clock_out
from geofencing.tests.test_legacy_contract import LegacyBase
from horilla.testkit import make_employee, make_user

TODAY = date.today()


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
