"""
Mail text never shows more than the listed placeholders.

GHSA-9p83 / CVE-2026-63432, GHSA-fphr and GHSA-6fxh-v24c-4cmx reported paths,
tags and filter arguments that reached an account's password hash through a mail
template, the last two by @Ntn10. A mail text is no longer a Django template:
``base.mail_text.render_mail_text`` fills a fixed list of placeholders. The
reported texts stay here as checks on that function, which every mail route uses.
"""

from django.test import TestCase

from base.mail_text import render_mail_text
from horilla.testkit import make_company, make_employee, make_user


class MailTemplateSSTITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("ssti_ada")
        cls.employee = make_employee(
            company=make_company("SSTI Co"),
            email="ssti_ada@test.horilla",
            first_name="Ada",
            last_name="Lovelace",
            user=cls.user,
        )

    def render(self, body):
        return render_mail_text(
            body, {"instance": self.employee, "self": self.employee}
        )

    def assertNoLeak(self, body):
        out = self.render(body)
        self.assertNotIn(self.user.password, out, f"password hash leaked via: {body}")
        return out

    # --- the class, not just the instances -------------------------------

    def test_whitespace_padding_does_not_evade(self):
        self.assertNoLeak("{{ instance . employee_user_id . password }}")
        self.assertNoLeak(
            "{%   with  h = instance.employee_user_id.password %}"
            "{{ h }}{% endwith %}"
        )

    # --- must not break ordinary templates -------------------------------

    def test_conditionals_still_render(self):
        body = (
            "{% if instance.get_full_name %}"
            "{{ instance.get_full_name }}"
            "{% else %}nobody{% endif %}"
        )
        self.assertEqual(self.render(body), "Ada Lovelace")

    def test_verbatim_content_is_not_filled_with_more(self):
        self.assertNoLeak(
            "{% verbatim %}{{ instance.employee_user_id.password }}{% endverbatim %}"
        )
