from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, TestCase

from base.templatetags.basefilters import collapse_breadcrumbs


def _trail(count):
    return [
        {"name": f"Step {n}", "url": f"/step-{n}/", "clickable": True, "found": True}
        for n in range(1, count + 1)
    ]


class CollapseBreadcrumbsTests(SimpleTestCase):
    def test_a_short_trail_is_left_whole(self):
        groups = collapse_breadcrumbs(_trail(4))
        self.assertFalse(groups["collapsed"])
        self.assertEqual(len(groups["all"]), 4)

    def test_a_long_trail_keeps_the_first_and_last_two_and_folds_the_rest(self):
        groups = collapse_breadcrumbs(_trail(6))
        self.assertTrue(groups["collapsed"])
        self.assertEqual(groups["first"]["name"], "Step 1")
        self.assertEqual(
            [c["name"] for c in groups["hidden"]], ["Step 2", "Step 3", "Step 4"]
        )
        self.assertEqual([c["name"] for c in groups["tail"]], ["Step 5", "Step 6"])


class BreadcrumbTemplateTests(TestCase):
    # TestCase, not Simple: the template loader reads templates from the database too.
    def _render(self, count):
        request = RequestFactory().get("/step-6/")
        return render_to_string(
            "base/navbar_components/breadcrumbs_view.html",
            {"breadcrumbs": _trail(count), "request": request},
        )

    def test_a_long_trail_shows_a_plus_chip_with_the_hidden_steps_in_it(self):
        html = self._render(6)
        self.assertIn(">+3<", html)
        # Every crumb link is a crumb click, so the trail steps back to it.
        self.assertIn('href="/step-2/?breadcrumb_nav=true"', html)  # in the list
        self.assertIn(
            'href="/step-6/?breadcrumb_nav=true"', html
        )  # the current page, still on the trail

    def test_a_short_trail_has_no_chip(self):
        self.assertNotIn('crumb-more">', self._render(3))


class ReadableCrumbNameTests(SimpleTestCase):
    def test_a_raw_url_word_reads_as_title_case_words(self):
        from base.templatetags.basefilters import readable_crumb_name

        self.assertEqual(
            readable_crumb_name("face-detection-settings"), "Face Detection Settings"
        )
        self.assertEqual(readable_crumb_name("grace_time_view"), "Grace Time View")

    def test_a_proper_name_is_left_alone(self):
        from base.templatetags.basefilters import readable_crumb_name

        for name in (
            "Face Detection",
            "Horilla",
            "IP Restriction",
            "Loans, Advances & Fines",
            "Emily-Rose Carter",
            "",
        ):
            self.assertEqual(readable_crumb_name(name), name)

    def test_the_trail_shows_readable_names_and_drops_repeats(self):
        from base.templatetags.basefilters import unique_breadcrumbs

        trail = [
            {"name": "Attendance", "url": "/a/"},
            {"name": "face-registrations", "url": "/a/face-registrations/"},
            {"name": "Face Registrations", "url": "/a/again/"},
        ]
        self.assertEqual(
            [c["name"] for c in unique_breadcrumbs(trail)],
            ["Attendance", "Face Registrations"],
        )
