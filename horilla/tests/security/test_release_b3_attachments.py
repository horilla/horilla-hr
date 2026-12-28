"""The files of a comment, a note or a claim belong to the company of that record."""

import datetime

from django.core.files.base import ContentFile
from django.urls import reverse

from base.models import (
    BaserequestFile,
    Department,
    JobPosition,
    WorkType,
    WorkTypeRequest,
    WorkTypeRequestComment,
)
from horilla.horilla_middlewares import set_selected_company
from horilla.tests.security.test_release_b3_company_records import CompanyAdminCase
from horilla_auth.models import HorillaUser
from offboarding.models import ResignationComment, ResignationFile, ResignationLetter
from payroll.models.models import (
    Reimbursement,
    ReimbursementFile,
    ReimbursementrequestComment,
)
from project.methods import can_log_time
from project.models import Project, ProjectStage, Task
from recruitment.models import Candidate, Recruitment, Stage, StageFiles, StageNote

DAY = datetime.date(2027, 3, 1)


class CommentFileTests(CompanyAdminCase):
    """``adm`` holds every permission in company A and none in company B."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.claims, cls.letters = {}, {}
        for name, employee in (("A", cls.colleague), ("B", cls.other)):
            claim = Reimbursement.objects.create(
                title=f"Taxi {name}",
                type="reimbursement",
                employee_id=employee,
                allowance_on=DAY,
                amount=10,
                description="x",
            )
            comment = ReimbursementrequestComment.objects.create(
                request_id=claim, employee_id=employee, comment="see file"
            )
            cls.claims[name] = cls.file(ReimbursementFile)
            comment.files.add(cls.claims[name])
            letter = ResignationLetter.objects.create(
                employee_id=employee, title="Leaving", planned_to_leave_on=DAY
            )
            remark = ResignationComment.objects.create(
                request_id=letter, employee_id=employee, comment="see file"
            )
            cls.letters[name] = cls.file(ResignationFile)
            remark.files.add(cls.letters[name])

    @staticmethod
    def file(model, field="file"):
        row = model()
        getattr(row, field).save("note.txt", ContentFile(b"text"), save=False)
        row.save()
        return row

    def left(self, files):
        return {
            name: type(row)._base_manager.filter(pk=row.pk).exists()
            for name, row in files.items()
        }

    def ask_for_all(self, route, files, persona="adm", selected="all"):
        query = "&".join(f"ids={row.pk}" for row in files.values())
        return self.selected(selected, persona).post(
            f"{reverse(route)}?{query}", **self.HTMX
        )

    def test_files_are_deleted_in_the_own_company_only(self):
        for selected in ("all", self.company_a):
            for route, files in (
                ("delete-reimbursement-comment-file", self.claims),
                ("delete-resignation-comment-file", self.letters),
            ):
                with self.subTest(route=route, selected=str(selected)):
                    self.ask_for_all(route, files, selected=selected)
                    self.assertEqual(self.left(files), {"A": False, "B": True})

    def test_the_writer_removes_the_file_of_the_own_comment(self):
        self.ask_for_all(
            "delete-reimbursement-comment-file",
            self.claims,
            persona="colleague",
            selected=self.company_a,
        )
        self.assertEqual(self.left(self.claims), {"A": False, "B": True})

    def test_the_file_of_a_candidate_note(self):
        files = {}
        for name, company in (("A", self.company_a), ("B", self.company_b)):
            position = JobPosition.objects.create(
                job_position=f"Clerk {name}", department_id=self.department(company)
            )
            recruitment = Recruitment.objects.create(
                title=f"Hiring {name}", company_id=company, job_position_id=position
            )
            stage = Stage.objects.filter(recruitment_id=recruitment).first()
            stage = stage or Stage.objects.create(
                recruitment_id=recruitment, stage="Applied", stage_type="applied"
            )
            candidate = Candidate.objects.create(
                name=f"Candidate {name}",
                email=f"cand{name}@test.horilla",
                recruitment_id=recruitment,
                stage_id=stage,
                job_position_id=position,
            )
            note = StageNote.objects.create(
                candidate_id=candidate, stage_id=stage, description="Note"
            )
            files[name] = self.file(StageFiles, "files")
            note.stage_files.add(files[name])
        for selected in ("all", self.company_a):
            client = self.selected(selected)
            for row in files.values():
                client.post(
                    reverse("delete-stage-note-file", args=[row.pk]), **self.HTMX
                )
            with self.subTest(selected=str(selected)):
                self.assertEqual(self.left(files), {"A": False, "B": True})

    @staticmethod
    def department(company):
        row = Department.objects.create(department=f"Office of {company.pk}")
        row.company_id.add(company)
        return row

    def test_a_file_of_two_comments_is_listed_once(self):
        kind = WorkType.objects.create(work_type="Remote")
        kind.company_id.add(self.company_a)
        request = WorkTypeRequest.objects.create(
            employee_id=self.colleague, work_type_id=kind, requested_date=DAY
        )
        row, loose = self.file(BaserequestFile), self.file(BaserequestFile)
        for text in ("one", "two"):
            WorkTypeRequestComment.objects.create(
                request_id=request, employee_id=self.colleague, comment=text
            ).files.add(row)
        self.addCleanup(set_selected_company, None)
        set_selected_company(self.company_a.pk)
        self.assertEqual(self.found(), [row.pk, loose.pk])
        set_selected_company(self.company_b.pk)
        self.assertEqual(self.found(), [loose.pk])

    @staticmethod
    def found():
        rows = BaserequestFile.objects.order_by("pk")
        return list(rows.values_list("pk", flat=True))


class TimeEntryTests(CompanyAdminCase):
    def test_the_permission_counts_for_the_person_and_for_the_task(self):
        tasks = {}
        for name, company in (("A", self.company_a), ("B", self.company_b)):
            project = Project.objects.create(
                title=f"Project {name}",
                start_date=DAY,
                status="in_progress",
                company_id=company,
            )
            stage = ProjectStage.objects.filter(project=project).first()
            stage = stage or ProjectStage.objects.create(title="Do", project=project)
            tasks[name] = Task.objects.create(
                title=f"Task {name}", project=project, stage=stage
            )
        self.addCleanup(set_selected_company, None)
        set_selected_company("all")
        user = HorillaUser.objects.get(pk=self.adm_user.pk)
        answers = {
            person + name: can_log_time(user, employee, task, "project.add_timesheet")
            for person, employee in (("A", self.colleague), ("B", self.other))
            for name, task in tasks.items()
        }
        self.assertEqual(answers, {"AA": True, "AB": False, "BA": False, "BB": False})
