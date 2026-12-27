"""
Every explorer dataset opens only with all of its permissions, on the pivot
and on the filter-option route.
"""

from django.contrib.auth.models import Permission
from django.urls import get_resolver, reverse

from horilla.tests.security.base import SecurityProofCase
from horilla.tests.security.test_release_b1_wp8b_reports import (
    ReportDataCase,
    grant,
    refused,
    text,
)
from report.data_permissions import EXPLORER_PERMISSIONS

DATASETS = [
    (explorer, model_type, permissions)
    for explorer, datasets in EXPLORER_PERMISSIONS.items()
    for model_type, permissions in datasets.items()
]


class ExplorerPermissionTests(ReportDataCase):
    def routes(self, explorer, model_type):
        yield reverse(f"{explorer}-pivot"), {"model": model_type}
        yield (
            reverse(f"{explorer}-filter-options"),
            {"model": model_type, "field": "first_name"},
        )

    def hold(self, *permissions):
        self.employee_user.user_permissions.clear()
        grant(self.employee_user, *permissions)
        return self.client_as("employee")

    def every_other_view_permission(self, *missing):
        """All view permissions of the project but the ones given."""
        codenames = {name.split(".")[1] for name in missing}
        self.employee_user.user_permissions.set(
            Permission.objects.filter(codename__startswith="view_").exclude(
                codename__in=codenames
            )
        )
        return self.client_as("employee")

    def test_one_missing_permission_closes_the_dataset(self):
        for explorer, model_type, permissions in DATASETS:
            for missing in permissions:
                client = self.every_other_view_permission(missing)
                for url, params in self.routes(explorer, model_type):
                    with self.subTest(url=url, dataset=model_type, missing=missing):
                        self.assertTrue(refused(client.get(url, params)))

    def test_the_permissions_of_the_dataset_open_it(self):
        for explorer, model_type, permissions in DATASETS:
            client = self.hold(*permissions)
            for url, params in self.routes(explorer, model_type):
                with self.subTest(url=url, dataset=model_type):
                    self.assertEqual(client.get(url, params).status_code, 200)
            with self.subTest(page=explorer, dataset=model_type):
                page = client.get(reverse(f"{explorer}-report"))
                self.assertEqual(page.status_code, 200)

    def test_an_unknown_dataset_is_refused(self):
        for explorer, datasets in EXPLORER_PERMISSIONS.items():
            permissions = {perm for perms in datasets.values() for perm in perms}
            client = self.hold(*permissions)
            for url, params in self.routes(explorer, "user"):
                with self.subTest(url=url):
                    self.assertTrue(refused(client.get(url, params)))

    def test_a_request_that_names_no_dataset_gets_only_the_first_one(self):
        """The later datasets of an explorer stay closed without the name."""
        client = self.hold("leave.view_leaverequest")
        for params in ({}, {"model": ""}):
            response = client.get(reverse("leave-pivot"), params)
            with self.subTest(params=params):
                self.assertEqual(response.status_code, 200)
                self.assertNotLeaked(response, "37.25")


class ExplorerRouteTests(SecurityProofCase):
    def test_every_pivot_and_option_route_belongs_to_a_listed_explorer(self):
        known = {
            f"{explorer}-{kind}"
            for explorer in EXPLORER_PERMISSIONS
            for kind in ("pivot", "filter-options")
        }
        names = {
            name
            for name in get_resolver().reverse_dict
            if isinstance(name, str) and name.endswith(("-pivot", "-filter-options"))
        }
        self.assertEqual(names, known)

    def test_an_employee_without_permissions_opens_none(self):
        client = self.client_as("employee")
        for explorer in EXPLORER_PERMISSIONS:
            for kind in ("report", "pivot", "filter-options"):
                with self.subTest(route=f"{explorer}-{kind}"):
                    response = client.get(reverse(f"{explorer}-{kind}"))
                    self.assertTrue(refused(response), text(response)[:80])

    def test_a_reporting_manager_without_permissions_opens_no_standard_report(self):
        from report.registry import list_reports

        client = self.client_as("manager_of_one")
        self.assertEqual(list_reports(user=self.manager_user), [])
        for definition in list_reports():
            for route in ("standard-report-data", "standard-report-drilldown"):
                with self.subTest(report=definition.slug, route=route):
                    response = client.get(reverse(route, args=[definition.slug]))
                    self.assertTrue(refused(response), response.status_code)
