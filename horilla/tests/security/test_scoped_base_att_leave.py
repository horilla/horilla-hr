"""Shift request, attendance comment/batch/activity and leave detail routes
scoped to the record's employee (WS-C, second pass).

Each denial asserts the secure behaviour and the matching legitimate actor
(owner, the employee's real reporting manager, HR with the permission) keeps
access.
"""

import datetime

from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceRequestComment,
    AttendanceRequestFile,
    BatchAttendance,
)
from base.models import ShiftRequest
from horilla.testkit.factories import (
    make_attendance,
    make_available_leave,
    make_leave_request,
    make_leave_type,
    make_shift,
)
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


class ShiftRequestScoping(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = make_shift("WSC2 Night")

    def _request(self, employee, reallocate_to=None):
        return ShiftRequest.objects.create(
            employee_id=employee,
            shift_id=self.shift,
            requested_date=TODAY,
            requested_till=TODAY,
            description="wsc2",
            reallocate_to=reallocate_to,
        )

    # BASE-14
    def test_base14_delete_denied_for_unrelated_employee(self):
        req = self._request(self.colleague)
        self.client_as("employee").post(f"/shift-request-delete/{req.pk}/", **self.HTMX)
        self.assertTrue(ShiftRequest.objects.filter(pk=req.pk).exists())

    def test_base14_unrelated_manager_cannot_delete(self):
        req = self._request(self.colleague)
        self.client_as("manager_of_one").post(
            f"/shift-request-delete/{req.pk}/", **self.HTMX
        )
        self.assertTrue(ShiftRequest.objects.filter(pk=req.pk).exists())

    def test_base14_owner_manager_and_hr_can_delete(self):
        own = self._request(self.report)
        self.client_as("report").post(f"/shift-request-delete/{own.pk}/", **self.HTMX)
        self.assertFalse(ShiftRequest.objects.filter(pk=own.pk).exists())
        managed = self._request(self.report)
        self.client_as("manager_of_one").post(
            f"/shift-request-delete/{managed.pk}/", **self.HTMX
        )
        self.assertFalse(ShiftRequest.objects.filter(pk=managed.pk).exists())
        other = self._request(self.colleague)
        self.client_as("hr_manager").post(
            f"/shift-request-delete/{other.pk}/", **self.HTMX
        )
        self.assertFalse(ShiftRequest.objects.filter(pk=other.pk).exists())

    # BASE-15
    def test_base15_unrelated_employee_cannot_approve_or_cancel(self):
        req = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("employee").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        self.client_as("employee").post(
            f"/shift-allocation-request-cancel/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)
        self.assertFalse(req.reallocate_canceled)

    def test_base15_requester_cannot_approve_own_request(self):
        req = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("colleague").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)

    def test_base15_requester_with_permission_cannot_approve_own_request(self):
        req = self._request(self.hr, reallocate_to=self.report)
        self.client_as("hr_manager").post(
            f"/shift-allocation-request-approve/{req.pk}/", **self.HTMX
        )
        req.refresh_from_db()
        self.assertFalse(req.reallocate_approved)

    def test_base15_target_manager_and_hr_keep_access(self):
        mine = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("report").post(
            f"/shift-allocation-request-approve/{mine.pk}/", **self.HTMX
        )
        mine.refresh_from_db()
        self.assertTrue(mine.reallocate_approved)

        managed = self._request(self.report, reallocate_to=self.colleague)
        self.client_as("manager_of_one").post(
            f"/shift-allocation-request-approve/{managed.pk}/", **self.HTMX
        )
        managed.refresh_from_db()
        self.assertTrue(managed.reallocate_approved)

        declined = self._request(self.colleague, reallocate_to=self.report)
        self.client_as("report").post(
            f"/shift-allocation-request-cancel/{declined.pk}/", **self.HTMX
        )
        declined.refresh_from_db()
        self.assertTrue(declined.reallocate_canceled)

        hr_req = self._request(self.colleague, reallocate_to=self.employee)
        self.client_as("hr_manager").post(
            f"/shift-allocation-request-approve/{hr_req.pk}/", **self.HTMX
        )
        hr_req.refresh_from_db()
        self.assertTrue(hr_req.reallocate_approved)


class AttendanceCommentBatchActivity(SecurityProofCase):
    def _att(self, employee, days_ago=2):
        return make_attendance(
            employee=employee,
            attendance_date=TODAY - datetime.timedelta(days=days_ago),
            validated=False,
        )

    def _comment(self, att, employee, text="private words"):
        return AttendanceRequestComment.objects.create(
            request_id=att, employee_id=employee, comment=text
        )

    # comments
    def test_comment_create_denied_on_another_employees_request(self):
        att = self._att(self.colleague)
        self.client_as("employee").post(
            f"/attendance/attendance-request-add-comment/{att.pk}/",
            {"comment": "intruder"},
            **self.HTMX,
        )
        self.assertFalse(
            AttendanceRequestComment.objects.filter(request_id=att).exists()
        )

    def test_comment_create_by_owner_manager_and_hr(self):
        own = self._att(self.report)
        for persona in ("report", "manager_of_one"):
            self.client_as(persona).post(
                f"/attendance/attendance-request-add-comment/{own.pk}/",
                {"comment": f"from {persona}"},
                **self.HTMX,
            )
        self.assertEqual(
            AttendanceRequestComment.objects.filter(request_id=own).count(), 2
        )
        other = self._att(self.colleague)
        self.client_as("hr_manager").post(
            f"/attendance/attendance-request-add-comment/{other.pk}/",
            {"comment": "from hr"},
            **self.HTMX,
        )
        self.assertTrue(
            AttendanceRequestComment.objects.filter(request_id=other).exists()
        )

    def test_comment_view_denied_on_another_employees_request(self):
        att = self._att(self.colleague)
        self._comment(att, self.colleague, "secret remark")
        r = self.client_as("employee").get(
            f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
        )
        self.assertNotLeaked(r, "secret remark")

    def test_comment_view_allowed_for_owner_and_manager(self):
        att = self._att(self.report)
        self._comment(att, self.report, "visible remark")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self.client_as(persona).get(
                f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
            )
            self.assertIn("visible remark", r.content.decode(), persona)

    def test_comment_file_upload_only_on_own_requests_comment(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        mine = self._att(self.report)
        theirs = self._att(self.colleague)
        foreign_comment = self._comment(theirs, self.colleague)
        self.client_as("report").post(
            f"/attendance/attendance-request-view-comment/{mine.pk}/"
            f"?comment_id={foreign_comment.pk}",
            {"files": SimpleUploadedFile("a.txt", b"x")},
            **self.HTMX,
        )
        self.assertEqual(foreign_comment.files.count(), 0)

    def test_comment_file_upload_on_own_comment_still_works(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        mine = self._att(self.report)
        comment = self._comment(mine, self.report)
        self.client_as("report").post(
            f"/attendance/attendance-request-view-comment/{mine.pk}/"
            f"?comment_id={comment.pk}",
            {"files": SimpleUploadedFile("a.txt", b"x")},
            **self.HTMX,
        )
        self.assertEqual(comment.files.count(), 1)

    def test_comment_delete_denied_for_unrelated_employee(self):
        att = self._att(self.colleague)
        comment = self._comment(att, self.colleague)
        self.client_as("employee").get(
            f"/attendance/attendance-request-delete-comment/{comment.pk}/",
            **self.HTMX,
        )
        self.assertTrue(AttendanceRequestComment.objects.filter(pk=comment.pk).exists())

    def test_comment_file_delete_scoped(self):
        att = self._att(self.colleague)
        comment = self._comment(att, self.colleague)
        f = AttendanceRequestFile.objects.create(file="x.txt")
        comment.files.add(f)
        self.client_as("employee").post(
            f"/attendance/delete-comment-file/?ids={f.pk}&request_id={att.pk}",
            **self.HTMX,
        )
        self.assertTrue(AttendanceRequestFile.objects.filter(pk=f.pk).exists())
        self.client_as("hr_manager").post(
            f"/attendance/delete-comment-file/?ids={f.pk}&request_id={att.pk}",
            **self.HTMX,
        )
        self.assertFalse(AttendanceRequestFile.objects.filter(pk=f.pk).exists())

    # add to batch
    def test_add_to_batch_only_in_scope(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch")
        mine = self._att(self.report)
        other = self._att(self.colleague)
        self.client_as("manager_of_one").post(
            f"/attendance/attendance-add-to-batch/?ids=[{mine.pk},{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        mine.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(mine.batch_attendance_id_id, batch.pk)
        self.assertIsNone(other.batch_attendance_id_id)

    def test_add_to_batch_employee_cannot_touch_others(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch two")
        other = self._att(self.colleague)
        self.client_as("employee").post(
            f"/attendance/attendance-add-to-batch/?ids=[{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        other.refresh_from_db()
        self.assertIsNone(other.batch_attendance_id_id)

    def test_add_to_batch_hr_can(self):
        batch = BatchAttendance.objects.create(title="WSC2 batch three")
        other = self._att(self.colleague)
        self.client_as("hr_manager").post(
            f"/attendance/attendance-add-to-batch/?ids=[{other.pk}]",
            {"batch_attendance_id": batch.pk},
            **self.HTMX,
        )
        other.refresh_from_db()
        self.assertEqual(other.batch_attendance_id_id, batch.pk)

    # activity
    def _activity(self, employee):
        from base.models import EmployeeShiftDay

        day, _created = EmployeeShiftDay.objects.get_or_create(day="monday")
        return AttendanceActivity.objects.create(
            employee_id=employee,
            shift_day=day,
            attendance_date=TODAY - datetime.timedelta(days=1),
            clock_in_date=TODAY - datetime.timedelta(days=1),
            clock_in=datetime.time(9, 0),
            clock_out_date=TODAY - datetime.timedelta(days=1),
            clock_out=datetime.time(17, 0),
        )

    def test_activity_detail_denied_for_other_employee(self):
        act = self._activity(self.colleague)
        r = self.client_as("employee").get(
            f"/attendance/attendance-activity-single-view/{act.pk}/", **self.HTMX
        )
        self.assertNotLeaked(r, "Colleague Proof")

    def test_activity_detail_allowed_for_owner_manager_hr(self):
        act = self._activity(self.report)
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self.client_as(persona).get(
                f"/attendance/attendance-activity-single-view/{act.pk}/", **self.HTMX
            )
            self.assertIn("Report Proof", r.content.decode(), persona)

    def test_activity_select_ids_scoped(self):
        mine = self._activity(self.employee)
        other = self._activity(self.colleague)
        r = self.client_as("employee").get(
            "/attendance/activity-attendance-select/?page=all", **self.HTMX
        )
        ids = r.json()["employee_ids"]
        self.assertIn(str(mine.pk), ids)
        self.assertNotIn(str(other.pk), ids)
        # Without page=all the id list used to carry every employee's rows.
        r = self.client_as("employee").get(
            "/attendance/activity-attendance-select/", **self.HTMX
        )
        self.assertNotIn(str(other.pk), r.json()["employee_ids"])


class LeaveDetailScoping(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = make_leave_type("WSC2 Annual")

    def _leave(self, employee, text):
        req = make_leave_request(
            employee=employee,
            leave_type=self.leave_type,
            start_date=TODAY + datetime.timedelta(days=30),
            end_date=TODAY + datetime.timedelta(days=30),
            status="requested",
        )
        type(req).objects.filter(pk=req.pk).update(description=text)
        return req

    def _detail(self, persona, url):
        return self.client_as(persona).get(url, **self.HTMX)

    def test_my_leave_detail_denied_for_other_employee(self):
        req = self._leave(self.colleague, "medical reason alpha")
        r = self._detail("employee", f"/leave/my-leave-request-detail-view/{req.pk}/")
        self.assertNotLeaked(r, "medical reason alpha")

    def test_my_leave_detail_allowed_for_owner_manager_hr(self):
        req = self._leave(self.report, "medical reason beta")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/my-leave-request-detail-view/{req.pk}/")
            self.assertIn("medical reason beta", r.content.decode(), persona)

    def test_leave_requests_detail_denied_for_unrelated_manager(self):
        req = self._leave(self.colleague, "medical reason gamma")
        r = self._detail(
            "manager_of_one", f"/leave/leave-requests-detail-view/{req.pk}/"
        )
        self.assertNotLeaked(r, "medical reason gamma")

    def test_leave_requests_detail_allowed_for_manager_and_hr(self):
        req = self._leave(self.report, "medical reason delta")
        for persona in ("manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/leave-requests-detail-view/{req.pk}/")
            self.assertIn("medical reason delta", r.content.decode(), persona)

    def test_assigned_leave_detail_scoped(self):
        from leave.models import AvailableLeave

        mine = make_available_leave(employee=self.report, leave_type=self.leave_type)
        other = make_available_leave(
            employee=self.colleague, leave_type=self.leave_type
        )
        r = self._detail(
            "manager_of_one", f"/leave/available-leave-single-view/{other.pk}/"
        )
        self.assertNotLeaked(r, "Colleague Proof")
        r = self._detail(
            "manager_of_one", f"/leave/available-leave-single-view/{mine.pk}/"
        )
        self.assertIn("Report Proof", r.content.decode())
        r = self._detail(
            "hr_manager", f"/leave/available-leave-single-view/{other.pk}/"
        )
        self.assertIn("Colleague Proof", r.content.decode())
        self.assertTrue(AvailableLeave.objects.filter(pk=other.pk).exists())

    def _allocation(self, employee, text):
        from leave.models import LeaveAllocationRequest

        return LeaveAllocationRequest.objects.create(
            leave_type_id=self.leave_type,
            employee_id=employee,
            requested_days=2,
            description=text,
        )

    def test_allocation_detail_denied_for_other_employee(self):
        req = self._allocation(self.colleague, "allocation note one")
        for url in (
            f"/leave/detail-leave-allocation-request/{req.pk}/",
            f"/leave/leave-allocation-request-detail-view/{req.pk}/",
            f"/leave/leave-allocation-request-single-view/{req.pk}/",
        ):
            r = self._detail("employee", url)
            self.assertNotLeaked(r, "allocation note one")

    def test_allocation_detail_allowed_for_owner_manager_hr(self):
        req = self._allocation(self.report, "allocation note two")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(
                persona, f"/leave/leave-allocation-request-detail-view/{req.pk}/"
            )
            self.assertIn("allocation note two", r.content.decode(), persona)

    def _comp(self, employee, text):
        from leave.models import (
            CompensatoryLeaveRequest,
            LeaveGeneralSetting,
            LeaveType,
        )

        LeaveType.objects.get_or_create(
            name="WSC2 Comp", total_days=0, is_compensatory_leave=True
        )
        LeaveGeneralSetting.objects.all().delete()
        LeaveGeneralSetting.objects.create(compensatory_leave=True)
        return CompensatoryLeaveRequest.objects.create(
            leave_type_id=self.leave_type,
            employee_id=employee,
            requested_days=1,
            description=text,
        )

    def test_comp_off_detail_denied_for_other_employee(self):
        req = self._comp(self.colleague, "comp note one")
        for url in (
            f"/leave/my-compensatory-detail-view/{req.pk}/",
            f"/leave/compensatory-detail-view/{req.pk}/",
        ):
            r = self._detail("employee", url)
            self.assertNotLeaked(r, "comp note one")

    def test_comp_off_detail_allowed_for_owner_manager_hr(self):
        req = self._comp(self.report, "comp note two")
        for persona in ("report", "manager_of_one", "hr_manager"):
            r = self._detail(persona, f"/leave/compensatory-detail-view/{req.pk}/")
            self.assertIn("comp note two", r.content.decode(), persona)
