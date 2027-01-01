"""A validated or approved attendance is not rebuilt by pairing; corrections go through a request."""

import json
from unittest import mock

from django.urls import reverse

from attendance.methods.punch_pairing import pair_employee
from attendance.models import Attendance, PunchFixRequest, PunchLog
from attendance.tests.test_punch_fix import DAY, PunchFixBase, at, iso


class LockTests(PunchFixBase):
    def day_attendance(self):
        pair_employee(self.worker, attendance=True)
        return Attendance.objects.get(employee_id=self.worker, attendance_date=DAY)

    def test_pairing_leaves_a_locked_attendance_alone(self):
        record = self.day_attendance()
        before = (record.attendance_clock_in, record.attendance_clock_out)
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        late = PunchLog.record(self.worker, at(18), PunchLog.OUT, source="biometric")
        pair_employee(self.worker, attendance=True)
        record.refresh_from_db()
        late.refresh_from_db()
        self.assertEqual(
            (record.attendance_clock_in, record.attendance_clock_out), before
        )
        self.assertIsNone(late.activity_id)

    def test_a_locked_day_whose_shift_is_still_on_takes_new_punches(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        with mock.patch("attendance.methods.punch_pairing._now", return_value=at(12)):
            late = PunchLog.record(self.worker, at(18), PunchLog.IN, source="biometric")
            pair_employee(self.worker, attendance=True)
        late.refresh_from_db()
        self.assertIsNotNone(late.activity_id)
        self.assertTrue(Attendance.objects.get(pk=record.pk).punch_locked)

    def test_a_punch_removed_by_hand_does_not_come_back_on_a_running_locked_day(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        self.left.archive()
        with mock.patch("attendance.methods.punch_pairing._now", return_value=at(12)):
            PunchLog.record(
                self.worker, at(17), PunchLog.OUT, source="biometric"
            )  # the device sends it again
            pair_employee(self.worker, attendance=True)
        self.assertFalse(PunchLog.objects.filter(punch_time=at(17)).exists())
        self.assertTrue(PunchLog.with_archived.get(pk=self.left.pk).is_archived)

    def test_an_unlocked_attendance_still_follows_new_punches(self):
        record = self.day_attendance()
        PunchLog.record(self.worker, at(18), PunchLog.IN, source="biometric")
        pair_employee(self.worker, attendance=True)
        self.assertIsNotNone(
            PunchLog.objects.get(punch_time=at(18)).activity_id
        )  # taken in, unlike when locked

    def test_the_editor_of_a_locked_attendance_saves_nothing(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        self.login(self.manager_user)
        url = reverse("attendance-regularize", args=[record.pk])
        page = self.client.get(url, HTTP_HX_REQUEST="true")
        self.assertTrue(page.context["data"]["locked"])
        self.assertTrue(
            page.context["data"]["can_add"]
        )  # the edits are sent as a request, so they can be drawn
        self.assertEqual(
            page.context["data"]["fix_url"],
            reverse("punch-fix-request") + "?employee=%d" % self.worker.pk,
        )
        ops = [
            {"op": "update", "id": self.left.pk, "code": PunchLog.OUT, "time": iso(19)}
        ]
        self.client.post(
            url, {"action": "batch", "ops": json.dumps(ops)}, HTTP_HX_REQUEST="true"
        )
        self.left.refresh_from_db()
        self.assertEqual(self.left.punch_time, at(17))

    def test_the_editor_does_not_save_a_day_in_conflict(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=False, punch_locked=False
        )
        self.login(self.manager_user)
        url = reverse("attendance-regularize", args=[record.pk])
        ops = [
            {"op": "add", "code": PunchLog.OUT, "time": iso(18)}
        ]  # a second check out with no check in before it
        page = self.client.post(
            url, {"action": "batch", "ops": json.dumps(ops)}, HTTP_HX_REQUEST="true"
        )
        self.assertFalse(PunchLog.objects.filter(punch_time=at(18)).exists())
        self.assertFalse(Attendance.objects.get(pk=record.pk).punch_locked)
        from django.contrib.messages import get_messages

        self.assertIn(
            "Still Conflict", " ".join(str(m) for m in get_messages(page.wsgi_request))
        )

    def test_a_day_settled_by_hand_leaves_the_resolve_conflict_list(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=False, punch_locked=False
        )
        self.login(self.manager_user)
        listed = lambda: record.pk in [
            a.pk
            for a in self.client.get(
                reverse("validate-attendance-tab"),
                {"default_filter": "on"},
                HTTP_HX_REQUEST="true",
            ).context["queryset"]
        ]  # noqa: E731
        self.assertTrue(listed())
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=True, punch_locked=True
        )
        self.assertFalse(listed())
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=False
        )  # waiting for review after an assumed time
        self.assertTrue(listed())

    def test_an_approved_request_is_the_way_into_a_locked_day_and_locks_it_again(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        self.login(self.worker_user)
        self.submit(self.later_out())
        fix = PunchFixRequest.objects.get()
        self.login(self.manager_user)
        self.client.post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": "approve", "version": fix.version},
            HTTP_HX_REQUEST="true",
        )
        record.refresh_from_db()
        self.assertEqual(record.attendance_clock_out.hour, 18)
        self.assertTrue(record.punch_locked)
        self.assertTrue(
            record.attendance_validated
        )  # an approved request settles the day

    def test_the_editor_shows_how_a_validated_day_was_settled(self):
        from attendance.views.views import day_seal

        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=False, punch_locked=False
        )
        self.assertIsNone(day_seal(self.worker, DAY))
        Attendance.objects.filter(pk=record.pk).update(attendance_validated=True)
        self.assertEqual(day_seal(self.worker, DAY)["state"], "validated")
        Attendance.objects.filter(pk=record.pk).update(punch_locked=True)
        self.login(self.manager_user)
        page = self.client.get(
            reverse("attendance-regularize", args=[record.pk]), HTTP_HX_REQUEST="true"
        )
        self.assertTrue(page.context["data"]["seal"]["locked"])
        self.assertContains(page, "prx-seal")

    def test_a_manager_who_resolves_a_day_in_the_editor_locks_it_once_it_is_validated(
        self,
    ):
        record = self.day_attendance()
        self.login(self.manager_user)
        ops = [
            {
                "op": "update",
                "id": self.left.pk,
                "code": PunchLog.OUT,
                "time": iso(17, 30),
            }
        ]
        self.client.post(
            reverse("attendance-regularize", args=[record.pk]),
            {"action": "batch", "ops": json.dumps(ops)},
            HTTP_HX_REQUEST="true",
        )
        record.refresh_from_db()
        self.assertEqual(record.punch_locked, record.attendance_validated)

    def test_validating_locks_the_attendance(self):
        record = self.day_attendance()
        Attendance.objects.filter(pk=record.pk).update(
            attendance_validated=False, punch_locked=False
        )
        self.login(self.manager_user)
        self.client.post(
            reverse("validate-this-attendance", args=[record.pk]),
            HTTP_HX_REQUEST="true",
        )
        record.refresh_from_db()
        self.assertTrue(record.attendance_validated)
        self.assertTrue(record.punch_locked)
