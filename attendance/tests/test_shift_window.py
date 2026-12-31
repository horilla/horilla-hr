"""The shift window decides the attendance day of a punch; live pairing and the bulk engine build on it."""

from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from attendance.methods.punch_pairing import (
    compute_activity,
    pair_batch,
    pair_employee,
    pair_live,
)
from attendance.methods.shift_window import attendance_day, windows_from_spans
from attendance.models import Attendance, AttendanceActivity, PunchLog
from base.tests.test_shift_resolver import make_shift
from horilla.testkit import make_company, make_employee

MON = date(2026, 11, 2)
EVERY_DAY = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
WEEKDAYS = EVERY_DAY[:5]


def at(day, hour, minute=0, second=0):
    """A wall-clock moment of a date, made aware."""
    return timezone.make_aware(datetime.combine(day, time(hour, minute, second)))


def freeze(case, moment):
    """Make the pairing engine read the time as ``moment``, so a trailing check in is open or missed as the test needs."""
    patcher = patch("attendance.methods.punch_pairing._now", return_value=moment)
    patcher.start()
    case.addCleanup(patcher.stop)


def naive(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute))


class WindowCutTests(TestCase):
    """windows_from_spans: where one shift's window ends and the next begins."""

    def test_two_shifts_split_their_gap_in_the_middle(self):
        spans = [
            (MON, naive(MON, 16), naive(MON + timedelta(days=1), 0, 30)),
            (
                MON + timedelta(days=1),
                naive(MON + timedelta(days=1), 11, 30),
                naive(MON + timedelta(days=1), 20),
            ),
        ]
        first, second = windows_from_spans(spans)
        self.assertEqual(first[1], second[0])
        self.assertEqual(
            first[1], naive(MON + timedelta(days=1), 6)
        )  # between 00:30 and 11:30

    def test_a_touching_or_overlapping_pair_splits_at_the_later_start(self):
        a = (MON, naive(MON, 6), naive(MON, 14))
        b = (MON, naive(MON, 14), naive(MON, 22))
        first, second = windows_from_spans([a, b])
        self.assertEqual((first[1], second[0]), (naive(MON, 14), naive(MON, 14)))

    def test_a_long_gap_gives_each_side_a_limited_reach(self):
        friday, monday = date(2026, 11, 6), date(2026, 11, 9)
        first, second = windows_from_spans(
            [
                (friday, naive(friday, 9), naive(friday, 18)),
                (monday, naive(monday, 9), naive(monday, 18)),
            ]
        )
        self.assertEqual(first[1], naive(friday + timedelta(days=1), 6))
        self.assertEqual(second[0], naive(monday - timedelta(days=1), 21))


class AttendanceDayTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Window Co")
        cls.day = make_shift("Day", WEEKDAYS)
        cls.night = make_shift("Night", EVERY_DAY, time(22, 0), time(6, 0))
        cls.day_worker = make_employee(
            company=cls.company, email="w1@test.horilla", shift=cls.day
        )
        cls.night_worker = make_employee(
            company=cls.company, email="w2@test.horilla", shift=cls.night
        )
        cls.unshifted = make_employee(company=cls.company, email="w3@test.horilla")

    def day_of(self, employee, day, hour, minute=0):
        return attendance_day(employee, at(day, hour, minute))

    def test_without_a_shift_the_window_is_the_calendar_day(self):
        self.assertEqual(self.day_of(self.unshifted, MON, 23, 59), MON)
        self.assertEqual(
            self.day_of(self.unshifted, MON + timedelta(days=1), 0, 1),
            MON + timedelta(days=1),
        )

    def test_a_day_shift_hands_over_in_the_middle_of_the_night(self):
        tue = MON + timedelta(
            days=1
        )  # Monday ends 18:00 and Tuesday starts 09:00: the middle is 13:30 less a day
        self.assertEqual(self.day_of(self.day_worker, tue, 1, 0), MON)
        self.assertEqual(self.day_of(self.day_worker, tue, 2, 0), tue)

    def test_a_night_shift_keeps_its_morning_and_hands_over_in_the_afternoon(self):
        tue = MON + timedelta(days=1)
        self.assertEqual(self.day_of(self.night_worker, tue, 3, 0), MON)
        self.assertEqual(self.day_of(self.night_worker, tue, 13, 59), MON)
        self.assertEqual(self.day_of(self.night_worker, tue, 14, 0), tue)

    def test_a_week_off_keeps_the_calendar_date_beyond_the_reach(self):
        sat = date(2026, 11, 7)
        self.assertEqual(self.day_of(self.day_worker, sat, 12), sat)
        self.assertEqual(
            self.day_of(self.day_worker, sat, 3), date(2026, 11, 6)
        )  # still Friday's, within 12 hours


class PairingByWindowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Pairing Co")
        cls.night = make_shift("Night", EVERY_DAY, time(22, 0), time(6, 0))
        cls.employee = make_employee(
            company=cls.company, email="p1@test.horilla", shift=cls.night
        )

    def punch(self, day, hour, minute, code):
        return PunchLog.record(self.employee, at(day, hour, minute), code, source="web")

    def test_a_night_shift_pair_crosses_midnight_into_one_activity_of_the_first_day(
        self,
    ):
        tue = MON + timedelta(days=1)
        self.punch(MON, 22, 5, PunchLog.IN)
        self.punch(tue, 6, 10, PunchLog.OUT)
        self.assertEqual(
            pair_employee(self.employee),
            {"paired": 2, "open": 0, "conflict": 0, "unpaired": 0},
        )
        self.assertEqual(AttendanceActivity.objects.get().attendance_date, MON)

    def test_a_forgotten_check_out_does_not_pair_with_the_next_shift(self):
        tue, wed = MON + timedelta(days=1), MON + timedelta(days=2)
        self.punch(MON, 22, 5, PunchLog.IN)  # never checked out
        self.punch(tue, 22, 0, PunchLog.IN)
        self.punch(wed, 6, 0, PunchLog.OUT)
        pair_employee(self.employee)
        statuses = [p.pair_status for p in PunchLog.objects.order_by("punch_time")]
        self.assertEqual(statuses, ["conflict", "paired", "paired"])
        self.assertEqual(
            sorted(
                AttendanceActivity.objects.values_list("attendance_date", flat=True)
            ),
            [MON, tue],
        )

    def test_running_again_keeps_the_same_activity_rows(self):
        self.punch(MON, 22, 5, PunchLog.IN)
        self.punch(MON + timedelta(days=1), 6, 10, PunchLog.OUT)
        pair_employee(self.employee)
        first = AttendanceActivity.objects.get().pk
        pair_employee(self.employee)
        self.assertEqual(AttendanceActivity.objects.get().pk, first)


class LivePairingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Live Co")
        cls.day = make_shift("Day", EVERY_DAY)
        cls.employee = make_employee(
            company=cls.company, email="l1@test.horilla", shift=cls.day
        )

    def setUp(self):
        freeze(self, at(MON, 12))

    def punch(self, hour, minute, code):
        punch = PunchLog.record(
            self.employee, at(MON, hour, minute), code, source="web"
        )
        pair_live(self.employee, punch.punch_time)
        return punch

    def test_a_check_in_opens_the_attendance_and_the_check_out_closes_it(self):
        self.punch(9, 0, PunchLog.IN)
        attendance = Attendance.objects.get()
        self.assertEqual(
            (attendance.attendance_date, attendance.attendance_clock_in),
            (MON, time(9, 0)),
        )
        self.assertIsNone(attendance.attendance_clock_out)
        self.assertEqual(attendance.shift_id, self.day)
        self.assertEqual(
            (attendance.minimum_hour, attendance.attendance_day.day),
            ("08:00", "monday"),
        )
        self.assertEqual(
            attendance.work_type_id, self.employee.employee_work_info.work_type_id
        )
        self.punch(17, 30, PunchLog.OUT)
        attendance = Attendance.objects.get()
        self.assertEqual(
            (attendance.attendance_clock_out, attendance.attendance_worked_hour),
            (time(17, 30), "08:30"),
        )
        self.assertEqual(AttendanceActivity.objects.count(), 1)

    def test_an_attendance_made_without_its_shift_gets_it_on_the_next_punch(self):
        self.punch(9, 0, PunchLog.IN)
        Attendance.objects.update(
            shift_id=None, minimum_hour="00:00", attendance_day=None, work_type_id=None
        )
        self.punch(17, 0, PunchLog.OUT)
        attendance = Attendance.objects.get()
        self.assertEqual(
            (attendance.shift_id, attendance.minimum_hour), (self.day, "08:00")
        )
        self.assertEqual(attendance.attendance_day.day, "monday")

    def test_a_second_pair_adds_its_hours_and_keeps_the_first_check_in(self):
        self.punch(9, 0, PunchLog.IN)
        self.punch(12, 0, PunchLog.OUT)
        self.punch(13, 0, PunchLog.IN)
        self.assertIsNone(Attendance.objects.get().attendance_clock_out)
        self.punch(17, 0, PunchLog.OUT)
        attendance = Attendance.objects.get()
        self.assertEqual(
            (attendance.attendance_clock_in, attendance.attendance_worked_hour),
            (time(9, 0), "07:00"),
        )

    def test_a_duplicate_check_in_is_flagged_as_conflict_at_once(self):
        self.punch(9, 0, PunchLog.IN)
        self.punch(9, 5, PunchLog.IN)
        self.assertEqual(
            [p.pair_status for p in PunchLog.objects.order_by("punch_time")],
            ["conflict", "open"],
        )

    def test_a_live_run_leaves_an_earlier_day_alone(self):
        self.punch(9, 0, PunchLog.IN)
        self.punch(17, 0, PunchLog.OUT)
        old = AttendanceActivity.objects.get().pk
        later = PunchLog.record(
            self.employee, at(MON + timedelta(days=10), 9), PunchLog.IN, source="web"
        )
        pair_live(self.employee, later.punch_time)
        self.assertTrue(AttendanceActivity.objects.filter(pk=old).exists())
        self.assertEqual(AttendanceActivity.objects.count(), 2)

    def test_an_employee_without_work_information_is_skipped(self):
        bare = make_employee(company=self.company, email="l2@test.horilla")
        bare.employee_work_info.delete()
        bare = type(bare).objects.get(pk=bare.pk)
        self.assertIsNone(pair_live(bare, at(MON, 9)))


class BulkComputeTests(TestCase):
    """Compute Activity reads and writes in bulk, so the queries do not grow with the employees."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Bulk Co")
        cls.shift = make_shift("Day", EVERY_DAY)
        cls.employees = [
            make_employee(
                company=cls.company, email=f"b{i}@test.horilla", shift=cls.shift
            )
            for i in range(8)
        ]
        for employee in cls.employees:
            for offset in range(3):
                day = MON + timedelta(days=offset)
                PunchLog.record(employee, at(day, 9), PunchLog.IN, source="web")
                PunchLog.record(employee, at(day, 17), PunchLog.OUT, source="web")

    def queries(self, ids):
        with CaptureQueriesContext(connection) as context:
            compute_activity(ids)
        return len(context)

    def test_the_query_count_does_not_grow_with_the_employees(self):
        one = self.queries([self.employees[0].pk])
        AttendanceActivity.objects.all().delete()
        PunchLog.objects.update(pair_status="", activity=None)
        many = self.queries([employee.pk for employee in self.employees])
        self.assertLessEqual(many, one + 4)
        self.assertEqual(AttendanceActivity.objects.count(), 24)

    def test_a_second_run_writes_nothing(self):
        compute_activity([employee.pk for employee in self.employees])
        with CaptureQueriesContext(connection) as context:
            compute_activity([employee.pk for employee in self.employees])
        writes = [
            q
            for q in context.captured_queries
            if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        ]
        self.assertEqual(writes, [])


class LateEarlyAndConflictTests(TestCase):
    """Live pairing keeps the late come and early out records right, and never validates a day with a conflict."""

    @classmethod
    def setUpTestData(cls):
        from attendance.models import AttendanceLateComeEarlyOut
        from base.models import TrackLateComeEarlyOut

        cls.marks = AttendanceLateComeEarlyOut
        TrackLateComeEarlyOut.objects.update_or_create(
            defaults={"is_enable": True}, pk=1
        )
        cls.company = make_company("Late Co")
        cls.shift = make_shift("Day", EVERY_DAY)  # 09:00 to 18:00
        cls.employee = make_employee(
            company=cls.company, email="late@test.horilla", shift=cls.shift
        )

    def setUp(self):
        freeze(self, at(MON, 12))

    def punch(self, hour, minute, code):
        punch = PunchLog.record(
            self.employee, at(MON, hour, minute), code, source="web"
        )
        pair_live(self.employee, punch.punch_time)

    def kinds(self):
        return sorted(self.marks.objects.values_list("type", flat=True))

    def test_a_late_check_in_and_an_early_check_out_are_recorded(self):
        self.punch(9, 40, PunchLog.IN)
        self.assertEqual(self.kinds(), ["late_come"])
        self.punch(16, 0, PunchLog.OUT)
        self.assertEqual(self.kinds(), ["early_out", "late_come"])

    def test_a_check_out_made_later_takes_the_early_out_back(self):
        self.punch(9, 0, PunchLog.IN)
        self.punch(16, 0, PunchLog.OUT)
        self.assertEqual(self.kinds(), ["early_out"])
        self.punch(16, 10, PunchLog.IN)  # back at work: the day is open again
        self.assertEqual(self.kinds(), [])

    def test_a_conflict_stops_the_day_being_validated_on_its_own(self):
        self.punch(9, 0, PunchLog.IN)
        self.punch(18, 0, PunchLog.OUT)
        self.assertTrue(Attendance.objects.get().attendance_validated)
        self.punch(18, 5, PunchLog.OUT)  # a second check out with nothing open
        self.assertFalse(Attendance.objects.get().attendance_validated)


class AttendancePairingIndicatorTests(TestCase):
    """The attendance list tells which days have a conflict."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Flag Co")
        cls.shift = make_shift("Day", EVERY_DAY)
        cls.employee = make_employee(
            company=cls.company, email="flag@test.horilla", shift=cls.shift
        )

    def setUp(self):
        freeze(self, at(MON, 12))

    def punch(self, hour, code):
        punch = PunchLog.record(self.employee, at(MON, hour), code, source="web")
        pair_live(self.employee, punch.punch_time)

    def test_the_indicator_follows_the_pairing_of_the_day(self):
        self.punch(9, PunchLog.IN)
        self.assertIn("Open", str(Attendance.objects.get().punch_pairing))
        self.punch(17, PunchLog.OUT)
        self.assertIn("Paired", str(Attendance.objects.get().punch_pairing))
        self.punch(17, PunchLog.OUT)  # a second check out with nothing open
        self.assertIn("No Pair (1)", str(Attendance.objects.get().punch_pairing))

    def test_a_day_without_punch_logs_shows_a_dash(self):
        bare = Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=MON,
            attendance_clock_in=time(9, 0),
            minimum_hour="08:00",
        )
        self.assertEqual(bare.punch_pairing, "-")


class WindowOverTests(TestCase):
    """A check in left open stops counting as open when its shift window is over."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Window Over Co")
        cls.shift = make_shift(
            "Day", EVERY_DAY
        )  # 09:00 to 18:00: the window closes at 01:30 the next day
        cls.employee = make_employee(
            company=cls.company, email="over@test.horilla", shift=cls.shift
        )

    def check_in(self):
        return PunchLog.record(self.employee, at(MON, 9), PunchLog.IN, source="web")

    def test_the_button_offers_check_out_until_the_middle_of_the_gap_then_check_in(
        self,
    ):
        self.check_in()
        tue = MON + timedelta(days=1)
        self.assertTrue(PunchLog.is_open(self.employee, now=at(MON, 20)))
        self.assertTrue(PunchLog.is_open(self.employee, now=at(tue, 1, 29)))
        self.assertFalse(PunchLog.is_open(self.employee, now=at(tue, 1, 31)))

    def test_a_missed_check_out_is_a_conflict_once_the_window_is_over(self):
        self.check_in()
        freeze(self, at(MON, 20))
        pair_employee(self.employee)
        self.assertEqual(PunchLog.objects.get().pair_status, "open")
        freeze(self, at(MON + timedelta(days=1), 2))
        pair_employee(self.employee)
        self.assertEqual(PunchLog.objects.get().pair_status, "conflict")

    def test_the_next_check_in_after_the_window_starts_a_new_day(self):
        tue = MON + timedelta(days=1)
        self.check_in()
        freeze(self, at(tue, 9, 30))
        late = PunchLog.record(self.employee, at(tue, 9, 5), PunchLog.IN, source="web")
        pair_live(self.employee, late.punch_time)
        self.assertEqual(
            [p.pair_status for p in PunchLog.objects.order_by("punch_time")],
            ["conflict", "open"],
        )
        self.assertEqual(
            sorted(
                AttendanceActivity.objects.values_list("attendance_date", flat=True)
            ),
            [MON, tue],
        )

    def test_the_mobile_state_follows_the_same_rule(self):
        from horilla_api.api_views.mobile.views import _punch_log_block

        self.check_in()  # a long time ago, so its window is over
        self.assertFalse(_punch_log_block(self.employee)["is_clocked_in"])
        PunchLog.record(
            self.employee,
            timezone.now() - timedelta(minutes=1),
            PunchLog.IN,
            source="web",
        )
        self.assertTrue(_punch_log_block(self.employee)["is_clocked_in"])


class AssignedDayTests(TestCase):
    """A punch handed to a day by hand pairs inside that day's window, whatever the shift window says."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Assign Co")
        cls.night = make_shift("Night", EVERY_DAY, time(22, 0), time(6, 0))
        cls.employee = make_employee(
            company=cls.company, email="assign@test.horilla", shift=cls.night
        )

    def setUp(self):
        self.sunday, self.monday = MON - timedelta(days=1), MON
        # a pair the afternoon hand-over cut in two: the check in belongs to Sunday's shift, the check out to Monday's
        self.checkin = PunchLog.record(
            self.employee, at(self.monday, 13, 43), PunchLog.IN, source="web"
        )
        self.checkout = PunchLog.record(
            self.employee, at(self.monday, 15, 18), PunchLog.OUT, source="web"
        )

    def statuses(self):
        return [p.pair_status for p in PunchLog.objects.order_by("punch_time")]

    def test_the_window_cut_leaves_the_check_in_in_conflict_and_the_check_out_alone(
        self,
    ):
        pair_employee(self.employee)
        self.assertEqual(self.statuses(), ["conflict", "unpaired"])

    def test_assigning_the_check_out_to_the_day_of_the_check_in_pairs_them(self):
        PunchLog.objects.filter(pk=self.checkout.pk).update(assigned_day=self.sunday)
        pair_employee(self.employee)
        self.assertEqual(self.statuses(), ["paired", "paired"])
        self.assertEqual(AttendanceActivity.objects.get().attendance_date, self.sunday)

    def test_the_assignment_survives_pairing_again(self):
        PunchLog.objects.filter(pk=self.checkout.pk).update(assigned_day=self.sunday)
        pair_employee(self.employee)
        first = AttendanceActivity.objects.get().pk
        compute_activity([self.employee.pk])
        self.assertEqual(AttendanceActivity.objects.get().pk, first)
        self.assertEqual(self.statuses(), ["paired", "paired"])

    def test_without_an_assignment_a_punch_keeps_the_day_of_its_window(self):
        later = PunchLog.record(
            self.employee, at(self.monday, 22, 5), PunchLog.IN, source="web"
        )
        PunchLog.record(
            self.employee,
            at(self.monday + timedelta(days=1), 6, 1),
            PunchLog.OUT,
            source="web",
        )
        pair_employee(self.employee)
        self.assertEqual(
            PunchLog.objects.get(pk=later.pk).activity.attendance_date, self.monday
        )


class StaleAttendanceTests(TestCase):
    """An attendance left on a day whose punches now belong to another day is removed; hand-made ones stay."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Stale Co")
        cls.night = make_shift("Night", EVERY_DAY, time(22, 0), time(6, 0))
        cls.employee = make_employee(
            company=cls.company, email="stale@test.horilla", shift=cls.night
        )

    def setUp(self):
        self.tue = MON + timedelta(days=1)
        # the morning punches of a night shift belong to Monday's shift
        PunchLog.record(
            self.employee, at(self.tue, 8, 21, 48), PunchLog.IN, source="biometric"
        )
        PunchLog.record(
            self.employee, at(self.tue, 9, 13, 50), PunchLog.OUT, source="biometric"
        )

    def attendance(self, day, clock_in, clock_out=None, **extra):
        return Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_in=clock_in,
            attendance_clock_out_date=day if clock_out else None,
            attendance_clock_out=clock_out,
            **extra,
        )

    def test_an_attendance_made_from_punches_now_counted_on_another_day_is_removed(
        self,
    ):
        stale = self.attendance(self.tue, time(8, 21, 48), time(9, 13, 50))
        pair_employee(self.employee, attendance=True)
        self.assertFalse(Attendance.objects.filter(pk=stale.pk).exists())
        self.assertEqual(
            list(Attendance.objects.values_list("attendance_date", flat=True)), [MON]
        )

    def test_an_attendance_with_its_own_activity_stays(self):
        pair_employee(self.employee, attendance=True)
        keep = Attendance.objects.get(attendance_date=MON)
        pair_employee(self.employee, attendance=True)
        self.assertTrue(Attendance.objects.filter(pk=keep.pk).exists())

    def test_an_attendance_made_by_hand_stays(self):
        by_hand = self.attendance(self.tue, time(10, 0), time(18, 0))
        pair_employee(self.employee, attendance=True)
        self.assertTrue(Attendance.objects.filter(pk=by_hand.pk).exists())

    def test_a_pending_validate_request_stays(self):
        asked = self.attendance(
            self.tue, time(8, 21, 48), time(9, 13, 50), is_validate_request=True
        )
        pair_employee(self.employee, attendance=True)
        self.assertTrue(Attendance.objects.filter(pk=asked.pk).exists())

    def test_the_removal_happens_on_a_fetch_too(self):
        stale = self.attendance(self.tue, time(8, 21, 48), time(9, 13, 50))
        PunchLog.record_batch(
            [(self.employee.pk, at(self.tue, 10, 0), PunchLog.IN, None, None)]
        )
        pair_batch({self.employee.pk: at(self.tue, 8, 0)})
        self.assertFalse(Attendance.objects.filter(pk=stale.pk).exists())


class DryRunTests(TestCase):
    """A dry run reports what pairing would do and writes nothing."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Dry Co")
        cls.night = make_shift("Night", EVERY_DAY, time(22, 0), time(6, 0))
        cls.employee = make_employee(
            company=cls.company, email="dry@test.horilla", shift=cls.night
        )

    def setUp(self):
        self.tue = MON + timedelta(days=1)
        PunchLog.record(
            self.employee, at(self.tue, 8, 21, 48), PunchLog.IN, source="biometric"
        )
        PunchLog.record(
            self.employee, at(self.tue, 9, 13, 50), PunchLog.OUT, source="biometric"
        )
        self.stale = Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=self.tue,
            attendance_clock_in_date=self.tue,
            attendance_clock_in=time(8, 21, 48),
            attendance_clock_out_date=self.tue,
            attendance_clock_out=time(9, 13, 50),
        )

    def test_it_reports_the_changes_and_keeps_nothing(self):
        from attendance.methods.punch_pairing import dry_run

        _totals, report = dry_run(lambda: pair_employee(self.employee, attendance=True))
        self.assertEqual(report.counts["attendance_removed"], 1)
        self.assertEqual(report.counts["attendance_created"], 1)
        self.assertEqual(report.counts["activity_added"], 1)
        self.assertTrue(Attendance.objects.filter(pk=self.stale.pk).exists())
        self.assertEqual(AttendanceActivity.objects.count(), 0)
        self.assertEqual(
            set(PunchLog.objects.values_list("pair_status", flat=True)), {""}
        )

    def test_the_summary_names_the_stale_attendance(self):
        from attendance.methods.punch_pairing import dry_run
        from attendance.methods.punch_report import render_summary

        totals, report = dry_run(lambda: pair_employee(self.employee, attendance=True))
        html, changed = render_summary(report, totals)
        self.assertTrue(changed)
        self.assertIn("Stale Attendance To Remove", html)
        self.assertIn(self.employee.get_full_name(), html)

    def test_a_run_with_nothing_to_do_says_so(self):
        from attendance.methods.punch_pairing import dry_run
        from attendance.methods.punch_report import render_summary

        pair_employee(self.employee, attendance=True)
        totals, report = dry_run(lambda: pair_employee(self.employee, attendance=True))
        html, changed = render_summary(report, totals)
        self.assertFalse(changed)
        self.assertIn("Everything Is Already Up To Date", html)


class CurrentShiftWindowTests(TestCase):
    """The clock button and the dashboard show the hours of the shift window that holds now, not of today else yesterday."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Clock Co")
        cls.day = make_shift("Day Clock", EVERY_DAY, time(9, 0), time(18, 0))
        cls.night = make_shift("Night Clock", EVERY_DAY, time(22, 0), time(6, 0))
        cls.employee = make_employee(
            company=cls.company, email="clock-day@test.horilla", shift=cls.day
        )
        cls.nightly = make_employee(
            company=cls.company, email="clock-night@test.horilla", shift=cls.night
        )

    def worked_yesterday(self):
        """A full day on Monday, 09:00 to 17:00."""
        PunchLog.record(self.employee, at(MON, 9), PunchLog.IN, source="web")
        PunchLog.record(self.employee, at(MON, 17), PunchLog.OUT, source="web")
        pair_employee(self.employee, attendance=True)

    def now_is(self, moment):
        patcher = patch(
            "attendance.methods.shift_window.timezone.localtime", return_value=moment
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_morning_before_the_shift_belongs_to_that_days_window(self):
        from attendance.methods.shift_window import current_attendance_day

        tue = MON + timedelta(days=1)
        self.assertEqual(current_attendance_day(self.employee, at(tue, 7, 9)), tue)
        self.assertEqual(
            current_attendance_day(self.nightly, at(tue, 1, 0)), MON
        )  # a night shift that began on Monday

    def test_nothing_is_shown_before_the_first_check_in_of_a_new_shift_window(self):
        self.worked_yesterday()
        self.now_is(at(MON + timedelta(days=1), 7, 9))
        figures = self.employee.get_forecasted_at_work()
        self.assertEqual(
            (figures["has_attendance"], figures["forecasted_at_work_seconds"]),
            (False, 0),
        )

    def test_the_hours_of_the_window_are_shown_while_it_lasts(self):
        self.worked_yesterday()
        self.now_is(at(MON, 19))
        figures = self.employee.get_forecasted_at_work()
        self.assertEqual(
            (figures["has_attendance"], figures["forecasted_at_work_seconds"]),
            (True, 8 * 3600),
        )

    def test_the_mobile_first_in_is_the_windows_own(self):
        from horilla_api.api_views.mobile.views import _punch_log_block

        self.worked_yesterday()
        self.assertEqual(_punch_log_block(self.employee, MON)["clock_in_time"], "09:00")
        self.assertIsNone(
            _punch_log_block(self.employee, MON + timedelta(days=1))["clock_in_time"]
        )
