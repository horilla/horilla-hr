"""
Forecast of an employee's leave balance on a future date.

A request is first tried against the balance held now. When that falls short, the resets that come before its end
date are tried in order and the first one after which the balance covers it is the cycle it is charged to: only
the resets up to that one are brought forward, so the later ones still happen on their own. Nothing here saves
anything; ``check`` says whether a request fits and which resets approving it brings forward.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime

from django.utils import timezone

from leave import compensatory_credits

MAX_RESETS = 400  # stops a stale reset date from looping for years
OK_NOW = "ok_now"  # fits the balance the employee has now
OK_FORECAST = (
    "ok_forecast"  # fits the balance after one of the resets before the end date
)
SHORT = "short"


def as_date(value):
    """A date from a date, datetime or ``YYYY-MM-DD`` text; ``None`` for anything else."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return datetime.strptime(value[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


@dataclass
class Balance:
    """What an employee is expected to hold at some point."""

    available: float
    carryforward: float
    resets: list = field(default_factory=list)  # the resets up to that point
    pending: float = 0.0  # days of other requests still waiting for a decision
    steps: list = field(
        default_factory=list
    )  # each reset or expiry on the way: date, kind, allowance, carryforward
    held_back: float = 0.0  # days brought forward for a cycle that starts later

    @property
    def cycle_start(self):
        """The reset that starts the cycle of that point, or ``None`` for the current cycle."""
        return self.resets[-1] if self.resets else None

    @property
    def total(self):
        return round(
            self.available + self.carryforward - self.pending - self.held_back, 3
        )


@dataclass
class Check:
    """The outcome of ``check``."""

    kind: str
    needed: float
    balance: Balance
    can_reset_now: bool = False

    @property
    def ok(self):
        return self.kind != SHORT

    @property
    def ahead(self):
        """The leave is charged to a later cycle, so approving it brings the balance forward to that cycle."""
        return self.kind == OK_FORECAST

    @property
    def shortfall(self):
        return round(max(self.needed - self.balance.total, 0), 3)


def reset_dates(available_leave, until):
    """The reset dates of a balance up to ``until``, oldest first. Empty for a leave type that never resets."""
    leave_type = available_leave.leave_type_id
    until = as_date(until)
    current = as_date(available_leave.reset_date)
    if not leave_type.reset or current is None or until is None:
        return []
    # A reset already due has not been applied yet. The scheduler applies it once, today, and sets the next reset
    # from today (``reset_available_leave``), so the dates it missed are not counted one by one.
    current = max(current, timezone.localdate())
    found = []
    while current <= until and len(found) < MAX_RESETS:
        found.append(current)
        try:
            following = as_date(
                available_leave.set_reset_date(
                    assigned_date=current, available_leave=available_leave
                )
            )
        except (TypeError, ValueError):  # a leave type missing its reset month or day
            break
        if following is None or following <= current:
            break
        current = following
    return found


def reset_after(available_leave, after):
    """The first reset of a balance later than ``after``, or ``None`` for a leave type that never resets."""
    leave_type = available_leave.leave_type_id
    after = as_date(after)
    found = reset_dates(available_leave, after)
    if found:
        try:
            return as_date(
                available_leave.set_reset_date(
                    assigned_date=found[-1], available_leave=available_leave
                )
            )
        except (TypeError, ValueError):
            return None
    stored = as_date(available_leave.reset_date)
    return stored if leave_type.reset and stored and stored > after else None


def after_reset(leave_type, available, carryforward):
    """The balance right after one reset, the same way ``AvailableLeave.update_carryforward`` makes it."""
    total = max(available + carryforward, 0)
    if leave_type.carryforward_type == "no carryforward":
        carryforward = 0
    else:
        carryforward = leave_type.capped_carryforward(total)
    return float(leave_type.total_days or 0), float(carryforward)


def steps_until(available_leave, until):
    """
    Every reset, and the carryforward expiry if it falls before then, up to ``until`` in the order they happen,
    each with the balance right after it: ``{date, kind, allowance, carryforward}``. A reset comes before an expiry
    on the same day, as the scheduler does it.
    """
    leave_type = available_leave.leave_type_id
    until = as_date(until)
    events = [(day, 0, "reset") for day in reset_dates(available_leave, until)]
    due = as_date(available_leave.reset_date)
    overdue = due is not None and due <= timezone.localdate()
    expiry = as_date(available_leave.expired_date)
    if (
        leave_type.reset
        and leave_type.carryforward_type == "carryforward expire"
        and expiry
        and expiry <= until
    ):
        events.append(
            (expiry, 1, "expiry")
        )  # what the scheduler does once the expiry date is reached
    events.sort()
    available = float(available_leave.available_days or 0)
    carryforward = float(available_leave.carryforward_days or 0)
    steps = []
    for day, _order, kind in events:
        if kind == "reset":
            available, carryforward = after_reset(leave_type, available, carryforward)
        else:
            available, carryforward = float(leave_type.total_days or 0), 0.0
        # ``due_now``: the reset the scheduler has yet to apply (the first one, when the stored date has passed);
        # it is dated today, the day it will apply, and ``scheduled`` keeps the date it was meant for.
        due_now = (
            overdue and kind == "reset" and not any(step["due_now"] for step in steps)
        )
        steps.append(
            {
                "date": day,
                "kind": kind,
                "allowance": available,
                "carryforward": carryforward,
                "due_now": due_now,
                "scheduled": due if due_now else day,
            }
        )
    return steps


def _balance_after(available_leave, steps):
    """The ``Balance`` right after the last of ``steps`` (what is held now when there are none)."""
    last = steps[-1] if steps else None
    return Balance(
        available=(
            last["allowance"] if last else float(available_leave.available_days or 0)
        ),
        carryforward=(
            last["carryforward"]
            if last
            else float(available_leave.carryforward_days or 0)
        ),
        resets=[step["date"] for step in steps if step["kind"] == "reset"],
        steps=steps,
    )


def _employee_requests(available_leave, statuses, exclude):
    from leave.models import LeaveRequest

    requests = LeaveRequest._base_manager.filter(
        employee_id=available_leave.employee_id_id,
        leave_type_id=available_leave.leave_type_id_id,
        status__in=statuses,
    )
    if exclude is not None and exclude.pk:
        requests = requests.exclude(pk=exclude.pk)
    return requests


def pending_in_cycle(available_leave, on_date, exclude=None):
    """Days of the other waiting requests of this balance that end in the same cycle as ``on_date``."""
    on_date = as_date(on_date)
    waiting = list(_employee_requests(available_leave, ("requested",), exclude))
    ends = [as_date(r.end_date) or as_date(r.start_date) for r in waiting]
    horizon = max([on_date] + [d for d in ends if d])
    every = reset_dates(available_leave, horizon)
    cycle = bisect_right(every, on_date)
    return round(
        sum(
            r.requested_days or 0
            for r, end in zip(waiting, ends)
            if end and bisect_right(every, end) == cycle
        ),
        3,
    )


def brought_forward(available_leave):
    """
    What the resets brought forward by an approval added to the balance held now: ``{date: days}`` for the ones that
    have not come yet. Read from the balance's history, where each of them has a row of its own
    (``leave.services.provide_resets``).
    """
    from leave.services import PROVIDED_EXPIRY, PROVIDED_RESET, PROVIDED_UNDONE

    due = as_date(available_leave.reset_date)
    if not available_leave.pk or not available_leave.leave_type_id.reset or not due:
        return {}
    added = {}
    latest = []  # the dates the latest approval brought forward
    in_group = False
    before = 0.0
    rows = available_leave.history.order_by("history_id").values_list(
        "available_days", "carryforward_days", "history_change_reason"
    )
    for available, carryforward, reason in rows:
        total = float(available or 0) + float(carryforward or 0)
        reason = reason or ""
        if reason.startswith((PROVIDED_RESET, PROVIDED_EXPIRY)):
            if not in_group:
                latest = []
            in_group = True
            day = as_date(reason.rsplit(": ", 1)[-1])
            if day:
                added[day] = added.get(day, 0.0) + total - before
                latest.append(day)
        elif reason.startswith(PROVIDED_UNDONE):
            for day in latest:
                added.pop(day, None)
            latest = []
        elif reason.startswith(("Leave reset", "Carryforward expired")):
            added = {}  # the balance started again from a reset that did happen
            latest = []
        if not reason.startswith((PROVIDED_RESET, PROVIDED_EXPIRY)):
            in_group = False
        before = total
    today = timezone.localdate()
    return {day: days for day, days in added.items() if today < day < due}


def held_back_for_later(available_leave, end_date, exclude=None, include_pending=False):
    """
    The days of the balance held now that a leave ending on ``end_date`` can't have: an approval brought them forward
    for a cycle that starts after that date. What was already taken from such a cycle is no longer held back, nor,
    with ``include_pending``, what waiting requests will take from it.
    """
    end_date = as_date(end_date)
    due = as_date(available_leave.reset_date)
    if end_date is None or due is None or end_date >= due:
        return 0.0
    later = {
        day: days
        for day, days in brought_forward(available_leave).items()
        if day > end_date
    }
    if not later:
        return 0.0
    first = min(later)
    taken = [
        (
            request.provided_cycle,
            (request.approved_available_days or 0)
            + (request.approved_carryforward_days or 0),
        )
        for request in _employee_requests(
            available_leave, ("approved", "cancel_requested"), exclude
        ).filter(provided_cycle__gte=first)
    ]
    if include_pending:
        taken += [
            (as_date(request.end_date), request.requested_days or 0)
            for request in _employee_requests(
                available_leave, ("requested",), exclude
            ).filter(end_date__gte=first, end_date__lt=due)
        ]
    held = most = 0.0
    following = None
    for day in sorted(later, reverse=True):
        held += later[day] - sum(
            days
            for on, days in taken
            if on >= day and (following is None or on < following)
        )
        following = day
        most = max(most, held)
    return round(most, 3)


def cycle_of(available_leave, end_date):
    """The latest reset already brought forward that comes by ``end_date``, or ``None``: the cycle such a leave is in."""
    end_date = as_date(end_date)
    return max(
        (day for day in brought_forward(available_leave) if day <= end_date),
        default=None,
    )


def balance_on(available_leave, on_date, exclude=None, include_pending=False):
    """
    The balance on ``on_date``: today's balance carried through each reset up to then and, when asked, less the
    other requests still waiting that end in the same cycle.

    ``exclude`` is a request to leave out (the one being judged).
    """
    on_date = as_date(on_date)
    balance = _balance_after(available_leave, steps_until(available_leave, on_date))
    if compensatory_credits.tracked(available_leave.leave_type_id):
        unavailable = compensatory_credits.unavailable(available_leave, on_date)
        balance.available = max(0, balance.available - unavailable)
    if include_pending:
        balance.pending = pending_in_cycle(available_leave, on_date, exclude)
    return balance


def candidates(available_leave, end_date, exclude=None, include_pending=False):
    """
    The balance after each reset that comes by ``end_date``, in order. With ``include_pending`` the other waiting
    requests that end in the same cycle as ``end_date`` are taken off each of them: whichever reset the leave is
    charged to, those days are spoken for. Waiting requests in other cycles are not held against it.
    """
    steps = steps_until(available_leave, end_date)
    waiting = (
        pending_in_cycle(available_leave, end_date, exclude) if include_pending else 0.0
    )
    found = []
    for index, step in enumerate(steps):
        if step["kind"] != "reset":
            continue
        balance = _balance_after(available_leave, steps[: index + 1])
        balance.pending = waiting
        found.append(balance)
    return found


def reference_steps(
    available_leave, end_date, needed, exclude=None, include_pending=False
):
    """
    The rows to show for a leave the balance held now already covers: the resets before ``end_date`` up to the first
    one after which the balance would cover it too, in the order they happen. The leave is still taken from the
    balance held now; these only show what the balance becomes. Empty when no reset before the end date leaves
    enough.
    """
    needed = float(needed or 0)
    for balance in candidates(
        available_leave, end_date, exclude=exclude, include_pending=include_pending
    ):
        if balance.total + 1e-9 >= needed:
            return balance.steps
    return []


def left_after(available_leave, balance, needed, steps=()):
    """
    What is left once ``needed`` days (and the ``balance.pending`` ones waiting) have come off ``balance`` and each of
    ``steps`` has then happened: a leave the balance held now covers is charged to it, and the resets after that
    refill what is left, as the scheduler does. With no steps it is just the balance less the leave.
    """
    leave_type = available_leave.leave_type_id
    available = (
        balance.available - balance.pending - balance.held_back - float(needed or 0)
    )  # a reset only looks at the sum
    carryforward = balance.carryforward
    for step in steps:
        if step["kind"] == "reset":
            available, carryforward = after_reset(leave_type, available, carryforward)
        else:
            available, carryforward = float(leave_type.total_days or 0), 0.0
    return round(available + carryforward, 3)


def _held_now(available_leave, end_date, exclude, include_pending):
    """What is held now, before any reset, less the days that belong to a cycle after ``end_date``."""
    kind = available_leave.leave_type_id
    if compensatory_credits.tracked(kind) and not kind.reset:
        # No resets to project, but each credit must last through the final day.
        end_date = end_date or getattr(exclude, "start_date", None)
        return balance_on(available_leave, end_date, exclude, include_pending)
    now = balance_on(  # date.min: no reset has come yet
        available_leave, date.min, exclude=exclude, include_pending=include_pending
    )
    now.held_back = held_back_for_later(
        available_leave, end_date, exclude=exclude, include_pending=include_pending
    )
    return now


def best_balance(available_leave, end_date, exclude=None, include_pending=False):
    """The balance with the most days among what is held now and what each reset before ``end_date`` leaves."""
    options = [_held_now(available_leave, end_date, exclude, include_pending)]
    options += candidates(
        available_leave, end_date, exclude=exclude, include_pending=include_pending
    )
    return max(options, key=lambda balance: balance.total)


def reset_now_covers(available_leave, needed):
    """Whether resetting the balance today would leave enough for ``needed`` days."""
    leave_type = available_leave.leave_type_id
    if not leave_type.reset:
        return False
    available, carryforward = after_reset(
        leave_type,
        float(available_leave.available_days or 0),
        float(available_leave.carryforward_days or 0),
    )
    return round(available + carryforward, 3) + 1e-9 >= needed


def check(available_leave, end_date, needed, exclude=None, include_pending=False):
    """
    Whether ``needed`` days, for a leave ending on ``end_date``, fit.

    The balance held now comes first: a leave it covers is taken from it, however far ahead the dates are. When it
    falls short, the resets before the end date are tried in order and the first one that leaves enough is where
    the days are charged: approving brings the balance forward to that reset and no further. Days brought forward for
    a cycle are not there for a leave that ends before it starts. A leave type without a limit always fits.
    """
    needed = float(needed or 0)
    if not available_leave.leave_type_id.limit_leave:
        balance = Balance(
            available=float(available_leave.available_days or 0),
            carryforward=float(available_leave.carryforward_days or 0),
        )
        return Check(OK_NOW, needed, balance)
    now = _held_now(available_leave, end_date, exclude, include_pending)
    if now.total + 1e-9 >= needed:
        return Check(OK_NOW, needed, now)
    options = candidates(
        available_leave, end_date, exclude=exclude, include_pending=include_pending
    )
    for balance in options:
        if balance.total + 1e-9 >= needed:
            return Check(OK_FORECAST, needed, balance)
    best = max([now] + options, key=lambda balance: balance.total)
    return Check(
        SHORT, needed, best, can_reset_now=reset_now_covers(available_leave, needed)
    )
