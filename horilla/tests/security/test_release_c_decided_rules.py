"""
Four rules the product owner decided: contact data in the reports, the author of
anonymous feedback, web check-in beside face detection, and what an employee's own
punch treatment replaces. Each refusal has a control.
"""

import json

from django.urls import reverse

from attendance.methods.punch_restrictions import resolve_treatment
from base.models import EmployeePunchTreatment, PunchTreatment
from employee.models import Employee
from facedetection.models import FaceDetection
from horilla.testkit.factories import make_attendance
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_records_and_api import api_client
from horilla.tests.security.test_release_b1_wp8b_reports import (
    TODAY,
    ReportDataCase,
    grant,
    text,
)

MAIL, PHONE = "relc-private@example.com", "7012345678"

DATASETS = {
    "attendance": [("attendance", ["attendance.view_attendance"])],
    "leave": [
        ("leave_request", ["leave.view_leaverequest"]),
        ("available_leave", ["leave.view_availableleave"]),
    ],
    "payroll": [
        ("payslip", ["payroll.view_payslip"]),
        ("allowance", ["payroll.view_payslip"]),
    ],
    "asset": [("asset", ["asset.view_asset", "asset.view_assetassignment"])],
}


class ReportContactTests(ReportDataCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from asset.models import AssetAssignment
        from payroll.models.models import Payslip

        Employee.objects.entire().filter(pk=cls.colleague.pk).update(
            email=MAIL, phone=PHONE
        )
        make_attendance(employee=cls.colleague, attendance_date=TODAY)
        # The allowance dataset has a row per pay line.
        Payslip.objects.entire().filter(employee_id=cls.colleague).update(
            pay_head_data={"allowances": [{"title": "Travel", "amount": 10}]}
        )
        AssetAssignment.objects.entire().update(assigned_by_employee_id=cls.colleague)

    def each_dataset(self, *more):
        for explorer, datasets in DATASETS.items():
            for model_type, permissions in datasets:
                self.employee_user.user_permissions.clear()
                grant(self.employee_user, *permissions, *more)
                yield explorer, model_type, self.client_as("employee")

    def test_without_the_employee_permission_no_contact_data(self):
        for explorer, model_type, client in self.each_dataset():
            with self.subTest(explorer=explorer, dataset=model_type):
                page = client.get(reverse(f"{explorer}-pivot"), {"model": model_type})
                self.assertEqual(page.status_code, 200)
                self.assertIn("Badge ID", text(page))
                for word in (MAIL, PHONE, '"Email"', '"Phone"'):
                    self.assertNotIn(word, text(page))

    def test_with_the_employee_permission_the_columns_stay(self):
        for explorer, model_type, client in self.each_dataset("employee.view_employee"):
            with self.subTest(explorer=explorer, dataset=model_type):
                page = client.get(reverse(f"{explorer}-pivot"), {"model": model_type})
                self.assertIn(MAIL, text(page))
                self.assertIn(PHONE, text(page))

    def test_contact_data_is_no_filter_without_the_permission(self):
        for explorer, model_type, client in self.each_dataset():
            with self.subTest(explorer=explorer, dataset=model_type):
                for field in ("email", "phone"):
                    options = client.get(
                        reverse(f"{explorer}-filter-options"),
                        {"model": model_type, "field": field},
                    )
                    self.assertEqual(options.json()["options"], [])
                    # A filter on it changes nothing, so it gives nothing away.
                    rows = [
                        text(
                            client.get(
                                reverse(f"{explorer}-pivot"),
                                {
                                    "model": model_type,
                                    "dynamic_filters": json.dumps(
                                        [
                                            {
                                                "field": field,
                                                "operator": "contains",
                                                "value": value,
                                            }
                                        ]
                                    ),
                                },
                            )
                        )
                        for value in (MAIL if field == "email" else PHONE, "zz-nobody")
                    ]
                    self.assertEqual(*rows)

    def test_the_filter_works_with_the_permission(self):
        for explorer, model_type, client in self.each_dataset("employee.view_employee"):
            with self.subTest(explorer=explorer, dataset=model_type):
                options = client.get(
                    reverse(f"{explorer}-filter-options"),
                    {"model": model_type, "field": "email"},
                )
                self.assertIn(MAIL, options.json()["options"])

    def test_the_page_offers_contact_data_only_with_the_permission(self):
        for more, shown in (((), False), (("employee.view_employee",), True)):
            for explorer, _model_type, client in self.each_dataset(*more):
                with self.subTest(explorer=explorer, dataset=_model_type):
                    page = text(client.get(reverse(f"{explorer}-report")))
                    self.assertEqual('value: "email"' in page, shown)
                    if explorer in ("attendance", "asset"):
                        self.assertEqual('"Phone"' in page, shown)


class AnonymousAuthorTests(SecurityProofCase):
    def test_nobody_reads_the_author_from_the_api(self):
        from pms.models import AnonymousFeedback

        feedback = AnonymousFeedback.objects.create(
            feedback_subject="Relc subject",
            based_on="employee",
            employee_id=self.employee,
            anonymous_feedback_id=str(self.colleague_user.id),
        )
        grant(self.report_user, "pms.view_anonymousfeedback")
        for user in (self.report_user, self.colleague_user):
            client = api_client(user)
            one = client.get(f"/api/pms/anonymous-feedback/{feedback.pk}/")
            rows = client.get("/api/pms/anonymous-feedback/").json()["results"]
            with self.subTest(user=user.username):
                self.assertEqual(one.json()["feedback_subject"], "Relc subject")
                self.assertTrue(rows)
                for item in [one.json(), *rows]:
                    self.assertNotIn("anonymous_feedback_id", item)


class PunchRuleTests(SecurityProofCase):
    def test_own_treatment_keeps_the_face_rule_of_the_company(self):
        company = self.employee.get_company()
        rule = PunchTreatment.objects.create(
            company_id=company,
            mode=PunchTreatment.ALL,
            check_ip_on_mobile=False,
            face_mode=PunchTreatment.FACE_REQUIRED,
        )
        EmployeePunchTreatment.objects.create(
            employee_id=self.employee, mode=PunchTreatment.NETWORK_ONLY
        )
        employee = Employee.objects.get(pk=self.employee.pk)
        for face in (PunchTreatment.FACE_REQUIRED, PunchTreatment.FACE_SKIP):
            PunchTreatment.objects.filter(pk=rule.pk).update(face_mode=face)
            used = resolve_treatment(employee, company)
            self.assertEqual(
                (used.mode, used.check_ip_on_mobile, used.face_mode),
                (PunchTreatment.NETWORK_ONLY, False, face),
            )

    def test_own_treatment_without_a_company_rule_follows_the_company_setting(self):
        EmployeePunchTreatment.objects.create(
            employee_id=self.employee, mode=PunchTreatment.NONE
        )
        employee = Employee.objects.get(pk=self.employee.pk)
        used = resolve_treatment(employee, employee.get_company())
        self.assertEqual(used.mode, PunchTreatment.NONE)
        self.assertEqual(used.face_mode, PunchTreatment.FACE_INHERIT)
        self.assertTrue(used.check_ip_on_mobile)

    def test_new_face_settings_close_the_web_and_saved_ones_stay(self):
        company = self.employee.get_company()
        self.assertTrue(FaceDetection(company_id=company).block_web_checkin)
        row = FaceDetection.objects.create(company_id=company, block_web_checkin=False)
        row = FaceDetection.objects.get(pk=row.pk)
        row.start = True
        row.save()
        row.refresh_from_db()
        self.assertFalse(row.block_web_checkin)
