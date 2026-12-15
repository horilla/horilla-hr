"""The calendar screen's roster: published days only, the shift's times, week offs, and the range limits."""

from datetime import date, time, timedelta

from django.test import TestCase
from rest_framework.test import APIClient

from base.models import EmployeeShift, Roster
from horilla.horilla_middlewares import set_selected_company
from horilla.testkit import make_company, make_employee, make_shift, make_user

URL = "/api/v1/mobile/roster/"
# A Monday, far enough ahead that no demo holiday lands on it.
MONDAY = date(2031, 3, 3)


class MobileRosterTests(TestCase):
    def setUp(self):
        set_selected_company(None)
        self.company = make_company("Roster Co")
        self.user = make_user("roster_user")
        self.shift = make_shift(
            "Day", days=["monday", "tuesday", "wednesday", "thursday", "friday"]
        )
        self.employee = make_employee(
            company=self.company,
            email="roster@test.horilla",
            user=self.user,
            shift=self.shift,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def days(self, start, end):
        response = self.client.get(
            URL, {"start": start.isoformat(), "end": end.isoformat()}
        )
        self.assertEqual(response.status_code, 200, response.content)
        return {row["date"]: row for row in response.json()["days"]}

    def test_requires_authentication(self):
        self.assertEqual(APIClient().get(URL).status_code, 401)

    def test_default_shift_gives_its_times_and_the_weekend_is_off(self):
        days = self.days(MONDAY, MONDAY + timedelta(days=6))
        self.assertEqual(len(days), 7)
        monday = days[MONDAY.isoformat()]
        self.assertEqual(
            (monday["kind"], monday["start"], monday["end"]),
            ("working", "09:00", "18:00"),
        )
        self.assertEqual(monday["shift"], "Day")
        self.assertEqual(
            days[(MONDAY + timedelta(days=5)).isoformat()]["kind"], "week_off"
        )

    def test_published_row_overrides_the_default_shift(self):
        night = EmployeeShift.objects.create(employee_shift="Night")
        Roster.objects.create(
            employee=self.employee,
            date=MONDAY,
            shift=night,
            start_time=time(22, 0),
            end_time=time(6, 0),
            is_published=True,
        )
        monday = self.days(MONDAY, MONDAY)[MONDAY.isoformat()]
        self.assertEqual(
            (monday["shift"], monday["start"], monday["end"]),
            ("Night", "22:00", "06:00"),
        )
        self.assertTrue(monday["is_night"])

    def test_draft_row_is_not_shown(self):
        night = EmployeeShift.objects.create(employee_shift="Night")
        Roster.objects.create(
            employee=self.employee, date=MONDAY, shift=night, is_published=False
        )
        self.assertEqual(self.days(MONDAY, MONDAY)[MONDAY.isoformat()]["shift"], "Day")

    def test_published_day_off_is_a_week_off(self):
        Roster.objects.create(
            employee=self.employee, date=MONDAY, is_off=True, is_published=True
        )
        self.assertEqual(
            self.days(MONDAY, MONDAY)[MONDAY.isoformat()]["kind"], "week_off"
        )

    def test_other_employees_rows_are_not_shown(self):
        other = make_employee(
            company=self.company, email="other@test.horilla", shift=self.shift
        )
        Roster.objects.create(
            employee=other, date=MONDAY, is_off=True, is_published=True
        )
        self.assertEqual(
            self.days(MONDAY, MONDAY)[MONDAY.isoformat()]["kind"], "working"
        )

    def test_defaults_to_four_weeks_from_today(self):
        response = self.client.get(URL)
        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["start"], date.today().isoformat())
        self.assertEqual(len(body["days"]), 28)

    def test_bad_range_is_refused(self):
        for params in (
            {"start": "not-a-date"},
            {"start": "2031-03-10", "end": "2031-03-03"},
            {"start": "2031-01-01", "end": "2031-06-01"},
        ):
            self.assertEqual(self.client.get(URL, params).status_code, 400, params)
