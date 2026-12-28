"""The shared rule: nobody decides on an own request, a superuser's decision is recorded."""

import datetime

from auditlog.models import LogEntry
from django.contrib.auth.models import AnonymousUser, Permission

from asset.models import AssetCategory, AssetRequest
from base.models import WorkType, WorkTypeRequest
from employee.models import Employee
from horilla.methods import is_choice
from horilla.own_request import decide, is_own_request, may_decide, without_own
from horilla.tests.security.base import SecurityProofCase
from horilla_auth.models import HorillaUser


class OwnRequestTests(SecurityProofCase):
    def setUp(self):
        self.kind = WorkType.objects.create(work_type="Remote")

    def request_of(self, employee):
        return WorkTypeRequest.objects.create(
            employee_id=employee,
            work_type_id=self.kind,
            requested_date=datetime.date(2027, 3, 1),
        )

    def notes(self, record):
        return list(
            LogEntry.objects.get_for_object(record)
            .filter(changes__has_key="Decision on the own request")
            .values_list("actor", flat=True)
        )

    def test_the_permission_does_not_open_the_own_request(self):
        user = HorillaUser.objects.get(pk=self.users["colleague"].pk)
        user.user_permissions.add(*Permission.objects.all())
        user = HorillaUser.objects.get(pk=user.pk)
        own, foreign = self.request_of(self.colleague), self.request_of(self.other)
        self.assertTrue(user.has_perm("base.approve_worktyperequest"))
        self.assertFalse(may_decide(user, own))
        self.assertFalse(decide(user, own))
        self.assertTrue(decide(user, foreign))
        self.assertEqual(self.notes(own) + self.notes(foreign), [])

    def test_a_superuser_decides_and_it_is_recorded(self):
        user = self.users["superuser"]
        mine = Employee.objects.entire().filter(employee_user_id=user).first()
        self.assertIsNotNone(mine)
        own, foreign = self.request_of(mine), self.request_of(self.other)
        self.assertTrue(may_decide(user, own))
        self.assertEqual(self.notes(own), [])
        self.assertTrue(decide(user, own))
        self.assertTrue(decide(user, foreign))
        self.assertEqual(self.notes(own), [user.pk])
        self.assertEqual(self.notes(foreign), [])

    def test_the_person_of_other_kinds_of_records(self):
        user = self.users["colleague"]
        category = AssetCategory.objects.create(
            asset_category_name="Laptops", asset_category_description="x"
        )
        request = AssetRequest(
            requested_employee_id=self.colleague, asset_category_id=category
        )
        self.assertTrue(is_own_request(user, request))
        self.assertTrue(is_own_request(user, self.colleague))
        self.assertFalse(is_own_request(user, self.other))
        self.assertFalse(is_own_request(user, None))
        self.assertFalse(is_own_request(AnonymousUser(), request))

    def test_a_bulk_action_leaves_out_the_own_requests(self):
        own, foreign = self.request_of(self.colleague), self.request_of(self.other)
        nobody = self.request_of(None)
        rows = WorkTypeRequest.objects.entire()
        self.assertEqual(
            set(without_own(self.users["colleague"], rows)), {foreign, nobody}
        )
        self.assertEqual(
            set(without_own(self.users["superuser"], rows)), {own, foreign, nobody}
        )

    def test_only_a_choice_of_the_field_is_a_status(self):
        for value, known in (
            ("Approved", True),
            ("approved", False),
            ("", False),
            (None, False),
        ):
            with self.subTest(value=value):
                self.assertIs(
                    is_choice(AssetRequest, "asset_request_status", value), known
                )
