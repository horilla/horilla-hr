"""Clicking a section crumb that redirects (Employee goes to its dashboard) steps the trail back."""

from django.test import TestCase

from horilla_crumbs.tests.test_payroll_batch_steps import Walk

LIST = "/employee/employee-view/"
RECORD = "/employee/employee-view-update/9/"
DASHBOARD = "/employee/dashboard/"


class RedirectingCrumbTests(TestCase):
    def setUp(self):
        self.walk = Walk()
        self.walk.visit(LIST)
        self.walk.visit(RECORD, referer=LIST)

    def test_landing_on_the_redirect_target_drops_the_record(self):
        before = self.walk.visit(RECORD, referer=LIST)
        crumbs = self.walk.visit(DASHBOARD, referer=RECORD, query="breadcrumb_nav=true")
        self.assertNotIn(before[-1], crumbs)
        self.assertEqual(crumbs, ["Horilla", "employee"])

    def test_an_earlier_crumb_still_in_the_trail_is_walked_back_to(self):
        crumbs = self.walk.visit(LIST, referer=RECORD, query="breadcrumb_nav=true")
        self.assertEqual(crumbs, ["Horilla", "employee", "employee-view"])


class FragmentWithTheFlagTests(TestCase):
    """The Employees page loads its list as a fragment that repeats the page's query."""

    def test_the_list_fragment_does_not_become_a_crumb(self):
        walk = Walk()
        walk.visit(LIST)
        walk.visit(RECORD, referer=LIST)
        walk.visit(LIST, referer=RECORD, query="breadcrumb_nav=true")
        request = walk.factory.get(
            "/employee/employees-list/?breadcrumb_nav=true&referrer=%2Femployee%2Femployee-view%2F",
            HTTP_HX_REQUEST="true",
        )
        request.session = walk.session
        request.user = walk.user
        request.MENUS = []
        from horilla_crumbs.context_processors import breadcrumbs

        breadcrumbs(request)
        names = [crumb["name"] for crumb in walk.session["breadcrumbs"]]
        self.assertEqual(names, ["Horilla", "employee", "employee-view"])
