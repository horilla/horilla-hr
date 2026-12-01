"""Roster rows written from shift requests and rotating shifts."""

import calendar
from datetime import date, datetime, timedelta

from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_noop

from base.methods import WEEKDAY_NAMES, resolve_days
from base.models import Roster, RotatingShiftAssign, ShiftRequest
from employee.models import Employee, EmployeeWorkInformation
from notifications.signals import notify

WINDOW_DAYS = 60
SHIFT_CHANGE_LOOKBACK_DAYS = 14
SHIFT_PLANNED_VERB = gettext_noop(
    "Your shift changes to %(shift)s from %(start)s to %(end)s."
)
SHIFT_CHANGED_VERB = gettext_noop("Your shift has changed to %(shift)s.")


def _as_date(value):
    """
    Normalise a date or datetime to a date.

    Parameters:
        value: a date or datetime.

    Returns:
        the date.
    """
    return value.date() if isinstance(value, datetime) else value


def _days(start, end):
    """
    The dates from start to end, both included.

    Parameters:
        start: first date.
        end: last date.

    Returns:
        list of dates; empty when end is before start.
    """
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _month_day(year, month, rotate_every):
    """
    The rotation day of a month, held to the month's length.

    Parameters:
        year: the year.
        month: the month.
        rotate_every: a day of the month as text, or "last".

    Returns:
        the date.
    """
    last = calendar.monthrange(year, month)[1]
    if rotate_every == "last":
        return date(year, month, last)
    return date(year, month, min(max(int(rotate_every or 1), 1), last))


def _next_month(day):
    """
    The first day of the month after a date.

    Parameters:
        day: a date.

    Returns:
        the date.
    """
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def _first_change(assign):
    """
    The date a rotation first moves to its first shift.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        the date.
    """
    start = _as_date(assign.start_date)
    if assign.based_on == "weekly":
        target = WEEKDAY_NAMES.index((assign.rotate_every_weekend or "monday").lower())
        return start + timedelta(days=(target - start.weekday()) % 7)
    if assign.based_on == "monthly":
        this_month = _month_day(start.year, start.month, assign.rotate_every)
        if this_month >= start:
            return this_month
        following = _next_month(start)
        return _month_day(following.year, following.month, assign.rotate_every)
    return start + timedelta(days=max(int(assign.rotate_after_day or 1), 1))


def _following_change(assign, change):
    """
    The date a rotation moves on after a change date.

    Parameters:
        assign: a RotatingShiftAssign.
        change: the date of the change before.

    Returns:
        the date.
    """
    if assign.based_on == "weekly":
        return change + timedelta(days=7)
    if assign.based_on == "monthly":
        following = _next_month(change)
        return _month_day(following.year, following.month, assign.rotate_every)
    return change + timedelta(days=max(int(assign.rotate_after_day or 1), 1))


def _blocks(assign):
    """
    The shifts of a rotation in order, each with the date it starts.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        generator of (start date, shift id), endless.
    """
    cycle = [
        shift.pk
        for shift in assign.rotating_shift_id.total_shifts()
        if shift is not None
    ]
    if not cycle:
        return
    change = _first_change(assign)
    index = 0
    while True:
        yield change, cycle[index % len(cycle)]
        change = _following_change(assign, change)
        index += 1


def rotation_schedule(assign, start, end):
    """
    The shift a rotation puts an employee on, day by day.

    Parameters:
        assign: a RotatingShiftAssign.
        start: first date.
        end: last date.

    Returns:
        dict of date to shift id. Dates before the first change are left out.
    """
    schedule = {}
    blocks = _blocks(assign)
    current = next(blocks, None)
    while current is not None and current[0] <= end:
        following = next(blocks)
        for day in _days(
            max(current[0], start), min(following[0] - timedelta(days=1), end)
        ):
            schedule[day] = current[1]
        current = following
    return schedule


def _departments(employee_ids):
    """
    The department of each employee.

    Parameters:
        employee_ids: ids of the employees.

    Returns:
        dict of employee id to department id.
    """
    return dict(
        EmployeeWorkInformation.objects.entire()
        .filter(employee_id__in=employee_ids)
        .values_list("employee_id", "department_id")
    )


def _write_rows(employee_id, wanted, source, replace):
    """
    Make an employee's roster rows match a set of wanted shifts.

    Parameters:
        employee_id: id of the employee.
        wanted: dict of date to shift id, or to None to clear a row of ``source``.
        source: the source of the rows written.
        replace: sources of rows that may be overwritten; other rows are left alone.

    Returns:
        None.
    """
    if not wanted:
        return
    existing = {
        row.date: row
        for row in Roster.objects.entire().filter(
            employee_id=employee_id, date__range=(min(wanted), max(wanted))
        )
    }
    department = _departments([employee_id]).get(employee_id)
    create, change, remove = [], [], []
    for day, shift_id in wanted.items():
        row = existing.get(day)
        if row is not None and row.source not in replace:
            continue
        if shift_id is None:
            if row is not None:
                remove.append(row.pk)
        elif row is None:
            create.append(
                Roster(
                    employee_id=employee_id,
                    date=day,
                    shift_id=shift_id,
                    department_id=department,
                    is_published=True,
                    source=source,
                )
            )
        elif (
            row.shift_id != shift_id
            or row.is_off
            or not row.is_published
            or row.source != source
        ):
            row.shift_id = shift_id
            row.is_off = False
            row.is_published = True
            row.source = source
            row.start_time = row.end_time = row.minimum_working_hour = None
            change.append(row)
    Roster.objects.entire().filter(pk__in=remove).delete()
    Roster.objects.entire().bulk_create(create)
    Roster.objects.entire().bulk_update(
        change,
        [
            "shift",
            "is_off",
            "is_published",
            "source",
            "start_time",
            "end_time",
            "minimum_working_hour",
        ],
    )


def sync_rotation_rows(assign, today=None):
    """
    Write a rotation's rows for the window ahead, and clear them when it no longer applies.

    Parameters:
        assign: a RotatingShiftAssign.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    end = today + timedelta(days=WINDOW_DAYS)
    live = assign.is_active and assign.employee_id.is_active
    schedule = rotation_schedule(assign, today, end) if live else {}
    wanted = {day: schedule.get(day) for day in _days(today, end)}
    with transaction.atomic():
        _write_rows(assign.employee_id_id, wanted, "rotation", ("rotation",))
    if live:
        refresh_rotation_display(assign, today)


def refresh_rotation_display(assign, today=None):
    """
    Update the current shift, next shift and next change date a rotation shows.

    Parameters:
        assign: a RotatingShiftAssign.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    current = following = None
    for change, shift_id in _blocks(assign):
        if change > today:
            following = (change, shift_id)
            break
        current = shift_id
    if following is None:
        return
    values = {"next_change_date": following[0], "next_shift_id": following[1]}
    if current is not None:
        values["current_shift_id"] = current
    RotatingShiftAssign.objects.entire().filter(pk=assign.pk).update(**values)


def clear_rotation_rows(employee_id, today=None):
    """
    Remove an employee's rotation rows from today onward.

    Parameters:
        employee_id: id of the employee.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    Roster.objects.entire().filter(
        employee_id=employee_id, source="rotation", date__gte=today or date.today()
    ).delete()


def _resync_rotations(employee_ids, today):
    """
    Rewrite the rotation rows of employees whose other rows changed.

    Parameters:
        employee_ids: ids of the employees.
        today: the date to count from.

    Returns:
        None.
    """
    for assign in (
        RotatingShiftAssign.objects.entire()
        .filter(employee_id__in=employee_ids, is_active=True)
        .select_related("rotating_shift_id", "employee_id")
    ):
        sync_rotation_rows(assign, today)


def _request_targets(shift_request):
    """
    The employees a shift request puts on a shift, with that shift.

    Parameters:
        shift_request: a ShiftRequest.

    Returns:
        list of (employee id, shift id). A reallocated employee takes the requester's
        previous shift.
    """
    targets = [(shift_request.employee_id_id, shift_request.shift_id_id)]
    if shift_request.reallocate_to_id and shift_request.previous_shift_id_id:
        targets.append(
            (shift_request.reallocate_to_id, shift_request.previous_shift_id_id)
        )
    return targets


def _mark_applied(shift_request, applied):
    """
    Record on a request whether its roster rows or default shift are in place.

    Parameters:
        shift_request: a ShiftRequest.
        applied: True or False.

    Returns:
        None.
    """
    shift_request.shift_changed = applied
    ShiftRequest.objects.entire().filter(pk=shift_request.pk).update(
        shift_changed=applied
    )


def _notify_employee(employee_id, verb, params):
    """
    Send an employee a shift notification from the Horilla Bot.

    Parameters:
        employee_id: id of the employee.
        verb: the message text, with %(name)s placeholders.
        params: dict of the placeholder values.

    Returns:
        None.
    """
    from horilla_auth.models import HorillaUser

    bot = HorillaUser.objects.filter(username="Horilla Bot").first()
    employee = (
        Employee.objects.entire()
        .filter(pk=employee_id)
        .select_related("employee_user_id")
        .first()
    )
    if bot is None or employee is None or employee.employee_user_id is None:
        return
    notify.send(
        bot,
        recipient=employee.employee_user_id,
        verb=verb,
        verb_params=params,
        icon="refresh",
        redirect=reverse("employee-profile"),
    )


def _notify_request_planned(shift_request, first, last):
    """
    Tell the employees of an approved shift request which shift they move to and when.

    Parameters:
        shift_request: a ShiftRequest.
        first: first date the shift applies.
        last: last date the shift applies.

    Returns:
        None.
    """
    shifts = {
        shift_request.shift_id_id: shift_request.shift_id,
        shift_request.previous_shift_id_id: shift_request.previous_shift_id,
    }
    for employee_id, shift_id in _request_targets(shift_request):
        _notify_employee(
            employee_id,
            SHIFT_PLANNED_VERB,
            {
                "shift": shifts[shift_id].employee_shift,
                "start": first.strftime("%d %b %Y"),
                "end": last.strftime("%d %b %Y"),
            },
        )


def sync_request_rows(shift_request, today=None):
    """
    Put an approved dated shift request on the roster, or take it off when it is not approved.

    Parameters:
        shift_request: a ShiftRequest that is not permanent.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    last = (
        _as_date(shift_request.requested_till) if shift_request.requested_till else None
    )
    first = max(_as_date(shift_request.requested_date), today)
    live = shift_request.approved and not shift_request.canceled and last is not None
    targets = _request_targets(shift_request)
    if live:
        newly_live = not shift_request.shift_changed
        if first <= last:
            with transaction.atomic():
                for employee_id, shift_id in targets:
                    _write_rows(
                        employee_id,
                        {day: shift_id for day in _days(first, last)},
                        "request",
                        ("rotation", "request"),
                    )
        _mark_applied(shift_request, True)
        if newly_live and first <= last:
            _notify_request_planned(shift_request, first, last)
    elif shift_request.shift_changed:
        employee_ids = [employee_id for employee_id, _shift in targets]
        with transaction.atomic():
            Roster.objects.entire().filter(
                employee_id__in=employee_ids,
                source="request",
                date__gte=first,
                date__lte=last or date.max,
            ).delete()
        _mark_applied(shift_request, False)
    else:
        return
    _resync_rotations([employee_id for employee_id, _shift in targets], today)


def remove_request_rows(shift_request, today=None):
    """
    Take a deleted shift request off the roster.

    Parameters:
        shift_request: a ShiftRequest being deleted.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    if shift_request.is_permanent_shift or not shift_request.shift_changed:
        return
    employee_ids = [
        employee_id for employee_id, _shift in _request_targets(shift_request)
    ]
    Roster.objects.entire().filter(
        employee_id__in=employee_ids,
        source="request",
        date__gte=max(_as_date(shift_request.requested_date), today),
        date__lte=_as_date(shift_request.requested_till or date.max),
    ).delete()
    _resync_rotations(employee_ids, today)


def sync_permanent_request(shift_request, today=None):
    """
    Move an employee to a permanent request's shift once it starts, and back when it is withdrawn.

    Parameters:
        shift_request: a ShiftRequest that is permanent.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    work_info = (
        EmployeeWorkInformation.objects.entire()
        .filter(employee_id=shift_request.employee_id_id)
        .first()
    )
    if work_info is None:
        return
    live = shift_request.approved and not shift_request.canceled
    if live and not shift_request.shift_changed:
        if _as_date(shift_request.requested_date) <= today:
            work_info.shift_id = shift_request.shift_id
            work_info.save(update_fields=["shift_id"])
            _mark_applied(shift_request, True)
            _notify_employee(
                shift_request.employee_id_id,
                SHIFT_CHANGED_VERB,
                {"shift": shift_request.shift_id.employee_shift},
            )
    elif not live and shift_request.shift_changed:
        if shift_request.previous_shift_id_id:
            work_info.shift_id = shift_request.previous_shift_id
            work_info.save(update_fields=["shift_id"])
            _notify_employee(
                shift_request.employee_id_id,
                SHIFT_CHANGED_VERB,
                {"shift": shift_request.previous_shift_id.employee_shift},
            )
        _mark_applied(shift_request, False)


def sync_shift_request(shift_request, today=None):
    """
    Bring the roster in line with a shift request's state.

    Parameters:
        shift_request: a ShiftRequest.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    if shift_request.is_permanent_shift:
        sync_permanent_request(shift_request, today)
    else:
        sync_request_rows(shift_request, today)


def top_up_roster(today=None):
    """
    Daily job: extend every active rotation over the window ahead and start due permanent requests.

    Parameters:
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    for assign in (
        RotatingShiftAssign.objects.entire()
        .filter(is_active=True, employee_id__is_active=True)
        .select_related("rotating_shift_id", "employee_id")
    ):
        sync_rotation_rows(assign, today)
    for shift_request in ShiftRequest.objects.entire().filter(
        approved=True,
        canceled=False,
        is_permanent_shift=True,
        shift_changed=False,
        requested_date__lte=today,
    ):
        sync_permanent_request(shift_request, today)


def shift_changes(today=None):
    """
    The employees whose shift today differs from the shift of their last working day.

    Parameters:
        today: the date to check; defaults to today.

    Returns:
        dict of employee id to the shift they work today.
    """
    today = today or date.today()
    start = today - timedelta(days=SHIFT_CHANGE_LOOKBACK_DAYS)
    employee_ids = set(
        Roster.objects.entire()
        .filter(date__range=(start, today), is_published=True, employee__is_active=True)
        .order_by()
        .values_list("employee_id", flat=True)
    )
    resolved = resolve_days(employee_ids, start, today)
    changes = {}
    for employee_id in employee_ids:
        current = resolved.day(employee_id, today)
        if not (current.is_working and current.shift):
            continue
        for back in range(1, SHIFT_CHANGE_LOOKBACK_DAYS + 1):
            earlier = resolved.day(employee_id, today - timedelta(days=back))
            if earlier.is_working and earlier.shift:
                if earlier.shift != current.shift:
                    changes[employee_id] = current.shift
                break
    return changes


def notify_shift_changes(today=None):
    """
    Tell each employee whose shift changes today.

    Parameters:
        today: the date to check; defaults to today.

    Returns:
        the number of employees told.
    """
    changes = shift_changes(today)
    for employee_id, shift in changes.items():
        _notify_employee(
            employee_id, SHIFT_CHANGED_VERB, {"shift": shift.employee_shift}
        )
    return len(changes)
