"""Device punches are written in bulk, a double tap counts once, and the employees that got new punches are paired together."""

from datetime import time, timedelta

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from attendance.methods.punch_pairing import compute_activity, pair_batch
from attendance.models import Attendance, AttendanceActivity, PunchLog
from attendance.tests.test_shift_window import EVERY_DAY, MON, at, freeze
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee

IN, OUT = PunchLog.IN, PunchLog.OUT


class RecordBatchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Batch Co")
        cls.employee = make_employee(
            company=cls.company,
            email="b1@test.horilla",
            shift=make_shift("Day", EVERY_DAY),
        )

    def entry(self, hour, minute=0, second=0, code=IN, place=None):
        return (self.employee.pk, at(MON, hour, minute, second), code, None, place)

    def test_many_punches_are_written_with_a_fixed_number_of_queries(self):
        entries = [
            self.entry(9 + i // 2, 0, 0, IN if i % 2 == 0 else OUT) for i in range(20)
        ]
        with CaptureQueriesContext(connection) as queries:
            written = PunchLog.record_batch(entries)
        self.assertEqual(len(written), 20)
        self.assertLessEqual(len(queries), 3)

    def test_a_punch_already_held_is_skipped_so_a_fetch_can_repeat(self):
        self.assertEqual(len(PunchLog.record_batch([self.entry(9)])), 1)
        self.assertEqual(PunchLog.record_batch([self.entry(9)]), [])
        self.assertEqual(PunchLog.objects.count(), 1)

    def test_a_second_tap_within_a_minute_is_the_same_punch(self):
        written = PunchLog.record_batch(
            [
                self.entry(9, 0, 0),
                self.entry(9, 0, 2),
                self.entry(9, 0, 59),
                self.entry(9, 1, 1),
            ]
        )
        self.assertEqual(
            [p.punch_time for p in written], [at(MON, 9, 0, 0), at(MON, 9, 1, 1)]
        )

    def test_the_other_direction_is_never_a_repeat(self):
        written = PunchLog.record_batch(
            [self.entry(9, 0, 0, IN), self.entry(9, 0, 5, OUT)]
        )
        self.assertEqual([p.punch_code for p in written], [IN, OUT])

    def test_a_tap_next_to_a_punch_already_stored_is_a_repeat(self):
        PunchLog.record(self.employee, at(MON, 9, 0, 0), IN, source="web")
        self.assertEqual(PunchLog.record_batch([self.entry(9, 0, 10)]), [])

    def test_the_device_and_place_are_kept(self):
        place = {"location": "Main Gate", "latitude": 1.5, "longitude": 2.5}
        PunchLog.record_batch([self.entry(9, place=place)])
        punch = PunchLog.objects.get()
        self.assertEqual(
            (punch.source, punch.location, punch.latitude, punch.longitude),
            ("biometric", "Main Gate", 1.5, 2.5),
        )


class PairBatchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Pair Batch Co")
        cls.shift = make_shift("Day", EVERY_DAY)
        cls.people = [
            make_employee(
                company=cls.company, email=f"pb{i}@test.horilla", shift=cls.shift
            )
            for i in range(3)
        ]

    def setUp(self):
        freeze(self, at(MON + timedelta(days=1), 12))

    def write(self, rows):
        """rows: (employee, hour, minute, code); returns the earliest new punch of each employee."""
        entries = [(e.pk, at(MON, h, m), code, None, None) for e, h, m, code in rows]
        earliest = {}
        for punch in PunchLog.record_batch(entries):
            earliest[punch.employee_id_id] = min(
                punch.punch_time, earliest.get(punch.employee_id_id, punch.punch_time)
            )
        return earliest

    def snapshot(self):
        return sorted(PunchLog.objects.values_list("pk", "pair_status", "activity_id"))

    def test_every_employee_is_paired_and_gets_an_attendance(self):
        a, b, c = self.people
        since = self.write(
            [
                (a, 9, 0, IN),
                (a, 17, 0, OUT),
                (b, 9, 30, IN),
                (b, 18, 0, OUT),
                (c, 10, 0, IN),
            ]
        )
        pair_batch(since)
        self.assertEqual(
            PunchLog.objects.filter(employee_id=a)
            .values_list("pair_status", flat=True)
            .distinct()
            .get(),
            "paired",
        )
        self.assertEqual(
            PunchLog.objects.get(employee_id=c).pair_status, "conflict"
        )  # its window is over, no check out came
        self.assertEqual(Attendance.objects.count(), 3)
        first = Attendance.objects.get(employee_id=a)
        self.assertEqual(
            (
                first.attendance_clock_in,
                first.attendance_clock_out,
                first.attendance_worked_hour,
            ),
            (time(9, 0), time(17, 0), "08:00"),
        )
        self.assertFalse(Attendance.objects.get(employee_id=c).attendance_validated)

    def test_pairing_the_new_punches_is_the_same_as_computing_everything(self):
        a, b, _c = self.people
        pair_batch(self.write([(a, 9, 0, IN), (a, 12, 0, OUT), (b, 9, 0, IN)]))
        pair_batch(self.write([(a, 13, 0, IN), (a, 17, 30, OUT), (b, 17, 0, OUT)]))
        batch = self.snapshot()
        activities = AttendanceActivity.objects.count()
        compute_activity([e.pk for e in self.people])
        self.assertEqual(self.snapshot(), batch)
        self.assertEqual(AttendanceActivity.objects.count(), activities)
        self.assertEqual(
            Attendance.objects.get(employee_id=a).attendance_worked_hour, "07:30"
        )

    def test_an_employee_back_from_a_long_absence_does_not_widen_the_read_for_the_others(
        self,
    ):
        a, b, _c = self.people
        old = at(MON - timedelta(days=90), 9)
        PunchLog.record_batch([(b.pk, old, IN, None, None)])
        PunchLog.record_batch([(b.pk, old + timedelta(hours=8), OUT, None, None)])
        pair_batch({b.pk: old})
        since = self.write(
            [(a, 9, 0, IN), (a, 17, 0, OUT), (b, 9, 0, IN), (b, 17, 0, OUT)]
        )
        pair_batch(since)
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {"paired"}
        )

    def test_it_never_raises_and_returns_nothing_for_an_employee_without_work_information(
        self,
    ):
        from employee.models import EmployeeWorkInformation

        bare = make_employee(company=self.company, email="nowork@test.horilla")
        EmployeeWorkInformation.objects.filter(employee_id=bare).delete()
        PunchLog.record_batch([(bare.pk, at(MON, 9), IN, None, None)])
        counts = pair_batch({bare.pk: at(MON, 9)})
        self.assertEqual(sum(counts.values()), 0)


class ArchivedPunchTests(TestCase):
    """A punch removed by hand is archived, so fetching the device again does not bring it back."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Archive Co")
        cls.employee = make_employee(
            company=cls.company,
            email="arch@test.horilla",
            shift=make_shift("Day", EVERY_DAY),
        )

    def entry(self, hour, minute=0, code=IN):
        return (self.employee.pk, at(MON, hour, minute), code, None, None)

    def test_an_archived_punch_is_hidden_but_kept(self):
        punch = PunchLog.record(self.employee, at(MON, 9), IN, source="biometric")
        punch.archive()
        self.assertFalse(PunchLog.objects.filter(pk=punch.pk).exists())
        self.assertTrue(PunchLog.with_archived.get(pk=punch.pk).is_archived)

    def test_a_batch_fetch_does_not_add_an_archived_punch_again(self):
        PunchLog.record_batch([self.entry(9), self.entry(17, code=OUT)])
        PunchLog.objects.get(punch_code=IN).archive()
        self.assertEqual(
            PunchLog.record_batch([self.entry(9), self.entry(17, code=OUT)]), []
        )
        self.assertEqual(PunchLog.objects.count(), 1)

    def test_a_single_fetch_does_not_add_an_archived_punch_again(self):
        PunchLog.record(self.employee, at(MON, 9), IN, source="biometric").archive()
        PunchLog.record(self.employee, at(MON, 9), IN, source="biometric")
        self.assertEqual(PunchLog.objects.count(), 0)
        self.assertEqual(PunchLog.with_archived.count(), 1)

    def test_an_archived_punch_leaves_pairing_and_a_new_punch_next_to_it_is_still_stored(
        self,
    ):
        PunchLog.record_batch([self.entry(9)])
        PunchLog.objects.get().archive()
        self.assertEqual(
            len(PunchLog.record_batch([self.entry(9, 0, IN), self.entry(17, 0, OUT)])),
            1,
        )
        self.assertEqual(compute_activity([self.employee.pk])["paired"], 0)

    def test_restoring_brings_the_punch_back_into_pairing(self):
        PunchLog.record_batch([self.entry(9), self.entry(17, code=OUT)])
        stray = PunchLog.objects.get(punch_code=IN)
        stray.archive()
        stray.restore()
        freeze(self, at(MON, 20))
        self.assertEqual(compute_activity([self.employee.pk])["paired"], 2)

    def test_archiving_many_takes_them_out_of_their_activity(self):
        PunchLog.record_batch([self.entry(9), self.entry(17, code=OUT)])
        freeze(self, at(MON, 20))
        compute_activity([self.employee.pk])
        self.assertEqual(PunchLog.archive_many(PunchLog.objects.all()), 2)
        self.assertFalse(PunchLog.objects.exists())
        self.assertEqual(
            set(PunchLog.with_archived.values_list("activity", "pair_status")),
            {(None, "")},
        )
