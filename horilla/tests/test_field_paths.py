"""Field paths from a request: the validator, and each engine that takes one.

Three engines (web group-by, nested group-by, API group-by) and two sort routines
used to pass a query-string path straight to the ORM or to getattr. A signed-in
employee could therefore group or sort by ``...__employee_user_id__password`` and
read password hashes, or sort by ``delete`` and have every row deleted. Each test
below tries the actual attack against the real function.
"""

from datetime import date
from unittest import mock

from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, TestCase
from rest_framework.exceptions import ValidationError

from attendance.models import Attendance, AttendanceLateComeEarlyOut
from base.methods import sortby as fbv_sortby
from employee.models import Employee, EmployeeWorkInformation
from horilla.field_paths import FieldPathError, is_valid_field_path, validate_field_path
from horilla.group_by import group_by_queryset
from horilla.nested_group_by import nested_group_by_queryset
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_attendance
from horilla_api.api_methods.base.methods import groupby_queryset
from horilla_views.cbv_methods import sortby as cbv_sortby
from horilla_views.templatetags.generic_template_filters import getattribute

USER = "employee_user_id"


class ValidatorTests(SimpleTestCase):
    def test_accepts_the_paths_real_screens_use(self):
        for model, path in [
            (Attendance, "attendance_date"),
            (Attendance, "employee_id"),
            (Attendance, "shift_id"),
            (Attendance, "employee_id__employee_work_info__department_id"),
            (Attendance, "employee_id__employee_work_info__job_position_id"),
            (Employee, "employee_work_info__department_id"),
            (Employee, "employee_work_info__reporting_manager_id"),
            (Employee, "pk"),
            (Employee, "employee_first_name"),
            (
                AttendanceLateComeEarlyOut,
                "attendance_id__employee_id__employee_work_info__department_id",
            ),
        ]:
            with self.subTest(path=path):
                self.assertEqual(validate_field_path(model, path), path)

    def test_refuses_password_fields_however_they_are_reached(self):
        for path in [
            f"employee_id__{USER}__password",
            f"{USER}__password",
            "password",
            "employee_id__employee_work_info__reporting_manager_id__"
            f"{USER}__password",
        ]:
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(Attendance, path))

    def test_never_reads_into_the_user_model(self):
        self.assertFalse(
            is_valid_field_path(Attendance, f"employee_id__{USER}__username")
        )
        self.assertFalse(is_valid_field_path(Attendance, f"employee_id__{USER}__email"))
        # ending on the relation itself is allowed: it shows only the user's name
        self.assertTrue(is_valid_field_path(Employee, USER))

    def test_refuses_bank_salary_and_secret_fields(self):
        for model, path in [
            (Attendance, "employee_id__employee_bank_details__account_number"),
            (Attendance, "employee_id__employee_bank_details"),
            (Attendance, "employee_id__employee_work_info__basic_salary"),
            (Employee, "employee_work_info__basic_salary"),
        ]:
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(model, path))

    def test_refuses_methods_properties_private_and_unknown_names(self):
        for path in [
            "delete",
            "save",
            "get_full_name",
            "employee_id__delete",
            "_state",
            "employee_id___state",
            "__class__",
            "no_such_field",
            "",
            "employee_id__",
            "__",
        ]:
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(Attendance, path))

    def test_refuses_too_deep_long_and_non_string_paths(self):
        self.assertFalse(
            is_valid_field_path(
                Attendance,
                "employee_id__employee_work_info__reporting_manager_id__"
                "employee_work_info__department_id__company_id__hq",
            )
        )
        self.assertFalse(is_valid_field_path(Attendance, "a" * 500))
        for bad in (None, 5, ["x"], b"attendance_date"):
            self.assertFalse(is_valid_field_path(Attendance, bad))

    def test_cannot_continue_through_a_model_already_visited(self):
        # Employee -> work info -> manager (an Employee again) is fine as a last stop,
        # but going on into that other employee's own relations is not.
        self.assertTrue(
            is_valid_field_path(Employee, "employee_work_info__reporting_manager_id")
        )
        self.assertFalse(
            is_valid_field_path(
                Employee,
                "employee_work_info__reporting_manager_id__employee_work_info",
            )
        )

    def test_does_not_follow_to_many_relations_to_other_peoples_rows(self):
        from base.models import Department

        for path in (
            "employeeworkinformation__employee_id__phone",
            "employeeworkinformation__employee_id__employee_work_info__job_position_id",
        ):
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(Department, path))
        # one last part after a to-many hop is what real screens use
        from recruitment.models import Candidate

        self.assertTrue(
            is_valid_field_path(Candidate, "rejected_candidate__reject_reason_id")
        )

    def test_every_protected_model_name_exists(self):
        # A misspelt label would silently protect nothing.
        from django.apps import apps

        from horilla.field_paths import DENIED_MODELS

        for label in DENIED_MODELS:
            app_label = label.split(".")[0]
            if not apps.is_installed(app_label):
                continue  # optional app, not enabled here
            with self.subTest(label=label):
                apps.get_model(label)

    def test_every_model_with_a_secret_field_is_classified(self):
        # A new credential store must be added to DENIED_MODELS (or, if it is
        # ordinary data, to SECRET_FIELD_ALLOWED) before this test passes.
        from django.apps import apps

        from horilla.field_paths import DENIED_MODELS, SECRET_FIELD_ALLOWED, SECRET_PART

        unclassified = [
            model._meta.label_lower
            for model in apps.get_models()
            if any(SECRET_PART.search(f.name) for f in model._meta.concrete_fields)
            and model._meta.label_lower not in DENIED_MODELS
            and model._meta.label_lower not in SECRET_FIELD_ALLOWED
            # history tables mirror their source model
            and not model._meta.label_lower.split(".")[1].startswith("historical")
        ]
        self.assertEqual(unclassified, [])

    def test_a_department_cannot_list_its_employees(self):
        from base.models import Department
        from recruitment.models import Candidate as CandidateModel

        for path in ("employeeworkinformation__mobile",):
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(Department, path))
        # ending on the relation only shows names: tickets are grouped by assignee
        from helpdesk.models import Ticket

        self.assertTrue(is_valid_field_path(Ticket, "assigned_to"))
        # no to-many hop may go on into personal records, listed or not
        from onboarding.models import OnboardingCandidate

        for model, path in [
            (Department, "employeeworkinformation__employee_id__phone"),
            (Ticket, "assigned_to__phone"),
            (Ticket, "assigned_to__employee_work_info__mobile"),
        ]:
            with self.subTest(path=path):
                self.assertFalse(is_valid_field_path(model, path))
        self.assertIsNotNone(CandidateModel, OnboardingCandidate)

    def test_only_one_error_type_for_bad_input(self):
        with self.assertRaises(FieldPathError):
            validate_field_path(Attendance, f"employee_id__{USER}__password")


class EngineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Fp Co")
        cls.user = make_user("fp_one")
        cls.me = make_employee(
            company=cls.company, email="fp1@test.horilla", user=cls.user
        )
        cls.other = make_employee(
            company=cls.company, email="fp2@test.horilla", user=make_user("fp_two")
        )
        day = date(2026, 12, 1)
        make_attendance(employee=cls.me, attendance_date=day)
        make_attendance(employee=cls.other, attendance_date=day)
        cls.bad = f"employee_id__{USER}__password"

    def test_group_by_refuses_a_password_path(self):
        with self.assertRaises(FieldPathError):
            group_by_queryset(Attendance.objects.all(), self.bad)

    def test_group_by_still_groups_by_a_normal_field(self):
        from types import SimpleNamespace

        request = RequestFactory().get("/")
        request.user = self.user
        with mock.patch(
            "horilla.group_by._thread_locals", SimpleNamespace(request=request)
        ):
            groups = group_by_queryset(
                Attendance.objects.all(), "employee_id", records_per_page=10
            )
        self.assertEqual(len(groups), 2)

    def test_nested_group_by_refuses_a_password_path_at_any_level(self):
        for fields in (
            [self.bad],
            ["employee_id", self.bad],
            [self.bad, "employee_id"],
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(FieldPathError):
                    nested_group_by_queryset(Attendance.objects.all(), fields)

    def test_api_group_by_answers_400_not_a_hash(self):
        request = RequestFactory().get("/api/x/", {"groupby_field": self.bad})
        with self.assertRaises(ValidationError):
            groupby_queryset(
                request, "/api/x/?groupby_field=x", self.bad, Attendance.objects.all()
            )

    def test_api_group_by_still_works_for_a_normal_field(self):
        request = RequestFactory().get("/api/x/", {"groupby_field": "employee_id"})
        request.query_params = request.GET
        response = groupby_queryset(
            request,
            "/api/x/?groupby_field=employee_id",
            "employee_id",
            Attendance.objects.all(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]), 2)


class ViewEndpointTests(TestCase):
    """A tampered group-by path is refused with a 400, not a crash, on the older
    view-based screens that call the group-by engine directly."""

    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Fbv Co")
        cls.user = make_user("fbv_one")
        cls.me = make_employee(
            company=cls.company, email="fbv@test.horilla", user=cls.user
        )
        make_attendance(employee=cls.me, attendance_date=date(2026, 12, 1))

    def test_a_password_path_on_a_view_based_screen_is_a_400(self):
        self.client.force_login(self.user)
        response = self.client.get(
            "/attendance/filter-own-attendance/",
            {"field": f"employee_id__{USER}__password"},
            HTTP_HX_REQUEST="true",
        )
        # Refused, not served. Django answers a tampered path with 400; Horilla's
        # error middleware shows its not-found page (404) on some databases.
        self.assertIn(response.status_code, (400, 404))
        self.assertNotIn(self.user.password.encode(), response.content)

    def test_a_normal_field_still_groups(self):
        self.client.force_login(self.user)
        response = self.client.get(
            "/attendance/filter-own-attendance/",
            {"field": "employee_id"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)


class SortTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Sort Co")
        cls.people = [
            make_employee(
                company=cls.company,
                email=f"s{i}@test.horilla",
                first_name=name,
                user=make_user(f"s_{i}"),
            )
            for i, name in enumerate(["Cara", "Abe", "Bea"])
        ]

    def _request(self):
        request = RequestFactory().get("/")
        request.session = mock.MagicMock(session_key="sess-fp")
        return request

    def _sort(self, key, **kwargs):
        from types import SimpleNamespace

        with mock.patch(
            "horilla_views.cbv_methods._thread_locals",
            SimpleNamespace(request=self._request()),
        ):
            return cbv_sortby(
                QueryDict(f"sortby={key}"), Employee.objects.all(), "sortby", **kwargs
            )

    def test_sort_by_delete_deletes_nothing(self):
        before = Employee.objects.count()
        for key in ("delete", f"{USER}__delete", "get_full_name__delete"):
            with self.subTest(key=key):
                result = self._sort(key)
                self.assertEqual(len(list(result)), before)
        self.assertEqual(Employee.objects.count(), before)
        self.assertEqual(
            type(self.people[0]).objects.filter(pk=self.people[0].pk).count(), 1
        )

    def test_sort_by_a_password_path_is_ignored(self):
        result = self._sort(f"{USER}__password")
        self.assertEqual({e.pk for e in result}, {e.pk for e in Employee.objects.all()})

    def test_a_declared_plain_field_sorts(self):
        names = [
            e.employee_first_name
            for e in self._sort("employee_first_name", declared={"employee_first_name"})
        ]
        ordered = sorted(names, key=str.lower)
        self.assertIn(names, (ordered, ordered[::-1]))
        self.assertEqual(len(names), 3)

    def test_a_field_the_list_does_not_declare_is_ignored(self):
        plain = [e.pk for e in Employee.objects.all()]
        self.assertEqual([e.pk for e in self._sort("employee_first_name")], plain)

    def test_a_declared_method_column_is_still_trusted(self):
        result = self._sort("get_full_name", declared={"get_full_name"})
        self.assertEqual(len(list(result)), 3)

    def test_the_older_sort_ignores_a_password_path(self):
        request = RequestFactory().get("/", {"orderby": f"{USER}__password"})
        request.user = self.people[0].employee_user_id
        result = fbv_sortby(request, Employee.objects.all(), "orderby")
        self.assertIsNone(result.query.order_by[0] if result.query.order_by else None)


class GetattributeTests(SimpleTestCase):
    def test_never_runs_a_method_that_changes_data(self):
        class Row:
            deleted = False

            def delete(self):
                Row.deleted = True

            delete.alters_data = True

            def label(self):
                return "ok"

        self.assertEqual(getattribute(Row(), "delete"), "")
        self.assertFalse(Row.deleted)

    def test_ordinary_methods_still_render(self):
        class Row:
            def label(self):
                return "ok"

        self.assertEqual(getattribute(Row(), "label"), "ok")

    def test_private_names_are_refused(self):
        class Row:
            _secret = "x"

        self.assertEqual(getattribute(Row(), "_secret"), "")
