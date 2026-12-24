"""Regression tests for importing check-in / check-out logs from Excel."""

from datetime import date, datetime, time
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook

from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceValidationCondition,
)
from attendance.views.clock_in_out import clock_out_attendance_and_activity
from base.tests.test_shift_resolver import make_shift
from employee.models import Employee
from horilla.testkit import make_company, make_employee, make_user

EARLY = date(2026, 11, 16)
MIDDLE = date(2026, 11, 18)
LATE = date(2026, 11, 30)
EARLY_PERIODS = (("08:32", "10:47"), ("12:40", "18:20"))
MIDDLE_PERIODS = (("07:55", "10:26"), ("13:00", "18:55"))
LATE_PERIODS = (("07:59", "10:57"), ("12:57", "18:19"))


class AttendanceActivityImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Activity Import Co")
        cls.shift = make_shift(
            "Six hours", ("monday", "wednesday"), minimum="06:00"
        )
        cls.employee = make_employee(
            company=cls.company, email="punch@test.horilla", shift=cls.shift
        )
        Employee.objects.filter(pk=cls.employee.pk).update(badge_id="IMPORT-01")
        cls.admin = make_user("activity-import-admin", is_superuser=True)
        make_employee(
            company=cls.company, email="activity-admin@test.horilla", user=cls.admin
        )

    def setUp(self):
        self.client.force_login(self.admin)
        session = self.client.session
        session["selected_company"] = str(self.company.pk)
        session.save()

    def rows(self, day, periods, badge="IMPORT-01", out_day=None):
        return [
            (badge, day, day, start, (out_day or day) if end else None, end)
            for start, end in periods
        ]

    def upload(self, rows, errors=0):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(
            [
                "Badge ID",
                "Attendance Date",
                "In Date",
                "Check In",
                "Out Date",
                "Check Out",
            ]
        )
        for row in rows:
            sheet.append(row)
        buffer = BytesIO()
        workbook.save(buffer)
        response = self.client.post(
            reverse("attendance-activity-import"),
            {"activity_import": SimpleUploadedFile("punches.xlsx", buffer.getvalue())},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["error_count"], errors)

    def attendance(self, day):
        return Attendance.objects.get(employee_id=self.employee, attendance_date=day)

    def attendance_snapshot(self, day):
        return Attendance.objects.filter(
            employee_id=self.employee, attendance_date=day
        ).values().get()

    def assert_day(self, day, start, end, worked, overtime):
        attendance = self.attendance(day)
        self.assertEqual(
            (
                attendance.attendance_clock_in,
                attendance.attendance_clock_out,
                attendance.attendance_worked_hour,
                attendance.attendance_overtime,
            ),
            (time.fromisoformat(start), time.fromisoformat(end), worked, overtime),
        )
        return attendance

    def test_chronological_import_sums_periods_without_breaks(self):
        self.upload(self.rows(EARLY, EARLY_PERIODS) + self.rows(LATE, LATE_PERIODS))
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")
        self.assert_day(LATE, "07:59", "18:19", "08:20", "02:20")

    def test_retroactive_uploads_preserve_later_attendance(self):
        self.upload(self.rows(LATE, LATE_PERIODS))
        later_before = self.attendance_snapshot(LATE)
        self.upload(self.rows(EARLY, EARLY_PERIODS))
        self.upload(self.rows(MIDDLE, MIDDLE_PERIODS))
        self.assertEqual(self.attendance_snapshot(LATE), later_before)
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")
        self.assert_day(MIDDLE, "07:55", "18:55", "08:26", "02:26")

    def test_unordered_file_consolidates_first_in_and_last_out(self):
        rows = self.rows(EARLY, EARLY_PERIODS) + self.rows(LATE, LATE_PERIODS)
        self.upload(list(reversed(rows)))
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")
        self.assert_day(LATE, "07:59", "18:19", "08:20", "02:20")

    def test_repeated_upload_and_reimport_after_deletion(self):
        rows = self.rows(EARLY, EARLY_PERIODS)
        self.upload(rows)
        original = self.attendance_snapshot(EARLY)
        self.upload(rows)
        activities = AttendanceActivity.objects.filter(employee_id=self.employee)
        self.assertEqual(activities.count(), 2)
        self.assertEqual(self.attendance_snapshot(EARLY), original)
        self.attendance(EARLY).delete()
        self.upload(rows)
        self.assertEqual(activities.count(), 2)
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")

    def test_open_activity_and_attendance_on_later_day_are_untouched(self):
        self.upload(self.rows(LATE, (("07:59", None),)))
        activity = AttendanceActivity.objects.get(employee_id=self.employee)
        later_before = self.attendance_snapshot(LATE)
        self.upload(self.rows(EARLY, EARLY_PERIODS))
        activity.refresh_from_db()
        self.assertIsNone(activity.clock_out)
        self.assertEqual(self.attendance_snapshot(LATE), later_before)
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")

    def test_missing_check_in_does_not_close_an_existing_open_activity(self):
        self.upload(self.rows(LATE, (("07:59", None),)))
        self.upload(self.rows(EARLY, ((None, "18:20"),)), errors=1)
        activity = AttendanceActivity.objects.get(employee_id=self.employee)
        self.assertIsNone(activity.clock_out)
        self.assertFalse(Attendance.objects.filter(attendance_date=EARLY).exists())

    def test_later_complete_period_does_not_fabricate_checkout_for_open_period(self):
        self.upload(self.rows(EARLY, (("08:32", None), ("12:40", "18:20"))))
        open_activity = AttendanceActivity.objects.get(clock_in=time(8, 32))
        self.assertIsNone(open_activity.clock_out)
        self.assert_day(EARLY, "08:32", "18:20", "05:40", "00:00")
        self.upload(self.rows(EARLY, (EARLY_PERIODS[0],)))
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")

    def test_invalid_and_conflicting_pairs_leave_existing_activity_unchanged(self):
        self.upload(self.rows(EARLY, (("08:32:00", "10:47:00"),)))
        rows = self.rows(EARLY, (("08:32", "11:00"), ("13:00", "12:30")))
        self.upload(rows, errors=2)
        activity = AttendanceActivity.objects.get(employee_id=self.employee)
        self.assertEqual(activity.clock_out, time(10, 47))
        self.assert_day(EARLY, "08:32", "10:47", "02:15", "00:00")

    def test_timestamped_checkout_ignores_later_open_activity(self):
        self.upload(
            self.rows(EARLY, (("08:32", None),)) + self.rows(LATE, (("07:59", None),))
        )
        later_before = self.attendance_snapshot(LATE)
        checkout = timezone.make_aware(datetime.combine(EARLY, time(10, 47)))
        clock_out_attendance_and_activity(self.employee, EARLY, "10:47", checkout)
        self.assert_day(EARLY, "08:32", "10:47", "02:15", "00:00")
        self.assertEqual(self.attendance_snapshot(LATE), later_before)
        later_activity = AttendanceActivity.objects.get(attendance_date=LATE)
        self.assertIsNone(later_activity.clock_out)

    def test_night_checkout_uses_the_shift_day_and_sums_across_midnight(self):
        night = make_shift("Night", ("monday",), time(22), time(6), "06:00")
        self.employee.employee_work_info.shift_id = night
        self.employee.employee_work_info.save()
        next_day = date(2026, 11, 17)
        self.upload(
            self.rows(EARLY, (("22:00", "00:30"),), out_day=next_day)
            + [("IMPORT-01", EARLY, next_day, "01:00", next_day, "06:00")]
        )
        attendance = self.assert_day(EARLY, "22:00", "06:00", "07:30", "01:30")
        self.assertEqual(attendance.attendance_clock_out_date, next_day)
        self.assertFalse(Attendance.objects.filter(attendance_date=next_day).exists())

    def test_employee_and_selected_company_scope(self):
        coworker = make_employee(
            company=self.company, email="coworker@test.horilla", shift=self.shift
        )
        other = make_employee(
            company=make_company("Other Import Co"),
            email="other-company@test.horilla",
            shift=self.shift,
        )
        Employee.objects.filter(pk=coworker.pk).update(badge_id="IMPORT-02")
        Employee.objects.filter(pk=other.pk).update(badge_id="IMPORT-03")
        self.upload(
            self.rows(EARLY, EARLY_PERIODS)
            + self.rows(EARLY, (("08:00", "14:00"),), badge="IMPORT-02")
            + self.rows(EARLY, (("09:00", "15:00"),), badge="IMPORT-03"),
            errors=1,
        )
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")
        self.assertEqual(
            Attendance.objects.get(employee_id=coworker).attendance_worked_hour, "06:00"
        )
        self.assertFalse(Attendance.objects.filter(employee_id=other).exists())
        self.assertFalse(AttendanceActivity.objects.filter(employee_id=other).exists())

    def test_all_companies_upload_keeps_each_employees_activities_separate(self):
        other = make_employee(
            company=make_company("Second Badge Company"),
            email="second-company@test.horilla",
            shift=self.shift,
        )
        Employee.objects.filter(pk=other.pk).update(badge_id="IMPORT-04")
        session = self.client.session
        session["selected_company"] = "all"
        session.save()
        self.upload(
            self.rows(EARLY, EARLY_PERIODS)
            + self.rows(EARLY, (("09:00", "15:00"),), badge="IMPORT-04")
        )
        self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:55")
        self.assertEqual(
            Attendance.objects.get(employee_id=other).attendance_worked_hour, "06:00"
        )
        other_activities = AttendanceActivity.objects.filter(employee_id=other)
        self.assertEqual(other_activities.count(), 1)

    def test_native_overtime_cutoff_approval_and_validation(self):
        condition = AttendanceValidationCondition.objects.create(
            validation_at_work="08:00",
            minimum_at_work_to_validate="06:00",
            minimum_overtime_to_approve="00:30",
            overtime_cutoff="01:00",
            auto_approve_ot=True,
        )
        condition.shift_ids.add(self.shift)
        self.upload(self.rows(EARLY, EARLY_PERIODS) + self.rows(MIDDLE, MIDDLE_PERIODS))
        early = self.assert_day(EARLY, "08:32", "18:20", "07:55", "01:00")
        self.assertTrue(early.attendance_validated)
        self.assertTrue(early.attendance_overtime_approve)
        self.assertEqual(early.approved_overtime_second, 3600)
        self.assertFalse(self.attendance(MIDDLE).attendance_validated)
