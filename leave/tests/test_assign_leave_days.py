"""The Assign Leave window keeps decimal days (1.25) instead of cutting or mangling them."""

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from leave.cbv.leave_types import parse_leave_days
from leave.models import AvailableLeave, LeaveType


class ParseLeaveDaysTests(SimpleTestCase):
    def test_decimals_are_kept(self):
        self.assertEqual(parse_leave_days("1.25", 15), 1.25)
        self.assertEqual(parse_leave_days("0.5", 15), 0.5)

    def test_whole_numbers_still_work(self):
        self.assertEqual(parse_leave_days("12", 15), 12)
        self.assertEqual(parse_leave_days("0", 15), 0)

    def test_blank_invalid_negative_or_non_finite_use_the_default(self):
        for raw in (None, "", "abc", "-2", "nan", "inf"):
            with self.subTest(raw=raw):
                self.assertEqual(parse_leave_days(raw, 15), 15)


class AssignWithDecimalDaysTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Assign Days Co")
        cls.user = make_user("assign_days_admin", is_superuser=True)
        cls.admin = make_employee(
            company=company, email="assign_days_admin@test.horilla", user=cls.user
        )
        cls.employee = make_employee(
            company=company, email="assign_days_emp@test.horilla"
        )
        cls.leave_type = LeaveType.objects.create(
            name="Monthly Accrual", total_days=1.25, carryforward_type="no carryforward"
        )

    def test_typed_decimal_is_saved_as_typed(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("assign-one", args=[self.leave_type.pk]),
            {
                "employee_id": [self.employee.pk],
                f"leave_days_{self.employee.pk}": "1.25",
            },
            HTTP_HX_REQUEST="true",
        )
        balance = AvailableLeave.objects.get(
            employee_id=self.employee, leave_type_id=self.leave_type
        )
        self.assertEqual(balance.available_days, 1.25)
