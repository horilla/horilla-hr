"""
The profile page, and the helpers that answer which employees match a filter.

``manager_of_one`` manages ``report``; ``employee`` manages nobody.
"""

from datetime import date

from django.core.cache import cache
from django.urls import reverse

from accessibility.models import DefaultAccessibility
from employee.cbv.accessibility import may_open_profile
from employee.filters import EmployeeFilter
from employee.models import Employee, EmployeeWorkInformation
from horilla.testkit.factories import make_shift
from horilla.tests.security.test_release_b2_people_records import PeopleCase

PHONE = "5550147321"
LOGIN = "colleague.login@corp.test"


class ProfilePageTests(PeopleCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        for employee in (self.colleague, self.report):
            Employee.objects.filter(pk=employee.pk).update(phone=PHONE)
            account = employee.employee_user_id
            type(account).objects.filter(pk=account.pk).update(username=f"x{LOGIN}")
            type(account).objects.filter(pk=account.pk).update(
                username=f"{employee.pk}{LOGIN}"
            )

    def pages(self, employee):
        return (
            reverse("profile-new", args=[employee.pk]),
            reverse("employee-profile", args=[employee.pk]),
        )

    def grant(self, *employees, **values):
        row = DefaultAccessibility.objects.create(
            feature="employee_detailed_view", filter={}, is_enabled=True, **values
        )
        row.employees.set(employees)

    def test_a_colleague_does_not_open_the_page(self):
        for persona in ("employee", "manager_of_one"):
            for url in self.pages(self.colleague):
                with self.subTest(persona=persona, url=url):
                    response = self.client_as(persona).get(url, **self.HTMX)
                    self.assertDenied(response)
                    self.assertNotLeaked(response, PHONE, LOGIN, self.colleague.email)

    def test_switched_off_for_everybody(self):
        self.grant(self.employee, exclude_all=True)
        for url in self.pages(self.colleague):
            self.assertDenied(self.client_as("employee").get(url, **self.HTMX))

    def test_the_setting_opens_the_page_without_contact_data(self):
        self.grant(self.employee)
        for url in self.pages(self.colleague):
            with self.subTest(url=url):
                response = self.client_as("employee").get(url, **self.HTMX)
                self.assertContains(response, "Colleague Proof")
                self.assertNotContains(response, "oh-404__title")
                self.assertNotLeaked(response, PHONE, LOGIN, self.colleague.email)
        for url in self.pages(self.colleague):
            self.assertDenied(self.client_as("manager_of_one").get(url, **self.HTMX))

    def test_the_setting_reaches_the_companies_of_the_viewer_only(self):
        from django.contrib.auth.models import Group

        from base.models import CompanyGroupAssignment

        self.grant(self.employee)
        company_b = self.other.employee_work_info.company_id
        self.assertNotEqual(company_b, self.employee.employee_work_info.company_id)
        for scoped in (False, True):
            with self.settings(COMPANY_SCOPED_PERMISSIONS=scoped):
                for url in self.pages(self.other):
                    with self.subTest(scoped=scoped, url=url):
                        response = self.client_as("employee").get(url, **self.HTMX)
                        self.assertDenied(response)
                        self.assertNotLeaked(response, "OtherCo")
                for url in self.pages(self.colleague):
                    with self.subTest(scoped=scoped, url=url):
                        response = self.client_as("employee").get(url, **self.HTMX)
                        self.assertContains(response, "Colleague Proof")
        CompanyGroupAssignment.objects.create(
            user=self.users["employee"],
            company=company_b,
            group=Group.objects.create(name="B2 role elsewhere"),
        )
        with self.settings(COMPANY_SCOPED_PERMISSIONS=True):
            self.assertTrue(may_open_profile(self.users["employee"], self.other))
        with self.settings(COMPANY_SCOPED_PERMISSIONS=False):
            self.assertFalse(may_open_profile(self.users["employee"], self.other))

    def test_the_setting_reaches_an_employee_without_a_company(self):
        self.grant(self.employee)
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            company_id=None
        )
        self.assertTrue(may_open_profile(self.users["employee"], self.colleague))

    def test_owner_manager_and_hr_see_the_contact_data(self):
        for persona in ("report", "manager_of_one", "hr_manager"):
            for url in self.pages(self.report):
                with self.subTest(persona=persona, url=url):
                    body = self.body(self.client_as(persona), url)
                    self.assertIn(PHONE, body)
                    self.assertIn("reset-button", body)


class EmployeePickerTests(PeopleCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        for employee in (self.colleague, self.report):
            Employee.objects.filter(pk=employee.pk).update(
                phone=PHONE, gender="female", country="Wonderland"
            )
            EmployeeWorkInformation.objects.filter(employee_id=employee).update(
                date_joining=date(2019, 3, 7)
            )

    def ids(self, persona, **params):
        response = self.client_as(persona).get(
            reverse("employee-widget-filter"), params
        )
        self.assertEqual(response.status_code, 200)
        return set(response.json()["ids"])

    def private_filters(self):
        from additional_info.models import AdditionalInfoField, AdditionalInfoValue

        field = AdditionalInfoField.objects.create(
            label="National ID", field_type="text"
        )
        for employee in (self.colleague, self.report):
            AdditionalInfoValue.objects.create(
                employee_id=employee, field=field, value_text="NID-88421"
            )
        return {
            "phone row": {
                "custom_field": "phone",
                "custom_lookup": "istartswith",
                "custom_value": PHONE[:6],
            },
            "additional row": {
                "custom_field": f"addinfo_{field.key}",
                "custom_lookup": "istartswith",
                "custom_value": "NID-8",
            },
            "joining row": {
                "custom_field": "date_joining",
                "custom_lookup": "exact",
                "custom_value": "2019-03-07",
            },
            "phone": {"phone": PHONE},
            "gender": {"gender": "female"},
            "country": {"country": "wonder"},
            "joined": {"joined_from": "2019-03-01", "joined_till": "2019-03-31"},
        }

    def test_the_search_field_is_a_directory_field(self):
        Employee.objects.filter(pk__in=[self.colleague.pk, self.report.pk]).update(
            address="12 Hidden Lane",
            dob=date(1991, 2, 3),
            emergency_contact="5550999",
        )
        EmployeeWorkInformation.objects.filter(
            employee_id__in=[self.colleague, self.report]
        ).update(email="hidden.box@corp.test", location="Hidden Site")
        both = {self.colleague.pk, self.report.pk}
        for field, search in (
            ("phone", PHONE[:6]),
            ("address", "hidden"),
            ("dob", "1991"),
            ("emergency_contact", "5550"),
            ("email", "@"),
            ("employee_work_info__email", "hidden"),
            ("employee_work_info__location", "hidden"),
            ("employee_work_info__reporting_manager_id__email", "@"),
        ):
            params = {"search_field": field, "search": search}
            with self.subTest(field=field):
                # no search box offers these fields, so none of them is searched
                self.assertFalse(both & self.ids("employee", **params))
                self.assertNotIn(
                    self.colleague.pk, self.ids("manager_of_one", **params)
                )
                self.assertEqual(
                    self.ids("hr_manager", **params),
                    self.ids("hr_manager", search=search),
                )

    def test_the_fields_of_the_directory_search_stay_open(self):
        nav = self.client_as("employee").get(reverse("employees-nav"), **self.HTMX)
        offered = {field for field, _label in nav.context["search_in"]}
        self.assertIn("badge_id", offered)
        self.assertLessEqual(offered, EmployeeFilter.DIRECTORY_SEARCH_FIELDS)
        shift = make_shift("Lantern")
        EmployeeWorkInformation.objects.filter(employee_id=self.colleague).update(
            shift_id=shift
        )
        Employee.objects.filter(pk=self.colleague.pk).update(badge_id="LANTERN7")
        for field in ("employee_work_info__shift_id", "badge_id"):
            with self.subTest(field=field):
                self.assertEqual(
                    self.ids("employee", search_field=field, search="lantern"),
                    {self.colleague.pk},
                )
        self.assertIn(self.colleague.pk, self.ids("employee", search="colleague"))

    def test_a_private_filter_answers_about_own_people_only(self):
        for name, params in self.private_filters().items():
            with self.subTest(filter=name):
                self.assertNotIn(self.colleague.pk, self.ids("employee", **params))
                manager = self.ids("manager_of_one", **params)
                self.assertIn(self.report.pk, manager)
                self.assertNotIn(self.colleague.pk, manager)
                self.assertLessEqual(
                    {self.report.pk, self.colleague.pk},
                    self.ids("hr_manager", **params),
                )

    def test_clock_filters_answer_about_own_people_only(self):
        today = date.today().isoformat()
        for name in ("not_in_yet", "not_present_on"):
            with self.subTest(filter=name):
                self.assertNotIn(
                    self.colleague.pk, self.ids("employee", **{name: today})
                )
                self.assertIn(
                    self.report.pk, self.ids("manager_of_one", **{name: today})
                )
        self.give("payroll_manager", "attendance.view_attendance")
        self.assertIn(self.colleague.pk, self.ids("payroll_manager", not_in_yet=today))

    def test_the_directory_filters_work_while_the_directory_is_open(self):
        self.assertIn(self.colleague.pk, self.ids("employee"))
        self.assertIn(self.colleague.pk, self.ids("employee", name_or_badge="Colle"))

    def test_with_the_directory_closed_only_own_people_are_listed(self):
        DefaultAccessibility.objects.create(
            feature="employee_view", filter={}, exclude_all=True, is_enabled=True
        )
        self.assertEqual(self.ids("employee"), {self.employee.pk})
        self.assertEqual(
            self.ids(
                "employee",
                employee_work_info__reporting_manager_id=self.manager.pk,
            ),
            set(),
        )
        self.assertIn(self.report.pk, self.ids("manager_of_one"))
        self.assertNotIn(self.colleague.pk, self.ids("manager_of_one"))
        self.assertIn(self.colleague.pk, self.ids("hr_manager"))
        for page in ("", "all"):
            response = self.client_as("employee").get(
                reverse("employee-select"), {"page": page}
            )
            self.assertEqual(response.json()["employee_ids"], [str(self.employee.pk)])
        response = self.client_as("hr_manager").get(reverse("employee-select"))
        self.assertIn(str(self.colleague.pk), response.json()["employee_ids"])

    def test_a_filter_built_by_code_keeps_all_rows(self):
        self.assertIn(self.colleague, EmployeeFilter({"not_in_yet": date.today()}).qs)
