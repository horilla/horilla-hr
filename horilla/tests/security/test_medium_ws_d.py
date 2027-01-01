"""Medium findings, stream D: login-only views that write without a permission
or ownership check (security review 2026-12, release 2.5.2).

Each ``test_<area>_<id>`` asserts the secure behaviour; the matching
``*_keeps_access`` test asserts the legitimate actor (owner, the person's real
reporting manager, HR with the permission) still gets through.
"""

import datetime
import json
from contextlib import contextmanager
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile

from horilla.horilla_middlewares import _thread_locals
from horilla.testkit.factories import make_attendance, make_shift
from horilla.tests.security.base import SecurityProofCase, grant_app_permissions

TODAY = datetime.date.today()


@contextmanager
def acting_as(user):
    """Some model save() hooks read the current request from thread-local
    storage (to notify, or to default the employee); stand one in."""
    previous = getattr(_thread_locals, "request", None)
    _thread_locals.request = SimpleNamespace(
        user=user, session={}, GET={}, POST={}, META={}
    )
    try:
        yield
    finally:
        _thread_locals.request = previous


def txt(name="evidence.txt"):
    return SimpleUploadedFile(name, b"hello", content_type="text/plain")


class AttendanceStreamD(SecurityProofCase):
    def _att(self, employee, days_ago=3):
        att = make_attendance(
            employee=employee,
            attendance_date=TODAY - datetime.timedelta(days=days_ago),
            validated=False,
        )
        from attendance.models import Attendance

        Attendance.objects.filter(pk=att.pk).update(shift_id=make_shift("D Day"))
        att.refresh_from_db()
        return att

    def _comment(self, att, author):
        from attendance.models import AttendanceRequestComment

        return AttendanceRequestComment.objects.create(
            request_id=att, employee_id=author, comment="please validate"
        )

    # ATT-03
    def test_att_03_other_employee_cannot_open_or_raise_change_request(self):
        att = self._att(self.colleague)
        for path in (
            f"/attendance/request-attendance/{att.pk}/",
            f"/attendance/update-attendance-request/{att.pk}/",
        ):
            self.assertDenied(self.client_as("employee").get(path, **self.HTMX))
        att.refresh_from_db()
        self.assertFalse(att.is_validate_request)

    def test_att_03_owner_and_manager_keep_access(self):
        att = self._att(self.report)
        for persona in ("report", "manager_of_one"):
            r = self.client_as(persona).get(
                f"/attendance/request-attendance/{att.pk}/", **self.HTMX
            )
            self.assertEqual(r.status_code, 200, persona)

    # ATT-06
    def test_att_06_comments_and_files_closed_to_unrelated_employee(self):
        from attendance.models import AttendanceRequestFile

        att = self._att(self.colleague)
        comment = self._comment(att, self.colleague)
        attachment = AttendanceRequestFile.objects.create(file=txt())
        comment.files.add(attachment)
        client = self.client_as("employee")
        self.assertDenied(
            client.get(
                f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
            )
        )
        self.assertDenied(
            client.get(
                f"/attendance/attendance-request-add-comment/{att.pk}/", **self.HTMX
            )
        )
        response = client.post(
            f"/attendance/delete-comment-file/?ids={attachment.pk}", **self.HTMX
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertTrue(AttendanceRequestFile.objects.filter(pk=attachment.pk).exists())

    def test_att_06_owner_and_manager_keep_access(self):
        att = self._att(self.report)
        self._comment(att, self.report)
        for persona in ("report", "manager_of_one"):
            r = self.client_as(persona).get(
                f"/attendance/attendance-request-view-comment/{att.pk}/", **self.HTMX
            )
            self.assertEqual(r.status_code, 200, persona)
            self.assertIn("please validate", r.content.decode())


class BiometricStreamD(SecurityProofCase):
    def _device(self, name, company=None):
        from biometric.models import BiometricDevices

        device = BiometricDevices.objects.create(
            name=name, machine_type="dahua", machine_ip="10.0.0.1"
        )
        if company is not None:
            BiometricDevices.objects.filter(pk=device.pk).update(company_id=company)
        return device

    def _mapping(self, device, employee, user_id):
        from biometric.models import BiometricEmployees

        return BiometricEmployees.objects.create(
            user_id=user_id, employee_id=employee, device_id=device
        )

    # ATT-B01
    def test_att_b01_employee_cannot_delete_biometric_mappings(self):
        from biometric.models import BiometricEmployees

        device = self._device("D1", self.company_a)
        mapping = self._mapping(device, self.colleague, "1000")
        client = self.client_as("employee")
        client.post(f"/biometric/delete-dahua-user/{mapping.pk}/", **self.HTMX)
        client.delete(
            f"/biometric/delete-dahua-user/?ids=1000&device_id={device.pk}",
            **self.HTMX,
        )
        self.assertTrue(BiometricEmployees.objects.filter(pk=mapping.pk).exists())

    def test_att_b01_delete_stays_inside_the_named_device(self):
        from biometric.models import BiometricEmployees

        grant_app_permissions(self.hr_user, ["biometric"])
        first = self._device("D1", self.company_a)
        second = self._device("D2", self.company_a)
        mine = self._mapping(first, self.colleague, "1000")
        other = self._mapping(second, self.report, "1000")
        self.client_as("hr_manager").delete(
            f"/biometric/delete-dahua-user/?ids=1000&device_id={first.pk}",
            **self.HTMX,
        )
        self.assertFalse(BiometricEmployees.objects.filter(pk=mine.pk).exists())
        self.assertTrue(BiometricEmployees.objects.filter(pk=other.pk).exists())

    def test_att_b01_delete_without_a_device_deletes_nothing(self):
        from biometric.models import BiometricEmployees

        grant_app_permissions(self.hr_user, ["biometric"])
        device = self._device("D1", self.company_a)
        mapping = self._mapping(device, self.colleague, "1000")
        self.client_as("hr_manager").delete(
            "/biometric/delete-dahua-user/?ids=1000", **self.HTMX
        )
        self.assertTrue(BiometricEmployees.objects.filter(pk=mapping.pk).exists())

    def test_att_b01_permission_holder_deletes_one_mapping(self):
        from biometric.models import BiometricEmployees

        grant_app_permissions(self.hr_user, ["biometric"])
        device = self._device("D1", self.company_a)
        mapping = self._mapping(device, self.colleague, "1000")
        self.client_as("hr_manager").post(
            f"/biometric/delete-dahua-user/{mapping.pk}/", **self.HTMX
        )
        self.assertFalse(BiometricEmployees.objects.filter(pk=mapping.pk).exists())


class BaseStreamD(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = make_shift("D Night")

    def _shift_request(self, employee, reallocate_to=None):
        from base.models import ShiftRequest

        return ShiftRequest.objects.create(
            employee_id=employee,
            shift_id=self.shift,
            requested_date=TODAY,
            requested_till=TODAY,
            description="d",
            reallocate_to=reallocate_to,
        )

    def _work_type_request(self, employee):
        from base.models import WorkType, WorkTypeRequest

        work_type = WorkType.objects.create(work_type="Remote D")
        return WorkTypeRequest.objects.create(
            employee_id=employee,
            work_type_id=work_type,
            requested_date=TODAY,
            requested_till=TODAY,
            description="d",
        )

    # BASE-14 (shift deletion is covered in test_scoped_base_att_leave)
    def test_base_14_work_type_request_delete_is_scoped(self):
        from base.models import WorkTypeRequest

        theirs = self._work_type_request(self.colleague)
        self.client_as("employee").post(
            f"/work-type-request-delete/{theirs.pk}/", **self.HTMX
        )
        self.client_as("manager_of_one").post(
            f"/work-type-request-delete/{theirs.pk}/", **self.HTMX
        )
        self.assertTrue(WorkTypeRequest.objects.filter(pk=theirs.pk).exists())

    def test_base_14_work_type_request_delete_keeps_access(self):
        from base.models import WorkTypeRequest

        own = self._work_type_request(self.report)
        self.client_as("report").post(
            f"/work-type-request-delete/{own.pk}/", **self.HTMX
        )
        self.assertFalse(WorkTypeRequest.objects.filter(pk=own.pk).exists())
        managed = self._work_type_request(self.report)
        self.client_as("manager_of_one").post(
            f"/work-type-request-delete/{managed.pk}/", **self.HTMX
        )
        self.assertFalse(WorkTypeRequest.objects.filter(pk=managed.pk).exists())
        by_hr = self._work_type_request(self.colleague)
        self.client_as("hr_manager").post(
            f"/work-type-request-delete/{by_hr.pk}/", **self.HTMX
        )
        self.assertFalse(WorkTypeRequest.objects.filter(pk=by_hr.pk).exists())

    # BASE-15 (the approve/cancel rules are covered in test_scoped_base_att_leave)

    # BASE-16
    def _shift_comment(self, request, author, with_file=True):
        from base.models import BaserequestFile, ShiftRequestComment

        comment = ShiftRequestComment.objects.create(
            request_id=request, employee_id=author, comment="note"
        )
        attachment = None
        if with_file:
            attachment = BaserequestFile.objects.create(file=txt())
            comment.files.add(attachment)
        return comment, attachment

    def test_base_16_shift_comments_closed_to_unrelated_employee(self):
        from base.models import BaserequestFile

        req = self._shift_request(self.colleague)
        comment, attachment = self._shift_comment(req, self.colleague)
        client = self.client_as("employee")
        self.assertDenied(client.get(f"/view-shift-comment/{req.pk}/", **self.HTMX))
        client.post(
            f"/delete-shift-comment-file/?ids={attachment.pk}"
            f"&shift_id={req.pk}&comment_id={comment.pk}",
            **self.HTMX,
        )
        self.assertTrue(BaserequestFile.objects.filter(pk=attachment.pk).exists())

    def test_base_16_unrelated_manager_cannot_delete_comment_or_file(self):
        from base.models import BaserequestFile, ShiftRequestComment

        req = self._shift_request(self.colleague)
        comment, attachment = self._shift_comment(req, self.colleague)
        client = self.client_as("manager_of_one")
        client.post(
            f"/delete-shift-comment-file/?ids={attachment.pk}"
            f"&shift_id={req.pk}&comment_id={comment.pk}",
            **self.HTMX,
        )
        client.post(f"/shift-request-delete-comment/{comment.pk}/", **self.HTMX)
        self.assertTrue(BaserequestFile.objects.filter(pk=attachment.pk).exists())
        self.assertTrue(ShiftRequestComment.objects.filter(pk=comment.pk).exists())

    def test_base_16_file_delete_cannot_reach_another_comments_file(self):
        from base.models import BaserequestFile

        mine = self._shift_request(self.report)
        theirs = self._shift_request(self.colleague)
        my_comment, _mine = self._shift_comment(mine, self.report)
        _their_comment, their_file = self._shift_comment(theirs, self.colleague)
        self.client_as("report").post(
            f"/delete-shift-comment-file/?ids={their_file.pk}"
            f"&shift_id={mine.pk}&comment_id={my_comment.pk}",
            **self.HTMX,
        )
        self.assertTrue(BaserequestFile.objects.filter(pk=their_file.pk).exists())

    def test_base_16_owner_and_manager_keep_access(self):
        from base.models import BaserequestFile, ShiftRequestComment

        req = self._shift_request(self.report)
        comment, attachment = self._shift_comment(req, self.report)
        for persona in ("report", "manager_of_one"):
            r = self.client_as(persona).get(
                f"/view-shift-comment/{req.pk}/", **self.HTMX
            )
            self.assertEqual(r.status_code, 200, persona)
        self.client_as("manager_of_one").post(
            f"/delete-shift-comment-file/?ids={attachment.pk}"
            f"&shift_id={req.pk}&comment_id={comment.pk}",
            **self.HTMX,
        )
        self.assertFalse(BaserequestFile.objects.filter(pk=attachment.pk).exists())
        self.client_as("report").post(
            f"/shift-request-delete-comment/{comment.pk}/", **self.HTMX
        )
        self.assertFalse(ShiftRequestComment.objects.filter(pk=comment.pk).exists())

    def test_base_16_work_type_comments_closed_to_unrelated_employee(self):
        from base.models import WorkTypeRequestComment

        req = self._work_type_request(self.colleague)
        comment = WorkTypeRequestComment.objects.create(
            request_id=req, employee_id=self.colleague, comment="private"
        )
        client = self.client_as("employee")
        self.assertDenied(client.get(f"/view-work-type-comment/{req.pk}/", **self.HTMX))
        self.assertDenied(
            client.get(f"/worktype-request-add-comment/{req.pk}/", **self.HTMX)
        )
        client.post(f"/worktype-request-delete-comment/{comment.pk}/", **self.HTMX)
        self.assertTrue(WorkTypeRequestComment.objects.filter(pk=comment.pk).exists())

    # BASE-17
    def _mail_servers(self):
        from base.models import DynamicEmailConfiguration

        old = DynamicEmailConfiguration.objects.create(
            host="old.example",
            port=25,
            from_email="old@example.test",
            username="old",
            password="x",
            company_id=self.company_a,
            is_primary=True,
        )
        new = DynamicEmailConfiguration.objects.create(
            host="new.example",
            port=25,
            from_email="new@example.test",
            username="new",
            password="x",
            company_id=self.company_b,
        )
        return old, new

    def test_base_17_employee_cannot_replace_the_primary_mail_server(self):
        from base.models import DynamicEmailConfiguration

        old, new = self._mail_servers()
        self.client_as("employee").post(
            "/replace-primary-mail/", {"replace_mail": new.pk}
        )
        self.assertTrue(DynamicEmailConfiguration.objects.filter(pk=old.pk).exists())
        old.refresh_from_db()
        self.assertTrue(old.is_primary)

    def test_base_17_replacing_keeps_the_new_primary_and_drops_the_old(self):
        from base.models import DynamicEmailConfiguration

        old, new = self._mail_servers()
        # Replacing the primary mail server is for superusers only.
        self.hr_user.is_superuser = True
        self.hr_user.save()
        self.client_as("hr_manager").post(
            "/replace-primary-mail/", {"replace_mail": new.pk}
        )
        self.assertFalse(DynamicEmailConfiguration.objects.filter(pk=old.pk).exists())
        new.refresh_from_db()
        self.assertTrue(new.is_primary)

    # BASE-19
    def test_base_19_employee_cannot_change_history_tracking(self):
        from horilla_audit.models import HistoryTrackingFields

        before = list(
            HistoryTrackingFields.objects.values_list("pk", "work_info_track")
        )
        self.client_as("employee").post("/history-field-settings/", {})
        self.assertEqual(
            before,
            list(HistoryTrackingFields.objects.values_list("pk", "work_info_track")),
        )

    def test_base_19_permission_holder_keeps_access(self):
        grant_app_permissions(self.hr_user, ["horilla_audit"])
        r = self.client_as("hr_manager").post(
            "/history-field-settings/", {"work_info_track": "on"}, **self.HTMX
        )
        self.assertEqual(r.status_code, 200)


class KanbanStreamD(SecurityProofCase):
    """FW-08 (the shared board), LEAVE-16 (offboarding), REC-23 (onboarding)."""

    HTMX_POST = {"HTTP_HX_REQUEST": "true"}

    def _move(self, persona, url, group, ids):
        return self.client_as(persona).post(
            url,
            {
                "kanban_action": "move-item",
                "groupId": group.pk,
                "order": json.dumps([i.pk for i in ids]),
            },
            **self.HTMX,
        )

    # --- offboarding
    def _offboarding(self):
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        off = Offboarding.objects.create(
            title="Exit D", description="x", company_id=self.company_a
        )
        off.managers.add(self.manager)
        notice = OffboardingStage.objects.get(offboarding_id=off, type="notice_period")
        handover = OffboardingStage.objects.create(
            title="Handover", type="handover", offboarding_id=off
        )
        archived = OffboardingStage.objects.get(offboarding_id=off, type="archived")
        oe = OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=notice
        )
        return off, notice, handover, archived, oe

    def test_leave_16_employee_cannot_move_offboarding_cards(self):
        from django.urls import reverse

        off, notice, handover, _archived, oe = self._offboarding()
        url = reverse("get-offboarding-kanban-stage", kwargs={"pk": off.pk})
        r = self._move("employee", url, handover, [oe])
        self.assertIn(r.status_code, (200, 400, 403))
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, notice)

    def test_leave_16_employee_does_not_see_other_leavers_on_the_board(self):
        from django.urls import reverse

        off, _n, _h, _a, _oe = self._offboarding()
        r = self.client_as("employee").get(
            reverse("get-offboarding-kanban-stage", kwargs={"pk": off.pk}),
            **self.HTMX,
        )
        self.assertNotLeaked(r, self.report.get_full_name())

    def test_leave_16_manager_moves_but_not_into_archived(self):
        from django.urls import reverse

        off, _notice, handover, archived, oe = self._offboarding()
        url = reverse("get-offboarding-kanban-stage", kwargs={"pk": off.pk})
        self._move("manager_of_one", url, handover, [oe])
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, handover)
        self._move("manager_of_one", url, archived, [oe])
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, handover)

    def test_leave_16_required_tasks_block_the_move_on_the_server(self):
        from django.urls import reverse

        from offboarding.models import EmployeeTask, OffboardingTask

        off, notice, handover, _archived, oe = self._offboarding()
        task = OffboardingTask.objects.create(
            title="Return laptop", stage_id=notice, is_required=True
        )
        with acting_as(self.hr_user):
            EmployeeTask.objects.create(employee_id=oe, task_id=task, status="todo")
        url = reverse("get-offboarding-kanban-stage", kwargs={"pk": off.pk})
        self._move("manager_of_one", url, handover, [oe])
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, notice)
        EmployeeTask.objects.filter(employee_id=oe).update(status="completed")
        self._move("manager_of_one", url, handover, [oe])
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, handover)

    def test_leave_16_permission_holder_keeps_access(self):
        from django.urls import reverse

        off, _notice, handover, _archived, oe = self._offboarding()
        url = reverse("get-offboarding-kanban-stage", kwargs={"pk": off.pk})
        self._move("hr_manager", url, handover, [oe])
        oe.refresh_from_db()
        self.assertEqual(oe.stage_id, handover)

    # --- onboarding
    def _onboarding(self):
        from horilla.testkit.factories import make_candidate, make_recruitment
        from onboarding.models import CandidateStage, OnboardingStage

        rec = make_recruitment(company=self.company_a, title="Onboard D")
        first = OnboardingStage.objects.create(
            stage_title="Docs", recruitment_id=rec, sequence=1
        )
        second = OnboardingStage.objects.create(
            stage_title="Welcome", recruitment_id=rec, sequence=2
        )
        candidate = make_candidate(
            recruitment=rec, email="d.candidate@test.horilla", name="Dee Candidate"
        )
        CandidateStage.objects.create(candidate_id=candidate, onboarding_stage_id=first)
        return rec, first, second, candidate

    def _stage_of(self, candidate):
        from onboarding.models import CandidateStage

        return CandidateStage.objects.get(candidate_id=candidate).onboarding_stage_id

    def test_rec_23_employee_cannot_open_or_move_onboarding_cards(self):
        from django.urls import reverse

        from onboarding.models import OnboardingCandidate

        rec, first, second, candidate = self._onboarding()
        url = reverse("candidate-card-cbv-onboarding", kwargs={"pk": rec.pk})
        self.assertNotLeaked(
            self.client_as("employee").get(url, **self.HTMX), "Dee Candidate"
        )
        mover = OnboardingCandidate.objects.get(pk=candidate.pk)
        self._move("employee", url, second, [mover])
        self.assertEqual(self._stage_of(candidate), first)

    def test_rec_23_stage_manager_moves_and_required_tasks_hold(self):
        from django.urls import reverse

        from onboarding.models import OnboardingCandidate, OnboardingTask

        rec, first, second, candidate = self._onboarding()
        first.employee_id.add(self.manager)
        task = OnboardingTask.objects.create(
            task_title="Sign contract", stage_id=first, is_required=True
        )
        task.candidates.add(candidate)
        url = reverse("candidate-card-cbv-onboarding", kwargs={"pk": rec.pk})
        mover = OnboardingCandidate.objects.get(pk=candidate.pk)
        self._move("manager_of_one", url, second, [mover])
        self.assertEqual(self._stage_of(candidate), first)
        from onboarding.models import CandidateTask

        CandidateTask.objects.create(
            candidate_id=candidate,
            stage_id=first,
            onboarding_task_id=task,
            status="done",
        )
        self._move("manager_of_one", url, second, [mover])
        self.assertEqual(self._stage_of(candidate), second)

    def test_rec_23_permission_holder_keeps_access(self):
        from django.urls import reverse

        from onboarding.models import OnboardingCandidate

        rec, _first, second, candidate = self._onboarding()
        url = reverse("candidate-card-cbv-onboarding", kwargs={"pk": rec.pk})
        mover = OnboardingCandidate.objects.get(pk=candidate.pk)
        self._move("hr_manager", url, second, [mover])
        self.assertEqual(self._stage_of(candidate), second)

    # --- the shared default
    def test_fw_08_a_board_without_its_own_rule_needs_the_change_permission(self):
        from django.test import RequestFactory

        from horilla_views.generic.cbv.kanban import HorillaKanbanView
        from offboarding.models import OffboardingEmployee

        class Board(HorillaKanbanView):
            model = OffboardingEmployee

        request = RequestFactory().get("/")
        view = Board()
        request.user = self.employee_user
        view.request = request
        self.assertFalse(view.has_kanban_change_permission())
        grant_app_permissions(self.hr_user, ["offboarding"])
        request.user = self.hr_user
        self.assertTrue(view.has_kanban_change_permission())


class LeaveOffboardingStreamD(SecurityProofCase):
    def _leave(self, employee, status="requested"):
        from horilla.testkit.factories import make_leave_request, make_leave_type

        leave_type = make_leave_type("D Annual")
        return make_leave_request(
            employee=employee,
            leave_type=leave_type,
            start_date=TODAY + datetime.timedelta(days=10),
            end_date=TODAY + datetime.timedelta(days=10),
            status=status,
        )

    # LEAVE-09
    def test_leave_09_user_bulk_delete_only_removes_own_requests(self):
        from django.urls import reverse

        from leave.models import LeaveRequest

        mine = self._leave(self.employee)
        theirs = self._leave(self.colleague)
        self.client_as("employee").post(
            reverse("user-request-bulk-delete"),
            {"ids": json.dumps([mine.pk, theirs.pk])},
            **self.HTMX,
        )
        self.assertFalse(LeaveRequest.objects.filter(pk=mine.pk).exists())
        self.assertTrue(LeaveRequest.objects.filter(pk=theirs.pk).exists())

    def test_leave_09_manager_bulk_delete_is_per_request(self):
        from django.urls import reverse

        from leave.models import LeaveRequest

        managed = self._leave(self.report)
        foreign = self._leave(self.colleague)
        self.client_as("manager_of_one").post(
            reverse("leave-request-bulk-delete"),
            {"ids": json.dumps([managed.pk, foreign.pk])},
            **self.HTMX,
        )
        self.assertFalse(LeaveRequest.objects.filter(pk=managed.pk).exists())
        self.assertTrue(LeaveRequest.objects.filter(pk=foreign.pk).exists())

    # offboarding fixtures
    def _offboarding(self):
        from offboarding.models import (
            EmployeeTask,
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
            OffboardingTask,
        )

        off = Offboarding.objects.create(
            title="Exit D2", description="x", company_id=self.company_a
        )
        stage = OffboardingStage.objects.get(offboarding_id=off, type="notice_period")
        task = OffboardingTask.objects.create(title="Hand over keys", stage_id=stage)
        victim = OffboardingEmployee.objects.create(
            employee_id=self.colleague, stage_id=stage
        )
        own = OffboardingEmployee.objects.create(
            employee_id=self.employee, stage_id=stage
        )
        with acting_as(self.hr_user):
            victim_task = EmployeeTask.objects.create(
                employee_id=victim, task_id=task, status="todo"
            )
            own_task = EmployeeTask.objects.create(
                employee_id=own, task_id=task, status="todo"
            )
        return off, stage, task, victim, own, victim_task, own_task

    def _set_status(self, persona, stage, oe, task, status="completed"):
        from django.urls import reverse

        return self.client_as(persona).post(
            reverse("update-task-status"),
            {
                "stage_id": stage.pk,
                "employee_ids": oe.pk,
                "task_id": task.pk,
                "task_status": status,
            },
            **self.HTMX,
        )

    # LEAVE-17
    def test_leave_17_a_leaver_cannot_change_someone_elses_task_status(self):
        _off, stage, task, victim, _own, victim_task, _own_task = self._offboarding()
        self._set_status("employee", stage, victim, task)
        victim_task.refresh_from_db()
        self.assertEqual(victim_task.status, "todo")

    def test_leave_17_an_ordinary_employee_is_refused(self):
        _off, stage, task, victim, _own, victim_task, _own_task = self._offboarding()
        self._set_status("report", stage, victim, task)
        victim_task.refresh_from_db()
        self.assertEqual(victim_task.status, "todo")

    def test_leave_17_invalid_status_is_refused(self):
        off, stage, task, victim, _own, victim_task, _own_task = self._offboarding()
        off.managers.add(self.manager)
        self._set_status("manager_of_one", stage, victim, task, status="bogus")
        victim_task.refresh_from_db()
        self.assertEqual(victim_task.status, "todo")

    def test_leave_17_leaver_manager_and_permission_holder_keep_access(self):
        off, stage, task, victim, own, victim_task, own_task = self._offboarding()
        self._set_status("employee", stage, own, task, "in_progress")
        own_task.refresh_from_db()
        self.assertEqual(own_task.status, "in_progress")
        off.managers.add(self.manager)
        self._set_status("manager_of_one", stage, victim, task, "stuck")
        victim_task.refresh_from_db()
        self.assertEqual(victim_task.status, "stuck")
        self._set_status("hr_manager", stage, victim, task, "completed")
        victim_task.refresh_from_db()
        self.assertEqual(victim_task.status, "completed")

    # LEAVE-18
    def _note(self, oe, stage):
        from offboarding.models import OffboardingNote

        return OffboardingNote.objects.create(
            employee_id=oe,
            stage_id=stage,
            description="HR-only remark",
            note_by=self.hr,
        )

    def test_leave_18_unrelated_employee_cannot_read_write_or_delete_notes(self):
        from django.urls import reverse

        from offboarding.models import OffboardingNote

        _off, stage, _task, victim, _own, _vt, _ot = self._offboarding()
        note = self._note(victim, stage)
        client = self.client_as("report")
        r = client.get(
            reverse("view-offboarding-note", kwargs={"employee_id": victim.pk}),
            **self.HTMX,
        )
        self.assertNotLeaked(r, "HR-only remark")
        client.post(
            f"{reverse('add-offboarding-note')}?employee_id={victim.pk}",
            {"description": "planted"},
            **self.HTMX,
        )
        client.post(
            reverse("offboarding-note-delete", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertEqual(
            list(OffboardingNote.objects.values_list("description", flat=True)),
            ["HR-only remark"],
        )

    def test_leave_18_a_manager_of_another_offboarding_cannot_delete(self):
        from django.urls import reverse

        from offboarding.models import Offboarding, OffboardingNote

        _off, stage, _task, victim, _own, _vt, _ot = self._offboarding()
        note = self._note(victim, stage)
        elsewhere = Offboarding.objects.create(
            title="Elsewhere", description="x", company_id=self.company_a
        )
        elsewhere.managers.add(self.manager)
        self.client_as("manager_of_one").post(
            reverse("offboarding-note-delete", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertTrue(OffboardingNote.objects.filter(pk=note.pk).exists())

    def test_leave_18_offboarding_manager_and_permission_holder_keep_access(self):
        from django.urls import reverse

        from offboarding.models import OffboardingNote

        off, stage, _task, victim, _own, _vt, _ot = self._offboarding()
        off.managers.add(self.manager)
        note = self._note(victim, stage)
        r = self.client_as("manager_of_one").get(
            reverse("view-offboarding-note", kwargs={"employee_id": victim.pk}),
            **self.HTMX,
        )
        self.assertIn("HR-only remark", r.content.decode())
        self.client_as("manager_of_one").post(
            f"{reverse('add-offboarding-note')}?employee_id={victim.pk}",
            {"description": "a manager note"},
            **self.HTMX,
        )
        self.assertTrue(
            OffboardingNote.objects.filter(description="a manager note").exists()
        )
        self.client_as("hr_manager").post(
            reverse("offboarding-note-delete", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertFalse(OffboardingNote.objects.filter(pk=note.pk).exists())


class PayrollStreamD(SecurityProofCase):
    # PAY-07
    def _reimbursement(self, employee, title):
        from payroll.models.models import Reimbursement, ReimbursementMultipleAttachment

        with acting_as(self.payroll_user):
            reimbursement = Reimbursement.objects.create(
                title=title,
                type="reimbursement",
                employee_id=employee,
                allowance_on=TODAY,
                amount=10,
                attachment=txt(f"{title}-main.txt"),
            )
        attachment = ReimbursementMultipleAttachment.objects.create(
            attachment=txt(f"{title}.txt")
        )
        reimbursement.other_attachments.add(attachment)
        return reimbursement, attachment

    def test_pay_07_attachment_delete_stays_inside_the_named_reimbursement(self):
        from django.urls import reverse

        from payroll.models.models import ReimbursementMultipleAttachment as Att

        mine, my_file = self._reimbursement(self.employee, "mine")
        _theirs, their_file = self._reimbursement(self.colleague, "theirs")
        client, url = self.client_as("employee"), reverse(
            "delete-attachments", kwargs={"_reimbursement_id": mine.pk}
        )
        # The page reads the ids from the address.
        response = client.post(url, query_params={"ids": [their_file.pk]}, **self.HTMX)
        self.assertNotEqual(response.status_code, 405)
        self.assertTrue(Att.objects.filter(pk=their_file.pk).exists())
        self.assertTrue(Att.objects.filter(pk=my_file.pk).exists())
        client.post(url, query_params={"ids": [my_file.pk]}, **self.HTMX)
        self.assertFalse(Att.objects.filter(pk=my_file.pk).exists())

    def test_pay_07_a_missing_reimbursement_is_refused_and_owner_keeps_access(self):
        from django.urls import reverse

        from payroll.models.models import ReimbursementMultipleAttachment as Att

        mine, my_file = self._reimbursement(self.employee, "mine")
        _theirs, their_file = self._reimbursement(self.colleague, "theirs")
        r = self.client_as("employee").post(
            reverse("delete-attachments", kwargs={"_reimbursement_id": 987654})
            + f"?ids={their_file.pk}",
            **self.HTMX,
        )
        self.assertTrue(Att.objects.filter(pk=their_file.pk).exists())
        self.assertNotEqual(r.status_code, 500)
        self.client_as("employee").post(
            reverse("delete-attachments", kwargs={"_reimbursement_id": mine.pk})
            + f"?ids={my_file.pk}",
            **self.HTMX,
        )
        self.assertFalse(Att.objects.filter(pk=my_file.pk).exists())

    # PAY-11
    def _loan_data(self, **extra):
        data = {
            "title": "Laptop advance",
            "description": "advance against salary",
            "employee_id": self.colleague.pk,
            "loan_amount": 1000,
            "provided_date": TODAY.isoformat(),
            "installments": 4,
            "installment_amount": 250,
            "installment_start_date": TODAY.isoformat(),
        }
        data.update(extra)
        return data

    def test_pay_11_view_permission_alone_cannot_create_loans(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse

        from payroll.models.models import LoanAccount

        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="view_loanaccount")
        )
        for name in (
            "loan-create-form",
            "advanced-salary-create-form",
            "fine-create-form",
        ):
            self.client_as("employee").post(
                reverse(name), self._loan_data(), **self.HTMX
            )
        self.assertFalse(LoanAccount.objects.exists())

    def test_pay_11_view_permission_alone_cannot_edit_a_loan(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse

        from payroll.models.models import LoanAccount

        loan = LoanAccount.objects.create(
            title="Existing",
            employee_id=self.colleague,
            loan_amount=500,
            provided_date=TODAY,
            installments=2,
            installment_amount=250,
            installment_start_date=TODAY,
        )
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="view_loanaccount")
        )
        self.client_as("employee").post(
            reverse("loan-edit-form", kwargs={"pk": loan.pk}),
            self._loan_data(title="Rewritten", loan_amount=1),
            **self.HTMX,
        )
        loan.refresh_from_db()
        self.assertEqual(loan.title, "Existing")

    def test_pay_11_negative_amounts_are_rejected(self):
        from django.urls import reverse

        from payroll.models.models import LoanAccount

        self.client_as("payroll_manager").post(
            reverse("loan-create-form"),
            self._loan_data(loan_amount=-1000, installment_amount=-250),
            **self.HTMX,
        )
        self.assertFalse(LoanAccount.objects.exists())

    def test_pay_11_payroll_manager_keeps_access(self):
        from django.urls import reverse

        from payroll.models.models import LoanAccount

        self.client_as("payroll_manager").post(
            reverse("loan-create-form"), self._loan_data(), **self.HTMX
        )
        self.assertTrue(LoanAccount.objects.filter(title="Laptop advance").exists())

    def test_pay_07_a_manager_of_someone_else_cannot_delete_attachments(self):
        from django.urls import reverse

        from payroll.models.models import ReimbursementMultipleAttachment as Att

        theirs, their_file = self._reimbursement(self.colleague, "theirs")
        response = self.client_as("manager_of_one").post(
            reverse("delete-attachments", kwargs={"_reimbursement_id": theirs.pk}),
            query_params={"ids": [their_file.pk]},
            **self.HTMX,
        )
        self.assertNotEqual(response.status_code, 405)
        self.assertTrue(Att.objects.filter(pk=their_file.pk).exists())


class PmsHelpdeskStreamD(SecurityProofCase):
    def _objective(self):
        from pms.models import (
            EmployeeKeyResult,
            EmployeeObjective,
            KeyResult,
            Objective,
        )

        kr = KeyResult.objects.create(
            company_id=self.company_a,
            title="KR",
            description="kr",
            progress_type="%",
            duration=30,
        )
        obj = Objective.objects.create(
            title="Q1 revenue",
            description="desc",
            duration=30,
            company_id=self.company_a,
        )
        obj.managers.add(self.manager)
        obj.assignees.add(self.report)
        obj.key_result_id.add(kr)
        emp_obj = EmployeeObjective.objects.create(
            objective_id=obj,
            employee_id=self.report,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        ekr = EmployeeKeyResult.objects.create(
            employee_objective_id=emp_obj,
            key_result_id=kr,
            start_value=0,
            current_value=0,
            target_value=10,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        return emp_obj, ekr

    # PMS-08 (anonymous feedback edit): the owner check is in place
    def test_pms_08_only_the_author_or_a_permission_holder_edits_anonymous_feedback(
        self,
    ):
        from django.urls import reverse

        from pms.models import AnonymousFeedback

        feedback = AnonymousFeedback.objects.create(
            feedback_subject="Original",
            feedback_description="x",
            based_on="general",
            anonymous_feedback_id=self.colleague_user.pk,
        )
        data = {
            "feedback_subject": "Rewritten",
            "feedback_description": "x",
            "based_on": "general",
        }
        self.client_as("employee").post(
            reverse("edit-anonymous-feedback", kwargs={"pk": feedback.pk}),
            data,
            **self.HTMX,
        )
        feedback.refresh_from_db()
        self.assertEqual(feedback.feedback_subject, "Original")
        self.client_as("colleague").post(
            reverse("edit-anonymous-feedback", kwargs={"pk": feedback.pk}),
            data,
            **self.HTMX,
        )
        feedback.refresh_from_db()
        self.assertEqual(feedback.feedback_subject, "Rewritten")
        self.assertEqual(
            str(feedback.anonymous_feedback_id), str(self.colleague_user.pk)
        )

    # PMS-11
    def _kr_status(self, persona, emp_obj, ekr, status):
        from django.urls import reverse

        return self.client_as(persona).post(
            reverse(
                "objective-detailed-view-key-result-status",
                kwargs={"obj_id": emp_obj.pk, "kr_id": ekr.pk},
            ),
            {"key_result_status": status},
            **self.HTMX,
        )

    def test_pms_11_unrelated_employee_cannot_set_key_result_status(self):
        emp_obj, ekr = self._objective()
        self._kr_status("employee", emp_obj, ekr, "At Risk")
        ekr.refresh_from_db()
        self.assertEqual(ekr.status, "Not Started")

    def test_pms_11_unknown_status_value_is_refused(self):
        emp_obj, ekr = self._objective()
        self._kr_status("manager_of_one", emp_obj, ekr, "<b>pwned</b>")
        ekr.refresh_from_db()
        self.assertEqual(ekr.status, "Not Started")

    def test_pms_11_owner_and_manager_keep_access(self):
        emp_obj, ekr = self._objective()
        self._kr_status("manager_of_one", emp_obj, ekr, "At Risk")
        ekr.refresh_from_db()
        self.assertEqual(ekr.status, "At Risk")
        self._kr_status("report", emp_obj, ekr, "On Track")
        ekr.refresh_from_db()
        self.assertEqual(ekr.status, "On Track")

    def test_pms_11_objective_status_is_validated_and_fails_closed(self):
        from django.urls import reverse

        emp_obj, _ekr = self._objective()
        url = reverse(
            "objective-detailed-view-objective-status", kwargs={"id": emp_obj.pk}
        )
        self.client_as("report").post(
            url, {"objective_status": "<i>x</i>"}, **self.HTMX
        )
        emp_obj.refresh_from_db()
        self.assertEqual(emp_obj.status, "Not Started")
        missing = reverse(
            "objective-detailed-view-objective-status", kwargs={"id": 987654}
        )
        self.assertNotEqual(
            self.client_as("employee")
            .post(missing, {"objective_status": "Closed"}, **self.HTMX)
            .status_code,
            500,
        )

    # PMS-31 / PMS-32 (helpdesk comments)
    def _ticket(self, owner, assigned=()):
        from helpdesk.models import Comment, Ticket, TicketType

        ttype = TicketType.objects.create(title="D", type="suggestion", prefix="DDD")
        ticket = Ticket.objects.create(
            title="Private",
            employee_id=owner,
            ticket_type=ttype,
            description="d",
            assigning_type="individual",
            raised_on=str(owner.pk),
        )
        ticket.assigned_to.add(*assigned)
        comment = Comment.objects.create(
            ticket=ticket, employee_id=owner, comment="sensitive"
        )
        return ticket, comment

    def test_pms_31_assignee_of_an_unrelated_ticket_cannot_delete_a_comment(self):
        from django.urls import reverse

        from helpdesk.models import Comment, Ticket, TicketType

        _ticket, comment = self._ticket(self.colleague)
        ttype = TicketType.objects.create(title="D2", type="suggestion", prefix="DD2")
        # A ticket whose id equals the comment's id, assigned to the attacker:
        # the old check read the comment id as a ticket id.
        decoy = Ticket.objects.create(
            pk=comment.pk + 1000,
            title="Decoy",
            employee_id=self.report,
            ticket_type=ttype,
            description="d",
            assigning_type="individual",
            raised_on=str(self.report.pk),
        )
        decoy.assigned_to.add(self.employee)
        Comment.objects.filter(pk=comment.pk).update(id=decoy.pk)
        self.client_as("employee").post(
            reverse("comment-delete", kwargs={"comment_id": decoy.pk}), **self.HTMX
        )
        self.assertTrue(Comment.objects.filter(pk=decoy.pk).exists())

    def test_pms_31_author_and_permission_holder_keep_access(self):
        from django.urls import reverse

        from helpdesk.models import Comment

        _t, mine = self._ticket(self.report)
        self.client_as("report").post(
            reverse("comment-delete", kwargs={"comment_id": mine.pk}), **self.HTMX
        )
        self.assertFalse(Comment.objects.filter(pk=mine.pk).exists())
        _t2, other = self._ticket(self.colleague)
        grant_app_permissions(self.hr_user, ["helpdesk"])
        self.client_as("hr_manager").post(
            reverse("comment-delete", kwargs={"comment_id": other.pk}), **self.HTMX
        )
        self.assertFalse(Comment.objects.filter(pk=other.pk).exists())

    def test_pms_32_api_comment_update_cannot_move_or_reassign_the_comment(self):
        from rest_framework.test import APIClient

        ticket, comment = self._ticket(self.report)
        other_ticket, _other_comment = self._ticket(self.colleague)
        api = APIClient()
        api.force_authenticate(user=self.report_user)
        r = api.put(
            f"/api/helpdesk/comment/{comment.pk}/",
            {
                "comment": "edited",
                "ticket_id": other_ticket.pk,
                "employee_id_write": self.colleague.pk,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content[:300])
        comment.refresh_from_db()
        self.assertEqual(comment.comment, "edited")
        self.assertEqual(comment.ticket_id, ticket.pk)
        self.assertEqual(comment.employee_id_id, self.report.pk)

    def test_pms_32_api_comment_update_by_someone_else_is_refused(self):
        from rest_framework.test import APIClient

        _ticket, comment = self._ticket(self.colleague)
        api = APIClient()
        api.force_authenticate(user=self.employee_user)
        r = api.put(
            f"/api/helpdesk/comment/{comment.pk}/", {"comment": "x"}, format="json"
        )
        self.assertEqual(r.status_code, 403)

    # PMS-54 (timesheet updates are scoped)
    def test_pms_54_unrelated_employee_cannot_edit_or_delete_a_timesheet(self):
        from django.urls import reverse

        from project.models import Project, Task, TimeSheet

        project = Project.objects.create(
            title="P", status="new", start_date=TODAY, description="d"
        )
        Project.objects.filter(pk=project.pk).update(company_id=self.company_a)
        project.refresh_from_db()
        task = Task.objects.create(
            title="T",
            project=project,
            stage=project.project_stages.first(),
            description="d",
        )
        sheet = TimeSheet.objects.create(
            project_id=project,
            task_id=task,
            employee_id=self.colleague,
            date=TODAY,
            time_spent="01:00",
            description="mine",
        )
        self.client_as("employee").post(
            reverse("update-timesheet-task", kwargs={"timesheet_id": sheet.pk}),
            {
                "time_spent": "09:00",
                "description": "hijacked",
                "date": TODAY.isoformat(),
            },
            **self.HTMX,
        )
        self.client_as("employee").post(
            reverse("time-sheet-bulk-delete"),
            {"ids": json.dumps([sheet.pk])},
            **self.HTMX,
        )
        sheet.refresh_from_db()
        self.assertEqual(sheet.description, "mine")


class RecruitmentStreamD(SecurityProofCase):
    HTMX_JSON = {"HTTP_HX_REQUEST": "true"}

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from recruitment.models import RecruitmentGeneralSetting

        RecruitmentGeneralSetting.objects.create(
            company_id=cls.company_a, candidate_self_tracking=True
        )

    def _rec(self, title="Rec D"):
        from horilla.testkit.factories import make_job_position, make_recruitment

        # (job position, start date) is unique, so each recruitment gets its own
        return make_recruitment(
            company=self.company_a,
            title=title,
            job_position=make_job_position(title=f"Position {title}"),
        )

    def _candidate(self, rec, email, name="Cand D"):
        from horilla.testkit.factories import make_candidate
        from recruitment.models import Stage

        stage = Stage.objects.filter(recruitment_id=rec).first()
        return make_candidate(recruitment=rec, email=email, name=name, stage=stage)

    def _candidate_session(self, candidate):
        from django.test import Client

        client = Client(raise_request_exception=False)
        session = client.session
        session["candidate_id"] = candidate.pk
        session.save()
        return client

    def _note(self, candidate, by=None):
        from recruitment.models import StageNote

        return StageNote.objects.create(
            candidate_id=candidate,
            stage_id=candidate.stage_id,
            description="recruiter note",
            updated_by=by,
        )

    # REC-05
    def test_rec_05_application_form_cannot_bind_converted_employee(self):
        from django.urls import reverse

        from recruitment.models import Candidate

        rec = self._rec("Open D")
        rec.is_published = True
        rec.optional_resume = True
        rec.optional_profile_image = True
        rec.save()
        from django.contrib.messages import get_messages

        response = self.client_as("anonymous").post(
            f"{reverse('application-form')}?recruitmentId={rec.pk}",
            {
                "name": "Applicant Dee",
                "email": "dee@test.horilla",
                "mobile": "9999999999",
                "recruitment_id": rec.pk,
                "job_position_id": rec.job_position_id.pk,
                "gender": "female",
                "referral_source": "job_board",
                "converted_employee_id": self.colleague.pk,
                "converted": "on",
            },
        )
        applicant = Candidate.objects.filter(email="dee@test.horilla").first()
        self.assertIsNotNone(
            applicant,
            f"the application was not saved: "
            f"{[str(m) for m in get_messages(response.wsgi_request)]}",
        )
        self.assertIsNone(applicant.converted_employee_id)
        self.assertFalse(applicant.converted)

    def test_rec_05_application_form_has_no_relational_fields_to_bind(self):
        from recruitment.forms import ApplicationForm

        self.assertNotIn("converted_employee_id", ApplicationForm.base_fields)
        self.assertNotIn("converted", ApplicationForm.base_fields)

    # REC-06
    def test_rec_06_a_candidate_cannot_delete_another_candidates_or_recruiter_notes(
        self,
    ):
        from django.urls import reverse

        from recruitment.models import StageNote

        rec = self._rec()
        mine = self._candidate(rec, "mine@test.horilla", "Mine")
        theirs = self._candidate(rec, "theirs@test.horilla", "Theirs")
        theirs_note = self._note(theirs)
        recruiter_note = self._note(mine, by=self.hr)
        client = self._candidate_session(mine)
        for note in (theirs_note, recruiter_note):
            client.post(
                reverse("note-delete-individual", kwargs={"note_id": note.pk}),
                **self.HTMX,
            )
        self.assertEqual(StageNote.objects.count(), 2)

    def test_rec_06_unrelated_employee_cannot_delete_a_note(self):
        from django.urls import reverse

        from recruitment.models import StageNote

        rec = self._rec()
        note = self._note(self._candidate(rec, "n@test.horilla"), by=self.hr)
        self.client_as("employee").post(
            reverse("note-delete-individual", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertTrue(StageNote.objects.filter(pk=note.pk).exists())

    def test_rec_06_stage_manager_and_the_candidate_keep_access(self):
        from django.urls import reverse

        from recruitment.models import StageNote

        rec = self._rec()
        candidate = self._candidate(rec, "n2@test.horilla")
        candidate.stage_id.stage_managers.add(self.manager)
        note = self._note(candidate, by=self.hr)
        self.client_as("manager_of_one").post(
            reverse("note-delete-individual", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertFalse(StageNote.objects.filter(pk=note.pk).exists())
        own = self._note(candidate)
        self._candidate_session(candidate).post(
            reverse("note-delete-individual", kwargs={"note_id": own.pk}), **self.HTMX
        )
        self.assertFalse(StageNote.objects.filter(pk=own.pk).exists())

    # REC-07
    def test_rec_07_candidate_upload_cannot_set_status_or_retarget_the_document(self):
        from django.urls import reverse

        from recruitment.models import CandidateDocument

        rec = self._rec()
        mine = self._candidate(rec, "up@test.horilla", "Uploader")
        other = self._candidate(rec, "other@test.horilla", "Other")
        document = CandidateDocument.objects.create(
            title="Passport copy", candidate_id=mine, status="requested"
        )
        r = self._candidate_session(mine).post(
            reverse("candidate-file-upload", kwargs={"id": document.pk}),
            {
                "document": txt("passport.txt"),
                "status": "approved",
                "candidate_id": other.pk,
                "title": "Renamed",
            },
            **self.HTMX,
        )
        self.assertNotEqual(r.status_code, 500, r.content[:300])
        document.refresh_from_db()
        self.assertEqual(document.status, "requested")
        self.assertEqual(document.candidate_id_id, mine.pk)
        self.assertEqual(document.title, "Passport copy")
        self.assertTrue(document.document)

    # REC-09
    def test_rec_09_unrelated_employee_cannot_add_files_to_a_note(self):
        from django.urls import reverse

        rec = self._rec()
        candidate = self._candidate(rec, "f@test.horilla")
        note = self._note(candidate, by=self.hr)
        for name in ("add-more-files", "add-more-files-individual"):
            self.client_as("employee").post(
                reverse(name, kwargs={"id": note.pk}), {"files": txt()}, **self.HTMX
            )
        self.assertEqual(note.stage_files.count(), 0)

    def test_rec_09_stage_manager_keeps_access(self):
        from django.urls import reverse

        rec = self._rec()
        candidate = self._candidate(rec, "f2@test.horilla")
        candidate.stage_id.stage_managers.add(self.manager)
        note = self._note(candidate, by=self.hr)
        self.client_as("manager_of_one").post(
            reverse("add-more-files", kwargs={"id": note.pk}),
            {"files": txt()},
            **self.HTMX,
        )
        self.assertEqual(note.stage_files.count(), 1)

    # REC-10
    def test_rec_10_unrelated_employee_cannot_create_retitle_or_delete_documents(self):
        from django.urls import reverse

        from recruitment.models import CandidateDocument

        rec = self._rec()
        candidate = self._candidate(rec, "doc@test.horilla")
        document = CandidateDocument.objects.create(
            title="Offer letter", candidate_id=candidate
        )
        client = self.client_as("employee")
        client.post(
            reverse("candidate-document-create", kwargs={"id": candidate.pk}),
            {"title": "Planted", "candidate_id": candidate.pk, "document": txt()},
            **self.HTMX,
        )
        client.post(
            reverse("candidate-update-document-title", kwargs={"id": document.pk}),
            {"title": "Defaced"},
            **self.HTMX,
        )
        client.post(
            reverse("candidate-document-delete", kwargs={"id": document.pk}),
            **self.HTMX,
        )
        self.assertEqual(CandidateDocument.objects.count(), 1)
        document.refresh_from_db()
        self.assertEqual(document.title, "Offer letter")

    def test_rec_10_permission_holder_keeps_access(self):
        from django.urls import reverse

        from recruitment.models import CandidateDocument

        rec = self._rec()
        candidate = self._candidate(rec, "doc2@test.horilla")
        document = CandidateDocument.objects.create(
            title="Offer letter", candidate_id=candidate
        )
        client = self.client_as("hr_manager")
        client.post(
            reverse("candidate-update-document-title", kwargs={"id": document.pk}),
            {"title": "Signed offer"},
            **self.HTMX,
        )
        document.refresh_from_db()
        self.assertEqual(document.title, "Signed offer")
        client.post(
            reverse("candidate-document-delete", kwargs={"id": document.pk}),
            **self.HTMX,
        )
        self.assertFalse(CandidateDocument.objects.filter(pk=document.pk).exists())

    # REC-15
    def _rec_payload(self, rec, **extra):
        data = {
            "title": rec.title,
            "description": "d",
            "vacancy": 2,
            "start_date": TODAY.isoformat(),
            "open_positions": [rec.job_position_id.pk],
            "recruitment_managers": [self.manager.pk],
            "company_id": self.company_a.pk,
        }
        data.update(extra)
        return data

    def test_rec_15_view_only_users_cannot_open_the_create_or_duplicate_form(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse

        rec = self._rec()
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="view_recruitment")
        )
        for url in (
            reverse("recruitment-create"),
            reverse("recruitment-duplicate", kwargs={"pk": rec.pk}),
        ):
            self.assertDenied(self.client_as("employee").get(url, **self.HTMX))

    def test_rec_15_a_recruitment_manager_cannot_hand_it_to_other_managers(self):
        from django.contrib.auth.models import Permission
        from django.urls import reverse

        from recruitment.models import Recruitment

        rec = self._rec()
        rec.recruitment_managers.add(self.manager)
        self.manager_user.user_permissions.add(
            Permission.objects.get(codename="view_recruitment")
        )
        self.client_as("manager_of_one").post(
            reverse("recruitment-update", kwargs={"pk": rec.pk}),
            self._rec_payload(
                rec,
                title="Edited by manager",
                recruitment_managers=[self.manager.pk, self.employee.pk],
                company_id=self.company_b.pk,
            ),
            **self.HTMX,
        )
        rec = Recruitment.objects.get(pk=rec.pk)
        self.assertEqual(
            set(rec.recruitment_managers.values_list("pk", flat=True)),
            {self.manager.pk},
        )
        self.assertEqual(rec.company_id_id, self.company_a.pk)

    def test_rec_15_posted_managers_and_company_are_replaced_by_the_saved_ones(self):
        from django.http import QueryDict
        from django.test import RequestFactory

        from recruitment.cbv.recruitment_view import RecruitmentForm

        rec = self._rec()
        rec.recruitment_managers.add(self.manager)
        posted = QueryDict(mutable=True)
        posted.setlist(
            "recruitment_managers", [str(self.manager.pk), str(self.employee.pk)]
        )
        posted["company_id"] = str(self.company_b.pk)
        posted["title"] = "Edited"
        request = RequestFactory().post("/")
        request.user = self.manager_user
        view = SimpleNamespace(request=request)
        locked = RecruitmentForm.locked_post_data(view, posted, rec)
        self.assertEqual(locked.getlist("recruitment_managers"), [str(self.manager.pk)])
        self.assertEqual(locked["company_id"], str(self.company_a.pk))
        self.assertEqual(locked["title"], "Edited")
        # a holder of change_recruitment may reassign them
        request.user = self.hr_user
        self.assertEqual(
            RecruitmentForm.locked_post_data(view, posted, rec).getlist(
                "recruitment_managers"
            ),
            [str(self.manager.pk), str(self.employee.pk)],
        )

    def test_rec_15_a_stranger_cannot_edit_and_hr_keeps_access(self):
        from django.urls import reverse

        rec = self._rec()
        self.assertDenied(
            self.client_as("employee").get(
                reverse("recruitment-update", kwargs={"pk": rec.pk}), **self.HTMX
            )
        )
        r = self.client_as("hr_manager").get(
            reverse("recruitment-update", kwargs={"pk": rec.pk}), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)
        r = self.client_as("hr_manager").get(reverse("recruitment-create"), **self.HTMX)
        self.assertEqual(r.status_code, 200)

    # REC-20
    def test_rec_20_employee_cannot_add_a_candidate_to_a_stage(self):
        from django.urls import reverse

        from recruitment.models import Candidate, Stage

        rec = self._rec()
        stage = Stage.objects.filter(recruitment_id=rec).first()
        url = f"{reverse('add-candidate-to-stage')}?stage_id={stage.pk}"
        self.assertDenied(self.client_as("employee").get(url, **self.HTMX))
        self.client_as("employee").post(
            url,
            {
                "name": "Planted",
                "email": "planted@test.horilla",
                "mobile": "9999999999",
                "gender": "male",
                "stage_id": stage.pk,
                "job_position_id": rec.job_position_id.pk,
            },
            **self.HTMX,
        )
        self.assertFalse(
            Candidate.objects.filter(email="planted@test.horilla").exists()
        )

    def test_rec_20_stage_manager_and_permission_holder_keep_access(self):
        from django.urls import reverse

        from recruitment.models import Stage

        rec = self._rec()
        stage = Stage.objects.filter(recruitment_id=rec).first()
        stage.stage_managers.add(self.manager)
        url = f"{reverse('add-candidate-to-stage')}?stage_id={stage.pk}"
        self.assertEqual(
            self.client_as("manager_of_one").get(url, **self.HTMX).status_code, 200
        )
        self.assertEqual(
            self.client_as("hr_manager").get(url, **self.HTMX).status_code, 200
        )

    def test_rec_20_saved_recruitment_and_stage_must_be_the_ones_managed(self):
        from types import SimpleNamespace

        from django.test import RequestFactory

        from recruitment.cbv.recruitment_view import AddCandidateFormView
        from recruitment.models import Stage

        mine = self._rec()
        other = self._rec("Not mine D")
        mine.recruitment_managers.add(self.manager)
        my_stage = Stage.objects.filter(recruitment_id=mine).first()
        other_stage = Stage.objects.filter(recruitment_id=other).first()
        request = RequestFactory().post("/")
        request.user = self.manager.employee_user_id
        view = SimpleNamespace(request=request)

        def form(recruitment, stage):
            return SimpleNamespace(
                instance=SimpleNamespace(recruitment_id=recruitment),
                cleaned_data={"stage_id": stage},
            )

        self.assertTrue(AddCandidateFormView.may_save(view, form(mine, my_stage)))
        # a stage of a recruitment the caller does not manage
        self.assertFalse(AddCandidateFormView.may_save(view, form(other, other_stage)))
        # a stage that does not belong to the recruitment the form was opened for
        self.assertFalse(AddCandidateFormView.may_save(view, form(mine, other_stage)))

    # REC-24
    def test_rec_24_onboarding_candidate_detail_is_scoped(self):
        from django.urls import reverse

        from onboarding.models import CandidateStage, OnboardingStage

        rec = self._rec("Onboard D2")
        stage = OnboardingStage.objects.create(
            stage_title="Docs", recruitment_id=rec, sequence=1
        )
        candidate = self._candidate(rec, "ob@test.horilla", "Onboardee Dee")
        CandidateStage.objects.create(candidate_id=candidate, onboarding_stage_id=stage)
        url = reverse("candidate-single-view", kwargs={"pk": candidate.pk})
        self.assertNotLeaked(
            self.client_as("employee").get(url, **self.HTMX), "Onboardee Dee"
        )
        # a manager of another recruitment's onboarding does not get in either
        other = self._rec("Elsewhere D")
        other.recruitment_managers.add(self.manager)
        self.assertNotLeaked(
            self.client_as("manager_of_one").get(url, **self.HTMX), "Onboardee Dee"
        )
        # the recruitment's own manager and HR do
        rec.recruitment_managers.add(self.manager)
        self.assertIn(
            "Onboardee Dee",
            self.client_as("manager_of_one").get(url, **self.HTMX).content.decode(),
        )
        self.assertIn(
            "Onboardee Dee",
            self.client_as("hr_manager").get(url, **self.HTMX).content.decode(),
        )

    def test_rec_06_staff_employee_with_a_candidate_session_is_judged_as_staff(self):
        from django.urls import reverse

        from recruitment.models import StageNote

        rec = self._rec()
        candidate = self._candidate(rec, "both@test.horilla")
        note = self._note(candidate)  # a candidate-written note
        client = self.client_as("employee")
        session = client.session
        session["candidate_id"] = candidate.pk
        session.save()
        client.post(
            reverse("note-delete-individual", kwargs={"note_id": note.pk}), **self.HTMX
        )
        self.assertTrue(StageNote.objects.filter(pk=note.pk).exists())

    def test_fw_08_recruitment_board_move_cannot_cross_recruitments(self):
        from django.urls import reverse

        from recruitment.models import Candidate, Stage

        rec_a = self._rec("Board A")
        rec_b = self._rec("Board B")
        candidate = self._candidate(rec_a, "mover@test.horilla")
        candidate.stage_id.stage_managers.add(self.manager)
        target = Stage.objects.filter(recruitment_id=rec_b).first()
        self.client_as("manager_of_one").post(
            reverse("candidate-card-cbv", kwargs={"pk": rec_b.pk}),
            {
                "kanban_action": "move-item",
                "groupId": target.pk,
                "order": json.dumps([candidate.pk]),
            },
            **self.HTMX,
        )
        self.assertEqual(
            Candidate.objects.get(pk=candidate.pk).stage_id.recruitment_id, rec_a
        )
