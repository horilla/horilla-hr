"""Tests for roster publish, bulk publish, import and the import template."""

import io
from datetime import date, time, timedelta

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from base.models import (
    Department,
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    Holidays,
    Roster,
)
from horilla.testkit import make_company, make_employee, make_user

HX = {"HTTP_HX_REQUEST": "true"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


def next_monday():
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7) + timedelta(days=7)


def make_shift(name, days, start=time(9, 0), end=time(18, 0), minimum="08:00"):
    shift = EmployeeShift.objects.create(employee_shift=name)
    for day_name in days:
        day, _created = EmployeeShiftDay.objects.get_or_create(day=day_name)
        EmployeeShiftSchedule.objects.create(
            day=day,
            shift_id=shift,
            start_time=start,
            end_time=end,
            minimum_working_hour=minimum,
        )
    return shift


def make_sheet(rows, dates):
    """An import sheet: rows is a list of (employee id, [cell values per date])."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.cell(1, 1, "Employee")
    sheet.cell(1, 2, "Record ID")
    for offset, day in enumerate(dates, start=3):
        sheet.cell(1, offset, day)
    for row_index, (employee_id, cells) in enumerate(rows, start=2):
        sheet.cell(row_index, 1, "name")
        sheet.cell(row_index, 2, employee_id)
        for offset, value in enumerate(cells, start=3):
            sheet.cell(row_index, offset, value)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return SimpleUploadedFile(
        "roster.xlsx",
        buffer.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class RosterPublishFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Publish Co")
        cls.department = Department.objects.create(department="Ops")
        cls.day_shift = make_shift("Day", WEEKDAYS)
        cls.weekend_shift = make_shift(
            "Weekend", ("saturday",), time(10, 0), time(14, 0), "04:00"
        )
        cls.user = make_user("planner2", is_superuser=True)
        cls.planner = make_employee(
            company=cls.company, email="planner2@test.horilla", user=cls.user
        )
        cls.alice = make_employee(
            company=cls.company,
            email="alice2@test.horilla",
            first_name="Alice",
            shift=cls.day_shift,
            department=cls.department,
        )
        cls.nodept = make_employee(
            company=cls.company,
            email="nodept@test.horilla",
            first_name="Nodept",
            shift=cls.day_shift,
        )
        cls.monday = next_monday()
        cls.yesterday = date.today() - timedelta(days=1)

    def setUp(self):
        self.client.force_login(self.user)

    def draft(self, employee, day, shift=None, **extra):
        return Roster.objects.create(
            employee=employee,
            date=day,
            shift=shift or self.day_shift,
            department=extra.pop("department", employee.get_department()),
            is_published=False,
            **extra,
        )


class PublishTests(RosterPublishFixture):
    def publish(self, **data):
        return self.client.post(reverse("roster-publish"), data)

    def test_department_publish_skips_past_dates(self):
        past = self.draft(self.alice, self.yesterday)
        future = self.draft(self.alice, self.monday)
        self.publish(
            from_date=self.yesterday.isoformat(),
            to_date=(self.monday + timedelta(days=6)).isoformat(),
        )
        past.refresh_from_db()
        future.refresh_from_db()
        self.assertFalse(past.is_published)
        self.assertTrue(future.is_published)

    def test_range_wholly_in_the_past_publishes_nothing(self):
        past = self.draft(self.alice, self.yesterday)
        self.publish(
            from_date=(self.yesterday - timedelta(days=3)).isoformat(),
            to_date=self.yesterday.isoformat(),
        )
        past.refresh_from_db()
        self.assertFalse(past.is_published)

    def test_department_publish_leaves_no_department_rows_alone(self):
        row = self.draft(self.nodept, self.monday, department=None)
        self.publish(from_date=self.monday.isoformat())
        row.refresh_from_db()
        self.assertFalse(row.is_published)

    def test_employee_publish_includes_no_department_employee(self):
        row = self.draft(self.nodept, self.monday, department=None)
        self.client.post(
            reverse("roster-employees-publish"),
            {"employee_ids": [self.nodept.pk], "from_date": self.monday.isoformat()},
        )
        row.refresh_from_db()
        self.assertTrue(row.is_published)

    def test_employee_publish_skips_past_dates(self):
        past = self.draft(self.alice, self.yesterday)
        future = self.draft(self.alice, self.monday)
        self.client.post(
            reverse("roster-employees-publish"),
            {
                "employee_ids": [self.alice.pk],
                "from_date": self.yesterday.isoformat(),
                "to_date": (self.monday + timedelta(days=6)).isoformat(),
            },
        )
        past.refresh_from_db()
        future.refresh_from_db()
        self.assertFalse(past.is_published)
        self.assertTrue(future.is_published)


class ImportTests(RosterPublishFixture):
    def run_import(self, rows, dates):
        return self.client.post(
            reverse("roster-import"), {"file": make_sheet(rows, dates)}, **HX
        )

    def test_future_cell_creates_a_draft_manual_row(self):
        response = self.run_import([(self.alice.pk, ["Day"])], [self.monday])
        row = Roster.objects.get(employee=self.alice, date=self.monday)
        self.assertEqual(row.shift, self.day_shift)
        self.assertEqual(row.source, "manual")
        self.assertFalse(row.is_published)
        self.assertEqual(response.context["created"], 1)

    def test_employee_without_department_is_imported(self):
        self.run_import([(self.nodept.pk, ["Day"])], [self.monday])
        row = Roster.objects.get(employee=self.nodept, date=self.monday)
        self.assertIsNone(row.department)

    def test_past_cell_is_skipped_and_counted(self):
        response = self.run_import(
            [(self.alice.pk, ["Day", "Day"])], [self.yesterday, self.monday]
        )
        self.assertFalse(Roster.objects.filter(date=self.yesterday).exists())
        self.assertTrue(Roster.objects.filter(date=self.monday).exists())
        self.assertEqual(response.context["past_skipped"], 1)

    def test_shift_without_schedule_that_weekday_is_an_error(self):
        response = self.run_import([(self.alice.pk, ["Weekend"])], [self.monday])
        self.assertFalse(Roster.objects.exists())
        self.assertEqual(len(response.context["errors"]), 1)

    def test_off_on_a_holiday_creates_no_row(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        self.run_import([(self.alice.pk, ["OFF"])], [self.monday])
        self.assertFalse(Roster.objects.exists())

    def test_off_on_a_normal_day_creates_a_row(self):
        self.run_import([(self.alice.pk, ["OFF"])], [self.monday])
        self.assertTrue(Roster.objects.get(employee=self.alice).is_off)

    def test_working_cell_on_a_holiday_is_imported(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        self.run_import([(self.alice.pk, ["Day"])], [self.monday])
        self.assertTrue(Roster.objects.filter(employee=self.alice).exists())

    def test_changing_a_published_row_unpublishes_it(self):
        row = Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
            source="request",
            start_time=time(7, 0),
            end_time=time(12, 0),
            minimum_working_hour="05:00",
        )
        self.run_import([(self.alice.pk, ["OFF"])], [self.monday])
        row.refresh_from_db()
        self.assertTrue(row.is_off)
        self.assertFalse(row.is_published)
        self.assertEqual(row.source, "manual")
        self.assertIsNone(row.start_time)
        self.assertIsNone(row.minimum_working_hour)

    def test_same_value_keeps_a_row_published(self):
        row = Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
        )
        self.run_import([(self.alice.pk, ["Day"])], [self.monday])
        row.refresh_from_db()
        self.assertTrue(row.is_published)


class TemplateDownloadTests(RosterPublishFixture):
    def download(self, **params):
        response = self.client.get(reverse("roster-template-download"), params)
        return openpyxl.load_workbook(io.BytesIO(response.content))["Roster"]

    def test_first_column_is_never_before_today(self):
        sheet = self.download(start_date=self.yesterday.isoformat())
        first = sheet.cell(1, 3).value
        self.assertGreaterEqual(first.date(), date.today())

    def test_holiday_cell_is_prefilled_off_with_a_comment(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        sheet = self.download(
            start_date=self.monday.isoformat(), end_date=self.monday.isoformat()
        )
        values = {
            sheet.cell(row, 2).value: sheet.cell(row, 3)
            for row in range(2, sheet.max_row + 1)
            if sheet.cell(row, 2).value
        }
        cell = values[self.alice.pk]
        self.assertEqual(cell.value, "OFF")
        self.assertIn("Founders", cell.comment.text)

    def test_ordinary_day_is_left_blank(self):
        sheet = self.download(
            start_date=self.monday.isoformat(), end_date=self.monday.isoformat()
        )
        values = {
            sheet.cell(row, 2).value: sheet.cell(row, 3).value
            for row in range(2, sheet.max_row + 1)
            if sheet.cell(row, 2).value
        }
        self.assertIsNone(values[self.alice.pk])
