"""
Comprehensive tests for GPS-based Check-In / Check-Out Location Tracking:
- Coordinate validation & reverse geocoding helper
- Web Check-In / Check-Out (optional & mandatory GPS, denied/disabled/unavailable)
- API Check-In / Check-Out (mobile compatibility, validation, persistence)
- Preservation of check-in coordinates across check-out and subsequent punches
- Admin & Employee attendance detail views + existing records without GPS
- GPS Location Tracking settings page (5th Settings -> Attendance option)
"""

from datetime import date, time
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils.functional import Promise
from rest_framework.test import APIClient

from attendance.methods.location import (
    GEO_ERROR_MESSAGES,
    get_gps_settings,
    parse_and_validate_coordinates,
)
from attendance.models import Attendance, AttendanceActivity, AttendanceGeneralSetting
from base.models import EmployeeShift, EmployeeShiftDay, EmployeeType, WorkType
from base.templatetags.horillafilters import is_gps_setting_enabled
from horilla.testkit import make_company, make_employee, make_user
from horilla_auth.models import HorillaUser

HX = {"HTTP_HX_REQUEST": "true"}


class GPSLocationTrackingTests(TestCase):
    def setUp(self):
        self.company = make_company("GPS Co")
        self.admin_user = make_user("gps_admin", password="x", is_superuser=True)
        self.admin_emp = make_employee(
            company=self.company, email="admin@gps.test", user=self.admin_user
        )

        self.emp_user = make_user("gps_emp", password="x", is_superuser=False)
        self.emp = make_employee(
            company=self.company, email="emp@gps.test", user=self.emp_user
        )

        # Ensure shift/work_info are complete for clock_in_day
        self.day = EmployeeShiftDay.objects.get_or_create(
            day=date.today().strftime("%A").lower()
        )[0]
        self.shift = EmployeeShift.objects.create(employee_shift="Day Shift")
        self.work_type = WorkType.objects.create(work_type="Office")
        self.emp_type = EmployeeType.objects.create(employee_type="Permanent")

        for employee in (self.admin_emp, self.emp):
            wi = employee.employee_work_info
            wi.company_id = self.company
            wi.shift_id = self.shift
            wi.work_type_id = self.work_type
            wi.employee_type_id = self.emp_type
            wi.save()

        self.setting = AttendanceGeneralSetting.objects.filter(
            company_id=self.company
        ).first()
        if self.setting is None:
            self.setting = AttendanceGeneralSetting.objects.create(
                company_id=self.company
            )
        self.setting.enable_check_in = True
        self.setting.enable_gps_tracking = True
        self.setting.require_gps_location = False
        self.setting.save()
        HorillaUser.objects.update(is_new_employee=False)
        self.admin_user.refresh_from_db()
        self.emp_user.refresh_from_db()

    def _select_company(self, company):
        session = self.client.session
        session["selected_company"] = str(company.pk)
        session.save()

    def test_coordinate_validation(self):
        self.assertEqual(parse_and_validate_coordinates(None, None), (None, None))
        self.assertEqual(parse_and_validate_coordinates("", ""), (None, None))
        self.assertEqual(
            parse_and_validate_coordinates("12.9716", "77.5946"), (12.9716, 77.5946)
        )
        with self.assertRaises(ValueError):
            parse_and_validate_coordinates("91.0", "77.5946")
        with self.assertRaises(ValueError):
            parse_and_validate_coordinates("12.9716", "-181.0")
        with self.assertRaises(ValueError):
            parse_and_validate_coordinates("12.9716", "")
        with self.assertRaises(ValueError):
            parse_and_validate_coordinates("abc", "77.5946")

    @patch(
        "attendance.methods.location.reverse_geocode_coordinates",
        side_effect=[
            "MG Road, Bengaluru, Karnataka, India",
            "Indiranagar, Bengaluru, Karnataka, India",
        ],
    )
    def test_web_checkin_and_checkout_save_separate_locations(self, _mock_geo):
        self.client.force_login(self.emp_user)
        self._select_company(self.company)

        # 1. Web Check-In
        res_in = self.client.post(
            reverse("clock-in"),
            {"latitude": "12.9716000", "longitude": "77.5946000"},
            **HX,
        )
        self.assertEqual(res_in.status_code, 200)

        att = Attendance.objects.get(employee_id=self.emp)
        act = AttendanceActivity.objects.get(employee_id=self.emp)
        self.assertAlmostEqual(att.check_in_latitude, 12.9716)
        self.assertAlmostEqual(att.check_in_longitude, 77.5946)
        self.assertEqual(att.check_in_address, "MG Road, Bengaluru, Karnataka, India")
        self.assertIsNotNone(att.check_in_location_timestamp)
        self.assertAlmostEqual(act.check_in_latitude, 12.9716)
        self.assertIsNone(att.check_out_latitude)

        # 2. Web Check-Out
        res_out = self.client.post(
            reverse("clock-out"),
            {"latitude": "12.9784000", "longitude": "77.6408000"},
            **HX,
        )
        self.assertEqual(res_out.status_code, 200)

        att.refresh_from_db()
        act = AttendanceActivity.objects.get(
            employee_id=self.emp
        )  # pairing rebuilds the activity when the check out comes
        # Check-in location must NOT be overwritten
        self.assertAlmostEqual(att.check_in_latitude, 12.9716)
        self.assertAlmostEqual(att.check_in_longitude, 77.5946)
        self.assertEqual(att.check_in_address, "MG Road, Bengaluru, Karnataka, India")
        # Check-out location is saved separately
        self.assertAlmostEqual(att.check_out_latitude, 12.9784)
        self.assertAlmostEqual(att.check_out_longitude, 77.6408)
        self.assertEqual(
            att.check_out_address, "Indiranagar, Bengaluru, Karnataka, India"
        )
        self.assertIsNotNone(att.check_out_location_timestamp)
        self.assertAlmostEqual(act.check_out_latitude, 12.9784)

    @patch(
        "attendance.methods.location.reverse_geocode_coordinates",
        return_value="Koramangala, Bengaluru",
    )
    def test_mobile_api_checkin_checkout_and_validation(self, _mock_geo):
        api = APIClient()
        api.force_authenticate(user=self.emp_user)

        # Invalid coordinates rejected
        bad = api.post(
            "/api/v1/attendance/clock-in/",
            {"latitude": 120.0, "longitude": 77.5},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)

        # Valid mobile check-in
        ok_in = api.post(
            "/api/v1/attendance/clock-in/",
            {"latitude": 12.9352, "longitude": 77.6245},
            format="json",
        )
        self.assertEqual(ok_in.status_code, 200)
        att = Attendance.objects.get(employee_id=self.emp)
        self.assertAlmostEqual(att.check_in_latitude, 12.9352)
        self.assertAlmostEqual(att.check_in_longitude, 77.6245)
        self.assertEqual(att.check_in_address, "Koramangala, Bengaluru")

        # Valid mobile check-out
        ok_out = api.post(
            "/api/v1/attendance/clock-out/",
            {"latitude": 12.9279, "longitude": 77.6271},
            format="json",
        )
        self.assertEqual(ok_out.status_code, 200)
        att.refresh_from_db()
        self.assertAlmostEqual(att.check_in_latitude, 12.9352)
        self.assertAlmostEqual(att.check_out_latitude, 12.9279)
        self.assertAlmostEqual(att.check_out_longitude, 77.6271)

    def test_optional_vs_mandatory_gps_on_denied_or_unavailable(self):
        self.client.force_login(self.emp_user)
        self._select_company(self.company)

        # Non-mandatory: denied permission still allows check-in
        res_opt = self.client.post(reverse("clock-in"), {"geo_error": "denied"}, **HX)
        self.assertEqual(res_opt.status_code, 200)
        self.assertTrue(
            AttendanceActivity.objects.filter(
                employee_id=self.emp, clock_out__isnull=True
            ).exists()
        )

        # Mandatory: denied/unavailable check-out is blocked
        self.setting.require_gps_location = True
        self.setting.save()
        res_req = self.client.post(
            reverse("clock-out"), {"geo_error": "unavailable"}, **HX
        )
        self.assertEqual(res_req.status_code, 200)
        # Activity remains open because check-out was refused
        self.assertTrue(
            AttendanceActivity.objects.filter(
                employee_id=self.emp, clock_out__isnull=True
            ).exists()
        )

    def test_detail_views_and_legacy_records_without_gps(self):
        # Existing record without GPS data
        legacy = Attendance.objects.create(
            employee_id=self.emp,
            attendance_date=date.today(),
            attendance_clock_in=time(9, 0),
            attendance_clock_in_date=date.today(),
            shift_id=self.shift,
            work_type_id=self.work_type,
        )
        self.assertIsNone(legacy.check_in_google_maps_url())

        self.client.force_login(self.admin_user)
        self._select_company(self.company)
        activity = AttendanceActivity.objects.create(
            employee_id=self.emp,
            attendance_date=date.today(),
            shift_day=self.day,
            clock_in_date=date.today(),
            clock_in=time(9, 0),
        )
        admin_res = self.client.get(
            reverse("attendance-activity-single-view", kwargs={"pk": activity.pk}), **HX
        )
        self.assertEqual(admin_res.status_code, 200)
        self.assertContains(admin_res, "Location data unavailable")

        # Update with GPS coordinates and verify employee detail view
        legacy.check_in_latitude = 12.9716
        legacy.check_in_longitude = 77.5946
        legacy.check_in_address = "Bengaluru"
        legacy.save()

        self.client.force_login(self.emp_user)
        self._select_company(self.company)
        emp_res = self.client.get(
            reverse("my-attendance-detail", kwargs={"pk": legacy.pk}), **HX
        )
        self.assertEqual(emp_res.status_code, 200)
        self.assertContains(emp_res, "https://www.google.com/maps?q=12.9716,77.5946")
        self.assertContains(emp_res, "Bengaluru")

    def test_gps_location_settings_view_and_save(self):
        self.client.force_login(self.admin_user)
        self._select_company(self.company)

        get_res = self.client.get(reverse("gps-location-settings"))
        self.assertEqual(get_res.status_code, 200)
        self.assertContains(get_res, "GPS Location Tracking")

        post_res = self.client.post(
            reverse("gps-location-settings-save"),
            {
                "gps_form_submit": "1",
                "enable_gps_tracking": "on",
                "require_gps_location": "on",
            },
        )
        self.assertEqual(post_res.status_code, 302)
        self.setting.refresh_from_db()
        self.assertTrue(self.setting.enable_gps_tracking)
        self.assertTrue(self.setting.require_gps_location)

    def test_gps_tracking_defaults_to_false(self):
        other_company = make_company("Default Off Co")
        AttendanceGeneralSetting.objects.entire().filter(
            company_id=other_company
        ).delete()
        AttendanceGeneralSetting.objects.entire().filter(company_id=None).delete()
        self.assertEqual(get_gps_settings(other_company), (False, False))

        fresh = AttendanceGeneralSetting.objects.create(company_id=other_company)
        self.assertFalse(fresh.enable_gps_tracking)
        self.assertFalse(fresh.require_gps_location)

        self.client.force_login(self.admin_user)
        other_company2 = make_company("No Row Co")
        AttendanceGeneralSetting.objects.entire().filter(
            company_id=other_company2
        ).delete()
        self._select_company(other_company2)
        res = self.client.get(reverse("gps-location-settings"))
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.context["enable_gps_tracking"])
        self.assertFalse(res.context["require_gps_location"])

    def test_gps_toggle_and_save_copy_global_setting_values(self):
        # Remove company-specific setting and configure global row with check-in disabled
        self.setting.delete()
        AttendanceGeneralSetting.objects.entire().filter(company_id=None).delete()
        AttendanceGeneralSetting.objects.create(
            company_id=None,
            enable_check_in=False,
            time_runner=False,
            enable_gps_tracking=False,
            require_gps_location=False,
        )

        self.client.force_login(self.admin_user)
        self._select_company(self.company)

        toggle_res = self.client.post(reverse("gps-location-toggle"), **HX)
        self.assertEqual(toggle_res.status_code, 200)

        company_setting = AttendanceGeneralSetting.objects.get(company_id=self.company)
        self.assertTrue(company_setting.enable_gps_tracking)
        self.assertFalse(company_setting.enable_check_in)
        self.assertFalse(company_setting.time_runner)

        # Verify gps_location_settings_save also copies global defaults for a new company row
        other_company = make_company("Save Copy Co")
        AttendanceGeneralSetting.objects.entire().filter(
            company_id=other_company
        ).delete()
        self._select_company(other_company)
        save_res = self.client.post(
            reverse("gps-location-settings-save"),
            {"gps_form_submit": "1", "enable_gps_tracking": "on"},
        )
        self.assertEqual(save_res.status_code, 302)
        other_setting = AttendanceGeneralSetting.objects.get(company_id=other_company)
        self.assertTrue(other_setting.enable_gps_tracking)
        self.assertFalse(other_setting.enable_check_in)
        self.assertFalse(other_setting.time_runner)

    @patch(
        "attendance.methods.location.reverse_geocode_coordinates",
        return_value="Server Derived Address",
    )
    def test_client_address_ignored_html_escaped_and_validation_error_returns_400(
        self, _mock_geo
    ):
        api = APIClient()
        api.force_authenticate(user=self.emp_user)

        spoofed = '<a href="https://example.invalid/login">Session expired</a>'
        res = api.post(
            "/api/v1/attendance/clock-in/",
            {
                "latitude": 12.9352,
                "longitude": 77.6245,
                "address": spoofed,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        att = Attendance.objects.get(employee_id=self.emp)
        act = AttendanceActivity.objects.get(employee_id=self.emp)
        self.assertEqual(att.check_in_address, "Server Derived Address")
        self.assertEqual(act.check_in_address, "Server Derived Address")

        # Defense-in-depth: table column helpers escape HTML markup
        att.check_in_address = spoofed
        act.check_in_address = spoofed
        self.assertNotIn("<a ", att.check_in_address_col())
        self.assertIn("&lt;a ", att.check_in_address_col())
        self.assertNotIn("<a ", act.check_in_address_col())
        self.assertIn("&lt;a ", act.check_in_address_col())

        # ValidationError during clock-out returns 400 rather than 500
        with patch(
            "horilla_api.api_views.attendance.views.clock_out",
            side_effect=ValidationError("Potential XSS content detected."),
        ):
            err_res = api.post(
                "/api/v1/attendance/clock-out/",
                {"latitude": 12.9352, "longitude": 77.6245},
                format="json",
            )
            self.assertEqual(err_res.status_code, 400)

    @patch(
        "attendance.models.PunchLog.repeated", return_value=False
    )  # the punches here come milliseconds apart
    @patch(
        "attendance.methods.location.reverse_geocode_coordinates",
        return_value="First Checkout Address",
    )
    def test_stale_checkout_location_cleared_on_checkin_and_overwritten_on_checkout(
        self, _mock_geo, _mock_repeated
    ):
        api = APIClient()
        api.force_authenticate(user=self.emp_user)

        # 1. Check in with GPS, then check out with GPS (location B)
        self.assertEqual(
            api.post(
                "/api/v1/attendance/clock-in/",
                {"latitude": 12.9716, "longitude": 77.5946},
                format="json",
            ).status_code,
            200,
        )
        self.assertEqual(
            api.post(
                "/api/v1/attendance/clock-out/",
                {"latitude": 12.9784, "longitude": 77.6408},
                format="json",
            ).status_code,
            200,
        )
        att = Attendance.objects.get(employee_id=self.emp)
        self.assertAlmostEqual(att.check_out_latitude, 12.9784)
        self.assertEqual(att.check_out_address, "First Checkout Address")

        # 2. Check in again without GPS: previous check_out_* location must be cleared
        self.assertEqual(
            api.post("/api/v1/attendance/clock-in/", {}, format="json").status_code,
            200,
        )
        att.refresh_from_db()
        self.assertIsNone(att.check_out_latitude)
        self.assertIsNone(att.check_out_longitude)
        self.assertIsNone(att.check_out_address)
        self.assertIsNone(att.check_out_location_timestamp)

        # 3. Check out without GPS: check_out_* remains empty (never keeps stale location)
        self.assertEqual(
            api.post("/api/v1/attendance/clock-out/", {}, format="json").status_code,
            200,
        )
        att.refresh_from_db()
        self.assertIsNone(att.check_out_latitude)
        self.assertIsNone(att.check_out_longitude)
        self.assertIsNone(att.check_out_address)
        self.assertIsNone(att.check_out_location_timestamp)

    def test_mandatory_gps_applies_with_all_companies_selected(self):
        self.setting.require_gps_location = True
        self.setting.save()
        self.client.force_login(self.admin_user)
        session = self.client.session
        session["selected_company"] = "all"
        session.save()

        self.client.post(reverse("clock-in"), {"geo_error": "denied"}, **HX)

        self.assertFalse(
            AttendanceActivity.objects.filter(employee_id=self.admin_emp).exists()
        )

    def test_rules_toggle_shows_the_row_it_writes(self):
        self.client.force_login(self.admin_user)
        session = self.client.session
        session["selected_company"] = "all"
        session.save()
        request = self.client.get(reverse("gps-location-settings")).wsgi_request

        self.assertFalse(is_gps_setting_enabled(request))
        self.client.post(reverse("gps-location-toggle"), **HX)
        self.assertTrue(is_gps_setting_enabled(request))

    def test_geo_error_messages_are_translated_lazily(self):
        for message in GEO_ERROR_MESSAGES.values():
            self.assertIsInstance(message, Promise)
