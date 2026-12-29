"""Who may read an uploaded file through /media/.

``BUILDERS`` holds one entry per file field of the installed apps. Each makes
the record that owns a file and names the personas who may read it. The walk
fails for a file field without an entry here or without a rule in
``base.media_access.MEDIA_RULES``, so a new field cannot be added without
deciding who reads its files.
"""

import importlib
import json
import os
import pkgutil
import shutil
import tempfile
from datetime import date, timedelta

from django import forms
from django.apps import apps
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import models, transaction
from django.test import override_settings
from rest_framework import serializers
from rest_framework_simplejwt.tokens import AccessToken

import horilla_api
from base.media_access import MEDIA_RULES
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import (
    make_attendance,
    make_candidate,
    make_contract,
    make_job_position,
    make_leave_request,
    make_leave_type,
    make_recruitment,
    make_resignation,
    make_stage,
)
from horilla.tests.security.base import SecurityProofCase

BODY = b"PRIVATE-FILE"
OWNER = ("report",)
OWNER_AND_MANAGER = ("report", "manager_of_one")
TODAY = date(2026, 1, 5)

# Shown on screens that every signed-in employee can open.
SHOWN_TO_ALL_EMPLOYEES = {
    "base.Attachment.file",
    "base.Company.icon",
    "employee.Employee.employee_profile",
    "employee.PolicyMultipleFile.attachment",
    "leave.LeaveType.icon",
    "onboarding.OnboardingPortal.profile",
    "recruitment.Candidate.profile",
}
# Rendered on pages without a login (job openings, sign-in page).
SHOWN_WITHOUT_LOGIN = {"base.Company.icon", "recruitment.Candidate.profile"}
CREDENTIALS = {"horilla_backup.GoogleDriveBackup.oauth_credentials_file"}


def upload(name="proof.txt"):
    return SimpleUploadedFile(name, BODY)


def model(label):
    return apps.get_model(label)


def installed_file_fields():
    """Every file field, found without the help of base.media_access."""
    labels = set()
    for item in apps.get_models():
        if item._meta.proxy or item._meta.auto_created:
            continue
        for field in item._meta.get_fields():
            if isinstance(field, models.FileField) and field.model is item:
                labels.add(f"{item._meta.label}.{field.name}")
    return labels


class MediaCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        def person(username, company, **kw):
            user = make_user(username, **kw)
            employee = make_employee(
                company=company,
                email=f"{username}@test.horilla",
                first_name=username.title(),
                user=user,
            )
            cls.users[username] = user
            return employee

        # Manages somebody, but not the owner of the files.
        cls.other_manager = person("other_manager", cls.company_a)
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            reporting_manager_id=cls.other_manager
        )
        # Every permission there is, in the other company and in this one.
        everything = Permission.objects.all()
        person("other_company_admin", cls.company_b)
        cls.users["other_company_admin"].user_permissions.set(everything)
        person("company_admin", cls.company_a)
        cls.users["company_admin"].user_permissions.set(everything)
        cls.recruiter = person("recruiter", cls.company_a)
        cls.stage_manager = person("stage_manager", cls.company_a)
        cls.interviewer = person("interviewer", cls.company_a)

        cls.recruitment = make_recruitment(company=cls.company_a, title="Opening")
        cls.recruitment.recruitment_managers.add(cls.recruiter)
        cls.stage = make_stage(recruitment=cls.recruitment)
        cls.stage.stage_managers.add(cls.stage_manager)
        cls.candidate = make_candidate(
            recruitment=cls.recruitment, stage=cls.stage, email="cand@test.horilla"
        )
        interview = model("recruitment.InterviewSchedule").objects.create(
            candidate_id=cls.candidate,
            interview_date=TODAY,
            interview_time="10:00",
        )
        interview.employee_id.add(cls.interviewer)

    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)

    def write(self, path):
        full = os.path.join(self.media, *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(BODY)
        return path

    def read(self, persona, path, **extra):
        response = self.client_as(persona).get(f"/media/{path}", **extra)
        body = (
            b"".join(response.streaming_content)
            if response.streaming
            else response.content
        )
        return response.status_code, body

    def assert_reads(self, persona, path):
        self.assertEqual(self.read(persona, path), (200, BODY), f"{persona}: {path}")

    def assert_refused(self, persona, path):
        status, body = self.read(persona, path)
        self.assertEqual(
            status, 302 if persona == "anonymous" else 404, f"{persona}: {path}"
        )
        self.assertNotIn(BODY, body)

    # -- one owner record per file field: (record, readers) -----------------

    def own(self, label, readers=OWNER_AND_MANAGER, **fields):
        return model(label).objects.create(**fields), readers

    def through(self, file_label, link, parent, readers=OWNER_AND_MANAGER, **fields):
        """A file row attached to ``parent`` through its ``link`` field."""
        row = model(file_label).objects.create(**fields)
        getattr(parent, link).add(row)
        return row, readers

    def comment(self, label, request):
        return model(label).objects.create(
            request_id=request, employee_id=self.report, comment="text"
        )

    def leave(self):
        return make_leave_request(
            employee=self.report,
            leave_type=make_leave_type(),
            start_date=TODAY,
            end_date=TODAY,
        )

    def asset(self):
        category = model("asset.AssetCategory").objects.create(
            asset_category_name="Laptops", asset_category_description="text"
        )
        category.company_id.add(self.company_a)
        return model("asset.Asset").objects.create(
            asset_name="Laptop",
            asset_tracking_id="LAP-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1,
            asset_category_id=category,
        )

    def reimbursement(self, **fields):
        # save() makes the request's user the owner, so set the owner after it.
        model_class = model("payroll.Reimbursement")
        row = model_class(
            title="Taxi",
            type="reimbursement",
            employee_id=self.report,
            allowance_on=TODAY,
            amount=1,
            **fields,
        )
        models.Model.save(row)
        return row

    def offboarding_employee(self):
        offboarding = model("offboarding.Offboarding").objects.create(
            title="Exit", description="text", company_id=self.company_a
        )
        offboarding.managers.add(self.recruiter)
        stage = model("offboarding.OffboardingStage").objects.filter(
            offboarding_id=offboarding
        )[0]
        return model("offboarding.OffboardingEmployee").objects.create(
            employee_id=self.report, stage_id=stage
        )

    def ticket(self):
        ticket_type = model("helpdesk.TicketType").objects.create(
            title="Pay", type="request", prefix="PAY"
        )
        ticket = model("helpdesk.Ticket").objects.create(
            title="Payslip",
            employee_id=self.report,
            ticket_type=ticket_type,
            description="text",
            assigning_type="individual",
            raised_on=str(self.recruiter.pk),
        )
        ticket.assigned_to.add(self.recruiter)
        return ticket

    def import_job(self, **fields):
        job, _readers = self.own(
            "master_import.ImportJob",
            dataset="assets",
            original_name="a.xlsx",
            created_by=self.users["hr_manager"],
            company_id=self.company_a,
            **{"file": upload(), **fields},
        )
        return job, ("hr_manager",)

    def project(self, **fields):
        project = model("project.Project").objects.create(
            title="Move",
            start_date=TODAY,
            description="text",
            company_id=self.company_a,
            **fields,
        )
        project.managers.add(self.manager)
        return project

    def task(self):
        task = model("project.Task").objects.create(
            title="Pack", project=self.project(), description="t", document=upload()
        )
        task.task_members.add(self.report)
        return task

    def disciplinary_action(self):
        action = model("employee.Actiontype").objects.create(
            title="Warning", action_type="warning"
        )
        row = model("employee.DisciplinaryAction").objects.create(
            action=action, description="t", start_date=TODAY, attachment=upload()
        )
        row.employee_id.add(self.report)
        return row

    def asset_assignment(self):
        return model("asset.AssetAssignment").objects.create(
            asset_id=self.asset(),
            assigned_to_employee_id=self.report,
            assigned_by_employee_id=self.recruiter,
        )

    def saved_on(self, record, field):
        setattr(record, field, upload())
        models.Model.save(record, update_fields=[field])
        return record

    RECRUITERS = ("recruiter", "stage_manager")

    BUILDERS = {
        "additional_info.AdditionalInfoValue.value_file": lambda t: t.own(
            "additional_info.AdditionalInfoValue",
            employee_id=t.report,
            field=model("additional_info.AdditionalInfoField").objects.create(
                label="Permit", key="permit", field_type="file"
            ),
            value_file=upload(),
        ),
        "asset.AssetDocuments.file": lambda t: t.own(
            "asset.AssetDocuments",
            readers=("hr_manager",),
            asset_report=model("asset.AssetReport").objects.create(
                title="Broken", asset_id=t.asset()
            ),
            file=upload(),
        ),
        "asset.ReturnImages.image": lambda t: t.through(
            "asset.ReturnImages",
            "return_images",
            t.asset_assignment(),
            readers=(*OWNER_AND_MANAGER, "recruiter"),
            image=upload(),
        ),
        "attendance.AttendanceRequestFile.file": lambda t: t.through(
            "attendance.AttendanceRequestFile",
            "files",
            t.comment(
                "attendance.AttendanceRequestComment",
                make_attendance(employee=t.report, attendance_date=TODAY),
            ),
            file=upload(),
        ),
        "base.Attachment.file": lambda t: t.own("base.Attachment", file=upload()),
        "base.BaserequestFile.file": lambda t: t.through(
            "base.BaserequestFile",
            "files",
            t.comment(
                "base.WorkTypeRequestComment",
                model("base.WorkTypeRequest").objects.create(
                    employee_id=t.report,
                    work_type_id=model("base.WorkType").objects.create(
                        work_type="Remote"
                    ),
                    requested_date=TODAY,
                    requested_till=TODAY,
                    description="t",
                ),
            ),
            file=upload(),
        ),
        "base.Company.icon": lambda t: (t.saved_on(t.company_a, "icon"), ()),
        "employee.DisciplinaryAction.attachment": lambda t: (
            t.disciplinary_action(),
            OWNER_AND_MANAGER,
        ),
        "employee.Employee.employee_profile": lambda t: (
            t.saved_on(t.report, "employee_profile"),
            (),
        ),
        # The employee does not see the notes written about them.
        "employee.NoteFiles.files": lambda t: t.through(
            "employee.NoteFiles",
            "note_files",
            model("employee.EmployeeNote").objects.create(
                employee_id=t.report, description="t", updated_by=t.hr
            ),
            readers=("manager_of_one", "hr_manager"),
            files=upload(),
        ),
        "employee.PolicyMultipleFile.attachment": lambda t: t.own(
            "employee.PolicyMultipleFile", attachment=upload()
        ),
        "facedetection.EmployeeFaceDetection.image": lambda t: t.own(
            "facedetection.EmployeeFaceDetection",
            employee_id=t.report,
            image=SimpleUploadedFile(f"{t.report.pk}.jpg", BODY),
        ),
        "facedetection.FaceRegistrationRequest.image": lambda t: t.own(
            "facedetection.FaceRegistrationRequest",
            employee_id=t.report,
            method="approval",
            image=SimpleUploadedFile(f"{t.report.pk}.jpg", BODY),
        ),
        "helpdesk.Attachment.file": lambda t: t.own(
            "helpdesk.Attachment",
            readers=(*OWNER_AND_MANAGER, "recruiter"),
            ticket=t.ticket(),
            file=upload(),
        ),
        "horilla_backup.GoogleDriveBackup.oauth_credentials_file": lambda t: t.own(
            "horilla_backup.GoogleDriveBackup",
            readers=(),
            gdrive_folder_id="folder",
            oauth_credentials_file=upload("keys.json"),
        ),
        "horilla_documents.Document.document": lambda t: t.own(
            "horilla_documents.Document",
            title="Passport",
            employee_id=t.report,
            document=upload(),
        ),
        "horilla_firma.FirmaSignatureRequest.signed_document": lambda t: t.own(
            "horilla_firma.FirmaSignatureRequest",
            readers=t.RECRUITERS,
            candidate_id=t.candidate,
            title="Offer",
            source="document",
            recipient_name="C",
            recipient_email="c@test.horilla",
            signed_document=upload("signed.pdf"),
        ),
        "leave.LeaveAllocationRequest.attachment": lambda t: t.own(
            "leave.LeaveAllocationRequest",
            employee_id=t.report,
            leave_type_id=make_leave_type(),
            requested_days=1,
            description="t",
            attachment=upload(),
        ),
        "leave.LeaveRequest.attachment": lambda t: (
            t.saved_on(t.leave(), "attachment"),
            OWNER_AND_MANAGER,
        ),
        "leave.LeaveType.icon": lambda t: (t.saved_on(make_leave_type(), "icon"), ()),
        "leave.LeaverequestFile.file": lambda t: t.through(
            "leave.LeaverequestFile",
            "files",
            t.comment("leave.LeaverequestComment", t.leave()),
            file=upload(),
        ),
        "master_import.ImportJob.error_file": lambda t: t.import_job(
            error_file=upload()
        ),
        "master_import.ImportJob.file": lambda t: t.import_job(),
        # Exit notes are for the people running the exit, not for the leaver.
        "offboarding.OffboardingStageMultipleFile.attachment": lambda t: t.through(
            "offboarding.OffboardingStageMultipleFile",
            "attachments",
            model("offboarding.OffboardingNote").objects.create(
                employee_id=t.offboarding_employee(), description="t"
            ),
            readers=("recruiter", "hr_manager"),
            attachment=upload(),
        ),
        "offboarding.ResignationFile.file": lambda t: t.through(
            "offboarding.ResignationFile",
            "files",
            t.comment(
                "offboarding.ResignationComment",
                make_resignation(employee=t.report, planned_to_leave_on=TODAY),
            ),
            file=upload(),
        ),
        "onboarding.OnboardingPortal.profile": lambda t: t.own(
            "onboarding.OnboardingPortal",
            candidate_id=t.candidate,
            token="t",
            profile=upload("me.png"),
        ),
        "payroll.Contract.contract_document": lambda t: (
            t.saved_on(
                make_contract(employee=t.report, start_date=TODAY),
                "contract_document",
            ),
            (*OWNER_AND_MANAGER, "payroll_manager"),
        ),
        "payroll.Reimbursement.attachment": lambda t: (
            t.reimbursement(attachment=upload()),
            (*OWNER_AND_MANAGER, "payroll_manager"),
        ),
        "payroll.ReimbursementFile.file": lambda t: t.through(
            "payroll.ReimbursementFile",
            "files",
            t.comment("payroll.ReimbursementrequestComment", t.reimbursement()),
            file=upload(),
        ),
        "payroll.ReimbursementMultipleAttachment.attachment": lambda t: t.through(
            "payroll.ReimbursementMultipleAttachment",
            "other_attachments",
            t.reimbursement(),
            attachment=upload(),
        ),
        "project.Project.document": lambda t: (
            t.project(document=upload()),
            ("manager_of_one", "hr_manager"),
        ),
        "project.Task.document": lambda t: (t.task(), OWNER_AND_MANAGER),
        "recruitment.Candidate.profile": lambda t: (
            t.saved_on(t.candidate, "profile"),
            (),
        ),
        "recruitment.Candidate.resume": lambda t: (
            t.saved_on(t.candidate, "resume"),
            (*t.RECRUITERS, "interviewer", "hr_manager"),
        ),
        "recruitment.CandidateDocument.document": lambda t: t.own(
            "recruitment.CandidateDocument",
            readers=(*t.RECRUITERS, "hr_manager"),
            title="Passport",
            candidate_id=t.candidate,
            document=upload(),
        ),
        "recruitment.RecruitmentSurveyAnswer.attachment": lambda t: t.own(
            "recruitment.RecruitmentSurveyAnswer",
            readers=(*t.RECRUITERS, "hr_manager"),
            candidate_id=t.candidate,
            recruitment_id=t.recruitment,
            answer_json="{}",
            attachment=upload(),
        ),
        "recruitment.Resume.file": lambda t: t.own(
            "recruitment.Resume",
            readers=(*t.RECRUITERS, "hr_manager"),
            recruitment_id=t.recruitment,
            file=upload("cv.pdf"),
        ),
        "recruitment.StageFiles.files": lambda t: t.through(
            "recruitment.StageFiles",
            "stage_files",
            model("recruitment.StageNote").objects.create(
                candidate_id=t.candidate, stage_id=t.stage, description="t"
            ),
            readers=(*t.RECRUITERS, "hr_manager"),
            files=upload(),
        ),
    }


class EveryFileFieldTests(MediaCase):
    def test_every_file_field_is_covered(self):
        """Fails for a new file field until it has a rule and an entry above."""
        from base.media_access import MEDIA_RULES

        fields = installed_file_fields()
        self.assertGreater(len(fields), 30)
        self.assertEqual(sorted(fields - set(MEDIA_RULES)), [], "no media rule")
        self.assertEqual(sorted(fields - set(self.BUILDERS)), [], "no test entry")

    def test_each_file_reaches_its_readers_only(self):
        for label in sorted(installed_file_fields() & set(self.BUILDERS)):
            # Each field starts from a clean slate.
            with self.subTest(field=label), transaction.atomic():
                record, readers = self.BUILDERS[label](self)
                path = getattr(record, label.rsplit(".", 1)[1]).name
                self.assertTrue(path)
                self._check(label, path, readers)
                transaction.set_rollback(True)

    def _check(self, label, path, readers):
        if label in SHOWN_TO_ALL_EMPLOYEES:
            for persona in ("employee", "other_company_employee", "superuser"):
                self.assert_reads(persona, path)
            if label in SHOWN_WITHOUT_LOGIN:
                self.assert_reads("anonymous", path)
            else:
                self.assert_refused("anonymous", path)
            return
        for persona in (
            "anonymous",
            "employee",
            "other_manager",
            "other_company_employee",
            "other_company_admin",
        ):
            self.assert_refused(persona, path)
        if label in CREDENTIALS:
            self.assert_refused("company_admin", path)
            self.assert_refused("superuser", path)
            return
        self.assertTrue(readers, "name at least one rightful reader")
        for persona in (*readers, "superuser"):
            self.assert_reads(persona, path)
        if not label.startswith("master_import."):
            self.assert_reads("company_admin", path)


class FilesWithoutARecordTests(MediaCase):
    PATHS = (
        "exports/report.txt",
        "at-the-root.txt",
        "face_reference/999.jpg",
        "master_import/errors/old.xlsx",
        "media/dynamic_fields/contract.pdf",
        "payroll/contract/contract_document/replaced.pdf",
    )

    def test_only_a_superuser_reads_a_file_no_record_holds(self):
        for path in self.PATHS:
            self.write(path)
            with self.subTest(path=path):
                self.assert_refused("employee", path)
                self.assert_refused("company_admin", path)
                self.assert_refused("anonymous", path)
                self.assert_reads("superuser", path)

    def test_a_replaced_credentials_file_is_served_to_nobody(self):
        for folder in ("gdrive_oauth_credentials_file", "gdrive_service_account_file"):
            path = self.write(f"{folder}/old.json")
            self.assert_refused("company_admin", path)
            self.assert_refused("superuser", path)

    def test_a_record_still_opens_its_file_in_an_old_folder(self):
        path = self.write("old_documents/passport.pdf")
        model("horilla_documents.Document").objects.create(
            title="Passport", employee_id=self.report, document=path
        )
        self.assert_reads("report", path)
        self.assert_refused("employee", path)

    def test_a_refusal_is_logged_with_path_and_user(self):
        path = self.write("exports/report.txt")
        with self.assertLogs("base.views", "WARNING") as logs:
            self.assert_refused("employee", path)
        self.assertIn("'exports/report.txt'", logs.output[0])
        self.assertIn(f"user_id={self.employee_user.pk}", logs.output[0])

    def test_another_spelling_of_a_path_changes_nothing(self):
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        for spelling in (
            f"base/company/icon/../../../{document.document.name}",
            document.document.name.replace("/", "//"),
        ):
            with self.subTest(spelling=spelling):
                for persona in ("anonymous", "employee"):
                    status, body = self.read(persona, spelling)
                    self.assertNotEqual(status, 200)
                    self.assertNotIn(BODY, body)


class SurveyUploadTests(MediaCase):
    """All but one of the files of a survey are known only from the answers."""

    def answer(self, candidate, paths):
        return model("recruitment.RecruitmentSurveyAnswer").objects.create(
            candidate_id=candidate,
            recruitment_id=candidate.recruitment_id,
            answer_json=json.dumps({"File": paths}),
        )

    def test_upload_follows_the_candidate(self):
        path = self.write("recruitment_attachment/0a1b2c3d_r\u00e9sum\u00e9.pdf")
        self.answer(self.candidate, [path])
        for persona in ("recruiter", "stage_manager", "hr_manager"):
            self.assert_reads(persona, path)
        for persona in ("anonymous", "employee", "other_manager"):
            self.assert_refused(persona, path)
        self.assert_refused("other_company_admin", path)

    def test_naming_a_file_in_an_own_application_opens_nothing(self):
        path = self.write("recruitment_attachment/0a1b2c3d_id.pdf")
        self.answer(self.candidate, [path])
        own = make_recruitment(
            company=self.company_a,
            title="Own opening",
            job_position=make_job_position(title="Own role"),
        )
        own.recruitment_managers.add(self.employee)
        applicant = make_candidate(recruitment=own, email="me@test.horilla")
        self.answer(applicant, [path])
        self.assert_refused("employee", path)
        self.assert_reads("hr_manager", path)


class ReadersOfSpecialRecordsTests(MediaCase):
    def test_nominated_leave_approver_reads_the_attachment(self):
        leave = self.saved_on(self.leave(), "attachment")
        self.assert_refused("other_manager", leave.attachment.name)
        model("leave.LeaveRequestConditionApproval").objects.create(
            sequence=1,
            leave_request_id=leave,
            manager_id=self.other_manager,
        )
        self.assert_reads("other_manager", leave.attachment.name)

    def test_shift_request_file_reaches_the_employee_asked_to_take_over(self):
        shift = model("base.EmployeeShift").objects.create(employee_shift="Night")
        request = model("base.ShiftRequest").objects.create(
            employee_id=self.report,
            shift_id=shift,
            requested_date=TODAY,
            requested_till=TODAY + timedelta(days=1),
            reallocate_to=self.recruiter,
            description="t",
        )
        row, _readers = self.through(
            "base.BaserequestFile",
            "files",
            self.comment("base.ShiftRequestComment", request),
            file=upload(),
        )
        for persona in ("report", "manager_of_one", "recruiter", "hr_manager"):
            self.assert_reads(persona, row.file.name)
        self.assert_refused("employee", row.file.name)

    def test_onboarding_manager_reads_the_resume(self):
        self.saved_on(self.candidate, "resume")
        path = self.candidate.resume.name
        self.assert_refused("employee", path)
        stage = model("onboarding.OnboardingStage").objects.create(
            stage_title="Papers", recruitment_id=self.recruitment
        )
        stage.employee_id.add(self.employee)
        # Not before the candidate is in onboarding.
        self.assert_refused("employee", path)
        model("onboarding.CandidateStage").objects.create(
            candidate_id=self.candidate, onboarding_stage_id=stage
        )
        self.assert_reads("employee", path)

    def test_uploader_reads_a_comment_file(self):
        row, _readers = self.BUILDERS["attendance.AttendanceRequestFile.file"](self)
        type(row).objects.filter(pk=row.pk).update(created_by=self.employee_user)
        self.assert_reads("employee", row.file.name)

    def test_add_on_app_can_register_its_field(self):
        from base import media_access

        label = "horilla_documents.Document.document"
        saved = media_access.MEDIA_RULES[label]
        self.addCleanup(media_access.register_media_rule, label, saved)
        document, _readers = self.BUILDERS[label](self)
        media_access.register_media_rule(label, lambda user, record: True)
        self.assert_reads("employee", document.document.name)


class TokenRequestTests(MediaCase):
    """The mobile app reads files with a token and without a session."""

    def read_with_token(self, persona, path):
        token = AccessToken.for_user(self.users[persona])
        return self.read(None, path, HTTP_AUTHORIZATION=f"Bearer {token}")[0]

    def test_token_follows_the_same_rules_and_company(self):
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        path = document.document.name
        for persona, status in (
            ("report", 200),
            ("manager_of_one", 200),
            ("company_admin", 200),
            ("superuser", 200),
            ("employee", 404),
            ("other_company_admin", 404),
        ):
            with self.subTest(persona=persona):
                self.assertEqual(self.read_with_token(persona, path), status)

    def test_user_without_a_company_gets_only_the_shared_files(self):
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        EmployeeWorkInformation.objects.filter(
            employee_id__employee_user_id=self.users["other_company_admin"]
        ).update(company_id=None)
        path = document.document.name
        self.assertEqual(self.read_with_token("other_company_admin", path), 404)
        self.write("employee/profile/avatar.png")
        self.assertEqual(
            self.read_with_token("other_company_admin", "employee/profile/avatar.png"),
            200,
        )

    def test_token_of_an_archived_employee_opens_nothing(self):
        """The API refuses such a token at once; so does the file address."""
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        path = document.document.name
        self.assertEqual(self.read_with_token("report", path), 200)
        Employee.objects.filter(pk=self.report.pk).update(is_active=False)
        self.assertEqual(self.read_with_token("report", path), 302)

    def test_token_of_a_closed_or_deleted_account_leads_to_the_login_page(self):
        document, _readers = self.BUILDERS["horilla_documents.Document.document"](self)
        path = document.document.name
        user = self.users["report"]
        header = {"HTTP_AUTHORIZATION": f"Bearer {AccessToken.for_user(user)}"}
        user.is_active = False
        user.save()
        self.assertEqual(self.read(None, path, **header)[0], 302)
        removed = make_user("removed")
        header = {"HTTP_AUTHORIZATION": f"Bearer {AccessToken.for_user(removed)}"}
        removed.delete()
        self.assertEqual(self.read(None, path, **header)[0], 302)


def subclasses(parent):
    for child in parent.__subclasses__():
        yield child
        yield from subclasses(child)


class ExistingFilesByIdTests(MediaCase):
    """
    Whoever may read a record may read the files attached to it, so a caller must
    not be able to attach a file that is already there by naming its id.
    """

    def attached_file_models(self):
        return {
            model(label.rsplit(".", 1)[0])
            for label, rule in MEDIA_RULES.items()
            if apps.is_installed(label.split(".")[0])
            and "_attached_to" in rule.__qualname__
        }

    def test_no_serializer_or_form_takes_the_id_of_a_file(self):
        files = self.attached_file_models()
        self.assertGreater(len(files), 5)
        for config in apps.get_app_configs():
            for name in ("forms", "serializers"):
                if importlib.util.find_spec(f"{config.name}.{name}"):
                    importlib.import_module(f"{config.name}.{name}")
        for module in pkgutil.walk_packages(horilla_api.__path__, "horilla_api."):
            if ".tests" not in module.name:
                importlib.import_module(module.name)

        def takes_ids(field):
            field = getattr(field, "child_relation", field)
            queryset = getattr(field, "queryset", None)
            return queryset is not None and queryset.model in files

        found, seen = [], 0
        for item in set(subclasses(serializers.ModelSerializer)):
            if getattr(getattr(item, "Meta", None), "model", None) is None:
                continue
            seen += 1
            for name, field in item().get_fields().items():
                if not field.read_only and takes_ids(field):
                    found.append(f"{item.__module__}.{item.__name__}.{name}")
        self.assertGreater(seen, 100)
        seen = 0
        for item in set(subclasses(forms.ModelForm)):
            seen += 1
            if any(takes_ids(field) for field in item.base_fields.values()):
                # some forms replace the field by an upload when they are built
                for name, field in item().fields.items():
                    if takes_ids(field):
                        found.append(f"{item.__module__}.{item.__name__}.{name}")
        self.assertGreater(seen, 200)
        self.assertEqual([], sorted(found))

    def test_the_asset_api_does_not_attach_a_photo_by_id(self):
        photo, _readers = self.BUILDERS["asset.ReturnImages.image"](self)
        path = photo.image.name
        self.users["other_company_employee"].user_permissions.set(
            Permission.objects.filter(content_type__app_label="asset")
        )
        self.assert_refused("other_company_employee", path)
        category = model("asset.AssetCategory").objects.create(
            asset_category_name="Laptops of B", asset_category_description="text"
        )
        category.company_id.add(self.company_b)
        asset = model("asset.Asset").objects.create(
            asset_name="Laptop",
            asset_tracking_id="B-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1,
            asset_category_id=category,
        )
        person = make_employee(company=self.company_b, email="b2@test.horilla")
        response = self.client_as(None).post(
            "/api/asset/asset-allocations/",
            data=json.dumps(
                {
                    "asset_id": asset.pk,
                    "assigned_to_employee_id": person.pk,
                    "assigned_by_employee_id": self.other.pk,
                    "assign_images": [photo.pk],
                    "return_images": [photo.pk],
                }
            ),
            content_type="application/json",
            HTTP_AUTHORIZATION="Bearer "
            + str(AccessToken.for_user(self.users["other_company_employee"])),
        )
        self.assertEqual(response.status_code, 201, response.content[:300])
        self.assertEqual(response.json()["assign_images"], [])
        self.assert_refused("other_company_employee", path)
