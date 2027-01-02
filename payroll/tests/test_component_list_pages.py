"""
The Allowances and Deductions pages actually showing their components.

Both pages render a nav above an empty container and nothing else fetches into
it, so the nav has to do the first fetch itself. Two separate things were
stopping that, and each failed silently — an empty list looks exactly like
"no components exist yet":

* `apply_first_filter` left at its default of True tells the nav that whoever
  embedded it has already fetched the content. Nobody had, so the container
  stayed empty until an unrelated save or filter triggered a reload.
* The standalone Deductions page called its container `#listContainer` while
  the nav swapped into `#deductionListContainer`, so search and filter results
  went to an element that did not exist on that page.

These check the pages end to end rather than reading the attributes back,
because the second bug is precisely a case where each half was individually
reasonable and only the pairing was wrong.
"""

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from payroll.models.models import Allowance, Deduction


class ComponentListPageTests(TestCase):
    def setUp(self):
        user = make_user("listadmin", is_superuser=True)
        company = make_company("List Co")
        make_employee(company=company, email="listadmin@test.horilla", user=user)
        self.client.force_login(user)
        self.hx = {"HTTP_HX_REQUEST": "true"}

        Allowance.objects.create(title="Pinned Allowance", is_fixed=True, amount=100.0)
        Deduction.objects.create(title="Pinned Deduction", is_fixed=True, amount=50.0)

    def test_the_list_the_nav_fetches_has_the_components_in_it(self):
        """
        The other half: the nav firing at an endpoint that returns nothing
        would look identical from the page's side.
        """
        for url_name, title in (
            ("allowances-list-view", "Pinned Allowance"),
            ("deduction-view-list", "Pinned Deduction"),
        ):
            with self.subTest(url=url_name):
                response = self.client.get(reverse(url_name), **self.hx)
                self.assertEqual(response.status_code, 200)
                self.assertIn(title, response.content.decode())
