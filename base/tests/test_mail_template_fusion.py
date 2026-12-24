"""Mail text: dropped pieces must not fuse into a working placeholder.

``render_mail_text`` drops what is not a listed placeholder and reads the text
only once, so what is left around a dropped piece is never looked at again. These
tests use a real user with a real hash and the real renderer.
"""

import itertools

from django.contrib.auth.models import Permission
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from base.forms import MailTemplateForm
from base.mail_text import render_mail_text
from horilla.testkit import make_company, make_employee, make_user

HASH_PATH = "instance.employee_user_id.password"


class FusionBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Fusion Co")
        cls.user = make_user("fu_one")
        cls.user.set_password("a-very-secret-password-1")
        cls.user.save()
        cls.me = make_employee(
            company=cls.company, email="fu1@test.horilla", user=cls.user
        )
        cls.hash = cls.user.password
        assert cls.hash.startswith(("pbkdf2", "argon2", "bcrypt", "md5", "sha1"))

    def render(self, body):
        return render_mail_text(body, {"instance": self.me, "self": self.me})

    def assertNoHash(self, rendered, source):
        self.assertNotIn(self.hash, rendered, f"hash leaked via {source!r}")
        self.assertNotIn("pbkdf2", rendered, f"hash leaked via {source!r}")


class DocumentedPayloadTests(FusionBase):
    PAYLOADS = [
        "{{# x #}% firstof " + HASH_PATH + " %}",
        '{{% now "Y" %}% firstof ' + HASH_PATH + " %}",
        "{{# a #}{{ " + HASH_PATH + " }}",
        "{%{# a #}% with h=" + HASH_PATH + " %}{{ h }}{%{# a #}% endwith %}",
    ]

    def test_the_hash_is_never_rendered(self):
        for payload in self.PAYLOADS:
            with self.subTest(payload=payload):
                self.assertNoHash(self.render(payload), payload)

    def test_a_value_that_looks_like_a_placeholder_stays_text(self):
        # The text is read once: a value put into it is not read again.
        self.me.employee_first_name = "{{ " + HASH_PATH + " }}"
        rendered = self.render("Hi {{ instance.get_full_name }}")
        self.assertIn("{{ " + HASH_PATH + " }}", rendered)


class FuzzTests(FusionBase):
    """Every way of gluing the dangerous fragments together, not just the two
    shapes that were reported. The alphabet is small on purpose so that every
    sequence up to the length of the known payloads is tried, not a sample."""

    FRAGMENTS = [
        "{",
        "{# c #}",
        "{% now 'Y' %}",
        "% firstof ",
        HASH_PATH,
        "%}",
        "{{",
        "}}",
    ]
    MAX_LENGTH = 5

    def sequences(self):
        for length in range(1, self.MAX_LENGTH + 1):
            for parts in itertools.product(self.FRAGMENTS, repeat=length):
                yield "".join(parts)

    def test_the_known_payload_shapes_are_inside_the_search_space(self):
        # If the alphabet ever stops containing the reported shapes, this test
        # would pass for the wrong reason, so check that it still does.
        space = set(self.sequences())
        self.assertIn("{{# c #}% firstof " + HASH_PATH + "%}", space)
        self.assertIn("{{% now 'Y' %}% firstof " + HASH_PATH + "%}", space)

    def test_no_sequence_renders_the_hash(self):
        rendered_count = 0
        for body in self.sequences():
            self.assertNoHash(self.render(body), body)
            rendered_count += 1
        self.assertGreater(rendered_count, 20000)


class WiderWordsTests(FusionBase):
    def test_bank_and_salary_paths_are_dropped(self):
        for path in (
            "instance.employee_bank_details.account_number",
            "instance.employee_work_info.basic_salary",
            "instance.employee_bank_details",
            "instance.employee_user_id.password",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.render("{{ " + path + " }}"), "")

    def test_ordinary_templates_are_filled(self):
        body = (
            "Hello {{ instance.get_full_name }}, from {{ self.get_full_name }}"
            "{% if instance %} welcome{% endif %}"
        )
        name = self.me.get_full_name()
        self.assertEqual(self.render(body), f"Hello {name}, from {name} welcome")

    def test_text_that_merely_mentions_a_word_is_kept(self):
        body = "Please reset your password and check your bank details."
        self.assertEqual(self.render(body), body)

    def test_the_words_the_editor_offers_are_listed(self):
        from base.mail_text import unsupported_placeholders

        form = MailTemplateForm()
        employee, candidate = {"employee.Employee"}, {"recruitment.Candidate"}
        for words, models in (
            (form.get_employee_template_language(), employee),
            (form.get_template_language(), candidate),
        ):
            for word in words.values():
                with self.subTest(word=word):
                    self.assertEqual(
                        unsupported_placeholders(
                            "{{" + word + "}}", {"instance": models, "self": employee}
                        ),
                        set(),
                    )


class PreviewPermissionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Prev Co")
        cls.plain_user = make_user("pv_plain")
        cls.plain = make_employee(
            company=cls.company, email="pv1@test.horilla", user=cls.plain_user
        )
        cls.hr_user = make_user("pv_hr")
        cls.hr = make_employee(
            company=cls.company, email="pv2@test.horilla", user=cls.hr_user
        )
        cls.hr_user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="employee", codename="change_employee"
            )
        )
        cls.url = reverse("get-employee-mail-preview")

    def _post(self, user):
        self.client.force_login(user)
        return self.client.post(
            self.url + f"?emp_id={self.hr.pk}",
            {"body": "Hello {{ instance.get_full_name }} PREVIEWMARK"},
            follow=False,
        )

    def test_an_ordinary_employee_gets_no_preview(self):
        response = self._post(self.plain_user)
        self.assertNotIn(b"PREVIEWMARK", response.content)

    def test_someone_who_may_send_mail_still_gets_it(self):
        response = self._post(self.hr_user)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"PREVIEWMARK", response.content)


class SanityTests(SimpleTestCase):
    def test_empty_body_is_unchanged(self):
        self.assertEqual(render_mail_text("", {}), "")
        self.assertEqual(render_mail_text(None, {}), "")
