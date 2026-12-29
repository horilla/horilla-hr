"""What the leave tests of this release share: people with a balance, and the calls."""

import datetime
from unittest import mock

from auditlog.models import LogEntry
from rest_framework.test import APIClient

from horilla.testkit.factories import make_leave_request, make_leave_type
from horilla.tests.security.base import SecurityProofCase
from leave.models import AvailableLeave, LeaveRequest, LeaveRequestConditionApproval

TODAY = datetime.date.today()
SOON = TODAY + datetime.timedelta(days=10)


class LeaveDecisionCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.leave_type = make_leave_type("Annual", 12)
        for person in (
            cls.employee,
            cls.colleague,
            cls.report,
            cls.manager,
            cls.hr,
            cls.superuser,
        ):
            cls.give(person, cls.leave_type, 10)

    def run(self, result=None):
        """The mail threads are not part of these tests; they would outlive the test data."""
        with mock.patch("leave.threading.LeaveMailSendThread.start"):
            return super().run(result)

    @staticmethod
    def give(person, leave_type, days, carryforward=0):
        return AvailableLeave.objects.create(
            employee_id=person,
            leave_type_id=leave_type,
            available_days=days,
            carryforward_days=carryforward,
        )

    def leave(self, person, status="requested", start=SOON, days=1):
        """A leave of ``days`` days. An approved one is taken from the balance, as approving does."""
        from leave.services import charge_leave_request

        leave = make_leave_request(
            employee=person,
            leave_type=self.leave_type,
            start_date=start,
            end_date=start + datetime.timedelta(days=days - 1),
            status="requested",
        )
        if status in ("approved", "cancel_requested"):
            balance = AvailableLeave.objects.get(
                employee_id=person, leave_type_id=self.leave_type
            )
            charge_leave_request(leave, balance)
            balance.save()
        if status != "requested":
            leave.status = status
            leave.save()
        return LeaveRequest.objects.get(pk=leave.pk)

    def days(self, person, leave_type=None):
        balance = AvailableLeave.objects.get(
            employee_id=person, leave_type_id=leave_type or self.leave_type
        )
        return balance.available_days + balance.carryforward_days

    def status(self, record):
        return type(record)._base_manager.get(pk=record.pk).status

    def chain(self, leave, *managers):
        """The approval stages of ``leave``, in order."""
        LeaveRequestConditionApproval.objects.filter(leave_request_id=leave).delete()
        for sequence, manager in enumerate(managers, start=1):
            LeaveRequestConditionApproval.objects.create(
                sequence=sequence, leave_request_id=leave, manager_id=manager
            )
        return leave

    def api(self, persona):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(user=self.users[persona])
        return client

    def post(self, persona, url, **data):
        return self.client_as(persona).post(url, data, **self.HTMX)

    def approve(self, persona, leave, **data):
        return self.post(persona, f"/leave/request-approve/{leave.pk}/", **data)

    def api_approve(self, persona, leave):
        return self.api(persona).put(f"/api/v1/leave/approve/{leave.pk}/")

    def reject(self, persona, leave):
        return self.post(persona, f"/leave/request-cancel/{leave.pk}/", reason="no")

    def recorded(self, record):
        """Is a decision of a superuser on the own request in the history of ``record``?"""
        return any(
            "Decision on the own request" in (entry.changes or {})
            for entry in LogEntry.objects.get_for_object(record)
        )
