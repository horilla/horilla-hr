"""
A mail log is matched on the recipient address as a whole, never as a substring.

``EmailLog.to`` holds one address. Looking a candidate or an employee up with
``icontains`` made "ann@example.com" match "joann@example.com", so one person's
log showed another person's mail (the same advisory as the employee mail log).
"""

from django.test import TestCase
from django.urls import reverse

from base.models import EmailLog
from horilla.testkit import make_company, make_employee, make_user
from horilla.testkit.factories import make_candidate, make_recruitment


def log(to, subject="Interview"):
    return EmailLog.objects.create(
        subject=subject, from_email="hr@example.com", to=to, body="x", status="sent"
    )


class CandidateMailLogTests(TestCase):
    def setUp(self):
        company = make_company("Mail Log Co")
        self.recruitment = make_recruitment(company=company)
        self.candidate = make_candidate(
            recruitment=self.recruitment, email="ann@example.com"
        )
        self.longer = make_candidate(
            recruitment=self.recruitment, email="joann@example.com", name="Joann"
        )
        log("joann@example.com", "For Joann")
        log("ANN@example.com", "For Ann")
        user = make_user("mail-log-admin", is_superuser=True)
        make_employee(company=company, email="mail-log-admin@test.horilla", user=user)
        self.client.force_login(user)
        session = self.client.session
        session["selected_company"] = "all"
        session.save()

    def test_last_sent_mail_is_the_one_sent_to_that_address(self):
        self.assertEqual(self.candidate.get_last_sent_mail.subject, "For Ann")
        self.assertEqual(self.longer.get_last_sent_mail.subject, "For Joann")

    def test_a_longer_address_does_not_match(self):
        EmailLog.objects.filter(to__iexact="ann@example.com").delete()
        self.assertIsNone(self.candidate.get_last_sent_mail)

    def test_the_candidate_tab_lists_only_that_addresses_mail(self):
        response = self.client.get(
            reverse("candidate-mail-log-list", args=[self.candidate.pk]),
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(response, "For Ann")
        self.assertNotContains(response, "For Joann")


class EmployeeLastMailTests(TestCase):
    def test_a_longer_address_does_not_match(self):
        company = make_company("Mail Log Employees")
        employee = make_employee(company=company, email="ann@test.horilla")
        log("joann@test.horilla", "Not for Ann")
        self.assertIsNone(employee.get_last_sent_mail())
        log("Ann@test.horilla", "For Ann")
        self.assertEqual(employee.get_last_sent_mail().subject, "For Ann")
