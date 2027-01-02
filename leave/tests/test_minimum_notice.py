"""A leave type can require a minimum number of calendar days before leave starts."""

from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.utils import timezone
from rest_framework.exceptions import ValidationError as ApiError

from horilla.horilla_middlewares import _thread_locals
from horilla.testkit import make_company, make_employee
from horilla_api.api_serializers.leave.serializers import (
    LeaveRequestCreateUpdateSerializer,
)
from leave.forms import LeaveTypeForm
from leave.models import AvailableLeave, LeaveRequest, LeaveType


class MinimumNoticeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.employee = make_employee(
            company=make_company("Notice"), email="staff@example.test"
        )
        cls.policy = LeaveType.objects.create(
            name="Annual leave", total_days=20, minimum_notice_days=7
        )
        AvailableLeave.objects.create(
            employee_id=cls.employee, leave_type_id=cls.policy, available_days=20
        )

    def setUp(self):
        request = RequestFactory().get("/")
        request.user = self.employee.employee_user_id
        request.session = {}
        previous = getattr(_thread_locals, "request", None)
        self.addCleanup(setattr, _thread_locals, "request", previous)
        _thread_locals.request = request
        self.today = timezone.localdate()

    def data(self, days):
        start = self.today + timedelta(days=days)
        return {
            "employee_id": self.employee,
            "leave_type_id": self.policy,
            "start_date": start,
            "end_date": start,
            "start_date_breakdown": "full_day",
            "end_date_breakdown": "full_day",
            "description": "Annual leave",
        }

    def test_exact_boundary_is_allowed_on_web_and_api(self):
        data = self.data(7)
        LeaveRequest(**data).clean()
        LeaveRequestCreateUpdateSerializer().validate(data)

    def test_too_late_is_a_start_date_error_on_web_and_api(self):
        data = self.data(6)
        with self.assertRaises(ValidationError) as web:
            LeaveRequest(**data).clean()
        with self.assertRaises(ApiError) as api:
            LeaveRequestCreateUpdateSerializer().validate(data)
        self.assertEqual(
            web.exception.message_dict["start_date"][0],
            str(api.exception.detail["start_date"][0]),
        )

    def test_unset_and_zero_leave_existing_behaviour_unchanged(self):
        for days in (None, 0):
            with self.subTest(days=days):
                self.policy.minimum_notice_days = days
                LeaveRequest(**self.data(0)).clean()

    def test_note_edit_is_allowed_but_a_new_end_date_needs_notice(self):
        data = self.data(7)
        row = LeaveRequest.objects.create(**data)
        tomorrow = self.today + timedelta(days=1)
        with patch("django.utils.timezone.localdate", return_value=tomorrow):
            row.description = "Updated reason"
            row.clean()
            LeaveRequestCreateUpdateSerializer(instance=row).validate(data)
            row.end_date += timedelta(days=1)
            with self.assertRaises(ValidationError) as error:
                row.clean()
            self.assertIn("start_date", error.exception.message_dict)

    def test_notice_is_optional_and_cannot_be_negative(self):
        field = LeaveTypeForm(instance=self.policy).fields["minimum_notice_days"]
        self.assertIsNone(field.clean(""))
        self.assertEqual(field.clean("7"), 7)
        with self.assertRaises(ValidationError):
            field.clean("-1")
