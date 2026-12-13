"""A real generic list: stored text is escaped, code-built cells still render.

Rows written before has_xss covered htmx / hyperscript (or by any path that
skips model validation) must not become markup in the recruiter's list. The
same page must keep its widget columns (rating stars, resume button) and show
names with "<" and "&" as typed.
"""

from django.urls import reverse

from horilla.testkit.factories import make_candidate, make_recruitment
from horilla.tests.security.base import SecurityProofCase


class CandidateListCellTests(SecurityProofCase):
    def _list(self):
        resp = self.client_as("hr_manager").get(reverse("list-candidate"), **self.HTMX)
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode()

    def test_stored_payload_is_inert_and_widgets_render(self):
        from recruitment.models import Candidate

        rec = make_recruitment(company=self.company_a, title="Open role")
        plain = make_candidate(recruitment=rec, email="plain@ok.test", name="Plain One")
        legacy = make_candidate(recruitment=rec, email="old@ok.test", name="Legacy")
        # Bypass model validation, as a row stored before the fix would be.
        Candidate.objects.filter(pk=legacy.pk).update(
            name='<b _="on load call alert(1)" hx-get="/x/" hx-trigger="load">Legacy</b>'
        )
        body = self._list()

        self.assertIn("Plain One", body)
        for marker in ('_="on load', 'hx-trigger="load"', 'hx-get="/x/"'):
            self.assertNotIn(marker, body)
        # Code-built cells (render_template) still render as markup.
        self.assertIn("fa-star", body)  # rating column
        self.assertIn("oh-file-icon--pdf", body)  # resume column
        self.assertTrue(plain.pk)

    def test_text_with_angle_brackets_and_ampersand_displays_as_typed(self):
        rec = make_recruitment(company=self.company_a, title="Open role")
        make_candidate(recruitment=rec, email="rd@ok.test", name="R&D <Lead> Smith")
        body = self._list()
        self.assertIn("R&amp;D &lt;Lead&gt; Smith", body)
        self.assertNotIn("<Lead>", body)
