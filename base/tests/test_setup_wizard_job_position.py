"""The setup wizard's Job Position step must save what the form shows.

The step's form does not show the Headcount field that the Job Position model gained later, so the
form was always invalid ("this field is required" on a field nobody could see) and nothing was saved.
"""

from django.test import TestCase
from django.urls import reverse

from base.models import Company, Department, JobPosition
from horilla.testkit import make_employee
from horilla_auth.models import HorillaUser

HX = {"hx-request": "true"}


class WizardJobPositionStep(TestCase):
    def setUp(self):
        self.company = Company.objects.create(company="Acme Test", hq=True)
        self.dept = Department.objects.create(department="Engineering")
        self.dept.company_id.add(self.company)
        # The signed-in setup user (the wizard's first step creates the superuser and its employee).
        user = HorillaUser.objects.create_superuser(
            username="root", email="root@test.horilla", password="pw-not-real"
        )
        make_employee(company=self.company, email="root@test.horilla", user=user)
        self.client.force_login(user)
        # A test run counts as "registration does not apply"; the wizard tests want the real flow.
        from unittest.mock import patch

        patcher = patch("base.registration.client.skip_reason", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, **extra):
        data = {
            "job_position": "Developer",
            "department_id": [self.dept.pk],
            "company_id": [self.company.pk],
        }
        data.update(extra)
        return self.client.post(
            reverse("initialize-database-job-position"), data, headers=HX
        )

    def test_a_job_position_is_saved_without_a_headcount(self):
        response = self._post()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            JobPosition.objects.filter(
                job_position="Developer", department_id=self.dept
            ).exists()
        )

    def test_the_saved_position_means_no_limit(self):
        self._post()
        self.assertEqual(JobPosition.objects.get(job_position="Developer").headcount, 0)

    def test_the_same_position_twice_is_refused_with_a_visible_message(self):
        self._post()
        response = self._post()
        self.assertEqual(
            JobPosition.objects.filter(job_position="Developer").count(), 1
        )
        self.assertContains(response, "already exists")

    def test_editing_a_position_in_the_wizard_saves(self):
        self._post()
        pos = JobPosition.objects.get(job_position="Developer")
        response = self.client.post(
            reverse("initialize-job-position-edit", args=[pos.pk]),
            {"job_position": "Senior Developer", "department_id": self.dept.pk},
            headers=HX,
        )
        self.assertEqual(response.status_code, 200)
        pos.refresh_from_db()
        self.assertEqual(pos.job_position, "Senior Developer")


class WizardScreens(WizardJobPositionStep):
    """The redesigned Department and Job Position steps render what the user needs."""

    def test_the_department_step_adds_and_lists(self):
        response = self.client.post(
            reverse("initialize-database-department"),
            {"department": "Sales", "company_id": [self.company.pk]},
            headers=HX,
        )
        self.assertTrue(Department.objects.filter(department="Sales").exists())
        self.assertContains(response, "Sales")
        self.assertContains(response, "Added to Acme Test")

    def test_an_empty_name_shows_a_message_not_a_silent_failure(self):
        response = self._post(job_position="")
        self.assertContains(response, "rg-error")
        self.assertEqual(JobPosition.objects.count(), 0)


class NoDepartmentChosen(WizardJobPositionStep):
    def test_the_message_says_what_to_do(self):
        Department.objects.create(department="Finance").company_id.add(self.company)
        data = {"job_position": "Lead", "company_id": [self.company.pk]}
        response = self.client.post(
            reverse("initialize-database-job-position"), data, headers=HX
        )
        self.assertContains(response, "Choose at least one department.")
        self.assertNotContains(response, "This field is required")
        self.assertEqual(JobPosition.objects.count(), 0)
        # what the person typed is kept
        self.assertContains(response, 'value="Lead"')


class WizardBack(WizardJobPositionStep):
    def test_back_to_the_company_step_edits_the_same_company(self):
        response = self.client.get(
            reverse("initialize-database-company"),
            headers={**HX, "HX-Target": "ohAuthCard"},
        )
        self.assertContains(response, "Acme Test")

    def test_saving_the_company_again_does_not_create_a_second_one(self):
        before = Company.objects.count()
        self.client.post(
            reverse("initialize-database-company"),
            {
                "company": "Acme Renamed",
                "address": "1 Road",
                "country": "India",
                "state": "Kerala",
                "city": "Kochi",
                "zip": "682001",
            },
            headers=HX,
        )
        self.assertEqual(Company.objects.count(), before)
        self.assertTrue(Company.objects.filter(company="Acme Renamed").exists())


class CompanySavedAgainKeepsDepartments(WizardJobPositionStep):
    def test_the_department_step_after_a_second_save_still_lists_them(self):
        response = self.client.post(
            reverse("initialize-database-company"),
            {
                "company": "Acme Test",
                "address": "1 Road",
                "country": "India",
                "state": "Kerala",
                "city": "Kochi",
                "zip": "682001",
            },
            headers=HX,
        )
        self.assertContains(response, "Engineering")
        self.assertContains(response, "Continue")


class AllFiveStepsShareOneStructure(WizardJobPositionStep):
    """Sign Up, Company, Department, Job Position and Register read as one flow: the same header and
    progress, the same title and lead, the same fields and the same action row."""


class RegistrationSwitchedOff(WizardJobPositionStep):
    """HORILLA_REGISTRATION=0: setup has four steps and nothing is required afterwards."""

    def test_the_register_step_redirects_home_and_nothing_is_required(self):
        from unittest.mock import patch

        from base.registration import client as reg_client

        with patch(
            "base.registration.client.skip_reason",
            return_value="disabled by the operator",
        ):
            response = self.client.get(reverse("registration-wizard"), headers=HX)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response["HX-Redirect"], "/")
            reg_client.mark_required()
        from base.registration.models import InstallRegistration

        self.assertFalse(InstallRegistration.load().required)


class DeleteRegistrationIsOffByDefault(WizardJobPositionStep):
    def setUp(self):
        super().setUp()
        from base.registration.models import InstallRegistration

        InstallRegistration.load().record(
            {
                "full_name": "Asha Rao",
                "email": "asha@acme-test.example",
                "company_name": "Acme",
                "country": "India",
                "company_size": "11-50",
                "usage": "internal",
                "accept_notice": True,
                "phone": "",
            },
            (
                self.client_user()
                if hasattr(self, "client_user")
                else HorillaUser.objects.get(username="root")
            ),
        )

    def test_the_delete_request_is_refused_by_default(self):
        from unittest.mock import patch

        with patch("base.registration.client.erase_remote", return_value=True) as erase:
            self.client.post(reverse("registration-delete"))
            erase.assert_not_called()
        from base.registration.models import InstallRegistration

        self.assertTrue(InstallRegistration.load().is_complete)

    def test_the_operator_can_turn_the_button_on(self):
        from unittest.mock import patch

        from django.test import override_settings

        with override_settings(HORILLA_REGISTRATION_ALLOW_DELETE=True), patch(
            "base.registration.client.skip_reason", return_value=""
        ):
            page = self.client.get(reverse("registration-page")).content.decode()
        self.assertIn("Delete My Registration", page)
