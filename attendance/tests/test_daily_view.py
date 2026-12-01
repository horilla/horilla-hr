"""The Day-wise view of the monthly summary: a column per date in the filter, a status in each cell."""

import datetime
import re
from datetime import time

from django.test import TestCase
from django.urls import reverse

from attendance.models import Attendance
from attendance.views.summary import DAILY_VIEW_MAX_DAYS, daily_cell
from horilla.testkit import make_company, make_employee, make_user

DAY = datetime.date(2026, 9, 2)  # a Wednesday


def previous_month_bounds(today):
    """First and last day of the month before `today`'s, as ISO strings."""
    last = today.replace(day=1) - datetime.timedelta(days=1)
    return last.replace(day=1).isoformat(), last.isoformat()


class DailyViewMixin:
    """Shared setUp and helpers; the test classes below mix it in so each test runs once."""

    def setUp(self):
        from base.models import EmployeeShift

        company = make_company("Daily View Co")
        # The summary lists employees with a shift (and anyone who attended).
        shift = EmployeeShift.objects.create(employee_shift="Day")
        self.employee = make_employee(
            company=company, email="daily@test.horilla", shift=shift
        )
        user = make_user("daily-admin", is_superuser=True)
        make_employee(company=company, email="daily-admin@test.horilla", user=user)
        self.client.force_login(user)
        session = self.client.session
        session["selected_company"] = "all"
        session.save()

    def get(self, start, end, **extra):
        params = {
            "view": "daily",
            "from_date": start.isoformat(),
            "to_date": end.isoformat(),
            **extra,
        }
        return self.client.get(
            reverse("attendance-monthly-summary-table"), params, HTTP_HX_REQUEST="true"
        )

    def punch(
        self, day=DAY, clock_in=time(9, 0), clock_out=time(18, 0), worked="09:00"
    ):
        return Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=day,
            attendance_clock_in_date=day,
            attendance_clock_in=clock_in,
            attendance_clock_out_date=day,
            attendance_clock_out=clock_out,
            attendance_worked_hour=worked,
            minimum_hour="08:00",
            attendance_validated=True,
        )


class DailyViewTests(DailyViewMixin, TestCase):
    def test_one_column_per_date_in_the_range(self):
        response = self.get(DAY, DAY + datetime.timedelta(days=4))
        self.assertEqual(response.context["days"][0]["date"], DAY)
        self.assertEqual(len(response.context["days"]), 5)
        self.assertContains(response, 'class="dv-day', count=5)
        for extra_days in (2, 9):  # the range follows the filter, short or long
            with self.subTest(extra_days=extra_days):
                other = self.get(DAY, DAY + datetime.timedelta(days=extra_days))
                self.assertEqual(len(other.context["days"]), extra_days + 1)

    def test_each_cell_shows_the_days_status(self):
        self.punch()
        response = self.get(DAY, DAY + datetime.timedelta(days=1))
        row = [
            r for r in response.context["rows"] if r["employee"].pk == self.employee.pk
        ][0]
        first, second = row["cells"]
        self.assertEqual((first["status"], first["code"]), ("present", "P"))
        self.assertContains(response, "dv-present")
        self.assertIn("Present", first["title"])

    def test_past_days_without_attendance_are_absent_and_future_days_are_upcoming(self):
        today = datetime.date.today()
        response = self.get(
            today - datetime.timedelta(days=30), today + datetime.timedelta(days=3)
        )
        row = [
            r for r in response.context["rows"] if r["employee"].pk == self.employee.pk
        ][0]
        statuses = [c["status"] for c in row["cells"]]
        self.assertIn("absent", statuses)
        self.assertEqual(statuses[-1], "future")
        self.assertEqual(row["cells"][-1]["code"], "")

    def test_a_leave_day_shows_its_code(self):
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Daily Paid", payment="paid")
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=DAY,
                    end_date=DAY,
                    start_date_breakdown="full_day",
                    end_date_breakdown="full_day",
                    requested_days=1,
                    description="Test",
                    status="approved",
                )
            ]
        )
        response = self.get(DAY, DAY)
        row = [
            r for r in response.context["rows"] if r["employee"].pk == self.employee.pk
        ][0]
        self.assertEqual(row["cells"][0]["code"], "PL")

    def test_a_conflict_is_marked_on_the_cell(self):
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Daily Clash", payment="paid")
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=DAY,
                    end_date=DAY,
                    start_date_breakdown="full_day",
                    end_date_breakdown="full_day",
                    requested_days=1,
                    description="Test",
                    status="approved",
                )
            ]
        )
        self.punch()
        response = self.get(DAY, DAY)
        row = [
            r for r in response.context["rows"] if r["employee"].pk == self.employee.pk
        ][0]
        self.assertTrue(row["cells"][0]["conflict"])
        self.assertContains(response, "dv-dot--conflict")

    def test_a_range_that_is_too_long_asks_for_a_shorter_one(self):
        response = self.get(DAY, DAY + datetime.timedelta(days=DAILY_VIEW_MAX_DAYS))
        self.assertTrue(response.context["too_long"])
        self.assertContains(response, str(DAILY_VIEW_MAX_DAYS))
        self.assertNotContains(response, 'id="dvTable"')

    def test_a_submit_nothing_handled_is_sent_through_htmx_not_left_to_the_browser(
        self,
    ):
        """saveFilters.js clicks Apply on load; if htmx has not taken the form yet the browser would
        navigate and the page would reload in a loop."""
        html = self.client.get(reverse("attendance-monthly-summary")).content.decode()
        self.assertIn("window.addEventListener('submit', function (e) {", html)
        self.assertIn(
            "e.target.id !== 'summary-filter-form' || e.defaultPrevented", html
        )
        self.assertIn("e.preventDefault();", html)
        self.assertIn("htmx.ajax('GET'", html)

    def test_clearing_a_filter_also_clears_what_is_remembered_for_the_next_load(self):
        """saveFilters.js restores the last applied filter on every load; clearing one (its chip, Clear
        All, the search box) must update that memory or the filter comes back after a reload.
        """
        html = self.client.get(reverse("attendance-monthly-summary")).content.decode()
        self.assertIn("function msSyncSavedFilters()", html)
        self.assertIn("localStorage.removeItem('savedFilters')", html)
        # Hooked to the places a filter is cleared, not to every table load (the first load runs
        # before the saved filter is put back).
        self.assertEqual(html.count("msSyncSavedFilters();"), 2)
        self.assertIn("setTimeout(msSyncSavedFilters, 700)", html)
        self.assertNotIn("htmx:afterSwap', msSyncSavedFilters", html)

    def test_a_page_opened_inside_the_app_forgets_the_old_filter(self):
        html = self.client.get(reverse("attendance-monthly-summary")).content.decode()
        self.assertIn("if (document.readyState === 'complete') {", html)
        self.assertIn("localStorage.removeItem('savedFilters')", html)

    def test_the_page_opens_on_the_view_last_used(self):
        from attendance.views.summary import SUMMARY_VIEW_COOKIE

        for view in ("daily", "summary", "list"):
            with self.subTest(view=view):
                self.client.cookies[SUMMARY_VIEW_COOKIE] = view
                html = self.client.get(
                    reverse("attendance-monthly-summary")
                ).content.decode()
                self.assertIn(f'id="ms-view" value="{view}"', html)
                self.assertIn(f'data-view="{view}"', html)
                self.assertRegex(
                    html, rf'data-view="{view}"[^>]*ms-view-btn oh-view-btn--active'
                )
                # The table's first request asks for that view, so it does not flash the list.
                self.assertIn(f"table/?view={view}", html)

    def test_the_view_is_the_address_then_the_remembered_one_then_the_list(self):
        from attendance.views.summary import SUMMARY_VIEW_COOKIE

        def opened_on(**query):
            html = self.client.get(
                reverse("attendance-monthly-summary"), query
            ).content.decode()
            return re.search(r'id="ms-view" value="(\w+)"', html).group(1)

        self.assertEqual(opened_on(), "list")  # nothing chosen, nothing remembered
        self.assertEqual(opened_on(view="nonsense"), "list")
        self.client.cookies[SUMMARY_VIEW_COOKIE] = "daily"
        self.assertEqual(opened_on(view="summary"), "summary")  # the address wins
        self.client.cookies[SUMMARY_VIEW_COOKIE] = "nonsense"
        self.assertEqual(opened_on(), "list")


class DailyCellTests(TestCase):
    def test_no_cell_is_blank(self):
        self.assertEqual(daily_cell(None)["status"], "none")

    def test_a_split_day_shows_both_halves(self):
        cell = {
            "date": DAY,
            "status": "split",
            "halves": ("P", "PL"),
            "split_style": "--h1:#86efac;--h2:#93c5fd",
            "split_label": "Half Present + Half Paid Leave",
            "detail": "",
            "is_conflict": False,
        }
        out = daily_cell(cell)
        self.assertEqual(out["code"], "P/PL")
        self.assertEqual(
            out["style"], "--h1:#86efac;--h2:#93c5fd"
        )  # the colours the calendar uses

    def test_a_half_leave_ahead_shows_leave_and_upcoming(self):
        cell = {
            "date": DAY,
            "status": "paid_leave",
            "future_part": (0.5, 0.0, "first", "Casual"),
            "split_style": "--h1:#93c5fd;--h2:#f1f5f9",
            "detail": "Casual",
            "is_conflict": False,
        }
        out = daily_cell(cell)
        self.assertEqual(out["code"], "PL/–")
        self.assertTrue(out["ahead"])


class DailyClickTests(DailyViewMixin, TestCase):
    """A day cell opens only the regularise popover for that employee; the name opens the calendar."""

    def test_a_day_cell_carries_what_the_popover_needs_and_the_name_opens_the_calendar(
        self,
    ):
        response = self.get(DAY, DAY + datetime.timedelta(days=1))
        html = response.content.decode()
        self.assertEqual(
            html.count("data-day-popover="), 2 * len(response.context["rows"])
        )
        # This employee's cells, whichever row the page lists them on.
        cells = re.findall(
            rf'<td class="dv-cell[^>]*data-day-popover[^>]*data-employee="{self.employee.pk}"[^>]*>',
            html,
        )
        self.assertEqual(len(cells), 2)
        cell = cells[0]
        self.assertIn(f'data-date="{DAY.isoformat()}"', cell)
        self.assertIn(f'data-from="{DAY.isoformat()}"', cell)
        # No calendar link on a day cell: the popover is all it opens.
        self.assertNotIn("data-calendar-url", cell)
        name_cell = re.search(
            rf'<td class="dv-emp"\s+data-calendar-url="[^"]*employee_id={self.employee.pk}&[^"]*">',
            html,
        )
        self.assertIsNotNone(
            name_cell, "the name does not open this employee's calendar"
        )
        self.assertNotIn("data-day-popover", name_cell.group(0))

    def test_the_table_carries_the_popover_urls(self):
        html = self.get(DAY, DAY).content.decode()
        self.assertIn("data-resolve-url=", html)
        self.assertIn("data-bulk-resolve-url=", html)

    def test_a_conflict_cell_names_its_conflict_for_the_popover_theme(self):
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Pop Clash", payment="paid")
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=DAY,
                    end_date=DAY,
                    start_date_breakdown="full_day",
                    end_date_breakdown="full_day",
                    requested_days=1,
                    description="Test",
                    status="approved",
                )
            ]
        )
        self.punch()
        html = self.get(DAY, DAY).content.decode()
        self.assertIn('data-conflict-type="paid_leave"', html)

    def test_the_host_opens_the_popover_alone_and_refreshes_the_page_after_saving(self):
        from django.template.loader import render_to_string

        host = render_to_string("attendance/monthly_summary/_calendar_modal_host.html")
        self.assertIn("window.msOpenDayPopover = function (cell)", host)
        self.assertIn("[data-day-popover]", host)
        self.assertEqual(host.count("_standaloneDone();"), 3)
        self.assertIn("attendance-calendar-saved", host)

    def test_the_grid_reloads_after_a_day_is_regularised(self):
        response = self.get(DAY, DAY)
        self.assertContains(response, "attendance-calendar-saved")
        self.assertContains(response, 'data-page="1"')


class DashboardTests(DailyViewMixin, TestCase):
    """The Summary view: attendance mix, findings and the period's figures; the list no longer carries the cards."""

    def get_summary(self, start=DAY, end=DAY + datetime.timedelta(days=6), **extra):
        params = {
            "view": "summary",
            "from_date": start.isoformat(),
            "to_date": end.isoformat(),
            **extra,
        }
        return self.client.get(
            reverse("attendance-monthly-summary-table"), params, HTTP_HX_REQUEST="true"
        )

    def test_the_summary_view_renders_the_dashboard(self):
        response = self.get_summary()
        self.assertContains(response, "Attendance Mix")
        self.assertContains(response, '<div class="dbx-kpi">', count=7)
        self.assertContains(
            response, '<div class="dbx-kpi dbx-kpi--tip"', count=1
        )  # Absent: its breakdown is a tooltip
        self.assertContains(response, '<div class="dbx-kpi dbx-kpi--alert">', count=1)
        for label in (
            "Employees",
            "Working Days",
            "Present",
            "Absent / Short Hours",
            "Paid Leave",
            "Unpaid Leave",
            "Week Off",
            "Holidays",
            "Conflicts",
        ):
            self.assertContains(response, label)
        self.assertNotContains(response, 'id="dvTable"')
        self.assertNotContains(response, "ms-summary-row")

    def test_the_mix_adds_up_and_the_donut_has_a_slice_for_each_part(self):
        self.punch()
        context = self.get_summary().context
        mix = {item["key"]: item for item in context["mix"]}
        totals = context["totals"]
        self.assertEqual(mix["present"]["value"], totals["total_present"])
        self.assertEqual(mix["absent"]["value"], totals["total_absent"])
        self.assertEqual(
            context["scheduled"], sum(item["value"] for item in context["mix"])
        )
        self.assertLessEqual(sum(item["percent"] for item in context["mix"]), 101)
        self.assertEqual(context["worked_percent"], mix["present"]["percent"])
        self.assertEqual(context["period"], "02 Sep 2026 \u2013 08 Sep 2026")

    def test_a_holiday_made_by_regularisation_is_not_called_company_wide(self):
        from attendance.models import AttendanceConflictResolution

        AttendanceConflictResolution.objects.create(
            employee_id=self.employee,
            date=DAY,
            resolution="holiday",
        )
        response = self.get_summary(DAY, DAY, search=self.employee.get_full_name())
        self.assertEqual(response.context["totals"]["regularised_holiday"], 1)
        self.assertContains(response, "1 Set By Regularisation")
        self.assertNotContains(response, "Company-Wide")

    def test_the_period_is_named_by_the_filtered_dates_not_the_month(self):
        for start, end, name in (
            (
                datetime.date(2026, 9, 5),
                datetime.date(2026, 9, 12),
                "05 Sep 2026 \u2013 12 Sep 2026",
            ),
            (
                datetime.date(2026, 9, 20),
                datetime.date(2026, 10, 10),
                "20 Sep 2026 \u2013 10 Oct 2026",
            ),
        ):
            with self.subTest(start=start, end=end):
                self.assertEqual(self.get_summary(start, end).context["period"], name)

    def test_with_nothing_scheduled_the_donut_shows_a_dash_not_a_percentage(self):
        response = self.get_summary(employee_id=0)
        self.assertEqual(response.context["scheduled"], 0)
        self.assertContains(response, "&ndash;")

    def test_the_absent_figure_says_how_much_is_short_hours_and_how_much_is_missing_punches(
        self,
    ):
        today = datetime.date.today()
        context = self.get_summary(today - datetime.timedelta(days=14), today).context
        absent = context["totals"]["total_absent"]
        self.assertAlmostEqual(
            context["plain_absent"]
            + context["short_hours"]
            + context["missing_punches"],
            absent,
        )

    def test_days_still_to_come_are_upcoming_and_not_absent(self):
        today = datetime.date.today()
        context = self.get_summary(
            today + datetime.timedelta(days=1), today + datetime.timedelta(days=14)
        ).context
        self.assertGreater(context["upcoming_days"], 0)
        self.assertEqual(context["totals"]["total_absent"], 0)
        self.assertEqual(context["scheduled"], 0)

    def test_hours_that_fell_short_of_the_shift_are_counted_as_short_hours(self):
        self.punch(DAY, time(9, 0), time(11, 0), worked="02:00")
        context = self.get_summary(DAY, DAY).context
        self.assertGreaterEqual(context["short_hours"], 1)
        self.assertLessEqual(context["short_hours"], context["totals"]["total_absent"])

    def test_a_day_with_no_clock_out_is_a_missing_punch_not_short_hours(self):
        Attendance.objects.create(
            employee_id=self.employee,
            attendance_date=DAY,
            attendance_clock_in_date=DAY,
            attendance_clock_in=time(9, 0),
            attendance_worked_hour="00:00",
            minimum_hour="08:00",
            attendance_validated=True,
        )
        context = self.get_summary(DAY, DAY).context
        self.assertGreaterEqual(context["missing_punches"], 1)
        # The same day with a clock-out is short hours, not a missing punch.
        Attendance.objects.filter(employee_id=self.employee).delete()
        self.punch(DAY, time(9, 0), time(9, 30), worked="00:30")
        again = self.get_summary(DAY, DAY).context
        self.assertEqual(again["missing_punches"], 0)
        self.assertGreaterEqual(again["short_hours"], 1)

    def test_the_view_switch_reaches_every_view_through_the_same_request(self):
        for view, marker in (
            ("list", "ms-summary-row"),
            ("daily", 'id="dvTable"'),
            ("summary", "Attendance Mix"),
        ):
            with self.subTest(view=view):
                response = self.client.get(
                    reverse("attendance-monthly-summary-table"),
                    {
                        "view": view,
                        "from_date": DAY.isoformat(),
                        "to_date": DAY.isoformat(),
                    },
                    HTTP_HX_REQUEST="true",
                )
                self.assertContains(response, marker)
        with self.subTest(view="none given"):  # the list is the default
            response = self.client.get(
                reverse("attendance-monthly-summary-table"),
                {"from_date": DAY.isoformat(), "to_date": DAY.isoformat()},
                HTTP_HX_REQUEST="true",
            )
            self.assertContains(response, "ms-summary-row")
            self.assertNotContains(response, 'id="dvTable"')


class DailyChipTests(DailyViewMixin, TestCase):
    """A day is a white square with a rounded status chip in it."""

    def test_each_day_is_a_chip_in_a_plain_cell(self):
        self.punch()
        html = self.get(DAY, DAY).content.decode()
        self.assertIn('<td class="dv-cell"', html)
        self.assertIn('<span class="dv-chip dv-present"', html)
        self.assertNotIn('<td class="dv-cell dv-', html)


class WeekOffRuleTests(DailyViewMixin, TestCase):
    """A published manual roster row decides its day; otherwise the company's week-off days apply."""

    D = datetime.date
    COMPANY = {
        D(2026, 9, 5),
        D(2026, 9, 12),
        D(2026, 9, 19),
        D(2026, 9, 26),
    }  # four Saturdays
    START, END = D(2026, 9, 1), D(2026, 9, 30)

    def off(self):
        from unittest.mock import patch

        from base.models import Roster

        with patch(
            "base.methods.get_company_leave_dates", return_value=sorted(self.COMPANY)
        ):
            return Roster.off_sets(self.employee, self.START, self.END)[1]

    def row(self, day, published=True, shift=None, **extra):
        from base.models import EmployeeShift, Roster

        if shift is None and not extra.get("is_off"):
            shift = EmployeeShift.objects.get_or_create(employee_shift="Rule Shift")[0]
        return Roster.objects.create(
            employee=self.employee,
            date=day,
            shift=shift,
            is_published=published,
            **extra,
        )

    def test_with_no_roster_the_companys_days_apply(self):
        self.assertEqual(self.off(), self.COMPANY)

    def test_a_published_off_row_is_a_week_off(self):
        self.row(self.D(2026, 9, 14), is_off=True)
        self.assertEqual(self.off(), self.COMPANY | {self.D(2026, 9, 14)})

    def test_a_working_row_on_a_company_day_makes_it_a_working_day(self):
        self.row(self.D(2026, 9, 12))
        self.assertEqual(self.off(), self.COMPANY - {self.D(2026, 9, 12)})

    def test_a_draft_row_is_ignored(self):
        self.row(self.D(2026, 9, 12), published=False)
        self.row(self.D(2026, 9, 14), published=False, is_off=True)
        self.assertEqual(self.off(), self.COMPANY)

    def test_a_request_row_does_not_override_a_company_day(self):
        self.row(self.D(2026, 9, 12), source="request")
        self.assertEqual(self.off(), self.COMPANY)

    def test_roster_entries_outside_the_viewed_range_are_ignored(self):
        self.row(self.D(2026, 8, 12), is_off=True)
        self.row(self.D(2026, 10, 3))
        self.assertEqual(self.off(), self.COMPANY)


class WeekOffAgreementTests(DailyViewMixin, TestCase):
    """The grid, the calendar, the table and the regularise popover decide a week off the same way."""

    FROM, TO = datetime.date(2026, 9, 1), datetime.date(2026, 9, 30)

    def setUp(self):
        super().setUp()
        from base.models import Department

        self.department = Department.objects.create(department="Roster Agreement")

    def roster(self, day, is_off):
        from base.models import EmployeeShift, Roster

        shift = (
            None
            if is_off
            else EmployeeShift.objects.get_or_create(employee_shift="Agreement Shift")[
                0
            ]
        )
        Roster.objects.create(
            employee=self.employee,
            date=day,
            department=self.department,
            is_off=is_off,
            shift=shift,
            is_published=True,
        )

    def assign_roster(self):
        # Rostered 10th to 20th, with only the 14th off.
        for d in range(10, 21):
            self.roster(datetime.date(2026, 9, d), is_off=(d == 14))

    def patched(self):
        """The company's week-off days patched where the resolver reads them."""
        from unittest.mock import patch

        saturdays = [datetime.date(2026, 9, d) for d in (5, 12, 19, 26)]
        return patch("base.methods.get_company_leave_dates", return_value=saturdays)

    def panel(self, day):
        with self.patched():
            return self.client.get(
                reverse("attendance-monthly-summary-conflict-resolve"),
                {
                    "employee_id": self.employee.pk,
                    "date": day.isoformat(),
                    "from_date": self.FROM.isoformat(),
                    "to_date": self.TO.isoformat(),
                },
                HTTP_HX_REQUEST="true",
            )

    def cell(self, day):
        from attendance.views.summary import _build_calendar_context

        with self.patched():
            context = _build_calendar_context(self.employee, self.FROM, self.TO)
        return [
            c
            for m in context["months"]
            for w in m["weeks"]
            for c in w
            if c and c.get("date") == day
        ][0]

    def week_offs_in_table(self):
        from attendance.views.summary import build_monthly_summary
        from employee.models import Employee

        with self.patched():
            rows, _t, _x = build_monthly_summary(
                self.FROM, self.TO, Employee.objects.filter(pk=self.employee.pk)
            )
        return rows[0]["week_off"]

    def test_without_a_roster_the_company_days_are_week_offs_everywhere(self):
        self.assertEqual(
            self.panel(datetime.date(2026, 9, 12)).context["conflict_type"], "week_off"
        )
        self.assertEqual(self.cell(datetime.date(2026, 9, 12))["status"], "week_off")
        self.assertEqual(self.week_offs_in_table(), 4)

    def test_inside_the_roster_a_company_saturday_is_a_working_day_in_every_view(self):
        self.assign_roster()
        day = datetime.date(2026, 9, 12)
        self.assertNotEqual(self.cell(day)["status"], "week_off")
        self.assertEqual(self.panel(day).context["conflict_type"], "")

    def test_the_roster_day_off_is_a_week_off_in_every_view(self):
        self.assign_roster()
        day = datetime.date(2026, 9, 14)
        self.assertEqual(self.cell(day)["status"], "week_off")
        self.assertEqual(self.panel(day).context["conflict_type"], "week_off")

    def test_before_and_after_the_roster_the_company_days_apply_in_every_view(self):
        self.assign_roster()
        for day in (datetime.date(2026, 9, 5), datetime.date(2026, 9, 26)):
            with self.subTest(day=day):
                self.assertEqual(self.cell(day)["status"], "week_off")
                self.assertEqual(self.panel(day).context["conflict_type"], "week_off")

    def test_the_table_counts_the_same_week_offs(self):
        self.assign_roster()
        # The 5th (before), the 14th (the roster's), the 26th (after).
        self.assertEqual(self.week_offs_in_table(), 3)

    def test_the_calendar_keeps_each_date_under_its_weekday_after_a_week_specific_company_leave(
        self,
    ):
        from attendance.views.summary import _build_calendar_context
        from base.models import CompanyLeaves

        CompanyLeaves.objects.create(based_on_week="1", based_on_week_day="5")
        first, last = datetime.date(2026, 11, 1), datetime.date(2026, 11, 30)
        context = _build_calendar_context(self.employee, first, last)
        columns = {
            c["date"]: column
            for m in context["months"]
            for w in m["weeks"]
            for column, c in enumerate(w)
            if c and c.get("date")
        }
        self.assertEqual(columns[first], 6)
        self.assertEqual(columns[datetime.date(2026, 11, 2)], 0)


class DailyWorkStatusDeprecationTests(DailyViewMixin, TestCase):
    """The old Daily Work Status page is off the menu and sends people to the Day-wise view."""

    def test_the_old_address_opens_the_day_wise_view(self):
        response = self.client.get(reverse("work-records"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"], reverse("attendance-monthly-summary") + "?view=daily"
        )
        # Following it lands on the Day-wise view.
        followed = self.client.get(reverse("work-records"), follow=True)
        self.assertContains(followed, 'id="ms-view" value="daily"')


class DefaultRangeTests(DailyViewMixin, TestCase):
    """Actions > Default Date Range: the range the summary opens on."""

    def test_modes_give_the_month_the_previous_month_and_the_pay_period(self):
        from attendance.methods.default_range import range_for
        from payroll.models.payroll_batch import PayPeriodSettings

        today = datetime.date(2026, 10, 28)
        company = self.employee.employee_work_info.company_id
        self.assertEqual(
            range_for("month", today),
            (datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)),
        )
        self.assertEqual(
            range_for("previous_month", today),
            (datetime.date(2026, 9, 1), datetime.date(2026, 9, 30)),
        )
        self.assertEqual(
            range_for("previous_month", datetime.date(2026, 1, 15)),
            (datetime.date(2025, 12, 1), datetime.date(2025, 12, 31)),
        )
        PayPeriodSettings.objects.create(company_id=company, cycle_start_day=26)
        self.assertEqual(
            range_for("pay_period", today, company),
            (datetime.date(2026, 10, 26), datetime.date(2026, 11, 25)),
        )
        self.assertEqual(
            range_for("pay_period", datetime.date(2026, 10, 10), company),
            (datetime.date(2026, 9, 26), datetime.date(2026, 10, 25)),
        )

    def test_saving_a_mode_sets_the_cookie_and_the_page_opens_on_it(self):
        response = self.client.post(
            reverse("attendance-monthly-summary-default-range"),
            {"mode": "previous_month"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.cookies["ms_range"].value, "previous_month")
        before = datetime.date.today()
        page = self.client.get(reverse("attendance-monthly-summary"))
        after = datetime.date.today()
        self.assertIn(
            (page.context["from_date"], page.context["to_date"]),
            {previous_month_bounds(day) for day in (before, after)},
        )
        self.assertContains(page, "Default Date Range")

    def test_an_unknown_mode_is_refused(self):
        response = self.client.post(
            reverse("attendance-monthly-summary-default-range"), {"mode": "nope"}
        )
        self.assertEqual(response.status_code, 400)

    def test_the_table_falls_back_to_the_chosen_range(self):
        self.client.cookies["ms_range"] = "previous_month"
        before = datetime.date.today()
        response = self.client.get(
            reverse("attendance-monthly-summary-table"),
            {"view": "summary"},
            HTTP_HX_REQUEST="true",
        )
        after = datetime.date.today()
        # The expected month is read on both sides of the request, so a run that
        # straddles midnight on the last day of a month cannot fail.
        body = response.content.decode()
        self.assertTrue(
            any(
                f"{datetime.date.fromisoformat(first):%d %b %Y}" in body
                for first, _last in {
                    previous_month_bounds(day) for day in (before, after)
                }
            )
        )

    def test_a_month_cycle_runs_a_full_month_from_the_chosen_day(self):
        from attendance.methods.default_range import range_for

        day = datetime.date
        self.assertEqual(
            range_for("custom", day(2026, 10, 28), start_day=15),
            (day(2026, 10, 15), day(2026, 11, 14)),
        )
        self.assertEqual(
            range_for("custom", day(2026, 10, 10), start_day=15),
            (day(2026, 9, 15), day(2026, 10, 14)),
        )
        self.assertEqual(
            range_for("custom", day(2026, 2, 10), start_day=31),
            (day(2026, 1, 31), day(2026, 2, 27)),
        )

    def test_a_start_day_is_saved_and_used(self):
        response = self.client.post(
            reverse("attendance-monthly-summary-default-range"),
            {"mode": "custom", "start_day": "15"},
        )
        start, end = response.json()["from_date"], response.json()["to_date"]
        self.assertEqual(start[-2:], "15")
        self.assertEqual(
            (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days
            + 1
            in range(28, 32),
            True,
        )
        page = self.client.get(reverse("attendance-monthly-summary"))
        self.assertEqual(
            (page.context["from_date"], page.context["to_date"]), (start, end)
        )
        self.assertEqual(page.context["start_day"], 15)

    def test_a_start_day_must_be_a_day_of_the_month(self):
        url = reverse("attendance-monthly-summary-default-range")
        self.assertEqual(
            self.client.post(url, {"mode": "custom", "start_day": "0"}).status_code, 400
        )
        self.assertEqual(
            self.client.post(url, {"mode": "custom", "start_day": "32"}).status_code,
            400,
        )
        self.assertEqual(self.client.post(url, {"mode": "custom"}).status_code, 400)


class SplitDayTimesTests(DailyViewMixin, TestCase):
    """A split day shows its clock times on hover, as a present day does."""

    def test_a_worked_split_day_shows_its_clock_times(self):
        """A morning on leave and the afternoon worked: half leave, half present."""
        from leave.models import LeaveRequest, LeaveType

        leave_type = LeaveType.objects.create(name="Split Paid", payment="paid")
        LeaveRequest.objects.bulk_create(
            [
                LeaveRequest(
                    employee_id=self.employee,
                    leave_type_id=leave_type,
                    start_date=DAY,
                    end_date=DAY,
                    start_date_breakdown="first_half",
                    end_date_breakdown="first_half",
                    requested_days=0.5,
                    description="Test",
                    status="approved",
                )
            ]
        )
        self.punch(clock_in=time(13, 0), clock_out=time(18, 0), worked="05:00")
        response = self.get(DAY, DAY)
        cell = [
            r for r in response.context["rows"] if r["employee"].pk == self.employee.pk
        ][0]["cells"][0]
        self.assertEqual(cell["status"], "split")
        self.assertIn("13:00 – 18:00", cell["title"])
        calendar = self.client.get(
            reverse("attendance-monthly-summary-calendar"),
            {
                "employee_id": self.employee.pk,
                "from_date": DAY.isoformat(),
                "to_date": DAY.isoformat(),
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(calendar, "(13:00 – 18:00)")
        # Just the clock times: the hours are on the day itself.
        self.assertNotIn("8h00m", cell["title"])
        self.assertNotContains(calendar, "5h00m / 8h00m")

    def test_a_split_day_is_named_in_one_translatable_phrase(self):
        from unittest.mock import patch

        from attendance.views import summary

        def translate(message):
            return {"Half %(status)s": "%(status)s (half)"}.get(message, message)

        with patch.object(summary, "_", translate):
            label = summary.split_label("split:P+SH")
        present, short = (str(summary.SPLIT_HALVES[c][1]) for c in ("P", "SH"))
        self.assertEqual(label, f"{present} (half) + {short} (half)")
