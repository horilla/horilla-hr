"""Creating and editing a shift together with its weekly schedule."""

from datetime import time

from django.test import TestCase
from django.urls import reverse

from base.models import EmployeeShift, EmployeeShiftDay, EmployeeShiftSchedule
from base.tests.test_shift_resolver import WEEKDAYS, make_shift
from horilla.testkit import make_company, make_employee, make_user

HX = {"HTTP_HX_REQUEST": "true"}
WEEK = WEEKDAYS + ("saturday", "sunday")


class ShiftWizardFixture(TestCase):
    def setUp(self):
        self.client.raise_request_exception = False
        company = make_company("Shift Co")
        self.user = make_user("shiftadmin", is_superuser=True)
        make_employee(company=company, email="shiftadmin@test.horilla", user=self.user)
        self.days = {
            name: EmployeeShiftDay.objects.get_or_create(day=name)[0] for name in WEEK
        }
        self.client.force_login(self.user)
        self.url = reverse("employee-shift-create-view")

    def row(self, index, days, start="09:00", end="18:00", **extra):
        prefix = f"row-{index}-"
        values = {
            prefix + "days": [self.days[name].pk for name in days],
            prefix + "start_time": start,
            prefix + "end_time": end,
            prefix + "minimum_working_hour": "08:15",
        }
        values.update({prefix + key: value for key, value in extra.items()})
        return values

    def payload(self, rows, **extra):
        values = {
            "employee_shift": "Office",
            "row_ids": [str(i) for i in range(len(rows))],
        }
        for index, row in enumerate(rows):
            values.update(self.row(index, **row))
        values.update(extra)
        return values

    def create(self, rows=None, **extra):
        rows = rows if rows is not None else [{"days": WEEKDAYS}]
        return self.client.post(self.url, self.payload(rows, **extra), **HX)


class CreateTests(ShiftWizardFixture):
    def test_the_form_opens_with_three_steps_and_a_default_row(self):
        response = self.client.get(self.url, **HX)
        self.assertEqual(response.status_code, 200)
        for label in ("Shift Details", "Weekly Schedule", "Review", "Weekly Overview"):
            self.assertContains(response, label)
        self.assertContains(response, 'name="row_ids"')

    def test_a_shift_and_its_schedule_are_created_together(self):
        self.create()
        shift = EmployeeShift.objects.get(employee_shift="Office")
        schedules = EmployeeShiftSchedule.objects.filter(shift_id=shift)
        self.assertEqual({schedule.day.day for schedule in schedules}, set(WEEKDAYS))
        self.assertEqual(schedules.first().start_time, time(9, 0))
        self.assertEqual(schedules.first().end_time, time(18, 0))

    def test_days_with_different_timings_make_separate_rows(self):
        self.create(
            [
                {"days": WEEKDAYS},
                {"days": ("saturday",), "start": "09:00", "end": "13:00"},
            ]
        )
        saturday = EmployeeShiftSchedule.objects.get(day__day="saturday")
        self.assertEqual(saturday.end_time, time(13, 0))
        self.assertEqual(EmployeeShiftSchedule.objects.count(), 6)

    def test_a_night_shift_may_end_after_midnight(self):
        self.create(
            [
                {
                    "days": WEEKDAYS,
                    "start": "22:00",
                    "end": "06:00",
                    "is_night_shift": "on",
                }
            ]
        )
        schedule = EmployeeShiftSchedule.objects.first()
        self.assertTrue(schedule.is_night_shift)
        self.assertEqual(schedule.end_time, time(6, 0))

    def test_cross_day_is_worked_out_from_the_times(self):
        self.create([{"days": WEEKDAYS, "start": "22:00", "end": "06:00"}])
        self.assertTrue(EmployeeShiftSchedule.objects.first().is_night_shift)

    def test_a_posted_flag_cannot_make_a_same_day_shift_cross_day(self):
        self.create(
            [
                {
                    "days": WEEKDAYS,
                    "start": "09:00",
                    "end": "18:00",
                    "is_night_shift": "on",
                }
            ]
        )
        self.assertFalse(EmployeeShiftSchedule.objects.first().is_night_shift)

    def test_the_cross_day_box_is_disabled_and_not_posted(self):
        response = self.client.get(
            reverse("employee-shift-create-view"), HTTP_HX_REQUEST="true"
        )
        self.assertContains(response, "Cross Day")
        self.assertNotContains(response, "The End Time Is Before The Start Time")
        self.assertNotContains(response, "is_night_shift")

    def refused(self, rows=None, **extra):
        response = self.create(rows, **extra)
        self.assertEqual(EmployeeShift.objects.count(), 0)
        return response

    def test_a_name_is_needed(self):
        self.refused(employee_shift="")

    def test_a_day_cannot_be_in_two_schedules(self):
        response = self.refused(
            [{"days": WEEKDAYS}, {"days": ("monday",), "start": "10:00"}]
        )
        self.assertContains(response, "already in another schedule")

    def test_a_row_needs_a_day(self):
        response = self.refused([{"days": ()}])
        self.assertContains(response, "Choose at least one day.")

    def test_the_start_and_end_cannot_match(self):
        response = self.refused([{"days": WEEKDAYS, "start": "09:00", "end": "09:00"}])
        self.assertContains(response, "cannot be the same")

    def test_a_schedule_is_needed(self):
        response = self.client.post(self.url, {"employee_shift": "Office"}, **HX)
        self.assertContains(response, "Add at least one schedule")
        self.assertEqual(EmployeeShift.objects.count(), 0)

    def test_the_automatic_check_out_cannot_come_before_the_end(self):
        response = self.refused(
            [{"days": WEEKDAYS, "auto_out": "on", "auto_time": "17:00"}]
        )
        self.assertContains(response, "cannot be earlier")

    def test_a_bad_minimum_is_refused(self):
        response = self.refused([{"days": WEEKDAYS, "minimum_working_hour": "abc"}])
        self.assertContains(response, "must look like")


class UpdateTests(ShiftWizardFixture):
    def setUp(self):
        super().setUp()
        self.shift = make_shift("Office", WEEKDAYS)
        EmployeeShiftSchedule.objects.create(
            day=self.days["saturday"],
            shift_id=self.shift,
            start_time=time(9, 0),
            end_time=time(13, 0),
            minimum_working_hour="04:00",
        )
        self.url = reverse("employee-shift-update-view", kwargs={"pk": self.shift.pk})

    def test_the_form_groups_days_that_share_timings(self):
        response = self.client.get(self.url, **HX)
        self.assertEqual(response.context["form"].rows.__len__(), 2)

    def test_the_schedule_is_replaced_by_the_rows(self):
        self.client.post(
            self.url,
            self.payload(
                [{"days": ("monday", "tuesday"), "start": "08:00", "end": "16:00"}]
            ),
            **HX,
        )
        schedules = EmployeeShiftSchedule.objects.filter(shift_id=self.shift)
        self.assertEqual({s.day.day for s in schedules}, {"monday", "tuesday"})
        self.assertEqual(schedules.first().start_time, time(8, 0))

    def test_the_shift_is_renamed(self):
        self.client.post(
            self.url,
            self.payload([{"days": WEEKDAYS}], employee_shift="Head Office"),
            **HX,
        )
        self.shift.refresh_from_db()
        self.assertEqual(self.shift.employee_shift, "Head Office")

    def test_an_unknown_shift_is_not_found(self):
        response = self.client.get(
            reverse("employee-shift-update-view", kwargs={"pk": 99999}), **HX
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "shiftWizardForm")


class WeekOffNoteTests(ShiftWizardFixture):
    def test_the_schedule_step_explains_which_week_off_wins(self):
        response = self.client.get(self.url, **HX)
        self.assertContains(response, "How Week Offs Work")
        self.assertContains(response, "Which Week Off Wins")
        self.assertContains(response, "Scheduling Every Day And Still Having Week Offs")
        self.assertContains(response, reverse("company-leaves-view"))
