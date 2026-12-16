"""Roster rows written from shift requests, and what a rotating shift shows."""

from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_noop

from base.methods import WEEKDAY_NAMES, resolve_days
from base.models import EmployeeShiftSchedule, Roster, RotatingShiftAssign, ShiftRequest
from base.rotation import OFF, applies_from, blocks_from, cycle_ids, rotation_days
from employee.models import Employee, EmployeeWorkInformation
from notifications.signals import notify

DISPLAY_HORIZON_DAYS = 400
FREEZE_DAYS = 400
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
    Refresh what a rotation shows. The roster itself is worked out from the rule, so no
    rows are written.

    Parameters:
        assign: a RotatingShiftAssign.
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    if assign.is_active and assign.employee_id.is_active:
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
    if assign.based_on == "workdays":
        horizon = today + timedelta(days=DISPLAY_HORIZON_DAYS)
        scheduled = _scheduled_weekdays(assign)
        days = rotation_days(assign, _as_date(assign.start_date), horizon, scheduled)
        for day in sorted(days):
            if days[day] == OFF:
                continue
            if day <= today:
                current = days[day]
            elif days[day] != current and following is None:
                following = (day, days[day])
    else:
        for change, shift_id in blocks_from(assign):
            if shift_id == OFF:
                continue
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


def _scheduled_weekdays(assign):
    """
    The weekdays each shift of a rotation schedules.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        dict of shift id to the set of weekday numbers.
    """
    scheduled = {}
    for shift_id, name in EmployeeShiftSchedule.objects.filter(
        shift_id__in=cycle_ids(assign.rotating_shift_id)
    ).values_list("shift_id", "day__day"):
        scheduled.setdefault(shift_id, set()).add(WEEKDAY_NAMES.index(name))
    return scheduled


def refresh_stale_displays(today=None):
    """
    Bring up to date the rotations whose shown next change has passed.

    Parameters:
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
    stale = (
        RotatingShiftAssign.objects.entire()
        .filter(is_active=True, employee_id__is_active=True)
        .filter(Q(next_change_date__isnull=True) | Q(next_change_date__lt=today))
        .select_related("rotating_shift_id", "employee_id")
    )
    for assign in stale:
        refresh_rotation_display(assign, today)


def freeze_rotation_rows(assign, today=None):
    """
    Write the days a rotation has already run as stored rows, before it is deleted.

    Parameters:
        assign: a RotatingShiftAssign about to be deleted.
        today: the date to count from; defaults to today.

    Returns:
        None. Past days keep resolving as they did; days that already have a row are
        left alone.
    """
    today = today or date.today()
    lower = applies_from(assign)
    start = max(lower or today, today - timedelta(days=FREEZE_DAYS))
    end = today - timedelta(days=1)
    if start > end or not (assign.is_active or assign.valid_to):
        return
    days = rotation_days(assign, start, end, _scheduled_weekdays(assign))
    if not days:
        return
    taken = set(
        Roster.objects.entire()
        .filter(employee_id=assign.employee_id_id, date__range=(start, end))
        .values_list("date", flat=True)
    )
    department = _departments([assign.employee_id_id]).get(assign.employee_id_id)
    Roster.objects.entire().bulk_create(
        [
            Roster(
                employee_id=assign.employee_id_id,
                date=day,
                shift_id=None if value == OFF else value,
                is_off=value == OFF,
                department_id=department,
                is_published=True,
                source="rotation",
            )
            for day, value in days.items()
            if day not in taken
        ]
    )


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
    Daily job: start permanent shift requests that have come due.

    Parameters:
        today: the date to count from; defaults to today.

    Returns:
        None.
    """
    today = today or date.today()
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
    employee_ids |= set(
        RotatingShiftAssign.objects.entire()
        .filter(
            Q(is_active=True) | Q(valid_to__gte=start),
            employee_id__is_active=True,
        )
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
