"""Selects, filter tags and breadcrumbs name only the records the caller may see."""

from __future__ import annotations

from django.apps import apps
from django.contrib.auth.models import Permission
from django.urls import reverse

from accessibility.models import DefaultAccessibility
from base.methods import get_key_instances
from employee.models import Employee
from horilla.horilla_middlewares import _thread_locals
from horilla.readable_rows import ROW_RULES, SHARED_MODELS
from horilla.testkit import factories
from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.view_walk import routes
from horilla_widgets.generic_ajax import _AJAX_FIELD_REGISTRY

NAME = "Zedmark"  # part of every name the tests look for


class RecordsCase(SecurityProofCase):
    """``manager_of_one`` manages the first of two recruitments."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from offboarding.models import Offboarding
        from project.models import Project

        cls.candidates, cls.recruitments = {}, {}
        for key in ("own", "foreign"):
            recruitment = factories.make_recruitment(
                company=cls.company_a,
                title=f"{NAME} post {key}",
                job_position=factories.make_job_position(title=f"Job {key}"),
            )
            cls.recruitments[key] = recruitment
            cls.candidates[key] = factories.make_candidate(
                recruitment=recruitment,
                stage=recruitment.stage_set.first(),
                email=f"{key}@test.horilla",
                name=f"{NAME} applicant {key}",
            )
        cls.recruitments["own"].recruitment_managers.add(cls.manager)
        Project.objects.create(
            title=f"{NAME} project", start_date="2026-01-01", company_id=cls.company_a
        )
        Offboarding.objects.create(title=f"{NAME} exits", company_id=cls.company_a)
        cls.left = factories.make_employee(
            company=cls.company_a,
            email="left@test.horilla",
            first_name=NAME,
            last_name="Leaver",
        )
        Employee.objects.filter(pk=cls.left.pk).update(is_active=False)

    def answers(self, persona, query=""):
        """Every select that answers ``persona``: key -> the texts it offers."""
        list(routes())  # imports every filter module
        client = self.client_as(persona)
        found = {}
        for key in list(_AJAX_FIELD_REGISTRY):
            response = client.get(
                reverse("horilla-ajax-choices", args=[key]) + f"?{query}"
            )
            self.assertEqual(response.status_code, 200, key)
            texts = [row["text"] for row in response.json()["results"]]
            if texts:
                found[key] = texts
        return found


class SelectTests(RecordsCase):
    def test_an_employee_finds_no_applicant_no_recruitment_no_exit_and_no_leaver(self):
        for query in (f"q={NAME}", f"q={NAME}&is_active=all"):
            self.assertEqual(self.answers("employee", query), {}, query)

    def test_an_employee_still_finds_colleagues_and_the_company_structure(self):
        answers = self.answers("employee")
        for key, text in (
            ("employee-company", "Company A"),
            ("employee-job-position", "Job own"),
        ):
            self.assertTrue(any(text in row for row in answers[key]), key)
        people = [
            key
            for key, config in _AJAX_FIELD_REGISTRY.items()
            if any("Colleague" in row for row in answers.get(key, ()))
        ]
        self.assertGreater(len(people), 30)

    def test_a_recruitment_manager_finds_the_own_recruitment_only(self):
        answers = self.answers("manager_of_one", f"q={NAME}")
        texts = {text for rows in answers.values() for text in rows}
        self.assertTrue(any("applicant own" in text for text in texts), texts)
        self.assertTrue(any("post own" in text for text in texts), texts)
        self.assertFalse([text for text in texts if "foreign" in text])
        self.assertFalse([text for text in texts if "Leaver" in text])

    def test_an_interviewer_finds_the_applicants_of_the_own_interviews(self):
        interview = apps.get_model("recruitment", "InterviewSchedule").objects.create(
            candidate_id=self.candidates["foreign"],
            interview_date="2026-12-01",
            interview_time="10:00",
        )
        interview.employee_id.add(self.employee)
        self.assertEqual(
            {
                "applicant foreign" in text
                for text in self.answers("employee", f"q={NAME}")["interview-candidate"]
            },
            {True},
        )

    def test_the_view_permission_opens_the_select(self):
        self.employee_user.user_permissions.add(
            Permission.objects.get(codename="view_candidate"),
            Permission.objects.get(codename="view_employee"),
        )
        answers = self.answers("employee", f"q={NAME}&is_active=all")
        self.assertEqual(len(answers["interview-candidate"]), 2)
        self.assertTrue(answers["employee-picker"])
        self.assertNotIn("candidate-recruitment", answers)

    def test_every_select_has_an_administrator_answer(self):
        """The rule never hides a row from a superuser."""
        answers = self.answers("superuser", f"q={NAME}&is_active=all")
        for key in ("interview-candidate", "candidate-recruitment", "employee-picker"):
            self.assertIn(key, answers)

    def test_every_select_is_for_a_model_with_a_rule(self):
        list(routes())
        labels = set(SHARED_MODELS) | set(ROW_RULES)
        for label in labels:
            apps.get_model(label)  # a rule for a model that exists
        labels.add("base.company")  # the own companies, see readable_rows

        class Everything:
            """A request of a user with every permission."""

            GET = {}

            class user:
                pk = None
                is_authenticated = is_superuser = True
                has_perm = staticmethod(lambda perm: True)

        by_permission = set()
        for key, config in _AJAX_FIELD_REGISTRY.items():
            label = config["queryset_fn"](Everything).model._meta.label_lower
            if label not in labels and not config["permission"]:
                by_permission.add(label)
        # these are for the holders of the view permission only
        self.assertEqual(by_permission, {"asset.assetlot"})


class ClosedDirectoryTests(RecordsCase):
    """The "Default Employee View" setting closes the directory for everybody."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        DefaultAccessibility.objects.create(
            feature="employee_view", filter={}, is_enabled=True, exclude_all=True
        )

    def people(self, persona):
        """The employees any select of employees offers ``persona``."""
        names = {
            employee.get_full_name(): employee.employee_first_name
            for employee in Employee.objects.all()
        }
        return {
            short
            for rows in self.answers(persona).values()
            for text in rows
            for name, short in names.items()
            if name in text
        }

    def test_the_selects_offer_own_people_only(self):
        self.assertEqual(self.people("employee"), {"Employee"})
        self.assertEqual(self.people("manager_of_one"), {"Manager Of One", "Report"})
        self.assertIn("Colleague", self.people("hr_manager"))

    def test_a_shift_swap_still_offers_the_colleagues(self):
        """The field of a form has its own choices, not those of the filters."""
        page = self.client_as("employee").get(
            reverse("shift-request-reallocate"), **self.HTMX
        )
        self.assertEqual(page.status_code, 200)
        options = page.context["form"].fields["reallocate_to"].queryset
        self.assertIn(self.colleague, options)


class FilterTagTests(RecordsCase):
    """The tag of an active filter shows a name for the id in the address."""

    def names(self, user, model, tags):
        """What the tags of a list of ``model`` show ``user`` for the address."""
        _thread_locals.request = self.request_of(user)
        self.addCleanup(setattr, _thread_locals, "request", None)
        tags = {name: [str(pk)] for name, pk in tags.items()}
        return [
            name for names in get_key_instances(model, tags).values() for name in names
        ]

    @staticmethod
    def request_of(user):
        return type("Request", (), {"user": user, "GET": {}, "session": {}})()

    def test_an_id_in_the_address_does_not_name_a_record(self):
        candidate = self.candidates["foreign"]
        for model, tags in (
            (type(candidate), {"id": candidate.pk}),
            (type(candidate), {"recruitment_id": candidate.recruitment_id_id}),
            (
                type(candidate),
                {"stage_id__recruitment_id": candidate.recruitment_id_id},
            ),
        ):
            with self.subTest(model=model, tags=tags):
                for user in (self.employee_user, self.manager_user):
                    self.assertNotIn(NAME, str(self.names(user, model, tags)))
                    self.assertNotIn("None", self.names(user, model, tags))
                self.assertIn(NAME, str(self.names(self.super_user, model, tags)))

    def test_a_recruitment_manager_sees_the_names_of_the_own_recruitment(self):
        candidate = self.candidates["own"]
        for tags in (
            {"id": candidate.pk},
            {"recruitment_id": candidate.recruitment_id_id},
        ):
            self.assertIn(
                NAME, str(self.names(self.manager_user, type(candidate), tags))
            )

    def test_the_list_of_an_employee_keeps_the_names_of_its_tags(self):
        response = self.client_as("employee").get(
            reverse("employees-list"),
            {
                "employee_work_info__job_position_id": self.candidates[
                    "own"
                ].job_position_id_id
            },
            **self.HTMX,
        )
        self.assertIn("Job own", response.content.decode())

    def test_a_chosen_option_shows_its_name_only_to_who_may_pick_it(self):
        from recruitment.filters import InterviewFilter

        def options(user):
            _thread_locals.request = self.request_of(user)
            self.addCleanup(setattr, _thread_locals, "request", None)
            data = {"candidate_id": [self.candidates["foreign"].pk]}
            return str(InterviewFilter(data=data).form["candidate_id"])

        self.assertNotIn(NAME, options(self.employee_user))
        self.assertIn(NAME, options(self.super_user))


class ReloadedSelectTests(RecordsCase):
    """The select of a form is drawn again after its "create" option was used."""

    def test_the_options_are_those_the_caller_may_see(self):
        import project.forms  # noqa: F401  (the route takes loaded forms only)
        from horilla_views.cbv_methods import CACHE

        def options(persona):
            client = self.client_as(persona)
            CACHE.set(
                client.session.session_key + "cbvproject_id",
                {"model": None, "dynamic_field": "project_id", "value": ""},
            )
            response = client.get(
                reverse("reload-field"),
                {
                    "form_class_path": "project.forms.TimeSheetForm",
                    "dynamic_field": "project_id",
                },
            )
            self.assertEqual(response.status_code, 200)
            return response.content.decode()

        self.assertNotIn(f"{NAME} project", options("employee"))
        self.assertIn(f"{NAME} project", options("superuser"))
