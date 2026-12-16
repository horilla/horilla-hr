"""The settings page's rotating shift cycles: list, create, edit and forecast."""

from datetime import date, time, timedelta

from django.test import TestCase
from django.urls import reverse

from base.models import RotatingShift, RotatingShiftAssign
from base.tests.test_shift_resolver import WEEKDAYS, make_shift
from horilla.testkit import make_company, make_employee, make_user

HX = {"HTTP_HX_REQUEST": "true"}
ALL_DAYS = WEEKDAYS + ("saturday", "sunday")


class CycleFixture(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        company = make_company("Cycle Co")
        self.user = make_user("cycleadmin", is_superuser=True)
        self.admin = make_employee(
            company=company, email="cycleadmin@test.horilla", user=self.user
        )
        self.morning = make_shift("Morning", ALL_DAYS, time(6, 0), time(14, 0))
        self.night = make_shift("Night", ALL_DAYS, time(22, 0), time(6, 0))
        self.member = make_employee(
            company=company, email="cm@test.horilla", shift=self.morning
        )
        self.client.force_login(self.user)

    def payload(self, **extra):
        values = {
            "name": "Six And Two",
            "unit": "days",
            "shifts": [self.morning.pk, "off", self.night.pk, "off"],
            "block_days": ["6", "2", "6", "2"],
            "weekoff": "none",
            "forecast_weeks": "4",
        }
        values.update(extra)
        return values

    def create(self, **extra):
        return self.client.post(
            reverse("rotating-shift-create"), self.payload(**extra), **HX
        )


class CreateTests(CycleFixture):
    def test_the_form_opens(self):
        response = self.client.get(reverse("rotating-shift-create"), **HX)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Shifts In Order")
        self.assertContains(response, "Week Off")

    def test_a_cycle_is_saved_with_its_week_offs_and_days(self):
        self.create()
        cycle = RotatingShift.objects.get()
        self.assertEqual(
            (cycle.name, cycle.shift1, cycle.shift2),
            ("Six And Two", self.morning, self.night),
        )
        self.assertEqual(
            cycle.rule["cycle"], [self.morning.pk, "off", self.night.pk, "off"]
        )
        self.assertEqual(cycle.rule["block_days"], [6, 2, 6, 2])
        self.assertEqual(cycle.rule["weekoff"], "cycle")

    def test_a_shift_and_a_week_off_is_a_cycle(self):
        self.create(shifts=[self.morning.pk, "off"], block_days=["6", "1"])
        cycle = RotatingShift.objects.get()
        self.assertEqual((cycle.shift1, cycle.shift2), (self.morning, None))

    def test_one_row_is_refused(self):
        self.create(shifts=[self.morning.pk], block_days=[""])
        self.assertEqual(RotatingShift.objects.count(), 0)

    def test_a_name_in_use_is_refused(self):
        self.create()
        response = self.create()
        self.assertContains(response, "already exists")
        self.assertEqual(RotatingShift.objects.count(), 1)

    def test_a_week_off_after_each_shift_can_be_asked_for(self):
        self.create(
            shifts=[self.morning.pk, self.night.pk],
            block_days=["", ""],
            rest_on_change="on",
        )
        self.assertEqual(RotatingShift.objects.get().rule["block_days"], [6, 1, 6, 1])


class ListTests(CycleFixture):
    def test_the_list_shows_each_cycle_with_its_week_off_and_people(self):
        self.create()
        response = self.client.get(reverse("rotating-shift-list"), **HX)
        self.assertContains(
            response, "Morning (6d) → Week Off (2d) → Night (6d) → Week Off (2d)"
        )
        self.assertContains(response, "From The Shift Cycle")
        self.assertContains(response, "People")


class EditTests(CycleFixture):
    def setUp(self):
        super().setUp()
        self.create()
        self.cycle = RotatingShift.objects.get()
        self.url = reverse("rotating-shift-update", kwargs={"pk": self.cycle.pk})

    def test_an_unused_cycle_opens_with_its_rows(self):
        response = self.client.get(self.url, **HX)
        self.assertContains(response, "Six And Two")
        self.assertEqual(
            [row["shift"] for row in response.context["form"].shift_rows],
            [str(self.morning.pk), "off", str(self.night.pk), "off"],
        )

    def test_an_unused_cycle_can_be_changed(self):
        self.client.post(
            self.url,
            self.payload(name="Five And Two", block_days=["5", "2", "5", "2"]),
            **HX,
        )
        self.cycle.refresh_from_db()
        self.assertEqual(
            (self.cycle.name, self.cycle.rule["block_days"]),
            ("Five And Two", [5, 2, 5, 2]),
        )

    def test_a_cycle_given_to_someone_is_not_edited(self):
        RotatingShiftAssign.objects.create(
            employee_id=self.member,
            rotating_shift_id=self.cycle,
            start_date=date.today(),
            valid_from=date.today(),
            next_change_date=date.today(),
            based_on="after",
            rotate_after_day=7,
            from_start=True,
        )
        response = self.client.get(self.url, **HX)
        self.assertContains(response, "Is Used By 1 Rotating Shift Assign")
        self.client.post(self.url, self.payload(name="Other"), **HX)
        self.cycle.refresh_from_db()
        self.assertEqual(self.cycle.name, "Six And Two")


class ForecastTests(CycleFixture):
    def test_it_draws_the_cycle_from_today(self):
        response = self.client.post(
            reverse("rotating-shift-cycle-forecast"), self.payload(), **HX
        )
        forecast = response.context["forecast"]
        cells = [cell for week in forecast["weeks"] for cell in week if cell]
        self.assertEqual(
            [cell["kind"] for cell in cells[:8]], ["shift"] * 6 + ["off"] * 2
        )

    def test_a_single_shift_is_drawn(self):
        response = self.client.post(
            reverse("rotating-shift-cycle-forecast"),
            self.payload(shifts=[self.morning.pk], block_days=["6"]),
            **HX,
        )
        self.assertIn("forecast", response.context)

    def test_it_says_what_is_missing(self):
        response = self.client.post(
            reverse("rotating-shift-cycle-forecast"),
            self.payload(shifts=[""], block_days=[""]),
            **HX,
        )
        self.assertContains(response, "Complete These To See The Forecast")


class SidebarTests(CycleFixture):
    def test_settings_sidebar_lists_the_cycles_page(self):
        response = self.client.get(reverse("rotating-shift-view"))
        self.assertContains(response, "Rotating Shift Cycles")
        self.assertContains(response, reverse("rotating-shift-view"))
