"""Performance: who reports progress, who closes a review, and points paid once."""

import datetime

from auditlog.models import LogEntry
from django.urls import reverse

from employee.models import BonusPoint
from horilla.tests.security.test_records_and_api import api_client
from horilla.tests.security.test_release_b2_work_pms import WorkPmsCase
from pms.models import BonusPointSetting, EmployeeBonusPoint, EmployeeObjective


class ProgressTests(WorkPmsCase):
    """``colleague`` works on the objective, ``manager`` manages it."""

    def setUp(self):
        super().setUp()
        self.objective_row, self.own, _comment = self.objective()
        self.item = self.employee_key_result(self.own)

    def switch(self, state):
        type(self.objective_row).objects.filter(pk=self.objective_row.pk).update(
            self_employee_progress_update=state
        )

    def ways(self):
        """(label, call, read the value, value after the change)"""

        def objective():
            return EmployeeObjective.objects.get(pk=self.own.pk).status

        def value():
            self.item.refresh_from_db()
            return self.item.current_value

        def status():
            self.item.refresh_from_db()
            return self.item.status

        item, own = self.item.pk, self.own.pk
        return (
            (
                "objective-detailed-view-objective-status",
                {"objective_status": "Closed"},
                {"id": own},
                objective,
                "Closed",
            ),
            (
                "objective-detailed-view-key-result-status",
                {"key_result_status": "On Track"},
                {"obj_id": own, "kr_id": item},
                status,
                "On Track",
            ),
            (
                "objective-detailed-view-current-value",
                {"current_value": 60},
                {"kr_id": item},
                value,
                60,
            ),
            (
                "change-employee-objective-status",
                {"empObjId": own, "status": "Closed"},
                {},
                objective,
                "Closed",
            ),
            (
                "employee-keyresult-update-status",
                {"key_result_status": "On Track"},
                {"kr_id": item},
                status,
                "On Track",
            ),
            (
                "key-result-current-value-update",
                {"emp_key_result_id": item, "current_value": 60},
                {},
                value,
                60,
            ),
        )

    def reset(self):
        EmployeeObjective.objects.filter(pk=self.own.pk).update(status="Not Started")
        type(self.item).objects.filter(pk=self.item.pk).update(
            status="Not Started", current_value=40
        )

    def reaches(self, persona, switch):
        self.switch(switch)
        done = {}
        for name, data, kwargs, read, after in self.ways():
            self.reset()
            self.post(persona, name, data, **kwargs)
            done[name] = read() == after
        return done

    def test_the_switch_decides_for_the_owner_on_every_route(self):
        self.assertEqual(set(self.reaches("colleague", False).values()), {False})
        self.assertEqual(set(self.reaches("colleague", True).values()), {True})

    def test_manager_and_permission_do_not_need_the_switch(self):
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                self.assertEqual(set(self.reaches(persona, False).values()), {True})

    def test_somebody_else_does_not_report(self):
        self.assertEqual(set(self.reaches("employee", True).values()), {False})

    def test_the_controls_follow_the_rule(self):
        from django.contrib.sessions.backends.db import SessionStore
        from django.test import RequestFactory

        from horilla.horilla_middlewares import _thread_locals

        before = getattr(_thread_locals, "request", None)
        self.addCleanup(setattr, _thread_locals, "request", before)
        for persona, switch, offered in (
            ("colleague", False, False),
            ("colleague", True, True),
            ("manager_of_one", False, True),
        ):
            self.switch(switch)
            request = RequestFactory().get("/")
            request.session = SessionStore()
            request.session.create()
            request.user = type(self.users[persona]).objects.get(
                pk=self.users[persona].pk
            )
            _thread_locals.request = request
            own = EmployeeObjective.objects.get(pk=self.own.pk)
            item = type(self.item).objects.get(pk=self.item.pk)
            for html in (
                own.status_col(),
                item.status_col(),
                str(item.get_current_value_col()),
            ):
                with self.subTest(persona=persona, switch=switch, html=html[:40]):
                    self.assertEqual("<select" in html or "<input" in html, offered)

    def test_unknown_status_and_value_are_refused(self):
        self.post(
            "manager_of_one",
            "change-employee-objective-status",
            {"empObjId": self.own.pk, "status": "made-up"},
        )
        self.own.refresh_from_db()
        self.assertNotEqual(self.own.status, "made-up")
        for value in ("abc", "", "-5"):
            with self.subTest(value=value):
                self.post(
                    "manager_of_one",
                    "objective-detailed-view-current-value",
                    {"current_value": value},
                    kr_id=self.item.pk,
                )
                self.item.refresh_from_db()
                self.assertGreaterEqual(self.item.current_value, 0)


class OwnReviewTests(WorkPmsCase):
    """``colleague`` is under review, ``manager`` leads the review."""

    def setUp(self):
        super().setUp()
        self.review, _question = self.feedback()

    def stored(self):
        self.review.refresh_from_db()
        return self.review.status

    def close(self, persona):
        self.post(
            persona,
            "feedback-detailed-view-status",
            {"feedback_status": "Closed"},
            id=self.review.pk,
        )

    def by_api(self, user, **data):
        return api_client(user).put(
            f"/api/pms/feedback/{self.review.pk}/", data, format="json"
        )

    def test_the_person_under_review_does_not_close_it(self):
        self.close("colleague")
        self.assertEqual(self.stored(), "Not Started")
        self.grant("colleague", "change_feedback")
        self.close("colleague")
        self.assertEqual(self.stored(), "Not Started")
        self.by_api(self.colleague_user, status="Closed")
        self.assertEqual(self.stored(), "Not Started")

    def test_the_manager_closes_it(self):
        for persona in ("manager_of_one", "hr_manager"):
            with self.subTest(persona=persona):
                type(self.review).objects.filter(pk=self.review.pk).update(
                    status="Not Started"
                )
                self.close(persona)
                self.assertEqual(self.stored(), "Closed")

    def test_the_api_changes_a_review_of_somebody_else(self):
        response = self.by_api(self.hr_user, status="Closed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.stored(), "Closed")

    def test_a_superuser_may_and_it_is_recorded(self):
        type(self.review).objects.filter(pk=self.review.pk).update(
            employee_id=self.superuser
        )
        self.close("superuser")
        self.assertEqual(self.stored(), "Closed")
        self.assertEqual(
            LogEntry.objects.get_for_object(self.review)
            .filter(changes__has_key="Decision on the own request")
            .count(),
            1,
        )


class ClosingPointsTests(WorkPmsCase):
    """Points for closing are paid once for one record."""

    def setUp(self):
        super().setUp()
        self.objective_row, self.own, _comment = self.objective()
        self.rule = BonusPointSetting(
            model="pms.models.EmployeeObjective",
            applicable_for="owner",
            bonus_for="Closed",
            field_1="complition_date",
            conditions="<=",
            field_2="end_date",
            points=500,
        )

    def pay(self):
        row = EmployeeObjective.objects.get(pk=self.own.pk)
        self.rule.create_employee_bonus(
            row.employee_id, datetime.date.today(), row.end_date, row
        )

    def points(self):
        return BonusPoint.objects.entire().get(employee_id=self.colleague).points

    def test_a_new_title_does_not_pay_again(self):
        self.pay()
        self.assertEqual(self.points(), 500)
        self.pay()
        self.assertEqual(self.points(), 500)
        self.objective_row.title = "Q1 revenue, second name"
        self.objective_row.save()
        self.pay()
        self.assertEqual(self.points(), 500)

    def test_points_paid_before_are_recognised(self):
        """Rows from earlier versions carry the title instead of the record."""
        EmployeeBonusPoint.objects.create(
            employee_id=self.colleague,
            based_on=f"Closing {self.own}",
            instance=str(self.own),
            bonus_point=500,
        )
        self.assertEqual(self.points(), 500)
        self.pay()
        self.assertEqual(self.points(), 500)

    def test_another_objective_pays_too(self):
        self.pay()
        second = type(self.objective_row).objects.create(
            title="Q2 revenue", description="d", duration=30
        )
        self.own = EmployeeObjective.objects.create(
            objective_id=second,
            employee_id=self.colleague,
            start_date=self.own.start_date,
            end_date=self.own.end_date,
        )
        self.pay()
        self.assertEqual(self.points(), 1000)
