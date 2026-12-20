"""The setup wizard's Job Position step must save what the form shows.

The step's form does not show the Headcount field that the Job Position model gained later, so the
form was always invalid ("this field is required" on a field nobody could see) and nothing was saved.
"""

from django.test import SimpleTestCase, TestCase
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

    def test_the_job_position_step_offers_each_department_as_a_choice(self):
        Department.objects.create(department="Finance").company_id.add(self.company)
        response = self.client.get(
            reverse("initialize-database-job-position"), headers=HX
        )
        self.assertContains(response, 'type="checkbox" name="department_id"', count=2)
        self.assertContains(response, "Engineering")
        self.assertContains(response, "Finance")

    def test_a_single_department_is_preselected(self):
        response = self.client.get(
            reverse("initialize-database-job-position"), headers=HX
        )
        self.assertContains(response, "checked")

    def test_added_positions_are_listed_with_their_department(self):
        response = self._post()
        self.assertContains(response, "Developer")
        self.assertContains(response, "Engineering")
        self.assertContains(response, "Continue")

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

    def test_the_company_is_not_a_visible_field(self):
        response = self.client.get(
            reverse("initialize-database-department"), headers=HX
        )
        self.assertContains(response, 'type="hidden" name="company_id"')
        self.assertNotContains(response, "<select")


class StylesheetIsVersioned(WizardJobPositionStep):
    """Static files are cached for a year under a fixed name; the page must ask for a versioned address,
    or a browser that saw an older release shows the new page with the old styling."""

    def test_the_wizard_step_links_a_versioned_stylesheet(self):
        response = self.client.get(
            reverse("initialize-database-department"),
            headers={**HX, "HX-Target": "ohAuthCard"},
        )
        self.assertRegex(
            response.content.decode(), r'registration\.css\?v=[0-9a-f]{10}"'
        )

    def test_no_template_links_the_stylesheet_by_its_plain_name(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        for path in list(root.glob("templates/**/*.html")) + list(
            root.glob("*/templates/**/*.html")
        ):
            text = path.read_text(errors="ignore")
            self.assertNotIn(
                "{% static 'base/registration/registration.css' %}", text, path
            )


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


class WizardLogo(WizardJobPositionStep):
    def test_the_card_header_shows_the_logo_not_plain_text(self):
        response = self.client.get(
            reverse("initialize-database-department"), headers=HX
        )
        # the step fragment has no header; the page that wraps it does
        page = self.client.get(reverse("initialize-database-job-position"), headers=HX)
        self.assertContains(page, "horilla-hr-wordmark.png")
        self.assertContains(page, 'alt="Horilla HR"')
        self.assertNotContains(page, "Horilla HRMS")

    def test_every_wizard_template_uses_the_shared_logo(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        for path in list(root.glob("templates/initialize_database/*.html")) + list(
            root.glob("horilla_theme/templates/initialize_database/*.html")
        ):
            if path.name.startswith("_") or "form" in path.name:
                continue
            text = path.read_text()
            self.assertNotIn('{% trans "Horilla HRMS" %}', text, path)


class WizardBack(WizardJobPositionStep):
    def test_each_later_step_has_a_back_button_to_the_step_before(self):
        dept = self.client.get(reverse("initialize-database-department"), headers=HX)
        self.assertContains(dept, reverse("initialize-database-company"))
        job = self.client.get(reverse("initialize-database-job-position"), headers=HX)
        self.assertContains(job, reverse("initialize-database-department"))

    def test_back_to_the_department_step_returns_the_whole_step(self):
        response = self.client.get(
            reverse("initialize-database-department"),
            headers={**HX, "HX-Target": "ohAuthCard"},
        )
        self.assertContains(response, "oh-onboarding-card__header")
        self.assertContains(response, "Add Your Departments")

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


class RegisterStepHasBack(SimpleTestCase):
    def test_the_register_step_goes_back_to_job_positions(self):
        from pathlib import Path

        text = (
            Path(__file__).resolve().parents[2]
            / "templates/initialize_database/horilla_register.html"
        ).read_text()
        self.assertIn("initialize-database-job-position", text)
        self.assertIn('{% trans "Back" %}', text)


class AllFiveStepsShareOneStructure(WizardJobPositionStep):
    """Sign Up, Company, Department, Job Position and Register read as one flow: the same header and
    progress, the same title and lead, the same fields and the same action row."""

    def _pages(self):
        from django.contrib.auth.models import AnonymousUser
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        from base.forms import CompanyForm, DepartmentForm
        from base.registration.forms import RegistrationForm

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        from django.contrib.sessions.backends.cache import SessionStore

        request.session = SessionStore()
        company = Company.objects.first()
        return {
            1: render_to_string(
                "initialize_database/horilla_user_signup.html", {"values": {}}, request
            ),
            2: render_to_string(
                "initialize_database/horilla_company.html",
                {"form": CompanyForm()},
                request,
            ),
            3: render_to_string(
                "initialize_database/horilla_department.html",
                {
                    "form": DepartmentForm(),
                    "departments": Department.objects.all(),
                    "company": company,
                },
                request,
            ),
            4: self.client.get(
                reverse("initialize-database-job-position"), headers=HX
            ).content.decode(),
            5: render_to_string(
                "initialize_database/horilla_register.html",
                {"form": RegistrationForm()},
                request,
            ),
        }

    def test_each_step_has_the_same_parts(self):
        for step, html in self._pages().items():
            with self.subTest(step=step):
                self.assertEqual(html.count('aria-current="step"'), 1)
                self.assertIn("rg-wz__title", html)
                self.assertIn("rg-wz__lead", html)
                self.assertIn("rg-actions--wizard", html)
                self.assertIn("rg-btn--primary", html)
                self.assertIn("horilla-hr-wordmark.png", html)
                self.assertRegex(html, r"registration\.css\?v=")
                self.assertNotIn("oh-input", html)
                self.assertNotIn("oh-btn", html)

    def test_the_progress_marks_the_right_step(self):
        import re

        for step, html in self._pages().items():
            with self.subTest(step=step):
                current = re.search(
                    r'is-current"[^>]*aria-current="step"><span class="rg-step__n">(\d)',
                    html,
                )
                self.assertEqual(int(current.group(1)), step)

    def test_steps_after_the_first_offer_back(self):
        pages = self._pages()
        for step in (3, 4, 5):
            self.assertIn("rg-btn--ghost", pages[step])
            self.assertIn("Back", pages[step])


class SettingsMenuPlacement(SimpleTestCase):
    """Support and Privacy sit at the bottom of the Settings sidebar, after every other section."""

    def test_both_sections_sort_after_all_others(self):
        from base.telemetry.sidebar import SupportSettings, TelemetrySettings
        from horilla.menu import settings_menu

        keys = {cls: settings_menu._sort_key(cls) for cls in settings_menu._entries}
        mine = [keys[TelemetrySettings], keys[SupportSettings]]
        others = [
            key
            for cls, key in keys.items()
            if cls not in (SupportSettings, TelemetrySettings)
        ]
        self.assertGreater(len(others), 5)
        for key in mine:
            for other in others:
                self.assertGreater(key, other)
        self.assertLess(keys[TelemetrySettings], keys[SupportSettings])


class RegistrationSwitchedOff(WizardJobPositionStep):
    """HORILLA_REGISTRATION=0: setup has four steps and nothing is required afterwards."""

    def _page(self):
        from django.contrib.auth.models import AnonymousUser
        from django.contrib.sessions.backends.cache import SessionStore
        from django.template.loader import render_to_string
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        request.session = SessionStore()
        return render_to_string(
            "initialize_database/horilla_department.html",
            {"departments": Department.objects.all()},
            request,
        )

    def test_the_progress_has_no_register_step(self):
        from unittest.mock import patch

        from django.test import override_settings

        with patch(
            "base.registration.client.skip_reason",
            return_value="disabled by the operator",
        ):
            html = self._page()
        self.assertNotIn("Register", html)
        self.assertEqual(html.count('<li class="rg-step'), 4)

    def test_the_last_step_finishes_setup_instead_of_continuing(self):
        from unittest.mock import patch

        self._post()
        with patch(
            "base.registration.client.skip_reason",
            return_value="disabled by the operator",
        ):
            response = self.client.get(
                reverse("initialize-database-job-position"), headers=HX
            )
        self.assertContains(response, "Finish Setup")
        self.assertNotContains(response, "register this installation")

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

    def test_the_setting_exists_and_is_on_by_default(self):
        import re
        from pathlib import Path

        # whitespace-tolerant: a formatter may split the call over several lines
        text = re.sub(
            r"\s+",
            " ",
            (
                Path(__file__).resolve().parents[2] / "horilla/settings/base.py"
            ).read_text(),
        )
        self.assertIn('env.bool("HORILLA_REGISTRATION", default=True)', text)
        self.assertRegex(
            text,
            r'env\.bool\( ?"HORILLA_REGISTRATION_ALLOW_DELETE", default=False,? ?\)',
        )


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
                "contact_ok": False,
            },
            (
                self.client_user()
                if hasattr(self, "client_user")
                else HorillaUser.objects.get(username="root")
            ),
        )

    def test_no_delete_button_by_default(self):
        from unittest.mock import patch

        with patch("base.registration.client.skip_reason", return_value=""):
            page = self.client.get(reverse("registration-page")).content.decode()
        self.assertNotIn("Delete My Registration", page)
        self.assertIn("send a request with Talk to Horilla", page)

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


class WizardStepCountMatchesTheStepsShown(TestCase):
    """The footers of the first two setup pages say how many steps there are: five when the installation is
    asked to register, four when registration does not apply (development mode, HORILLA_REGISTRATION=False,
    CI). They used to say "of 5" always, next to a progress bar that showed four."""

    SIGNUP = {
        "firstname": "Root",
        "lastname": "Admin",
        "email": "root@test.horilla",
        "phone": "9999999999",
        "badge_id": "A001",
        "username": "root",
        "password": "Str0ng-Pass-9182-q!",
        "confirm_password": "Str0ng-Pass-9182-q!",
    }

    def _verified(self):
        """The wizard is open once the database-initialisation password was given."""
        session = self.client.session
        session["db_init_verified"] = True
        session.save()

    def _first_page(self, skip_reason):
        from unittest.mock import patch

        self._verified()
        with patch("base.registration.client.skip_reason", return_value=skip_reason):
            return self.client.get(
                reverse("initialize-database-user"), headers=HX
            ).content.decode()

    def _second_page(self, skip_reason):
        """Step 2 (the company) is what creating the account in step 1 answers with."""
        from unittest.mock import patch

        self._verified()
        with patch("base.registration.client.skip_reason", return_value=skip_reason):
            return self.client.post(
                reverse("initialize-database-user"), self.SIGNUP, headers=HX
            ).content.decode()

    def test_four_steps_when_registration_does_not_apply(self):
        page = self._first_page("development mode")
        self.assertIn("Step 1 of 4.", page)
        self.assertNotIn("of 5", page)

    def test_five_steps_when_registration_applies(self):
        page = self._first_page("")
        self.assertIn("Step 1 of 5.", page)
        self.assertNotIn("of 4", page)

    def test_the_company_page_says_four_steps_without_registration(self):
        page = self._second_page("disabled by the operator")
        self.assertIn("Step 2 of 4.", page)
        self.assertNotIn("of 5", page)

    def test_the_company_page_says_five_steps_with_registration(self):
        page = self._second_page("")
        self.assertIn("Step 2 of 5.", page)
        self.assertNotIn("of 4", page)
