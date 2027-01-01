"""Hours and overtime: validated and approved once, by somebody else than the employee."""

import datetime
import io

import pandas as pd
from django.urls import reverse
from openpyxl import load_workbook

from attendance.models import (
    Attendance,
    AttendanceConflictResolution,
    AttendanceDailyHours,
    AttendanceOverTime,
    AttendanceSummaryOverride,
)
from horilla.tests.security.test_release_b3_time_requests import DAY, HOUR, TimeCase

SUMMARY = "attendance-monthly-summary-"


class DayTests(TimeCase):
    """Validating a day and approving its overtime, from every place."""

    def validate_api(self, persona, row):
        return self.api(persona).put(f"/api/attendance/attendance-validate/{row.pk}")

    def overtime_api(self, persona, row):
        return self.api(persona).put(f"/api/attendance/overtime-approve/{row.pk}")

    def validations(self):
        return {
            "page": lambda who, row: self.page(who, "validate-this-attendance", row),
            "bulk": lambda who, row: self.bulk(who, "validate-bulk-attendance", row),
            "api": self.validate_api,
        }

    def approvals(self):
        return {
            "page": lambda who, row: self.page(who, "approve-overtime", row),
            "bulk": lambda who, row: self.bulk(who, "approve-bulk-overtime", row),
            "api": self.overtime_api,
        }

    def test_the_own_hours_need_a_second_person(self):
        for name, validate in self.validations().items():
            with self.subTest(name):
                row = self.day(self.hr)
                validate("hr_manager", row)
                self.assertFalse(self.stored(row).attendance_validated)
                other = self.day(self.report)
                validate("manager_of_one", other)
                self.assertTrue(self.stored(other).attendance_validated)
                self.assertEqual(self.account(self.report)[0], 8 * HOUR)

    def test_the_own_overtime_needs_a_second_person(self):
        for name, approve in self.approvals().items():
            with self.subTest(name):
                row = self.day(self.hr)
                approve("hr_manager", row)
                self.assertFalse(self.stored(row).attendance_overtime_approve)
                other = self.day(self.report, attendance_validated=True)
                approve("manager_of_one", other)
                self.assertTrue(self.stored(other).attendance_overtime_approve)
                self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))

    def test_overtime_is_booked_once(self):
        for name, approve in self.approvals().items():
            with self.subTest(name):
                row = self.day(self.report, attendance_validated=True)
                approve("manager_of_one", row)
                approve("manager_of_one", row)
                self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))

    def test_a_waiting_request_is_decided_first(self):
        for name, decide in {**self.validations(), **self.approvals()}.items():
            with self.subTest(name):
                row = self.new_request(self.report)
                decide("manager_of_one", row)
                stored = self.stored(row)
                self.assertFalse(stored.attendance_validated)
                self.assertFalse(stored.attendance_overtime_approve)

    def test_a_superuser_decides_on_the_own_day_and_it_is_recorded(self):
        for kind in (self.validations(), self.approvals()):
            for name in ("page", "bulk"):
                with self.subTest(name):
                    row = self.day(self.superuser)
                    kind[name]("superuser", row)
                    stored = self.stored(row)
                    self.assertTrue(
                        stored.attendance_validated
                        or stored.attendance_overtime_approve
                    )
                    self.assertEqual(len(self.own_notes(row)), 1)

    def test_stale_copies_are_approved_once(self):
        from attendance.methods import decisions

        row = self.day(self.report, attendance_validated=True)
        copies = [self.stored(row) for _n in range(3)]
        decisions.approve_overtime(self.manager_user, copies[0])
        with self.assertRaises(decisions.Refused):
            decisions.approve_overtime(self.manager_user, copies[1])
        self.assertEqual(
            decisions.approve_overtimes(self.manager_user, [copies[2]]), []
        )
        self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))

    def test_the_payslip_page_can_use_the_same_decision(self):
        from attendance.methods import decisions

        row = self.day(self.hr)
        for action in ("validate", "approve_ot"):
            with self.subTest(action), self.assertRaises(decisions.Refused):
                decisions.decide_day(self.hr_user, row, action)
        other = decisions.decide_day(self.hr_user, self.day(self.report), "validate")
        self.assertTrue(other.attendance_validated)


class TypedInTests(TimeCase):
    """An attendance that somebody types in for oneself waits for a second person."""

    def data(self, person, **more):
        return {
            "employee_id": person.pk,
            "attendance_date": DAY.isoformat(),
            "attendance_clock_in_date": DAY.isoformat(),
            "attendance_clock_in": "09:00",
            "attendance_clock_out_date": DAY.isoformat(),
            "attendance_clock_out": "21:00",
            "attendance_worked_hour": "12:00",
            "minimum_hour": "08:00",
            "shift_id": self.shift.pk,
            "work_type_id": self.work_type.pk,
            "attendance_validated": "on",
            "attendance_overtime_approve": "on",
            **more,
        }

    def create_page(self, persona, person):
        return self.client_as(persona).post(
            reverse("attendance-create"), self.data(person), **self.HTMX
        )

    def create_api(self, persona, person):
        data = self.data(person)
        data.update(attendance_validated=True, attendance_overtime_approve=True)
        return self.api(persona).post(
            "/api/attendance/attendance/", data, format="json"
        )

    def change_page(self, persona, person):
        row = self.day(person, worked="08:00")
        return self.client_as(persona).post(
            reverse("attendance-update", args=[row.pk]), self.data(person), **self.HTMX
        )

    def change_api(self, persona, person):
        row = self.day(person, worked="08:00")
        data = self.data(person)
        data.update(attendance_validated=True, attendance_overtime_approve=True)
        return self.api(persona).put(
            f"/api/attendance/attendance/{row.pk}", data, format="json"
        )

    def row(self, person):
        return Attendance.objects.get(employee_id=person, attendance_date=DAY)

    def test_the_own_attendance_is_saved_open(self):
        for save in (
            self.create_page,
            self.create_api,
            self.change_page,
            self.change_api,
        ):
            with self.subTest(save.__name__):
                self.clear(self.hr)
                self.clear(self.report)
                save("hr_manager", self.hr)
                row = self.row(self.hr)
                self.assertEqual(row.attendance_worked_hour, "12:00")
                self.assertFalse(row.attendance_validated)
                self.assertFalse(row.attendance_overtime_approve)
                save("hr_manager", self.report)
                self.assertTrue(self.row(self.report).attendance_validated)

    def test_a_validated_own_attendance_opens_again_when_it_is_changed(self):
        row = self.day(self.hr, worked="08:00", attendance_validated=True)
        self.client_as("hr_manager").post(
            reverse("attendance-update", args=[row.pk]),
            self.data(self.hr),
            **self.HTMX,
        )
        self.assertFalse(self.stored(row).attendance_validated)

    def test_a_superuser_types_in_the_own_day_and_it_is_recorded(self):
        for save in (self.create_page, self.create_api):
            with self.subTest(save.__name__):
                self.clear(self.superuser)
                save("superuser", self.superuser)
                row = self.row(self.superuser)
                self.assertTrue(row.attendance_validated)
                self.assertEqual(len(self.own_notes(row)), 1)


class HourAccountTests(TimeCase):
    def data(self, person):
        return {
            "employee_id": person.pk,
            "month": "january",
            "year": "2026",
            "worked_hours": "200:00",
            "pending_hours": "00:00",
            "overtime": "50:00",
        }

    def accounts(self, person):
        return AttendanceOverTime.objects.filter(employee_id=person, year="2026")

    def create_page(self, person):
        self.client_as("hr_manager").post(
            reverse("attendance-overtime-create"), self.data(person), **self.HTMX
        )

    def create_api(self, person):
        self.api("hr_manager").post(
            "/api/attendance/attendance-hour-account/", self.data(person), format="json"
        )

    def test_nobody_types_in_the_own_hour_account(self):
        for create in (self.create_page, self.create_api):
            with self.subTest(create.__name__):
                AttendanceOverTime.objects.all().delete()
                create(self.hr)
                self.assertFalse(self.accounts(self.hr).exists())
                create(self.report)
                self.assertTrue(self.accounts(self.report).exists())

    def test_nobody_changes_the_own_hour_account(self):
        def page(row, person):
            self.client_as("hr_manager").post(
                reverse("attendance-overtime-update", args=[row.pk]),
                self.data(person),
                **self.HTMX,
            )

        def api(row, person):
            self.api("hr_manager").put(
                f"/api/attendance/attendance-hour-account/{row.pk}/",
                self.data(person),
                format="json",
            )

        for change in (page, api):
            for person, month in ((self.hr, "march"), (self.report, "january")):
                with self.subTest(change.__name__, person=str(person)):
                    AttendanceOverTime.objects.all().delete()
                    row = AttendanceOverTime(
                        employee_id=person, month="march", year="2026"
                    )
                    row.save()
                    change(row, person)
                    row.refresh_from_db()
                    self.assertEqual(row.month, month)


class SummaryTests(TimeCase):
    """The monthly summary: the status, the hours and the totals of days."""

    def days(self, person, **more):
        return {
            "employee_id": person.pk,
            "from_date": DAY.isoformat(),
            "to_date": DAY.isoformat(),
            "date": DAY.isoformat(),
            "dates": [DAY.isoformat()],
            **more,
        }

    def resolutions(self, person):
        return AttendanceConflictResolution.objects.filter(employee_id=person)

    def post(self, persona, name, data):
        return self.client_as(persona).post(reverse(SUMMARY + name), data, **self.HTMX)

    def test_the_own_day_is_not_regularised(self):
        for name in ("conflict-resolve", "conflict-bulk-resolve"):
            for persona, person, saved in (
                ("hr_manager", self.hr, 0),
                ("hr_manager", self.report, 1),
                ("superuser", self.superuser, 1),
            ):
                with self.subTest(name, persona=persona, person=str(person)):
                    self.resolutions(person).delete()
                    self.post(
                        persona, name, self.days(person, resolution="full_present")
                    )
                    self.assertEqual(self.resolutions(person).count(), saved)
        self.assertEqual(len(self.own_notes(self.superuser)), 2)

    def test_the_own_overtime_is_not_approved_here(self):
        for name in ("conflict-resolve", "conflict-bulk-resolve"):
            for person, approved in ((self.hr, False), (self.report, True)):
                with self.subTest(name, person=str(person)):
                    self.resolutions(person).delete()
                    row = self.day(person, attendance_validated=True)
                    self.post(
                        "hr_manager", name, self.days(person, resolution="approve_ot")
                    )
                    self.assertEqual(
                        self.stored(row).attendance_overtime_approve, approved
                    )
                    if approved:
                        self.assertEqual(self.account(person)[1], 4 * HOUR)

    def test_overtime_of_a_waiting_request_is_not_approved_here(self):
        for name in ("conflict-resolve", "conflict-bulk-resolve"):
            with self.subTest(name):
                row = self.new_request(self.report)
                self.post(
                    "hr_manager", name, self.days(self.report, resolution="approve_ot")
                )
                self.assertFalse(self.stored(row).attendance_overtime_approve)
                self.assertFalse(self.resolutions(self.report).exists())

    def test_taking_the_approval_back_takes_the_hours_back(self):
        row = self.day(self.report, attendance_validated=True)
        data = self.days(self.report, resolution="approve_ot")
        self.post("hr_manager", "conflict-resolve", data)
        self.assertEqual(self.account(self.report)[1], 4 * HOUR)
        self.post("hr_manager", "conflict-resolve", {**data, "resolution": "clear"})
        self.assertFalse(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.account(self.report), (8 * HOUR, 0))

    def test_a_selection_leaves_the_own_days_out(self):
        data = {
            "employee_ids": [self.hr.pk, self.report.pk],
            "from_date": DAY.isoformat(),
            "to_date": DAY.isoformat(),
            "resolution": "full_present",
        }
        answer = self.post("hr_manager", "bulk-override", data)
        self.assertEqual(answer.json()["count"], 1)
        self.assertFalse(self.resolutions(self.hr).exists())
        self.assertTrue(self.resolutions(self.report).exists())
        only_own = self.post(
            "hr_manager", "bulk-override", {**data, "employee_ids": [self.hr.pk]}
        )
        self.assertEqual(only_own.status_code, 403)

    def test_an_undo_leaves_the_own_days_out(self):
        rows = [
            AttendanceConflictResolution.objects.create(
                employee_id=person, date=DAY, resolution="absent"
            )
            for person in (self.hr, self.report)
        ]
        AttendanceConflictResolution.objects.update(created_by=self.hr_user)
        self.post("hr_manager", "undo-bulk", {"pks": [row.pk for row in rows]})
        self.assertTrue(self.resolutions(self.hr).exists())
        self.assertFalse(self.resolutions(self.report).exists())

    def test_the_own_hours_are_not_typed_over(self):
        for person, hours in ((self.hr, "08:00"), (self.report, "12:00")):
            with self.subTest(str(person)):
                row = self.day(person, worked="08:00", attendance_validated=True)
                self.post(
                    "hr_manager",
                    "daily-hours-edit",
                    self.days(person, hours="12:00"),
                )
                self.assertEqual(self.stored(row).attendance_worked_hour, hours)
                self.assertEqual(
                    AttendanceDailyHours.objects.filter(employee_id=person).exists(),
                    hours == "12:00",
                )

    def test_the_own_month_is_not_stated_by_a_sheet(self):
        first = datetime.date(2026, 4, 1)
        last = datetime.date(2026, 4, 30)
        for person, saved in ((self.hr, False), (self.report, True)):
            with self.subTest(str(person)):
                type(person).objects.filter(pk=person.pk).update(badge_id="B3T")
                sheet = io.BytesIO()
                pd.DataFrame(
                    [["B3T", 30, 0, 0, 0]],
                    columns=[
                        "Badge ID",
                        "Present",
                        "Paid Leave",
                        "Unpaid Leave",
                        "Absent",
                    ],
                ).to_excel(sheet, index=False)
                sheet.seek(0)
                sheet.name = "summary.xlsx"
                data = {
                    "from_date": first.isoformat(),
                    "to_date": last.isoformat(),
                    "regularisation_file": sheet,
                }
                self.client_as("hr_manager").post(
                    reverse("attendance-regularisation-import"), data
                )
                type(person).objects.filter(pk=person.pk).update(badge_id=None)
                self.assertEqual(
                    AttendanceSummaryOverride.objects.filter(
                        employee_id=person
                    ).exists(),
                    saved,
                )

    def test_the_own_days_are_not_changed_by_a_sheet(self):
        client = self.client_as("hr_manager")
        for person in (self.hr, self.report):
            self.day(person, worked="08:00", attendance_validated=True)
        got = client.get(
            reverse("attendance-daywise-template"),
            {
                "from_date": DAY.isoformat(),
                "to_date": DAY.isoformat(),
                "employee_ids": [self.hr.pk, self.report.pk],
            },
            HTTP_REFERER="http://testserver/attendance/monthly-summary/",
        )
        book = load_workbook(io.BytesIO(got.content))
        sheet = book["Day-Wise"]
        changed = 0
        for line in range(3, sheet.max_row + 1):
            if sheet.cell(line, 1).value in (self.hr.pk, self.report.pk):
                sheet.cell(line, 4).value = "A"
                changed += 1
        self.assertEqual(changed, 2)
        file = io.BytesIO()
        book.save(file)
        file.seek(0)
        file.name = "days.xlsx"
        client.post(reverse("attendance-daywise-import"), {"regularisation_file": file})
        self.assertFalse(self.resolutions(self.hr).exists())
        self.assertTrue(self.resolutions(self.report).exists())


class ButtonTests(TimeCase):
    def test_the_button_is_not_on_the_own_day(self):
        for persona, person, shown in (
            ("hr_manager", self.hr, False),
            ("hr_manager", self.report, True),
            ("superuser", self.superuser, True),
        ):
            with self.subTest(persona, person=str(person)):
                row = self.day(person)
                page = self.client_as(persona).get(
                    reverse("validate-attendance-tab"), **self.HTMX
                )
                self.assertEqual(page.status_code, 200)
                html = page.content.decode()
                self.assertIn(reverse("attendance-update", args=[row.pk]), html)
                # the button opens the punches of the day, where it is validated
                self.assertEqual(
                    reverse("attendance-regularize", args=[row.pk]) in html, shown
                )
