"""The leave forecast the mobile app asks for before a request is sent, and that it agrees with the request itself."""

import datetime

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from rest_framework.test import APIClient

from horilla.testkit import make_company, make_employee, make_user
from leave.models import AvailableLeave, LeaveRequest, LeaveType

URL = "/api/v1/leave/forecast/"


def first_of_next_month(day):
    return (day.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)


def weekday_on_or_after(day):
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    return day


TODAY = datetime.date.today()
RESET = first_of_next_month(TODAY)
BEFORE_RESET = weekday_on_or_after(TODAY + datetime.timedelta(days=1))
AFTER_RESET = weekday_on_or_after(RESET + datetime.timedelta(days=1))
LAST_DAY_BEFORE_RESET = RESET - datetime.timedelta(days=1)


class ForecastApiBase(TestCase):
    total_days = 10
    limit_leave = True

    def setUp(self):
        self.company = make_company("Forecast Api Co")
        self.user = make_user("forecast_api", password="secret123")
        self.employee = make_employee(
            company=self.company, email="forecast_api@test.horilla", user=self.user
        )
        self.leave_type = LeaveType.objects.create(
            name="Forecast Leave",
            payment="paid",
            total_days=self.total_days,
            limit_leave=self.limit_leave,
            reset=True,
            reset_based="monthly",
            reset_day="1",
            carryforward_type="no carryforward",
            carryforward_max=0,
            company_id=self.company,
        )
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def hold(self, available):
        """Gives the employee ``available`` days now, with the next reset on the first of next month."""
        return AvailableLeave.objects.update_or_create(
            employee_id=self.employee,
            leave_type_id=self.leave_type,
            defaults={
                "available_days": available,
                "carryforward_days": 0,
                "total_leave_days": available,
                "reset_date": RESET,
            },
        )[0]

    def forecast(self, start, end=None, **extra):
        query = {
            "leave_type_id": self.leave_type.pk,
            "start_date": start.isoformat(),
            **extra,
        }
        if end is not None:
            query["end_date"] = end.isoformat()
        return self.api.get(URL, query)

    def request_leave(self, start, end=None):
        return self.api.post(
            "/api/v1/leave/user-request/",
            {
                "leave_type_id": self.leave_type.pk,
                "start_date": start.isoformat(),
                "end_date": (end or start).isoformat(),
                "start_date_breakdown": "full_day",
                "end_date_breakdown": "full_day",
                "description": "Forecast",
            },
            format="json",
        )


class ForecastVerdictTests(ForecastApiBase):
    def test_a_leave_that_fits_the_balance_held_now(self):
        self.hold(2)
        body = self.forecast(BEFORE_RESET).json()
        self.assertEqual(body["kind"], "ok_now")
        self.assertEqual(body["requested_days"], 1)
        self.assertEqual(
            (body["balance_now"], body["available"], body["left"]), (2, 2, 1)
        )
        self.assertEqual(body["short_by"], 0)
        self.assertIsNone(body["reset_on"])

    def test_a_leave_after_the_reset_is_taken_from_the_new_balance(self):
        self.hold(0)
        body = self.forecast(AFTER_RESET).json()
        self.assertEqual(body["kind"], "ok_forecast")
        self.assertEqual(body["balance_now"], 0)
        self.assertEqual((body["available"], body["left"]), (10, 9))
        self.assertEqual(body["reset_on"], RESET.isoformat())

    def test_a_leave_that_runs_across_the_reset_is_judged_by_its_end_date(self):
        self.hold(0)
        body = self.forecast(LAST_DAY_BEFORE_RESET, AFTER_RESET).json()
        self.assertEqual(body["kind"], "ok_forecast")
        self.assertEqual(body["reset_on"], RESET.isoformat())

    def test_a_leave_the_balance_cannot_cover_before_any_reset_is_short(self):
        self.hold(0)
        body = self.forecast(BEFORE_RESET).json()
        self.assertEqual(body["kind"], "short")
        self.assertEqual(
            (body["available"], body["short_by"], body["left"]), (0, 1, -1)
        )
        self.assertIsNone(body["reset_on"])

    def test_waiting_requests_of_the_same_cycle_are_held_back(self):
        self.hold(0)
        LeaveRequest(
            employee_id=self.employee,
            leave_type_id=self.leave_type,
            start_date=AFTER_RESET,
            end_date=AFTER_RESET,
            description="waiting",
            status="requested",
        ).save()
        next_day = weekday_on_or_after(AFTER_RESET + datetime.timedelta(days=1))
        body = self.forecast(next_day).json()
        self.assertEqual(body["kind"], "ok_forecast")
        self.assertEqual(body["pending"], 1)
        self.assertEqual((body["available"], body["left"]), (10, 8))

    def test_half_a_day_counts_as_half(self):
        self.hold(2)
        body = self.forecast(
            BEFORE_RESET,
            start_date_breakdown="first_half",
            end_date_breakdown="first_half",
        ).json()
        self.assertEqual(body["requested_days"], 0.5)
        self.assertEqual(body["left"], 1.5)


class ForecastWorkingTests(ForecastApiBase):
    """The computation behind the verdict is for HR and managers, as the web's forecast table is."""

    def hr(self):
        """A client for the same person once they may view leave balances."""
        users = get_user_model().objects
        users.get(pk=self.user.pk).user_permissions.add(
            Permission.objects.get(codename="view_availableleave")
        )
        client = APIClient()
        client.force_authenticate(
            users.get(pk=self.user.pk)
        )  # fetched again: permissions are cached on the object
        return client

    def ask(self, client, start, end=None):
        query = {"leave_type_id": self.leave_type.pk, "start_date": start.isoformat()}
        if end is not None:
            query["end_date"] = end.isoformat()
        return client.get(URL, query).json()

    def test_an_employee_gets_the_verdict_without_the_working(self):
        self.hold(0)
        body = self.forecast(AFTER_RESET).json()
        self.assertEqual(body["kind"], "ok_forecast")
        self.assertIsNone(body["report"])

    def test_hr_gets_the_balance_now_and_each_reset_on_the_way(self):
        self.hold(0)
        report = self.ask(self.hr(), AFTER_RESET)["report"]
        events = [
            (step["event"], step["date"], step["balance"]) for step in report["steps"]
        ]
        self.assertEqual(
            events, [("now", TODAY.isoformat(), 0), ("reset", RESET.isoformat(), 10)]
        )
        self.assertEqual(report["booked"], [])

    def test_a_leave_the_balance_covers_lists_the_reset_for_reference(self):
        self.hold(5)
        body = self.ask(self.hr(), AFTER_RESET)
        self.assertEqual(body["kind"], "ok_now")
        self.assertEqual(body["left_now"], 4)  # still taken from the 5 days held now
        self.assertEqual(
            body["left"], 10
        )  # which the reset then refills (no carryforward)
        self.assertEqual(body["refilled_on"], RESET.isoformat())
        events = [
            (step["event"], step["date"], step["balance"])
            for step in body["report"]["steps"]
        ]
        self.assertEqual(
            events, [("now", TODAY.isoformat(), 5), ("reset", RESET.isoformat(), 10)]
        )

    def test_an_employee_gets_the_refilled_balance_too(self):
        self.hold(5)
        body = self.forecast(AFTER_RESET).json()
        self.assertEqual(
            (body["left_now"], body["left"], body["refilled_on"]),
            (4, 10, RESET.isoformat()),
        )
        self.assertIsNone(body["report"])

    def test_nothing_is_refilled_when_no_reset_comes_first(self):
        self.hold(5)
        body = self.forecast(BEFORE_RESET).json()
        self.assertEqual(
            (body["left_now"], body["left"], body["refilled_on"]), (4, 4, None)
        )

    def test_a_forecasted_leave_refills_nothing_it_is_charged_to_the_new_cycle(self):
        self.hold(0)
        body = self.forecast(AFTER_RESET).json()
        self.assertEqual(
            (body["kind"], body["left"], body["refilled_on"]), ("ok_forecast", 9, None)
        )

    def test_a_leave_before_any_reset_has_only_the_balance_now(self):
        self.hold(5)
        steps = self.ask(self.hr(), BEFORE_RESET)["report"]["steps"]
        self.assertEqual([step["event"] for step in steps], ["now"])

    def test_leave_already_booked_is_listed(self):
        self.hold(10)
        LeaveRequest(
            employee_id=self.employee,
            leave_type_id=self.leave_type,
            start_date=BEFORE_RESET,
            end_date=BEFORE_RESET,
            description="booked",
            status="requested",
        ).save()
        other_day = weekday_on_or_after(BEFORE_RESET + datetime.timedelta(days=1))
        report = self.ask(self.hr(), other_day)["report"]
        self.assertEqual(
            report["booked"],
            [
                {
                    "start_date": BEFORE_RESET.isoformat(),
                    "end_date": BEFORE_RESET.isoformat(),
                    "days": 1,
                    "status": "requested",
                    "forecasted": False,
                }
            ],
        )

    def test_a_reset_that_is_overdue_is_one_step_dated_today(self):
        self.hold(0)
        AvailableLeave.objects.filter(employee_id=self.employee).update(
            reset_date=TODAY - datetime.timedelta(days=40)
        )
        report = self.ask(self.hr(), AFTER_RESET)["report"]
        dates = [step["date"] for step in report["steps"]]
        self.assertTrue(all(date >= TODAY.isoformat() for date in dates), dates)
        self.assertEqual([step["due_now"] for step in report["steps"]], [False, True])

    def test_a_late_reset_carries_the_date_it_was_meant_for(self):
        self.hold(0)
        AvailableLeave.objects.filter(employee_id=self.employee).update(
            reset_date=TODAY - datetime.timedelta(days=40)
        )
        steps = self.ask(self.hr(), AFTER_RESET)["report"]["steps"]
        self.assertEqual(steps[1]["date"], TODAY.isoformat())
        self.assertEqual(
            steps[1]["scheduled"], (TODAY - datetime.timedelta(days=40)).isoformat()
        )
        self.assertEqual(steps[0]["scheduled"], steps[0]["date"])

    def test_a_leave_type_without_a_limit_has_no_working(self):
        self.leave_type.limit_leave = False
        self.leave_type.save()
        self.hold(0)
        self.assertIsNone(self.ask(self.hr(), BEFORE_RESET)["report"])


class UnlimitedForecastTests(ForecastApiBase):
    limit_leave = False

    def test_a_leave_type_without_a_limit_has_nothing_to_run_short_of(self):
        self.hold(0)
        body = self.forecast(BEFORE_RESET).json()
        self.assertFalse(body["limit_leave"])
        self.assertEqual(body["kind"], "ok_now")
        self.assertIsNone(body["left"])


class ForecastAgreesWithTheRequestTests(ForecastApiBase):
    """The answer the app shows is the one the request will get."""

    def test_a_forecasted_leave_is_accepted(self):
        self.hold(0)
        self.assertEqual(self.forecast(AFTER_RESET).json()["kind"], "ok_forecast")
        self.assertEqual(self.request_leave(AFTER_RESET).status_code, 201)

    def test_a_short_leave_is_refused(self):
        self.hold(0)
        self.assertEqual(self.forecast(BEFORE_RESET).json()["kind"], "short")
        self.assertEqual(self.request_leave(BEFORE_RESET).status_code, 400)
        self.assertFalse(LeaveRequest.objects.exists())


class ForecastInputTests(ForecastApiBase):
    def test_a_leave_type_that_is_not_assigned_is_not_found(self):
        self.assertEqual(self.forecast(BEFORE_RESET).status_code, 404)

    def test_the_inputs_are_checked(self):
        self.hold(2)
        self.assertIn(
            "leave_type_id",
            self.api.get(URL, {"start_date": BEFORE_RESET.isoformat()}).json(),
        )
        self.assertIn(
            "start_date",
            self.api.get(URL, {"leave_type_id": self.leave_type.pk}).json(),
        )
        backwards = self.forecast(AFTER_RESET, BEFORE_RESET)
        self.assertEqual(backwards.status_code, 400)
        self.assertIn("end_date", backwards.json())
        self.assertIn(
            "start_date_breakdown",
            self.forecast(BEFORE_RESET, start_date_breakdown="morning").json(),
        )

    def test_the_end_date_defaults_to_the_start(self):
        self.hold(2)
        self.assertEqual(
            self.forecast(BEFORE_RESET).json(),
            self.forecast(BEFORE_RESET, BEFORE_RESET).json(),
        )

    def test_it_needs_a_signed_in_user(self):
        self.hold(2)
        response = APIClient().get(
            URL,
            {
                "leave_type_id": self.leave_type.pk,
                "start_date": BEFORE_RESET.isoformat(),
            },
        )
        self.assertIn(response.status_code, (401, 403))

    def test_it_answers_only_for_the_caller(self):
        self.hold(2)
        colleague_user = make_user("forecast_colleague", password="secret123")
        make_employee(
            company=self.company,
            email="forecast_colleague@test.horilla",
            user=colleague_user,
        )
        colleague = APIClient()
        colleague.force_authenticate(colleague_user)
        response = colleague.get(
            URL,
            {
                "leave_type_id": self.leave_type.pk,
                "start_date": BEFORE_RESET.isoformat(),
            },
        )
        self.assertEqual(response.status_code, 404)
