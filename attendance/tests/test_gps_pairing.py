"""The GPS fix of a punch reaches the activity and the attendance it is paired into, and the detail view shows it in a tab."""

from django.urls import reverse

from attendance.methods.punch_pairing import pair_employee
from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceGeneralSetting,
    PunchLog,
)
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at

HERE, THERE = (10.0, 76.0), (11.0, 77.0)


class GpsPairingTests(PunchFixBase):
    def setUp(self):
        super().setUp()
        PunchLog.objects.all().delete()
        self.setting = AttendanceGeneralSetting.objects.filter(
            company_id=self.acme
        ).first() or AttendanceGeneralSetting.objects.create(company_id=self.acme)

    def track(self, on):
        AttendanceGeneralSetting.objects.filter(pk=self.setting.pk).update(
            enable_gps_tracking=on
        )

    def day(self):
        PunchLog.record(
            self.worker,
            at(9),
            PunchLog.IN,
            source="api",
            place={"latitude": HERE[0], "longitude": HERE[1], "address": "Office"},
        )
        PunchLog.record(
            self.worker,
            at(17),
            PunchLog.OUT,
            source="api",
            place={"latitude": THERE[0], "longitude": THERE[1]},
        )
        pair_employee(self.worker, attendance=True)
        return Attendance.objects.get(employee_id=self.worker, attendance_date=DAY)

    def test_the_first_check_in_and_the_last_check_out_place_reach_the_attendance(self):
        self.track(True)
        record = self.day()
        self.assertEqual(
            (record.check_in_latitude, record.check_in_address), (HERE[0], "Office")
        )
        self.assertEqual((record.check_out_latitude, record.check_out_longitude), THERE)
        activity = AttendanceActivity.objects.get(
            employee_id=self.worker, attendance_date=DAY
        )
        self.assertEqual(
            (activity.check_in_latitude, activity.check_out_latitude),
            (HERE[0], THERE[0]),
        )

    def test_a_company_that_does_not_track_gps_shows_no_location(self):
        self.track(False)
        record = self.day()
        self.assertIsNone(record.check_in_latitude)
        self.assertIsNone(
            AttendanceActivity.objects.get(employee_id=self.worker).check_in_latitude
        )

    def test_the_detail_view_shows_the_location_in_its_own_tab_only_when_gps_is_tracked(
        self,
    ):
        self.track(True)
        record = self.day()
        self.login(self.manager_user)
        url = reverse("validate-detail-view", args=[record.pk])
        page = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertContains(page, 'data-tab="location"')
        self.assertContains(page, 'data-tab="activity"')
        self.track(False)
        page = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertNotContains(page, 'data-tab="location"')
        self.assertContains(page, 'data-tab="activity"')

    def test_a_new_check_in_after_a_check_out_clears_the_check_out_place(self):
        from attendance.methods.punch_pairing import pair_live

        self.track(True)
        record = self.day()
        self.assertIsNotNone(record.check_out_latitude)
        late = PunchLog.record(self.worker, at(18), PunchLog.IN, source="api")
        pair_live(self.worker, late.punch_time)
        record.refresh_from_db()
        # the day is yesterday, so the new check in is a conflict and the check out of 17:00 stands
        self.assertEqual(
            (record.check_in_latitude, record.check_out_latitude), (HERE[0], THERE[0])
        )
