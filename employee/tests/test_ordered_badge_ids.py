"""Badge ids are grouped by prefix, reading the prefix setting only once."""

from django.test import TestCase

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
