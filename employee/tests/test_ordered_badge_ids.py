"""Badge ids are grouped by prefix, reading the prefix setting only once."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from employee.methods.methods import get_ordered_badge_ids
from horilla.testkit import make_company, make_employee


class OrderedBadgeIdsTests(TestCase):
    def setUp(self):
        self.company = make_company("Co")

    def add(self, *badge_ids):
        for badge_id in badge_ids:
            employee = make_employee(
                email=f"{badge_id}@test.horilla", company=self.company
            )
            employee.badge_id = badge_id
            employee.save()

    def test_groups_are_sorted_by_number(self):
        self.add("PEP100", "PEP99", "ABC7", "12", "5")
        self.assertEqual(
            get_ordered_badge_ids(), [[12, 5], ["ABC7", "ABC7"], ["PEP99", "PEP100"]]
        )

    def test_more_employees_do_not_mean_more_queries(self):
        self.add("PEP1", "PEP2")
        with CaptureQueriesContext(connection) as before:
            get_ordered_badge_ids()
        self.add("PEP3", "PEP4", "PEP5")
        with self.assertNumQueries(len(before)):
            get_ordered_badge_ids()
