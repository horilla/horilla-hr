"""
Decisions on attendance, for the pages, the bulk actions, the calendar and the API alike.

A request is approved or cancelled once, while it waits; an attendance is validated and its overtime
approved once, and never while a request for it waits. Nobody but a superuser decides on the own
attendance, and that decision is recorded. Every function reads the row again under a lock and raises
``Refused`` with the text to show. Whether the caller may act on the employee is checked before.
"""

import json

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from attendance.methods.utils import format_time, shift_schedule_today
from horilla.own_request import OWN_REQUEST, decide, employee_of, may_decide

NOT_WAITING = _("This attendance request has already been decided.")
STILL_WAITING = _(
    "There Is A Pending Attendance Request For This Day. Decide On The Request First."
)
ALREADY_VALIDATED = _("This attendance is already validated.")
ALREADY_APPROVED = _("This overtime is already approved.")
STILL_OPEN = _("Check-Out Is Missing, Validate The Attendance After It Is Paired.")
CONFLICT = _("This Attendance Has Conflicting Punches, Resolve Them Before Validating.")
OWN_ACCOUNT = _("You cannot change your own hour account.")
OWN_DAY = _("You cannot decide on the status or the hours of your own days.")
DATE_TAKEN = _("Attendance for this employee on the current date already exists.")

# The fields a request can change; everything else in the stored request is ignored.
REQUESTED_FIELDS = (
    "attendance_date",
    "attendance_clock_in_date",
    "attendance_clock_in",
    "attendance_clock_out_date",
    "attendance_clock_out",
    "shift_id",
    "work_type_id",
    "attendance_worked_hour",
    "minimum_hour",
    "batch_attendance_id",
)


class Refused(Exception):
    """The decision was not saved. ``own`` is True for a decision on an own record."""

    def __init__(self, message, own=False):
        super().__init__(str(message))
        self.message = message
        self.own = own


def _locked(attendance):
    from attendance.models import Attendance

    # The plain manager and an own order: PostgreSQL refuses a lock together with the joins
    # of the company manager or of the usual order, which is by the employee's name.
    row = (
        Attendance._base_manager.select_for_update()
        .filter(pk=getattr(attendance, "pk", attendance))
        .order_by("pk")
        .first()
    )
    if row is None:
        raise Refused(_("Attendance not found"))
    return row


def _waiting(attendance):
    attendance = _locked(attendance)
    if not attendance.is_validate_request:
        raise Refused(NOT_WAITING)
    return attendance


def _second_person(user, attendance, decision, message=OWN_REQUEST):
    if not decide(user, attendance, decision):
        raise Refused(message, own=True)


def requested_values(attendance):
    """The stored request as field values. Empty fields were stored as text."""
    from attendance.models import Attendance

    data = json.loads(attendance.requested_data) if attendance.requested_data else {}
    values = {}
    for name in REQUESTED_FIELDS:
        if name not in data:
            continue
        value = data[name]
        if value in (None, "", "None"):
            if not Attendance._meta.get_field(name).null:
                continue
            value = None
        values[name] = value
    return values


@transaction.atomic
def approve_request(user, attendance):
    """Approve a waiting request and apply what it asks for."""
    from attendance.models import Attendance, AttendanceActivity
    from attendance.views.clock_in_out import early_out, late_come
    from base.models import EmployeeShiftDay

    attendance = _waiting(attendance)
    _second_person(
        user,
        attendance,
        "attendance request approved",
        _("You cannot approve your own attendance request."),
    )
    clock_in = {
        "attendance_date": attendance.attendance_date,
        "clock_in_date": attendance.attendance_clock_in_date,
        "clock_in": attendance.attendance_clock_in,
    }
    values = requested_values(attendance)
    if values:
        rows = Attendance._base_manager
        if (
            rows.filter(
                employee_id=attendance.employee_id,
                attendance_date=values.get(
                    "attendance_date", attendance.attendance_date
                ),
            )
            .exclude(pk=attendance.pk)
            .exists()
        ):
            raise Refused(DATE_TAKEN)
        rows.filter(pk=attendance.pk).update(**values)
        attendance = rows.get(pk=attendance.pk)
    attendance.attendance_validated = True
    attendance.punch_locked = True  # a new punch does not change it any more
    attendance.is_validate_request_approved = True
    attendance.is_validate_request = False
    attendance.request_description = None
    attendance.approved_by = employee_of(user)
    if attendance.request_type == "create_request":
        attendance.request_type = "created_request"
        attendance.requested_data = None
    attendance.save()

    if (
        attendance.attendance_clock_out is None
        or attendance.attendance_clock_out_date is None
    ):
        now = {
            "attendance_date": attendance.attendance_date,
            "clock_in_date": attendance.attendance_clock_in_date,
            "clock_in": attendance.attendance_clock_in,
        }
        mine = AttendanceActivity.objects.filter(employee_id=attendance.employee_id)
        if not mine.filter(**clock_in).update(**now):
            AttendanceActivity.objects.create(employee_id=attendance.employee_id, **now)

    shift = attendance.shift_id
    day = EmployeeShiftDay.objects.get(
        day=attendance.attendance_date.strftime("%A").lower()
    )
    _minimum, start_time, end_time = shift_schedule_today(day=day, shift=shift)
    if attendance.attendance_clock_in:
        late_come(attendance, start_time=start_time, end_time=end_time, shift=shift)
    if attendance.attendance_clock_out:
        early_out(attendance, start_time=start_time, end_time=end_time, shift=shift)
    return attendance


@transaction.atomic
def cancel_request(attendance):
    """
    Take back or reject a waiting request. A request for a day without attendance is deleted,
    otherwise the attendance stays as it was. Returns ``(attendance, deleted)``.
    """
    attendance = _waiting(attendance)
    if attendance.request_type == "create_request":
        attendance.delete()  # with the overtime that an older version booked for it
        return attendance, True
    # Validated before the request, and still the same hours: validated again.
    hours = attendance.validated_hours()
    attendance.attendance_validated = bool(
        hours and hours == attendance.attendance_worked_hour
    )
    attendance.is_validate_request_approved = False
    attendance.is_validate_request = False
    attendance.request_description = None
    attendance.requested_data = None
    attendance.request_type = None
    attendance.save()
    return attendance, False


@transaction.atomic
def validate(user, attendance):
    """Validate the hours of an attendance."""
    attendance = _locked(attendance)
    if attendance.is_validate_request:
        raise Refused(STILL_WAITING)
    if attendance.attendance_validated:
        raise Refused(ALREADY_VALIDATED)
    if attendance.attendance_clock_out is None:
        raise Refused(STILL_OPEN)
    if attendance.punch_problems():
        raise Refused(CONFLICT)
    _second_person(
        user,
        attendance,
        "attendance validated",
        _("You cannot validate your own attendance."),
    )
    attendance.attendance_validated = True
    attendance.punch_locked = True
    # The hours of the activities, so that the hour account shows the time really worked.
    if attendance.attendance_worked_hour in (None, "", "00:00"):
        at_work_seconds = attendance.get_at_work_from_activities()
        if at_work_seconds > 0:
            attendance.attendance_worked_hour = format_time(at_work_seconds)
    attendance.save()
    return attendance


@transaction.atomic
def approve_overtime(user, attendance):
    """Approve the overtime of one attendance."""
    attendance = _locked(attendance)
    if attendance.is_validate_request:
        raise Refused(STILL_WAITING)
    if attendance.attendance_overtime_approve:
        raise Refused(ALREADY_APPROVED)
    _second_person(
        user,
        attendance,
        "overtime approved",
        _("You cannot approve your own overtime."),
    )
    attendance.attendance_overtime_approve = True
    attendance.punch_locked = True  # the hours the overtime was approved for
    attendance.save()
    return attendance


def decide_day(user, attendance, action):
    """
    What the payslip page offers for a day: ``"validate"`` its hours or ``"approve_ot"``, its
    overtime. Returns the attendance as saved; any other action changes nothing.
    """
    decision = {"validate": validate, "approve_ot": approve_overtime}.get(action)
    return decision(user, attendance) if decision else attendance


def approve_overtimes(user, attendances):
    """
    Approve the overtime of many attendances in few queries. The own ones, those with a waiting
    request and the approved ones are left out. Returns the attendances approved.
    """
    from attendance.models import Attendance

    return Attendance.approve_overtime_bulk(attendances, user)


@transaction.atomic
def withdraw_overtime(attendance):
    """Take the approval of the overtime back, and its hours out of the hour account."""
    from attendance.models import Attendance

    attendance = _locked(attendance)
    if not attendance.attendance_overtime_approve:
        return attendance
    booked = attendance.approved_overtime_second or 0
    # Not through save(): that would apply the automatic approval again.
    Attendance._base_manager.filter(pk=attendance.pk).update(
        attendance_overtime_approve=False, approved_overtime_second=0
    )
    attendance.refresh_from_db()
    attendance.book_overtime(-booked)
    return attendance


def own_record(user, *employees):
    """One of ``employees`` is the caller, who does not decide on the own attendance."""
    return any(
        employee is not None and not may_decide(user, employee)
        for employee in employees
    )


def open_flags(user, *employees):
    """
    The values an attendance that somebody types in for oneself is saved with: not validated and
    without approved overtime. Empty when nobody of ``employees`` is the caller, or for a superuser.
    """
    if not own_record(user, *employees):
        return {}
    return {"attendance_validated": False, "attendance_overtime_approve": False}


def change_hour_account(user, *employees):
    """
    Whether ``user`` may type in the hour account of ``employees``: the person it is and the
    person it was for. Raises ``Refused`` for the own one, and records it for a superuser.
    """
    people = {employee.pk: employee for employee in employees if employee is not None}
    for employee in people.values():
        _second_person(user, employee, "hour account changed", OWN_ACCOUNT)


def regularise(user, employee):
    """
    Whether ``user`` may set the status, the hours or the monthly totals of the days of
    ``employee``. Raises ``Refused`` for the own ones, and records it for a superuser.
    """
    _second_person(user, employee, "attendance days regularised", OWN_DAY)


def note_own_entry(user, attendance):
    """Record that a superuser typed in the own attendance as validated or approved."""
    if attendance.attendance_validated or attendance.attendance_overtime_approve:
        decide(user, attendance, "attendance entered as validated")
