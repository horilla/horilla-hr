"""The list of anonymous feedback answers no question about the author."""

from __future__ import annotations

import html
import json
import re

from django.urls import reverse

from horilla.tests.security.test_release_b2_fw_declared_columns import (
    EXPORT_ACTION,
    grouped,
)
from horilla.tests.security.test_release_b2_work_pms import WorkPmsCase

AUTHOR = "anonymous_feedback_id"


class FeedbackAuthorTests(WorkPmsCase):
    """Three notes about ``report``; the writers in order: high, low, middle number."""

    def setUp(self):
        super().setUp()
        from pms.models import AnonymousFeedback

        self.authors = ["8800003", "8800001", "8800002"]
        self.notes = [
            AnonymousFeedback.objects.create(
                feedback_subject=subject,
                based_on="employee",
                employee_id=self.report,
                anonymous_feedback_id=author,
            )
            for subject, author in zip(("Banana", "Cherry", "Apple"), self.authors)
        ]
        self.tab = reverse("anonymous-feedback-tab")

    def page(self, **params):
        response = self.client_as("report").get(self.tab, params, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        return response

    def subjects(self, **params):
        """The subjects in the order of the page."""
        text = self.page(**params).content.decode()
        return list(dict.fromkeys(re.findall("Banana|Cherry|Apple", text)))

    def assertNoAuthor(self, text):
        for author in self.authors:
            self.assertNotIn(author, text)

    def test_group(self):
        for params in ({"field": AUTHOR}, {"nested_fields": [AUTHOR]}):
            with self.subTest(params=params):
                response = self.page(**params)
                self.assertFalse(grouped(response))
                self.assertContains(response, "Banana")
                self.assertNoAuthor(response.content.decode())
        self.assertTrue(grouped(self.page(field="created_at")))

    def test_sort(self):
        plain = self.subjects()
        self.assertEqual(len(plain), 3)
        for _direction in range(2):
            self.assertEqual(self.subjects(sortby=AUTHOR), plain)
        allowed = {tuple(self.subjects(sortby="feedback_subject")) for _ in range(2)}
        self.assertIn(("Apple", "Banana", "Cherry"), allowed)

    def test_search_and_filter(self):
        """A right and a wrong guess get the same answer."""
        wrong = "9911119"
        for right in self.authors:
            self.assertEqual(
                self.subjects(search=right, search_field=AUTHOR),
                self.subjects(search=wrong, search_field=AUTHOR),
            )
            for lookup in ("", "__icontains", "__startswith"):
                self.assertEqual(
                    self.subjects(**{AUTHOR + lookup: right}),
                    self.subjects(**{AUTHOR + lookup: wrong}),
                )
        self.assertEqual(self.subjects(search="Banana"), ["Banana"])

    def test_export(self):
        page = self.page().content.decode()
        link = html.unescape(EXPORT_ACTION.search(page).group(1))
        for address in (link, re.sub(r"&scope=[^&]+", "", link)):
            with self.subTest(note=address == link):
                response = self.client_as("report").post(
                    address,
                    {
                        "ids": json.dumps([note.pk for note in self.notes]),
                        "columns": json.dumps(
                            [["Subject", "feedback_subject"], ["Author", AUTHOR]]
                        ),
                        "format": "csv",
                    },
                )
                text = response.content.decode(errors="ignore")
                self.assertNoAuthor(text)
                if address == link:
                    self.assertIn("Banana", text)
