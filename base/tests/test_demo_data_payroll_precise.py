"""Precise-payroll demo seeding: the names it creates have to fit their fields."""

from django.test import TestCase

from base.demo_data.modules.payroll_precise import _ensure_leave_types


class EnsureLeaveTypesTests(TestCase):
    def test_both_types_are_created_within_the_name_limit(self):
        # A name past LeaveType.name's 30 characters failed clean_fields() and
        # aborted the whole demo seeder before its final loan and date steps.
        paid, unpaid = _ensure_leave_types()

        limit = paid._meta.get_field("name").max_length
        self.assertLessEqual(len(paid.name), limit)
        self.assertLessEqual(len(unpaid.name), limit)
        self.assertEqual((paid.payment, unpaid.payment), ("paid", "unpaid"))

    def test_a_second_call_reuses_them(self):
        first = _ensure_leave_types()
        second = _ensure_leave_types()

        self.assertEqual([t.pk for t in first], [t.pk for t in second])
