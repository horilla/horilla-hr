"""Sibling routes of the profile tabs: the record in the URL decides who may open it (H3).

The target is ``report``. Allowed: ``report`` (the owner), ``manager_of_one``
(the real reporting manager), HR holding the permission. Refused: ``employee``
(unrelated) and ``other_team_manager`` (reporting manager of someone else).
"""

from __future__ import annotations

import datetime

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile

from base.models import (
    EmailLog,
    RotatingShift,
    RotatingShiftAssign,
    RotatingWorkType,
    RotatingWorkTypeAssign,
    WorkType,
)
from employee.models import EmployeeWorkInformation
from horilla.testkit import make_employee, make_user
from horilla.testkit.factories import (
    make_attendance,
    make_candidate,
    make_job_position,
    make_recruitment,
    make_shift,
    make_stage,
)
from horilla.tests.security.base import PASSWORD, SecurityProofCase

NAME = "Report Proof"
TODAY = datetime.date.today()


class SiblingRouteBase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.other_manager_user = make_user("other_team_manager", password=PASSWORD)
        cls.other_manager = make_employee(
            company=cls.company_a,
            email="other_team_manager@test.horilla",
            first_name="Other",
            last_name="Manager",
            user=cls.other_manager_user,
        )
        EmployeeWorkInformation.objects.filter(employee_id=cls.colleague).update(
            reporting_manager_id=cls.other_manager
        )
        cls.users["other_team_manager"] = cls.other_manager_user

    def get(self, persona, url):
        return self.client_as(persona).get(url, **self.HTMX)

    def assertOpens(self, persona, url):
        response = self.get(persona, url)
        self.assertEqual(response.status_code, 200, (persona, url))
        body = response.content.decode(errors="ignore")
        self.assertIn(NAME, body, f"{persona} should see the record at {url}")
        self.assertNotIn("oh-404__title", body)

    def assertRefused(self, persona, url):
        response = self.get(persona, url)
        self.assertNotEqual(response.status_code, 500, (persona, url))
        # Either the no-permission page or an empty "no record" answer: what
        # matters is that the record's data is not in it.
        self.assertNotLeaked(response, NAME)

    def check(self, url, allowed=("report", "manager_of_one", "hr_manager")):
        for persona in allowed:
            with self.subTest(allowed=persona):
                self.assertOpens(persona, url)
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            with self.subTest(refused=persona):
                self.assertRefused(persona, url)


class EmployeeViewHeaderTests(SiblingRouteBase):
    def test_employee_view_header_h3(self):
        url = f"/employee/employee-view/{self.report.pk}/"
        for persona in ("employee", "other_team_manager"):
            with self.subTest(refused=persona):
                self.assertDenied(self.client_as(persona).get(url))
        # Another company's employee cannot see the record at all: the view
        # refuses (a record the caller cannot see no longer opens the view).
        response = self.client_as("other_company_employee").get(url)
        (
            self.assertNotEqual(response.status_code, 200)
            if response.status_code == 302
            else self.assertDenied(response)
        )

    def test_employee_view_header_owner_manager_hr_keep_access(self):
        url = f"/employee/employee-view/{self.report.pk}/"
        for persona in ("report", "manager_of_one", "hr_manager", "superuser"):
            with self.subTest(persona=persona):
                response = self.client_as(persona).get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(b"oh-404__title", response.content)


class RecordDetailRouteTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        shift_a, shift_b = make_shift("H3 Day"), make_shift("H3 Night")
        wt_a = WorkType.objects.create(work_type="H3 Office")
        wt_b = WorkType.objects.create(work_type="H3 Remote")
        rwt = RotatingWorkType.objects.create(
            name="H3 rota", work_type1=wt_a, work_type2=wt_b
        )
        cls.rwt_assign = RotatingWorkTypeAssign.objects.create(
            employee_id=cls.report,
            rotating_work_type_id=rwt,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_work_type=wt_a,
            next_work_type=wt_b,
            based_on="after",
        )
        rshift = RotatingShift.objects.create(
            name="H3 shift rota", shift1=shift_a, shift2=shift_b
        )
        cls.rs_assign = RotatingShiftAssign.objects.create(
            employee_id=cls.report,
            rotating_shift_id=rshift,
            start_date=TODAY,
            next_change_date=TODAY + datetime.timedelta(days=7),
            current_shift=shift_a,
            next_shift=shift_b,
            based_on="after",
        )
        cls.attendance = make_attendance(
            employee=cls.report, attendance_date=TODAY - datetime.timedelta(days=3)
        )
        cls.log = EmailLog.objects.create(
            subject="H3 subject",
            body="H3 body",
            from_email="hr@test.horilla",
            to=cls.report.get_mail(),
            status="sent",
            company_id=cls.company_a,
        )

    def test_work_rotating_detail_h3(self):
        self.check(f"/work-rotating-detail-view/{self.rwt_assign.pk}/")

    def test_individual_work_rotating_detail_h3(self):
        self.check(f"/individual-work-rotating-detail-view/{self.rwt_assign.pk}/")

    def test_rotating_shift_individual_detail_h3(self):
        self.check(f"/rotating-shift-individual-detail-view/{self.rs_assign.pk}/")

    def test_validate_detail_h3(self):
        # The manager-facing validate tab: its list never holds the viewer's own
        # records, so the owner is not part of its audience.
        self.check(
            f"/attendance/validate-detail-view/{self.attendance.pk}/",
            allowed=("manager_of_one", "hr_manager"),
        )

    def test_individual_validate_detail_h3(self):
        self.check(f"/attendance/individual-validate-detail-view/{self.attendance.pk}/")

    def test_attendances_tab_detail_h3(self):
        self.check(f"/attendance/attendances-tab-detail-view/{self.attendance.pk}/")

    def test_mail_log_detail_h3(self):
        url = f"/individual-mail-log-detail/{self.log.pk}/"
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(allowed=persona):
                response = self.get(persona, url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("H3 body", response.content.decode(errors="ignore"))
        for persona in ("employee", "other_team_manager"):
            with self.subTest(refused=persona):
                response = self.get(persona, url)
                self.assertNotEqual(response.status_code, 500)
                self.assertNotLeaked(response, "H3 body")


class OffboardingDetailTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import (
            Offboarding,
            OffboardingEmployee,
            OffboardingStage,
        )

        cls.off = Offboarding.objects.create(
            title="H3 exit", description="x", company_id=cls.company_a
        )
        cls.stage_manager = cls.other_manager
        cls.off.managers.add(cls.manager)
        cls.notice = OffboardingStage.objects.get(
            offboarding_id=cls.off, type="notice_period"
        )
        cls.oe = OffboardingEmployee.objects.create(
            employee_id=cls.report, stage_id=cls.notice
        )
        # A manager of a different offboarding.
        cls.off2 = Offboarding.objects.create(
            title="H3 other", description="x", company_id=cls.company_a
        )
        cls.off2.managers.add(cls.other_manager)

    def test_offboarding_individual_view_h3(self):
        url = f"/offboarding/offboarding-individual-view/{self.oe.pk}/"
        # The offboarding's own manager, the employee and HR keep access.
        for persona in ("report", "manager_of_one", "hr_manager"):
            with self.subTest(allowed=persona):
                self.assertOpens(persona, url)
        for persona in ("employee", "other_team_manager", "other_company_employee"):
            with self.subTest(refused=persona):
                self.assertRefused(persona, url)


class NoteFileRouteTests(SiblingRouteBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from recruitment.models import StageFiles, StageNote

        cls.rec = make_recruitment(company=cls.company_a, title="H3 opening")
        cls.rec.recruitment_managers.add(cls.manager)
        cls.stage = make_stage(recruitment=cls.rec)
        cls.cand = make_candidate(
            recruitment=cls.rec, email="h3cand@test.horilla", stage=cls.stage
        )
        cls.note = StageNote.objects.create(
            candidate_id=cls.cand,
            stage_id=cls.stage,
            description="H3 note",
            updated_by=cls.manager,
        )
        cls.rec2 = make_recruitment(
            company=cls.company_a,
            title="H3 other opening",
            job_position=make_job_position(title="H3 Other Role"),
        )
        cls.rec2.recruitment_managers.add(cls.other_manager)
        # A stage manager of the candidate's own recruitment.
        cls.stage.stage_managers.add(cls.colleague)
        cls.StageFiles = StageFiles
        cls.hr_user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="recruitment",
                codename__in=("change_stagenote", "add_stagenote"),
            )
        )

    def _new_file(self):
        f = self.StageFiles.objects.create(files=SimpleUploadedFile("h3.txt", b"x"))
        self.note.stage_files.add(f)
        return f

    def _upload(self, persona, route):
        return self.client_as(persona).post(
            f"/recruitment/{route}/{self.note.pk}/",
            {"files": SimpleUploadedFile("up.txt", b"data")},
            **self.HTMX,
        )

    def _files(self):
        return self.note.stage_files.count()

    def test_add_more_files_individual_h3(self):
        for route in ("add-more-files-individual", "add-more-files"):
            for persona in ("employee", "other_team_manager", "other_company_employee"):
                with self.subTest(route=route, refused=persona):
                    before = self._files()
                    self._upload(persona, route)
                    self.assertEqual(self._files(), before)

    def test_add_more_files_recruitment_staff_and_hr_keep_access(self):
        for route in ("add-more-files-individual", "add-more-files"):
            for persona in ("manager_of_one", "colleague", "hr_manager"):
                with self.subTest(route=route, allowed=persona):
                    before = self._files()
                    response = self._upload(persona, route)
                    self.assertNotEqual(response.status_code, 500)
                    self.assertEqual(self._files(), before + 1)

    def test_delete_individual_note_file_h3(self):
        for route in ("delete-individual-note-file", "delete-stage-note-file"):
            for persona in ("employee", "other_team_manager", "other_company_employee"):
                with self.subTest(route=route, refused=persona):
                    f = self._new_file()
                    self.client_as(persona).post(
                        f"/recruitment/{route}/{f.pk}/", **self.HTMX
                    )
                    self.assertTrue(self.StageFiles.objects.filter(pk=f.pk).exists())

    def test_delete_note_file_recruitment_staff_and_hr_keep_access(self):
        for route in ("delete-individual-note-file", "delete-stage-note-file"):
            for persona in ("manager_of_one", "colleague", "hr_manager"):
                with self.subTest(route=route, allowed=persona):
                    f = self._new_file()
                    self.client_as(persona).post(
                        f"/recruitment/{route}/{f.pk}/", **self.HTMX
                    )
                    self.assertFalse(self.StageFiles.objects.filter(pk=f.pk).exists())
