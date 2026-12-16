"""Tests for the roster grid and the cell form."""

import json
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

    def test_the_first_load_has_no_date_filter_tags(self):
        response = self.client.get(reverse("roster-grid"), **HX)
        self.assertNotIn("from_date", response.context["filter_dict"])
        self.assertNotIn("to_date", response.context["filter_dict"])

    def test_the_first_load_starts_yesterday_and_shows_seven_days(self):
        response = self.client.get(reverse("roster-grid"), **HX)
        yesterday = date.today() - timedelta(days=1)
        self.assertEqual(response.context["from_date"], yesterday)
        self.assertEqual(response.context["to_date"], yesterday + timedelta(days=6))
        self.assertEqual(len(response.context["date_range"]), 7)

    def test_rotation_days_look_published(self):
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
        response = self.grid()
        html = response.content.decode()
        self.assertIn("bg-[#e8f0fe]", html)
        self.assertIn("bg-[#fff3e0]", html)
        self.assertNotIn("border-dashed border-[#c5d4f8]", html)

    def test_work_information_days_look_like_rotation_days(self):
        html = self.grid().content.decode()
        self.assertIn("bg-[#e8f0fe]", html)
        self.assertIn("Work Information Shift", html)
        self.assertIn("bg-[#fff3e0]", html)
        self.assertNotIn("Default shift", html)

    def test_a_chosen_range_is_shown_as_filter_tags(self):
        response = self.grid()
        self.assertIn("from_date", response.context["filter_dict"])
        self.assertIn("to_date", response.context["filter_dict"])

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


MENU_LABELS = [
    "This Week",
    "Next Week",
    "Previous Week",
    "This Month",
    "Next Month",
    "Previous Month",
]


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
    def test_the_menu_lists_the_ranges_in_order(self):
        self.assertEqual(list(menu_on(date(2026, 11, 20))), MENU_LABELS)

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

    def test_the_last_day_of_a_long_month_follows_a_leap_february(self):
        menu = menu_on(date(2028, 3, 31))
        self.assertEqual(menu["This Month"], ("2028-03-01", "2028-03-31"))
        self.assertEqual(menu["Previous Month"], ("2028-02-01", "2028-02-29"))

    def test_next_month_is_a_leap_february(self):
        menu = menu_on(date(2028, 1, 31))
        self.assertEqual(menu["Next Month"], ("2028-02-01", "2028-02-29"))

    def test_the_first_day_of_the_month(self):
        menu = menu_on(date(2026, 3, 1))
        self.assertEqual(menu["This Month"], ("2026-03-01", "2026-03-31"))
        self.assertEqual(menu["Next Month"], ("2026-04-01", "2026-04-30"))
        self.assertEqual(menu["Previous Month"], ("2026-02-01", "2026-02-28"))


class ImportFormTests(RosterViewFixture):
    def test_the_upload_asks_for_confirmation(self):
        response = self.client.get(reverse("roster-import-form"), **HX)
        self.assertContains(response, "hx-confirm")


class QuickFilterTests(RosterViewFixture):
    def test_the_grid_offers_the_date_ranges(self):
        response = self.grid()
        labels = [
            str(label) for label, _attrs in response.context["quick_date_filters"]
        ]
        self.assertEqual(labels, MENU_LABELS)
        for label in labels:
            self.assertContains(response, label)

    def test_a_range_fills_the_from_and_to_fields_and_applies(self):
        _label, attrs = self.grid().context["quick_date_filters"][0]
        self.assertIn("[name=from_date]", attrs)
        self.assertIn("[name=to_date]", attrs)
        self.assertIn("#applyFilter').click()", attrs)

    def test_the_filter_tags_can_be_saved(self):
        response = self.grid(search="Alice")
        self.assertContains(response, 'id="saveFilterBtn"')
        self.assertContains(response, 'id="savedFilterModal"')

    def test_the_menu_is_there_when_no_employee_matches(self):
        response = self.grid(search="nobody-has-this-name")
        self.assertEqual(response.context["rows"], [])
        self.assertContains(response, "Previous Month")

    def test_a_saved_filter_is_listed_and_loads_into_the_grid_container(self):
        SavedFilter.objects.create(
            title="Alice only",
            color="#ff0000",
            filter="{}",
            urlencode="search=Alice",
            path=reverse("roster-grid"),
            created_by=self.user,
        )
        response = self.grid()
        self.assertContains(response, "Alice only")
        self.assertContains(response, "search=Alice")
        self.assertContains(response, 'hx-target="#rosterGridContainer"')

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


class CellRefreshSelectorTests(RosterViewFixture):
    def test_the_saved_cell_refresh_pins_the_employee_and_the_date_together(self):
        response = self.post_cell(self.alice, self.monday, is_off="on")
        selector = (
            f'[hx-get*="employee={self.alice.pk}&date={self.monday.isoformat()}"]'
        )
        self.assertContains(response, selector)

    def test_that_selector_matches_exactly_one_cell_of_the_grid(self):
        html = self.grid().content.decode()
        for employee in (self.planner, self.alice, self.bob):
            needle = f"employee={employee.pk}&date={self.monday.isoformat()}"
            with self.subTest(employee=employee.pk):
                self.assertEqual(html.count(needle), 1)


class CellFormTests(RosterViewFixture):
    def test_form_exposes_the_schedule_of_the_weekday(self):
        response = self.client.get(
            reverse("roster-cell-form"),
            {"employee": self.alice.pk, "date": self.monday.isoformat()},
            **HX,
        )
        schedule = json.loads(response.context["schedule_json"])
        self.assertEqual(
            schedule[str(self.day_shift.pk)],
            {"start": "09:00", "end": "18:00", "min": "08:00"},
        )
        self.assertNotIn(str(self.weekend_shift.pk), schedule)

    def test_form_asks_before_saving_a_changed_shift_as_a_draft(self):
        response = self.client.get(
            reverse("roster-cell-form"),
            {"employee": self.alice.pk, "date": self.monday.isoformat()},
            **HX,
        )
        self.assertContains(response, "htmx:confirm")
        self.assertContains(response, "Save Without Publishing?")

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

    def test_clear_asks_for_confirmation_and_save_does_not(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
        )
        response = self.client.get(
            reverse("roster-cell-form"),
            {"employee": self.alice.pk, "date": self.monday.isoformat()},
            **HX,
        )
        html = response.content.decode()
        self.assertEqual(html.count("hx-confirm"), 1)
        around_confirm = html[
            html.index("hx-confirm") - 400 : html.index("hx-confirm") + 300
        ]
        self.assertIn("clear", around_confirm)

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


class ApprovedLeaveCellTests(RosterViewFixture):
    def setUp(self):
        super().setUp()
        from leave.models import LeaveRequest, LeaveType

        LeaveRequest.objects.create(
            employee_id=self.alice,
            leave_type_id=LeaveType.objects.create(name="Casual", payment="paid"),
            start_date=self.monday,
            end_date=self.monday,
            requested_days=1,
            status="approved",
            description="x",
        )

    def test_the_cell_shows_only_the_shift_with_a_hint_for_the_leave(self):
        html = self.grid().content.decode()
        self.assertIn('data-leave="Casual"', html)
        self.assertIn("Approved Leave: Casual", html)
        self.assertIn("roster-leave-mark", html)
        self.assertNotIn("bg-[#fce4ec]", html)

    def test_the_cell_form_explains_the_leave(self):
        response = self.client.get(
            reverse("roster-cell-form"),
            {"employee": self.alice.pk, "date": self.monday.isoformat()},
            **HX,
        )
        self.assertContains(response, "Approved Leave: Casual")
        self.assertContains(response, "Does Not Change The Leave")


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


class ManualChangeHighlightTests(RosterViewFixture):
    def test_a_day_changed_by_hand_is_marked_green(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        html = self.grid().content.decode()
        self.assertEqual(html.count('<span class="roster-manual-dot" title'), 1)
        self.assertIn("roster-cell roster-manual", html)
        self.assertIn("rg-hover-row", html)

    def test_days_without_a_change_have_no_green_mark(self):
        html = self.grid().content.decode()
        self.assertNotIn('<span class="roster-manual-dot" title', html)


class CellDetailTipTests(RosterViewFixture):
    def test_every_cell_carries_a_small_detail_card(self):
        html = self.grid().content.decode()
        self.assertIn("roster-tip-src", html)
        self.assertIn("Work Information Shift", html)
        self.assertIn("Minimum Hours", html)
        self.assertIn("No Schedule", html.replace("Has No Schedule", "No Schedule"))

    def test_a_manual_draft_shows_its_status_and_notes(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
            notes="Covering Bob",
        )
        html = self.grid().content.decode()
        self.assertIn("Draft, Not Visible To The Employee Yet", html)
        self.assertIn("Covering Bob", html)


class DraftLookTests(RosterViewFixture):
    def test_a_draft_is_dimmed_with_a_dotted_border(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        html = self.grid().content.decode()
        self.assertEqual(html.count('class="roster-draft inline-block'), 1)
        self.assertIn("border-style: dotted", html)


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

    def test_the_pill_and_each_cell_state_are_drawn(self):
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        html = self.grid().content.decode()
        self.assertIn('id="rosterPublishPill"', html)
        self.assertIn('data-roster-state="draft"', html)
        self.assertIn('data-roster-state="none"', html)

    def test_the_pill_is_hidden_when_nothing_is_left_to_publish(self):
        Roster.objects.create(
            employee=self.bob,
            date=self.monday,
            shift=self.day_shift,
            is_published=True,
            source="manual",
        )
        html = self.grid().content.decode()
        self.assertIn('id="rosterPublishPill"', html)
        self.assertRegex(html, r'id="rosterPublishPill"[^>]*style="display: none"')
        Roster.objects.create(
            employee=self.alice,
            date=self.monday,
            shift=self.weekend_shift,
            is_published=False,
            source="manual",
        )
        self.assertNotRegex(
            self.grid().content.decode(),
            r'id="rosterPublishPill"[^>]*style="display: none"',
        )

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


class ShiftsAndSchedulesTests(RosterViewFixture):
    def test_the_schedule_tab_is_gone_and_the_shift_tab_is_renamed(self):
        response = self.client.get(reverse("employee-settings-view"))
        self.assertNotContains(response, "employee-settings-shift-schedule-tab")
        self.assertContains(response, "Shifts And Schedules")

    def test_the_work_schedules_tabs_start_with_the_roster(self):
        html = self.client.get(reverse("work-schedules-view")).content.decode()
        order = [
            html.index('data-tab-id="%s"' % tab)
            for tab in ("shift-roster", "rotating-shift", "rotating-work-type")
        ]
        self.assertEqual(order, sorted(order))

    def test_schedule_pills_group_days_that_share_their_timing(self):
        pills = str(self.day_shift.schedule_pills())
        self.assertIn("Mon\u2013Fri 09:00\u201318:00", pills)

    def test_a_shift_without_a_schedule_says_so(self):
        from base.models import EmployeeShift

        empty = EmployeeShift.objects.create(employee_shift="Empty Shift")
        self.assertEqual(str(empty.schedule_pills()), "No Schedule")

    def test_the_list_shows_the_pills_and_opens_the_edit_form_on_a_click(self):
        response = self.client.get(
            reverse("employee-shift-list"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(response, "Schedules")
        self.assertContains(response, "Mon\u2013Fri 09:00\u201318:00")
        self.assertContains(response, 'data-toggle="oh-modal-toggle"')
        self.assertContains(response, "instance_ids=")


class ConfigurationTabsTests(RosterViewFixture):
    def test_the_rotating_shift_tab_is_gone_from_the_configuration(self):
        response = self.client.get(reverse("employee-settings-view"))
        self.assertNotContains(response, "employee-settings-rotating-shift-tab")
        self.assertContains(response, "employee-settings-rotating-work-type-tab")
