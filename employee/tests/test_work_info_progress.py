"""Work information progress counts filled fields without loading the related rows."""

from django.test import TestCase

from employee.models import EmployeeWorkInformation
from horilla.testkit import make_company, make_employee


class WorkInfoProgressTests(TestCase):
    def test_a_filled_relation_counts_and_loads_nothing(self):
        employee = make_employee(email="sam@test.horilla", company=make_company("Co"))
        rows = EmployeeWorkInformation.objects.entire().filter(employee_id=employee)
        rows.update(company_id=None)
        without = rows.get().calculate_progress()
        rows.update(company_id=make_company("Other"))
        info = rows.get()
        with self.assertNumQueries(0):
            progress = info.calculate_progress()
        # One more of the 15 fields.
        self.assertAlmostEqual(progress - without, 100 / 15, delta=0.11)
