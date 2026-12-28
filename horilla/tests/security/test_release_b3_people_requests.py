"""Work type and shift requests: who decides, in which state, and what a decision changes."""

import datetime
import json
from unittest import mock

from auditlog.models import LogEntry
from django.urls import reverse
from rest_framework_simplejwt.tokens import RefreshToken

from base.models import EmployeeShift, ShiftRequest, WorkType, WorkTypeRequest
from employee.models import EmployeeWorkInformation
from horilla.tests.security.base import SecurityProofCase

TODAY = datetime.date.today()
DAY = datetime.timedelta(days=1)


class RequestCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.office = WorkType.objects.create(work_type="Office")
        cls.remote = WorkType.objects.create(work_type="Remote")
        cls.hybrid = WorkType.objects.create(work_type="Hybrid")
        cls.day = EmployeeShift.objects.create(employee_shift="Day")
        cls.night = EmployeeShift.objects.create(employee_shift="Night")
        EmployeeWorkInformation.objects.entire().update(
            work_type_id=cls.office, shift_id=cls.day
        )
        # An employee recorded as the own reporting manager.
        EmployeeWorkInformation.objects.entire().filter(employee_id=cls.manager).update(
            reporting_manager_id=cls.manager
        )

    def work_type(self, employee, start=TODAY, till=TODAY + 5 * DAY, **flags):
        return WorkTypeRequest.objects.create(
            employee_id=employee,
            work_type_id=self.remote,
            previous_work_type_id=self.office,
            requested_date=start,
            requested_till=till,
            description="x",
            **flags,
        )

    def shift(self, employee, start=TODAY, till=TODAY + 5 * DAY, **flags):
        return ShiftRequest.objects.create(
            employee_id=employee,
            shift_id=self.night,
            previous_shift_id=self.day,
            requested_date=start,
            requested_till=till,
            description="x",
            **flags,
        )

    def web(self, persona, name, *args, **data):
        return self.client_as(persona).post(
            reverse(name, args=args), data, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )

    def bulk(self, persona, name, *records):
        response = self.web(persona, name, ids=json.dumps([r.pk for r in records]))
        return json.loads(response["X-Hlv-Bulk-Result"])

    def api(self, persona, method, path, data=None):
        token = RefreshToken.for_user(self.users[persona]).access_token
        return getattr(self.client_as(None), method)(
            path,
            data=json.dumps(data or {}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )

    def work_info(self, employee):
        return EmployeeWorkInformation.objects.entire().get(employee_id=employee)

    def current_work_type(self, employee):
        return (
            EmployeeWorkInformation.objects.entire()
            .get(employee_id=employee)
            .work_type_id
        )

    def set_work_type(self, employee, work_type):
        EmployeeWorkInformation.objects.entire().filter(employee_id=employee).update(
            work_type_id=work_type
        )

    def notes(self, record):
        return (
            LogEntry.objects.get_for_object(record)
            .filter(changes__has_key="Decision on the own request")
            .count()
        )

    def approvals(self, record):
        """Every way to approve ``record``, as (name, call)."""
        kind = (
            "work-type-request"
            if isinstance(record, WorkTypeRequest)
            else "shift-request"
        )
        ways = [
            ("web", lambda who: self.web(who, f"{kind}-approve", record.pk)),
            ("bulk", lambda who: self.bulk(who, f"{kind}-bulk-approve", record)),
        ]
        if isinstance(record, WorkTypeRequest):
            ways.append(
                (
                    "api",
                    lambda who: self.api(
                        who, "put", f"/api/base/worktype-requests-approve/{record.pk}/"
                    ),
                )
            )
        else:
            ways += [
                (
                    "api",
                    lambda who: self.api(
                        who, "put", f"/api/base/shift-request-approve/{record.pk}"
                    ),
                ),
                (
                    "api bulk",
                    lambda who: self.api(
                        who,
                        "post",
                        "/api/base/shift-request-bulk-approve",
                        {"ids": [record.pk]},
                    ),
                ),
            ]
        return ways


class OwnRequestTests(RequestCase):
    def each_way(self, make, employee):
        """A fresh request of ``employee`` for every way to approve it."""
        for index in range(len(self.approvals(make(employee)))):
            type(make(employee)).objects.entire().delete()
            record = make(employee)
            name, call = self.approvals(record)[index]
            yield name, call, record

    def test_nobody_approves_an_own_request(self):
        for persona, employee in (
            ("hr_manager", self.hr),
            ("manager_of_one", self.manager),
        ):
            for make in (self.work_type, self.shift):
                for name, call, record in self.each_way(make, employee):
                    with self.subTest(persona=persona, kind=make.__name__, way=name):
                        call(persona)
                        record.refresh_from_db()
                        self.assertFalse(record.approved)

    def test_a_second_person_approves(self):
        for persona in ("hr_manager", "manager_of_one"):
            for make in (self.work_type, self.shift):
                for name, call, record in self.each_way(make, self.report):
                    with self.subTest(persona=persona, kind=make.__name__, way=name):
                        call(persona)
                        record.refresh_from_db()
                        self.assertTrue(record.approved)
                        self.assertEqual(self.notes(record), 0)

    def test_a_superuser_approves_the_own_request_and_it_is_recorded(self):
        for make in (self.work_type, self.shift):
            for name, call, record in self.each_way(make, self.superuser):
                with self.subTest(kind=make.__name__, way=name):
                    call("superuser")
                    record.refresh_from_db()
                    self.assertTrue(record.approved)
                    self.assertEqual(self.notes(record), 1)

    def test_an_employee_still_takes_the_own_request_back(self):
        for make, name in (
            (self.work_type, "work-type-request-cancel"),
            (self.shift, "shift-request-cancel"),
        ):
            with self.subTest(kind=make.__name__):
                waiting = make(self.colleague)
                self.web("colleague", name, waiting.pk)
                waiting.refresh_from_db()
                self.assertTrue(waiting.canceled)
                decided = make(self.colleague, approved=True)
                self.web("colleague", name, decided.pk)
                decided.refresh_from_db()
                self.assertFalse(decided.canceled)

    def test_the_own_approved_request_is_not_edited(self):
        form = {
            "employee_id": self.hr.pk,
            "work_type_id": self.hybrid.pk,
            "requested_date": str(TODAY + DAY),
            "requested_till": str(TODAY + 300 * DAY),
            "description": "changed",
        }
        own = self.work_type(self.hr, approved=True)
        foreign = self.work_type(self.colleague, approved=True)
        client = self.client_as("hr_manager")
        for record, person in ((own, self.hr), (foreign, self.colleague)):
            client.post(
                reverse("work-type-request-update", args=[record.pk]),
                {**form, "employee_id": person.pk},
                **self.HTMX,
            )
            record.refresh_from_db()
        self.assertEqual(own.description, "x")
        self.assertEqual(foreign.description, "changed")
        # An approved request is not handed over to the person who edits it.
        client.post(
            reverse("work-type-request-update", args=[foreign.pk]),
            {**form, "requested_date": str(TODAY + 2 * DAY)},
            **self.HTMX,
        )
        foreign.refresh_from_db()
        self.assertEqual(foreign.employee_id, self.colleague)

    def test_the_approve_button_of_the_own_request_is_off(self):
        self.work_type(self.hr)
        self.shift(self.hr)
        for name in ("work-list-view", "list-shift-request"):
            for persona, shown in (("hr_manager", False), ("superuser", True)):
                with self.subTest(name=name, persona=persona):
                    page = self.client_as(persona).get(reverse(name), **self.HTMX)
                    self.assertEqual(page.status_code, 200)
                    self.assertIs(b"request-approve/" in page.content, shown)


class StateTests(RequestCase):
    def test_a_rejected_request_stays_rejected(self):
        for make in (self.work_type, self.shift):
            for name, call in self.approvals(make(self.report, canceled=True)):
                with self.subTest(kind=make.__name__, way=name):
                    call("hr_manager")
            model = WorkTypeRequest if make == self.work_type else ShiftRequest
            self.assertFalse(model.objects.entire().filter(approved=True).exists())

    def test_cancelling_a_waiting_request_leaves_the_work_type_alone(self):
        for way in ("web", "bulk", "api"):
            with self.subTest(way=way):
                record = self.work_type(self.report)
                self.set_work_type(self.report, self.hybrid)
                self.cancel(way, record)
                record.refresh_from_db()
                self.assertTrue(record.canceled)
                self.assertEqual(self.current_work_type(self.report), self.hybrid)

    def test_cancelling_twice_leaves_the_work_type_alone(self):
        for way in ("web", "bulk", "api"):
            with self.subTest(way=way):
                record = self.work_type(self.report, canceled=True)
                self.set_work_type(self.report, self.hybrid)
                self.cancel(way, record)
                self.assertEqual(self.current_work_type(self.report), self.hybrid)

    def test_cancelling_an_approved_request_restores_the_work_type_once(self):
        for way in ("web", "bulk", "api"):
            with self.subTest(way=way):
                WorkTypeRequest.objects.entire().delete()
                self.set_work_type(self.report, self.office)
                record = self.work_type(self.report)
                self.web("hr_manager", "work-type-request-approve", record.pk)
                self.assertEqual(self.current_work_type(self.report), self.remote)
                self.cancel(way, record)
                self.assertEqual(self.current_work_type(self.report), self.office)
                record.refresh_from_db()
                self.assertFalse(record.approved or record.work_type_changed)

    def test_a_later_change_of_the_work_type_is_kept(self):
        for way in ("web", "bulk", "api"):
            with self.subTest(way=way):
                record = self.work_type(self.report, approved=True)
                self.set_work_type(self.report, self.hybrid)
                self.cancel(way, record)
                record.refresh_from_db()
                self.assertTrue(record.canceled)
                self.assertEqual(self.current_work_type(self.report), self.hybrid)

    def cancel(self, way, record):
        if way == "web":
            self.web("hr_manager", "work-type-request-cancel", record.pk)
        elif way == "bulk":
            self.bulk("hr_manager", "work-type-request-bulk-cancel", record)
        else:
            self.api(
                "hr_manager", "put", f"/api/base/worktype-requests-cancel/{record.pk}/"
            )

    def test_the_scheduled_jobs_still_apply_and_end_a_request(self):
        from base import scheduler

        start = TODAY + 3 * DAY
        record = self.work_type(self.report, start=start, till=start)
        self.bulk("hr_manager", "work-type-request-bulk-approve", record)
        self.assertEqual(self.current_work_type(self.report), self.office)

        with mock.patch.object(scheduler, "date") as clock:
            clock.today.return_value = start
            scheduler.switch_work_type()
            self.assertEqual(self.current_work_type(self.report), self.remote)
            clock.today.return_value = start + DAY
            scheduler.undo_work_type()
            self.assertEqual(self.current_work_type(self.report), self.office)
        # It is over: withdrawing it later has nothing left to undo.
        self.set_work_type(self.report, self.remote)
        self.cancel("web", record)
        self.assertEqual(self.current_work_type(self.report), self.remote)

    def test_two_requests_for_the_same_days_are_not_both_approved(self):
        first, second = self.shift(self.report), self.shift(self.report)
        done = self.bulk("hr_manager", "shift-request-bulk-approve", first, second)
        self.assertEqual(done, {"done": 1, "failed": 1})

    def test_the_earlier_value_does_not_come_from_the_request(self):
        for path, field, wanted, own in (
            ("worktype-requests", "work_type_id", self.remote, self.office),
            ("shift-requests", "shift_id", self.night, self.day),
        ):
            with self.subTest(path=path):
                other = self.hybrid if field == "work_type_id" else self.night
                response = self.api(
                    "report",
                    "post",
                    f"/api/base/{path}/",
                    {
                        "employee_id": self.report.pk,
                        field: wanted.pk,
                        f"previous_{field}": other.pk,
                        "requested_date": str(TODAY),
                        "requested_till": str(TODAY + DAY),
                        "description": "x",
                    },
                )
                self.assertEqual(response.status_code, 201, response.content)
                model = WorkTypeRequest if field == "work_type_id" else ShiftRequest
                saved = model.objects.entire().get(employee_id=self.report)
                self.assertEqual(getattr(saved, f"previous_{field}"), own)

    def test_editing_an_approved_request_keeps_the_earlier_value(self):
        """The routes refuse an approved request, and the serializers keep the value."""
        from horilla_api.api_serializers.base import serializers

        for kind, make, serializer_class, field, wanted, own in (
            (
                "worktype-requests",
                lambda: self.work_type(self.report),
                serializers.WorkTypeRequestSerializer,
                "work_type_id",
                self.remote,
                self.office,
            ),
            (
                "shift-requests",
                lambda: self.shift(self.report, till=None, is_permanent_shift=True),
                serializers.ShiftRequestSerializer,
                "shift_id",
                self.night,
                self.day,
            ),
        ):
            with self.subTest(kind=kind):
                record = make()
                name = "work-type" if field == "work_type_id" else "shift"
                self.web("hr_manager", f"{name}-request-approve", record.pk)
                record.refresh_from_db()
                self.assertEqual(getattr(self.work_info(self.report), field), wanted)
                body = {
                    "employee_id": self.report.pk,
                    field: wanted.pk,
                    "requested_date": str(TODAY - 9 * DAY),
                    "requested_till": str(TODAY - 8 * DAY),
                    "description": "changed",
                }
                path = f"/api/base/{kind}/{record.pk}/"
                response = self.api("hr_manager", "put", path, body)
                self.assertEqual(response.status_code, 400)
                with mock.patch.object(type(record), "clean"):
                    serializer_class().update(record, {"description": "changed"})
                record.refresh_from_db()
                self.assertEqual(record.description, "changed")
                self.assertEqual(getattr(record, f"previous_{field}"), own)
                self.web("hr_manager", f"{name}-request-cancel", record.pk)
                self.assertEqual(getattr(self.work_info(self.report), field), own)

    def test_an_approved_shift_request_is_not_deleted_through_the_api(self):
        approved, waiting = (
            self.shift(self.report, approved=True),
            self.shift(self.colleague),
        )
        self.api(
            "hr_manager",
            "delete",
            "/api/base/shift-request-bulk-delete",
            {"ids": [approved.pk, waiting.pk]},
        )
        self.assertEqual(list(ShiftRequest.objects.entire()), [approved])


class ReallocationTests(RequestCase):
    def test_only_an_open_request_is_answered(self):
        for flags in ({"approved": True}, {"canceled": True}):
            with self.subTest(flags=flags):
                record = self.shift(self.report, reallocate_to=self.colleague, **flags)
                self.web("colleague", "shift-allocation-request-approve", record.pk)
                record.refresh_from_db()
                self.assertFalse(record.reallocate_approved)

    def test_the_asked_employee_answers_and_the_requester_does_not(self):
        record = self.shift(self.hr, reallocate_to=self.colleague)
        self.web("hr_manager", "shift-allocation-request-approve", record.pk)
        self.api(
            "hr_manager", "post", f"/api/base/shift-request-allocation/{record.pk}"
        )
        record.refresh_from_db()
        self.assertFalse(record.reallocate_approved)
        self.web("colleague", "shift-allocation-request-approve", record.pk)
        record.refresh_from_db()
        self.assertTrue(record.reallocate_approved)
        # The shift itself is still the decision of a manager.
        self.assertFalse(record.approved)

    def test_the_permission_answers_through_the_api(self):
        record = self.shift(self.report, reallocate_to=self.colleague)
        self.api(
            "hr_manager", "post", f"/api/base/shift-request-allocation/{record.pk}"
        )
        record.refresh_from_db()
        self.assertTrue(record.reallocate_approved)


class StaleCopyTests(RequestCase):
    """Two people decide at the same moment, each with the record as it was before."""

    def test_only_the_first_decision_counts(self):
        from base.request_decisions import DecisionRefused, approve, cancel

        hr, manager = self.users["hr_manager"], self.users["manager_of_one"]
        for make in (self.work_type, self.shift):
            for first, second in (
                (approve, approve),
                (cancel, cancel),
                (cancel, approve),
            ):
                with self.subTest(
                    kind=make.__name__, first=first.__name__, second=second.__name__
                ):
                    record = make(self.report)
                    copies = [type(record).objects.get(pk=record.pk) for _ in range(2)]
                    first(hr, copies[0])
                    before = type(record).objects.get(pk=record.pk)
                    with self.assertRaises(DecisionRefused):
                        second(manager, copies[1])
                    after = type(record).objects.get(pk=record.pk)
                    self.assertEqual(
                        (before.approved, before.canceled),
                        (after.approved, after.canceled),
                    )
                    type(record).objects.entire().all().delete()
