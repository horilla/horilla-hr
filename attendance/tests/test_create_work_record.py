"""Tests for the daily work-record job and Employee.get_shift_schedule following the roster."""

from datetime import date, time

from django.test import TestCase

from attendance.models import WorkRecords
from attendance.scheduler import create_work_record
from base.models import Holidays
from base.tests.test_shift_resolver import make_row, make_shift
from horilla.testkit import make_company, make_employee

EVERY_DAY = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


class CreateWorkRecordTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Work Record Co")
        cls.shift = make_shift("Every Day", EVERY_DAY)
        cls.other_shift = make_shift(
            "Other", EVERY_DAY, start=time(14, 0), end=time(22, 0)
        )
        cls.employee = make_employee(
            company=cls.company, email="wr1@test.horilla", shift=cls.shift
        )
        cls.unshifted = make_employee(company=cls.company, email="wr2@test.horilla")
        cls.today = date.today()

    def records(self, employee):
        return WorkRecords.objects.filter(employee_id=employee, date=self.today)

    def test_a_working_employee_gets_a_record_with_the_default_shift(self):
        create_work_record()
        record = self.records(self.employee).get()
        self.assertEqual(record.shift_id, self.shift)
        self.assertEqual(record.work_record_type, "DFT")

    def test_an_employee_without_a_shift_gets_no_record(self):
        create_work_record()
        self.assertFalse(self.records(self.unshifted).exists())

    def test_a_roster_off_day_gets_no_record(self):
        make_row(self.employee, self.today, is_off=True)
        create_work_record()
        self.assertFalse(self.records(self.employee).exists())

    def test_a_holiday_gets_no_record(self):
        Holidays.objects.create(
            name="Record Holiday", start_date=self.today, end_date=self.today
        )
        create_work_record()
        self.assertFalse(self.records(self.employee).exists())

    def test_a_roster_row_decides_the_shift_of_the_record(self):
        make_row(self.employee, self.today, self.other_shift)
        create_work_record()
        self.assertEqual(self.records(self.employee).get().shift_id, self.other_shift)

    def test_running_twice_does_not_duplicate_the_record(self):
        create_work_record()
        create_work_record()
        self.assertEqual(self.records(self.employee).count(), 1)

    def test_get_shift_schedule_follows_the_roster(self):
        self.assertEqual(self.employee.get_shift_schedule().shift, self.shift)
        make_row(self.employee, self.today, is_off=True)
        self.assertIsNone(self.employee.get_shift_schedule())
        self.assertIsNone(self.unshifted.get_shift_schedule())
