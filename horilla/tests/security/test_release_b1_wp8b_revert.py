"""
A history revert goes through the edit form of the record and asks for the
permission of that form. A model without such a rule cannot be reverted.
"""

import datetime

from django.contrib.auth.models import Permission
from django.urls import reverse

from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()


def grant(user, codename):
    user.user_permissions.add(Permission.objects.get(codename=codename))


class HistoryRevertTests(SecurityProofCase):
    def _bonus(self):
        from employee.models import BonusPoint

        bonus, _created = BonusPoint.objects.get_or_create(employee_id=self.colleague)
        bonus.points = 50
        bonus.reason = "earned"
        bonus.save()
        bonus.points = 5
        bonus.reason = "redeemed 45"
        bonus.save()
        old = [row for row in bonus.history.all() if row.points == 50][-1]
        url = (
            reverse(
                "history-revert",
                kwargs={"pk": bonus.pk, "history_id": old.history_id},
            )
            + "?model=employee.BonusPoint"
        )
        return bonus, url

    def _key_result(self):
        from pms.models import (
            EmployeeKeyResult,
            EmployeeObjective,
            KeyResult,
            Objective,
        )

        objective = Objective.objects.create(
            title="WP8 objective", duration=30, company_id=self.company_a
        )
        library = KeyResult.objects.create(
            title="WP8 key result",
            progress_type="#",
            target_value=100,
            duration=30,
            company_id=self.company_a,
        )
        employee_objective = EmployeeObjective.objects.create(
            objective_id=objective,
            employee_id=self.colleague,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        key_result = EmployeeKeyResult.objects.create(
            employee_objective_id=employee_objective,
            key_result_id=library,
            key_result="WP8 key result",
            progress_type="#",
            start_value=0,
            current_value=10,
            target_value=100,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        key_result.current_value = 60
        key_result.save()
        return key_result

    def _revert_url(self, key_result, current_value):
        old = [
            row
            for row in key_result.history.all()
            if row.current_value == current_value
        ][-1]
        return (
            reverse(
                "history-revert",
                kwargs={"pk": key_result.pk, "history_id": old.history_id},
            )
            + "?model=pms.EmployeeKeyResult"
        )

    def test_a_model_without_a_revert_rule_is_refused(self):
        bonus, url = self._bonus()
        grant(self.manager_user, "change_bonuspoint")
        for persona in ("manager_of_one", "superuser"):
            self.client_as(persona).post(url, **self.HTMX)
            bonus.refresh_from_db()
            self.assertEqual((bonus.points, bonus.reason), (5, "redeemed 45"), persona)

    def test_key_result_revert_needs_the_permission_of_its_form(self):
        key_result = self._key_result()
        url = self._revert_url(key_result, 10)
        grant(self.manager_user, "view_employeekeyresult")
        for persona in ("employee", "colleague", "manager_of_one"):
            self.client_as(persona).post(url, **self.HTMX)
            key_result.refresh_from_db()
            self.assertEqual(key_result.current_value, 60, persona)

    def test_key_result_revert_works_for_the_holder_of_the_change_permission(self):
        key_result = self._key_result()
        url = self._revert_url(key_result, 10)
        grant(self.hr_user, "change_employeekeyresult")
        response = self.client_as("hr_manager").post(url, **self.HTMX)
        self.assertEqual(response.status_code, 200)
        key_result.refresh_from_db()
        self.assertEqual(key_result.current_value, 10)

    def test_revert_is_refused_when_the_form_rejects_the_old_values(self):
        key_result = self._key_result()
        url = self._revert_url(key_result, 10)
        # The edit form asks for a key result; this old row has none.
        old = [row for row in key_result.history.all() if row.current_value == 10][-1]
        type(old).objects.filter(history_id=old.history_id).update(key_result_id=None)
        self.client_as("superuser").post(url, **self.HTMX)
        key_result.refresh_from_db()
        self.assertEqual(key_result.current_value, 60)

    def _snapshot_in_another_objective(self, key_result):
        """Make the old row of the key result point at a second objective."""
        from pms.models import EmployeeObjective

        elsewhere = EmployeeObjective.objects.create(
            objective_id=key_result.employee_objective_id.objective_id,
            employee_id=self.report,
            start_date=TODAY,
            end_date=TODAY + datetime.timedelta(days=30),
        )
        old = [row for row in key_result.history.all() if row.current_value == 10][-1]
        type(old).objects.filter(history_id=old.history_id).update(
            employee_objective_id=elsewhere
        )
        return elsewhere

    def test_revert_never_moves_a_key_result_to_another_objective(self):
        for persona in ("hr_manager", "superuser"):
            key_result = self._key_result()
            home = key_result.employee_objective_id_id
            elsewhere = self._snapshot_in_another_objective(key_result)
            grant(self.hr_user, "change_employeekeyresult")
            self.client_as(persona).post(self._revert_url(key_result, 10), **self.HTMX)
            key_result.refresh_from_db()
            self.assertEqual(key_result.current_value, 10, persona)
            self.assertEqual(key_result.employee_objective_id_id, home, persona)
            self.assertNotEqual(home, elsewhere.pk)

    def test_every_revert_rule_names_its_fixed_fields(self):
        from horilla_audit.revert import REVERT_RULES, RevertRule

        with self.assertRaises(TypeError):
            RevertRule(form="x.Form", allowed="x.allowed")
        for label, rule in REVERT_RULES.items():
            self.assertIsInstance(rule.fixed, tuple, label)

    def test_snapshot_of_another_record_is_refused(self):
        first = self._key_result()
        second = self._key_result()
        old = [row for row in first.history.all() if row.current_value == 10][-1]
        url = (
            reverse(
                "history-revert",
                kwargs={"pk": second.pk, "history_id": old.history_id},
            )
            + "?model=pms.EmployeeKeyResult"
        )
        type(second).objects.filter(pk=second.pk).update(current_value=77)
        self.client_as("superuser").post(url, **self.HTMX)
        second.refresh_from_db()
        self.assertEqual(second.current_value, 77)
