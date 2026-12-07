"""
recruitment-details is public, so it applies the public listing's rule.

The page lists only recruitments that are open, published and active, but the
details lookup used the id alone (then only closed ones were hidden), so an
anonymous visitor could read an unpublished or inactive recruitment by id.
"""

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company
from horilla.testkit.factories import make_recruitment


class RecruitmentDetailsPublicTests(TestCase):
    def setUp(self):
        company = make_company("Public Rec Co")
        self.open = make_recruitment(company=company, title="Open Role")
        self.open.is_published = True
        self.open.save()

    def get(self, recruitment):
        return self.client.get(
            reverse("recruitment-details", args=[recruitment.pk]),
            HTTP_HX_REQUEST="true",
        )

    def test_an_open_published_active_recruitment_is_shown(self):
        self.assertContains(self.get(self.open), "Open Role")

    def test_an_unpublished_recruitment_is_not_shown(self):
        self.open.is_published = False
        self.open.save()
        self.assertNotContains(self.get(self.open), "Open Role")

    def test_an_inactive_recruitment_is_not_shown(self):
        self.open.is_active = False
        self.open.save()
        self.assertNotContains(self.get(self.open), "Open Role")

    def test_a_closed_recruitment_is_not_shown(self):
        self.open.closed = True
        self.open.save()
        self.assertNotContains(self.get(self.open), "Open Role")
