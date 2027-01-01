"""Attendance requests: decided once, by a second person, and without effect until then."""

import datetime
import json

from django.urls import reverse
from rest_framework.test import APIClient

from attendance.models import (
    Attendance,
    AttendanceActivity,
    AttendanceConflictResolution,
    AttendanceLateComeEarlyOut,
    AttendanceOverTime,
    AttendanceValidationCondition,
    PunchFixRequest,
    PunchLog,
)
from base.models import WorkType
from employee.models import EmployeeWorkInformation
from horilla.testkit.factories import make_attendance, make_shift
from horilla.tests.security.base import SecurityProofCase

DAY = datetime.date.today() - datetime.timedelta(days=3)
HOUR = 3600


class TimeCase(SecurityProofCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.shift = make_shift()
        cls.work_type = WorkType.objects.create(work_type="Office")
        EmployeeWorkInformation.objects.update(
            shift_id=cls.shift, work_type_id=cls.work_type
        )
        for name in ("employee", "colleague", "report", "manager", "hr", "superuser"):
            person = getattr(cls, name)
            setattr(cls, name, type(person).objects.get(pk=person.pk))

    def auto_approval(self):
        return AttendanceValidationCondition.objects.create(
            validation_at_work="09:00",
            minimum_overtime_to_approve="00:30",
            overtime_cutoff="10:00",
            auto_approve_ot=True,
        )

    def day(self, person, worked="12:00", day=DAY, **fields):
        """An attendance of twelve hours, not validated, no request."""
        self.clear(person)
        return Attendance.objects.create(
            **{
                "employee_id": person,
                "attendance_date": day,
                "attendance_clock_in_date": day,
                "attendance_clock_in": datetime.time(9),
                "attendance_clock_out_date": day,
                "attendance_clock_out": datetime.time(21),
                "attendance_worked_hour": worked,
                "minimum_hour": "08:00",
                "shift_id": self.shift,
                "work_type_id": self.work_type,
                **fields,
            }
        )

    def clear(self, person):
        """Start a sub-test without what the one before left."""
        AttendanceLateComeEarlyOut.objects.filter(employee_id=person).delete()
        Attendance.objects.filter(employee_id=person).delete()
        AttendanceActivity.objects.filter(employee_id=person).delete()
        PunchLog.objects.filter(employee_id=person).delete()
        AttendanceOverTime.objects.filter(employee_id=person).delete()

    def new_request(self, person, **fields):
        """A waiting request for a day without attendance, as the form saves it."""
        return self.day(
            person,
            **{"is_validate_request": True, "request_type": "create_request", **fields},
        )

    def change_request(self, person, **changes):
        """A waiting request to change the hours of an existing attendance."""
        self.clear(person)
        row = make_attendance(employee=person, attendance_date=DAY)
        Attendance.objects.filter(pk=row.pk).update(shift_id=self.shift)
        row.refresh_from_db()
        row.requested_data = json.dumps({**row.serialize(), **changes})
        row.is_validate_request = True
        row.save()
        return row

    def account(self, person, day=DAY):
        """(worked, approved overtime) of the month, in seconds."""
        row = AttendanceOverTime.objects.filter(
            employee_id=person, month=day.strftime("%B").lower(), year=day.year
        ).first()
        if row is None:
            return 0, 0
        return row.hour_account_second or 0, row.overtime_second or 0

    def api(self, persona):
        client = APIClient()
        # Read again, as a request does: the one of the fixture remembers older rows.
        user = self.users[persona]
        client.force_authenticate(user=type(user).objects.get(pk=user.pk))
        return client

    def page(self, persona, name, row, **headers):
        return self.client_as(persona).post(reverse(name, args=[row.pk]), **headers)

    def bulk(self, persona, name, *rows):
        return self.client_as(persona).post(
            reverse(name), {"ids": json.dumps([str(row.pk) for row in rows])}
        )

    @staticmethod
    def stored(row):
        return Attendance.objects.filter(pk=row.pk).first()

    def own_notes(self, record):
        from auditlog.models import LogEntry

        return [
            entry
            for entry in LogEntry.objects.get_for_object(record)
            if "Decision on the own request" in entry.changes_dict
        ]


class RequestCase(TimeCase):
    # The three ways to approve and to reject a request.
    def approve_page(self, persona, row):
        return self.page(persona, "approve-validate-attendance-request", row)

    def approve_bulk(self, persona, row):
        return self.bulk(persona, "bulk-approve-attendance-request", row)

    def approve_api(self, persona, row):
        return self.api(persona).put(
            f"/api/attendance/attendance-request-approve/{row.pk}"
        )

    def cancel_page(self, persona, row):
        return self.page(persona, "cancel-validate-attendance-request", row)

    def cancel_bulk(self, persona, row):
        return self.bulk(persona, "bulk-reject-attendance-request", row)

    def cancel_api(self, persona, row):
        return self.api(persona).put(
            f"/api/attendance/attendance-request-cancel/{row.pk}"
        )

    @property
    def approvals(self):
        return (self.approve_page, self.approve_bulk, self.approve_api)

    @property
    def cancels(self):
        return (self.cancel_page, self.cancel_bulk, self.cancel_api)


class WaitingTests(RequestCase):
    """What a request changes before somebody approved it: nothing."""

    def test_a_waiting_request_gives_no_overtime(self):
        self.auto_approval()
        row = self.new_request(self.report)
        self.assertFalse(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.account(self.report), (0, 0))
        self.approve_page("manager_of_one", row)
        self.assertTrue(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))

    def test_a_change_request_does_not_approve_overtime(self):
        self.auto_approval()
        row = self.change_request(self.report, attendance_worked_hour="12:00")
        self.assertFalse(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.account(self.report), (0, 0))
        self.approve_page("manager_of_one", row)
        self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))

    def test_a_cancelled_request_leaves_nothing_in_the_hour_account(self):
        self.auto_approval()
        for cancel in self.cancels:
            with self.subTest(cancel.__name__):
                row = self.new_request(self.report)
                cancel("manager_of_one", row)
                self.assertIsNone(self.stored(row))
                self.assertEqual(self.account(self.report), (0, 0))

    def test_an_earlier_mark_goes_with_the_request(self):
        """A request that was marked, and booked, before the update."""
        row = self.new_request(self.report)
        Attendance.objects.filter(pk=row.pk).update(
            attendance_overtime_approve=True, approved_overtime_second=4 * HOUR
        )
        AttendanceOverTime.objects.filter(employee_id=self.report).delete()
        AttendanceOverTime(
            employee_id=self.report,
            month=DAY.strftime("%B").lower(),
            year=str(DAY.year),
            overtime_second=4 * HOUR,
        ).save()
        self.cancel_page("report", row)
        self.assertIsNone(self.stored(row))
        self.assertEqual(self.account(self.report), (0, 0))

    def test_an_ordinary_punch_keeps_the_automatic_approval(self):
        self.auto_approval()
        row = self.day(self.report, attendance_validated=True)
        self.assertTrue(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.account(self.report), (8 * HOUR, 4 * HOUR))


class PayrollTests(RequestCase):
    def paid(self, person):
        from payroll.methods.payslip_calc import _classify_approved_overtime_seconds

        return sum(_classify_approved_overtime_seconds(person, DAY, DAY))

    def mark(self, row, **fields):
        Attendance.objects.filter(pk=row.pk).update(
            attendance_overtime_approve=True,
            approved_overtime_second=4 * HOUR,
            **fields,
        )

    def test_a_request_is_not_paid_before_it_is_approved(self):
        for auto in (False, True):
            with self.subTest(auto=auto):
                if auto:
                    self.auto_approval()
                row = self.new_request(self.report)
                self.mark(row)
                self.assertEqual(self.paid(self.report), 0)
                self.approve_page("manager_of_one", row)
                self.page("manager_of_one", "approve-overtime", row)
                self.assertEqual(self.paid(self.report), 4 * HOUR)

    def test_automatic_overtime_is_paid_once_the_attendance_is_validated(self):
        self.auto_approval()
        row = self.day(self.report)
        self.assertTrue(self.stored(row).attendance_overtime_approve)
        self.assertEqual(self.paid(self.report), 0)
        self.page("manager_of_one", "validate-this-attendance", row)
        self.assertEqual(self.paid(self.report), 4 * HOUR)

    def test_overtime_that_a_person_approved_stays_paid(self):
        """Not validated, but no rule can have set the mark."""
        row = self.day(self.report)
        self.mark(row)
        self.assertEqual(self.paid(self.report), 4 * HOUR)
        # Below the minimum of the automatic rule: also approved by hand.
        condition = self.auto_approval()
        condition.minimum_overtime_to_approve = "05:00"
        condition.save()
        self.assertEqual(self.paid(self.report), 4 * HOUR)

    def test_a_regularised_day_stays_paid(self):
        self.auto_approval()
        row = self.day(self.report)
        AttendanceConflictResolution.objects.create(
            employee_id=self.report, date=DAY, resolution="full_present"
        )
        self.assertEqual(self.paid(self.report), 4 * HOUR)
        Attendance.objects.filter(pk=row.pk).update(is_validate_request=True)
        self.assertEqual(self.paid(self.report), 0)


class DecisionTests(RequestCase):
    def test_nobody_approves_the_own_request(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                row = self.new_request(self.hr)
                approve("hr_manager", row)
                self.assertTrue(self.stored(row).is_validate_request)
                self.assertFalse(self.stored(row).attendance_validated)

    def test_a_second_person_approves_it(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                row = self.new_request(self.report)
                approve("manager_of_one", row)
                stored = self.stored(row)
                self.assertTrue(stored.attendance_validated)
                self.assertFalse(stored.is_validate_request)
                self.assertEqual(stored.request_type, "created_request")
                self.assertEqual(stored.approved_by, self.manager)
                self.assertEqual(self.account(self.report)[0], 8 * HOUR)

    def test_a_superuser_decides_on_the_own_request_and_it_is_recorded(self):
        for approve in (self.approve_page, self.approve_bulk):
            with self.subTest(approve.__name__):
                row = self.new_request(self.superuser)
                approve("superuser", row)
                self.assertTrue(self.stored(row).attendance_validated)
                self.assertEqual(len(self.own_notes(row)), 1)

    def test_only_a_waiting_request_is_decided(self):
        for decide in self.approvals + self.cancels:
            with self.subTest(decide.__name__):
                row = self.day(self.report)
                before = Attendance.objects.filter(pk=row.pk).values().get()
                decide("manager_of_one", row)
                self.assertEqual(
                    Attendance.objects.filter(pk=row.pk).values().first(), before
                )

    def test_a_change_request_changes_its_own_fields_only(self):
        for approve in self.approvals:
            with self.subTest(approve.__name__):
                row = self.change_request(
                    self.report,
                    attendance_worked_hour="10:00",
                    employee_id=self.colleague.pk,
                    attendance_overtime_approve=True,
                )
                approve("manager_of_one", row)
                stored = self.stored(row)
                self.assertEqual(stored.employee_id, self.report)
                self.assertEqual(stored.attendance_worked_hour, "10:00")
                self.assertTrue(stored.attendance_validated)
                self.assertFalse(stored.attendance_overtime_approve)

    def test_an_open_request_gets_its_activity_once(self):
        row = self.new_request(
            self.report, attendance_clock_out=None, attendance_clock_out_date=None
        )
        for _n in range(2):
            self.approve_api("manager_of_one", row)
        self.assertEqual(
            AttendanceActivity.objects.filter(employee_id=self.report).count(), 1
        )

    def test_a_stale_copy_does_not_decide_again(self):
        from attendance.methods import decisions

        row = self.new_request(self.report)
        copies = [self.stored(row) for _n in range(2)]
        decisions.approve_request(self.manager_user, copies[0])
        with self.assertRaises(decisions.Refused):
            decisions.approve_request(self.manager_user, copies[1])
        with self.assertRaises(decisions.Refused):
            decisions.cancel_request(copies[1])
        self.assertTrue(self.stored(row).attendance_validated)
        self.assertEqual(self.account(self.report)[0], 8 * HOUR)


class CancelTests(RequestCase):
    def test_a_cancelled_request_is_gone_everywhere(self):
        for cancel in self.cancels:
            with self.subTest(cancel.__name__):
                row = self.new_request(self.report)
                # The bulk action is for managers, the other two also for oneself.
                bulk = cancel == self.cancel_bulk
                cancel("manager_of_one" if bulk else "report", row)
                self.assertIsNone(self.stored(row))

    def test_a_cancelled_change_leaves_the_attendance(self):
        for cancel in self.cancels:
            with self.subTest(cancel.__name__):
                row = self.change_request(self.report, attendance_worked_hour="12:00")
                cancel("manager_of_one", row)
                stored = self.stored(row)
                self.assertEqual(stored.attendance_worked_hour, "08:00")
                self.assertFalse(stored.is_validate_request)
                self.assertIsNone(stored.requested_data)

    def test_the_api_says_when_nothing_was_cancelled(self):
        row = self.new_request(self.report)
        self.assertEqual(self.cancel_api("employee", row).status_code, 403)
        self.assertTrue(self.stored(row).is_validate_request)
        self.approve_page("manager_of_one", row)
        self.assertEqual(self.cancel_api("report", row).status_code, 400)
        other = self.new_request(self.colleague)
        answer = self.cancel_api("colleague", other)
        self.assertEqual((answer.status_code, answer.data["status"]), (200, "success"))


class MinimumHourTests(RequestCase):
    """The hours a day asks for come from the shift, not from the person who asks."""

    def data(self, person, **more):
        return {
            "employee_id": person.pk,
            "attendance_date": DAY.isoformat(),
            "attendance_clock_in_date": DAY.isoformat(),
            "attendance_clock_in": "09:00",
            "attendance_clock_out_date": DAY.isoformat(),
            "attendance_clock_out": "18:00",
            "attendance_worked_hour": "09:00",
            "minimum_hour": "00:00",
            "shift_id": self.shift.pk,
            "work_type_id": self.work_type.pk,
            "request_description": "forgot",
            **more,
        }

    def row(self, person):
        return Attendance.objects.get(employee_id=person, attendance_date=DAY)

    def ask_api(self, persona, person):
        return self.api(persona).post(
            "/api/attendance/attendance-request/", self.data(person), format="json"
        )

    def test_a_new_request_takes_the_hours_of_the_shift(self):
        for persona, person in (
            ("employee", self.employee),
            ("manager_of_one", self.report),
        ):
            with self.subTest(persona=persona):
                self.ask_api(persona, person)
                self.assertEqual(self.row(person).minimum_hour, "08:00")

    def test_a_punch_request_takes_the_hours_of_the_shift(self):
        """The page asks for punches; the day they make has the hours of the shift."""
        ops = [
            {"op": "add", "code": code, "time": f"{DAY.isoformat()}T{hour}:00:00"}
            for code, hour in ((PunchLog.IN, "09"), (PunchLog.OUT, "18"))
        ]
        self.client_as("report").post(
            reverse("request-new-attendance"),
            {
                **self.data(self.report),
                "day": DAY.isoformat(),
                "reason": "forgot",
                "ops": json.dumps(ops),
            },
            **self.HTMX,
        )
        self.assertFalse(Attendance.objects.filter(employee_id=self.report).exists())
        fix = PunchFixRequest.objects.get(employee_id=self.report)
        self.client_as("manager_of_one").post(
            reverse("punch-fix-review", args=[fix.pk]),
            {"action": "approve", "version": fix.version},
            **self.HTMX,
        )
        row = self.row(self.report)
        self.assertEqual(row.minimum_hour, "08:00")
        self.assertTrue(row.punch_locked)

    def test_a_holder_of_the_permission_sets_them(self):
        self.ask_api("hr_manager", self.report)
        self.assertEqual(self.row(self.report).minimum_hour, "00:00")

    def test_a_request_for_an_existing_day_keeps_its_hours(self):
        self.day(self.employee, minimum_hour="06:00")
        self.ask_api("employee", self.employee)
        asked = json.loads(self.row(self.employee).requested_data)
        self.assertEqual(asked["minimum_hour"], "06:00")

    def test_a_changed_request_takes_the_hours_of_the_shift(self):
        def page(row):
            self.client_as("employee").post(
                reverse("update-attendance-request", args=[row.pk]),
                self.data(self.employee),
                **self.HTMX,
            )

        def older_page(row):
            self.client_as("employee").post(
                reverse("attendance-change", args=[row.pk]),
                self.data(self.employee),
            )

        def api(row):
            self.api("employee").put(
                f"/api/attendance/attendance-request/{row.pk}",
                self.data(self.employee),
                format="json",
            )

        for change in (page, older_page, api):
            with self.subTest(change.__name__):
                row = self.new_request(self.employee)
                change(row)
                stored = self.row(self.employee)
                stored.delete()
                self.assertEqual(stored.attendance_worked_hour, "09:00")
                self.assertEqual(stored.minimum_hour, "08:00")

    def test_the_bulk_form_takes_the_hours_of_the_shift(self):
        self.client_as("employee").post(
            reverse("request-bulk-attendance"),
            {
                **self.data(self.employee),
                "from_date": DAY.isoformat(),
                "to_date": DAY.isoformat(),
                "create_bulk": "on",
            },
            **self.HTMX,
        )
        self.assertEqual(self.row(self.employee).minimum_hour, "08:00")

    def test_the_chat_takes_the_hours_of_the_shift(self):
        from horilla.horilla_middlewares import _thread_locals
        from whatsapp.utils import attendance_request_create

        self.addCleanup(setattr, _thread_locals, "request", None)
        attendance_request_create(
            self.employee,
            {
                "attendance_date": DAY.isoformat(),
                "shift": self.shift.pk,
                "work_type": self.work_type.pk,
                "check_in_date": DAY.isoformat(),
                "check_in_time": "09:00",
                "check_out_date": DAY.isoformat(),
                "check_out_time": "18:00",
                "worked_hours": "09:00",
                "minimum_hours": "00:00",
                "description": "forgot",
            },
        )
        self.assertEqual(self.row(self.employee).minimum_hour, "08:00")
