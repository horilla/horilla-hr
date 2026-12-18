"""Proof tests, group 4: helpdesk, pms, project, payroll, API reads, stored XSS.

Each test asserts the SECURE behaviour; on unfixed code it fails.
"""

from __future__ import annotations

import datetime
import json

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from horilla.models import has_xss
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()

# Payloads that execute in the browser (hyperscript and htmx are on every page)
# but contain none of the patterns has_xss looks for.
HYPERSCRIPT = '<b _="on load call alert(1)">x</b>'
HTMX_ON = '<b hx-on::load="alert(1)">x</b>'
HTMX_TRIGGER = '<div hx-post="/x/" hx-trigger="load">x</div>'


def _png_1px():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (1, 1)).save(buf, format="PNG")
    return buf.getvalue()


XSS_PAYLOADS = (HYPERSCRIPT, HTMX_ON, HTMX_TRIGGER)
# Fragments that must never reach a rendered page verbatim.
XSS_MARKERS = ('_="on load', "hx-on::load=", 'hx-trigger="load"')


def api_client(user):
    """API client carrying a real JWT, so the tenant-scoping auth class runs."""
    client = APIClient()
    token = str(RefreshToken.for_user(user).access_token)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


class G4ProofTests(SecurityProofCase):
    # ------------------------------------------------------------------ H4
    def test_exploit_H4_has_xss_flags_htmx_and_hyperscript(self):
        """Attacker stores a hyperscript/htmx attribute payload that has_xss lets through."""
        for payload in XSS_PAYLOADS:
            with self.subTest(payload=payload):
                self.assertTrue(has_xss(payload), f"has_xss passes {payload!r}")

    def test_exploit_H4_REC01_applicant_name(self):
        """Anonymous applicant submits a name with an htmx/hyperscript attribute that reaches the recruiter's list."""
        from horilla.testkit.factories import make_recruitment
        from recruitment.models import Candidate

        rec = make_recruitment(company=self.company_a, title="Open role")
        rec.is_published = True
        rec.save()
        client = self.client_as("anonymous")
        url = reverse("application-form") + f"?recruitmentId={rec.id}"

        def apply(name, email):
            return client.post(
                url,
                {
                    "name": name,
                    "email": email,
                    "mobile": "9999999999",
                    "recruitment_id": rec.id,
                    "job_position_id": rec.job_position_id.id,
                    "gender": "male",
                    "referral_source": "job_board",
                    "resume": SimpleUploadedFile(
                        "cv.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
                    ),
                    "profile": SimpleUploadedFile(
                        "p.png", _png_1px(), content_type="image/png"
                    ),
                },
            )

        # Control: a benign application must go through, or the test proves nothing.
        resp = apply("Plain Applicant", "plain@ok.test")
        self.assertTrue(
            Candidate.objects.filter(email="plain@ok.test").exists(),
            "harness problem: benign application was not stored: "
            f"{resp.status_code} {[str(m) for m in getattr(resp, 'context', None) and resp.context.get('messages', []) or []]}",
        )
        for i, payload in enumerate((HYPERSCRIPT, HTMX_ON)):
            apply(payload, f"applicant{i}@evil.test")
        stored = list(
            Candidate.objects.filter(email__endswith="@evil.test").values_list(
                "name", flat=True
            )
        )
        if not stored:
            return  # refused at save: secure
        # Stored: it must at least be neutralised when the recruiter views it.
        r = self.client_as("hr_manager").get(reverse("list-candidate"), **self.HTMX)
        body = r.content.decode(errors="ignore")
        self.assertIn(
            "Plain Applicant", body, "harness problem: candidate list not rendered"
        )
        for marker in XSS_MARKERS:
            self.assertNotIn(marker, body, f"applicant name rendered raw: {marker}")

    def test_exploit_H4_shift_request_description(self):
        """Employee saves a shift request whose description carries a hyperscript/htmx payload."""
        from base.models import ShiftRequest
        from horilla.testkit import make_shift

        shift = make_shift("Night")
        refused = 0
        for payload in XSS_PAYLOADS:
            req = ShiftRequest(
                employee_id=self.employee,
                shift_id=shift,
                requested_date=TODAY,
                requested_till=TODAY,
                description=payload,
            )
            try:
                req.save()
            except ValidationError:
                refused += 1
        self.assertEqual(
            refused,
            len(XSS_PAYLOADS),
            f"{len(XSS_PAYLOADS) - refused} XSS payload(s) stored in ShiftRequest.description",
        )

    # ----------------------------------------------------------- H11 PMS-30
    def test_exploit_H11(self):
        """Employee claims a ticket raised to another department via GET claim-ticket/<id>/."""
        from base.models import Department
        from helpdesk.models import Ticket, TicketType

        dept = Department.objects.create(department="Legal")
        ttype = TicketType.objects.create(
            title="Grievance", type="complaint", prefix="GRV"
        )
        ticket = Ticket.objects.create(
            title="Private grievance",
            employee_id=self.colleague,
            ticket_type=ttype,
            description="confidential",
            assigning_type="department",
            raised_on=str(dept.id),
        )
        self.client_as("employee").get(
            reverse("claim-ticket", kwargs={"id": ticket.id})
        )
        ticket.refresh_from_db()
        self.assertNotIn(
            self.employee,
            ticket.assigned_to.all(),
            "employee claimed someone else's ticket",
        )

    # ----------------------------------------------------------- H12 PMS-03
    def _objective(self):
        from pms.models import EmployeeObjective, KeyResult, Objective

        kr = KeyResult.objects.create(
            title="KR", description="kr", progress_type="%", duration=30
        )
        obj = Objective.objects.create(
            title="Q1 revenue", description="desc", duration=30
        )
        obj.managers.add(self.manager)
        obj.assignees.add(self.colleague)
        obj.key_result_id.add(kr)
        emp_obj = EmployeeObjective.objects.create(
            objective_id=obj,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        return obj, emp_obj, kr

    def test_exploit_H12(self):
        """Employee posts objective-update/<id>/ to make himself manager and drop the colleague's objective."""
        from pms.models import EmployeeObjective

        obj, emp_obj, kr = self._objective()
        self.client_as("employee").post(
            reverse("objective-update", kwargs={"pk": obj.id}),
            {
                "title": "Hijacked",
                "description": "desc",
                "managers": [self.employee.id],
                "assignees": [self.employee.id],
                "key_result_id": [kr.id],
                "duration": 30,
                "duration_unit": "days",
                "start_date": TODAY.isoformat(),
            },
            **self.HTMX,
        )
        obj.refresh_from_db()
        with self.subTest("title"):
            self.assertEqual(obj.title, "Q1 revenue", "objective title rewritten")
        with self.subTest("managers"):
            self.assertNotIn(
                self.employee, obj.managers.all(), "employee made himself manager"
            )
        with self.subTest("assignee removal"):
            self.assertTrue(
                EmployeeObjective.objects.filter(pk=emp_obj.pk).exists(),
                "colleague's employee objective deleted",
            )

    # ------------------------------------------------------- PMS-50/51/52
    def _project(self):
        from project.models import Project, ProjectStage, Task

        project = Project.objects.create(
            title="Secret project", status="new", start_date=TODAY, description="d"
        )
        Project.objects.filter(pk=project.pk).update(company_id=self.company_a)
        project.refresh_from_db()
        project.managers.add(self.manager)
        stage = ProjectStage.objects.filter(project=project).first()
        task = Task.objects.create(
            title="Secret task", project=project, stage=stage, description="d"
        )
        task.task_managers.add(self.manager)
        return project, stage, task

    def test_exploit_PMS50(self):
        """Employee posts update-project/<id>/ to rename a project and add himself as manager."""
        project, _stage, _task = self._project()
        self.client_as("employee").post(
            reverse("update-project", kwargs={"pk": project.id}),
            {
                "title": "Hijacked project",
                "status": "new",
                "start_date": TODAY.isoformat(),
                "description": "d",
                "managers": [self.employee.id],
            },
            **self.HTMX,
        )
        project.refresh_from_db()
        self.assertEqual(project.title, "Secret project", "project rewritten")
        self.assertNotIn(
            self.employee, project.managers.all(), "employee became project manager"
        )

    def test_exploit_PMS51(self):
        """Employee posts update-task/<id>/ to rename a task and add himself as task manager."""
        project, stage, task = self._project()
        self.client_as("employee").post(
            reverse("update-task", kwargs={"pk": task.id}),
            {
                "title": "Hijacked task",
                "project": project.id,
                "stage": stage.id,
                "description": "d",
                "status": "to_do",
                "allocated_hours": "00:00",
                "sequence": 0,
                "task_managers": [self.employee.id],
                "task_members": [self.employee.id],
            },
            **self.HTMX,
        )
        task.refresh_from_db()
        self.assertEqual(task.title, "Secret task", "task rewritten")
        self.assertNotIn(
            self.employee, task.task_managers.all(), "employee became task manager"
        )

    def test_exploit_PMS52(self):
        """Employee bulk-deletes and archives a task he has nothing to do with."""
        from project.models import Task

        _project, _stage, task = self._project()
        client = self.client_as("employee")
        with self.subTest("archive toggle"):
            client.post(
                reverse("task-all-archive", kwargs={"task_id": task.id}), **self.HTMX
            )
            self.assertTrue(
                Task.objects.get(pk=task.pk).is_active,
                "employee archived someone else's task",
            )
        with self.subTest("bulk delete"):
            client.post(reverse("task-all-bulk-delete"), {"ids": json.dumps([task.id])})
            self.assertTrue(
                Task.objects.filter(pk=task.pk).exists(),
                "employee deleted someone else's task",
            )

    # ------------------------------------------------- PMS-05 / API2-03
    def test_exploit_PMS05(self):
        """Employee reads a colleague's objective and comment through the PMS API detail routes."""
        from pms.models import Comment

        _obj, emp_obj, _kr = self._objective()
        comment = Comment.objects.create(
            comment="CONFIDENTIAL-REVIEW-NOTE",
            employee_id=self.colleague,
            employee_objective_id=emp_obj,
        )
        client = api_client(self.employee_user)
        for url, secret in (
            (f"/api/pms/employee-objective/{emp_obj.pk}/", "Q1 revenue"),
            (f"/api/pms/comment/{comment.pk}/", "CONFIDENTIAL-REVIEW-NOTE"),
        ):
            with self.subTest(url=url):
                r = client.get(url)
                self.assertIn(
                    r.status_code, (403, 404), f"{url} returned {r.status_code}"
                )
                self.assertNotLeaked(r, secret)

    def _meeting(self):
        from pms.models import Meetings

        meeting = Meetings.objects.create(
            title="Layoff planning", response="MOM-SECRET"
        )
        Meetings.objects.filter(pk=meeting.pk).update(company_id=self.company_a)
        meeting.manager.add(self.manager)
        meeting.employee_id.add(self.colleague)
        return meeting

    def test_exploit_API2_03(self):
        """Employee who is not a participant reads a 1:1 meeting and its minutes via /api/pms/meetings/<pk>/."""
        meeting = self._meeting()
        r = api_client(self.employee_user).get(f"/api/pms/meetings/{meeting.pk}/")
        self.assertIn(
            r.status_code,
            (403, 404),
            f"non-participant meeting detail returned {r.status_code}",
        )
        self.assertNotLeaked(r, "MOM-SECRET")

    def test_exploit_PMS05_cross_company(self):
        """NOT REPRODUCED: other-company employee reads company A PMS records by id; the JWT auth class sets the company context and the HorillaCompanyManager on Meetings/EmployeeObjective/Comment hides them (404)."""
        from pms.models import Comment

        meeting = self._meeting()
        _obj, emp_obj, _kr = self._objective()
        comment = Comment.objects.create(
            comment="XCO-NOTE",
            employee_id=self.colleague,
            employee_objective_id=emp_obj,
        )
        client = api_client(self.other_user)
        for url in (
            f"/api/pms/meetings/{meeting.pk}/",
            f"/api/pms/employee-objective/{emp_obj.pk}/",
            f"/api/pms/comment/{comment.pk}/",
        ):
            with self.subTest(url=url):
                r = client.get(url)
                self.assertIn(
                    r.status_code, (403, 404), f"{url} returned {r.status_code}"
                )
                self.assertNotLeaked(r, "MOM-SECRET", "XCO-NOTE", "Q1 revenue")

    # ------------------------------------------------- API2-02 / PMS-01
    def test_exploit_API2_02(self):
        """Recipient (and any employee) reads the author's user id off anonymous feedback via the API."""
        from pms.models import AnonymousFeedback

        fb = AnonymousFeedback.objects.create(
            feedback_subject="About you",
            based_on="employee",
            employee_id=self.employee,
            anonymous_feedback_id=str(self.colleague_user.id),
        )
        author = str(self.colleague_user.id)

        def leaked(item):
            return str(item.get("anonymous_feedback_id")) == author

        r = api_client(self.employee_user).get("/api/pms/anonymous-feedback/")
        results = r.json().get("results", []) if r.status_code == 200 else []
        self.assertFalse(
            any(leaked(i) for i in results), "list exposes the author's user id"
        )

        for user in (self.employee_user, self.report_user):
            r = api_client(user).get(f"/api/pms/anonymous-feedback/{fb.pk}/")
            if r.status_code == 200:
                self.assertFalse(
                    leaked(r.json()),
                    f"detail exposes the author's user id to {user.username}",
                )

    # -------------------------------------------------------------- PAY-04
    def test_exploit_PAY04(self):
        """Employee edits a colleague's pending reimbursement by id and takes it over."""
        from payroll.models.models import Reimbursement

        Reimbursement.objects.bulk_create(
            [
                Reimbursement(
                    title="Colleague taxi",
                    type="reimbursement",
                    employee_id=self.colleague,
                    allowance_on=TODAY,
                    attachment="x.pdf",
                    amount=100,
                    description="taxi",
                    status="requested",
                )
            ]
        )
        claim = Reimbursement.objects.get(title="Colleague taxi")
        self.client_as("employee").post(
            reverse("reimbursement-update", kwargs={"pk": claim.pk}),
            {
                "title": "Mine now",
                "type": "reimbursement",
                "allowance_on": TODAY.isoformat(),
                "amount": 5000,
                "description": "taxi",
                "attachment": SimpleUploadedFile(
                    "r.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"
                ),
            },
            **self.HTMX,
        )
        claim.refresh_from_db()
        self.assertEqual(
            claim.employee_id, self.colleague, "claim re-owned by attacker"
        )
        self.assertEqual(claim.title, "Colleague taxi", "claim title changed")
        self.assertEqual(claim.amount, 100, "claim amount changed")

    # -------------------------------------------------------------- PAY-02
    def test_exploit_PAY02(self):
        """Employee creates an asset fine (payslip deduction) against a colleague."""
        from asset.models import Asset, AssetCategory, AssetGeneralSetting
        from payroll.models.models import LoanAccount

        AssetGeneralSetting.objects.create(
            enable_asset_fine=True, company_id=self.company_a
        )
        cat = AssetCategory.objects.create(asset_category_name="Laptops")
        cat.company_id.add(self.company_a)
        asset = Asset.objects.create(
            asset_name="Laptop",
            owner=self.colleague,
            asset_tracking_id="LT-PROOF-1",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=cat,
            asset_status="In use",
        )
        client = self.client_as("employee")
        session = client.session
        session["selected_company"] = str(self.company_a.id)
        session.save()
        client.post(
            reverse("asset-fine")
            + f"?asset_id={asset.id}&employee_id={self.colleague.id}",
            {
                "title": "Fine",
                "loan_amount": 99999,
                "provided_date": TODAY.isoformat(),
                "description": "x",
                "installments": 1,
                "installment_start_date": TODAY.isoformat(),
                "installment_amount": 99999,
            },
            **self.HTMX,
        )
        self.assertFalse(
            LoanAccount.objects.filter(
                employee_id=self.colleague, type="fine"
            ).exists(),
            "employee created a fine against a colleague",
        )

    # ------------------------------------------------------------- API1-03
    def test_exploit_API1_03(self):
        """Employee PUTs his own bank record with employee_id of a colleague who has none."""
        from employee.models import EmployeeBankDetails

        bank = EmployeeBankDetails.objects.create(
            employee_id=self.employee,
            bank_name="AttackerBank",
            account_number="ATTACKER-ACC-1",
            branch="B",
            country="C",
            any_other_code1="X",
        )
        api_client(self.employee_user).put(
            f"/api/employee/employee-bank-details/{bank.pk}/",
            {
                "employee_id": self.colleague.id,
                "bank_name": "AttackerBank",
                "account_number": "ATTACKER-ACC-1",
                "branch": "B",
                "country": "C",
                "any_other_code1": "X",
            },
            format="json",
        )
        bank.refresh_from_db()
        self.assertEqual(
            bank.employee_id, self.employee, "bank record re-pointed to colleague"
        )
        self.assertFalse(
            EmployeeBankDetails.objects.filter(employee_id=self.colleague).exists(),
            "colleague now has the attacker's bank account",
        )
