"""Policy attachments, disciplinary actions and bonus points."""

import datetime
import json

from auditlog.models import LogEntry
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from employee.models import (
    Actiontype,
    BonusPoint,
    DisciplinaryAction,
    Policy,
    PolicyMultipleFile,
)
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


class RecordsCase(SecurityProofCase):
    def grant(self, persona, *codenames):
        self.users[persona].user_permissions.add(
            *Permission.objects.filter(codename__in=codenames)
        )

    def web(self, persona, name, *args, query="", **data):
        return self.client_as(persona).post(
            reverse(name, args=args) + query, data, **self.HTMX
        )

    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_as(None), method)(
            path,
            json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def notes(self, record):
        return (
            LogEntry.objects.get_for_object(record)
            .filter(changes__has_key="Decision on the own request")
            .count()
        )


class PolicyAttachmentTests(RecordsCase):
    def policy(self, title):
        policy = Policy.objects.create(title=title, body="Body of the policy")
        item = PolicyMultipleFile.objects.create(
            attachment=SimpleUploadedFile("rules.pdf", b"abc")
        )
        policy.attachments.add(item)
        return policy, item

    def test_only_attachments_of_the_named_policy_are_removed(self):
        policy, own = self.policy("Travel")
        _other, foreign = self.policy("Safety")
        self.web(
            "hr_manager",
            "remove-attachment-policy",
            query=f"?policy_id={policy.pk}&ids={own.pk}&ids={foreign.pk}",
        )
        self.assertFalse(PolicyMultipleFile.objects.filter(pk=own.pk).exists())
        self.assertTrue(PolicyMultipleFile.objects.filter(pk=foreign.pk).exists())


class DisciplinaryActionTests(RecordsCase):
    def setUp(self):
        self.suspension = Actiontype.objects.create(
            title="Suspension", action_type="suspension", block_option=True
        )

    def action(self, *employees):
        action = DisciplinaryAction.objects.create(
            action=self.suspension, description="x", start_date=TODAY
        )
        action.employee_id.set(employees)
        return action

    def block(self, employee):
        account = employee.employee_user_id
        type(account).objects.filter(pk=account.pk).update(is_active=False)

    def active(self, employee):
        account = employee.employee_user_id
        return type(account).objects.get(pk=account.pk).is_active

    def ways(self, action, employee):
        return (
            ("delete", lambda: self.web("hr_manager", "delete-actions", action.pk)),
            (
                "remove the employee",
                lambda: self.web(
                    "hr_manager",
                    "remove-employee-disciplinary-action",
                    action.pk,
                    employee.pk,
                ),
            ),
        )

    def test_a_login_with_more_rights_is_not_unblocked(self):
        for index in range(2):
            action = self.action(self.superuser)
            self.block(self.superuser)
            label, call = self.ways(action, self.superuser)[index]
            with self.subTest(way=label):
                call()
                self.assertFalse(self.active(self.superuser))
                self.assertTrue(
                    DisciplinaryAction.objects.filter(pk=action.pk).exists()
                )

    def test_an_ordinary_login_is_unblocked(self):
        for index in range(2):
            action = self.action(self.report)
            self.block(self.report)
            label, call = self.ways(action, self.report)[index]
            with self.subTest(way=label):
                call()
                self.assertTrue(self.active(self.report))
                self.assertFalse(
                    DisciplinaryAction.objects.filter(pk=action.pk).exists()
                )

    def test_the_api_asks_for_the_permission_of_the_action(self):
        self.grant("employee", "add_disciplinaryaction")
        action = self.action(self.report)
        path = f"/api/employee/disciplinary-action/{action.pk}/"
        self.api("employee", "delete", path)
        self.assertTrue(DisciplinaryAction.objects.filter(pk=action.pk).exists())
        self.api("hr_manager", "delete", path)
        self.assertFalse(DisciplinaryAction.objects.filter(pk=action.pk).exists())


class AccountPointsTests(RecordsCase):
    def points(self, employee):
        return BonusPoint.objects.entire().get(employee_id=employee).points

    def give(self, persona, employee, points):
        return self.web(
            persona, "add-bonus-points", employee.pk, points=points, reason="Good work"
        )

    def setUp(self):
        # The points rows do not have the numbers of the employees.
        owners = [row.employee_id for row in BonusPoint.objects.entire()]
        BonusPoint.objects.entire().delete()
        for index, owner in enumerate(owners):
            BonusPoint.objects.create(id=50000 + index, employee_id=owner)

    def test_the_named_employee_gets_the_points(self):
        for persona in ("manager_of_one", "hr_manager"):
            before = self.points(self.report)
            with self.subTest(persona=persona):
                self.give(persona, self.report, 25)
                self.assertEqual(self.points(self.report), before + 25)
        self.assertEqual(self.points(self.manager), 0)

    def test_points_are_not_given_to_oneself(self):
        self.give("hr_manager", self.hr, 25)
        self.assertEqual(self.points(self.hr), 0)

    def test_a_superuser_may_and_it_is_recorded(self):
        self.give("superuser", self.superuser, 25)
        self.assertEqual(self.points(self.superuser), 25)
        self.assertEqual(
            self.notes(BonusPoint.objects.get(employee_id=self.superuser)), 1
        )

    def test_amounts_have_limits(self):
        self.give("hr_manager", self.report, 40)
        for persona, points in (
            ("manager_of_one", -10),
            ("manager_of_one", 0),
            ("manager_of_one", 10**8),
            ("hr_manager", 10**8),
            ("hr_manager", -41),
        ):
            with self.subTest(persona=persona, points=points):
                self.give(persona, self.report, points)
                self.assertEqual(self.points(self.report), 40)
        # A correction stays possible with the permission to change points.
        self.give("hr_manager", self.report, -10)
        self.assertEqual(self.points(self.report), 30)


class PerformancePointsTests(RecordsCase):
    API = "/api/pms/employee-bonus-point/"

    def points(self, employee):
        return BonusPoint.objects.entire().get(employee_id=employee).points

    def form(self, persona, employee, points, record=None):
        body = {"employee_id": employee.pk, "bonus_point": points, "based_on": "Sales"}
        if record:
            return self.web(persona, "update-employee-bonus-point", record.pk, **body)
        return self.web(persona, "create-employee-bonus-point", **body)

    def by_api(self, persona, employee, points, record=None):
        body = {
            "employee_id_write": employee.pk,
            "bonus_point": points,
            "based_on": "Sales",
        }
        if record:
            return self.api(persona, "put", f"{self.API}{record.pk}/", body)
        return self.api(persona, "post", self.API, body)

    def ways(self):
        return (("form", self.form), ("api", self.by_api))

    def test_points_are_not_given_to_oneself(self):
        for label, send in self.ways():
            with self.subTest(way=label):
                send("hr_manager", self.hr, 25)
                self.assertEqual(self.points(self.hr), 0)

    def test_somebody_else_gets_them(self):
        for label, send in self.ways():
            before = self.points(self.report)
            with self.subTest(way=label):
                send("hr_manager", self.report, 25)
                self.assertEqual(self.points(self.report), before + 25)

    def test_a_superuser_may_and_it_is_recorded(self):
        from pms.models import EmployeeBonusPoint

        for label, send in self.ways():
            with self.subTest(way=label):
                EmployeeBonusPoint.objects.entire().delete()
                before = self.points(self.superuser)
                send("superuser", self.superuser, 25)
                self.assertEqual(self.points(self.superuser), before + 25)
                record = EmployeeBonusPoint.objects.get(employee_id=self.superuser)
                self.assertEqual(self.notes(record), 1)

    def test_amounts_have_limits(self):
        for label, send in self.ways():
            for points in (-5, 0, 10**8):
                with self.subTest(way=label, points=points):
                    send("hr_manager", self.report, points)
                    self.assertEqual(self.points(self.report), 0)

    def test_an_edit_pays_the_difference(self):
        from pms.models import EmployeeBonusPoint

        for label, send in self.ways():
            with self.subTest(way=label):
                record = EmployeeBonusPoint.objects.create(
                    employee_id=self.report, bonus_point=20, based_on="Sales"
                )
                paid = self.points(self.report)
                send("hr_manager", self.report, 20, record)
                self.assertEqual(self.points(self.report), paid)
                send("hr_manager", self.report, 30, record)
                self.assertEqual(self.points(self.report), paid + 10)
                send("hr_manager", self.colleague, 30, record)
                self.assertEqual(self.points(self.report), paid - 20)
                self.assertGreaterEqual(self.points(self.colleague), 30)
