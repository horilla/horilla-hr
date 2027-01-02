"""
Routes a reporting manager may enter keep to the manager's own people.

``report`` is managed by ``manager_of_one``; ``colleague`` is managed by
``other_team_manager``.
"""

from django.urls import reverse

from accessibility.models import DefaultAccessibility
from base.models import EmployeeShiftSchedule, RotatingShift, RotatingShiftAssign
from employee.models import EmployeeBankDetails
from horilla.testkit.factories import make_shift
from horilla.tests.security.test_accounts_and_profiles import TODAY
from horilla.tests.security.test_release_b2_people_records import PeopleCase


class ManagerRouteTests(PeopleCase):
    def test_the_export_window_of_an_employee(self):
        url = reverse("export-data-employee", args=[self.colleague.pk])
        self.assertDenied(self.client_as("manager_of_one").get(url, **self.HTMX))
        for persona in ("other_team_manager", "hr_manager"):
            with self.subTest(persona=persona):
                response = self.client_as(persona).get(url, **self.HTMX)
                self.assertEqual(response.status_code, 200)

    def test_the_export_button_is_offered_to_those_who_may_use_it(self):
        for persona, offered in (
            ("employee", set()),
            ("manager_of_one", {self.report.pk}),
            ("hr_manager", {self.report.pk, self.colleague.pk}),
        ):
            page = self.body(self.client_as(persona), reverse("employees-list"))
            for person in (self.report, self.colleague):
                with self.subTest(persona=persona, person=person.pk):
                    url = reverse("export-data-employee", args=[person.pk])
                    self.assertEqual(url in page, person.pk in offered)

    def test_the_forecast_of_a_rotation(self):
        shift = make_shift("Forecast Shift")
        rotating = RotatingShift.objects.create(
            name="Forecast", shift1=shift, shift2=make_shift("Second Shift")
        )
        assign = RotatingShiftAssign.objects.create(
            employee_id=self.colleague,
            rotating_shift_id=rotating,
            start_date=TODAY,
            next_change_date=TODAY,
            based_on="after",
            rotate_after_day=7,
        )
        url = f"{reverse('rotating-shift-forecast')}?revise={assign.pk}"
        self.assertDenied(self.client_as("manager_of_one").post(url, {}, **self.HTMX))
        for persona in ("other_team_manager", "hr_manager"):
            with self.subTest(persona=persona):
                response = self.client_as(persona).post(url, {}, **self.HTMX)
                self.assertEqual(response.status_code, 200)

    def test_the_detail_of_a_shift_schedule_follows_its_list(self):
        schedule = EmployeeShiftSchedule.objects.filter(
            shift_id=make_shift("Schedule Shift")
        ).first()
        url = reverse("employee-shift-shedule-detail-view", args=[schedule.pk])
        self.assertDenied(self.client_as("employee").get(url, **self.HTMX))
        self.give("employee", "base.view_employeeshiftschedule")
        response = self.client_as("employee").get(url, **self.HTMX)
        self.assertEqual(response.status_code, 200)


class ClosedDirectoryTests(PeopleCase):
    ROUTES = ("employees-list", "employees-card", "employee-filter-view")

    def page(self, persona, route):
        response = self.client_as(persona).get(reverse(route), **self.HTMX)
        return response.content.decode()

    def test_a_manager_lists_own_people_while_the_directory_is_closed(self):
        DefaultAccessibility.objects.create(
            feature="employee_view", filter={}, exclude_all=True, is_enabled=True
        )
        colleague = self.colleague.employee_first_name
        report = self.report.employee_first_name
        self.assertNotEqual(colleague, report)
        for route in self.ROUTES:
            with self.subTest(route=route):
                page = self.page("manager_of_one", route)
                self.assertIn(report, page)
                self.assertNotIn(colleague, page)
                self.assertIn(colleague, self.page("hr_manager", route))

    def test_everybody_lists_the_directory_while_it_is_open(self):
        for route in self.ROUTES:
            with self.subTest(route=route):
                self.assertIn(
                    self.colleague.employee_first_name, self.page("employee", route)
                )


class BankDetailsOnTheEditPageTests(PeopleCase):
    """The edit page shows and saves bank details by their own permission."""

    def setUp(self):
        super().setUp()
        EmployeeBankDetails.objects.create(
            employee_id=self.report, bank_name="Old Bank", account_number="77001122"
        )

    def page(self, persona, route):
        response = self.client_as(persona).get(
            reverse(route, args=[self.report.pk]), **self.HTMX
        )
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def save(self, persona):
        self.client_as(persona).post(
            reverse("employee-view-update", args=[self.report.pk]),
            {
                "form": "bank",
                "bank_name": "New Bank",
                "account_number": "998877",
                "branch": "B",
                "address": "A",
                "country": "India",
                "state": "Kerala",
                "city": "Kochi",
                "any_other_code1": "C1",
                "any_other_code2": "C2",
            },
            **self.HTMX,
        )
        return EmployeeBankDetails.objects.get(employee_id=self.report).bank_name

    def test_reading_needs_the_permission_for_bank_details(self):
        self.give("employee", "employee.view_employee", "employee.change_employee")
        for route in ("employee-update", "employee-view-update"):
            with self.subTest(route=route):
                self.assertNotIn("77001122", self.page("employee", route))
        self.give("employee", "employee.view_employeebankdetails")
        for route in ("employee-update", "employee-view-update"):
            with self.subTest(route=route):
                self.assertIn("77001122", self.page("employee", route))
                self.assertIn("77001122", self.page("manager_of_one", route))

    def test_saving_needs_the_permission_for_bank_details(self):
        self.give(
            "employee", "employee.change_employee", "employee.view_employeebankdetails"
        )
        self.assertEqual(self.save("employee"), "Old Bank")
        self.give("employee", "employee.change_employeebankdetails")
        self.assertEqual(self.save("employee"), "New Bank")

    def test_the_reporting_manager_still_saves(self):
        self.assertEqual(self.save("manager_of_one"), "New Bank")
