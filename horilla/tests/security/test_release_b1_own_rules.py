"""
Views with a rule of their own keep it for the record that is saved.

A view may let somebody in because of one record (the own leave request, an
asset in their hands, a candidate they manage). What the form then saves has
to be about that record, not about another one named in the form.
"""

import datetime

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase
from horilla.testkit.factories import (
    make_available_leave,
    make_candidate,
    make_job_position,
    make_leave_type,
    make_recruitment,
    make_stage,
)


class OwnRuleTests(SecurityProofCase):
    def give(self, who, *names):
        for name in names:
            app_label, codename = name.split(".")
            self.users[who].user_permissions.add(
                Permission.objects.get(
                    content_type__app_label=app_label, codename=codename
                )
            )

    # --- bonus points
    def _redeem(self, who, owner):
        from employee.models import BonusPoint
        from payroll.models.models import Reimbursement

        BonusPoint.objects.filter(employee_id=owner).delete()
        BonusPoint.objects.create(employee_id=owner, points=50, reason="x")
        self.client_as(who).post(
            reverse("redeem-points", args=[owner.pk]), {"points": 10}, **self.HTMX
        )
        claims = Reimbursement.objects.entire().filter(type="bonus_encashment")
        return list(claims.values_list("employee_id", flat=True))

    def test_points_are_redeemed_by_their_owner(self):
        self.assertEqual(self._redeem("colleague", self.colleague), [self.colleague.pk])

    def test_seeing_points_is_not_redeeming_them(self):
        self.give("employee", "employee.view_bonuspoint")
        self.assertEqual(self._redeem("employee", self.colleague), [])

    def test_a_reporting_manager_does_not_redeem_the_points_of_a_report(self):
        self.assertEqual(self._redeem("manager_of_one", self.report), [])

    def test_payroll_redeems_for_the_owner(self):
        self.give("employee", "employee.view_bonuspoint", "payroll.add_reimbursement")
        self.assertEqual(self._redeem("employee", self.colleague), [self.colleague.pk])

    # --- candidate documents
    def _document(self, address, posted):
        from recruitment.models import CandidateDocument

        self.client_as("manager_of_one").post(
            reverse("candidate-document-create", args=[address.pk]),
            {
                "title": "planted",
                "candidate_id": posted.pk,
                "document": SimpleUploadedFile("a.pdf", b"%PDF-1.4", "application/pdf"),
            },
            **self.HTMX,
        )
        return CandidateDocument.objects.filter(
            candidate_id=posted, title="planted"
        ).count()

    def test_a_document_goes_to_the_candidate_that_was_checked(self):
        candidates = []
        for number in (1, 2):
            recruitment = make_recruitment(
                company=self.company_a,
                title=f"Hiring {number}",
                job_position=make_job_position(title=f"Position {number}"),
            )
            candidates.append(
                make_candidate(
                    recruitment=recruitment,
                    stage=make_stage(recruitment=recruitment, stage=f"Stage {number}"),
                    name=f"Candidate {number}",
                    email=f"candidate{number}@elsewhere.test",
                )
            )
            if number == 1:
                recruitment.recruitment_managers.add(self.manager)
        mine, other = candidates
        self.assertEqual(self._document(mine, other), 0)
        self.assertEqual(self._document(mine, mine), 1)

    # --- survey library
    def _save_to_library(self, *permissions):
        from surveys.models import Questionnaire, Survey, SurveyQuestion

        survey = Survey(title="Survey", company_id=self.company_a)
        survey.save()
        SurveyQuestion(survey=survey, question="q?", sequence=1).save()
        kept = Questionnaire(
            title="Official",
            company_id=self.company_a,
            questions=[{"question": "keep"}],
        )
        kept.save()
        self.give("employee", *permissions)
        self.client_as("employee").post(
            reverse("survey-save-to-library", args=[survey.pk]),
            {"replace": str(kept.pk), "title": "Replaced", "description": ""},
            **self.HTMX,
        )
        kept.refresh_from_db()
        return kept.title

    def test_adding_to_the_library_does_not_replace(self):
        title = self._save_to_library(
            "surveys.add_questionnaire", "surveys.view_survey"
        )
        self.assertEqual(title, "Official")

    def test_replacing_takes_the_change_permission(self):
        title = self._save_to_library(
            "surveys.add_questionnaire",
            "surveys.view_survey",
            "surveys.change_questionnaire",
        )
        self.assertEqual(title, "Replaced")

    # --- own leave request
    def test_editing_an_own_leave_request_keeps_its_owner(self):
        from leave.models import LeaveRequest

        leave_type = make_leave_type()
        for employee in (self.employee, self.colleague):
            make_available_leave(employee=employee, leave_type=leave_type, available=10)
        day = datetime.date.today() + datetime.timedelta(days=14)
        request = LeaveRequest(
            employee_id=self.employee,
            leave_type_id=leave_type,
            start_date=day,
            end_date=day,
            description="before",
            requested_days=1,
        )
        request.save()
        self.client_as("employee").post(
            reverse("user-request-update", args=[request.pk]),
            {
                "employee_id": self.colleague.pk,
                "leave_type_id": leave_type.pk,
                "start_date": day,
                "start_date_breakdown": "full_day",
                "end_date": day,
                "end_date_breakdown": "full_day",
                "description": "after",
                "requested_days": 1,
            },
            **self.HTMX,
        )
        request = LeaveRequest.objects.entire().get(pk=request.pk)
        self.assertEqual(request.description, "after")
        self.assertEqual(request.employee_id, self.employee)

    def test_an_edit_is_checked_for_its_owner(self):
        """The rules (here: no second request for the same day) look at the
        owner, whoever the form names."""
        from leave.models import LeaveRequest

        leave_type = make_leave_type()
        for employee in (self.employee, self.colleague):
            make_available_leave(employee=employee, leave_type=leave_type, available=10)
        first = datetime.date.today() + datetime.timedelta(days=14)
        second = first + datetime.timedelta(days=7)
        requests = []
        for day in (first, second):
            requests.append(
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=day,
                    end_date=day,
                    description="before",
                    requested_days=1,
                )
            )
            requests[-1].save()
        for named in (self.employee, self.colleague):
            with self.subTest(named=named.get_full_name()):
                self.client_as("employee").post(
                    reverse("user-request-update", args=[requests[1].pk]),
                    {
                        "employee_id": named.pk,
                        "leave_type_id": leave_type.pk,
                        "start_date": first,
                        "start_date_breakdown": "full_day",
                        "end_date": first,
                        "end_date_breakdown": "full_day",
                        "description": "after",
                        "requested_days": 1,
                    },
                    **self.HTMX,
                )
                saved = LeaveRequest.objects.entire().get(pk=requests[1].pk)
                self.assertEqual(saved.start_date, second)

    # --- asset reports
    def _assets(self):
        from asset.models import Asset, AssetAssignment, AssetCategory, AssetLot

        category = AssetCategory.objects.create(asset_category_name="Own rule")
        lot = AssetLot.objects.create(lot_number="OWNRULE")
        assets = [
            Asset.objects.create(
                asset_name=f"Laptop {number}",
                asset_tracking_id=f"OWN-{number}",
                asset_purchase_date=datetime.date.today(),
                asset_purchase_cost=1,
                asset_category_id=category,
                asset_lot_number_id=lot,
                asset_status="In use",
            )
            for number in (1, 2)
        ]
        AssetAssignment.objects.create(
            asset_id=assets[0],
            assigned_to_employee_id=self.employee,
            assigned_by_employee_id=self.hr,
        )
        return assets

    def _report(self, url, asset):
        from asset.models import AssetReport

        self.client_as("employee").post(
            url, {"title": "Report", "asset_id": asset.pk}, **self.HTMX
        )
        return AssetReport.objects.filter(asset_id=asset).count()

    def test_an_asset_report_is_about_an_asset_in_the_own_hands(self):
        mine, other = self._assets()
        address = reverse("add-asset-report", args=[mine.pk])
        self.assertEqual(self._report(address, other), 0)
        self.assertEqual(self._report(reverse("add-asset-report"), other), 0)
        refused = self.client_as("employee").get(
            reverse("add-asset-report"), **self.HTMX
        )
        self.assertDenied(refused)
        listed = reverse("add-asset-report", args=[other.pk]) + "?asset_list=1"
        self.assertEqual(self._report(listed, other), 0)
        self.assertEqual(self._report(address, mine), 1)
