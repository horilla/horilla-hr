"""The date checks in the request and rotation models' clean() methods."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from base.models import (
    RotatingShiftAssign,
    RotatingWorkTypeAssign,
    ShiftRequest,
    WorkTypeRequest,
)
from horilla.horilla_middlewares import _thread_locals
from horilla.testkit import make_user


class CleanDateTests(TestCase):
    def setUp(self):
        request = RequestFactory().get("/")
        request.user = make_user("cleandates")
        _thread_locals.request = request
        self.addCleanup(setattr, _thread_locals, "request", None)

    def tomorrow(self):
        return timezone.now().date() + timedelta(days=1)

    def test_a_datetime_requested_date_is_compared_as_a_date(self):
        for model in (WorkTypeRequest, ShiftRequest):
            instance = model(
                requested_date=timezone.now(), requested_till=self.tomorrow()
            )
            instance.clean()

    def test_a_missing_requested_date_is_refused(self):
        for model in (WorkTypeRequest, ShiftRequest):
            with self.assertRaises(ValidationError):
                model(requested_date=None).clean()

    def test_a_past_requested_date_is_still_refused(self):
        yesterday = timezone.now().date() - timedelta(days=1)
        for model in (WorkTypeRequest, ShiftRequest):
            with self.assertRaises(ValidationError):
                model(requested_date=yesterday).clean()

    def test_a_datetime_start_date_is_compared_as_a_date(self):
        for model in (RotatingWorkTypeAssign, RotatingShiftAssign):
            model(start_date=timezone.now(), is_active=False).clean()

    def test_a_missing_start_date_is_refused(self):
        for model in (RotatingWorkTypeAssign, RotatingShiftAssign):
            with self.assertRaises(ValidationError):
                model(start_date=None, is_active=False).clean()

    def test_a_past_start_date_is_still_refused(self):
        yesterday = timezone.now().date() - timedelta(days=1)
        for model in (RotatingWorkTypeAssign, RotatingShiftAssign):
            with self.assertRaises(ValidationError):
                model(start_date=yesterday, is_active=False).clean()
