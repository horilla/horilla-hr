"""Bulk Resolve sorts the days with a conflict or an open check in, plans a fix from the shift, and applies the ones chosen."""

import json
from datetime import datetime, time, timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from attendance.methods import bulk_resolve as engine
from attendance.models import (
    Attendance,
    AttendanceConflictResolution,
    PunchBulkRun,
    PunchChange,
    PunchLog,
)
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at
from horilla.testkit import make_employee, make_user

SHIFT = ("Day", time(9), time(18), "08:00")


class BulkBase(PunchFixBase):
    def setUp(self):
        super().setUp()
        PunchLog.objects.all().delete()
        patch = mock.patch.object(engine, "shift_of", return_value=SHIFT)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(
            engine, "shift_from", return_value=SHIFT
        )  # what the batch lookup reads the shifts with
        patch.start()
        self.addCleanup(patch.stop)
        inline = mock.patch.object(
            engine, "BACKGROUND", False
        )  # a thread would not see the test's data
        inline.start()
        self.addCleanup(inline.stop)
        self.admin = make_user("bulk-root")
        self.admin.is_superuser = self.admin.is_staff = True
        self.admin.save()
        make_employee(company=self.acme, email="bulkroot@test.horilla", user=self.admin)

    def day(self, *punches):
        for code, hour, minute in punches:
            PunchLog.record(self.worker, at(hour, minute), code, source="web")
        from attendance.methods.punch_pairing import pair_employee

        pair_employee(self.worker, attendance=True)
        return Attendance.objects.get(employee_id=self.worker, attendance_date=DAY)

    def row(self, attendance, **data):
        return engine.plan(
            attendance,
            engine.Options(
                {"use_touched": "1", **{f"use_{c}": "1" for c in engine.CASES}, **data}
            ),
        )


class CaseTests(BulkBase):
    def test_a_repeated_tap_is_a_duplicate(self):
        row = self.row(self.day((0, 9, 0), (0, 9, 2), (1, 17, 0)))
        self.assertEqual(
            (row["case"], row["ok"], len(row["ops"])), ("duplicate", True, 1)
        )
        self.assertEqual(row["after"], "09:00 In · 17:00 Out")

    def test_one_punch_with_the_wrong_direction_is_switched(self):
        row = self.row(self.day((0, 9, 0), (0, 17, 30)))
        self.assertEqual((row["case"], row["ok"]), ("direction", True))
        self.assertEqual(row["after"], "09:00 In · 17:30 Out")

    def test_a_missed_check_out_closes_at_the_shift_end_and_is_marked_assumed(self):
        row = self.row(self.day((0, 9, 0)))
        self.assertEqual((row["case"], row["ok"]), ("missed_out", True))
        self.assertEqual(row["after"], "09:00 In · 18:00 Out")
        self.assertTrue(row["assumed"])

    def test_a_missed_check_out_can_close_after_the_minimum_hours(self):
        row = self.row(self.day((0, 10, 0)), strategy_missed_out="min_hours")
        self.assertEqual(row["after"], "10:00 In · 18:00 Out")

    def test_a_check_in_after_the_shift_end_cannot_be_closed_at_it(self):
        row = self.row(self.day((0, 19, 0)))
        self.assertFalse(row["ok"])
        self.assertIn("After The Shift End", str(row["reason"]))

    def test_a_lone_check_out_gets_a_check_in_at_the_shift_start(self):
        row = self.row(self.day((1, 9, 30), (0, 12, 0), (1, 17, 0)))
        self.assertEqual(
            (row["case"], row["after"]),
            ("missed_in", "09:00 In · 09:30 Out · 12:00 In · 17:00 Out"),
        )

    def test_a_check_out_before_the_shift_start_cannot_take_the_shift_start_as_its_check_in(
        self,
    ):
        row = self.row(self.day((1, 8, 0), (0, 12, 0), (1, 17, 0)))
        self.assertFalse(row["ok"])

    def test_a_tangle_is_taken_as_first_in_and_last_out(self):
        row = self.row(
            self.day(
                (0, 9, 0), (0, 12, 0), (0, 13, 0), (1, 14, 0), (0, 15, 0), (0, 17, 0)
            )
        )
        self.assertEqual(row["case"], "complex")
        self.assertEqual(row["after"], "09:00 In · 17:00 Out")

    def test_an_open_check_in_that_may_still_run_is_protected(self):
        today = timezone.localdate()
        with mock.patch.object(
            engine, "shift_of", return_value=("Day", time(0, 1), time(23, 59), "08:00")
        ):
            punch = PunchLog.record(
                self.worker,
                timezone.make_aware(datetime.combine(today, time(0, 5))),
                PunchLog.IN,
                source="web",
            )
            attendance = Attendance.objects.create(
                employee_id=self.worker,
                attendance_date=today,
                attendance_clock_in_date=today,
                attendance_clock_in=time(0, 5),
            )
            row = self.row(attendance)
        self.assertEqual((row["case"], row["ok"]), ("live", False))
        punch.delete()

    def test_a_conflict_on_a_day_whose_shift_is_not_over_is_protected(self):
        today = timezone.localdate()
        with mock.patch.object(
            engine, "shift_of", return_value=("Day", time(0, 1), time(23, 59), "08:00")
        ), mock.patch.object(
            engine,
            "shift_from",
            return_value=("Day", time(0, 1), time(23, 59), "08:00"),
        ):
            for code, hour in ((0, 0), (0, 1), (1, 2), (1, 3)):
                PunchLog.record(
                    self.worker,
                    timezone.make_aware(datetime.combine(today, time(hour, 5))),
                    code,
                    source="web",
                )
            attendance = Attendance.objects.create(
                employee_id=self.worker,
                attendance_date=today,
                attendance_clock_in_date=today,
                attendance_clock_in=time(0, 5),
            )
            row = engine.plan(
                attendance,
                engine.Options(
                    {"use_touched": "1", **{f"use_{c}": "1" for c in engine.CASES}}
                ),
                now=datetime.combine(today, time(12, 0)),
            )
            late = engine.plan(
                attendance,
                engine.Options(
                    {"use_touched": "1", **{f"use_{c}": "1" for c in engine.CASES}}
                ),
                now=datetime.combine(today, time(23, 59)) + timedelta(hours=1),
            )
        self.assertEqual((row["case"], row["ok"]), ("live", False))
        self.assertNotEqual(late["case"], "live")

    def test_an_open_check_in_is_closable_once_a_later_punch_shows_the_person_left(
        self,
    ):
        attendance = self.day((0, 9, 0))
        PunchLog.record(
            self.worker, at(10, 0) + timedelta(days=1), PunchLog.IN, source="web"
        )
        row = self.row(attendance, buffer_hours="72")
        self.assertEqual(row["case"], "missed_out")

    def test_a_case_that_was_not_chosen_is_left_alone(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        row = engine.plan(attendance, engine.Options({"use_touched": "1"}))
        self.assertFalse(row["ok"])


class StatusTests(BulkBase):
    def test_the_rule_gives_present_half_and_absent_from_the_hours(self):
        for out, expected in (
            (18, "full_present"),
            (13, "half_present"),
            (10, "absent"),
        ):
            PunchLog.objects.all().delete()
            attendance = self.day((0, 9, 0), (0, 9, 1), (1, out, 0))
            row = self.row(attendance, status_duplicate="rule")
            self.assertEqual(row["status"], expected, out)

    def test_a_fixed_status_is_used_as_chosen(self):
        row = self.row(
            self.day((0, 9, 0), (0, 9, 1), (1, 17, 0)), status_duplicate="half_absent"
        )
        self.assertEqual(row["status"], "half_absent")


class ApplyTests(BulkBase):
    def run_rows(self, attendance, **data):
        options = engine.Options(
            {"use_touched": "1", **{f"use_{c}": "1" for c in engine.CASES}, **data}
        )
        row = engine.plan(attendance, options)
        request = mock.Mock(user=self.admin)
        return engine.run(
            request, [attendance], {attendance.pk}, {attendance.pk: row["fp"]}, options
        )

    def test_a_duplicate_is_removed_and_the_clean_day_validates(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        token, done, skipped = self.run_rows(attendance)
        self.assertEqual((len(done), skipped), (1, []))
        self.assertEqual(PunchLog.objects.filter(employee_id=self.worker).count(), 2)
        self.assertTrue(
            PunchChange.objects.filter(batch=token, kind="removed", via="bulk").exists()
        )
        self.assertTrue(Attendance.objects.get(pk=attendance.pk).attendance_validated)

    def test_an_assumed_time_is_not_validated(self):
        attendance = self.day((0, 9, 0))
        token, done, _skipped = self.run_rows(attendance)
        record = Attendance.objects.get(pk=attendance.pk)
        self.assertEqual((len(done), record.attendance_validated), (1, False))
        self.assertEqual(record.attendance_clock_out.hour, 18)
        self.assertTrue(PunchChange.objects.filter(batch=token, kind="added").exists())

    def test_the_status_lands_in_the_summary_and_undo_takes_everything_back(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        token, _done, _skipped = self.run_rows(
            attendance, status_duplicate="full_present"
        )
        self.assertEqual(
            AttendanceConflictResolution.objects.get(
                employee_id=self.worker, date=DAY
            ).resolution,
            "full_present",
        )
        restored, skipped = engine.undo(mock.Mock(user=self.admin), token)
        self.assertEqual((restored, skipped), (1, []))
        self.assertFalse(
            AttendanceConflictResolution.objects.filter(
                employee_id=self.worker, date=DAY
            ).exists()
        )
        self.assertEqual(PunchLog.objects.filter(employee_id=self.worker).count(), 3)
        self.assertTrue(PunchBulkRun.objects.get(token=token).undone)

    def test_a_resolved_day_is_locked_against_later_device_punches_and_undo_unlocks_it(
        self,
    ):
        from attendance.methods.punch_pairing import pair_employee
        from attendance.views.views import day_seal

        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        token, _done, _skipped = self.run_rows(attendance)
        self.assertTrue(Attendance.objects.get(pk=attendance.pk).punch_locked)
        self.assertEqual(day_seal(self.worker, DAY)["state"], "bulk")
        late = PunchLog.record(
            self.worker, at(18, 30), PunchLog.OUT, source="biometric"
        )
        pair_employee(self.worker, attendance=True)
        self.assertEqual(
            Attendance.objects.get(pk=attendance.pk).attendance_clock_out.hour, 17
        )
        self.assertIsNone(PunchLog.objects.get(pk=late.pk).activity_id)
        late.archive(self.admin)
        engine.undo(mock.Mock(user=self.admin), token)
        self.assertFalse(Attendance.objects.get(pk=attendance.pk).punch_locked)

    def test_a_row_whose_punches_moved_since_the_preview_is_skipped(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        options = engine.Options({"use_touched": "1", "use_duplicate": "1"})
        stale = engine.plan(attendance, options)["fp"]
        PunchLog.record(self.worker, at(17, 30), PunchLog.OUT, source="web")
        _token, done, skipped = engine.run(
            mock.Mock(user=self.admin),
            [attendance],
            {attendance.pk},
            {attendance.pk: stale},
            options,
        )
        self.assertEqual((done, len(skipped)), ([], 1))


class SharedScaleTests(BulkBase):
    def test_every_fix_of_a_day_is_drawn_on_the_same_scale(self):
        attendance = self.day((0, 9, 30))
        rows = engine.shared_bars(
            [
                self.row(attendance, strategy_missed_out="shift_end"),
                self.row(attendance, strategy_missed_out="min_hours"),
            ]
        )
        first, second = (r["bars"] for r in rows)
        self.assertEqual(first["ticks"], second["ticks"])
        self.assertEqual(first["before"], second["before"])
        self.assertNotEqual(first["after"], second["after"])

    def test_the_shifts_are_looked_up_once_per_day_for_a_batch(self):
        attendance = self.day((0, 9, 0))
        with mock.patch(
            "base.methods.resolve_days",
            wraps=__import__("base.methods", fromlist=["x"]).resolve_days,
        ) as spy:
            engine.warm([attendance, attendance])
        self.assertEqual(spy.call_count, 1)
        engine._book.data = {}


class DialogTests(BulkBase):
    def post(self, step, attendance, **data):
        self.login(self.admin)
        return self.client.post(
            reverse("bulk-resolve-attendance"),
            {"step": step, "ids": json.dumps([attendance.pk]), **data},
            HTTP_HX_REQUEST="true",
        )

    def test_the_steps_walk_from_review_to_the_result(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        page = self.post("review", attendance)
        self.assertContains(page, "Double Taps")
        page = self.post("rules", attendance, use_touched="1", use_duplicate="1")
        self.assertContains(page, "Then Count The Day In The Attendance Summary As")
        page = self.post(
            "preview",
            attendance,
            use_touched="1",
            use_duplicate="1",
            status_duplicate="rule",
        )
        self.assertContains(page, "09:00 In · 17:00 Out")
        self.assertContains(page, "Present")
        fp = page.context["ready"][0]["fp"]
        page = self.post(
            "apply",
            attendance,
            use_touched="1",
            use_duplicate="1",
            row=str(attendance.pk),
            **{f"fp_{attendance.pk}": fp},
        )
        self.assertEqual(len(page.context["done"]), 1)
        self.assertContains(page, "Undo This Run")

    def test_a_run_in_progress_shows_how_far_it_has_got(self):
        attendance = self.day((0, 9, 0))
        PunchBulkRun.objects.create(
            token="a" * 32, state="running", total=10, processed=4
        )
        page = self.post("progress", attendance, token="a" * 32)
        self.assertEqual(
            (page.context["step"], page.context["percent"]), ("working", 40)
        )
        self.assertContains(page, "4 Of 10 Days Done")
        PunchBulkRun.objects.filter(token="a" * 32).update(state="done", processed=10)
        self.assertEqual(
            self.post("progress", attendance, token="a" * 32).context["step"], "done"
        )

    def test_a_validated_day_is_refused(self):
        attendance = self.day((0, 9, 0), (1, 17, 0))
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_validated=True, punch_locked=True
        )
        page = self.post("review", Attendance.objects.get(pk=attendance.pk))
        self.assertContains(page, "Cannot Be Changed Here")

    def test_the_tab_offers_the_action_to_an_admin(self):
        self.login(self.admin)
        page = self.client.get(
            reverse("validate-attendance-nav"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "bulkResolveTabAttendance")
