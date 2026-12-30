"""The period of a chart or a calendar comes from the request and has a limit."""

from datetime import date

from django.db import connection
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import get_resolver, reverse
from rest_framework.test import APIClient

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


class StandardReportPeriodTests(SecurityProofCase):
    """The reports of the catalogue: a period that is too long is named as such."""

    def ask(self, name, start, end, **more):
        period = {"period_preset": "custom", "from_date": start, "to_date": end}
        return self.client_as("superuser").get(
            reverse(name, args=["attendance-summary"]), {**period, **more}, **self.HTMX
        )

    def test_a_period_above_the_limit_is_refused_with_its_length(self):
        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            response = self.ask("standard-report-preview", "2020-01-01", "2026-06-30")
            self.assertContains(response, "90 days")
            response = self.ask("standard-report-export", "2020-01-01", "2026-06-30")
            self.assertContains(response, "90 days", status_code=400)
            response = self.ask("standard-report-preview", "2026-05-01", "2026-06-30")
            self.assertNotContains(response, "90 days")

    def test_the_figures_stay_within_the_limit(self):
        from report.engine import filters_from_dict

        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            raw = {"from_date": "2020-01-01", "to_date": "2026-06-30"}
            kept = filters_from_dict(raw)
            self.assertEqual(kept.to_date, date(2026, 6, 30))
            self.assertEqual((kept.to_date - kept.from_date).days, 90)
            response = self.ask("standard-report-data", "2020-01-01", "2026-06-30")
            self.assertEqual(
                response.json()["period"]["from_date"], kept.from_date.isoformat()
            )

    def test_all_time_is_not_cut(self):
        from report.engine import ALL_TIME_FROM, filters_from_dict

        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            whole = filters_from_dict({"period_preset": "all_time"})
            self.assertEqual(whole.from_date, ALL_TIME_FROM)
            stored = {
                "period_preset": "all_time",
                "from_date": whole.from_date.isoformat(),
                "to_date": whole.to_date.isoformat(),
            }
            self.assertEqual(filters_from_dict(stored).from_date, ALL_TIME_FROM)
            # Saved on an earlier day: it keeps that day.
            kept = filters_from_dict({**stored, "to_date": "2026-03-31"})
            self.assertEqual(kept.from_date, ALL_TIME_FROM)
            self.assertEqual(kept.to_date, date(2026, 3, 31))

    def test_all_time_ends_today(self):
        from report.engine import ALL_TIME_FROM, filters_from_dict
        from report.personalization import filters_dict_from_request

        for end in ("2090-12-31", "9998-12-31", "9999-12-31"):
            with self.subTest(end=end):
                asked = {
                    "period_preset": "all_time",
                    "from_date": ALL_TIME_FROM.isoformat(),
                    "to_date": end,
                }
                request = RequestFactory().get("/", asked)
                for raw in (asked, filters_dict_from_request(request)):
                    found = filters_from_dict(raw)
                    self.assertEqual(found.from_date, ALL_TIME_FROM)
                    self.assertEqual(found.to_date, date.today())

    def test_the_first_and_the_last_year_of_the_calendar(self):
        for start, end in (
            ("0001-01-01", "0001-01-31"),
            ("9999-12-01", "9999-12-31"),
        ):
            for compare in ("none", "prior_period", "prior_year"):
                with self.subTest(start=start, compare=compare):
                    for name in ("data", "kpis", "preview", "export"):
                        response = self.ask(
                            f"standard-report-{name}",
                            start,
                            end,
                            compare_preset=compare,
                        )
                        self.assertLess(response.status_code, 500, name)


class LeavePeriodTests(SecurityProofCase):
    """A leave of several years is counted; one above the limit is named as too long."""

    MESSAGE = "at most 90 days long"

    def setUp(self):
        from leave.models import AvailableLeave, LeaveType

        self.kind = LeaveType.objects.create(
            name="Long leave", limit_leave=False, total_days=999, exclude_holiday="no"
        )
        AvailableLeave.objects.create(
            employee_id=self.employee, leave_type_id=self.kind, available_days=999
        )

    def count(self, start, end):
        return self.client_as("employee").get(
            reverse("employee-available-leave-count"),
            {
                "leave_type_id": self.kind.pk,
                "employee_id": self.employee.pk,
                "start_date": start,
                "end_date": end,
            },
            **self.HTMX,
        )

    def test_two_years_cost_no_more_queries_than_a_month(self):
        self.count("2027-01-01", "2027-01-31")
        with CaptureQueriesContext(connection) as month:
            self.count("2027-01-01", "2027-01-31")
        with CaptureQueriesContext(connection) as years:
            response = self.count("2027-01-01", "2028-12-31")
        self.assertEqual(response.context["effective_requested_days"], 731)
        self.assertLessEqual(len(years), len(month) + 2)

    def test_the_holidays_are_those_of_each_day(self):
        from base.methods import get_date_range, is_holiday
        from base.models import Holidays

        for name, start, end, recurring in (
            ("New Year", "2020-01-01", "2020-01-01", True),
            ("Festival", "2027-01-05", "2027-01-07", False),
            ("Same day", "2027-01-06", "2027-01-06", False),
            ("Open end", "2027-01-20", None, False),
            ("Other year", "2026-01-10", "2026-01-10", False),
        ):
            Holidays.objects.create(
                name=name, start_date=start, end_date=end, recurring=recurring
            )
        own = Holidays.objects.create(
            name="Own", start_date="2027-01-12", end_date="2027-01-12", is_specific=True
        )
        other = Holidays.objects.create(
            name="Theirs",
            start_date="2027-01-13",
            end_date="2027-01-13",
            is_specific=True,
        )
        own.employees.add(self.employee, self.colleague)
        other.employees.add(self.colleague)
        names = []
        for day in get_date_range(date(2027, 1, 1), date(2028, 1, 31)):
            found = is_holiday(day, self.employee)
            if found and found.name not in names:
                names.append(found.name)
        response = self.count("2027-01-01", "2028-01-31")
        self.assertEqual(response.context["holiday_names"], names)
        self.assertIn("Own", names)
        self.assertNotIn("Theirs", names)

    def test_a_longer_leave_is_named_as_such_on_the_form(self):
        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            self.assertContains(self.count("2027-01-01", "2028-06-30"), self.MESSAGE)
            self.assertNotContains(self.count("2027-01-01", "2027-03-31"), self.MESSAGE)

    def test_the_request_itself_has_the_same_limit(self):
        from leave.models import LeaveRequest

        browser = APIClient()
        browser.force_authenticate(self.employee.employee_user_id)
        data = {
            "leave_type_id": self.kind.pk,
            "start_date": "2027-01-01",
            "description": "Synthetic",
        }
        address = "/api/v1/leave/forecast/"
        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            for end, right in (("2027-04-30", False), ("2027-03-31", True)):
                with self.subTest(end=end):
                    asked = browser.get(address, {**data, "end_date": end})
                    self.assertEqual(asked.status_code, 200 if right else 400)
                    sent = browser.post(
                        "/api/v1/leave/user-request/", {**data, "end_date": end}
                    )
                    self.assertEqual(sent.status_code < 300, right, sent.content)
                    if not right:
                        self.assertIn(self.MESSAGE, str(asked.json()))
                        self.assertIn(self.MESSAGE, str(sent.json()))
                        self.assertFalse(LeaveRequest.objects.exists())

    def test_the_chart_of_leaves_has_a_limited_number_of_steps(self):
        browser = self.client_as("superuser")

        def labels(start, end):
            period = {"from_date": start, "to_date": end, "bucket": "day"}
            response = browser.get(reverse("leave-over-period"), period)
            self.assertEqual(response.status_code, 200)
            return response.json()["labels"]

        with override_settings(HORILLA_MAX_PERIOD_DAYS=90):
            steps = labels("2020-01-01", "2026-06-30")
            self.assertEqual((len(steps), steps[-1]), (91, "30-06-2026"))
            self.assertEqual(len(labels("2026-05-01", "2026-06-30")), 61)
        # Turned round: the current week, as without a period.
        self.assertEqual(len(labels("2026-06-30", "2026-05-01")), 6)
        self.assertGreater(len(labels("9999-12-01", "9999-12-31")), 0)
