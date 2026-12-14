"""Rotating shift rules: the shift, or week-off, a rotation gives a person on a date."""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta

OFF = "off"
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
WEEKOFF_MODES = (
    "shift",
    "fixed",
    "weeks",
    "work_rest",
    "none",
    "company",
    "cycle",
    "before_switch",
    "after_switch",
)
REST_MODES = ("work_rest", "before_switch", "after_switch")
MAX_BLOCK_DAYS = 366


@dataclass(frozen=True)
class RotationRule:
    """
    The rule a rotating shift follows besides its shifts.

    Attributes:
        weekoff: "shift" (follow each shift's weekly schedule), "fixed" (chosen weekdays),
            "weeks" (chosen weekdays in chosen occurrences of the month), "work_rest"
            (work some days, rest some days, on repeat), "none" (no week-offs of its own),
            "company" (only the company's weekly off days, which the roster applies),
            "cycle" (only the week-off blocks placed in the shift cycle),
            "before_switch" (the last rest_days of every shift) or "after_switch" (the
            first rest_days of every shift after the first).
        weekoff_days: weekday numbers (Monday is 0) for "fixed" and "weeks".
        weekoff_weeks: occurrences of the weekday in the month (first is 0) for "weeks".
        work_days: days worked in a "work_rest" cycle.
        rest_days: days rested in a "work_rest" cycle, or around a shift change.
        block_days: days each shift runs before the next, one per shift; empty uses the
            assignment's own length.
        rest_on_change: when True, the first day of each new shift is a week-off.
        cycle: the full order of the cycle, shift ids and OFF for week-off blocks; empty
            when the cycle is just the shifts in order.
    """

    weekoff: str = "shift"
    weekoff_days: tuple = ()
    weekoff_weeks: tuple = ()
    work_days: int = 5
    rest_days: int = 2
    block_days: tuple = ()
    rest_on_change: bool = False
    cycle: tuple = ()


def _ints(values, low, high):
    """
    The distinct integers of a list that lie within a range, sorted.

    Parameters:
        values: a list of numbers or numeric text.
        low: lowest value kept.
        high: highest value kept.

    Returns:
        tuple of ints.
    """
    found = set()
    for value in values or ():
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if low <= number <= high:
            found.add(number)
    return tuple(sorted(found))


def _cycle_entries(values):
    """
    Read a stored cycle: shift ids and "off" for week-off blocks.

    Returns:
        tuple of ids and OFF, or an empty tuple when anything is malformed.
    """
    if not isinstance(values, (list, tuple)):
        return ()
    found = []
    for value in values:
        if value == OFF:
            found.append(OFF)
        elif _ints([value], 1, 10**9):
            found.append(int(value))
        else:
            return ()
    return tuple(found)


def parse_rule(data):
    """
    Read a rule from the JSON stored on a rotating shift.

    Parameters:
        data: a dict, or anything else for the default rule.

    Returns:
        RotationRule. Unknown or malformed entries fall back to the defaults.
    """
    if not isinstance(data, dict):
        return RotationRule()
    weekoff = data.get("weekoff") if data.get("weekoff") in WEEKOFF_MODES else "shift"
    work = _ints([data.get("work_days")], 1, MAX_BLOCK_DAYS) or (5,)
    rest = _ints([data.get("rest_days")], 1, MAX_BLOCK_DAYS) or (2,)
    blocks = data.get("block_days")
    return RotationRule(
        weekoff=weekoff,
        weekoff_days=_ints(data.get("weekoff_days"), 0, 6),
        weekoff_weeks=_ints(data.get("weekoff_weeks"), 0, 4),
        work_days=work[0],
        rest_days=rest[0],
        block_days=(
            tuple(_ints([value], 1, MAX_BLOCK_DAYS)[0] for value in blocks)
            if isinstance(blocks, (list, tuple))
            and all(_ints([value], 1, MAX_BLOCK_DAYS) for value in blocks)
            else ()
        ),
        rest_on_change=bool(data.get("rest_on_change")),
        cycle=_cycle_entries(data.get("cycle")),
    )


def rule_to_data(rule):
    """
    The JSON form of a rule, for storing on a rotating shift.

    Parameters:
        rule: a RotationRule.

    Returns:
        dict.
    """
    return {
        "weekoff": rule.weekoff,
        "weekoff_days": list(rule.weekoff_days),
        "weekoff_weeks": list(rule.weekoff_weeks),
        "work_days": rule.work_days,
        "rest_days": rule.rest_days,
        "block_days": list(rule.block_days),
        "rest_on_change": rule.rest_on_change,
        "cycle": list(rule.cycle),
    }


def validate_rule(data, shifts=None):
    """
    Check the JSON of a rule.

    Parameters:
        data: the dict stored on a rotating shift.
        shifts: number of shifts in the cycle, to check the block lengths against.

    Returns:
        list of error messages; empty when the rule is valid.
    """
    if not data:
        return []
    if not isinstance(data, dict):
        return ["The rule must be an object."]
    errors = []
    mode = data.get("weekoff", "shift")
    if mode not in WEEKOFF_MODES:
        errors.append("Choose a valid week-off pattern.")
    if mode in ("fixed", "weeks") and not _ints(data.get("weekoff_days"), 0, 6):
        errors.append("Choose at least one week-off day.")
    if (
        mode == "weeks"
        and data.get("weekoff_weeks")
        and not _ints(data.get("weekoff_weeks"), 0, 4)
    ):
        errors.append("Choose valid weeks of the month.")
    if mode == "work_rest" and not _ints([data.get("work_days")], 1, MAX_BLOCK_DAYS):
        errors.append("Working days must be a positive number.")
    if mode in REST_MODES and not _ints([data.get("rest_days")], 1, MAX_BLOCK_DAYS):
        errors.append("Rest days must be a positive number.")
    cycle = data.get("cycle")
    if cycle:
        if not _cycle_entries(cycle):
            errors.append("The shift cycle is not valid.")
        else:
            if not [value for value in cycle if value != OFF]:
                errors.append("Choose at least one shift for the cycle.")
            if any(first == second == OFF for first, second in zip(cycle, cycle[1:])):
                errors.append("Do not place two week-offs one after another.")
            shifts = len(cycle)
    if mode == "cycle" and OFF not in (cycle or ()):
        errors.append("Add a week-off to the shift cycle first.")
    blocks = data.get("block_days")
    if blocks:
        if not isinstance(blocks, (list, tuple)) or not all(
            _ints([value], 1, MAX_BLOCK_DAYS) for value in blocks
        ):
            errors.append("Days per shift must be positive numbers.")
        elif shifts is not None and len(blocks) != shifts:
            errors.append("Give the days for every shift, or for none.")
    return errors


def cycle_ids(rotating_shift):
    """
    The ids of a rotating shift's shifts in order, without gaps.

    Parameters:
        rotating_shift: a RotatingShift.

    Returns:
        list of shift ids.
    """
    ids = [rotating_shift.shift1_id, rotating_shift.shift2_id]
    extra = (rotating_shift.additional_data or {}).get("additional_shifts") or []
    for value in extra:
        try:
            ids.append(int(value) if value else None)
        except (TypeError, ValueError):
            ids.append(None)
    return [shift_id for shift_id in ids if shift_id]


def owns_weekoffs(assign):
    """
    Whether a rotation sets its own rest days, so the company's weekly off days do not
    apply to the days it covers.

    Parameters:
        assign: a RotatingShiftAssign, with its rotating shift loaded.

    Returns:
        False for the patterns that follow the shift's schedule or the company's weekly
        off days; True for every other pattern. Holidays apply either way.
    """
    return parse_rule(assign.rotating_shift_id.rule).weekoff not in ("shift", "company")


def cycle_entries(rotating_shift):
    """
    The full cycle of a rotating shift: shift ids in order, with OFF for each week-off
    block placed in the cycle.

    Parameters:
        rotating_shift: a RotatingShift.

    Returns:
        list of shift ids and OFF.
    """
    entries = parse_rule(rotating_shift.rule).cycle
    real = cycle_ids(rotating_shift)
    if entries and {value for value in entries if value != OFF} == set(real):
        return list(entries)
    return real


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


def first_change(assign):
    """
    The date a rotation first moves to its first shift, counted from its start date.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        the date.
    """
    start = _as_date(assign.start_date)
    if assign.based_on == "weekly":
        target = WEEKDAYS.index((assign.rotate_every_weekend or "monday").lower())
        return start + timedelta(days=(target - start.weekday()) % 7)
    if assign.based_on == "monthly":
        this_month = _month_day(start.year, start.month, assign.rotate_every)
        if this_month >= start:
            return this_month
        following = _next_month(start)
        return _month_day(following.year, following.month, assign.rotate_every)
    return start + timedelta(days=max(int(assign.rotate_after_day or 1), 1))


def _following_change(assign, change, length):
    """
    The date a rotation moves on after a change date.

    Parameters:
        assign: a RotatingShiftAssign.
        change: the date of the change before.
        length: days the shift just started runs, for a rotation counted in days.

    Returns:
        the date.
    """
    if assign.based_on == "weekly":
        return change + timedelta(days=7)
    if assign.based_on == "monthly":
        following = _next_month(change)
        return _month_day(following.year, following.month, assign.rotate_every)
    return change + timedelta(days=length)


def _length(assign, lengths, index):
    """
    The days a shift of the cycle runs before the next one.

    Parameters:
        assign: a RotatingShiftAssign.
        lengths: days per shift from the rule, or empty.
        index: position of the shift in the cycle.

    Returns:
        number of days, at least 1.
    """
    if lengths:
        return lengths[index]
    return max(int(assign.rotate_after_day or 1), 1)


def _blocks(assign, size, lengths):
    """
    The shifts of a rotation in order, each with the date it starts.

    Parameters:
        assign: a RotatingShiftAssign counted in calendar days, weeks or months.
        size: number of shifts in the cycle.
        lengths: days per shift from the rule, or empty.

    Returns:
        generator of (start date, block number), endless. The shift of a block is
        ``cycle[(start_position + block number) % size]``.
    """
    start = _as_date(assign.start_date)
    number = 0
    if assign.based_on == "after" and assign.from_start:
        change = start
    else:
        change = first_change(assign)
        if assign.from_start and change > start:
            yield start, 0
            number = 1
    while True:
        index = (assign.start_position + number) % size
        yield change, number
        change = _following_change(assign, change, _length(assign, lengths, index))
        number += 1


def _is_off(rule, assign, day, shift_id, scheduled, edges=None):
    """
    Whether a day is a week-off under a rule.

    Parameters:
        rule: the RotationRule.
        assign: a RotatingShiftAssign.
        day: the date.
        shift_id: id of the shift the person is on.
        scheduled: dict of shift id to the weekdays the shift schedules.
        edges: (first day of the shift block, first day of the next block, whether it is
            not the first block) when the
            rotation is counted in calendar days, weeks or months.

    Returns:
        True for a week-off.
    """
    weekday = day.weekday()
    if rule.weekoff in ("none", "company", "cycle"):
        return False
    if rule.weekoff == "before_switch":
        return bool(edges) and day >= edges[1] - timedelta(days=rule.rest_days)
    if rule.weekoff == "after_switch":
        return (
            bool(edges) and edges[2] and day < edges[0] + timedelta(days=rule.rest_days)
        )
    if rule.weekoff == "fixed":
        return weekday in rule.weekoff_days
    if rule.weekoff == "weeks":
        return weekday in rule.weekoff_days and (
            not rule.weekoff_weeks or (day.day - 1) // 7 in rule.weekoff_weeks
        )
    if rule.weekoff == "work_rest":
        cycle = rule.work_days + rule.rest_days
        place = (
            (day - _as_date(assign.start_date)).days + assign.weekoff_offset
        ) % cycle
        return place >= rule.work_days
    weekdays = scheduled.get(shift_id)
    return bool(weekdays) and weekday not in weekdays


def _fill_calendar(assign, rule, cycle, lengths, low, high, scheduled):
    """
    Day by day shifts of a rotation counted in calendar days, weeks or months.

    Parameters:
        assign: a RotatingShiftAssign.
        rule: the RotationRule.
        cycle: shift ids in order.
        lengths: days per shift from the rule, or empty.
        low: first date wanted.
        high: last date wanted.
        scheduled: dict of shift id to scheduled weekdays.

    Returns:
        dict of date to shift id or OFF.
    """
    blocks = _blocks(assign, len(cycle), lengths)
    current = next(blocks)
    following = next(blocks)
    days = {}
    for day in _days(low, high):
        while following[0] <= day:
            current, following = following, next(blocks)
        shift_id = cycle[(assign.start_position + current[1]) % len(cycle)]
        if shift_id == OFF:
            days[day] = OFF
        elif rule.rest_on_change and current[1] > 0 and day == current[0]:
            days[day] = OFF
        elif _is_off(
            rule,
            assign,
            day,
            shift_id,
            scheduled,
            (current[0], following[0], current[1] > 0),
        ):
            days[day] = OFF
        else:
            days[day] = shift_id
    return days


def _fill_workdays(assign, rule, cycle, lengths, low, high, scheduled):
    """
    Day by day shifts of a rotation counted in working days.

    Parameters:
        assign: a RotatingShiftAssign.
        rule: the RotationRule.
        cycle: shift ids in order.
        lengths: working days per shift from the rule, or empty.
        low: first date wanted.
        high: last date wanted.
        scheduled: dict of shift id to scheduled weekdays.

    Returns:
        dict of date to shift id or OFF. With "before_switch" the rest days follow the
        last working day of a shift; with "after_switch" they open the next one.
    """
    days = {}
    number = worked = resting = 0
    advance = fresh = False
    day = _as_date(assign.start_date)
    while day <= high:
        index = (assign.start_position + number) % len(cycle)
        shift_id = cycle[index]
        if resting:
            value = OFF
            resting -= 1
            fresh = False
            if not resting and advance:
                number += 1
                worked = 0
                advance = False
                fresh = True
            if day >= low:
                days[day] = value
            day += timedelta(days=1)
            continue
        if shift_id == OFF:
            value = OFF
            worked += 1
        elif rule.rest_on_change and fresh:
            value = OFF
        elif _is_off(rule, assign, day, shift_id, scheduled):
            value = OFF
        else:
            value = shift_id
            worked += 1
        if value != OFF or shift_id == OFF:
            if worked >= _length(assign, lengths, index):
                if rule.weekoff == "before_switch" and shift_id != OFF:
                    resting = rule.rest_days
                    advance = True
                else:
                    number += 1
                    worked = 0
                    fresh = True
                    if rule.weekoff == "after_switch" and shift_id != OFF:
                        resting = rule.rest_days
                if day >= low:
                    days[day] = value
                day += timedelta(days=1)
                continue
        fresh = False
        if day >= low:
            days[day] = value
        day += timedelta(days=1)
    return days


def applies_from(assign):
    """
    The first date a rotation may put a person on a shift.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        its ``valid_from``; for an assignment made before that field existed, the day it
        was created, since earlier days were never rostered by it. None when neither
        is known.
    """
    if assign.valid_from:
        return assign.valid_from
    created = getattr(assign, "created_at", None)
    if created is None:
        return None
    if isinstance(created, datetime):
        from django.utils import timezone

        if timezone.is_aware(created):
            created = timezone.localtime(created)
        return created.date()
    return created


def rotation_days(assign, start, end, scheduled=None):
    """
    The shift a rotation puts a person on, day by day.

    Parameters:
        assign: a RotatingShiftAssign, with its rotating shift loaded.
        start: first date wanted.
        end: last date wanted.
        scheduled: dict of shift id to the weekdays the shift schedules, used by the
            "follow the shift's schedule" week-off pattern. A shift left out counts as
            working every day.

    Returns:
        dict of date to shift id, or OFF for a week-off. Dates the rotation does not
        cover (before its first shift or after it ends) are left out, so they fall back
        to the default shift.
    """
    shift = assign.rotating_shift_id
    cycle = cycle_entries(shift)
    if not cycle:
        return {}
    rule = parse_rule(shift.rule)
    lengths = rule.block_days if len(rule.block_days) == len(cycle) else ()
    if assign.based_on == "workdays":
        first = _as_date(assign.start_date)
    else:
        first = next(_blocks(assign, len(cycle), lengths))[0]
    low = max(start, first, applies_from(assign) or first)
    high = min(end, assign.valid_to or end)
    if low > high:
        return {}
    fill = _fill_workdays if assign.based_on == "workdays" else _fill_calendar
    return fill(assign, rule, cycle, lengths, low, high, scheduled or {})


def blocks_from(assign):
    """
    The shifts of a rotation in order, each with the date it starts, for display.

    Parameters:
        assign: a RotatingShiftAssign counted in calendar days, weeks or months.

    Returns:
        generator of (start date, shift id), endless; empty for a rotation with no
        shifts or one counted in working days.
    """
    shift = assign.rotating_shift_id
    cycle = cycle_entries(shift)
    if not cycle or assign.based_on == "workdays":
        return
    rule = parse_rule(shift.rule)
    lengths = rule.block_days if len(rule.block_days) == len(cycle) else ()
    for change, number in _blocks(assign, len(cycle), lengths):
        yield change, cycle[(assign.start_position + number) % len(cycle)]
