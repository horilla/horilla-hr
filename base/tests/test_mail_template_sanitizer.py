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

    # --- the reported bypasses -------------------------------------------

    def test_direct_path_still_blocked(self):
        """The case the original fix did catch, as a control."""
        self.assertNoLeak("{{ instance.employee_user_id.password }}")

    def test_with_tag_cannot_smuggle_the_path(self):
        self.assertNoLeak(
            "{% with h=instance.employee_user_id.password %}{{ h }}{% endwith %}"
        )

    def test_filter_argument_is_inspected(self):
        self.assertNoLeak("{{ x|default:instance.employee_user_id.password }}")

    def test_firstof_cannot_smuggle_the_path(self):
        self.assertNoLeak("{% firstof instance.employee_user_id.password %}")

    def test_for_loop_cannot_smuggle_the_path(self):
        self.assertNoLeak(
            "{% for v in instance.employee_user_id.password %}{{ v }}{% endfor %}"
        )

    def test_regroup_cannot_smuggle_the_path(self):
        self.assertNoLeak(
            "{% regroup x by employee_user_id.password as g %}{{ g.0.grouper }}"
        )

    def test_cycle_cannot_smuggle_the_path(self):
        self.assertNoLeak("{% cycle instance.employee_user_id.password %}")

    # --- the class, not just the instances -------------------------------

    def test_unknown_tags_are_dropped(self):
        """
        `include` and `extends` read from disk and were never on the old
        denylist; nobody reported them, but the same allow-list settles them.
        """
        for body in (
            '{% include "base/auth/login.html" %}',
            '{% extends "index.html" %}',
            "{% debug %}",
            "{% load i18n %}",
            "{% csrf_token %}",
        ):
            with self.subTest(body=body):
                self.assertEqual(self.render(body).strip(), "")

    def test_whitespace_padding_does_not_evade(self):
        self.assertNoLeak("{{ instance . employee_user_id . password }}")
        self.assertNoLeak(
            "{%   with  h = instance.employee_user_id.password %}"
            "{{ h }}{% endwith %}"
        )

    # --- must not break ordinary templates -------------------------------

    def test_placeholders_still_render(self):
        self.assertEqual(
            self.render("Hi {{ instance.get_full_name }}"), "Hi Ada Lovelace"
        )

    def test_conditionals_still_render(self):
        body = (
            "{% if instance.get_full_name %}"
            "{{ instance.get_full_name }}"
            "{% else %}nobody{% endif %}"
        )
        self.assertEqual(self.render(body), "Ada Lovelace")

    def test_a_quoted_text_is_not_a_placeholder(self):
        """Ordinary words belong in the text itself; only placeholders are filled."""
        self.assertEqual(self.render('Hi {{ "Reset your password"|upper }}!'), "Hi !")

    def test_dictsort_by_a_quoted_key_discloses_nothing(self):
        self.assertNoLeak('{{ x|dictsort:"employee_user_id.password" }}')

    def test_plain_text_is_untouched(self):
        body = "<p>Dear employee, your password expires soon.</p>"
        self.assertEqual(self.render(body), body)

    def test_verbatim_content_is_not_filled_with_more(self):
        self.assertNoLeak(
            "{% verbatim %}{{ instance.employee_user_id.password }}{% endverbatim %}"
        )

    # --- unbalanced text ---------------------------------------------------

    def test_stranded_block_end_does_not_raise(self):
        self.assertEqual(
            self.render(
                "before"
                "{% with h=instance.employee_user_id.password %}{{ h }}{% endwith %}"
                "{% endif %}{% else %}{% endfor %}{% elif %}"
                "after"
            ),
            "beforeafter",
        )

    def test_empty_body_renders_nothing(self):
        self.assertEqual(self.render(""), "")
        self.assertEqual(self.render(None), "")
