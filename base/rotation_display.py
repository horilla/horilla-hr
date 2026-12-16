"""Plain-text descriptions of a rotation for lists and detail views."""

from datetime import date

from django.utils.translation import gettext as _

from base.models import EmployeeShift
from base.rotation import OFF, cycle_entries, parse_rule, rotation_days

WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
ORDINALS = ["1st", "2nd", "3rd", "4th", "5th"]


def _names(entries):
    found = dict(
        EmployeeShift.objects.filter(
            pk__in=[entry for entry in entries if entry != OFF]
        ).values_list("pk", "employee_shift")
    )
    return [
        _("Week Off") if entry == OFF else found.get(entry, "?") for entry in entries
    ]


def _change(assign):
    if assign.based_on == "weekly":
        return _("Weekly On %(day)s") % {
            "day": str(assign.rotate_every_weekend).title()
        }
    if assign.based_on == "monthly":
        day = "Last" if assign.rotate_every == "last" else assign.rotate_every
        return _("Monthly On Day %(day)s") % {"day": day}
    unit = _("Working Days") if assign.based_on == "workdays" else _("Days")
    return _("Every %(days)s %(unit)s") % {
        "days": assign.rotate_after_day,
        "unit": unit,
    }


def cycle_rows(rotating):
    """
    The cycle of a rotating shift as rows of name and days.

    Parameters:
        rotating: a RotatingShift.

    Returns:
        list of dicts with "name" and "days"; a cycle without lengths of its own runs
        7 days a row, as the wizard defaults it.
    """
    entries = cycle_entries(rotating)
    lengths = parse_rule(rotating.rule).block_days
    aligned = lengths and len(lengths) == len(entries)
    return [
        {"name": name, "days": lengths[index] if aligned else 7}
        for index, name in enumerate(_names(entries))
    ]


def cycle_text(assign):
    """
    The cycle of a rotation: each shift or week off in order, with its days.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        str, such as "Evening (6d) → Week Off (1d) → Night (6d)" or, for a rotation that
        changes on one rhythm, "Morning → Night · Every 7 Days".
    """
    return cycle_label(assign.rotating_shift_id, _change(assign))


def cycle_label(rotating, rhythm=""):
    """
    The cycle of a rotating shift as text.

    Parameters:
        rotating: a RotatingShift.
        rhythm: how often it changes, for a cycle without days of its own; left off when
            empty.

    Returns:
        str.
    """
    entries = cycle_entries(rotating)
    names = _names(entries)
    lengths = parse_rule(rotating.rule).block_days
    if lengths and len(lengths) == len(entries):
        return " → ".join(f"{name} ({days}d)" for name, days in zip(names, lengths))
    text = " → ".join(names)
    return f"{text} · {rhythm}" if rhythm else text


def weekoff_text(assign):
    """
    Where the rest days of a rotation come from.

    Parameters:
        assign: a RotatingShiftAssign.

    Returns:
        str.
    """
    return weekoff_label(assign.rotating_shift_id)


def weekoff_label(rotating):
    """
    Where the rest days of a rotating shift come from, as text.

    Parameters:
        rotating: a RotatingShift.

    Returns:
        str.
    """
    rule = parse_rule(rotating.rule)
    mode = rule.weekoff
    days = ", ".join(WEEKDAY_SHORT[day] for day in rule.weekoff_days)
    if mode == "cycle":
        return _("From The Shift Cycle")
    if mode == "none":
        return _("None")
    if mode == "company":
        return _("Company Weekly Off Days")
    if mode == "fixed":
        return _("Fixed: %(days)s") % {"days": days}
    if mode == "weeks":
        weeks = ", ".join(ORDINALS[week] for week in rule.weekoff_weeks) or _("Every")
        return _("%(days)s: %(weeks)s Week") % {"days": days, "weeks": weeks}
    if mode == "work_rest":
        return _("Work %(work)s, Rest %(rest)s") % {
            "work": rule.work_days,
            "rest": rule.rest_days,
        }
    if mode == "before_switch":
        return _("%(days)s Before Each Change") % {"days": rule.rest_days}
    if mode == "after_switch":
        return _("%(days)s After Each Change") % {"days": rule.rest_days}
    return _("Follow Shift Schedule")


def current_text(assign, today=None):
    """
    The shift a rotation gives today, or "Week Off".

    Parameters:
        assign: a RotatingShiftAssign.
        today: the date; defaults to today.

    Returns:
        str; empty when the rotation does not cover today.
    """
    today = today or date.today()
    rule = parse_rule(assign.rotating_shift_id.rule)
    if rule.weekoff == "shift" or not assign.is_active:
        return str(assign.current_shift or "")
    value = rotation_days(assign, today, today).get(today)
    if value is None:
        return str(assign.current_shift or "")
    return _names([value])[0]
