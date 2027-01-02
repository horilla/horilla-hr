"""The multi-step rotation setup: creating rotations and the live forecast."""

from datetime import date, time, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils.formats import date_format

from base.methods import resolve_days
from base.models import RotatingShift, RotatingShiftAssign
from base.tests.test_shift_resolver import WEEKDAYS, make_shift
from horilla.testkit import make_company, make_employee, make_user

HX = {"HTTP_HX_REQUEST": "true"}
TODAY = date.today()
ALL_DAYS = WEEKDAYS + ("saturday", "sunday")


class WizardFixture(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        company = make_company("Wizard Co")
        self.user = make_user("wizardadmin", is_superuser=True)
        make_employee(company=company, email="wizardadmin@test.horilla", user=self.user)
        self.default = make_shift("General", ALL_DAYS, time(9, 0), time(18, 0))
        self.morning = make_shift("Morning", ALL_DAYS, time(6, 0), time(14, 0))
        self.night = make_shift("Night", ALL_DAYS, time(22, 0), time(6, 0))
        self.members = [
            make_employee(
                company=company, email=f"member{index}@test.horilla", shift=self.default
            )
            for index in range(3)
        ]
        self.client.force_login(self.user)
        self.add_url = reverse("rotating-shift-assign-add")
        self.forecast_url = reverse("rotating-shift-forecast")

    def payload(self, **extra):
        values = {
            "name": "Morning Night",
            "employee_id": [self.members[0].pk, self.members[1].pk],
            "start_date": TODAY.isoformat(),
            "unit": "days",
            "rotate_after_day": "7",
            "rotate_every_weekend": "monday",
            "rotate_every": "1",
            "shifts": [self.morning.pk, self.night.pk],
            "block_days": ["", ""],
            "stagger": "same",
            "weekoff": "shift",
            "forecast_weeks": "4",
        }
        values.update(extra)
        return values

    def create(self, **extra):
        return self.client.post(self.add_url, self.payload(**extra), **HX)

    def assigns(self):
        return list(RotatingShiftAssign.objects.order_by("pk"))


class CreateTests(WizardFixture):
    def test_the_form_opens_with_the_three_steps(self):
        response = self.client.get(self.add_url, **HX)
        self.assertEqual(response.status_code, 200)
        for label in ("Rotation Details", "Shift Cycle", "Review"):
            self.assertContains(response, label)
        self.assertNotContains(response, "Week-Off Rules")
        self.assertNotContains(response, "Add Week Off")

    def test_a_valid_form_creates_one_rotation_for_every_member(self):
        response = self.create()
        self.assertEqual(response.status_code, 200)
        rotation = RotatingShift.objects.get()
        self.assertEqual((rotation.shift1, rotation.shift2), (self.morning, self.night))
        found = self.assigns()
        self.assertEqual(len(found), 2)
        self.assertEqual(
            {assign.employee_id for assign in found}, set(self.members[:2])
        )
        first = found[0]
        self.assertEqual(
            (first.based_on, first.from_start, first.valid_from, first.start_date),
            ("after", True, TODAY, TODAY),
        )

    def test_the_roster_follows_the_new_rotation_at_once(self):
        self.create()
        employee = self.members[0]
        day = TODAY + timedelta(days=40)
        found = resolve_days([employee], day, day).day(employee, day)
        self.assertEqual(found.source, "rotation")
        self.assertEqual(
            resolve_days([employee], TODAY, TODAY).day(employee, TODAY).shift,
            self.morning,
        )

    def test_working_days_are_counted_on_their_own(self):
        self.create(unit="workdays", rotate_after_day="5")
        self.assertEqual(self.assigns()[0].based_on, "workdays")

    def test_members_can_start_one_shift_apart(self):
        self.create(stagger="step")
        first, second = self.assigns()
        self.assertEqual((first.start_position, second.start_position), (0, 1))
        employee = second.employee_id
        self.assertEqual(
            resolve_days([employee], TODAY, TODAY).day(employee, TODAY).shift,
            self.night,
        )

    def test_a_third_shift_is_kept_in_order(self):
        evening = make_shift("Evening", ALL_DAYS, time(14, 0), time(22, 0))
        self.create(
            shifts=[self.morning.pk, self.night.pk, evening.pk], block_days=["", "", ""]
        )
        rotation = RotatingShift.objects.get()
        self.assertEqual(
            rotation.additional_data, {"additional_shifts": [str(evening.pk)]}
        )

    def test_each_shift_can_have_its_own_days(self):
        self.create(block_days=["5", "2"])
        self.assertEqual(RotatingShift.objects.get().rule["block_days"], [5, 2])

    def test_the_week_off_rule_is_stored_with_the_rotation(self):
        self.create(weekoff="fixed", weekoff_days=["5", "6"])
        rule = RotatingShift.objects.get().rule
        self.assertEqual((rule["weekoff"], rule["weekoff_days"]), ("fixed", [5, 6]))

    def test_a_week_off_when_the_shift_changes_adds_week_off_rows(self):
        self.create(rest_on_change="on")
        rule = RotatingShift.objects.get().rule
        self.assertEqual(rule["cycle"], [self.morning.pk, "off", self.night.pk, "off"])
        self.assertEqual(rule["block_days"], [6, 1, 6, 1])
        self.assertEqual((rule["weekoff"], rule["rest_on_change"]), ("cycle", False))

    def test_the_week_off_after_each_shift_keeps_the_days_given(self):
        self.create(rest_on_change="on", block_days=["5", ""])
        self.assertEqual(RotatingShift.objects.get().rule["block_days"], [5, 1, 6, 1])

    def test_a_week_off_row_left_empty_is_one_day(self):
        self.create(
            shifts=[self.morning.pk, "off", self.night.pk], block_days=["", "", ""]
        )
        self.assertEqual(RotatingShift.objects.get().rule["block_days"], [7, 1, 7])

    def test_work_and_rest_cycles_can_be_moved_member_by_member(self):
        self.create(
            weekoff="work_rest", work_days="5", rest_days="2", weekoff_stagger_days="2"
        )
        self.assertEqual([assign.weekoff_offset for assign in self.assigns()], [0, 2])

    def test_rest_before_the_switch_stores_its_rest_days(self):
        self.create(weekoff="before_switch", rest_days="2", weekoff_stagger_days="3")
        assign = self.assigns()[0]
        self.assertEqual(assign.rotating_shift_id.rule["weekoff"], "before_switch")
        self.assertEqual(assign.rotating_shift_id.rule["rest_days"], 2)
        self.assertEqual([a.weekoff_offset for a in self.assigns()], [0, 0])

    def test_a_past_start_date_sets_the_phase_without_touching_past_days(self):
        from base.rotation import rotation_days

        past = TODAY - timedelta(days=10)
        self.create(
            start_date=past.isoformat(), block_days=["7", "7"], rotate_after_day="7"
        )
        assign = self.assigns()[0]
        self.assertEqual((assign.start_date, assign.valid_from), (past, TODAY))
        found = rotation_days(assign, past, TODAY + timedelta(days=3))
        self.assertNotIn(TODAY - timedelta(days=1), found)
        self.assertEqual(found[TODAY], self.night.pk)

    def test_a_week_off_row_is_kept_in_the_cycle_order(self):
        self.create(
            shifts=[self.morning.pk, self.night.pk, "off"],
            block_days=["6", "6", "2"],
            weekoff="cycle",
        )
        rotation = RotatingShift.objects.get()
        self.assertEqual((rotation.shift1, rotation.shift2), (self.morning, self.night))
        self.assertEqual(
            rotation.rule["cycle"], [self.morning.pk, self.night.pk, "off"]
        )
        self.assertEqual(rotation.rule["block_days"], [6, 6, 2])
        self.assertFalse(rotation.additional_data)

    def test_a_week_off_row_can_come_between_shifts(self):
        self.create(
            shifts=[self.morning.pk, "off", self.night.pk],
            block_days=["", "", ""],
            weekoff="cycle",
        )
        rotation = RotatingShift.objects.get()
        self.assertEqual((rotation.shift1, rotation.shift2), (self.morning, self.night))
        self.assertEqual(
            rotation.rule["cycle"], [self.morning.pk, "off", self.night.pk]
        )

    def test_the_company_weekly_off_mode_needs_nothing_more(self):
        self.create(weekoff="company")
        self.assertEqual(self.assigns()[0].rotating_shift_id.rule["weekoff"], "company")

    def test_no_week_offs_needs_nothing_more(self):
        self.create(weekoff="none")
        self.assertEqual(self.assigns()[0].rotating_shift_id.rule["weekoff"], "none")

    def test_a_saved_shift_cycle_is_reused(self):
        saved = RotatingShift.objects.create(
            name="Saved", shift1=self.night, shift2=self.morning
        )
        self.create(saved_rotation=saved.pk, shifts=[], block_days=[])
        self.assertEqual(RotatingShift.objects.count(), 1)
        self.assertEqual(
            {assign.rotating_shift_id for assign in self.assigns()}, {saved}
        )

    def test_a_saved_rotation_name_picks_that_cycle(self):
        saved = RotatingShift.objects.create(
            name="Saved", shift1=self.night, shift2=self.morning
        )
        self.create(name="saved", shifts=[], block_days=[])
        self.assertEqual(RotatingShift.objects.count(), 1)
        self.assertEqual(
            {assign.rotating_shift_id for assign in self.assigns()}, {saved}
        )

    def test_a_saved_name_with_copies_picks_the_newest(self):
        RotatingShift.objects.create(
            name="Copied", shift1=self.morning, shift2=self.night
        )
        newest = RotatingShift.objects.create(
            name="Copied", shift1=self.night, shift2=self.morning
        )
        self.create(name="Copied")
        self.assertEqual(self.assigns()[0].rotating_shift_id, newest)

    def test_a_new_name_makes_a_new_cycle(self):
        RotatingShift.objects.create(
            name="Saved", shift1=self.night, shift2=self.morning
        )
        self.create(name="Brand New")
        self.assertEqual(RotatingShift.objects.filter(name="Brand New").count(), 1)

    def test_the_name_offers_the_saved_rotations(self):
        RotatingShift.objects.create(
            name="Saved", shift1=self.night, shift2=self.morning
        )
        response = self.client.get(self.add_url, **HX)
        self.assertContains(response, "data-name-combo")
        self.assertContains(response, 'id="savedRotations"')
        self.assertContains(response, "Saved")
        self.assertNotContains(response, "Use A Saved Shift Cycle")

    def test_next_is_guarded_until_the_required_fields_are_filled(self):
        response = self.client.get(self.add_url, **HX)
        self.assertContains(response, "data-step-guard")
        self.assertContains(response, "Enter A Rotation Name Before Going On.")
        self.assertContains(response, "Choose At Least One Shift For The Cycle.")

    def test_an_empty_name_is_rejected_by_the_server(self):
        response = self.client.post(self.add_url, self.payload(name=""), **HX)
        self.assertEqual(RotatingShiftAssign.objects.count(), 0)
        self.assertContains(response, "This field is required")

    def test_an_end_date_is_kept(self):
        end = TODAY + timedelta(days=30)
        self.create(end_date=end.isoformat())
        self.assertEqual(self.assigns()[0].valid_to, end)

    def test_the_new_rotation_shows_its_next_shift(self):
        self.create()
        assign = RotatingShiftAssign.objects.get(employee_id=self.members[0])
        self.assertEqual(assign.next_change_date, TODAY + timedelta(days=7))
        self.assertEqual(assign.next_shift, self.night)


class ShiftScheduleWeekOffTests(WizardFixture):
    """A new rotation keeps the days its shifts have no schedule for as week-offs (#3702)."""

    def setUp(self):
        super().setUp()
        self.wed_sat = make_shift(
            "Wed-Sat",
            ("wednesday", "thursday", "friday", "saturday"),
            time(6, 0),
            time(18, 0),
        )
        self.thu_sat = make_shift(
            "Thu-Sat", ("thursday", "friday", "saturday"), time(6, 0), time(18, 0)
        )
        self.monday = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)

    def values(self, **extra):
        values = dict(
            shifts=[self.wed_sat.pk, self.thu_sat.pk],
            employee_id=[self.members[0].pk],
            start_date=self.monday.isoformat(),
        )
        values.update(extra)
        return values

    def kinds(self):
        employee = self.members[0]
        end = self.monday + timedelta(days=13)
        resolved = resolve_days([employee], self.monday, end)
        return [
            resolved.day(employee, self.monday + timedelta(days=offset))
            for offset in range(14)
        ]

    def test_the_form_starts_on_following_each_shift(self):
        response = self.client.get(self.add_url, **HX)
        self.assertContains(
            response, '<input type="hidden" name="weekoff" value="shift">', html=True
        )

    def test_the_review_promise_is_what_is_saved(self):
        self.create(**self.values())
        self.assertEqual(RotatingShift.objects.get().rule["weekoff"], "shift")

    def test_unscheduled_days_are_week_offs_on_the_roster(self):
        self.create(**self.values())
        days = self.kinds()
        working = [day.day.weekday() for day in days if day.kind == "working"]
        # week 1 on Wed-Sat, week 2 on Thu-Sat
        self.assertEqual(working, [2, 3, 4, 5, 3, 4, 5])
        self.assertTrue(
            all(
                day.kind == "week_off" for day in days if day.day.weekday() in (0, 1, 6)
            )
        )
        self.assertTrue(
            all(day.start == time(6, 0) for day in days if day.kind == "working")
        )
        self.assertFalse(any(day.unscheduled for day in days))

    def test_the_forecast_shows_the_week_offs_without_schedule_warnings(self):
        response = self.client.post(
            self.forecast_url, self.payload(**self.values()), **HX
        )
        forecast = response.context["forecast"]
        self.assertEqual(forecast["gaps"], [])
        cells = [cell for week in forecast["weeks"] for cell in week if cell][:14]
        self.assertEqual(
            [cell["date"].weekday() for cell in cells if cell["kind"] == "shift"],
            [2, 3, 4, 5, 3, 4, 5],
        )

    def test_no_week_offs_can_still_be_chosen(self):
        self.create(**self.values(weekoff="none"))
        self.assertEqual(RotatingShift.objects.get().rule["weekoff"], "none")
        self.assertEqual(sum(day.kind == "working" for day in self.kinds()), 14)

    def test_a_new_cycle_on_the_settings_page_follows_each_shift_too(self):
        self.client.post(
            reverse("rotating-shift-create"),
            {
                "name": "Alternate Weeks",
                "unit": "days",
                "shifts": [self.wed_sat.pk, self.thu_sat.pk],
                "block_days": ["7", "7"],
                "weekoff": "shift",
                "forecast_weeks": "4",
            },
            **HX,
        )
        self.assertEqual(
            RotatingShift.objects.get(name="Alternate Weeks").rule["weekoff"], "shift"
        )


class RefusalTests(WizardFixture):
    def refused(self, **extra):
        response = self.create(**extra)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(RotatingShiftAssign.objects.count(), 0)
        return response

    def test_two_week_off_rows_in_a_row_are_refused(self):
        self.refused(
            shifts=[self.morning.pk, "off", "off", self.night.pk],
            block_days=["", "", "", ""],
            weekoff="cycle",
        )

    def test_a_cycle_of_only_week_offs_is_refused(self):
        self.refused(shifts=["off"], block_days=[""], weekoff="cycle")

    def test_a_shift_with_a_week_off_is_a_cycle(self):
        self.create(
            shifts=[self.morning.pk, "off"], block_days=["6", "2"], weekoff="cycle"
        )
        rotation = RotatingShift.objects.get()
        self.assertEqual((rotation.shift1, rotation.shift2), (self.morning, None))
        self.assertEqual(rotation.rule["cycle"], [self.morning.pk, "off"])

    def test_the_week_off_pattern_follows_the_cycle_without_being_chosen(self):
        self.create(
            shifts=[self.morning.pk, "off", self.night.pk], block_days=["", "", ""]
        )
        self.assertEqual(RotatingShift.objects.get().rule["weekoff"], "cycle")
        RotatingShiftAssign.objects.all().delete()
        RotatingShift.objects.all().delete()
        self.create(weekoff="cycle")
        self.assertEqual(RotatingShift.objects.get().rule["weekoff"], "none")

    def test_one_shift_is_not_a_cycle(self):
        response = self.refused(shifts=[self.morning.pk], block_days=[""])
        self.assertContains(response, "at least two rows")

    def test_the_same_shift_twice_in_a_row_is_refused(self):
        response = self.refused(shifts=[self.morning.pk, self.morning.pk])
        self.assertContains(response, "Select different shift continuously")

    def test_members_are_needed(self):
        response = self.refused(employee_id=[])
        self.assertContains(response, "Choose at least one employee.")

    def test_the_end_cannot_come_before_the_start(self):
        self.refused(end_date=(TODAY - timedelta(days=1)).isoformat())

    def test_someone_already_rotating_must_be_dealt_with(self):
        self.create()
        response = self.client.post(
            self.add_url,
            self.payload(employee_id=[self.members[1].pk, self.members[2].pk]),
            **HX,
        )
        self.assertContains(response, "already on a rotation")
        self.assertContains(response, f"conflict_{self.members[1].pk}")
        self.assertEqual(RotatingShiftAssign.objects.count(), 2)

    def conflict(self, choices):
        self.create()
        values = self.payload(
            name="Second", employee_id=[self.members[1].pk, self.members[2].pk]
        )
        values.update(
            {
                f"conflict_{self.members[pos].pk}": choice
                for pos, choice in choices.items()
            }
        )
        return self.client.post(self.add_url, values, **HX)

    def test_a_person_can_be_left_out(self):
        self.conflict({1: "skip"})
        added = RotatingShiftAssign.objects.filter(rotating_shift_id__name="Second")
        self.assertEqual([a.employee_id for a in added], [self.members[2]])
        self.assertTrue(
            RotatingShiftAssign.objects.get(employee_id=self.members[1]).is_active
        )

    def test_a_person_can_be_moved_and_the_old_rotation_is_archived(self):
        self.conflict({1: "move"})
        old = RotatingShiftAssign.objects.get(
            employee_id=self.members[1], rotating_shift_id__name="Morning Night"
        )
        self.assertFalse(old.is_active)
        self.assertEqual(old.valid_to, TODAY - timedelta(days=1))
        self.assertEqual(
            RotatingShiftAssign.objects.filter(
                employee_id=self.members[1], rotating_shift_id__name="Second"
            ).count(),
            1,
        )

    def test_everyone_left_out_is_refused(self):
        self.create()
        response = self.client.post(
            self.add_url,
            self.payload(
                name="Second",
                employee_id=[self.members[1].pk],
                **{f"conflict_{self.members[1].pk}": "skip"},
            ),
            **HX,
        )
        self.assertContains(response, "Choose at least one employee.")
        self.assertEqual(RotatingShiftAssign.objects.count(), 2)

    def test_the_conflict_panel_lists_who_is_already_rotating(self):
        self.create()
        response = self.client.post(
            reverse("rotating-shift-conflicts"),
            self.payload(employee_id=[self.members[1].pk, self.members[2].pk]),
            **HX,
        )
        self.assertContains(response, "Archive The Old One And Move Here")
        self.assertContains(response, f"conflict_{self.members[1].pk}")
        self.assertNotContains(response, f"conflict_{self.members[2].pk}")

    def test_the_conflict_list_carries_the_count_for_the_resolve_step(self):
        self.create()
        response = self.client.post(
            reverse("rotating-shift-conflicts"),
            self.payload(employee_id=[self.members[1].pk, self.members[2].pk]),
            **HX,
        )
        self.assertContains(response, 'data-conflict-count="1"')
        clear = self.client.post(
            reverse("rotating-shift-conflicts"),
            self.payload(employee_id=[self.members[2].pk]),
            **HX,
        )
        self.assertContains(clear, 'data-conflict-count="0"')

    def test_the_resolve_step_shows_only_when_someone_needs_it(self):
        self.create()
        busy = self.client.post(
            self.add_url, self.payload(employee_id=[self.members[1].pk]), **HX
        )
        self.assertContains(busy, 'data-step-tab="resolve"')
        self.assertNotContains(
            busy, 'data-step-tab="resolve" aria-controls="step-resolve" hidden'
        )
        self.assertContains(busy, "errorlist")
        fresh = self.client.get(self.add_url, **HX)
        self.assertContains(fresh, 'aria-controls="step-resolve" hidden')

    def test_the_form_no_longer_asks_where_members_start(self):
        response = self.client.get(self.add_url, **HX)
        self.assertNotContains(response, "Where Members Start")
        self.assertContains(response, 'name="stagger" value="same"')

    def test_a_saved_cycle_is_shown_as_rows_not_as_inputs(self):
        RotatingShift.objects.create(
            name="Saved", shift1=self.night, shift2=self.morning
        )
        response = self.client.get(self.add_url, **HX)
        self.assertContains(response, "data-saved-rows")
        self.assertContains(response, "Read-Only Here")

    def test_a_fixed_pattern_needs_a_day(self):
        self.refused(weekoff="fixed")

    def test_days_left_empty_use_the_default(self):
        self.create(block_days=["5", ""], rotate_after_day="4")
        self.assertEqual(RotatingShift.objects.get().rule["block_days"], [5, 4])

    def test_days_must_be_positive_numbers(self):
        self.refused(block_days=["5", "x"])

    def test_days_per_shift_do_not_go_with_weekly_changes(self):
        self.refused(unit="weekly", block_days=["5", "2"])

    def test_a_stranger_cannot_use_it(self):
        self.client.logout()
        self.client.force_login(make_user("nobody"))
        response = self.client.post(self.add_url, self.payload(), **HX)
        self.assertEqual(RotatingShiftAssign.objects.count(), 0)
        self.assertNotEqual(response.status_code, 302)


class ForecastTests(WizardFixture):
    def forecast(self, **extra):
        return self.client.post(self.forecast_url, self.payload(**extra), **HX)

    def test_until_end_date_shows_the_days_up_to_the_end_date(self):
        end = TODAY + timedelta(days=9)
        response = self.forecast(forecast_weeks="until", end_date=end.isoformat())
        forecast = response.context["forecast"]
        self.assertEqual(forecast["workdays"] + forecast["days_off"], 10)

    def test_until_end_date_without_an_end_date_falls_back_to_four_weeks(self):
        response = self.forecast(forecast_weeks="until")
        forecast = response.context["forecast"]
        self.assertEqual(forecast["workdays"] + forecast["days_off"], 28)

    def test_it_draws_the_calendar_with_week_offs(self):
        response = self.forecast(weekoff="fixed", weekoff_days=["5", "6"])
        self.assertContains(response, "OFF")
        self.assertContains(response, "Morning")
        self.assertContains(response, "Workdays")

    def test_a_day_without_a_schedule_is_flagged_in_the_calendar(self):
        weekdays = make_shift("Weekdays Only", ALL_DAYS[:5], time(8, 0), time(16, 0))
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(
            shifts=[weekdays.pk, "off", self.night.pk],
            block_days=["7", "1", "7"],
            weekoff="cycle",
            start_date=start.isoformat(),
        )
        forecast = response.context["forecast"]
        flagged = [
            cell
            for week in forecast["weeks"]
            for cell in week
            if cell and cell["unscheduled"]
        ]
        self.assertTrue(flagged)
        self.assertTrue(all(cell["date"].weekday() >= 5 for cell in flagged))
        self.assertTrue(
            any(
                "Weekdays Only Has No Schedule On Saturday, Sunday" in gap
                for gap in forecast["gaps"]
            )
        )
        self.assertContains(response, "No Schedule Available On")

    def test_a_fully_scheduled_cycle_has_no_schedule_gaps(self):
        response = self.forecast()
        self.assertEqual(response.context["forecast"]["gaps"], [])
        self.assertNotContains(response, "No Schedule Available On")

    def test_a_week_off_row_shows_in_the_calendar(self):
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(
            shifts=[self.morning.pk, "off", self.night.pk],
            block_days=["3", "2", "2"],
            weekoff="cycle",
            start_date=start.isoformat(),
        )
        forecast = response.context["forecast"]
        self.assertGreater(forecast["days_off"], 0)
        self.assertEqual(forecast["workdays"] + forecast["days_off"], 28)
        self.assertEqual(
            [item["name"] for item in forecast["legend"]], ["Morning", "Night"]
        )

    def test_a_rotation_with_its_own_rest_days_works_through_company_weekly_offs(self):
        from base.models import CompanyLeaves

        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="6")
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(
            shifts=[self.morning.pk, "off", self.night.pk],
            block_days=["6", "2", "6"],
            weekoff="cycle",
            start_date=start.isoformat(),
        )
        forecast = response.context["forecast"]
        cells = [cell for week in forecast["weeks"] for cell in week if cell]
        self.assertEqual(
            [cell["kind"] for cell in cells[:8]], ["shift"] * 6 + ["off"] * 2
        )

    def test_the_company_weekly_off_days_show_as_off(self):
        from base.models import CompanyLeaves

        CompanyLeaves.objects.create(based_on_week=None, based_on_week_day="6")
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(weekoff="company", start_date=start.isoformat())
        forecast = response.context["forecast"]
        self.assertEqual((forecast["workdays"], forecast["days_off"]), (24, 4))

    def test_it_counts_workdays_and_days_off(self):
        response = self.forecast(
            weekoff="fixed",
            weekoff_days=["5", "6"],
            start_date=(TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)).isoformat(),
        )
        forecast = response.context["forecast"]
        self.assertEqual((forecast["workdays"], forecast["days_off"]), (20, 8))

    def test_it_shows_the_people_on_each_shift_for_a_team(self):
        response = self.forecast(stagger="step")
        forecast = response.context["forecast"]
        self.assertEqual(forecast["people"], 2)
        self.assertContains(response, "People On Each Shift")

    def test_it_works_before_anyone_is_chosen(self):
        response = self.forecast(employee_id=[])
        self.assertEqual(response.context["forecast"]["people"], 1)

    def test_a_forecast_may_start_in_the_past(self):
        response = self.forecast(start_date=(TODAY - timedelta(days=5)).isoformat())
        self.assertIn("forecast", response.context)

    def test_no_off_days_show_unless_the_cycle_has_a_week_off(self):
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(start_date=start.isoformat())
        self.assertEqual(response.context["forecast"]["days_off"], 0)

    def test_a_single_shift_is_drawn_from_the_start_date(self):
        start = TODAY + timedelta(days=(7 - TODAY.weekday()) % 7)
        response = self.forecast(
            shifts=[self.morning.pk],
            block_days=["6"],
            start_date=start.isoformat(),
            weekoff="none",
        )
        forecast = response.context["forecast"]
        cells = [cell for week in forecast["weeks"] for cell in week if cell]
        self.assertEqual({cell["code"] for cell in cells}, {"Morning"})

    def test_it_says_what_is_missing(self):
        response = self.forecast(shifts=[""], block_days=[""])
        self.assertContains(response, "Complete These To See The Forecast")
        self.assertContains(response, "at least one shift")

    def test_it_warns_about_a_long_run_of_days(self):
        response = self.forecast(weekoff="work_rest", work_days="9", rest_days="1")
        self.assertTrue(
            any(
                "days in a row" in str(text)
                for text in response.context["forecast"]["warnings"]
            )
        )

    def test_it_warns_about_a_short_rest_between_shifts(self):
        response = self.forecast(
            unit="days", rotate_after_day="1", shifts=[self.night.pk, self.morning.pk]
        )
        self.assertTrue(
            any(
                "hours between shifts" in str(text)
                for text in response.context["forecast"]["warnings"]
            )
        )

    def test_the_forecast_matches_what_the_roster_resolves(self):
        self.create(weekoff="fixed", weekoff_days=["6"])
        employee = self.members[0]
        response = self.forecast(
            weekoff="fixed", weekoff_days=["6"], employee_id=[employee.pk]
        )
        cells = [
            cell
            for week in response.context["forecast"]["weeks"]
            for cell in week
            if cell
        ]
        end = cells[-1]["date"]
        resolved = resolve_days([employee], TODAY, end)
        for cell in cells:
            day = resolved.day(employee, cell["date"])
            expected = "off" if not day.is_working else "shift"
            self.assertEqual(cell["kind"], expected, cell["date"])


class ReviseTests(WizardFixture):
    def setUp(self):
        super().setUp()
        self.past = TODAY - timedelta(days=10)
        self.assign = RotatingShiftAssign.objects.create(
            employee_id=self.members[0],
            rotating_shift_id=RotatingShift.objects.create(
                name="Old", shift1=self.morning, shift2=self.night
            ),
            start_date=self.past,
            valid_from=self.past,
            next_change_date=self.past,
            based_on="after",
            rotate_after_day=3,
            from_start=True,
        )
        self.url = reverse(
            "rotating-shift-assign-update", kwargs={"pk": self.assign.pk}
        )

    def test_an_edit_cannot_apply_from_the_past(self):
        response = self.revise(start_date=(TODAY - timedelta(days=1)).isoformat())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(RotatingShiftAssign.objects.count(), 1)

    def revise(self, **extra):
        values = self.payload(
            name="New",
            employee_id=[self.members[0].pk],
            start_date=(TODAY + timedelta(days=7)).isoformat(),
            rotate_after_day="5",
        )
        values.update(extra)
        return self.client.post(self.url, values, **HX)

    def shift_on(self, offset):
        employee = self.members[0]
        day = TODAY + timedelta(days=offset)
        return resolve_days([employee], day, day).day(employee, day)

    def test_the_form_opens_filled_in(self):
        response = self.client.get(self.url, **HX)
        self.assertContains(response, "Update Rotating Shift")
        self.assertContains(response, "Apply From")
        self.assertContains(response, 'value="Old"')

    def test_the_old_rotation_ends_the_day_before_and_a_new_one_starts(self):
        self.revise()
        self.assign.refresh_from_db()
        start = TODAY + timedelta(days=7)
        self.assertEqual(
            (self.assign.is_active, self.assign.valid_to),
            (False, start - timedelta(days=1)),
        )
        new = RotatingShiftAssign.objects.get(
            employee_id=self.members[0], is_active=True
        )
        self.assertEqual(
            (new.start_date, new.valid_from, new.rotate_after_day), (start, start, 5)
        )

    def test_days_already_worked_keep_their_shift(self):
        before = [self.shift_on(offset).shift for offset in range(-8, 7)]
        self.revise()
        self.assertEqual(
            [self.shift_on(offset).shift for offset in range(-8, 7)], before
        )

    def test_the_new_rule_applies_from_the_date(self):
        self.revise(
            unit="days",
            rotate_after_day="2",
            shifts=[self.night.pk, self.morning.pk],
            weekoff="work_rest",
            work_days="100",
            rest_days="1",
        )
        shifts = [self.shift_on(offset).shift for offset in (7, 8, 9)]
        self.assertEqual(shifts[0], shifts[1])
        self.assertNotEqual(shifts[1], shifts[2])

    def test_the_person_carries_on_with_the_shift_they_are_on(self):
        running = self.shift_on(7).shift
        self.revise()
        self.assertEqual(self.shift_on(7).shift, running)

    def edited(self):
        return RotatingShiftAssign.objects.get(
            employee_id=self.members[0], is_active=True
        )

    def test_an_edit_that_keeps_the_cycle_saves_no_copy(self):
        self.revise(name="Old")
        self.assertEqual(RotatingShift.objects.count(), 1)
        self.assertEqual(self.edited().rotating_shift_id, self.assign.rotating_shift_id)

    def test_an_edit_that_keeps_the_cycle_takes_the_new_name(self):
        self.revise()
        self.assertEqual(
            list(RotatingShift.objects.values_list("name", flat=True)), ["New"]
        )

    def test_a_changed_cycle_keeps_the_name_and_dates_the_old_one(self):
        before = [self.shift_on(offset).shift for offset in range(-8, 7)]
        self.revise(name="Old", shifts=[self.night.pk, self.morning.pk])
        until = date_format(TODAY + timedelta(days=6), "j M Y")
        self.assertEqual(
            sorted(RotatingShift.objects.values_list("name", flat=True)),
            ["Old", f"Old (Until {until})"],
        )
        current = self.edited().rotating_shift_id
        self.assertEqual((current.name, current.shift1), ("Old", self.night))
        self.assertEqual(
            RotatingShift.objects.get(pk=self.assign.rotating_shift_id_id).shift1,
            self.morning,
        )
        self.assertEqual(
            [self.shift_on(offset).shift for offset in range(-8, 7)], before
        )

    def test_a_shared_rotation_keeps_its_name_and_the_edit_gets_a_number(self):
        RotatingShiftAssign.objects.create(
            employee_id=self.members[1],
            rotating_shift_id=self.assign.rotating_shift_id,
            start_date=self.past,
            valid_from=self.past,
            next_change_date=self.past,
            based_on="after",
            rotate_after_day=3,
            from_start=True,
        )
        self.revise(name="Old", shifts=[self.night.pk, self.morning.pk])
        self.assertEqual(self.edited().rotating_shift_id.name, "Old (2)")
        self.assertEqual(
            RotatingShift.objects.get(pk=self.assign.rotating_shift_id_id).name, "Old"
        )

    def test_repeated_edits_never_repeat_a_name(self):
        self.revise(name="Old", shifts=[self.night.pk, self.morning.pk])
        self.assign = self.edited()
        self.url = reverse(
            "rotating-shift-assign-update", kwargs={"pk": self.assign.pk}
        )
        self.revise(
            name="Old",
            shifts=[self.morning.pk, self.night.pk],
            start_date=(TODAY + timedelta(days=9)).isoformat(),
        )
        names = [
            name.lower()
            for name in RotatingShift.objects.values_list("name", flat=True)
        ]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(self.edited().rotating_shift_id.name, "Old")

    def share(self, active=True):
        return RotatingShiftAssign.objects.create(
            employee_id=self.members[1],
            rotating_shift_id=self.assign.rotating_shift_id,
            start_date=self.past,
            valid_from=self.past,
            next_change_date=self.past,
            based_on="after",
            rotate_after_day=3,
            from_start=True,
            is_active=active,
        )

    def test_a_kept_cycle_used_by_someone_else_keeps_its_name(self):
        self.share()
        self.revise()
        self.assertEqual(
            list(RotatingShift.objects.values_list("name", flat=True)), ["Old"]
        )

    def test_a_changed_cycle_never_renames_what_someone_else_worked(self):
        self.share(active=False)
        self.revise(name="Old", shifts=[self.night.pk, self.morning.pk])
        self.assertEqual(
            RotatingShift.objects.get(pk=self.assign.rotating_shift_id_id).name, "Old"
        )
        self.assertEqual(self.edited().rotating_shift_id.name, "Old (2)")

    def test_without_the_rotating_shift_permission_nothing_existing_is_renamed(self):
        from unittest import mock

        from horilla_auth.models import HorillaUser

        real = HorillaUser.has_perm

        def has_perm(user, perm, obj=None):
            return perm != "base.change_rotatingshift" and real(user, perm, obj)

        with mock.patch.object(HorillaUser, "has_perm", has_perm):
            self.revise(name="Old", shifts=[self.night.pk, self.morning.pk])
        self.assertEqual(
            RotatingShift.objects.get(pk=self.assign.rotating_shift_id_id).name, "Old"
        )
        self.assertEqual(self.edited().rotating_shift_id.name, "Old (2)")

    def test_a_name_used_by_another_rotation_is_not_taken_by_a_kept_cycle(self):
        RotatingShift.objects.create(
            name="Taken", shift1=self.night, shift2=self.morning
        )
        self.revise(name="Taken")
        self.assertEqual(self.edited().rotating_shift_id.name, "Old")

    def test_an_archived_rotation_cannot_be_edited(self):
        self.assign.is_active = False
        self.assign.save()
        response = self.revise()
        self.assertEqual(RotatingShift.objects.count(), 1)
        self.assertEqual(response.status_code, 200)

    def test_the_forecast_continues_the_running_shift(self):
        running = self.shift_on(7).shift
        response = self.client.post(
            self.forecast_url + f"?revise={self.assign.pk}",
            self.payload(
                employee_id=[self.members[0].pk],
                start_date=(TODAY + timedelta(days=7)).isoformat(),
                rotate_after_day="5",
            ),
            **HX,
        )
        first = next(
            cell
            for week in response.context["forecast"]["weeks"]
            for cell in week
            if cell
        )
        self.assertEqual(first["code"], running.employee_shift)


class HistoryTests(WizardFixture):
    def make(self):
        self.create()
        return RotatingShiftAssign.objects.get(employee_id=self.members[0])

    def shift_on(self, offset):
        employee = self.members[0]
        day = TODAY + timedelta(days=offset)
        return resolve_days([employee], day, day).day(employee, day)

    def test_archiving_ends_the_rotation_yesterday(self):
        assign = self.make()
        assign.valid_from = TODAY - timedelta(days=5)
        assign.start_date = TODAY - timedelta(days=5)
        assign.save()
        before = self.shift_on(-2).shift
        assign.is_active = False
        assign.save()
        assign.refresh_from_db()
        self.assertEqual(assign.valid_to, TODAY - timedelta(days=1))
        self.assertEqual(self.shift_on(-2).shift, before)
        self.assertEqual(self.shift_on(2).source, "default")

    def test_unarchiving_restarts_it_today_without_filling_the_gap(self):
        assign = self.make()
        assign.is_active = False
        assign.save()
        assign.is_active = True
        assign.save()
        assign.refresh_from_db()
        self.assertEqual((assign.valid_from, assign.valid_to), (TODAY, None))

    def test_deleting_keeps_the_days_already_worked(self):
        from base.models import Roster

        assign = self.make()
        RotatingShiftAssign.objects.filter(pk=assign.pk).update(
            start_date=TODAY - timedelta(days=6), valid_from=TODAY - timedelta(days=6)
        )
        assign.refresh_from_db()
        before = [self.shift_on(offset).shift for offset in range(-6, 0)]
        assign.delete()
        self.assertEqual(
            Roster.objects.entire().filter(employee=self.members[0]).count(), 6
        )
        self.assertEqual(
            [self.shift_on(offset).shift for offset in range(-6, 0)], before
        )
        self.assertEqual(self.shift_on(2).source, "default")


class GroupedListTests(WizardFixture):
    def setUp(self):
        super().setUp()
        self.create()

    def test_the_list_groups_by_rotation_then_employee(self):
        response = self.client.get(
            reverse("rotating-shift-request-list"),
            {"nested_fields": ["rotating_shift_id", "employee_id"]},
            **HX,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "generic/nested_group_by_table.html", [t.name for t in response.templates]
        )
        self.assertContains(response, "Morning Night")

    def test_the_nav_opens_grouped_by_the_rotation(self):
        response = self.client.get(reverse("rotating-shift-request-nav"), **HX)
        self.assertEqual(response.status_code, 200)
        self.assertRegex(
            response.content.decode(), r'value="rotating_shift_id"\s*selected'
        )


class ColumnTests(WizardFixture):
    def listing(self):
        return self.client.get(reverse("rotating-shift-request-list"), **HX)

    def test_a_cycle_without_days_shows_its_rhythm_and_the_schedule_week_off(self):
        self.create()
        response = self.listing()
        self.assertContains(response, "Morning → Night · Every 7 Days")
        self.assertContains(response, "Follow Shift Schedule")

    def test_a_cycle_with_week_off_rows_shows_each_step_and_today(self):
        self.create(
            shifts=[self.morning.pk, "off", self.night.pk],
            block_days=["6", "1", "6"],
            start_date=TODAY.isoformat(),
        )
        response = self.listing()
        self.assertContains(response, "Morning (6d) → Week Off (1d) → Night (6d)")
        self.assertContains(response, "From The Shift Cycle")
        self.assertContains(response, "Morning")

    def test_the_old_columns_are_gone(self):
        self.create()
        response = self.listing()
        self.assertNotContains(response, "Rotate after")
        self.assertContains(response, "End Date")

    def test_the_detail_view_shows_the_same_columns(self):
        self.create(
            shifts=[self.morning.pk, "off", self.night.pk], block_days=["6", "1", "6"]
        )
        assign = self.assigns()[0]
        response = self.client.get(
            reverse("rotating-shift-detail-view", kwargs={"pk": assign.pk}), **HX
        )
        self.assertContains(response, "Morning (6d) → Week Off (1d) → Night (6d)")
        self.assertContains(response, "From The Shift Cycle")
