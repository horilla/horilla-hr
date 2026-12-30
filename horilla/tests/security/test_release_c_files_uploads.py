"""The size limit of an attached file holds for every record, whatever model keeps it."""

import tempfile
from datetime import date
from unittest.mock import patch

from django.apps import apps
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import FileField
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from base.models import (
    Announcement,
    Attachment,
    BaserequestFile,
    EmployeeShift,
    ShiftRequest,
    ShiftRequestComment,
    WorkType,
    WorkTypeRequest,
    WorkTypeRequestComment,
)
from employee.models import EmployeeNote, NoteFiles, PolicyMultipleFile
from helpdesk.models import Attachment as TicketAttachment
from helpdesk.models import TicketType
from horilla.testkit.factories import make_candidate, make_recruitment, make_stage
from horilla.tests.security.base import SecurityProofCase
from horilla.upload_limits import upload_refusal
from leave.models import (
    LeaveAllocationRequest,
    LeaveallocationrequestComment,
    LeaveRequest,
    LeaverequestComment,
    LeaverequestFile,
    LeaveType,
)
from offboarding.models import (
    Offboarding,
    OffboardingEmployee,
    OffboardingNote,
    OffboardingStage,
    OffboardingStageMultipleFile,
    ResignationComment,
    ResignationFile,
    ResignationLetter,
)
from payroll.models.models import (
    Reimbursement,
    ReimbursementFile,
    ReimbursementMultipleAttachment,
    ReimbursementrequestComment,
)
from recruitment.models import StageFiles, StageNote

TOO_LARGE = "The file is too large. The limit is 1 MB."
DAY = date(2027, 1, 4)


def large(name="large.pdf"):
    return SimpleUploadedFile(name, b"%PDF-" + b"a" * 1024 * 1024)


def small(name="small.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.7 synthetic")


@override_settings(HORILLA_MAX_UPLOAD_MB=1, HORILLA_MAX_IMAGE_MB=1)
class UploadSizeTests(SecurityProofCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        moved = patch.multiple(
            default_storage, location=folder.name, base_location=folder.name
        )
        moved.start()
        self.addCleanup(moved.stop)

    def said(self, response):
        return [str(message) for message in get_messages(response.wsgi_request)]

    def test_every_model_that_keeps_a_file_has_the_limit(self):
        """It walks all models, so one that is added later is looked at too."""
        checked = 0
        for model in apps.get_models():
            for field in model._meta.concrete_fields:
                if not isinstance(field, FileField):
                    continue
                with self.subTest(field=f"{model._meta.label}.{field.name}"):
                    record = model(**{field.name: large()})
                    with self.assertRaises(ValidationError) as refused:
                        record.save_base()
                    self.assertEqual(str(upload_refusal(refused.exception)), TOO_LARGE)
                    checked += 1
        self.assertGreater(checked, 20)

    def comments(self):
        """(address, comment, model of the files) of each kind of request."""
        shift = EmployeeShift.objects.create(employee_shift="Day")
        work_type = WorkType.objects.create(work_type="Office")
        kind = LeaveType.objects.create(name="Annual")
        who = {"employee_id": self.employee}
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    leave_type_id=kind,
                    start_date=DAY,
                    end_date=DAY,
                    requested_days=1,
                    **who,
                )
            ]
        )
        for route, comment_model, file_model, request in (
            (
                "view-shift-comment",
                ShiftRequestComment,
                BaserequestFile,
                ShiftRequest.objects.create(
                    shift_id=shift, requested_date=DAY, description="x", **who
                ),
            ),
            (
                "view-work-type-comment",
                WorkTypeRequestComment,
                BaserequestFile,
                WorkTypeRequest.objects.create(
                    work_type_id=work_type, requested_date=DAY, description="x", **who
                ),
            ),
            (
                "leave-request-view-comment",
                LeaverequestComment,
                LeaverequestFile,
                LeaveRequest.objects.get(),
            ),
            (
                "allocation-request-view-comment",
                LeaveallocationrequestComment,
                LeaverequestFile,
                LeaveAllocationRequest.objects.create(
                    leave_type_id=kind, requested_days=1, description="x", **who
                ),
            ),
            (
                "payroll-request-view-comment",
                ReimbursementrequestComment,
                ReimbursementFile,
                Reimbursement.objects.create(
                    title="Taxi",
                    type="reimbursement",
                    amount=1,
                    allowance_on=DAY,
                    **who,
                ),
            ),
            (
                "resignation-request-view-comment",
                ResignationComment,
                ResignationFile,
                ResignationLetter.objects.create(
                    title="Bye", description="x", planned_to_leave_on=DAY, **who
                ),
            ),
        ):
            comment = comment_model.objects.create(
                request_id=request, comment="c", **who
            )
            yield route, request, comment, file_model

    def test_the_files_of_a_comment(self):
        browser = self.client_as("employee")
        for route, request, comment, model in self.comments():
            address = reverse(route, args=[request.pk]) + f"?comment_id={comment.pk}"
            model._base_manager.all().delete()
            with self.subTest(route=route):
                answer = browser.post(
                    address, {"files": [small(), large()]}, **self.HTMX
                )
                self.assertLess(answer.status_code, 400)
                self.assertIn(TOO_LARGE, self.said(answer))
                self.assertFalse(model._base_manager.exists())
                answer = browser.post(
                    address, {"files": [small(), small()]}, **self.HTMX
                )
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(comment.files.count(), 2)

    def claim(self, *files):
        return {
            "title": "Taxi",
            "type": "reimbursement",
            "employee_id": self.employee.pk,
            "allowance_on": "2026-12-01",
            "amount": "10",
            "description": "x",
            "attachment": list(files),
        }

    def test_every_file_of_a_claim(self):
        browser = self.client_as("employee")
        address = reverse("create-reimbursement")
        for files in ((large(), small()), (small(), large())):
            answer = browser.post(address, self.claim(*files), **self.HTMX)
            self.assertContains(answer, TOO_LARGE)
            self.assertFalse(Reimbursement.objects.exists())
            self.assertFalse(ReimbursementMultipleAttachment.objects.exists())
        browser.post(address, self.claim(small(), small("b.pdf")), **self.HTMX)
        self.assertEqual(Reimbursement.objects.get().other_attachments.count(), 2)

    def test_every_file_of_a_claim_of_the_app(self):
        browser = APIClient()
        browser.force_authenticate(self.employee.employee_user_id)
        address = "/api/v1/payroll/reimbusement/"
        more = {"badge_id": "A1", "employee_full_name": "Synthetic"}
        answer = browser.post(address, {**self.claim(small(), large()), **more})
        self.assertEqual(answer.status_code, 400)
        self.assertIn(TOO_LARGE, str(answer.json()))
        self.assertFalse(Reimbursement.objects.exists())
        answer = browser.post(address, {**self.claim(small(), small()), **more})
        self.assertLess(answer.status_code, 300, answer.content)
        self.assertEqual(Reimbursement.objects.get().other_attachments.count(), 2)

    def test_an_announcement(self):
        browser = self.client_as("hr_manager")
        data = {
            "title": "Hello",
            "description": "<p>x</p>",
            "expire_date": "2027-01-31",
            "company_id": [self.company_a.pk],
            "is_visible_to_all": "on",
        }
        address = reverse("create-announcement")
        files = [small(), large()]
        answer = browser.post(address, {**data, "attachments": files}, **self.HTMX)
        self.assertContains(answer, TOO_LARGE)
        self.assertFalse(Attachment.objects.exists())
        files = [small(), small()]
        browser.post(address, {**data, "attachments": files}, **self.HTMX)
        self.assertEqual(Announcement.objects.get().attachments.count(), 2)

    def leaver(self):
        offboarding = Offboarding.objects.create(
            title="Exit", description="x", company_id=self.company_a
        )
        stage = OffboardingStage.objects.create(
            title="Notice", type="notice_period", offboarding_id=offboarding
        )
        return OffboardingEmployee.objects.create(
            employee_id=self.report, stage_id=stage
        )

    def test_a_form_that_refuses_a_file_says_why(self):
        """Also a page that does not show the errors of its file field."""
        recruitment = make_recruitment(company=self.company_a)
        candidate = make_candidate(
            recruitment=recruitment,
            stage=make_stage(recruitment=recruitment),
            email="c@example.test",
        )
        ticket_type = TicketType.objects.create(
            title="Question", type="suggestion", prefix="QST"
        )
        data = {
            "description": "Note",
            "title": "Title",
            "body": "<p>Text</p>",
            "is_visible_to_all": "on",
            "company_id": self.company_a.pk,
            "employee_id": self.superuser.pk,
            "ticket_type": ticket_type.pk,
            "assigning_type": "department",
            "raised_on": recruitment.job_position_id.department_id.pk,
            "priority": "low",
            "deadline": "2099-01-04",
        }
        leaver = self.leaver()
        leaving = reverse("add-offboarding-note") + f"?employee_id={leaver.pk}"
        for address, field, files_of in (
            (
                reverse("add-employee-note", args=[self.report.pk]),
                "note_files",
                NoteFiles,
            ),
            (reverse("add-note", args=[candidate.pk]), "stage_files", StageFiles),
            (reverse("create-note", args=[candidate.pk]), "stage_files", StageFiles),
            (
                reverse("candidate-add-notes", args=[candidate.pk]),
                "stage_files",
                StageFiles,
            ),
            (leaving, "attachment", OffboardingStageMultipleFile),
            (reverse("create-policy"), "attachment", PolicyMultipleFile),
            (reverse("ticket-create"), "attachment", TicketAttachment),
        ):
            for files, refused in (((small(), large()), True), ((small(),), False)):
                with self.subTest(address=address, refused=refused):
                    before = files_of.objects.count()
                    answer = self.client_as("superuser").post(
                        address, {**data, field: files}, **self.HTMX
                    )
                    self.assertLess(answer.status_code, 400)
                    seen = " ".join(self.said(answer)) + answer.content.decode()
                    self.assertEqual(TOO_LARGE in seen, refused)
                    self.assertEqual(
                        files_of.objects.count(), before + (0 if refused else 1)
                    )

    def test_more_files_for_a_note_are_taken_together_or_not_at_all(self):
        recruitment = make_recruitment(company=self.company_a)
        stage = make_stage(recruitment=recruitment)
        candidate = make_candidate(
            recruitment=recruitment, stage=stage, email="c@example.test"
        )
        note = StageNote.objects.create(
            candidate_id=candidate,
            stage_id=stage,
            description="x",
            updated_by=self.superuser,
        )
        about = EmployeeNote.objects.create(
            employee_id=self.report, description="x", updated_by=self.superuser
        )
        leaver = self.leaver()
        leaving = OffboardingNote.objects.create(employee_id=leaver, description="x")
        for address, files_of in (
            (reverse("add-more-files", args=[note.pk]), StageFiles),
            (reverse("add-more-files-individual", args=[note.pk]), StageFiles),
            (reverse("add-more-files-employee", args=[about.pk]), NoteFiles),
            (
                reverse("view-offboarding-note", args=[leaver.pk])
                + f"?note_id={leaving.pk}",
                OffboardingStageMultipleFile,
            ),
        ):
            with self.subTest(address=address):
                client = self.client_as("superuser")
                before = files_of.objects.count()
                answer = client.post(
                    address, {"files": (small(), large())}, **self.HTMX
                )
                self.assertIn(TOO_LARGE, self.said(answer))
                self.assertEqual(files_of.objects.count(), before)
                client.post(address, {"files": (small(), small("b.pdf"))}, **self.HTMX)
                self.assertEqual(files_of.objects.count(), before + 2)

    def test_the_administration_site(self):
        self.super_user.is_staff = True
        self.super_user.save()
        browser = self.client_as("superuser")
        address = reverse("admin:base_attachment_add")
        answer = browser.post(address, {"file": large()})
        self.assertLess(answer.status_code, 400)
        self.assertIn(TOO_LARGE, self.said(answer))
        self.assertFalse(Attachment.objects.exists())
        browser.post(address, {"file": small()})
        self.assertEqual(Attachment.objects.count(), 1)

    def test_the_files_of_a_mail(self):
        for route in ("send-mail-to-employee", "email-send", "send-acknowledgement"):
            with self.subTest(route=route):
                for files, refused in (((small(), large()), True), ((small(),), False)):
                    answer = self.client_as("superuser").post(
                        reverse(route),
                        {"subject": "s", "body": "b", "other_attachments": files},
                        **self.HTMX,
                    )
                    self.assertLess(answer.status_code, 500)
                    self.assertEqual(TOO_LARGE in self.said(answer), refused)
