"""Record-level manager authorization (WS-C, release 2.5.2 Mediums).

Every refusal test asserts the SECURE behaviour; the matching legitimate actor
(owner, the person's real reporting manager, the recruitment or stage manager,
HR with the permission) keeps access in the same class. A "manager of one" only
manages ``report``: ``manager_of_one`` here is the persona from the harness.
"""

import datetime
import json
from unittest import mock

from django.contrib.messages import get_messages
from django.core import mail
from django.http import HttpResponse
from django.urls import reverse

from horilla.testkit.factories import (
    make_attendance,
    make_available_leave,
    make_candidate,
    make_employee,
    make_job_position,
    make_leave_request,
    make_leave_type,
    make_recruitment,
    make_stage,
)
from horilla.tests.security import test_pms_record_writes as pms_writes
from horilla.tests.security.base import SecurityProofCase, grant_app_permissions

TODAY = datetime.date.today()


def posts(case, persona, url, data=None, htmx=True):
    kwargs = case.HTMX if htmx else {}
    return case.client_as(persona).post(url, data or {}, **kwargs)


# --------------------------------------------------------------------------
# ATT-04, PAY-08
# --------------------------------------------------------------------------


class AttendanceRequestRejectTests(SecurityProofCase):
    def _request(self, employee, request_type="create_request", days_ago=2):
        from attendance.models import Attendance

        att = make_attendance(
            employee=employee,
            attendance_date=TODAY - datetime.timedelta(days=days_ago),
            validated=False,
        )
        Attendance.objects.filter(pk=att.pk).update(
            is_validate_request=True,
            is_validate_request_approved=False,
            attendance_validated=False,
            request_type=request_type,
            request_description="please",
        )
        return att

    def test_att04_rejecting_a_create_request_removes_the_record(self):
        from attendance.models import Attendance

        att = self._request(self.report)
        posts(
            self,
            "manager_of_one",
            f"/attendance/cancel-validate-attendance-request/{att.pk}/",
        )
        self.assertFalse(Attendance.objects.filter(pk=att.pk).exists())

    def test_att04_bulk_rejecting_create_requests_removes_the_records(self):
        from attendance.models import Attendance

        att = self._request(self.report)
        posts(
            self,
            "manager_of_one",
            "/attendance/bulk-reject-attendance-request/",
            {"ids": json.dumps([att.pk])},
        )
        self.assertFalse(Attendance.objects.filter(pk=att.pk).exists())

    def test_att04_rejecting_an_update_request_keeps_the_record(self):
        from attendance.models import Attendance

        att = self._request(self.report, request_type="update_request")
        posts(
            self,
            "manager_of_one",
            f"/attendance/cancel-validate-attendance-request/{att.pk}/",
        )
        att = Attendance.objects.get(pk=att.pk)
        self.assertFalse(att.is_validate_request)
        self.assertIsNone(att.request_type)

    def test_att04_a_manager_of_someone_else_cannot_reject(self):
        from attendance.models import Attendance

        att = self._request(self.colleague)
        posts(
            self,
            "manager_of_one",
            f"/attendance/cancel-validate-attendance-request/{att.pk}/",
        )
        posts(
            self,
            "manager_of_one",
            "/attendance/bulk-reject-attendance-request/",
            {"ids": json.dumps([att.pk])},
        )
        att = Attendance.objects.get(pk=att.pk)
        self.assertTrue(att.is_validate_request)
        self.assertEqual(att.request_type, "create_request")


class PayslipPendingAttendanceTests(SecurityProofCase):
    def _pending(self, employee):
        return make_attendance(
            employee=employee,
            attendance_date=TODAY - datetime.timedelta(days=3),
            validated=False,
        )

    def _act(self, persona, att):
        return posts(
            self,
            persona,
            reverse("payslip-pending-attendance-action"),
            {"attendance_id": att.pk, "action": "validate"},
        )

    def test_pay08_manager_of_someone_else_cannot_validate(self):
        att = self._pending(self.colleague)
        self._act("manager_of_one", att)
        att.refresh_from_db()
        self.assertFalse(att.attendance_validated)

    def test_pay08_manager_cannot_validate_their_own_attendance(self):
        att = self._pending(self.manager)
        self._act("manager_of_one", att)
        att.refresh_from_db()
        self.assertFalse(att.attendance_validated)

    def test_pay08_the_real_manager_and_holders_keep_access(self):
        mine = self._pending(self.report)
        self._act("manager_of_one", mine)
        mine.refresh_from_db()
        self.assertTrue(mine.attendance_validated)
        other = self._pending(self.colleague)
        grant_app_permissions(self.hr_user, ["attendance"])
        self._act("hr_manager", other)
        other.refresh_from_db()
        self.assertTrue(other.attendance_validated)


# --------------------------------------------------------------------------
# AUTH-07, BASE-18, BASE-10
# --------------------------------------------------------------------------


class SettingsObjectTests(SecurityProofCase):
    def test_auth07_manager_of_one_cannot_delete_company_settings(self):
        from base.models import Department

        dept = Department.objects.create(department="WSC Dept")
        r = posts(self, "manager_of_one", reverse("department-delete", args=[dept.pk]))
        self.assertTrue(Department.objects.filter(pk=dept.pk).exists(), r.status_code)

    def test_auth07_holder_of_the_permission_can_delete(self):
        from base.models import Department

        dept = Department.objects.create(department="WSC Dept 2")
        dept.company_id.set([self.company_a])  # without a company it is everybody's
        posts(self, "hr_manager", reverse("department-delete", args=[dept.pk]))
        self.assertFalse(Department.objects.filter(pk=dept.pk).exists())

    def test_base18_manager_of_one_cannot_duplicate_a_mail_template(self):
        from base.models import HorillaMailTemplate

        tpl = HorillaMailTemplate.objects.create(title="WSC tpl", body="<p>hi</p>")
        before = HorillaMailTemplate.objects.count()
        posts(
            self,
            "manager_of_one",
            reverse("duplicate-mail-template", args=[tpl.pk]),
            {"title": "copy", "body": "<p>x</p>"},
        )
        self.assertEqual(HorillaMailTemplate.objects.count(), before)

    def test_base10_rotating_shift_needs_the_permission_not_a_report(self):
        for name in ("rotating-shift-create",):
            r = self.client_as("manager_of_one").get(reverse(name), **self.HTMX)
            self.assertDenied(r)
            r = self.client_as("hr_manager").get(reverse(name), **self.HTMX)
            self.assertEqual(r.status_code, 200)

    def test_base10_rotating_shift_forecast_and_update_are_gated(self):
        from base.models import RotatingShift

        rot = RotatingShift.objects.create(name="WSC cycle")
        r = self.client_as("manager_of_one").get(
            reverse("rotating-shift-update", args=[rot.pk]), **self.HTMX
        )
        self.assertDenied(r)
        r = self.client_as("manager_of_one").post(
            reverse("rotating-shift-cycle-forecast"), {}, **self.HTMX
        )
        self.assertDenied(r)

    def test_base10_rotating_work_type_dynamic_create_is_gated(self):
        r = self.client_as("manager_of_one").get(
            reverse("rotating-work-type-create-form"), **self.HTMX
        )
        self.assertDenied(r)


# --------------------------------------------------------------------------
# EMP-05, EMP-07, EMP-11
# --------------------------------------------------------------------------


class EmployeeRecordTests(SecurityProofCase):
    def test_emp05_legacy_employee_update_page_is_scoped(self):
        r = self.client_as("manager_of_one").get(
            reverse("employee-update", args=[self.colleague.pk]), **self.HTMX
        )
        self.assertDenied(r)
        self.assertNotLeaked(r, self.colleague.email)

    def test_emp05_real_manager_and_hr_keep_the_page(self):
        for persona, target in (
            ("manager_of_one", self.report),
            ("hr_manager", self.colleague),
        ):
            r = self.client_as(persona).get(
                reverse("employee-update", args=[target.pk]), **self.HTMX
            )
            self.assertEqual(r.status_code, 200, persona)
            self.assertContains(r, target.email)


class DocumentDecisionTests(SecurityProofCase):
    def _doc(self, employee):
        from horilla_documents.models import Document, DocumentRequest

        req = DocumentRequest.objects.create(title="WSC id", format="any")
        req.employee_id.add(employee)
        return Document.objects.create(
            title="WSC doc",
            employee_id=employee,
            document_request_id=req,
            document="wsc/doc.pdf",
        )

    def _status(self, doc):
        doc.refresh_from_db()
        return doc.status

    def test_emp07_approve_is_limited_to_the_managers_reports(self):
        theirs = self._doc(self.colleague)
        own = self._doc(self.manager)
        mine = self._doc(self.report)
        for doc in (theirs, own):
            self.client_as("manager_of_one").post(
                reverse("document-approve", args=[doc.pk]), **self.HTMX
            )
            self.assertEqual(self._status(doc), "requested")
        self.client_as("manager_of_one").post(
            reverse("document-approve", args=[mine.pk]), **self.HTMX
        )
        self.assertEqual(self._status(mine), "approved")

    def test_emp07_bulk_approve_and_reject_are_scoped(self):
        theirs = self._doc(self.colleague)
        mine = self._doc(self.report)
        posts(
            self,
            "manager_of_one",
            reverse("document-bulk-approve"),
            {"ids": [theirs.pk, mine.pk]},
        )
        self.assertEqual(self._status(theirs), "requested")
        self.assertEqual(self._status(mine), "approved")
        theirs2 = self._doc(self.colleague)
        posts(
            self,
            "manager_of_one",
            reverse("document-bulk-reject"),
            {"ids": [theirs2.pk], "reject_reason": "no"},
        )
        self.assertEqual(self._status(theirs2), "requested")

    def test_emp07_single_reject_form_is_scoped(self):
        theirs = self._doc(self.colleague)
        r = posts(
            self,
            "manager_of_one",
            reverse("document-reject", args=[theirs.pk]),
            {"reject_reason": "no"},
        )
        self.assertEqual(self._status(theirs), "requested", r.status_code)

    def test_emp07_holder_of_the_permission_decides_on_any_document(self):
        grant_app_permissions(self.hr_user, ["horilla_documents"])
        theirs = self._doc(self.colleague)
        self.client_as("hr_manager").post(
            reverse("document-approve", args=[theirs.pk]), **self.HTMX
        )
        self.assertEqual(self._status(theirs), "approved")


class SendMailTests(SecurityProofCase):
    def _send(self, persona, target):
        return posts(
            self,
            persona,
            reverse("send-mail-to-employee"),
            {"employees": [target.pk], "subject": "Hello", "body": "<p>hi</p>"},
        )

    def test_emp11_manager_cannot_mail_people_they_do_not_manage(self):
        self._send("manager_of_one", self.colleague)
        self.assertEqual(len(mail.outbox), 0)

    def test_emp11_manager_can_mail_their_report_and_hr_anyone(self):
        self._send("manager_of_one", self.report)
        self.assertEqual(len(mail.outbox), 1)
        self._send("hr_manager", self.colleague)
        self.assertEqual(len(mail.outbox), 2)

    def test_emp11_mail_form_and_templates_are_not_open_to_everyone(self):
        from base.models import HorillaMailTemplate

        tpl = HorillaMailTemplate.objects.create(title="WSC t", body="SECRET-BODY")
        r = self.client_as("employee").get(
            reverse("get-template-employee", args=[tpl.pk])
        )
        self.assertNotLeaked(r, "SECRET-BODY")
        r = self.client_as("manager_of_one").get(
            reverse("send-mail-employee", args=[self.colleague.pk]), **self.HTMX
        )
        self.assertDenied(r)
        r = self.client_as("hr_manager").get(
            reverse("get-template-employee", args=[tpl.pk])
        )
        self.assertContains(r, "SECRET-BODY")


# --------------------------------------------------------------------------
# LEAVE-13, LEAVE-15
# --------------------------------------------------------------------------


class LeaveTests(SecurityProofCase):
    def test_leave13_assign_delete_is_scoped_to_the_managers_reports(self):
        from leave.models import AvailableLeave

        lt = make_leave_type("WSC annual")
        theirs = make_available_leave(employee=self.colleague, leave_type=lt)
        mine = make_available_leave(employee=self.report, leave_type=lt)
        self.client_as("manager_of_one").post(
            f"/leave/assign-delete/{theirs.pk}/", **self.HTMX
        )
        self.assertTrue(AvailableLeave.objects.filter(pk=theirs.pk).exists())
        self.client_as("manager_of_one").post(
            f"/leave/assign-delete/{mine.pk}/", **self.HTMX
        )
        self.assertFalse(AvailableLeave.objects.filter(pk=mine.pk).exists())

    def _report_employees(self, persona):
        captured = {}

        def fake(template_path, context, html=False):
            captured.update(context)
            return HttpResponse("ok")

        lt = make_leave_type("WSC report")
        for emp in (self.report, self.colleague):
            make_available_leave(employee=emp, leave_type=lt)
            make_leave_request(
                employee=emp, leave_type=lt, start_date=TODAY, end_date=TODAY
            )
        with mock.patch("leave.views.generate_leave_request_pdf", side_effect=fake):
            self.client_as(persona).post(
                reverse("create-leave-report"), {}, **self.HTMX
            )
        return {row["employee"].pk for row in captured.get("employee_data", [])}

    def test_leave15_report_only_lists_the_managers_reports(self):
        names = self._report_employees("manager_of_one")
        self.assertIn(self.report.pk, names)
        self.assertNotIn(self.colleague.pk, names)

    def test_leave15_holder_of_the_permission_sees_everyone(self):
        names = self._report_employees("hr_manager")
        self.assertIn(self.report.pk, names)
        self.assertIn(self.colleague.pk, names)


# --------------------------------------------------------------------------
# PMS-06, PMS-09, PMS-10 and the company-less re-point
# --------------------------------------------------------------------------


class PmsRecordRules(pms_writes.PmsRecordWriteCase):
    def _foreign_feedback(self, status="Not Started"):
        """A review of an employee who reports to HR, managed by HR."""
        from employee.models import EmployeeWorkInformation
        from pms.models import Feedback

        if not hasattr(self, "_outsider"):
            self._outsider = make_employee(
                company=self.company_a, email="outsider@test.horilla"
            )
            EmployeeWorkInformation.objects.filter(employee_id=self._outsider).update(
                reporting_manager_id=self.hr
            )
        return Feedback.objects.create(
            question_template_id=self.template,
            review_cycle="Foreign cycle",
            employee_id=self._outsider,
            manager_id=self.hr,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
            status=status,
        )

    def _post_update(self, persona, feedback, **extra):
        from django.test import RequestFactory

        from horilla.horilla_middlewares import _thread_locals
        from horilla.tests.security.test_access_control import form_post_data
        from pms.forms import FeedbackForm

        request = RequestFactory().get("/")
        request.user = self.hr_user
        request.session = {}
        _thread_locals.request = request
        data = form_post_data(FeedbackForm(instance=feedback))
        data["review_cycle"] = "pwned"
        data.update(extra)
        return self.client_as(persona).post(
            reverse("feedback-update", kwargs={"pk": feedback.pk}), data, **self.HTMX
        )

    def test_pms06_manager_of_someone_else_cannot_edit_a_feedback(self):
        feedback = self._foreign_feedback()
        # the form only offers the caller's own reports, so re-point at one
        self._post_update("manager_of_one", feedback, employee_id=self.report.pk)
        feedback.refresh_from_db()
        self.assertEqual(feedback.review_cycle, "Foreign cycle")
        self.assertEqual(feedback.employee_id_id, self._outsider.pk)

    def test_pms06_a_holder_of_the_permission_can_edit(self):
        feedback = self._foreign_feedback()
        self._post_update("hr_manager", feedback)
        feedback.refresh_from_db()
        self.assertEqual(feedback.review_cycle, "pwned")

    def test_pms06_the_feedback_manager_keeps_the_edit_form(self):
        r = self.client_as("manager_of_one").get(
            reverse("feedback-update", kwargs={"pk": self.feedback.pk}), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("don't have permission", r.content.decode().lower())

    def test_pms06_an_edit_never_changes_the_reviewee(self):
        # HR holds pms.change_feedback and may edit, but not re-point the reviewee
        feedback = self._foreign_feedback()
        self._post_update("hr_manager", feedback, employee_id=self.report.pk)
        feedback.refresh_from_db()
        self.assertEqual(feedback.employee_id_id, self._outsider.pk)
        self.assertEqual(feedback.review_cycle, "pwned")

    def test_pms06_an_answered_feedback_is_not_editable(self):
        from pms.models import Answer

        feedback = self._foreign_feedback()
        Answer.objects.create(
            feedback_id=feedback, employee_id=self.colleague, answer={"a": "b"}
        )
        r = self._post_update("hr_manager", feedback)
        feedback.refresh_from_db()
        self.assertEqual(feedback.review_cycle, "Foreign cycle", r.status_code)

    def test_pms09_bulk_delete_checks_every_record(self):
        from pms.models import EmployeeObjective, Feedback, Objective

        other_obj = Objective.objects.create(
            title="Theirs", description="d", duration=5, company_id=self.company_a
        )
        other_obj.managers.add(self.hr)
        theirs = EmployeeObjective.objects.create(
            objective_id=other_obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=5),
        )
        posts(
            self,
            "manager_of_one",
            reverse("objective-bulk-delete"),
            {"ids": json.dumps([theirs.pk, self.emp_obj.pk])},
        )
        self.assertTrue(EmployeeObjective.objects.filter(pk=theirs.pk).exists())
        self.assertFalse(EmployeeObjective.objects.filter(pk=self.emp_obj.pk).exists())

        foreign = self._foreign_feedback()
        posts(
            self,
            "manager_of_one",
            reverse("feedback-bulk-delete"),
            {"ids": json.dumps([foreign.pk, self.feedback.pk])},
        )
        self.assertTrue(Feedback.objects.filter(pk=foreign.pk).exists())
        self.assertFalse(Feedback.objects.filter(pk=self.feedback.pk).exists())

    def test_pms09_anonymous_feedback_bulk_delete_needs_the_permission(self):
        from pms.models import AnonymousFeedback

        anon = AnonymousFeedback.objects.create(
            feedback_subject="s",
            feedback_description="d",
            anonymous_feedback_id=str(self.colleague_user.pk),
        )
        posts(
            self,
            "manager_of_one",
            reverse("feedback-bulk-delete"),
            {"announy_ids": json.dumps([anon.pk])},
        )
        self.assertTrue(AnonymousFeedback.objects.filter(pk=anon.pk).exists())

    def _other_meeting(self, manager):
        from pms.models import Meetings

        meeting = Meetings.objects.create(title="Other 1:1", response="mom")
        Meetings.objects.filter(pk=meeting.pk).update(company_id=self.company_a)
        meeting.manager.add(manager)
        meeting.employee_id.add(self.hr)
        return meeting

    def test_pms10_manager_of_another_meeting_cannot_read_or_answer(self):
        # `report` manages a different meeting, so passes the coarse gate.
        self._other_meeting(self.report)
        r = self.client_as("report").get(
            reverse("meeting-answer-view", args=[self.meeting.pk, self.colleague.pk]),
            **self.HTMX,
        )
        self.assertDenied(r)
        r = self.client_as("report").get(
            reverse("meeting-question-template-view", args=[self.meeting.pk]),
            **self.HTMX,
        )
        self.assertDenied(r)
        r = self.client_as("report").get(
            reverse("meeting-answer-get", args=[self.meeting.pk]), **self.HTMX
        )
        self.assertDenied(r)

    def test_pms10_manager_of_another_meeting_cannot_write_minutes(self):
        self._other_meeting(self.report)
        posts(
            self,
            "report",
            reverse("add-response", args=[self.meeting.pk]),
            {"response": "pwned"},
        )
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.response, "mom")

    def test_pms10_the_meeting_manager_keeps_access(self):
        r = self.client_as("manager_of_one").get(
            reverse("meeting-answer-view", args=[self.meeting.pk, self.colleague.pk]),
            **self.HTMX,
        )
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("don't have permission", r.content.decode().lower())
        posts(
            self,
            "manager_of_one",
            reverse("add-response", args=[self.meeting.pk]),
            {"response": "new minutes"},
        )
        self.meeting.refresh_from_db()
        self.assertEqual(self.meeting.response, "new minutes")

    def test_pms10_create_meeting_needs_the_add_permission(self):
        r = self.client_as("manager_of_one").get(reverse("create-meeting"), **self.HTMX)
        self.assertDenied(r)

    def _resolved(self, serializer_class, data):
        from django.contrib.auth import get_user_model

        from pms.access import scope_writes

        user = get_user_model().objects.get(pk=self.hr_user.pk)
        request = type("Request", (), {"user": user})()
        serializer = serializer_class(data=data, partial=True)
        with scope_writes(request):
            return serializer.is_valid()

    def test_a_company_less_employee_cannot_be_named_by_a_caller_with_a_company(self):
        from rest_framework.exceptions import PermissionDenied

        from employee.models import Employee, EmployeeWorkInformation
        from horilla_api.api_serializers.pms.serializers import (
            EmployeeObjectiveSerializer,
        )

        nobody = Employee.objects.create(
            employee_first_name="No",
            employee_last_name="Company",
            email="nocompany@test.horilla",
            phone="9999999990",
        )
        EmployeeWorkInformation.objects.filter(employee_id=nobody).update(
            company_id=None
        )
        nobody = Employee.objects.get(pk=nobody.pk)
        with self.assertRaises(PermissionDenied):
            self._resolved(
                EmployeeObjectiveSerializer,
                {"objective_id_write": self.obj.pk, "employee_id_write": nobody.pk},
            )


# --------------------------------------------------------------------------
# Known gaps: work type request routes, comment files, owner_can_enter
# --------------------------------------------------------------------------


class RequestCommentTests(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from base.models import WorkType

        cls.work_type = WorkType.objects.create(work_type="WSC remote")

    def _wtr(self, employee):
        from base.models import WorkTypeRequest

        return WorkTypeRequest.objects.create(
            employee_id=employee,
            work_type_id=self.work_type,
            requested_date=TODAY,
            requested_till=TODAY,
            description="WSC-PRIVATE-REASON",
        )

    def test_work_type_request_detail_is_scoped(self):
        req = self._wtr(self.colleague)
        for persona in ("employee", "manager_of_one", "other_company_employee"):
            r = self.client_as(persona).get(
                reverse("work-type-request-single-view", args=[req.pk]), **self.HTMX
            )
            self.assertDenied(r, persona)
            self.assertNotLeaked(r, "WSC-PRIVATE-REASON")

    def test_work_type_request_detail_keeps_owner_manager_and_hr(self):
        for persona, owner in (
            ("colleague", self.colleague),
            ("manager_of_one", self.report),
            ("hr_manager", self.colleague),
        ):
            req = self._wtr(owner)
            r = self.client_as(persona).get(
                reverse("work-type-request-single-view", args=[req.pk]), **self.HTMX
            )
            self.assertEqual(r.status_code, 200, persona)
            self.assertContains(r, "WSC-PRIVATE-REASON")

    def test_work_type_request_comments_are_scoped(self):
        from base.models import WorkTypeRequestComment

        req = self._wtr(self.colleague)
        WorkTypeRequestComment.objects.create(
            request_id=req, employee_id=self.colleague, comment="WSC-PRIVATE-COMMENT"
        )
        before = WorkTypeRequestComment.objects.count()
        for persona in ("employee", "manager_of_one"):
            r = self.client_as(persona).get(
                reverse("view-work-type-comment", args=[req.pk]), **self.HTMX
            )
            self.assertNotLeaked(r, "WSC-PRIVATE-COMMENT")
            posts(
                self,
                persona,
                reverse("worktype-request-add-comment", args=[req.pk]),
                {"comment": "injected"},
            )
        self.assertEqual(WorkTypeRequestComment.objects.count(), before)

    def test_work_type_request_comments_keep_owner_and_manager(self):
        from base.models import WorkTypeRequestComment

        req = self._wtr(self.report)
        posts(
            self,
            "manager_of_one",
            reverse("worktype-request-add-comment", args=[req.pk]),
            {"comment": "from manager"},
        )
        posts(
            self,
            "report",
            reverse("worktype-request-add-comment", args=[req.pk]),
            {"comment": "from owner"},
        )
        self.assertEqual(
            WorkTypeRequestComment.objects.filter(request_id=req).count(), 2
        )

    def _shift_comment(self, owner, author):
        from base.models import BaserequestFile, ShiftRequest, ShiftRequestComment
        from horilla.testkit.factories import make_shift

        shift = ShiftRequest.objects.create(
            employee_id=owner,
            shift_id=make_shift("WSC cmt shift"),
            requested_date=TODAY,
            requested_till=TODAY,
            description="d",
        )
        comment = ShiftRequestComment.objects.create(
            request_id=shift, employee_id=author, comment="c"
        )
        attachment = BaserequestFile.objects.create(file="wsc/a.txt")
        comment.files.add(attachment)
        return shift, comment, attachment

    def test_shift_comment_file_delete_needs_the_requesters_manager(self):
        from base.models import BaserequestFile

        shift, comment, attachment = self._shift_comment(self.colleague, self.colleague)
        self.client_as("manager_of_one").post(
            reverse("delete-shift-comment-file")
            + f"?ids={attachment.pk}&shift_id={shift.pk}&comment_id={comment.pk}",
            **self.HTMX,
        )
        self.assertTrue(BaserequestFile.objects.filter(pk=attachment.pk).exists())

    def test_shift_comment_file_delete_keeps_author_manager_and_hr(self):
        from base.models import BaserequestFile

        for persona, owner, author in (
            ("report", self.report, self.report),
            ("manager_of_one", self.report, self.report),
            ("hr_manager", self.colleague, self.colleague),
        ):
            shift, comment, attachment = self._shift_comment(owner, author)
            self.client_as(persona).post(
                reverse("delete-shift-comment-file")
                + f"?ids={attachment.pk}&shift_id={shift.pk}&comment_id={comment.pk}",
                **self.HTMX,
            )
            self.assertFalse(
                BaserequestFile.objects.filter(pk=attachment.pk).exists(), persona
            )

    def test_comment_delete_routes_need_the_requesters_manager(self):
        from base.models import ShiftRequestComment

        _shift, comment, _a = self._shift_comment(self.colleague, self.colleague)
        self.client_as("manager_of_one").post(
            reverse("shift-request-delete-comment", args=[comment.pk]), **self.HTMX
        )
        self.assertTrue(ShiftRequestComment.objects.filter(pk=comment.pk).exists())


class OwnerCanEnterTests(SecurityProofCase):
    MISSING = 987654321

    def test_a_missing_record_does_not_open_the_view(self):
        r = self.client_as("employee").get(
            reverse("document-tab", args=[self.MISSING]), **self.HTMX
        )
        self.assertDenied(r)

    def test_a_holder_of_the_permission_still_reaches_the_view(self):
        grant_app_permissions(self.hr_user, ["horilla_documents"])
        r = self.client_as("hr_manager").get(
            reverse("document-tab", args=[self.colleague.pk]), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)

    def test_the_owner_still_reaches_their_own_record(self):
        r = self.client_as("employee").get(
            reverse("document-tab", args=[self.employee.pk]), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)


class LegacyActivityViewTests(SecurityProofCase):
    def test_the_legacy_single_view_is_not_reachable_by_url(self):
        from django.urls import NoReverseMatch

        with self.assertRaises(NoReverseMatch):
            reverse("activity-single-view")

    def test_the_legacy_single_view_is_scoped_when_called(self):
        from attendance.models import AttendanceActivity
        from attendance.views import views as attendance_views

        activity = AttendanceActivity.objects.create(
            employee_id=self.colleague,
            attendance_date=TODAY,
            clock_in_date=TODAY,
            clock_in=datetime.time(9, 0),
        )
        from django.test import RequestFactory

        def run(user):
            request = RequestFactory().get("/", {"instances_ids": "[]"})
            request.user = user
            request.session = {}
            with mock.patch.object(
                attendance_views, "render"
            ) as render, mock.patch.object(
                attendance_views, "handle_no_permission"
            ) as denied:
                render.return_value = HttpResponse("rendered")
                denied.return_value = HttpResponse("denied", status=403)
                fn = attendance_views.activity_single_view
                fn = getattr(fn, "__wrapped__", fn)
                return fn(request, activity.pk).status_code

        self.assertEqual(run(self.employee_user), 403)
        self.assertEqual(run(self.manager_user), 403)
        self.assertEqual(run(self.colleague_user), 200)
        self.assertEqual(run(self.hr_user), 200)


# --------------------------------------------------------------------------
# REC-11, REC-12, REC-13, REC-14, REC-19 (recruitment) and REC-21 (onboarding)
# --------------------------------------------------------------------------


class RecruitmentBase(SecurityProofCase):
    """R1 is managed by ``manager_of_one``, R2 by ``colleague``."""

    def setUp(self):
        self.r1 = make_recruitment(company=self.company_a, title="WSC R1")
        self.r2 = make_recruitment(
            company=self.company_a,
            title="WSC R2",
            job_position=make_job_position(title="WSC Other Position"),
        )
        self.r1.recruitment_managers.add(self.manager)
        self.r2.recruitment_managers.add(self.colleague)
        self.r1_initial = make_stage(
            recruitment=self.r1, stage="WSC Initial", stage_type="initial"
        )
        self.r1_short = make_stage(
            recruitment=self.r1, stage="WSC Short", stage_type="shortlisted"
        )
        self.r2_initial = make_stage(
            recruitment=self.r2, stage="WSC Initial", stage_type="initial"
        )
        self.r2_short = make_stage(
            recruitment=self.r2, stage="WSC Short", stage_type="shortlisted"
        )
        self.c1 = make_candidate(
            recruitment=self.r1,
            email="c1@wsc.test",
            stage=self.r1_initial,
            name="Cand One",
        )
        self.c2 = make_candidate(
            recruitment=self.r2,
            email="c2@wsc.test",
            stage=self.r2_initial,
            name="Cand Two",
        )
        from recruitment.models import Candidate

        Candidate.objects.filter(pk__in=[self.c1.pk, self.c2.pk]).update(
            mobile="9999999991"
        )

    def stage_of(self, candidate):
        candidate.refresh_from_db()
        return candidate.stage_id_id


class CandidateStageTests(RecruitmentBase):
    def _move(self, persona, candidate, stage):
        return posts(
            self,
            persona,
            reverse("cbv-change-stage", args=[candidate.pk]),
            {"stage_id": stage.pk, "confirm": "1"},
        )

    def test_rec11_manager_of_one_recruitment_cannot_move_other_candidates(self):
        self._move("manager_of_one", self.c2, self.r2_short)
        self.assertEqual(self.stage_of(self.c2), self.r2_initial.pk)

    def test_rec11_target_stage_must_belong_to_the_candidates_recruitment(self):
        self._move("manager_of_one", self.c1, self.r2_short)
        self.assertEqual(self.stage_of(self.c1), self.r1_initial.pk)

    def test_rec11_the_recruitment_manager_keeps_the_move(self):
        self._move("manager_of_one", self.c1, self.r1_short)
        self.assertEqual(self.stage_of(self.c1), self.r1_short.pk)

    def test_rec11_a_holder_of_the_permission_keeps_the_move(self):
        self._move("hr_manager", self.c2, self.r2_short)
        self.assertEqual(self.stage_of(self.c2), self.r2_short.pk)

    def test_rec11_legacy_stage_and_sequence_routes_are_scoped(self):
        # the drag-and-drop FBV
        r = posts(
            self,
            "manager_of_one",
            reverse("candidate-stage-update", args=[self.c2.pk]),
            {"stageId": self.r2_short.pk},
        )
        self.assertEqual(self.stage_of(self.c2), self.r2_initial.pk, r.status_code)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-stage-update", args=[self.c1.pk]),
            {"stageId": self.r1_short.pk},
        )
        self.assertEqual(self.stage_of(self.c1), self.r1_short.pk)

    def test_rec11_change_candidate_stage_is_scoped(self):
        posts(
            self,
            "manager_of_one",
            reverse("candidate-stage-change"),
            {"canIds": self.c2.pk, "stageId": self.r2_short.pk},
        )
        self.assertEqual(self.stage_of(self.c2), self.r2_initial.pk)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-stage-change"),
            {"canIds": self.c1.pk, "stageId": self.r1_short.pk},
        )
        self.assertEqual(self.stage_of(self.c1), self.r1_short.pk)

    def test_rec11_sequence_update_only_touches_the_managers_candidates(self):
        posts(
            self,
            "manager_of_one",
            reverse("candidate-sequence-update"),
            {"sequenceData": json.dumps({str(self.c1.pk): 5, str(self.c2.pk): 7})},
        )
        self.c1.refresh_from_db()
        self.c2.refresh_from_db()
        self.assertEqual(self.c1.sequence, 5)
        self.assertNotEqual(self.c2.sequence, 7)


class RecruitmentStructureTests(RecruitmentBase):
    def test_rec12_close_and_reopen_need_to_manage_that_recruitment(self):
        self.client_as("manager_of_one").post(
            reverse("recruitment-close-pipeline", args=[self.r2.pk]), **self.HTMX
        )
        self.r2.refresh_from_db()
        self.assertFalse(self.r2.closed)
        self.client_as("manager_of_one").post(
            reverse("recruitment-close-pipeline", args=[self.r1.pk]), **self.HTMX
        )
        self.r1.refresh_from_db()
        self.assertTrue(self.r1.closed)
        self.client_as("manager_of_one").post(
            reverse("recruitment-reopen-pipeline", args=[self.r1.pk]), **self.HTMX
        )
        self.r1.refresh_from_db()
        self.assertFalse(self.r1.closed)

    def test_rec12_stage_delete_needs_to_manage_that_recruitment(self):
        from recruitment.models import Stage

        throwaway = make_stage(
            recruitment=self.r2, stage="WSC throwaway", stage_type="interview"
        )
        posts(self, "manager_of_one", reverse("rec-stage-delete", args=[throwaway.pk]))
        self.assertTrue(Stage.objects.filter(pk=throwaway.pk).exists())

    def test_rec12_remove_managers_needs_to_manage_that_recruitment(self):
        posts(
            self,
            "manager_of_one",
            reverse("remove-recruitment-manager", args=[self.colleague.pk, self.r2.pk]),
        )
        self.assertTrue(
            self.r2.recruitment_managers.filter(pk=self.colleague.pk).exists()
        )
        self.r2_initial.stage_managers.add(self.colleague)
        posts(
            self,
            "manager_of_one",
            reverse(
                "rec-remove-stage-manager", args=[self.colleague.pk, self.r2_initial.pk]
            ),
        )
        self.assertTrue(
            self.r2_initial.stage_managers.filter(pk=self.colleague.pk).exists()
        )

    def test_rec12_stage_order_needs_to_manage_that_recruitment(self):
        before = list(
            self.r2.stage_set.order_by("id").values_list("sequence", flat=True)
        )
        order = list(self.r2.stage_set.order_by("-id").values_list("id", flat=True))
        posts(
            self,
            "manager_of_one",
            reverse("rec-update-stage-seq", args=[self.r2.pk]),
            {"order": json.dumps(order)},
        )
        after = list(
            self.r2.stage_set.order_by("id").values_list("sequence", flat=True)
        )
        self.assertEqual(before, after)

    def test_rec12_the_recruitment_manager_keeps_close_and_reopen(self):
        self.client_as("colleague").post(
            reverse("recruitment-close-pipeline", args=[self.r2.pk]), **self.HTMX
        )
        self.r2.refresh_from_db()
        self.assertTrue(self.r2.closed)


class CandidateActionTests(RecruitmentBase):
    def test_rec13_conversion_needs_the_hr_permissions(self):
        from employee.models import Employee

        self.client_as("manager_of_one").post(
            reverse("candidate-conversion", args=[self.c1.pk]), **self.HTMX
        )
        self.assertFalse(Employee.objects.filter(email="c1@wsc.test").exists())

    def test_rec13_hr_keeps_conversion(self):
        from employee.models import Employee

        r = self.client_as("hr_manager").post(
            reverse("candidate-conversion", args=[self.c2.pk]), **self.HTMX
        )
        self.assertNotEqual(r.status_code, 500)
        self.assertTrue(Employee.objects.filter(email="c2@wsc.test").exists())

    def test_rec14_mail_goes_only_to_candidates_the_caller_manages(self):
        data = {"candidates": [self.c2.pk], "subject": "Hello", "body": "<p>hi</p>"}
        posts(self, "manager_of_one", reverse("send-acknowledgement"), data)
        self.assertEqual(len(mail.outbox), 0)
        data["candidates"] = [self.c1.pk]
        posts(self, "manager_of_one", reverse("send-acknowledgement"), data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["c1@wsc.test"])

    def test_rec14_the_mail_form_lists_only_manageable_candidates(self):
        r = self.client_as("manager_of_one").get(reverse("send-mail"), **self.HTMX)
        body = r.content.decode()
        self.assertNotIn("c2@wsc.test", body)

    def _reject(self, persona, candidate):
        from recruitment.models import RejectReason

        reason = RejectReason.objects.create(title="WSC reason")
        return self.client_as(persona).post(
            f"{reverse('add-to-rejected-candidates')}?candidate_id={candidate.pk}",
            {
                "candidate_id": candidate.pk,
                "reject_reason_id": [reason.pk],
                "description": "no",
            },
            **self.HTMX,
        )

    def test_rec19_rejecting_needs_to_manage_that_candidate(self):
        from recruitment.models import RejectedCandidate

        self._reject("manager_of_one", self.c2)
        self.assertFalse(
            RejectedCandidate.objects.filter(candidate_id=self.c2).exists()
        )
        self._reject("manager_of_one", self.c1)
        self.assertTrue(RejectedCandidate.objects.filter(candidate_id=self.c1).exists())

    def test_rec19_talent_pool_needs_to_manage_that_candidate(self):
        r = self.client_as("manager_of_one").get(
            reverse("to-skill-zone", args=[self.c2.pk]), **self.HTMX
        )
        self.assertDenied(r)
        r = self.client_as("manager_of_one").get(
            reverse("to-skill-zone", args=[self.c1.pk]), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)


class OnboardingTests(RecruitmentBase):
    def setUp(self):
        super().setUp()
        from onboarding.models import (
            CandidateStage,
            CandidateTask,
            OnboardingStage,
            OnboardingTask,
        )

        self.s1 = OnboardingStage.objects.create(
            stage_title="WSC S1", recruitment_id=self.r1
        )
        self.s1.employee_id.add(self.manager)
        self.s2 = OnboardingStage.objects.create(
            stage_title="WSC S2", recruitment_id=self.r2
        )
        self.s2.employee_id.add(self.colleague)
        self.t1 = OnboardingTask.objects.create(task_title="WSC T1", stage_id=self.s1)
        self.t1.employee_id.add(self.manager)
        self.t2 = OnboardingTask.objects.create(task_title="WSC T2", stage_id=self.s2)
        self.t2.employee_id.add(self.colleague)
        for cand, stage in ((self.c1, self.s1), (self.c2, self.s2)):
            CandidateStage.objects.create(candidate_id=cand, onboarding_stage_id=stage)
        self.ct1 = CandidateTask.objects.create(
            candidate_id=self.c1, stage_id=self.s1, onboarding_task_id=self.t1
        )
        self.ct2 = CandidateTask.objects.create(
            candidate_id=self.c2, stage_id=self.s2, onboarding_task_id=self.t2
        )

    def status(self, candidate_task):
        candidate_task.refresh_from_db()
        return candidate_task.status

    def test_rec21_bulk_task_status_checks_the_task(self):
        before = self.status(self.ct2)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-task-bulk-update"),
            {"ids": json.dumps([self.c2.pk]), "task": self.t2.pk, "status": "done"},
        )
        self.assertEqual(self.status(self.ct2), before)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-task-bulk-update"),
            {"ids": json.dumps([self.c1.pk]), "task": self.t1.pk, "status": "done"},
        )
        self.assertEqual(self.status(self.ct1), "done")

    def test_rec21_bulk_task_status_validates_the_status(self):
        posts(
            self,
            "manager_of_one",
            reverse("candidate-task-bulk-update"),
            {"ids": json.dumps([self.c1.pk]), "task": self.t1.pk, "status": "bogus"},
        )
        self.assertNotEqual(self.status(self.ct1), "bogus")

    def test_rec21_single_task_status_checks_the_task(self):
        before = self.status(self.ct2)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-task-update", args=[self.ct2.pk]),
            {"status": "done", "single_view": "1"},
        )
        self.assertEqual(self.status(self.ct2), before)
        posts(
            self,
            "manager_of_one",
            reverse("candidate-task-update", args=[self.ct1.pk]),
            {"status": "done", "single_view": "1"},
        )
        self.assertEqual(self.status(self.ct1), "done")

    def test_rec21_portal_mail_goes_only_to_managed_candidates(self):
        from onboarding.models import OnboardingPortal

        posts(self, "manager_of_one", reverse("email-send"), {"ids": [self.c2.pk]})
        self.assertFalse(OnboardingPortal.objects.filter(candidate_id=self.c2).exists())
        self.assertEqual(len(mail.outbox), 0)
        r = posts(self, "manager_of_one", reverse("email-send"), {"ids": [self.c1.pk]})
        pass
        self.assertTrue(OnboardingPortal.objects.filter(candidate_id=self.c1).exists())

    def test_rec21_stage_creation_needs_to_manage_the_recruitment(self):
        from onboarding.models import OnboardingStage

        before = OnboardingStage.objects.count()
        data = {
            "stage_title": "WSC planted",
            "employee_id": [self.manager.pk],
            "recruitment_id": self.r2.pk,
        }
        posts(
            self, "manager_of_one", reverse("stage-creation", args=[self.r2.pk]), data
        )
        self.assertEqual(OnboardingStage.objects.count(), before)
        data["recruitment_id"] = self.r1.pk
        posts(
            self, "manager_of_one", reverse("stage-creation", args=[self.r1.pk]), data
        )
        self.assertEqual(OnboardingStage.objects.count(), before + 1)

    def test_rec21_stage_update_cannot_move_a_stage_to_another_recruitment(self):
        posts(
            self,
            "manager_of_one",
            reverse("stage-update", args=[self.s2.pk, self.r1.pk]),
            {
                "stage_title": "WSC hijacked",
                "employee_id": [self.manager.pk],
                "recruitment_id": self.r1.pk,
            },
        )
        self.s2.refresh_from_db()
        self.assertEqual(self.s2.stage_title, "WSC S2")
        self.assertEqual(self.s2.recruitment_id_id, self.r2.pk)

    def test_rec21_task_forms_need_to_manage_the_stage_and_task(self):
        r = self.client_as("manager_of_one").get(
            reverse("task-creation", args=[self.s2.pk]), **self.HTMX
        )
        self.assertDenied(r)
        r = self.client_as("manager_of_one").get(
            reverse("task-update", args=[self.t2.pk]), **self.HTMX
        )
        self.assertDenied(r)
        r = self.client_as("manager_of_one").get(
            reverse("task-update", args=[self.t1.pk]), **self.HTMX
        )
        self.assertEqual(r.status_code, 200)

    def test_rec21_change_stage_is_scoped(self):
        from onboarding.models import CandidateStage, OnboardingStage

        spare = OnboardingStage.objects.create(
            stage_title="WSC S2b", recruitment_id=self.r2
        )
        posts(
            self,
            "manager_of_one",
            reverse(
                "onboarding-cbv-change-stage",
                args=[CandidateStage.objects.get(candidate_id=self.c2).pk],
            ),
            {"onboarding_stage_id": spare.pk},
        )
        self.assertEqual(
            CandidateStage.objects.get(candidate_id=self.c2).onboarding_stage_id_id,
            self.s2.pk,
        )

    def test_rec21_stage_bulk_update_only_moves_managed_candidates(self):
        from onboarding.models import CandidateStage, OnboardingStage

        spare = OnboardingStage.objects.create(
            stage_title="WSC S1b", recruitment_id=self.r1
        )
        posts(
            self,
            "manager_of_one",
            reverse("candidate-stage-bulk-update"),
            {
                "ids": json.dumps([self.c1.pk, self.c2.pk]),
                "recruitment": self.r1.pk,
                "stage": spare.pk,
            },
        )
        self.assertEqual(
            CandidateStage.objects.get(candidate_id=self.c1).onboarding_stage_id_id,
            spare.pk,
        )
        self.assertEqual(
            CandidateStage.objects.get(candidate_id=self.c2).onboarding_stage_id_id,
            self.s2.pk,
        )

    def test_assign_task_for_a_missing_record_is_refused_not_passed_on(self):
        from onboarding.models import CandidateTask, OnboardingTask

        before = CandidateTask.objects.count()
        for args in ([999999, self.c1.pk], [self.t1.pk, 999999]):
            with self.subTest(args=args):
                response = self.client_as("manager_of_one").post(
                    reverse("assign-task-pipeline", args=args), **self.HTMX
                )
                self.assertIn("HX-Redirect", response.headers)
                self.assertIn(
                    "Requested object does not exist",
                    [str(m) for m in get_messages(response.wsgi_request)],
                )
                self.assertEqual(CandidateTask.objects.count(), before)
        # The same manager, with records that do exist, gets through.
        task = OnboardingTask.objects.create(task_title="WSC T3", stage_id=self.s1)
        task.employee_id.add(self.manager)
        self.client_as("manager_of_one").post(
            reverse("assign-task-pipeline", args=[task.pk, self.c1.pk]), **self.HTMX
        )
        self.assertEqual(CandidateTask.objects.count(), before + 1)

    def test_bulk_stage_form_needs_a_stage_of_the_named_recruitment(self):
        from django.test import RequestFactory

        from onboarding.cbv.pipeline import CandidateList

        request = RequestFactory().post("/")
        request.GET = request.GET.copy()
        request.user = self.manager.employee_user_id
        view = CandidateList()
        view.request = request
        # the manager of recruitment 1 names it, but a stage of recruitment 2
        request.GET.update(
            {"recruitment_id": self.r1.pk, "onboarding_stage_id": self.s2.pk}
        )
        self.assertFalse(view.bulk_update_accessibility())
        request.GET.update(
            {"recruitment_id": self.r1.pk, "onboarding_stage_id": self.s1.pk}
        )
        self.assertTrue(view.bulk_update_accessibility())
