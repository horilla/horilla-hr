"""
send_mail_to_employee and get_mail_preview passed raw POST/GET values into
Employee.objects.filter(id=...) / id__in=..., so a non-numeric value raised
ValueError ("Field 'id' expected a number") and returned a 500.
"""

from django.core import mail
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from employee.not_in_out_dashboard import parse_numeric_ids
from horilla.testkit import make_company, make_employee, make_user


class ParseNumericIdsTests(SimpleTestCase):
    def test_numeric_values_become_integers(self):
        self.assertEqual(parse_numeric_ids(["1", " 2 ", "30"]), [1, 2, 30])
        self.assertEqual(parse_numeric_ids([]), [])

    def test_any_non_numeric_value_rejects_the_whole_list(self):
        for bad in ("abc", "", "  ", "1.5", "-1", "1e3", "١٢"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_numeric_ids(["1", bad]))


class SendMailIdsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Acme")
        cls.admin_user = make_user("root", password="pw-not-real", is_superuser=True)
        make_employee(company=company, email="root@test.horilla", user=cls.admin_user)
        cls.target = make_employee(
            company=company, email="target@test.horilla", first_name="Target"
        )

    def setUp(self):
        self.client.force_login(self.admin_user)
        self.send_url = reverse("send-mail-to-employee")
        self.preview_url = reverse("get-employee-mail-preview")

    def post_send(self, **data):
        payload = {"subject": "Hi", "body": "Hello"}
        payload.update(data)
        return self.client.post(self.send_url, payload, HTTP_HX_REQUEST="true")

    def test_non_numeric_id_is_rejected_without_a_server_error(self):
        response = self.post_send(id="abc")
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 0)

    def test_non_numeric_employees_are_rejected_without_a_server_error(self):
        for bad in ("abc", ""):
            with self.subTest(bad=bad):
                response = self.post_send(employees=[str(self.target.pk), bad])
                self.assertLess(response.status_code, 500)
                self.assertEqual(len(mail.outbox), 0)

    def test_non_numeric_template_attachments_are_rejected(self):
        response = self.post_send(id=str(self.target.pk), template_attachments="abc")
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 0)

    def test_valid_ids_still_send_the_mail(self):
        response = self.post_send(id=str(self.target.pk))
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)

    def test_preview_rejects_non_numeric_ids(self):
        response = self.client.post(
            self.preview_url, {"body": "Hello", "employees": ["abc"]}
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self.preview_url + "?emp_id=abc", {"body": "Hello"})
        self.assertEqual(response.status_code, 400)

    def test_preview_with_a_valid_id_still_renders(self):
        response = self.client.post(
            self.preview_url + f"?emp_id={self.target.pk}", {"body": "Hello"}
        )
        self.assertEqual(response.status_code, 200)
