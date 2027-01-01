"""A device that does not say in or out: the punch before decides, inside one shift window."""

from datetime import timedelta

from django.test import TestCase

from attendance.methods.punch_pairing import pair_employee
from attendance.models import AttendanceActivity, PunchLog
from attendance.tests.test_shift_window import EVERY_DAY, MON, at, freeze
from base.tests.test_shift_resolver import make_shift
from biometric.models import BiometricDevices
from biometric.punches import is_checked_in, save_punch
from horilla.testkit import make_company, make_employee

TUE, WED = MON + timedelta(days=1), MON + timedelta(days=2)
IN, OUT = PunchLog.IN, PunchLog.OUT


class UnknownDirectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("No Direction Co")
        cls.door = BiometricDevices.objects.create(
            name="Door", machine_type="dahua", company_id=cls.company
        )
        cls.worker = cls.person("Day", 9, 18)
        cls.guard = cls.person("Night", 22, 6)
        cls.free = make_employee(company=cls.company, email="free@test.horilla")

    @classmethod
    def person(cls, name, start, end):
        from datetime import time

        shift = make_shift(name, EVERY_DAY, time(start), time(end))
        return make_employee(
            company=cls.company, email=f"{name}@test.horilla", shift=shift
        )

    def setUp(self):
        freeze(self, at(WED, 23))

    def tap(self, employee, *moments):
        for when in moments:
            self.assertTrue(
                save_punch(
                    self.door,
                    employee,
                    when,
                    check_in=not is_checked_in(employee, when),
                )
            )

    def codes(self, employee):
        return list(
            PunchLog.objects.filter(employee_id=employee)
            .order_by("punch_time")
            .values_list("punch_code", flat=True)
        )

    def test_the_punches_of_a_day_take_turns(self):
        self.tap(self.worker, at(MON, 9), at(MON, 13), at(MON, 14), at(MON, 18))
        self.assertEqual(self.codes(self.worker), [IN, OUT, IN, OUT])

    def test_a_forgotten_check_out_stays_on_its_own_day(self):
        self.tap(self.worker, at(MON, 9), at(MON, 13), at(MON, 14))
        self.tap(self.worker, at(TUE, 9), at(TUE, 18), at(WED, 9), at(WED, 18))
        self.assertEqual(self.codes(self.worker), [IN, OUT, IN, IN, OUT, IN, OUT])

    def test_a_forgotten_check_in_stays_on_its_own_day(self):
        self.tap(self.worker, at(MON, 13), at(MON, 14), at(MON, 18))
        self.tap(self.worker, at(TUE, 9), at(TUE, 18))
        self.assertEqual(self.codes(self.worker), [IN, OUT, IN, IN, OUT])

    def test_a_night_shift_checks_out_in_the_morning(self):
        self.tap(self.guard, at(MON, 22), at(TUE, 6), at(TUE, 22), at(WED, 22))
        self.assertEqual(self.codes(self.guard), [IN, OUT, IN, IN])

    def test_late_work_is_still_the_same_day(self):
        self.tap(self.worker, at(MON, 14), at(TUE, 1))
        self.assertEqual(self.codes(self.worker), [IN, OUT])

    def test_without_a_shift_the_day_ends_at_midnight(self):
        self.tap(self.free, at(MON, 9), at(MON, 14), at(MON, 15), at(TUE, 9))
        self.assertEqual(self.codes(self.free), [IN, OUT, IN, IN])

    def test_reading_the_same_punches_again_adds_nothing(self):
        moments = (at(MON, 9), at(MON, 13), at(MON, 14), at(TUE, 9), at(TUE, 18))
        self.tap(self.worker, *moments)
        before = self.codes(self.worker)
        self.tap(self.worker, *moments)
        self.tap(self.worker, moments[0])
        self.assertEqual(self.codes(self.worker), before)

    def test_a_second_tap_within_a_minute_is_one_punch(self):
        self.tap(self.worker, at(MON, 9), at(MON, 9, 0, 20), at(MON, 18))
        self.assertEqual(self.codes(self.worker), [IN, OUT])

    def test_an_open_check_in_from_before_the_punch_logs(self):
        for employee, day, checked_in in (
            (self.worker, MON, True),
            (self.guard, MON - timedelta(days=9), False),
        ):
            AttendanceActivity.objects.create(
                employee_id=employee,
                attendance_date=day,
                clock_in_date=day,
                clock_in=at(day, 9).time(),
            )
            self.assertEqual(is_checked_in(employee, at(MON, 18)), checked_in)

    def test_only_the_day_of_the_missed_check_out_needs_a_person(self):
        self.tap(self.worker, at(MON, 9), at(MON, 13), at(MON, 14))
        self.tap(self.worker, at(TUE, 9), at(TUE, 17), at(WED, 9), at(WED, 17))
        pair_employee(self.worker, attendance=True)
        days = self.worker.employee_attendances.order_by("attendance_date")
        self.assertEqual(
            [day.attendance_validated for day in days], [False, True, True]
        )
