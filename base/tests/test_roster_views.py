"""Tests for the roster grid and the cell form."""

import re
from datetime import date, time, timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from base.cbv.roster import roster_quick_date_ranges
from base.models import (
    EmployeeShift,
    EmployeeShiftDay,
    EmployeeShiftSchedule,
    Holidays,
    Roster,
)
from horilla.testkit import make_company, make_employee, make_user
from horilla_views.cbv_methods import get_quick_date_filters
from horilla_views.models import SavedFilter

HX = {"HTTP_HX_REQUEST": "true"}
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")


def next_monday():
    today = date.today()
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7) + timedelta(days=7)


def make_shift(name, days, start=time(9, 0), end=time(18, 0), minimum="08:00"):
    shift = EmployeeShift.objects.create(employee_shift=name)
    for day_name in days:
        day, _created = EmployeeShiftDay.objects.get_or_create(day=day_name)
        EmployeeShiftSchedule.objects.create(
            day=day,
            shift_id=shift,
            start_time=start,
            end_time=end,
            minimum_working_hour=minimum,
        )
    return shift


class RosterViewFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.company = make_company("Roster Views Co")
        cls.day_shift = make_shift("Day", WEEKDAYS)
        cls.weekend_shift = make_shift(
            "Weekend", ("saturday",), time(10, 0), time(14, 0), "04:00"
        )
        cls.user = make_user("planner", is_superuser=True)
        cls.planner = make_employee(
            company=cls.company, email="planner@test.horilla", user=cls.user
        )
        cls.alice = make_employee(
            company=cls.company,
            email="alice@test.horilla",
            first_name="Alice",
            shift=cls.day_shift,
        )
        cls.bob = make_employee(
            company=cls.company,
            email="bob@test.horilla",
            first_name="Bob",
            shift=cls.weekend_shift,
        )
        cls.monday = next_monday()

    def setUp(self):
        self.client.force_login(self.user)

    def grid(self, **params):
        params.setdefault("from_date", self.monday.isoformat())
        params.setdefault("to_date", (self.monday + timedelta(days=6)).isoformat())
        return self.client.get(reverse("roster-grid"), params, **HX)

    def cell(self, response, employee, day):
        for row in response.context["rows"]:
            if row["employee"].pk == employee.pk:
                return next(cell for cell in row["cells"] if cell["date"] == day)

    def post_cell(self, employee, day, **data):
        payload = {"employee": employee.pk, "date": day.isoformat(), "department": ""}
        payload.update(data)
        return self.client.post(reverse("roster-cell-update"), payload, **HX)


class GridTests(RosterViewFixture):
    def test_lists_employees_with_no_roster_rows(self):
        response = self.grid()
        listed = {row["employee"].pk for row in response.context["rows"]}
        self.assertIn(self.alice.pk, listed)
        self.assertIn(self.bob.pk, listed)
        self.assertEqual(Roster.objects.count(), 0)

    def test_empty_cell_shows_the_default_shift(self):
        cell = self.cell(self.grid(), self.alice, self.monday)
        self.assertIsNone(cell["row"])
        self.assertEqual(cell["day"].shift, self.day_shift)
        self.assertEqual(cell["day"].source, "default")

    def test_day_without_schedule_shows_as_off(self):
        saturday = self.monday + timedelta(days=5)
        cell = self.cell(self.grid(), self.alice, saturday)
        self.assertEqual(cell["day"].kind, "week_off")

    def test_holiday_shows_for_the_employee(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        cell = self.cell(self.grid(), self.alice, self.monday)
        self.assertEqual(cell["day"].kind, "holiday")
        self.assertIsNone(cell["row"])

    def test_working_row_on_a_holiday_is_a_plain_working_cell(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
        )
        cell = self.cell(self.grid(), self.alice, self.monday)
        self.assertEqual(cell["day"].kind, "working")
        self.assertEqual(cell["row"].shift, self.day_shift)

    def test_draft_rows_are_shown_to_the_planner(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
        )
        cell = self.cell(self.grid(), self.alice, self.monday)
        self.assertEqual(cell["row"].shift, self.weekend_shift)
        self.assertFalse(cell["row"].is_published)

    def test_past_cells_are_locked(self):
        yesterday = date.today() - timedelta(days=1)
        response = self.grid(
            from_date=yesterday.isoformat(), to_date=date.today().isoformat()
        )
        self.assertTrue(self.cell(response, self.alice, yesterday)["locked"])
        self.assertFalse(self.cell(response, self.alice, date.today())["locked"])

    def test_shift_search_matches_default_shift_when_no_rows(self):
        response = self.grid(search="Weekend", search_field="shift")
        listed = {row["employee"].pk for row in response.context["rows"]}
        self.assertIn(self.bob.pk, listed)
        self.assertNotIn(self.alice.pk, listed)

    def test_shift_search_matches_a_row_in_range(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
        )
        response = self.grid(search="Weekend", search_field="shift")
        listed = {row["employee"].pk for row in response.context["rows"]}
        self.assertIn(self.alice.pk, listed)

    def test_name_search_filters_employees(self):
        response = self.grid(search="Alice")
        listed = {row["employee"].pk for row in response.context["rows"]}
        self.assertEqual(listed, {self.alice.pk})


def menu_on(today):
    """{label: (from, to)} the roster menu would set on `today`."""
    with mock.patch("django.utils.timezone.localdate", return_value=today):
        filters = get_quick_date_filters(
            roster_quick_date_ranges(today), ("", "from_date", "to_date")
        )
    menu = {}
    for label, attrs in filters:
        values = dict(re.findall(r"\[name=(\w+)\]'\)\.val\('([^']*)'\)", attrs))
        menu[str(label)] = (values["from_date"], values["to_date"])
    return menu


@override_settings(HORILLA_FIRST_DAY_OF_WEEK=1)
class QuickDateRangeTests(SimpleTestCase):
    def test_months_and_weeks_are_calendar_ranges(self):
        menu = menu_on(date(2026, 11, 20))
        self.assertEqual(menu["This Week"], ("2026-11-16", "2026-11-22"))
        self.assertEqual(menu["Next Week"], ("2026-11-23", "2026-11-29"))
        self.assertEqual(menu["Previous Week"], ("2026-11-09", "2026-11-15"))
        self.assertEqual(menu["This Month"], ("2026-11-01", "2026-11-30"))
        self.assertEqual(menu["Next Month"], ("2026-12-01", "2026-12-31"))
        self.assertEqual(menu["Previous Month"], ("2026-10-01", "2026-10-31"))

    def test_previous_month_crosses_a_year_boundary(self):
        menu = menu_on(date(2027, 1, 15))
        self.assertEqual(menu["This Month"], ("2027-01-01", "2027-01-31"))
        self.assertEqual(menu["Previous Month"], ("2026-12-01", "2026-12-31"))
        self.assertEqual(menu["This Week"], ("2027-01-11", "2027-01-17"))
        self.assertEqual(menu["Previous Week"], ("2027-01-04", "2027-01-10"))

    def test_next_month_crosses_a_year_boundary(self):
        menu = menu_on(date(2026, 12, 31))
        self.assertEqual(menu["This Month"], ("2026-12-01", "2026-12-31"))
        self.assertEqual(menu["Next Month"], ("2027-01-01", "2027-01-31"))


class QuickFilterTests(RosterViewFixture):
    def test_another_users_saved_filter_is_not_listed(self):
        other = make_user("someone-else")
        make_employee(company=self.company, email="other@test.horilla", user=other)
        SavedFilter.objects.create(
            title="Not mine",
            color="#00ff00",
            filter="{}",
            urlencode="search=Bob",
            path=reverse("roster-grid"),
            created_by=other,
        )
        self.assertNotContains(self.grid(), "Not mine")


class CellFormTests(RosterViewFixture):
    def form_for(self, employee, day):
        return self.client.get(
            reverse("roster-cell-form"),
            {"employee": employee.pk, "date": day.isoformat()},
            **HX,
        ).context["form"]

    def test_a_rotation_day_opens_with_its_shift_and_published_on(self):
        from base.models import RotatingShift, RotatingShiftAssign

        rotation = RotatingShift.objects.create(
            name="Rot",
            shift1=self.day_shift,
            shift2=self.weekend_shift,
            rule={
                "weekoff": "cycle",
                "cycle": [self.day_shift.pk, "off", self.weekend_shift.pk],
                "block_days": [1, 1, 1],
            },
        )
        RotatingShiftAssign.objects.create(
            employee_id=self.alice,
            rotating_shift_id=rotation,
            start_date=self.monday,
            valid_from=self.monday,
            next_change_date=self.monday,
            based_on="after",
            rotate_after_day=1,
            from_start=True,
        )
        working = self.form_for(self.alice, self.monday)
        self.assertEqual(
            (
                working.initial["shift"],
                working.initial["is_off"],
                working.initial["is_published"],
            ),
            (self.day_shift.pk, False, True),
        )
        off = self.form_for(self.alice, self.monday + timedelta(days=1))
        self.assertEqual(
            (off.initial["is_off"], off.initial["is_published"]), (True, True)
        )

    def test_a_default_day_opens_with_its_shift_published(self):
        form = self.form_for(self.alice, self.monday)
        self.assertEqual(form.initial["shift"], self.day_shift.pk)
        self.assertTrue(form.initial["is_published"])

    def test_a_holiday_opens_blank(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        self.assertEqual(self.form_for(self.alice, self.monday).initial, {})

    def test_past_date_form_is_locked(self):
        yesterday = date.today() - timedelta(days=1)
        response = self.client.get(
            reverse("roster-cell-form"),
            {"employee": self.alice.pk, "date": yesterday.isoformat()},
            **HX,
        )
        self.assertTrue(response.context["locked"])

    def test_scheduled_shift_saves_without_custom_times(self):
        self.post_cell(
            self.alice,
            self.monday,
            shift=self.day_shift.pk,
            start_time="07:00",
            end_time="12:00",
            minimum_working_hour="05:00",
        )
        row = Roster.objects.get(employee=self.alice, date=self.monday)
        self.assertEqual(row.source, "manual")
        self.assertIsNone(row.start_time)
        self.assertIsNone(row.end_time)
        self.assertIsNone(row.minimum_working_hour)

    def test_shift_without_schedule_needs_times(self):
        response = self.post_cell(self.alice, self.monday, shift=self.weekend_shift.pk)
        self.assertFalse(Roster.objects.filter(employee=self.alice).exists())
        form = response.context["form"]
        self.assertIn("start_time", form.errors)
        self.assertIn("end_time", form.errors)
        self.assertIn("minimum_working_hour", form.errors)

    def test_shift_without_schedule_saves_with_times(self):
        self.post_cell(
            self.alice,
            self.monday,
            shift=self.weekend_shift.pk,
            start_time="10:00",
            end_time="14:00",
            minimum_working_hour="04:00",
        )
        row = Roster.objects.get(employee=self.alice, date=self.monday)
        self.assertEqual(row.start_time, time(10, 0))
        self.assertEqual(row.end_time, time(14, 0))
        self.assertEqual(row.minimum_working_hour, "04:00")

    def test_day_off_clears_shift_and_times(self):
        self.post_cell(
            self.alice,
            self.monday,
            is_off="on",
            shift=self.day_shift.pk,
            start_time="10:00",
            end_time="14:00",
        )
        row = Roster.objects.get(employee=self.alice, date=self.monday)
        self.assertTrue(row.is_off)
        self.assertIsNone(row.shift)
        self.assertIsNone(row.start_time)

    def test_working_row_on_a_holiday_is_saved(self):
        Holidays.objects.create(
            name="Founders", start_date=self.monday, end_date=self.monday
        )
        self.post_cell(self.alice, self.monday, shift=self.day_shift.pk)
        self.assertTrue(
            Roster.objects.filter(employee=self.alice, date=self.monday).exists()
        )

    def test_working_day_needs_a_shift(self):
        response = self.post_cell(self.alice, self.monday)
        self.assertIn("shift", response.context["form"].errors)
        self.assertFalse(Roster.objects.exists())

    def test_employee_without_department_can_be_saved(self):
        self.assertIsNone(self.alice.get_department())
        self.post_cell(self.alice, self.monday, shift=self.day_shift.pk)
        row = Roster.objects.get(employee=self.alice, date=self.monday)
        self.assertIsNone(row.department)

    def test_past_date_is_refused(self):
        yesterday = date.today() - timedelta(days=1)
        self.post_cell(self.alice, yesterday, shift=self.day_shift.pk)
        self.assertFalse(Roster.objects.exists())

    def test_editing_a_request_row_makes_it_manual(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            source="request",
            is_published=True,
        )
        self.post_cell(
            self.alice, self.monday, shift=self.day_shift.pk, is_published="on"
        )
        self.assertEqual(Roster.objects.get().source, "manual")

    def test_clear_deletes_the_row(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
        )
        self.post_cell(self.alice, self.monday, clear="1")
        self.assertFalse(Roster.objects.exists())

    def test_clear_is_refused_for_a_past_date(self):
        yesterday = date.today() - timedelta(days=1)
        Roster.objects.create(
            employee=self.alice, date=yesterday, shift=self.day_shift, is_published=True
        )
        self.post_cell(self.alice, yesterday, clear="1")
        self.assertTrue(Roster.objects.exists())


class MyRosterDefaultTests(RosterViewFixture):
    def test_the_work_information_shift_shows_without_any_roster_row(self):
        user = make_user("mine")
        make_employee(
            company=self.company,
            email="mine@test.horilla",
            user=user,
            shift=self.day_shift,
        )
        self.client.force_login(user)
        entries = self.client.get(reverse("my-roster"), **HX).context["entries"]
        self.assertTrue(
            any(not entry.is_off and entry.shift == self.day_shift for entry in entries)
        )
        self.assertTrue(any(entry.is_off for entry in entries))
        self.assertTrue(all(entry.is_published for entry in entries))


class UnscheduledRotationDayTests(RosterViewFixture):
    def rotate(self, first_shift):
        from base.models import RotatingShift, RotatingShiftAssign

        rotation = RotatingShift.objects.create(
            name="Gap Rot",
            shift1=first_shift,
            shift2=self.day_shift,
            rule={
                "weekoff": "cycle",
                "cycle": [first_shift.pk, "off"],
                "block_days": [1, 1],
            },
        )
        RotatingShiftAssign.objects.create(
            employee_id=self.alice,
            rotating_shift_id=rotation,
            start_date=self.monday,
            valid_from=self.monday,
            next_change_date=self.monday,
            based_on="after",
            rotate_after_day=1,
            from_start=True,
        )

    def test_a_rotation_day_the_shift_does_not_schedule_is_flagged_with_the_reason(
        self,
    ):
        self.rotate(self.weekend_shift)
        response = self.grid()
        cell = self.cell(response, self.alice, self.monday)
        self.assertTrue(cell["day"].unscheduled)
        html = response.content.decode()
        self.assertIn("roster-unscheduled", html)
        self.assertIn("No Schedule Available On Monday", html)
        self.assertIn("Add The Day In Shifts And Schedules", html)
        self.assertIn("No Schedule For The Day", html)

    def test_a_scheduled_rotation_day_is_not_flagged(self):
        self.rotate(self.day_shift)
        response = self.grid()
        for offset in (0, 2, 4):
            cell = self.cell(response, self.alice, self.monday + timedelta(days=offset))
            self.assertFalse(cell["day"].unscheduled)


class PublishPillTests(RosterViewFixture):
    def test_the_pill_counts_published_and_pending_manual_dates(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        Roster.objects.create(
            employee=self.bob,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
            source="manual",
        )
        summary = self.grid().context["publish_summary"]
        self.assertEqual((summary["published"], summary["pending"]), (1, 1))

    def test_dates_before_today_are_not_pending(self):
        yesterday = date.today() - timedelta(days=1)
        Roster.objects.create(
            employee=self.alice,
            date=yesterday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        response = self.grid(
            from_date=yesterday.isoformat(), to_date=date.today().isoformat()
        )
        summary = response.context["publish_summary"]
        self.assertEqual((summary["pending"], summary["past"]), (0, 1))
