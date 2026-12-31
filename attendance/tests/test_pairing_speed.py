"""A live punch and a big Compute Activity stay fast: bounded queries, whatever the history holds."""

from datetime import date, datetime, time, timedelta
from time import perf_counter

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from attendance.methods.punch_pairing import compute_activity, pair_live
from attendance.models import AttendanceActivity, PunchLog
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee

START = date(2026, 1, 5)
EVERY_DAY = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def at(day, hour, minute=0):
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


class PairingSpeedTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Speed Co")
        cls.shift = make_shift("Day", EVERY_DAY)
        cls.employees = [
            make_employee(
                company=cls.company, email=f"s{i}@test.horilla", shift=cls.shift
            )
            for i in range(20)
        ]
        rows = []
        for employee in cls.employees:
            for offset in range(120):
                day = START + timedelta(days=offset)
                rows.append(
                    PunchLog(
                        employee_id=employee,
                        punch_time=at(day, 9),
                        punch_code=PunchLog.IN,
                        source="web",
                    )
                )
                rows.append(
                    PunchLog(
                        employee_id=employee,
                        punch_time=at(day, 17),
                        punch_code=PunchLog.OUT,
                        source="web",
                    )
                )
        PunchLog.objects.bulk_create(rows)

    def test_a_big_run_is_a_handful_of_queries(self):
        started = perf_counter()
        with CaptureQueriesContext(connection) as context:
            compute_activity([e.pk for e in self.employees])
        print(
            f"\ncompute 20 employees x 120 days: {len(context)} queries, {perf_counter() - started:.2f}s"
        )
        self.assertEqual(AttendanceActivity.objects.count(), 20 * 120)
        self.assertLess(len(context), 40)

    def test_a_live_punch_ignores_the_length_of_the_history(self):
        compute_activity([e.pk for e in self.employees])
        employee = self.employees[0]
        punch = PunchLog.record(
            employee, at(START + timedelta(days=200), 9), PunchLog.IN, source="web"
        )
        started = perf_counter()
        with CaptureQueriesContext(connection) as context:
            pair_live(employee, punch.punch_time)
        print(
            f"\nlive punch over 240 punches of history: {len(context)} queries, {perf_counter() - started:.3f}s"
        )
        self.assertLess(len(context), 70)
