"""
eval_validate is ast.literal_eval on client-sent text. Junk raised ValueError,
SyntaxError or TypeError depending on the text, and callers that only caught
ValueError returned a 500. It now raises one ValueError for every failure, and
MissingParameterMiddleware turns that into an error response.
"""

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from base.methods import eval_validate
from horilla.testkit import make_company, make_employee, make_user


class EvalValidateTests(SimpleTestCase):
    def test_valid_literals_are_returned(self):
        self.assertEqual(eval_validate("[1, 2]"), [1, 2])
        self.assertEqual(eval_validate("5"), 5)
        self.assertEqual(eval_validate("{'a': 1}"), {"a": 1})
        self.assertIsNone(eval_validate("None"))

    def test_every_kind_of_bad_input_raises_one_value_error(self):
        for bad in ("not_a_column", "[", "{[1]: 2}", "1 +", "", "__import__('os')"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as caught:
                    eval_validate(bad)
                self.assertEqual(
                    str(caught.exception), "Invalid literal value in request."
                )


class ExportEndpointBadLiteralTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Acme")
        cls.admin_user = make_user("root", password="pw-not-real", is_superuser=True)
        make_employee(company=company, email="root@test.horilla", user=cls.admin_user)

    def setUp(self):
        self.client.force_login(self.admin_user)
        self.url = reverse("export-list", args=["abc123"]) + "?model=employee.employee"

    def test_bad_columns_and_ids_do_not_cause_a_server_error(self):
        for payload in ({"columns": "not_a_column"}, {"columns": "["}, {"ids": "abc"}):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, payload, HTTP_HX_REQUEST="true")
                self.assertEqual(response.status_code, 200)
                self.assertIn("HX-Redirect", response.headers)

    def test_valid_literals_in_the_wrong_shape_are_rejected(self):
        for payload in (
            {"columns": "5"},
            {"columns": "[1, 2]"},
            {"columns": "[['a', 'b', 'c']]"},
            {"columns": "[['a', 5]]"},
            {"columns": "{'a': 1}"},
            {"ids": "5"},
            {"ids": "'12'"},
            {"ids": "{'a': 1}"},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(self.url, payload, HTTP_HX_REQUEST="true")
                self.assertEqual(response.status_code, 200)
                self.assertIn("HX-Redirect", response.headers)

    def test_a_script_call_gets_a_tagged_json_400(self):
        response = self.client.post(
            self.url,
            {"columns": "not_a_column"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["X-Hlv-Invalid-Value"], "1")
