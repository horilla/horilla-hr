"""The period of a chart or a calendar comes from the request and has a limit."""

from datetime import date

from django.test import SimpleTestCase, override_settings
from django.urls import get_resolver, reverse

from horilla.tests.security.base import SecurityProofCase

LAST_DAYS = {"from_date": "9999-12-01", "to_date": "9999-12-31"}


def dashboard_routes():
    """The names of the figures of the three dashboards."""
    names = [name for name in get_resolver().reverse_dict if isinstance(name, str)]
    return sorted(
        name
        for name in names
        if name.startswith(
            ("project-dashboard-", "offboarding-dashboard-", "recruitment-dashboard-")
        )
        and get_resolver().reverse_dict.getlist(name)[0][0][0][1] == []
    )


class DashboardPeriodTests(SecurityProofCase):
    def test_every_figure_answers_for_the_last_month_of_the_calendar(self):
        browser = self.client_as("superuser")
        routes = dashboard_routes()
        self.assertGreater(len(routes), 20)
        for name in routes:
            with self.subTest(route=name):
                response = browser.get(reverse(name), LAST_DAYS)
                self.assertLess(response.status_code, 500)

    @override_settings(HORILLA_MAX_PERIOD_DAYS=90)
    def test_a_trend_has_a_limited_number_of_steps(self):
        browser = self.client_as("superuser")
        # (route, list with the steps, steps of May and June)
        for name, key, usual in (
            ("project-dashboard-timesheet", "labels", 61),
            ("offboarding-dashboard-join-exit", "months", 2),
            ("recruitment-dashboard-joinings", "buckets", 2),
        ):
            with self.subTest(route=name):
                wide = {"from_date": "2020-01-01", "to_date": "2026-06-30"}
                steps = browser.get(reverse(name), wide).json()[key]
                self.assertLessEqual(len(steps), 5)
                period = {"from_date": "2026-05-01", "to_date": "2026-06-30"}
                steps = browser.get(reverse(name), period).json()[key]
                self.assertEqual(len(steps), usual)


class WorkRecordPeriodTests(SecurityProofCase):
    def columns(self, start, end):
        response = self.client_as("superuser").get(
            reverse("work-records-change-month"),
            {"start_date": start, "end_date": end},
            **self.HTMX,
        )
        self.assertEqual(response.status_code, 200)
        return response.context["current_month_dates_list"]

    def test_the_calendar_shows_a_year_at_most(self):
        shown = self.columns("2020-01-01", "2026-06-30")
        self.assertEqual(len(shown), 367)
        self.assertEqual(shown[-1], date(2026, 6, 30))
        self.assertEqual(len(self.columns("2026-06-01", "2026-06-30")), 30)

    def test_the_last_month_of_the_calendar(self):
        self.columns("9999-12-01", "9999-12-31")
        response = self.client_as("superuser").get(
            reverse("work-record-export"),
            {"start_date": "9999-12-01", "end_date": "9999-12-31"},
        )
        self.assertLess(response.status_code, 500)


class ChartPeriodTests(SimpleTestCase):
    def test_the_period(self):
        from horilla.date_range import chart_period

        first, last = date(2026, 1, 1), date(2026, 12, 31)
        self.assertEqual(chart_period(first, last), (first, last))
        start, end = chart_period(date.min, date.max)
        self.assertEqual(end, date(9999, 11, 30))
        self.assertEqual((end - start).days, 3660)
        self.assertEqual(chart_period(date.min, date.min), (date.min, date.min))
