"""
Single routes that asked for the wrong permission or for none: project
import, the asset allocation form, and three recruitment and onboarding
routes that only asked for a login.
"""

import datetime

from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from horilla.testkit.factories import make_candidate, make_recruitment, make_stage
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


def grant(user, *names):
    for name in names:
        app, code = name.split(".")
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app, codename=code)
        )


def text(response):
    return response.content.decode(errors="ignore")


class ProjectImportTests(SecurityProofCase):
    def setUp(self):
        from project.models import Project

        self.project = Project.objects.create(
            title="WP8 Plan",
            status="in_progress",
            start_date=datetime.date(2026, 1, 1),
            description="Original text",
            company_id=self.company_a,
        )

    def upload(self, persona, title="WP8 Plan"):
        csv = (
            "Title,Manager Badge ID,Status,Start Date,End Date,Description,Company\n"
            f"{title},,new,2030-01-01,2030-02-01,Replaced text,"
            f"{self.company_a.company}\n"
        )
        return self.client_as(persona).post(
            reverse("project-import"),
            {"file": SimpleUploadedFile("p.csv", csv.encode())},
            **self.HTMX,
        )

    def test_add_permission_does_not_overwrite_an_existing_project(self):
        grant(self.employee_user, "project.add_project")
        response = self.upload("employee")
        self.assertEqual(response.status_code, 200)
        self.project.refresh_from_db()
        self.assertEqual(self.project.description, "Original text")
        self.assertEqual(self.project.status, "in_progress")

    def test_add_permission_still_creates_a_new_project(self):
        from project.models import Project

        grant(self.employee_user, "project.add_project")
        self.upload("employee", title="WP8 New Plan")
        self.assertTrue(Project.objects.entire().filter(title="WP8 New Plan").exists())

    def test_change_permission_overwrites_an_existing_project(self):
        grant(self.employee_user, "project.add_project", "project.change_project")
        self.upload("employee")
        self.project.refresh_from_db()
        self.assertEqual(self.project.description, "Replaced text")

    def test_manager_of_the_project_overwrites_it(self):
        grant(self.employee_user, "project.add_project")
        self.project.managers.add(self.employee)
        self.upload("employee")
        self.project.refresh_from_db()
        self.assertEqual(self.project.description, "Replaced text")


class AssetAllocationFormTests(SecurityProofCase):
    def setUp(self):
        from asset.models import Asset, AssetAssignment, AssetCategory, AssetLot

        category = AssetCategory.objects.create(asset_category_name="WP8CAT")
        category.company_id.add(self.company_a)
        lot = AssetLot.objects.create(lot_number="WP8LOT")
        lot.company_id.add(self.company_a)
        self.asset = Asset.objects.create(
            asset_name="WP8LAPTOP",
            asset_tracking_id="WP8SER-0001",
            asset_purchase_date=TODAY,
            asset_purchase_cost=1000,
            asset_category_id=category,
            asset_lot_number_id=lot,
            asset_status="Available",
        )
        self.assignment = AssetAssignment.objects.create(
            asset_id=self.asset,
            assigned_to_employee_id=self.colleague,
            assigned_by_employee_id=self.hr,
        )
        self.create_url = reverse("asset-allocate-creation")
        self.update_url = reverse("asset-allocate-update", args=[self.assignment.pk])

    def allocation_data(self, to):
        return {
            "asset_id": self.asset.pk,
            "assigned_to_employee_id": to.pk,
            "assigned_by_employee_id": self.hr.pk,
        }

    def holders(self):
        from asset.models import AssetAssignment

        return set(
            AssetAssignment.objects.values_list("assigned_to_employee_id", flat=True)
        )

    def test_asset_add_permission_does_not_open_the_allocation_form(self):
        grant(self.employee_user, "asset.add_asset")
        client = self.client_as("employee")
        self.assertDenied(client.get(self.create_url, **self.HTMX))
        client.post(self.create_url, self.allocation_data(self.employee), **self.HTMX)
        client.post(self.update_url, self.allocation_data(self.employee), **self.HTMX)
        self.assertEqual(self.holders(), {self.colleague.pk})

    def test_add_allocation_permission_creates_but_does_not_change(self):
        grant(self.employee_user, "asset.add_assetassignment")
        client = self.client_as("employee")
        response = client.get(self.create_url, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        self.assertIn("assigned_to_employee_id", text(response))
        self.assertDenied(client.get(self.update_url, **self.HTMX))
        client.post(self.update_url, self.allocation_data(self.report), **self.HTMX)
        self.assertEqual(self.holders(), {self.colleague.pk})

    def test_change_allocation_permission_opens_the_edit_form(self):
        grant(self.employee_user, "asset.change_assetassignment")
        client = self.client_as("employee")
        response = client.get(self.update_url, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        self.assertIn("assigned_to_employee_id", text(response))
        self.assertDenied(client.get(self.create_url, **self.HTMX))


class LoginOnlyRouteTests(SecurityProofCase):
    def test_onboarding_task_check_needs_access_to_the_candidate(self):
        from onboarding.models import (
            CandidateStage,
            CandidateTask,
            OnboardingStage,
            OnboardingTask,
        )

        recruitment = make_recruitment(company=self.company_a)
        candidate = make_candidate(recruitment=recruitment, email="c@test.invalid")
        first = OnboardingStage.objects.create(
            stage_title="S1", recruitment_id=recruitment, sequence=1
        )
        second = OnboardingStage.objects.create(
            stage_title="S2", recruitment_id=recruitment, sequence=2
        )
        CandidateStage.objects.create(candidate_id=candidate, onboarding_stage_id=first)
        task = OnboardingTask.objects.create(
            task_title="WP8-SIGN-NDA", stage_id=first, is_required=True
        )
        task.candidates.add(candidate)
        CandidateTask.objects.get_or_create(
            candidate_id=candidate, onboarding_task_id=task, stage_id=first
        )
        url = reverse("onboarding-kanban-required-task-check")
        params = {"objectId": candidate.pk, "groupId": second.pk}

        for persona in ("employee", "other_company_employee"):
            response = self.client_as(persona).get(url, params)
            self.assertNotIn("WP8-SIGN-NDA", text(response), persona)

        control = self.client_as("hr_manager").get(url, params)
        self.assertEqual(control.status_code, 200)
        self.assertIn("WP8-SIGN-NDA", text(control))
        # A manager of the recruitment keeps the check too.
        recruitment.recruitment_managers.add(self.manager)
        control = self.client_as("manager_of_one").get(url, params)
        self.assertIn("WP8-SIGN-NDA", text(control))

    def test_stage_list_needs_the_stage_view_permission(self):
        recruitment = make_recruitment(company=self.company_a)
        make_stage(recruitment=recruitment, stage="WP8CONFIDENTIALSTAGE")
        url = reverse("stage-data", args=[recruitment.pk])
        response = self.client_as("employee").get(url, **self.HTMX)
        self.assertNotIn("WP8CONFIDENTIALSTAGE", text(response))
        control = self.client_as("hr_manager").get(url, **self.HTMX)
        self.assertEqual(control.status_code, 200)
        self.assertIn("WP8CONFIDENTIALSTAGE", text(control))

    def test_question_order_needs_the_change_permission(self):
        from recruitment.models import RecruitmentSurvey

        question = RecruitmentSurvey.objects.create(
            question="Q-ONE", type="text", sequence=1
        )
        RecruitmentSurvey.objects.create(question="Q-TWO", type="text", sequence=2)
        url = reverse("update-question-order")
        data = {"question_id": question.pk, "new_position": 5}
        grant(self.employee_user, "recruitment.view_recruitmentsurvey")
        self.client_as("employee").post(url, data)
        question.refresh_from_db()
        self.assertEqual(question.sequence, 1)

        response = self.client_as("hr_manager").post(url, data)
        self.assertEqual(response.status_code, 200)
        question.refresh_from_db()
        self.assertEqual(question.sequence, 4)
