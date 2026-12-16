"""
email_send passed request.POST.getlist() values straight to
HorillaMailTemplate.objects.filter(id__in=...) and Candidate.objects.get(id=...),
so a non-numeric id raised ValueError (a 500), and a missing candidate raised
DoesNotExist in the middle of the send loop, after earlier candidates had
already been emailed.
"""

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_candidate, make_recruitment


class EmailSendIdsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        company = make_company("Acme")
        cls.admin_user = make_user("root", password="pw-not-real", is_superuser=True)
        make_employee(company=company, email="root@test.horilla", user=cls.admin_user)
        recruitment = make_recruitment(company=company)
        cls.candidate = make_candidate(
            recruitment=recruitment, email="cand@test.horilla", name="Cand One"
        )

    def setUp(self):
        self.client.force_login(self.admin_user)
        self.url = reverse("email-send")

    def post(self, data):
        return self.client.post(self.url, data, HTTP_HX_REQUEST="true")

    def test_non_numeric_template_ids_are_ignored_and_the_mail_is_sent(self):
        for bad in ("abc,def", "abc", ""):
            with self.subTest(bad=bad):
                mail.outbox.clear()
                response = self.post(
                    {"ids": [str(self.candidate.pk)], "template_attachment_ids": bad}
                )
                self.assertLess(response.status_code, 500)
                self.assertEqual(len(mail.outbox), 1)

    def test_non_numeric_candidate_ids_send_nothing(self):
        response = self.post({"ids": ["abc"]})
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_missing_candidate_is_skipped_not_an_error(self):
        response = self.post({"ids": ["999999", str(self.candidate.pk)]})
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)

    def test_a_valid_candidate_still_gets_the_mail(self):
        response = self.post({"ids": [str(self.candidate.pk)]})
        self.assertLess(response.status_code, 500)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["cand@test.horilla"])
