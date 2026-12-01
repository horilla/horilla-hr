"""
Which days of an approved leave count as leave, and which stay a holiday or a week off.

A leave type can exclude holidays and the company's week-off days ("Exclude Holidays" and "Exclude
Company Holidays" on the leave type). A leave that spans such a day then does not take it as leave:
it stays what it was. A leave type that does not exclude them takes those days as leave too.

Both come from the shift roster (``Roster.off_sets``): a holiday that applies to the employee, and
their week-offs: roster off days, company leave, and days their shift has no schedule.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_shared = ContextVar("calendar_shared_data", default=None)


@contextmanager
def shared_calendar_data():
    """Inside it, what does not depend on the employee is loaded once, not once per employee."""
    token = _shared.set({})
    try:
        yield
    finally:
        _shared.reset(token)


def shared(key, load):
    """``load()``, kept for the rest of the ``shared_calendar_data`` block when there is one."""
    cache = _shared.get()
    if cache is None:
        return load()
    if key not in cache:
        cache[key] = load()
    return cache[key]


def preload(key, table):
    """Hand the block ``table`` (``{employee pk: rows}``) for ``preloaded(key, ...)`` to find."""
    cache = _shared.get()
    if cache is not None:
        cache[("bulk",) + tuple(key)] = table


def preloaded(key, employee, load):
    """
    One employee's rows from a ``preload`` made for the whole page, else ``load()``.

    The fallback keeps every caller outside the day-wise view, and any employee or range the
    preload did not cover, working as it always did, one query for that employee.
    """
    cache = _shared.get()
    table = cache.get(("bulk",) + tuple(key)) if cache is not None else None
    if table is None or employee.pk not in table:
        return load()
    return table[employee.pk]


def exclusion_sets(employee, start, end):
    """
    The holidays and week-offs of one employee between two dates.

    Parameters:
        employee: an Employee instance or id.
        start: first date.
        end: last date.

    Returns:
        tuple of (holidays, week_offs), each a set of dates: what a leave may exclude.
    """
    from base.models import Roster

    return Roster.off_sets(employee, start, end)


def excluded_dates(leave_type, holidays, week_offs):
    """The dates a leave of this type does not take as leave."""
    skip = set()
    if getattr(leave_type, "exclude_holiday", "no") == "yes":
        skip |= set(holidays)
    if getattr(leave_type, "exclude_company_leave", "no") == "yes":
        skip |= set(week_offs)
    return skip


def leave_counted_dates(leave):
    """The dates of one leave request that count as leave: its span less what its type excludes."""
    start = leave.start_date
    end = leave.end_date or start
    holidays, week_offs = exclusion_sets(leave.employee_id, start, end)
    skip = excluded_dates(leave.leave_type_id, holidays, week_offs)
    return [d for d in leave.requested_dates() if d not in skip]
