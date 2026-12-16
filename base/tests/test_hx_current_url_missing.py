"""HTMX requests that omit the HX-Current-URL header must not crash the redirect logic."""

import datetime

from django.contrib.auth.models import AnonymousUser
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from base.models import EmployeeShift, WorkType, WorkTypeRequest
from base.views import rotating_work_type_assign_redirect
from horilla.testkit import make_company, make_employee, make_user


class MissingHxCurrentUrlTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Hx Url Co")
        cls.user = make_user("hx-url-admin", is_superuser=True)
        cls.admin = make_employee(
            company=company, email="hx-url-admin@test.horilla", user=cls.user
        )
        cls.staff = make_employee(company=company, email="hx-url-staff@test.horilla")
        cls.office = WorkType.objects.create(work_type="Office")
        cls.remote = WorkType.objects.create(work_type="Remote")
        cls.today = datetime.date.today()

    def _work_type_request(self):
        return WorkTypeRequest.objects.create(
            employee_id=self.staff,
            work_type_id=self.remote,
            previous_work_type_id=self.office,
            requested_date=self.today,
            requested_till=self.today + datetime.timedelta(days=5),
            description="x",
        )

    def _delete(self, obj_id, **headers):
        client = Client()
        client.force_login(self.user)
        return client.post(
            reverse("work-type-request-delete", kwargs={"obj_id": obj_id}),
            HTTP_HX_REQUEST="true",
            **headers,
        )

    def test_delete_without_current_url_header_does_not_crash(self):
        request_obj = self._work_type_request()

        response = self._delete(request_obj.pk)

        self.assertLess(response.status_code, 500)
        self.assertFalse(WorkTypeRequest.objects.filter(pk=request_obj.pk).exists())

    def test_delete_with_work_shift_target_and_no_current_url_redirects(self):
        request_obj = self._work_type_request()

        response = self._delete(request_obj.pk, HTTP_HX_TARGET="work-shift")

        self.assertEqual(response.status_code, 302)
        self.assertIn(str(self.staff.pk), response["Location"])

    def test_rotating_work_type_redirect_without_current_url_header(self):
        request = RequestFactory().get("/", HTTP_HX_TARGET="view-container")
        request.user = AnonymousUser()

        response = rotating_work_type_assign_redirect(request)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response["Location"].startswith("/rotating-work-type-assign-view")
        )
