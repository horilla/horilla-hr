"""
A non-numeric value posted where an id is expected (ids=abc) reaches
Model.objects.filter(id__in=...) and Django raises
ValueError("Field 'id' expected a number but got 'abc'."), a 500.
MissingParameterMiddleware now turns that one error into a 400 / error toast
for every endpoint.
"""

import json

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from base.models import Holidays
from horilla.horilla_middlewares import MissingParameterMiddleware
from horilla.testkit import make_company, make_employee, make_user


class InvalidNumberExceptionTests(SimpleTestCase):
    def setUp(self):
        self.middleware = MissingParameterMiddleware(lambda request: None)
        self.factory = RequestFactory()

    def test_api_requests_get_a_json_400(self):
        request = self.factory.post("/api/v1/employee/anything/")
        response = self.middleware.process_exception(
            request, ValueError("Field 'id' expected a number but got 'abc'.")
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("error", json.loads(response.content))

    def test_type_errors_with_the_same_message_are_handled(self):
        request = self.factory.post("/api/v1/employee/anything/")
        response = self.middleware.process_exception(
            request, TypeError("Field 'id' expected a number but got {'a': 1}.")
        )
        self.assertEqual(response.status_code, 400)

    def test_unrelated_value_and_type_errors_are_left_alone(self):
        request = self.factory.post("/api/v1/employee/anything/")
        for error in (
            ValueError("invalid literal for int() with base 10: 'abc'"),
            TypeError("unsupported operand type(s)"),
            ValueError("Field 'id' is fine"),
        ):
            with self.subTest(error=str(error)):
                self.assertIsNone(self.middleware.process_exception(request, error))


class BulkEndpointInvalidIdTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Acme")
        cls.admin_user = make_user("root", password="pw-not-real", is_superuser=True)
        make_employee(company=company, email="root@test.horilla", user=cls.admin_user)

    def setUp(self):
        self.client.force_login(self.admin_user)
        self.url = reverse("holidays-bulk-delete")

    def test_a_non_numeric_id_is_not_a_server_error(self):
        for payload in (
            {"ids": "abc"},
            {"ids": ["[1,2,", "abc"]},
            {"ids": '[1, "abc"]'},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, payload)
                self.assertEqual(response.status_code, 302)

    def test_an_htmx_request_is_redirected_by_header(self):
        response = self.client.post(self.url, {"ids": "abc"}, HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertIn("HX-Redirect", response.headers)

    def test_no_holiday_is_deleted(self):
        before = Holidays.objects.count()
        self.client.post(self.url, {"ids": "abc"})
        self.assertEqual(Holidays.objects.count(), before)

    def test_valid_ids_still_work(self):
        response = self.client.post(self.url, {"ids": "[]"})
        self.assertEqual(response.status_code, 200)

    def test_ajax_and_fetch_requests_get_a_tagged_json_400(self):
        for headers in (
            {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
            {"HTTP_SEC_FETCH_MODE": "cors"},
        ):
            with self.subTest(headers=headers):
                response = self.client.post(self.url, {"ids": "abc"}, **headers)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.headers["X-Hlv-Invalid-Value"], "1")
                self.assertIn("error", response.json())

    def test_a_page_navigation_is_redirected(self):
        response = self.client.post(
            self.url, {"ids": "abc"}, HTTP_SEC_FETCH_MODE="navigate"
        )
        self.assertEqual(response.status_code, 302)

    def test_the_message_survives_a_bulk_delete_request(self):
        response = self.client.post(
            self.url,
            {"ids": '["1", "abc"]'},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_X_HLV_BULK_DELETE="1",
        )
        self.assertEqual(response.status_code, 400)
        reloaded = self.client.get(reverse("reload-messages"), HTTP_HX_REQUEST="true")
        self.assertContains(reloaded, "The request contains an invalid value.")
