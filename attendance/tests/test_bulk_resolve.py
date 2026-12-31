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
TANGLE = (
    (0, 9, 0),
    (0, 12, 0),
    (0, 13, 0),
    (1, 14, 0),
    (0, 15, 0),
    (0, 17, 0),
)  # punches no single change fixes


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

    def test_keep_as_it_is_leaves_the_status_to_the_worked_hours(self):
        from attendance.models import WorkRecords

        full = self.day(
            (0, 9, 0), (0, 9, 2), (1, 17, 0)
        )  # eight hours against a minimum of eight
        Attendance.objects.filter(pk=full.pk).update(minimum_hour="08:00")
        self.run_rows(full)
        self.assertFalse(
            AttendanceConflictResolution.objects.filter(
                employee_id=self.worker, date=DAY
            ).exists()
        )
        self.assertEqual(
            WorkRecords.objects.get(employee_id=self.worker, date=DAY).work_record_type,
            "FDP",
        )
        PunchLog.objects.all().delete()
        Attendance.objects.filter(employee_id=self.worker).delete()
        short = self.day(
            (0, 9, 0), (0, 9, 2), (1, 10, 0)
        )  # one hour: less than half the minimum
        Attendance.objects.filter(pk=short.pk).update(minimum_hour="08:00")
        self.run_rows(short)
        self.assertEqual(
            WorkRecords.objects.get(employee_id=self.worker, date=DAY).work_record_type,
            "ABS",
        )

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

    def test_a_clean_day_that_is_still_not_validated_is_a_rules_not_met_day_and_names_why(
        self,
    ):
        short = self.day((0, 9, 0), (1, 10, 0))  # one hour against a minimum of eight
        Attendance.objects.filter(pk=short.pk).update(
            minimum_hour="08:00", attendance_validated=False
        )
        row = self.row(Attendance.objects.get(pk=short.pk), use_waiting="0")
        self.assertEqual(
            (row["case"], row["ok"], row["reason"]),
            ("waiting", False, "This Case Was Not Chosen"),
        )
        self.assertEqual(row["why"], "Worked 01:00 Of The 08:00 Minimum Hours")
        row = self.row(Attendance.objects.get(pk=short.pk))
        self.assertEqual((row["ok"], row["validate"], row["ops"]), (True, True, []))

    def test_a_rules_not_met_day_is_validated_as_it_is_and_undo_puts_it_back(self):
        attendance = self.day((0, 9, 0), (1, 10, 0))
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_validated=False, punch_locked=True
        )
        attendance.refresh_from_db()
        token, done, skipped = self.run_rows(attendance)
        record = Attendance.objects.get(pk=attendance.pk)
        self.assertEqual(
            (len(done), skipped, record.attendance_validated, record.punch_locked),
            (1, [], True, True),
        )
        self.assertEqual(
            PunchLog.objects.filter(employee_id=self.worker).count(), 2
        )  # not a punch was changed
        restored, _skipped = engine.undo(mock.Mock(user=self.admin), token)
        record.refresh_from_db()
        self.assertEqual(
            (restored, record.attendance_validated, record.punch_locked),
            (1, False, True),
        )  # it was locked before the run

    def test_a_rules_not_met_day_can_take_typed_times_and_is_validated_with_them(self):
        attendance = self.day((0, 9, 0), (1, 10, 0))
        Attendance.objects.filter(pk=attendance.pk).update(attendance_validated=False)
        attendance.refresh_from_db()
        row = self.row(
            attendance,
            strategy_waiting="custom",
            custom_in_waiting="09:00",
            custom_out_waiting="17:00",
        )
        self.assertEqual(
            (row["ok"], row["validate"], row["after"]),
            (True, True, "09:00 In · 17:00 Out"),
        )
        token, done, skipped = self.run_rows(
            attendance,
            strategy_waiting="custom",
            custom_in_waiting="09:00",
            custom_out_waiting="17:00",
        )
        record = Attendance.objects.get(pk=attendance.pk)
        self.assertEqual(
            (
                len(done),
                skipped,
                record.attendance_validated,
                record.attendance_clock_out.hour,
            ),
            (1, [], True, 17),
        )
        engine.undo(mock.Mock(user=self.admin), token)
        record.refresh_from_db()
        self.assertEqual(
            (record.attendance_validated, record.attendance_clock_out.hour), (False, 10)
        )
        self.assertEqual(
            sorted(
                PunchLog.objects.filter(employee_id=self.worker).values_list(
                    "punch_time__hour", flat=True
                )
            ),
            [9, 10],
        )

    def test_rules_not_met_days_are_left_alone_unless_the_case_is_switched_on(self):
        attendance = self.day((0, 9, 0), (1, 10, 0))
        Attendance.objects.filter(pk=attendance.pk).update(attendance_validated=False)
        attendance.refresh_from_db()
        _token, done, skipped = self.run_rows(attendance, use_waiting="0")
        self.assertEqual((done, len(skipped)), ([], 1))
        self.assertFalse(Attendance.objects.get(pk=attendance.pk).attendance_validated)

    def test_a_locked_day_with_a_conflict_is_a_case_like_any_other_and_keeps_its_lock(
        self,
    ):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        Attendance.objects.filter(pk=attendance.pk).update(punch_locked=True)
        attendance.refresh_from_db()
        request = mock.Mock(
            user=self.admin,
            **{
                "user.employee_get": make_employee(
                    company=self.acme, email="bulkme@test.horilla"
                )
            },
        )
        from attendance.views.bulk_resolve import _rows

        allowed, refused = _rows(request, [attendance.pk])
        self.assertEqual(([a.pk for a in allowed], refused), ([attendance.pk], []))
        token, done, skipped = self.run_rows(attendance)
        record = Attendance.objects.get(pk=attendance.pk)
        self.assertEqual((len(done), skipped), (1, []))
        self.assertEqual(
            PunchLog.objects.filter(employee_id=self.worker).count(), 2
        )  # the repeated tap is gone
        self.assertEqual(
            (record.punch_locked, record.attendance_clock_out.hour), (True, 17)
        )
        engine.undo(mock.Mock(user=self.admin), token)
        self.assertTrue(
            Attendance.objects.get(pk=attendance.pk).punch_locked
        )  # it was locked before the run

    def test_a_row_whose_punches_moved_since_the_preview_is_skipped(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        options = engine.Options({"use_touched": "1", "use_duplicate": "1"})
        stale = engine.plan(attendance, options)["fp"]
        PunchLog.record(self.worker, at(17, 30), PunchLog.OUT, source="web")
        from attendance.methods.punch_pairing import pair_employee

        pair_employee(
            self.worker, attendance=True
        )  # a live punch is paired at once, which is what puts it in the day
        _token, done, skipped = engine.run(
            mock.Mock(user=self.admin),
            [attendance],
            {attendance.pk},
            {attendance.pk: stale},
            options,
        )
        self.assertEqual((done, len(skipped)), ([], 1))


class EdgeTests(BulkBase):
    def test_the_first_in_and_last_out_fix_cuts_the_breaks_from_a_fixed_day(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 12, 0), (0, 13, 0), (1, 17, 0))
        plain = self.row(attendance)
        self.assertEqual(plain["after"], "09:00 In · 12:00 Out · 13:00 In · 17:00 Out")
        cut = self.row(attendance, strategy_duplicate="edge")
        self.assertEqual(
            (cut["after"], cut["edge"], cut["removed"]),
            ("09:00 In · 17:00 Out", True, 2),
        )

    def test_it_keeps_a_time_that_has_to_be_assumed(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        row = self.row(attendance, strategy_missed_out="edge")
        self.assertEqual(row["after"], "09:00 In · 18:00 Out")
        self.assertEqual(len(row["assumed"]), 1)

    def test_it_is_one_of_the_fixes_and_never_the_default(self):
        self.assertEqual(engine.Options({}).strategy["duplicate"], "merge")
        self.assertEqual(
            engine.Options({"strategy_duplicate": "edge"}).carry()[
                "strategy_duplicate"
            ],
            "edge",
        )


class CustomTests(BulkBase):
    def test_typed_times_replace_the_punches_of_the_day(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        row = self.row(
            attendance,
            strategy_missed_out="custom",
            custom_in_missed_out="09:30",
            custom_out_missed_out="17:45",
        )
        self.assertEqual(
            (row["ok"], row["after"], row["assumed"]),
            (True, "09:30 In · 17:45 Out", []),
        )

    def test_a_blank_side_keeps_the_days_own_punch(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        row = self.row(
            attendance, strategy_missed_out="custom", custom_out_missed_out="18:30"
        )
        self.assertEqual(row["after"], "09:00 In · 18:30 Out")

    def test_the_shifts_extra_hours_can_be_a_break_in_the_middle(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        times = {
            "strategy_missed_out": "custom",
            "custom_in_missed_out": "09:00",
            "custom_out_missed_out": "18:00",
        }
        plain = self.row(attendance, **times)
        self.assertEqual(plain["after"], "09:00 In · 18:00 Out")
        row = self.row(
            attendance, custom_break_missed_out="1", **times
        )  # the shift is 9 hours and the minimum 8: one hour is the break
        self.assertEqual(
            (row["ok"], row["after"]),
            (True, "09:00 In · 13:00 Out · 14:00 In · 18:00 Out"),
        )
        self.assertEqual(row["worked"], "08:00:00")
        short = self.row(
            attendance,
            custom_break_missed_out="1",
            **{**times, "custom_out_missed_out": "09:30"},
        )
        self.assertEqual(
            short["after"], "09:00 In · 09:30 Out"
        )  # too short a day to cut a break out of
        self.assertEqual(
            engine.Options({"custom_break_duplicate": "1"}).carry()[
                "custom_break_duplicate"
            ],
            "1",
        )

    def test_it_refuses_what_cannot_be_drawn(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        backwards = self.row(
            attendance, strategy_missed_out="custom", custom_out_missed_out="08:00"
        )
        self.assertEqual(
            (backwards["ok"], backwards["reason"]),
            (False, "The Check Out Must Be After The Check In"),
        )
        empty = self.row(attendance, strategy_missed_out="custom")
        self.assertFalse(empty["ok"])

    def test_it_is_carried_to_the_next_step(self):
        options = engine.Options(
            {
                "strategy_duplicate": "custom",
                "custom_in_duplicate": "08:15",
                "custom_out_duplicate": "nonsense",
            }
        )
        self.assertEqual(options.strategy["duplicate"], "custom")
        self.assertEqual(options.custom["duplicate"][1], None)
        self.assertEqual(options.carry()["custom_in_duplicate"], "08:15")
        self.assertNotIn("custom_out_duplicate", options.carry())

    def test_the_review_waits_until_the_times_of_a_custom_fix_are_typed(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        self.login(self.admin)
        data = {
            "step": "preview",
            "ids": json.dumps([attendance.pk]),
            "use_touched": "1",
            "use_missed_out": "1",
            "strategy_missed_out": "custom",
        }
        page = self.client.post(
            reverse("bulk-resolve-attendance"), data, HTTP_HX_REQUEST="true"
        )
        self.assertEqual(
            (page.context["step"], page.context["step_index"]), ("rules", 2)
        )
        self.assertContains(page, "Type At Least One Time To Continue")
        page = self.client.post(
            reverse("bulk-resolve-attendance"),
            {**data, "custom_out_missed_out": "18:00"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.context["step"], "preview")

    def test_the_break_box_does_not_count_as_a_typed_time_and_the_missing_fix_is_scrolled_to(
        self,
    ):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        self.login(self.admin)
        data = {
            "step": "preview",
            "ids": json.dumps([attendance.pk]),
            "use_touched": "1",
            "use_missed_out": "1",
            "strategy_missed_out": "custom",
        }
        page = self.client.post(
            reverse("bulk-resolve-attendance"), data, HTTP_HX_REQUEST="true"
        )
        self.assertContains(
            page, """.brz-times input[type="time"]"""
        )  # the break checkbox always carries a value
        self.assertContains(page, "scrollIntoView")

    def test_the_dialog_lifts_the_page_wide_request_timeout(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        self.login(self.admin)
        page = self.client.post(
            reverse("bulk-resolve-attendance"),
            {"step": "rules", "ids": json.dumps([attendance.pk])},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(
            page, """hx-request='{"timeout": 1800000}'"""
        )  # a big selection outlasts the 15 second default

    def test_the_rules_step_offers_the_times(self):
        attendance = self.day((0, 9, 0), (1, 12, 0), (0, 13, 0))
        self.login(self.admin)
        page = self.client.post(
            reverse("bulk-resolve-attendance"),
            {
                "step": "rules",
                "ids": json.dumps([attendance.pk]),
                "use_touched": "1",
                "use_missed_out": "1",
                "strategy_missed_out": "custom",
                "custom_in_missed_out": "09:10",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(page, "Set The Times Yourself")
        self.assertContains(page, 'name="custom_in_missed_out" value="09:10"')


class OpenEarlierDayTests(BulkBase):
    """A check in left open on an earlier day is that day's own conflict: this day reads as the editor shows it."""

    def setUp(self):
        super().setUp()
        PunchLog.record(
            self.worker, at(10, 0) - timedelta(days=3), PunchLog.IN, source="web"
        )

    def test_the_first_check_out_is_not_paired_with_the_check_in_of_the_earlier_day(
        self,
    ):
        attendance = self.day((1, 12, 37), (1, 16, 36), (0, 16, 38), (1, 16, 56))
        figures = engine.totals(engine.punches_with(self.worker, DAY), DAY)
        self.assertEqual(
            (figures["pairs"], figures["conflicts"], str(figures["worked"])),
            (1, 2, "0:18:00"),
        )
        before = engine.plan(attendance, engine.Options({"use_touched": "1"}))["bars"][
            "before"
        ]
        self.assertEqual(
            [(s["in"], s["out"]) for s in before["spans"]], [("16:38", "16:56")]
        )

    def test_the_details_timeline_agrees(self):
        from attendance.methods.punch_fix_summary import canvas

        self.day((1, 12, 37), (1, 16, 36), (0, 16, 38), (1, 16, 56))
        shown = canvas(self.worker, DAY)
        self.assertEqual((len(shown["pairs"]), shown["conflicts"]), (1, 2))

    def test_typed_times_fix_a_day_that_follows_an_open_check_in(self):
        attendance = self.day((0, 10, 46), (0, 16, 22))
        row = self.row(
            attendance,
            strategy_direction="custom",
            custom_in_direction="08:30",
            custom_out_direction="17:30",
        )
        self.assertEqual((row["ok"], row["after"]), (True, "08:30 In · 17:30 Out"))


class DragTests(BulkBase):
    def test_the_first_in_and_the_last_out_can_be_moved_on_the_planned_day(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        edit = {
            "in": datetime.combine(DAY, time(8, 45)),
            "out": datetime.combine(DAY, time(17, 30)),
        }
        row = engine.plan(
            attendance,
            engine.Options({"use_touched": "1", "use_duplicate": "1"}),
            edit=edit,
        )
        self.assertEqual((row["ok"], row["after"]), (True, "08:45 In · 17:30 Out"))
        plain = engine.plan(
            attendance, engine.Options({"use_touched": "1", "use_duplicate": "1"})
        )
        self.assertEqual(
            (plain["grip"]["front"], plain["grip"]["back"]),
            ("%sT09:00:00" % DAY.isoformat(), "%sT17:00:00" % DAY.isoformat()),
        )

    def test_every_edge_of_the_after_line_can_be_moved(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 12, 0), (0, 13, 0), (1, 17, 0))
        options = engine.Options({"use_touched": "1", "use_duplicate": "1"})
        plain = engine.plan(attendance, options)
        edges = json.loads(plain["grip"]["edges"])
        self.assertEqual(len(edges), 4)
        row = engine.plan(
            attendance,
            options,
            edit={
                1: datetime.combine(DAY, time(12, 30)),
                2: datetime.combine(DAY, time(13, 15)),
            },
        )
        self.assertTrue(row["ok"])
        self.assertEqual(row["after"], "09:00 In · 12:30 Out · 13:15 In · 17:00 Out")

    def test_an_assumed_time_that_is_moved_is_the_reviewers_own(self):
        attendance = self.day((0, 9, 0))
        options = engine.Options({"use_touched": "1", "use_missed_out": "1"})
        assert engine.plan(attendance, options)["assumed"]
        row = engine.plan(
            attendance, options, edit={"out": datetime.combine(DAY, time(17, 0))}
        )
        self.assertEqual(
            (row["after"], row["assumed"], row["count"][0]),
            ("09:00 In · 17:00 Out", [], "full_present"),
        )

    def test_a_move_that_crosses_the_other_end_is_refused(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        row = engine.plan(
            attendance,
            engine.Options({"use_touched": "1", "use_duplicate": "1"}),
            edit={"in": datetime.combine(DAY, time(18, 0))},
        )
        self.assertFalse(row["ok"])

    def test_the_day_shows_how_it_will_count(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        row = engine.plan(
            attendance,
            engine.Options(
                {"use_touched": "1", "use_duplicate": "1", "status_duplicate": "absent"}
            ),
        )
        self.assertEqual(row["count"], ("absent", "A"))
        row = engine.plan(
            attendance, engine.Options({"use_touched": "1", "use_duplicate": "1"})
        )
        self.assertEqual(row["count"][1], "P")

    def test_a_day_worked_past_half_but_short_counts_as_half_absent(self):
        attendance = self.day((0, 12, 25), (0, 12, 27), (1, 17, 51))
        row = engine.plan(
            attendance, engine.Options({"use_touched": "1", "use_duplicate": "1"})
        )
        self.assertEqual(row["count"], ("half_absent", "HA"))

    def test_a_run_applies_the_moved_ends(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        options = engine.Options({"use_touched": "1", "use_duplicate": "1"})
        row = engine.plan(attendance, options)
        edits = {attendance.pk: {"out": datetime.combine(DAY, time(17, 45))}}
        engine.run(
            mock.Mock(user=self.admin),
            [attendance],
            {attendance.pk},
            {attendance.pk: row["fp"]},
            options,
            edits=edits,
        )
        self.assertEqual(
            Attendance.objects.get(pk=attendance.pk).attendance_clock_out, time(17, 45)
        )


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
        self.assertEqual(page.context["ready"][0]["after"], "09:00 In · 17:00 Out")
        self.assertContains(page, "brz-grip")
        self.assertContains(page, "Present")
        self.assertNotContains(
            page, 'name="fp_'
        )  # one posted field a day, a big run stays under Django's field limit
        self.assertContains(page, "data-edges=")
        fp = page.context["ready"][0]["fp"]
        page = self.post(
            "apply",
            attendance,
            use_touched="1",
            use_duplicate="1",
            row=f"{attendance.pk}-{fp}",
        )
        self.assertEqual(len(page.context["done"]), 1)
        self.assertContains(page, "Undo This Run")

    def test_the_review_groups_the_days_whose_rules_are_not_met_and_the_run_validates_them(
        self,
    ):
        attendance = self.day((0, 9, 0), (1, 17, 0))
        Attendance.objects.filter(pk=attendance.pk).update(
            attendance_validated=False, punch_locked=True
        )
        page = self.post("review", attendance)
        self.assertContains(page, "Rules Not Met")
        self.assertNotContains(page, "Left Out Of This Run")
        page = self.post("rules", attendance, use_touched="1", use_waiting="1")
        self.assertEqual([g["case"] for g in page.context["groups"]], ["waiting"])
        self.assertEqual(
            [t["value"] for t in page.context["groups"][0]["tiles"]],
            ["validate", "custom"],
        )
        page = self.post("preview", attendance, use_touched="1", use_waiting="1")
        self.assertEqual([r["case"] for r in page.context["ready"]], ["waiting"])
        self.assertContains(page, "A Fix Left This Day Waiting For Review")
        fp = page.context["ready"][0]["fp"]
        page = self.post(
            "apply",
            attendance,
            use_touched="1",
            use_waiting="1",
            row=f"{attendance.pk}-{fp}",
        )
        self.assertEqual((page.context["validated"], page.context["fixed"]), (1, 0))
        self.assertContains(page, "Validated As It Was")
        self.assertTrue(Attendance.objects.get(pk=attendance.pk).attendance_validated)

    def test_a_day_that_cannot_be_fixed_is_grouped_by_shift_and_takes_the_typed_times(
        self,
    ):
        attendance = self.day(
            (1, 8, 0), (0, 12, 0), (1, 17, 0)
        )  # a check out before the shift starts: no check in can be assumed
        page = self.post("preview", attendance, use_touched="1", use_missed_in="1")
        self.assertEqual(
            [(g["name"], len(g["rows"])) for g in page.context["unfixed"]],
            [("Not Set", 1)],
        )
        self.assertContains(page, "Cannot Be Fixed This Way")
        self.assertContains(page, 'name="ownin_0"')
        fp = page.context["unfixed"][0]["rows"][0]["fp"]
        page = self.post(
            "apply",
            attendance,
            use_touched="1",
            use_missed_in="1",
            ownin_0="07:00",
            own=f"{attendance.pk}-{fp}-0",
        )
        self.assertEqual((len(page.context["done"]), page.context["skipped"]), (1, []))
        record = Attendance.objects.get(pk=attendance.pk)
        self.assertEqual(
            (
                record.attendance_validated,
                record.attendance_clock_in.hour,
                record.attendance_clock_out.hour,
            ),
            (True, 7, 17),
        )

    def test_a_ticked_day_with_no_times_typed_is_left_as_it_is(self):
        attendance = self.day((1, 8, 0), (0, 12, 0), (1, 17, 0))
        page = self.post("preview", attendance, use_touched="1", use_missed_in="1")
        fp = page.context["unfixed"][0]["rows"][0]["fp"]
        page = self.post(
            "apply",
            attendance,
            use_touched="1",
            use_missed_in="1",
            own=f"{attendance.pk}-{fp}-0",
        )
        self.assertEqual(page.context["done"], [])

    def test_the_totals_account_for_the_days_one_run_does_not_take(self):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 17, 0))
        self.login(self.admin)
        ids = [attendance.pk] + list(range(900000, 900000 + engine.MAX_ROWS + 5))
        page = self.client.post(
            reverse("bulk-resolve-attendance"),
            {"step": "review", "ids": json.dumps(ids)},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(page.context["held"], 6)
        self.assertContains(page, "Left For The Next Run")

    def test_the_rules_step_offers_the_option_and_the_review_groups_the_days_by_problem(
        self,
    ):
        attendance = self.day((0, 9, 0), (0, 9, 2), (1, 12, 0), (0, 13, 0), (1, 17, 0))
        page = self.post("rules", attendance, use_touched="1", use_duplicate="1")
        self.assertContains(page, "Only Keep The First In And The Last Out")
        page = self.post(
            "preview",
            attendance,
            use_touched="1",
            use_duplicate="1",
            strategy_duplicate="edge",
        )
        self.assertContains(page, "brz-group")
        self.assertContains(page, "Removes 2 Punches")
        self.assertEqual(page.context["sections"][0]["case"], "duplicate")
        self.assertEqual(page.context["removed"], 2)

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

    def test_the_left_out_days_are_counted_by_reason(self):
        validated = self.day((0, 9, 0), (1, 17, 0))
        Attendance.objects.filter(pk=validated.pk).update(
            attendance_validated=True, punch_locked=True
        )
        page = self.post("review", Attendance.objects.get(pk=validated.pk))
        self.assertEqual(
            [(r["count"], str(r["label"])) for r in page.context["refused_why"]],
            [(1, "Already Validated")],
        )
        self.assertContains(page, "brz-why-chip")

    def test_the_tab_offers_the_action_to_an_admin(self):
        self.login(self.admin)
        page = self.client.get(
            reverse("validate-attendance-nav"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(page, "bulkResolveTabAttendance")


class UnclaimedPunchTests(BulkBase):
    def test_a_punch_no_day_has_claimed_still_belongs_to_the_day_it_was_made_on(self):
        from attendance.methods.punch_fix_summary import day_punches

        attendance = self.day((0, 9, 0), (1, 17, 0))
        PunchLog.objects.filter(employee_id=self.worker, punch_code=0).update(
            activity=None
        )  # the check in was never linked to the day
        self.assertEqual(
            [
                p.punch_code
                for p in day_punches(self.worker, attendance.attendance_date)
            ],
            [0, 1],
        )
