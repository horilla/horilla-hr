"""
The self-service Edit Profile page must settle after it loads.

Its tab script used to click the active tab link from inside the function that
the click handler calls, so the page reloaded itself in a loop for every
employee who opened it from My Profile.
"""

from django.test import TestCase
from django.urls import reverse

from horilla.testkit import make_company, make_employee, make_user


class EditProfilePageTests(TestCase):
    def setUp(self):
        company = make_company("Profile Co")
        user = make_user("self_editor")
        make_employee(company=company, email="self_editor@test.horilla", user=user)
        self.client.force_login(user)
        session = self.client.session
        session["selected_company"] = company.id
        session.save()

    def _script(self):
        response = self.client.get(reverse("edit-profile"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        return html[html.index("function activeEmpTab") :]

    def test_active_tab_function_does_not_click_a_tab_link(self):
        script = self._script()
        body = script[: script.index("activeEmpTab()")]
        self.assertNotIn(".click()", body)

    def test_only_tabs_that_exist_on_the_page_are_restored(self):
        body = self._script().split("}")[0]
        self.assertIn('["#personal", "#bank"]', body)
