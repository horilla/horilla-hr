"""The payslip form lists employees on an active contract in one query."""

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from employee.models import Employee
from horilla.testkit import make_company, make_employee
from payroll.forms.component_forms import PayslipForm
from payroll.models.models import Contract


class PayslipFormEmployeesTests(TestCase):
    def setUp(self):
        self.company = make_company("Co")

    def add_employee(self, contract_status="active"):
        """Saving an employee also creates their active contract."""
        number = Employee.objects.entire().count()
        employee = make_employee(
            email=f"slip{number}@test.horilla", company=self.company
        )
        Contract.objects.entire().filter(employee_id=employee).update(
            contract_status=contract_status
        )
        return employee

    def build(self):
        with CaptureQueriesContext(connection) as queries:
            choices = PayslipForm().fields["employee_id"].choices
        return [pk for pk, _label in choices], len(queries)

    def test_more_employees_do_not_mean_more_queries(self):
        self.add_employee()
        _ids, before = self.build()
        for _number in range(3):
            self.add_employee()
        ids, after = self.build()
        self.assertEqual(len(ids), 4)
        self.assertEqual(after, before)

    def test_only_active_employees_on_active_contracts_are_listed(self):
        listed = self.add_employee()
        self.add_employee(contract_status="draft")
        inactive = self.add_employee()
        Employee.objects.entire().filter(pk=inactive.pk).update(is_active=False)
        self.assertEqual(self.build()[0], [listed.pk])
