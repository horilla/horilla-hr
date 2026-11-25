"""
summary.py

Monthly attendance summary — aggregation helpers and views.
HR-187: data aggregation layer
HR-188: view + URL
"""

import calendar
import datetime
import io
import json
from collections import defaultdict
from itertools import chain

import pandas as pd
from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext
from django.views.decorators.http import require_POST
from xlsxwriter.utility import xl_range

from attendance.methods.default_range import COOKIE as RANGE_COOKIE
from attendance.methods.default_range import CUSTOM as RANGE_CUSTOM
from attendance.methods.default_range import MODES as RANGE_MODES
from attendance.methods.default_range import START_DAY_COOKIE
from attendance.methods.default_range import choices as range_choices
from attendance.methods.default_range import chosen_mode as chosen_range_mode
from attendance.methods.default_range import (
    chosen_start_day,
    default_range,
    parse_start_day,
    range_for,
    start_day_choices,
    user_company,
)
from attendance.methods.leave_days import (  # noqa: F401  (re-exported: the week-off rule is used here and in tests)
    company_week_off_dates,
    employee_week_off_dates,
    excluded_dates,
    exclusion_sets,
    preload,
    preloaded,
    shared,
    shared_calendar_data,
)
from attendance.methods.utils import format_time, real_overtime_seconds
from attendance.models import (
    Attendance,
    AttendanceDailyHours,
    AttendanceSummaryHours,
    AttendanceSummaryOverride,
)
from base.methods import (
    employees_in_scope,
    filtersubordinatesemployeemodel,
    get_company_leave_dates,
    get_holiday_dates,
    get_working_days,
    paginator_qry,
)
from base.models import (
    Company,
    Department,
    EmployeeShift,
    Holidays,
    JobPosition,
    Roster,
    WorkType,
)
from employee.filters import EmployeeFilter
from employee.models import Employee, EmployeeTag
from horilla.decorators import hx_request_required, login_required, manager_can_enter
from horilla.methods import handle_no_permission

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _iter_dates(start, end):
    """Yield every date from start to end inclusive."""
    current = start
    while current <= end:
        yield current
        current += datetime.timedelta(days=1)


# ------------------------------------------------------------------ split days
# A day cut in two, each half being present, absent, paid leave or unpaid leave.
# It is kept in the resolution field itself ("split:P+A"), so no column is added.
SPLIT_PREFIX = "split:"
SPLIT_HALVES = {
    # code: (summary bucket, label, colour on the calendar -- the same as its button)
    "P": ("present", _("Present"), "#86efac"),
    "A": ("absent", _("Absent"), "#fca5a5"),
    "PL": ("paid_leave", _("Paid Leave"), "#93c5fd"),
    "UL": ("unpaid_leave", _("Unpaid Leave"), "#fdba74"),
    # Only worked out from the clock: the half of a day that fell short. Unpaid, like absence.
    "SH": ("absent", _("Short Hours"), "#fca5a5"),
}


def parse_split(resolution):
    """("P", "A") for "split:P+A"; None for anything that is not a valid split."""
    if not isinstance(resolution, str) or not resolution.startswith(SPLIT_PREFIX):
        return None
    halves = resolution[len(SPLIT_PREFIX) :].split("+")
    if len(halves) == 2 and all(code in SPLIT_HALVES for code in halves):
        return tuple(halves)
    return None


# Soft backgrounds for the status pills, one per half.
SPLIT_TINTS = {
    "P": "#d1fae5",
    "A": "#fee2e2",
    "PL": "#dbeafe",
    "UL": "#ffedd5",
    "SH": "#fee2e2",
}


def split_pill_bg(halves):
    """Two-colour pill background for a split day."""
    return f"linear-gradient(90deg,{SPLIT_TINTS[halves[0]]} 50%,{SPLIT_TINTS[halves[1]]} 50%)"


def split_label(resolution):
    """ "Half Present + Half Absent", for the banner and the history."""
    halves = parse_split(resolution)
    if not halves:
        return str(resolution)
    return " + ".join(f"{_('Half')} {SPLIT_HALVES[code][1]}" for code in halves)


def regularizes(resolution):
    """Does the resolution say the day was worked, so a holiday or week off is not all overtime?"""
    halves = parse_split(resolution)
    return resolution in ("full_present", "half_present", "half_absent") or bool(
        halves and "P" in halves
    )


def overtime_eligibility(overtime_seconds, condition):
    """(eligible, minimum_seconds): overtime can be approved once it reaches the rule's minimum."""
    from attendance.methods.utils import strtime_seconds

    minimum = (
        strtime_seconds(condition.minimum_overtime_to_approve)
        if condition and condition.minimum_overtime_to_approve
        else 0
    )
    return overtime_seconds > 0 and overtime_seconds >= minimum, minimum


def _day_overtime(emp, day, attendance, cap):
    """The overtime a day really has: all the hours on a day off, else what was worked beyond the minimum."""
    holidays, week_offs = exclusion_sets(emp, day, day)
    overtime = (
        (attendance.at_work_second or 0)
        if (day in holidays or day in week_offs)
        else real_overtime_seconds(
            attendance.at_work_second,
            attendance.minimum_hour,
            attendance.overtime_second,
        )
    )
    return min(overtime, cap) if cap else overtime


def pending_overtime_dates(emp, dates):
    """The days that have overtime meeting the validation rule's minimum and not yet approved."""
    from attendance.methods.utils import strtime_seconds
    from attendance.models import AttendanceValidationCondition

    condition = AttendanceValidationCondition.objects.first()
    cap = (
        strtime_seconds(condition.overtime_cutoff)
        if condition and condition.overtime_cutoff
        else 0
    )
    pending = []
    for day in dates:
        attendance = Attendance.objects.filter(
            employee_id=emp, attendance_date=day
        ).first()
        if not attendance or attendance.attendance_overtime_approve:
            continue
        if overtime_eligibility(_day_overtime(emp, day, attendance, cap), condition)[0]:
            pending.append(day)
    return pending


def approve_overtime_if_eligible(emp, dates):
    """
    Approve the overtime of each day that meets the validation rule's minimum; drop the mark on
    the rest. Returns the days approved.
    """
    from attendance.methods.utils import strtime_seconds
    from attendance.models import (
        AttendanceConflictResolution,
        AttendanceValidationCondition,
    )

    condition = AttendanceValidationCondition.objects.first()
    cap = (
        strtime_seconds(condition.overtime_cutoff)
        if condition and condition.overtime_cutoff
        else 0
    )
    approved = []
    for day in dates:
        attendance = Attendance.objects.filter(
            employee_id=emp, attendance_date=day
        ).first()
        if not attendance:
            continue
        if overtime_eligibility(_day_overtime(emp, day, attendance, cap), condition)[0]:
            Attendance.objects.filter(pk=attendance.pk).update(
                attendance_overtime_approve=True
            )
            approved.append(day)
        else:
            AttendanceConflictResolution._base_manager.filter(
                employee_id=emp, date=day, resolution="approve_ot"
            ).delete()
    return approved


def ot_counts(approved, resolution):
    """Is the overtime of a day counted: approved, or HR approved or regularized the day?"""
    return bool(approved) or resolution == "approve_ot" or regularizes(resolution)


def leave_day_fractions(leave, from_date, to_date, skip=()):
    """{date: (fraction, lead)} for one leave request, from its start/end breakdown.

    ``skip``: dates the leave does not take (holidays and week-offs its type excludes).

    A date is 0.5 when it is a start/end date taken as a first or second half. lead says
    which half of the day the leave covers ("first" or "second").
    """
    start = leave.start_date
    end = leave.end_date or start
    out = {}
    for d in _iter_dates(max(start, from_date), min(end, to_date)):
        if d in skip:
            continue
        breakdown = "full_day"
        if d == start:
            breakdown = leave.start_date_breakdown
        elif d == end:
            breakdown = leave.end_date_breakdown
        if breakdown in ("first_half", "second_half"):
            out[d] = (0.5, "first" if breakdown == "first_half" else "second")
        else:
            out[d] = (1.0, "first")
    return out


def leave_skip(leave, holidays, week_offs):
    """The dates this leave does not take: what its leave type excludes (holidays, week-offs)."""
    return excluded_dates(leave.leave_type_id, holidays, week_offs)


def partial_leave_days(leaves, from_date, to_date, holidays=(), week_offs=()):
    """Add up the leave on each date: ({date: (paid, unpaid, lead, name)}, full paid, full unpaid).

    ``holidays`` / ``week_offs``: the employee's own; a leave whose type excludes them does not
    count those days as leave.

    A date is "partial" when neither kind of leave covers all of it. The two sets hold the
    dates a leave covers completely.
    """
    slots = {}
    for lr in leaves:
        kind = "paid" if lr.leave_type_id.payment == "paid" else "unpaid"
        skip = leave_skip(lr, holidays, week_offs)
        for d, (frac, lead) in leave_day_fractions(
            lr, from_date, to_date, skip
        ).items():
            slot = slots.setdefault(
                d, {"paid": 0.0, "unpaid": 0.0, "lead": lead, "name": ""}
            )
            slot[kind] += frac
            slot["name"] = slot["name"] or lr.leave_type_id.name
            if frac < 1:
                slot["lead"] = lead
    partial, paid_full, unpaid_full = {}, set(), set()
    for d, slot in slots.items():
        paid, unpaid = min(slot["paid"], 1.0), min(slot["unpaid"], 1.0)
        if paid >= 1:
            paid_full.add(d)
        if unpaid >= 1:
            unpaid_full.add(d)
        if paid < 1 and unpaid < 1:
            partial[d] = (paid, min(unpaid, 1.0 - paid), slot["lead"], slot["name"])
    return partial, paid_full, unpaid_full


# How far into the half that is on leave a punch may reach before it counts as a clash: coming
# in early on a first-half leave, or leaving late on a second-half one. One place to change it.
HALF_LEAVE_GRACE_SECS = 30 * 60


def shift_hours_text(shift_times=None):
    """ "09:00 - 18:00, halves split at 13:30": the shift's hours and where the day is cut in two."""
    import datetime as _dt

    start, end = shift_times or (None, None)
    if start and end and start < end:
        base = _dt.date(2000, 1, 1)
        mid = (
            _dt.datetime.combine(base, start)
            + (_dt.datetime.combine(base, end) - _dt.datetime.combine(base, start)) / 2
        ).time()
        return _("%(start)s \u2013 %(end)s, halves split at %(mid)s") % {
            "start": f"{start:%H:%M}",
            "end": f"{end:%H:%M}",
            "mid": f"{mid:%H:%M}",
        }
    return _("No shift times set, halves split at 13:00")


def half_leave_label(lead, shift_times=None):
    """ "Second-half leave (13:30 - 18:00)": which half is on leave and when it runs."""
    import datetime as _dt

    name = _("First-half leave") if lead == "first" else _("Second-half leave")
    start, end = shift_times or (None, None)
    if start and end and start < end:
        base = _dt.date(2000, 1, 1)
        mid = (
            _dt.datetime.combine(base, start)
            + (_dt.datetime.combine(base, end) - _dt.datetime.combine(base, start)) / 2
        ).time()
        window = (
            f"{start:%H:%M} \u2013 {mid:%H:%M}"
            if lead == "first"
            else f"{mid:%H:%M} \u2013 {end:%H:%M}"
        )
    else:
        window = _("before 13:00") if lead == "first" else _("after 13:00")
    return f"{name} ({window})"


def half_leave_conflict(
    lead,
    clock_in,
    clock_out,
    shift_times=None,
    worked=0,
    min_secs=0,
    grace=HALF_LEAVE_GRACE_SECS,
):
    """
    What makes attendance clash with a half-day leave, in a sentence, or "" when it does not.

    Two things clash: working the shift's full minimum hours (a half-day leave leaves only the
    other half to work), and a punch reaching into the half on leave beyond ``grace``. The halves
    split at the middle of the shift (13:00 when the shift has no times); a punch with no
    clock-out yet counts at its clock-in. Night shifts are judged on hours alone.
    """
    import datetime as _dt

    if not clock_in:
        return ""
    if min_secs > 0 and worked >= min_secs:
        return _(
            "Worked the full %(hours)s, but with half the day on leave only half was needed."
        ) % {"hours": f"{min_secs // 3600}h {(min_secs % 3600) // 60:02d}m"}

    start, end = shift_times or (None, None)
    if start and end and end <= start:
        return ""
    base = _dt.date(2000, 1, 1)
    at = lambda t: _dt.datetime.combine(base, t)
    if start and end:
        mid = at(start) + (at(end) - at(start)) / 2
    else:
        mid = at(_dt.time(13, 0))
    slack = _dt.timedelta(seconds=grace)
    minutes = grace // 60
    first_in = at(clock_in)
    last_out = at(clock_out or clock_in)
    if last_out < first_in:
        last_out += _dt.timedelta(days=1)
    if lead == "first" and first_in < mid - slack:
        return _(
            "Clocked in at %(at)s, but the leave half runs until %(mid)s (up to %(min)s min early is allowed)."
        ) % {"at": f"{clock_in:%H:%M}", "mid": f"{mid:%H:%M}", "min": minutes}
    if lead != "first" and last_out > mid + slack:
        return _(
            "Worked until %(at)s, but the leave half starts at %(mid)s (up to %(min)s min late is allowed)."
        ) % {"at": f"{last_out:%H:%M}", "mid": f"{mid:%H:%M}", "min": minutes}
    return ""


def leave_half_clash(lead, clock_in, clock_out, shift_times=None, worked=0, min_secs=0):
    """True when ``half_leave_conflict`` finds a clash."""
    return bool(
        half_leave_conflict(lead, clock_in, clock_out, shift_times, worked, min_secs)
    )


def natural_halves(partial, got_attendance):
    """The two halves of a day with half-day leave: ("PL", "A"), ("P", "UL"), ("PL", "UL") ...

    The leave covers its half; the other half is present when attendance was found for
    it, otherwise absent. Paid leave comes first when both kinds are taken.
    """
    paid, unpaid, lead, _name = partial
    leave = ["PL"] * int(round(paid * 2)) + ["UL"] * int(round(unpaid * 2))
    if len(leave) >= 2:
        return tuple(leave[:2])
    other = "P" if got_attendance else "A"
    return (leave[0], other) if lead == "first" else (other, leave[0])


MAX_DAY_SECONDS = 24 * 3600


def day_history(employee, date, status_pill):
    """
    Every change made to one day, newest first, from the audit trail.

    status_pill(value) -> (label, background, foreground) for a saved status.
    Entries: {kind, icon, title, was, now, by, at}; was/now are pills (or None).
    """
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    from attendance.models import AttendanceConflictResolution, AttendanceDailyHours

    def actor_name(entry):
        user = entry.actor
        if user is None:
            return ""
        try:
            person = user.employee_get
            return f"{person.employee_first_name} {person.employee_last_name or ''}".strip()
        except Exception:
            return user.get_username()

    def hours_text(value):
        try:
            secs = int(float(value))
        except (TypeError, ValueError):
            return str(value)
        return f"{secs // 3600}h {(secs % 3600) // 60:02d}m"

    def pill(value):
        label, bg, fg = status_pill(value)
        return {"label": label, "bg": bg, "fg": fg}

    entries = []
    for model in (AttendanceConflictResolution, AttendanceDailyHours):
        logs = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(model),
            serialized_data__fields__employee_id=employee.pk,
            serialized_data__fields__date=date.isoformat(),
        ).select_related("actor")
        for entry in logs:
            fields = (entry.serialized_data or {}).get("fields", {})
            changes = entry.changes or {}
            item = {
                "at": entry.timestamp,
                "by": actor_name(entry),
                "was": None,
                "now": None,
            }
            if model is AttendanceConflictResolution:
                old, new = (
                    changes.get("resolution") or [None, fields.get("resolution")]
                )[:2]
                item["kind"] = "status"
                if entry.action == LogEntry.Action.DELETE:
                    item.update(
                        icon="refresh-outline",
                        title=_("Override cleared"),
                        was=pill(fields.get("resolution")),
                    )
                elif entry.action == LogEntry.Action.CREATE or old in (
                    None,
                    "None",
                    "",
                ):
                    item.update(
                        icon="checkmark-circle-outline",
                        title=_("Regularized as"),
                        now=pill(new),
                    )
                elif "resolution" in changes:
                    item.update(
                        icon="swap-horizontal-outline",
                        title=_("Changed"),
                        was=pill(old),
                        now=pill(new),
                    )
                else:
                    continue
            else:
                item["kind"] = "hours"
                new = (
                    changes.get("hours_second") or [None, fields.get("hours_second")]
                )[1]
                if entry.action == LogEntry.Action.DELETE:
                    item.update(icon="pencil-outline", title=_("Hours edit removed"))
                elif new in (None, "None") and "is_manually_edited" not in changes:
                    continue
                else:
                    item.update(
                        icon="pencil-outline",
                        title=_("Hours set to") + " " + hours_text(new),
                    )
            entries.append(item)
    entries.sort(key=lambda e: e["at"], reverse=True)
    return entries


def cell_groups(status, halves, conflict_with):
    """Which summary chips a calendar day belongs to, for the hover highlight.

    A day can belong to two: a split day or a Half Day counts in both halves' chips.
    """
    groups = set()
    if status in ("present", "half_present", "half_absent", "partial_hours"):
        groups.add("present")
    if status in ("absent", "short", "half_absent"):
        groups.add("absent")
    if status in ("paid_leave", "half_present"):
        groups.add("paid_leave")
    if status == "unpaid_leave":
        groups.add("unpaid_leave")
    if status in ("week_off", "holiday"):
        groups.add(status)
    for code in halves or ():
        groups.add(SPLIT_HALVES[code][0])
    if conflict_with in ("paid_leave", "unpaid_leave"):
        groups.add("conflict")
    return " ".join(sorted(groups))


def _future_half_style(part):
    """Colours for a day ahead with half-day leave: the leave half, and the half still to come."""
    if not part:
        return ""
    leave = "#93c5fd" if part[0] >= part[1] else "#fdba74"
    # The same colour as an upcoming day (.cal-future), dark theme included.
    upcoming = "var(--cal-upcoming,#f1f5f9)"
    first, second = (leave, upcoming) if part[2] == "first" else (upcoming, leave)
    return f"--h1:{first};--h2:{second}"


def cell_halves_data(status, halves):
    """ "group|colour,group|colour" for a day drawn in two halves, in drawing order, else "".

    The hover highlight uses it to light only the half that belongs to the chip.
    """
    if halves:
        pairs = [(SPLIT_HALVES[code][0], SPLIT_HALVES[code][2]) for code in halves]
    elif status == "half_present":
        pairs = [("present", "#86efac"), ("paid_leave", "#93c5fd")]
    elif status == "half_absent":
        pairs = [("absent", "#fca5a5"), ("present", "#86efac")]
    else:
        return ""
    return ",".join(f"{group}|{colour}" for group, colour in pairs)


def _secs_to_label(secs):
    """Format a duration in seconds as 'Hh MMm'."""
    secs = int(secs or 0)
    return f"{secs // 3600}h {(secs % 3600) // 60:02d}m"


# ---------------------------------------------------------------- group by
# What the summary can be grouped by, in the order the Group By picker offers it:
# key -> (label, how to read that value off an employee).
def _work_info_value(employee, attr, name_attr=None):
    info = getattr(employee, "employee_work_info", None)
    value = getattr(info, attr, None) if info else None
    if value is None:
        return None
    return getattr(value, name_attr) if name_attr else value


SUMMARY_GROUP_FIELDS = {
    "department": (
        _("Department"),
        lambda e: _work_info_value(e, "department_id", "department"),
    ),
    "job_position": (
        _("Job Position"),
        lambda e: _work_info_value(e, "job_position_id", "job_position"),
    ),
    "shift": (_("Shift"), lambda e: _work_info_value(e, "shift_id", "employee_shift")),
    "work_type": (
        _("Work Type"),
        lambda e: _work_info_value(e, "work_type_id", "work_type"),
    ),
    "company": (_("Company"), lambda e: _work_info_value(e, "company_id", "company")),
    "reporting_manager": (
        _("Reporting Manager"),
        lambda e: (lambda m: m.get_full_name() if m else None)(
            _work_info_value(e, "reporting_manager_id")
        ),
    ),
}
MAX_GROUP_LEVELS = 3

_GROUP_SUM_KEYS = (
    "present",
    "absent",
    "paid_leave",
    "unpaid_leave",
    "week_off",
    "holiday",
    "conflict_days",
    "resolved_conflicts",
    "worked_seconds",
    "regular_seconds",
    "overtime_seconds",
)


def parse_group_fields(values):
    """The requested group levels, in order: known keys only, no repeats, at most three."""
    keys = []
    for value in values:
        if value in SUMMARY_GROUP_FIELDS and value not in keys:
            keys.append(value)
    return keys[:MAX_GROUP_LEVELS]


def build_group_items(rows, keys, page_groups=None):
    """
    Nest the summary rows by the given group levels.

    Returns (top_level_nodes, flatten): top_level_nodes is the tree (so the caller can
    page it), and flatten(nodes) turns any slice of it into the flat, ordered list the
    table draws -- group rows and employee rows, each knowing its depth and the ids of
    the groups above it so the page can collapse them.
    """
    labels = {key: SUMMARY_GROUP_FIELDS[key][1] for key in keys}

    def group(items, level, path):
        read = labels[keys[level]]
        buckets = {}
        for row in items:
            buckets.setdefault(read(row["employee"]), []).append(row)
        # Named groups alphabetically, the "not set" bucket last.
        ordered = sorted(
            buckets, key=lambda v: (v is None, str(v).lower() if v is not None else "")
        )
        nodes = []
        for index, value in enumerate(ordered):
            members = buckets[value]
            gid = f"{path}-{index}" if path else f"g{index}"
            node = {
                "kind": "group",
                "gid": gid,
                "depth": level,
                "label": str(value) if value is not None else str(_("Not Set")),
                "is_unset": value is None,
                "level_name": str(SUMMARY_GROUP_FIELDS[keys[level]][0]),
                "count": len(members),
                "totals": {k: sum(r[k] for r in members) for k in _GROUP_SUM_KEYS},
            }
            totals = node["totals"]
            node["worked_label"] = _secs_to_label(totals["worked_seconds"])
            node["regular_label"] = _secs_to_label(totals["regular_seconds"])
            node["overtime_label"] = _secs_to_label(totals["overtime_seconds"])
            if level + 1 < len(keys):
                node["children"] = group(members, level + 1, gid)
                node["rows"] = []
            else:
                node["children"] = []
                node["rows"] = members
            nodes.append(node)
        return nodes

    top = group(rows, 0, "")

    def flatten(nodes, ancestors=()):
        out = []
        for node in nodes:
            item = dict(node)
            item["anc"] = " ".join(ancestors)
            item["indent"] = 8 + node["depth"] * 16
            out.append(item)
            chain = ancestors + (node["gid"],)
            out.extend(flatten(node["children"], chain))
            for row in node["rows"]:
                out.append(
                    {
                        "kind": "row",
                        "row": row,
                        "depth": node["depth"] + 1,
                        "anc": " ".join(chain),
                        "indent": 8 + (node["depth"] + 1) * 16,
                    }
                )
        return out

    return top, flatten


def _count_leave_days_in_range(leave_qs, from_date, to_date, off_dates):
    """
    Given a queryset of approved LeaveRequest objects (with leave_type_id
    pre-fetched), return two dicts keyed by employee PK:
        paid_map   {emp_pk: int}
        unpaid_map {emp_pk: int}

    Only days that fall within [from_date, to_date] AND are not already
    company/holiday off-days are counted.
    """
    off_set = set(off_dates)
    paid_map = defaultdict(int)
    unpaid_map = defaultdict(int)

    for leave in leave_qs:
        eff_start = max(leave.start_date, from_date)
        eff_end = min(leave.end_date or leave.start_date, to_date)
        if eff_start > eff_end:
            continue

        days = sum(1 for d in _iter_dates(eff_start, eff_end) if d not in off_set)
        emp_pk = leave.employee_id_id
        if leave.leave_type_id.payment == "paid":
            paid_map[emp_pk] += days
        else:
            unpaid_map[emp_pk] += days

    return paid_map, unpaid_map


# ---------------------------------------------------------------------------
# Public aggregation function (HR-187)
# ---------------------------------------------------------------------------


def build_monthly_summary(from_date, to_date, employee_qs):
    """
    Compute per-employee attendance summary for [from_date, to_date].

    Args:
        from_date   : datetime.date  — range start (inclusive)
        to_date     : datetime.date  — range end   (inclusive)
        employee_qs : Employee queryset filtered to the relevant company/dept

    Returns:
        rows            : list of dicts, one per employee
        total_working   : int — working days in the range (excl. company/public holidays)
        summary_totals  : dict — fleet-wide aggregated counts
    """
    from leave.models import LeaveRequest  # local import to avoid circular

    # -- 1. Working days (respects CompanyLeaves + public Holidays) ----------
    working_data = get_working_days(from_date, to_date)
    total_working = working_data["total_working_days"]
    off_dates = working_data["company_leave_dates"]  # combined, used for leave counting

    # -- 1b. Public holidays (separate column) --------------------------------
    holiday_dates_set = set(
        d for d in get_holiday_dates(from_date, to_date) if from_date <= d <= to_date
    )
    total_holidays = len(holiday_dates_set)

    # -- 1c. Company leave dates (fallback week-off when no roster) -----------
    raw_cl = list(
        set(
            get_company_leave_dates(from_date.year)
            + get_company_leave_dates(to_date.year)
        )
    )
    total_company_leaves = len([d for d in raw_cl if from_date <= d <= to_date])

    # -- 2. Attendance per employee (single DB hit, hour-based) ---------------
    # Fetch worked seconds + minimum per record; classify as full (1.0),
    # half (0.5), or absent (0.0) using the default grace time.
    # Using values() + Python loop instead of annotate(Count()) avoids the
    # GROUP BY join-multiplication caused by HorillaCompanyManager's work-info
    # join.
    from attendance.methods.utils import strtime_seconds as _strtime_secs
    from attendance.models import GraceTime as _GraceTime

    emp_pks = list(employee_qs.values_list("pk", flat=True))

    grace_secs = 0
    _dg = _GraceTime.objects.filter(is_default=True, is_active=True).first()
    if _dg:
        grace_secs = _dg.allowed_time_in_secs or 0

    att_records = Attendance.objects.filter(
        employee_id__in=emp_pks,
        attendance_date__range=(from_date, to_date),
    ).values(
        "employee_id_id",
        "at_work_second",
        "overtime_second",
        "attendance_overtime_approve",
        "minimum_hour",
        "attendance_date",
        "attendance_clock_in",
        "attendance_clock_out",
        "shift_id_id",
    )
    att_clock_map = defaultdict(
        dict
    )  # {emp_pk: {date: (clock_in, clock_out, worked, min, shift)}}
    att_shift_ids = set()

    att_dates_map = defaultdict(set)  # {emp_pk: set(dates)} — conflict detection
    att_date_value_map = defaultdict(dict)  # {emp_pk: {date: 0.5|1.0}} — per-date value
    att_date_secs_map = defaultdict(
        dict
    )  # {emp_pk: {date: at_work_second}} — raw seconds
    # {emp_pk: {date: overtime_second}} — already computed per-record as
    # max(0, at_work_second - minimum_hour), with minimum_hour forced to
    # "00:00" on days with no shift schedule (holiday/company leave) — so
    # unscheduled days are entirely overtime.
    att_date_ot_secs_map = defaultdict(dict)
    att_ot_approved_map = defaultdict(set)  # {emp_pk: dates whose overtime is approved}
    for _r in att_records:
        _pk = _r["employee_id_id"]
        _date = _r["attendance_date"]
        _worked = _r["at_work_second"] or 0
        _min_secs = _strtime_secs(_r["minimum_hour"]) if _r.get("minimum_hour") else 0
        if _min_secs > 0:
            _eff_min = max(0, _min_secs - grace_secs)
            if _worked >= _eff_min:
                _val = 1.0
            elif _worked >= _eff_min / 2:
                _val = 0.5
            else:
                _val = 0.0  # hours too low — attendance exists but doesn't count
        else:
            _val = 1.0
        att_dates_map[_pk].add(_date)
        att_clock_map[_pk][_date] = (
            _r["attendance_clock_in"],
            _r["attendance_clock_out"],
            _worked,
            _min_secs,
            _r["shift_id_id"],
        )
        if _r["shift_id_id"]:
            att_shift_ids.add(_r["shift_id_id"])
        att_date_value_map[_pk][_date] = _val
        att_date_secs_map[_pk][_date] = _worked
        att_date_ot_secs_map[_pk][_date] = real_overtime_seconds(
            _worked, _r["minimum_hour"], _r["overtime_second"]
        )
        if _r["attendance_overtime_approve"]:
            att_ot_approved_map[_pk].add(_date)

    # -- 2b. Batch-load shift schedules for hours computation -----------------
    from base.models import EmployeeShiftSchedule
    from employee.models import EmployeeWorkInformation as _EWI

    _DAY_NAMES = [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]

    emp_shift_map = {}  # {emp_pk: shift_pk or None}
    for _wi in _EWI.objects.filter(employee_id__in=emp_pks).values(
        "employee_id_id", "shift_id_id"
    ):
        emp_shift_map[_wi["employee_id_id"]] = _wi["shift_id_id"]

    shift_pk_set = {v for v in emp_shift_map.values() if v} | att_shift_ids
    shift_day_secs = defaultdict(dict)  # {shift_pk: {day_name: seconds}}
    shift_day_times = defaultdict(dict)  # {shift_pk: {day_name: (start, end)}}
    if shift_pk_set:
        for _ss in (
            EmployeeShiftSchedule.objects.filter(shift_id__in=shift_pk_set)
            .select_related("day")
            .values(
                "shift_id_id",
                "day__day",
                "minimum_working_hour",
                "start_time",
                "end_time",
            )
        ):
            _spk = _ss["shift_id_id"]
            _day = _ss["day__day"]
            shift_day_times[_spk][_day] = (_ss["start_time"], _ss["end_time"])
            _secs = (
                _strtime_secs(_ss["minimum_working_hour"])
                if _ss["minimum_working_hour"]
                else 0
            )
            shift_day_secs[_spk][_day] = _secs

    # -- 2c. Load existing manually-edited hours (never overwritten by compute) --
    hours_override_map = {}  # {emp_pk: hours_second}
    for _h in AttendanceSummaryHours.objects.filter(
        employee_id__in=emp_pks,
        from_date=from_date,
        to_date=to_date,
        is_manually_edited=True,
    ).values("employee_id_id", "hours_second"):
        hours_override_map[_h["employee_id_id"]] = _h["hours_second"]

    # -- 2d. Per-day manual hours from the calendar editor --------------------
    daily_manual_map = defaultdict(dict)  # {emp_pk: {date: hours_second}}
    for _dh in AttendanceDailyHours.objects.filter(
        employee_id__in=emp_pks,
        date__range=(from_date, to_date),
        is_manually_edited=True,
    ).values("employee_id_id", "date", "hours_second"):
        daily_manual_map[_dh["employee_id_id"]][_dh["date"]] = _dh["hours_second"]

    # -- 3. Approved leave requests overlapping the range (single DB hit) ----
    leave_qs = (
        LeaveRequest.objects.filter(
            employee_id__in=emp_pks,
            status__in=["approved", "cancel_requested"],
            start_date__lte=to_date,
        )
        .filter(
            # end_date null means single-day leave starting at start_date
            end_date__isnull=False,
            end_date__gte=from_date,
        )
        .select_related("leave_type_id")
    )
    # Also include single-day leaves (end_date is null) within range
    single_day_qs = LeaveRequest.objects.filter(
        employee_id__in=emp_pks,
        status__in=["approved", "cancel_requested"],
        start_date__range=(from_date, to_date),
        end_date__isnull=True,
    ).select_related("leave_type_id")
    from itertools import chain

    all_leaves = list(chain(leave_qs, single_day_qs))

    # -- 3b. Roster-based week-off per employee (single DB hit); read before the leaves, which
    #        may exclude an employee's week-offs ------------------------------------------
    roster_qs = Roster.objects.filter(
        employee_id__in=emp_pks,
        date__range=(from_date, to_date),
    ).values("employee_id", "is_off", "date")
    roster_rows_per_emp = defaultdict(list)  # {emp_pk: [(date, is_off)]}
    for entry in roster_qs:
        roster_rows_per_emp[entry["employee_id"]].append(
            (entry["date"], entry["is_off"])
        )

    # Per-employee per-date leave tracking (paid / unpaid, for conflict detection)
    leave_dates_per_emp = defaultdict(set)
    paid_day_dates_per_emp = defaultdict(set)  # {emp_pk: set(paid-leave dates)}
    unpaid_day_dates_per_emp = defaultdict(set)  # {emp_pk: set(unpaid-leave dates)}
    # Half-day leave is kept apart: the rest of that day is worked out from attendance.
    part_leave_per_emp = defaultdict(
        dict
    )  # {emp_pk: {date: (paid, unpaid, lead, name)}}
    _leaves_by_emp = defaultdict(list)
    for _lr in all_leaves:
        _leaves_by_emp[_lr.employee_id_id].append(_lr)
    for _pk, _lrs in _leaves_by_emp.items():
        _own_off = employee_week_off_dates(
            roster_rows_per_emp.get(_pk, ()),
            {d for d in raw_cl if from_date <= d <= to_date},
            from_date,
            to_date,
        )
        _partial, _paid_full, _unpaid_full = partial_leave_days(
            _lrs, from_date, to_date, holiday_dates_set, _own_off
        )
        part_leave_per_emp[_pk] = _partial
        paid_day_dates_per_emp[_pk] |= _paid_full
        unpaid_day_dates_per_emp[_pk] |= _unpaid_full
        leave_dates_per_emp[_pk] |= _paid_full | _unpaid_full
        # Half paid plus half unpaid fills the day, so attendance on it is a clash too.
        leave_dates_per_emp[_pk] |= {d for d, p in _partial.items() if p[0] + p[1] >= 1}

    # -- 5. Batch-fetch conflict resolutions (with type) for all employees ----
    from attendance.models import AttendanceConflictResolution

    resolutions_per_emp = defaultdict(dict)  # {emp_pk: {date: resolution_str}}
    for r in AttendanceConflictResolution.objects.filter(
        date__range=(from_date, to_date),
    ).values("employee_id_id", "date", "resolution"):
        resolutions_per_emp[r["employee_id_id"]][r["date"]] = r["resolution"]
    # Flat date-set form kept for conflict-resolution count logic
    resolutions_by_emp = {pk: set(d.keys()) for pk, d in resolutions_per_emp.items()}

    # -- 6. Build per-employee rows using per-date iteration -----------------
    # This is the only correct way to apply HR overrides to summary counts.
    # O(employees × days_in_range) — for a 30-day window with 200 employees
    # that is ~6 000 iterations; well within acceptable bounds.
    rows = []
    total_present = total_absent = total_paid = total_unpaid = total_week_off = 0.0
    total_holiday = 0
    total_reg_holiday = total_reg_week_off = 0
    total_conflicts = 0

    off_set = frozenset(off_dates)  # company leaves + public holidays
    company_off_dates = {d for d in raw_cl if from_date <= d <= to_date}
    all_dates_in_range = list(_iter_dates(from_date, to_date))

    # Resolution → (bucket, value) for direct overrides
    _RES_BUCKET = {
        "full_present": ("present", 1.0),
        "half_present": ("present", 0.5),
        "half_absent": ("present", 0.5),
        "absent": ("absent", 1.0),
        "paid_leave": ("paid_leave", 1.0),
        "unpaid_leave": ("unpaid_leave", 1.0),
        "holiday": ("holiday", 1.0),
        "week_off": ("week_off", 1.0),
    }

    emp_computed_hours = {}  # {emp_pk: hours_second} — filled per employee below
    hours_upsert = []  # AttendanceSummaryHours instances to bulk-upsert

    _today_d = datetime.date.today()
    for emp in employee_qs.select_related(
        "employee_work_info__department_id",
        "employee_work_info__job_position_id",
    ):
        _att_vals = att_date_value_map.get(emp.pk, {})
        _att_secs = att_date_secs_map.get(emp.pk, {})
        _paid_dates = paid_day_dates_per_emp.get(emp.pk, set())
        _unpaid_dates = unpaid_day_dates_per_emp.get(emp.pk, set())
        _part_leave = part_leave_per_emp.get(emp.pk, {})
        _emp_off = employee_week_off_dates(
            roster_rows_per_emp.get(emp.pk, ()), company_off_dates, from_date, to_date
        )
        _resolutions = resolutions_per_emp.get(emp.pk, {})
        _shift_pk = emp_shift_map.get(emp.pk)
        _shift_sched = shift_day_secs.get(_shift_pk, {}) if _shift_pk else {}
        _daily_hrs = daily_manual_map.get(emp.pk, {})  # per-day manual overrides

        present = paid_leave = unpaid_leave = week_off = holiday_c = absent = 0.0
        # Parts of ``absent``, kept apart so the summary can say what is in it: hours that fell
        # short of the shift, days with no clock-out (a missing punch), and days (or halves)
        # that have not happened yet.
        short_hours = missing_punches = upcoming_days = 0.0
        # Holidays and week-offs that exist only because the day was regularised to one.
        reg_holiday = reg_week_off = 0.0
        hours_second = 0

        for d in all_dates_in_range:
            res = _resolutions.get(d)

            # Direct HR override — use as-is
            # A day cut in two: each half goes to its own bucket.
            halves = parse_split(res)
            if halves:
                for code in halves:
                    bucket = SPLIT_HALVES[code][0]
                    if bucket == "present":
                        present += 0.5
                    elif bucket == "absent":
                        absent += 0.5
                    elif bucket == "paid_leave":
                        paid_leave += 0.5
                    else:
                        unpaid_leave += 0.5
                if "P" in halves:
                    _day_name = _DAY_NAMES[d.weekday()]
                    _full_secs = _shift_sched.get(_day_name, 0) or 28800
                    _day_manual = _daily_hrs.get(d)
                    hours_second += (
                        _day_manual
                        if _day_manual is not None
                        else int(_full_secs * 0.5 * halves.count("P"))
                    )
                continue

            bucket_info = _RES_BUCKET.get(res)
            if bucket_info is not None:
                bucket, val = bucket_info
                if bucket == "present":
                    present += val
                elif bucket == "paid_leave":
                    paid_leave += val
                elif bucket == "unpaid_leave":
                    unpaid_leave += val
                elif bucket == "absent":
                    absent += val
                elif bucket == "holiday":
                    holiday_c += val
                    if d not in holiday_dates_set:
                        reg_holiday += val
                elif bucket == "week_off":
                    week_off += val
                    if d not in _emp_off:
                        reg_week_off += val

                # A regularised half day is half a day present and half a day
                # absent, the same as a half day that came from the clock. The
                # absent half was missing here, so the day counted 0.5 paid and
                # 0.5 nothing -- paid plus unpaid fell short of the month, and
                # the missing half was never deducted from pay.
                if (
                    bucket == "present"
                    and val < 1.0
                    and d not in off_set
                    and d not in holiday_dates_set
                    and d not in _emp_off
                ):
                    # Half Day: the other half is paid leave. Half Absent: it is absent.
                    if res == "half_present":
                        paid_leave += 1.0 - val
                    else:
                        absent += 1.0 - val

                # Hours for regularized present days (per-day manual override wins)
                if bucket == "present":
                    _day_name = _DAY_NAMES[d.weekday()]
                    _full_secs = _shift_sched.get(_day_name, 0) or 28800  # 8h default
                    _day_manual = _daily_hrs.get(d)
                    hours_second += (
                        _day_manual
                        if _day_manual is not None
                        else int(_full_secs * val)
                    )
                continue

            if res == "partial_hours":
                # Count as present proportionally: actual_secs / shift_min (capped at 1.0)
                _actual_secs = _att_secs.get(d, 0)
                _day_name = _DAY_NAMES[d.weekday()]
                _full_secs = _shift_sched.get(_day_name, 0) or 28800
                val = (
                    min(1.0, _actual_secs / _full_secs)
                    if _full_secs > 0
                    else (1.0 if _actual_secs > 0 else 0.0)
                )
                present += val
                if val < 1.0:
                    absent += 1.0 - val
                    short_hours += 1.0 - val
                _day_manual = _daily_hrs.get(d)
                hours_second += _day_manual if _day_manual is not None else _actual_secs
                continue

            # Legacy "attendance" / "leave" — fall through to natural
            # No resolution — natural computation

            # Half-day leave: the leave covers its half. The other half is present when the
            # attendance reaches it, otherwise absent (half leave + half absent).
            _part = _part_leave.get(d)
            if (
                _part
                and d not in off_set
                and d not in holiday_dates_set
                and d not in _emp_off
                and (_part[0] + _part[1] < 1 or d not in _att_vals)
            ):
                paid_leave += _part[0]
                unpaid_leave += _part[1]
                _rest = 1.0 - _part[0] - _part[1]
                if _rest > 0:
                    _got = min(_att_vals.get(d, 0.0), _rest)
                    present += _got
                    absent += _rest - _got
                    if d > _today_d:
                        upcoming_days += _rest - _got
                _day_manual = _daily_hrs.get(d)
                hours_second += (
                    _day_manual if _day_manual is not None else _att_secs.get(d, 0)
                )
                continue

            if d in _att_vals:
                val = _att_vals[d]
                if d in holiday_dates_set:
                    holiday_c += 1.0  # HO — attendance on holiday
                elif d in _emp_off:
                    week_off += 1.0  # WO — attendance on week-off
                else:
                    present += val
                    # Half the shift or more but not all of it: the other half fell
                    # short, so it is unpaid. Hours too low to count: absent.
                    if val < 1.0:
                        absent += 1.0 - val
                        if att_clock_map.get(emp.pk, {}).get(d, (None, None))[1]:
                            short_hours += 1.0 - val
                        else:
                            missing_punches += 1.0 - val  # clocked in, never out
                # Actual hours (per-day manual override wins)
                _day_manual = _daily_hrs.get(d)
                hours_second += (
                    _day_manual if _day_manual is not None else _att_secs.get(d, 0)
                )
            elif d in _paid_dates:
                paid_leave += 1.0
            elif d in _unpaid_dates:
                unpaid_leave += 1.0
            elif d in holiday_dates_set:
                holiday_c += 1.0
            elif d in _emp_off:
                week_off += 1.0
            elif d not in off_set:
                absent += 1.0  # working day with no activity
                if d > _today_d:
                    upcoming_days += 1.0  # ...that has not happened yet

        # Conflict detection (uses raw data, not overrides). Attendance on a
        # holiday/week-off is normal overtime work, not a data discrepancy —
        # only attendance overlapping approved leave counts as a conflict.
        att_dates = att_dates_map.get(emp.pk, set())
        emp_leave_dates = leave_dates_per_emp.get(emp.pk, set())
        conflict_date_set = att_dates & emp_leave_dates
        # Attendance inside the half of a day that is on leave is a clash too.
        for _d, _p in _part_leave.items():
            if (
                _p[0] + _p[1] < 1
                and _d in att_dates
                and _d not in off_set
                and _d not in holiday_dates_set
                and _d not in _emp_off
                and leave_half_clash(
                    _p[2],
                    *att_clock_map[emp.pk][_d][:2],
                    # The shift the day was worked on; the employee's own when it was not recorded.
                    shift_day_times.get(
                        att_clock_map[emp.pk][_d][4] or emp_shift_map.get(emp.pk), {}
                    ).get(_DAY_NAMES[_d.weekday()]),
                    *att_clock_map[emp.pk][_d][2:4],
                )
            ):
                conflict_date_set.add(_d)
        conflict_days = len(conflict_date_set)

        emp_resolved_dates = resolutions_by_emp.get(emp.pk, set())
        resolved_conflicts = len(conflict_date_set & emp_resolved_dates)

        # Resolve final hours (manual override wins)
        emp_computed_hours[emp.pk] = hours_second
        if emp.pk in hours_override_map:
            final_hours = hours_override_map[emp.pk]
            is_hours_edited = True
        else:
            final_hours = hours_second
            is_hours_edited = False
            hours_upsert.append(
                AttendanceSummaryHours(
                    employee_id_id=emp.pk,
                    from_date=from_date,
                    to_date=to_date,
                    hours_second=hours_second,
                    is_manually_edited=False,
                )
            )

        _fh, _fm = final_hours // 3600, (final_hours % 3600) // 60
        hours_label = f"{_fh}h {_fm:02d}m"

        # Worked / Regular / Overtime breakdown for this employee over the
        # period — from raw attendance, independent of the credited
        # hours_second above. Overtime splits into three sources:
        #   - ot_regular:  worked beyond minimum_hour on a normal working day
        #   - ot_week_off: any attendance on a week-off day (entirely OT)
        #   - ot_holiday:  any attendance on a holiday (entirely OT)
        _emp_ot_secs = att_date_ot_secs_map.get(emp.pk, {})
        ot_regular_seconds = ot_week_off_seconds = ot_holiday_seconds = 0
        ot_pending_seconds = 0
        _emp_ot_ok = att_ot_approved_map.get(emp.pk, set())
        for _d, _wsec in _att_secs.items():
            # HR has explicitly regularized this day away from its holiday/
            # week-off classification (Full Present / Half Day) — treat the
            # hours like a normal working day (regular + capped OT) instead
            # of counting them entirely as holiday/week-off overtime.
            _regularized = regularizes(_resolutions.get(_d))
            _day_ot = (
                _wsec
                if ((_d in holiday_dates_set or _d in _emp_off) and not _regularized)
                else _emp_ot_secs.get(_d, 0)
            )
            # Only overtime that is approved, or on a day HR regularized, is counted.
            if not ot_counts(_d in _emp_ot_ok, _resolutions.get(_d)):
                ot_pending_seconds += _day_ot
            elif _d in holiday_dates_set and not _regularized:
                ot_holiday_seconds += _day_ot
            elif _d in _emp_off and not _regularized:
                ot_week_off_seconds += _day_ot
            else:
                ot_regular_seconds += _day_ot

        worked_seconds = sum(_att_secs.values())
        overtime_seconds = ot_regular_seconds + ot_week_off_seconds + ot_holiday_seconds
        regular_seconds = worked_seconds - overtime_seconds - ot_pending_seconds

        rows.append(
            {
                "employee": emp,
                "present": present,
                # Whole days stay whole numbers; half a day of leave (a split day) shows as .5.
                "paid_leave": paid_leave if paid_leave % 1 else int(paid_leave),
                "unpaid_leave": unpaid_leave if unpaid_leave % 1 else int(unpaid_leave),
                "absent": absent,
                "short_hours": short_hours,
                "missing_punches": missing_punches,
                "upcoming_days": upcoming_days,
                "total_working": total_working,
                "week_off": int(week_off),
                "holiday": int(holiday_c),
                "regularised_holiday": int(reg_holiday),
                "regularised_week_off": int(reg_week_off),
                # Working days for THIS employee, as the day loop above
                # actually attributed them. total_working beside it is
                # company-wide -- get_working_days() is called without an
                # employee -- so on anyone whose roster differs from the
                # default the two disagree, and a row that does not reconcile
                # with itself is unreadable. Derived from the same buckets, so
                # by construction it always adds up.
                "working_days": present + paid_leave + unpaid_leave + absent,
                "conflict_days": conflict_days,
                "resolved_conflicts": resolved_conflicts,
                "unresolved_conflicts": conflict_days - resolved_conflicts,
                # The actual days still awaiting a decision, not just how many.
                # A bulk regularisation template is only useful if it can be
                # handed back pre-filled with the rows that need answering.
                "unresolved_conflict_dates": sorted(
                    conflict_date_set - emp_resolved_dates
                ),
                "hours_second": final_hours,
                "hours_label": hours_label,
                "is_hours_edited": is_hours_edited,
                "worked_seconds": worked_seconds,
                "regular_seconds": regular_seconds,
                "overtime_seconds": overtime_seconds,
                "ot_pending_seconds": ot_pending_seconds,
                "ot_pending_label": _secs_to_label(ot_pending_seconds),
                "worked_label": _secs_to_label(worked_seconds),
                "regular_label": _secs_to_label(regular_seconds),
                "overtime_label": _secs_to_label(overtime_seconds),
                "ot_regular_seconds": ot_regular_seconds,
                "ot_week_off_seconds": ot_week_off_seconds,
                "ot_holiday_seconds": ot_holiday_seconds,
                "ot_regular_label": _secs_to_label(ot_regular_seconds),
                "ot_week_off_label": _secs_to_label(ot_week_off_seconds),
                "ot_holiday_label": _secs_to_label(ot_holiday_seconds),
            }
        )

        total_present += present
        total_absent += absent
        total_paid += paid_leave
        total_unpaid += unpaid_leave
        total_week_off += week_off
        total_holiday += holiday_c
        total_reg_holiday += reg_holiday
        total_reg_week_off += reg_week_off
        total_conflicts += conflict_days

    # Bulk-upsert computed hours (only for non-manually-edited records)
    if hours_upsert:
        AttendanceSummaryHours.objects.bulk_create(
            hours_upsert,
            update_conflicts=True,
            unique_fields=["employee_id", "from_date", "to_date"],
            update_fields=["hours_second"],
        )

    # Stated totals win over counted ones. Applied last, over the finished
    # rows, so everything derived from the counts -- paid_days, the conflict
    # figures, the fleet totals below -- is computed from what HR actually
    # stated rather than from figures it has already replaced.
    overrides = {
        o.employee_id_id: o
        for o in AttendanceSummaryOverride.objects.filter(
            employee_id__in=[r["employee"].pk for r in rows],
            from_date=from_date,
            to_date=to_date,
        )
    }
    if overrides:
        for row in rows:
            override = overrides.get(row["employee"].pk)
            if override is not None:
                override.applied_to(row)

        total_present = sum(r["present"] for r in rows)
        total_absent = sum(r["absent"] for r in rows)
        total_paid = sum(r["paid_leave"] for r in rows)
        total_unpaid = sum(r["unpaid_leave"] for r in rows)
        total_conflicts = sum(r["unresolved_conflicts"] for r in rows)

    summary_totals = {
        "total_employees": len(rows),
        "total_present": total_present,
        "total_absent": total_absent,
        "total_paid_leave": total_paid,
        "total_unpaid_leave": total_unpaid,
        "week_off": total_week_off,
        "holiday": total_holiday,
        "regularised_holiday": int(total_reg_holiday),
        "regularised_week_off": int(total_reg_week_off),
        "total_conflicts": total_conflicts,
    }

    return rows, total_working, summary_totals


# ---------------------------------------------------------------------------
# Views (HR-188)
# ---------------------------------------------------------------------------


def expected_employees(employee_qs, from_date, to_date):
    """
    The employees the summary lists: those with a shift, plus anyone without one who has
    attendance in the range. Someone with no shift is never expected in, so listing them
    would only show a row of absences. The dashboards' rule (expected_employee_ids).
    """
    from attendance.dashboard import expected_employee_ids

    return employee_qs.filter(
        pk__in=expected_employee_ids(employee_qs, from_date, to_date)
    )


def _parse_date(value, fallback):
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return fallback


@login_required
@manager_can_enter("attendance.view_attendance")
def attendance_monthly_summary(request):
    """
    Full-page view for the monthly attendance summary.
    Renders the shell (filter bar + stat cards + empty table).
    The table is populated via HTMX on load.
    """
    from_date_default, to_date_default = default_range(request)

    # Employee/Department/Job Position/Shift/Work Type render as AJAX-
    # searched Select2 comboboxes now (see monthly_summary.html) rather
    # than pre-rendering every instance as an <option> tag -- Employee in
    # particular doesn't scale as a full dump. Only the currently-selected
    # instances need a real <option> here (select2's own preload
    # requirement), same pattern as HorillaFilterSet._apply_ajax_fields.
    context = {
        "range_choices": range_choices(request),
        "range_mode": chosen_range_mode(request),
        "start_day_choices": start_day_choices(),
        "start_day": chosen_start_day(request),
        "from_date": request.GET.get("from_date", from_date_default.isoformat()),
        "to_date": request.GET.get("to_date", to_date_default.isoformat()),
        # Bound to the request the same way from_date/to_date/is_active
        # already are -- without an explicit value= of their own, these two
        # had nothing telling the browser what to show on a fresh render, so
        # a plain reload (Clear All's own mechanism) could still show
        # whatever the browser last had typed into that field, independent
        # of the page the server just sent back with no filter applied.
        "search": request.GET.get("search", ""),
        "name_or_badge": request.GET.get("name_or_badge", ""),
        "selected_employees": Employee.objects.filter(
            pk__in=request.GET.getlist("employee_id")
        ),
        "selected_departments": Department.objects.filter(
            pk__in=request.GET.getlist("department_id")
        ),
        "selected_job_positions": JobPosition.objects.filter(
            pk__in=request.GET.getlist("job_position_id")
        ),
        "selected_shifts": EmployeeShift.objects.filter(
            pk__in=request.GET.getlist("shift_id")
        ),
        "selected_work_types": WorkType.objects.filter(
            pk__in=request.GET.getlist("work_type_id")
        ),
        # Advanced section -- less commonly filtered on than Work Info's own
        # fields, but already fully supported server-side for free: the
        # table/export views build EmployeeFilter(request.GET), which
        # already declares company_id/reporting_manager_id/tags/is_active
        # and applies whichever of them are present in the querystring via
        # its own .qs, no new backend filtering logic needed here.
        "selected_companies": Company.objects.filter(
            pk__in=request.GET.getlist("employee_work_info__company_id")
        ),
        "selected_reporting_managers": Employee.objects.filter(
            pk__in=request.GET.getlist("employee_work_info__reporting_manager_id")
        ),
        "selected_tags": EmployeeTag.objects.filter(
            pk__in=request.GET.getlist("employee_work_info__tags")
        ),
        "is_active": request.GET.get("is_active", ""),
        "pd": request.GET.urlencode(),
        "view": page_view(request),
        # The table's first request: the page's own filters plus the view it opens on.
        "table_pd": _with_view(request.GET, page_view(request)),
    }
    # Same fields msRenderFilterTags() (monthly_summary.html) counts as "an
    # extra filter is on" -- not from_date/to_date, which always carry a
    # value and so would show the Filter button as permanently active. Set
    # here too, not only by that script, so the button's accent border and
    # count badge are right from the very first response rather than only
    # after the page's own JS runs.
    # One count per FIELD, not per selected value -- three employees picked
    # is one active filter ("Employee"), the same as the chip row shows,
    # not three.
    active_filter_count = sum(
        1
        for present in (
            request.GET.get("search"),
            request.GET.get("name_or_badge"),
            request.GET.get("is_active"),
            request.GET.getlist("employee_id"),
            request.GET.getlist("department_id"),
            request.GET.getlist("job_position_id"),
            request.GET.getlist("shift_id"),
            request.GET.getlist("work_type_id"),
            request.GET.getlist("employee_work_info__company_id"),
            request.GET.getlist("employee_work_info__reporting_manager_id"),
            request.GET.getlist("employee_work_info__tags"),
            parse_group_fields(request.GET.getlist("nested_fields")),
        )
        if present
    )
    context["active_filter_count"] = active_filter_count
    chosen = parse_group_fields(request.GET.getlist("nested_fields"))
    context["group_options"] = [
        (key, label) for key, (label, _read) in SUMMARY_GROUP_FIELDS.items()
    ]
    context["nested_selected"] = chosen or [""]
    context["group_max_levels"] = MAX_GROUP_LEVELS
    return render(request, "attendance/monthly_summary/monthly_summary.html", context)


# Below this share of scheduled days present, an employee is listed as low on attendance.
LOW_ATTENDANCE_SHARE = 0.6

SUMMARY_VIEWS = ("list", "daily", "summary")


def _with_view(query, view):
    """The querystring of ``query`` with ``view`` set."""
    query = query.copy()
    query["view"] = view
    return query.urlencode()


def summary_view(request):
    """Which view the page is on: the list (default), the day-wise grid, or the summary dashboard."""
    view = request.GET.get("view")
    return view if view in SUMMARY_VIEWS else "list"


SUMMARY_VIEW_COOKIE = "ms_view"


@login_required
@require_POST
def monthly_summary_default_range(request):
    """Remember the range the summary opens on (this month, previous month, pay period)."""
    mode = request.POST.get("mode")
    if mode not in RANGE_MODES:
        return JsonResponse({"error": "mode"}, status=400)
    start_day = chosen_start_day(request)
    if mode == RANGE_CUSTOM:
        start_day = parse_start_day(request.POST.get("start_day"))
        if start_day is None:
            return JsonResponse({"error": str(_("Choose A Start Day."))}, status=400)
    start, end = range_for(
        mode, datetime.date.today(), user_company(request), start_day
    )
    response = JsonResponse(
        {"from_date": start.isoformat(), "to_date": end.isoformat()}
    )
    response.set_cookie(RANGE_COOKIE, mode, max_age=31536000, samesite="Lax")
    if mode == RANGE_CUSTOM:
        response.set_cookie(
            START_DAY_COOKIE, str(start_day), max_age=31536000, samesite="Lax"
        )
    return response


def page_view(request):
    """The view the page opens on: the one in the address, else the one last used, else the list."""
    chosen = request.GET.get("view") or request.COOKIES.get(SUMMARY_VIEW_COOKIE)
    return chosen if chosen in SUMMARY_VIEWS else "list"


def _share(part, whole):
    return (part / whole) if whole else 0


def _render_dashboard(request, employee_qs, from_date, to_date):
    """The Summary view: attendance mix, a few findings, and the period's figures as cards."""
    import math

    rows, total_working, totals = build_monthly_summary(from_date, to_date, employee_qs)
    present = totals["total_present"]
    absent = totals["total_absent"]
    paid = totals["total_paid_leave"]
    unpaid = totals["total_unpaid_leave"]
    scheduled = present + absent + paid + unpaid
    short_hours = sum(row["short_hours"] for row in rows)
    missing = sum(row["missing_punches"] for row in rows)
    upcoming = sum(row["upcoming_days"] for row in rows)

    mix = [
        {"key": "present", "label": _("Present"), "value": present, "color": "#059669"},
        {"key": "absent", "label": _("Absent"), "value": absent, "color": "#dc2626"},
        {"key": "paid", "label": _("Paid Leave"), "value": paid, "color": "#2f6fba"},
        {
            "key": "unpaid",
            "label": _("Unpaid Leave"),
            "value": unpaid,
            "color": "#d9a23d",
        },
    ]
    radius = 64
    circumference = 2 * math.pi * radius
    for item in mix:
        item["percent"] = round(_share(item["value"], scheduled) * 100)

    # The donut cuts Absent into what it is made of, side by side, so the group reads as one block
    # (and an outer arc marks it): plain absence, short hours, missing punches, days still to come.
    plain_absent = max(0, absent - short_hours - missing - upcoming)
    absent_parts = [
        {
            "key": "absent",
            "label": _("Absent"),
            "value": plain_absent,
            "color": "#dc2626",
        },
        {
            "key": "short",
            "label": _("Short Hours"),
            "value": short_hours,
            "color": "#ec4899",
        },
        {
            "key": "missing",
            "label": _("Missing Punch"),
            "value": missing,
            "color": "#f97316",
        },
        {
            "key": "upcoming",
            "label": _("Upcoming"),
            "value": upcoming,
            "color": "#94a3b8",
        },
    ]
    for part in absent_parts:
        part["percent"] = round(_share(part["value"], scheduled) * 100)
    slices = [mix[0], *absent_parts, mix[2], mix[3]]
    used = 0.0
    group_start = group_share = 0.0
    for item in slices:
        share = _share(item["value"], scheduled)
        item["dash"] = (
            f"{share * circumference:.2f} {circumference - share * circumference:.2f}"
        )
        item["offset"] = f"{-used * circumference:.2f}"
        if item is absent_parts[0]:
            group_start = used
        if item in absent_parts:
            group_share += share
        used += share
    # The outer arc over the Absent block, on a ring just outside the donut.
    outer_radius = radius + 15
    outer_circumference = 2 * math.pi * outer_radius
    group_dash = f"{group_share * outer_circumference:.2f} {outer_circumference - group_share * outer_circumference:.2f}"
    group_offset = f"{-group_start * outer_circumference:.2f}"

    # Departments: how many there are, and which one is absent the most.
    by_dept = {}
    below = 0
    for row in rows:
        name = str(
            _work_info_value(row["employee"], "department_id", "department") or ""
        ) or str(_("No Department"))
        bucket = by_dept.setdefault(name, {"absent": 0.0, "scheduled": 0.0})
        row_scheduled = (
            row["present"] + row["absent"] + row["paid_leave"] + row["unpaid_leave"]
        )
        bucket["absent"] += row["absent"]
        bucket["scheduled"] += row_scheduled
        if row_scheduled and row["present"] / row_scheduled < LOW_ATTENDANCE_SHARE:
            below += 1
    worst = None
    for name, bucket in by_dept.items():
        ratio = _share(bucket["absent"], bucket["scheduled"])
        if bucket["scheduled"] and (worst is None or ratio > worst[1]):
            worst = (name, ratio)

    chosen = Department.objects.filter(pk__in=request.GET.getlist("department_id"))
    period = (
        f"{from_date:%d %b %Y}"
        if from_date == to_date
        else f"{from_date:%d %b %Y} \u2013 {to_date:%d %b %Y}"
    )

    context = {
        "period": period,
        "total_working": total_working,
        "departments_label": (
            ", ".join(d.department for d in chosen) if chosen else _("All Departments")
        ),
        "department_count": len([n for n in by_dept]),
        "mix": mix,
        "slices": slices,
        "absent_parts": absent_parts,
        "outer_radius": outer_radius,
        "group_dash": group_dash,
        "group_offset": group_offset,
        "scheduled": scheduled,
        "worked_percent": round(_share(present, scheduled) * 100),
        "circumference": f"{circumference:.2f}",
        "radius": radius,
        "worst_department": worst[0] if worst else "",
        "worst_percent": round(worst[1] * 100) if worst else 0,
        "below_count": below,
        "low_share_percent": round(LOW_ATTENDANCE_SHARE * 100),
        "totals": totals,
        "absent_percent": round(_share(absent, scheduled) * 100),
        # What the absent figure is made of: short hours, days still to come, and what is left.
        "short_hours": short_hours,
        "missing_punches": missing,
        "upcoming_days": upcoming,
        "plain_absent": max(0, absent - short_hours - missing - upcoming),
        "present_percent": round(_share(present, scheduled) * 100),
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
    }
    return render(request, "attendance/monthly_summary/table_dashboard.html", context)


# The day-wise view draws one column per date; past this many the columns stop being readable.
DAILY_VIEW_MAX_DAYS = 62

_DAILY_CODES = {
    "present": "P",
    "half_present": "HD",
    "half_absent": "HA",
    "partial_hours": "PH",
    "short": "SH",
    "absent": "A",
    "paid_leave": "PL",
    "unpaid_leave": "UL",
    # A week off is left blank, like a day still to come: nobody is expected in.
    "week_off": "",
    "holiday": "H",
    "weekend": "",
    "future": "",
}

# A week off or holiday someone worked on: the hours are overtime, so the day shows "OT".
_WORKED_OFF_DAY = {"week_off_ot": "week_off", "holiday_ot": "holiday"}


def _worked_off_day_label(kind, pending):
    if kind == "holiday":
        if pending:
            return _("Holiday Overtime, Pending Approval")
        return _("Holiday Overtime")
    if pending:
        return _("Week Off Overtime, Pending Approval")
    return _("Week Off Overtime")


def _daily_status_labels():
    return {
        "present": _("Present"),
        "half_present": _("Half Day"),
        "half_absent": _("Half Absent"),
        "partial_hours": _("Partial Hours"),
        "short": _("Short Hours"),
        "absent": _("Absent"),
        "paid_leave": _("Paid Leave"),
        "unpaid_leave": _("Unpaid Leave"),
        "week_off": _("Week Off"),
        "holiday": _("Holiday"),
        "weekend": _("Week Off"),
        "future": _("Upcoming"),
        "split": _("Split Day"),
    }


def daily_cell(cell):
    """One day of the day-wise view, from the same cell the calendar draws for that day."""
    if not cell:
        return {
            "status": "none",
            "date": "",
            "conflict_with": "",
            "code": "",
            "title": "",
            "style": "",
            "conflict": False,
            "resolved": False,
        }
    status = cell["status"]
    labels = _daily_status_labels()
    worked_off = (
        _WORKED_OFF_DAY.get(cell.get("conflict_with"))
        if status in ("week_off", "holiday")
        else None
    )
    if worked_off:
        code = pgettext("summary code", "OT")
        label = _worked_off_day_label(worked_off, cell.get("ot_pending"))
    elif status == "split":
        code = "/".join(cell.get("halves") or ())
        label = cell.get("split_label") or labels["split"]
    elif cell.get("future_part"):
        part = cell["future_part"]
        code = ("PL" if part[0] else "UL") + "/\u2013"
        label = f"{cell.get('detail') or labels.get(status, '')} ({_('half day')}, {_('rest upcoming')})"
    else:
        code = _DAILY_CODES.get(status, "")
        label = labels.get(status, status)
    title = f"{cell['date']:%d %b %Y} \u2014 {label}"
    # The day's clock times, split days included.
    if cell.get("detail") and not cell.get("future_part"):
        title += f" ({cell['detail']})"
    if cell.get("conflict_reason"):
        title += f" \u26a0 {cell['conflict_reason']}"
    elif cell.get("is_conflict"):
        title += f" \u26a0 {_('conflict')}"
    if cell.get("hours_label"):
        title += f" \u2022 {cell['hours_label']}"
    return {
        "status": status,
        "date": cell["date"].isoformat(),
        "conflict_with": cell.get("conflict_with") or "",
        "code": code,
        "title": title,
        "style": cell.get("split_style") or "",
        "ahead": bool(cell.get("future_part")),
        "worked_off": bool(worked_off),
        "conflict": bool(cell.get("is_conflict")),
        "resolved": bool(cell.get("resolution")) and not cell.get("is_conflict"),
    }


def build_daily_rows(employees, from_date, to_date):
    """``[{"employee", "cells"}]``: each employee's status for every date from ``from_date`` to ``to_date``."""
    dates = [
        from_date + datetime.timedelta(days=i)
        for i in range((to_date - from_date).days + 1)
    ]
    rows = []
    with shared_calendar_data():
        _preload_calendar_rows(employees, from_date, to_date)
        for emp in employees:
            context = _build_calendar_context(emp, from_date, to_date)
            by_date = {
                c["date"]: c
                for m in context["months"]
                for w in m["weeks"]
                for c in w
                if c and c["status"] != "out_of_range"
            }
            rows.append(
                {"employee": emp, "cells": [daily_cell(by_date.get(d)) for d in dates]}
            )
    return rows


def _render_daily(request, employee_qs, from_date, to_date):
    """The Day-wise view of the summary: employees down, dates across, a status in each cell."""
    days = (to_date - from_date).days + 1
    too_long = days > DAILY_VIEW_MAX_DAYS
    today = datetime.date.today()
    dates = (
        []
        if too_long
        else [from_date + datetime.timedelta(days=i) for i in range(days)]
    )
    page = None
    rows = []
    if not too_long:
        ordered = employee_qs.order_by("employee_first_name", "employee_last_name")
        page = paginator_qry(ordered, request.GET.get("page"))
        rows = build_daily_rows(list(page), from_date, to_date)
    context = {
        "rows": rows,
        "page": page,
        "days": [
            {"date": d, "weekend": d.weekday() >= 5, "today": d == today} for d in dates
        ],
        "too_long": too_long,
        "max_days": DAILY_VIEW_MAX_DAYS,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "period_text": f"{from_date:%d %b %Y} \u2013 {to_date:%d %b %Y}",
        "pd": request.GET.urlencode(),
        "total_employee_count": employee_qs.count(),
    }
    return render(request, "attendance/monthly_summary/table_daily.html", context)


@login_required
@manager_can_enter("attendance.view_attendance")
@hx_request_required
def attendance_monthly_summary_table(request):
    """
    HTMX partial — returns the summary table rows.
    Triggered by the Filter button and on initial page load.
    """
    default_from, default_to = default_range(request)
    from_date = _parse_date(request.GET.get("from_date"), default_from)
    to_date = _parse_date(request.GET.get("to_date"), default_to)

    if from_date > to_date:
        from_date, to_date = to_date, from_date

    employee_filter = EmployeeFilter(request.GET)
    employee_qs = filtersubordinatesemployeemodel(
        request, employee_filter.qs, "attendance.view_attendance"
    )

    # Multi-select filters — handled explicitly here (getlist + __in) rather
    # than through EmployeeFilter's own auto-generated single-value fields,
    # so this stays local to the summary page instead of changing the
    # shared EmployeeFilter's widgets/behavior for every other page that
    # reuses it. Param names deliberately don't match EmployeeFilter's own
    # "employee_work_info__department_id"-style field names, so it ignores
    # them entirely and there's no double-filtering.
    emp_ids = request.GET.getlist("employee_id")
    if emp_ids:
        employee_qs = employee_qs.filter(pk__in=emp_ids)

    dept_ids = request.GET.getlist("department_id")
    if dept_ids:
        employee_qs = employee_qs.filter(employee_work_info__department_id__in=dept_ids)

    job_position_ids = request.GET.getlist("job_position_id")
    if job_position_ids:
        employee_qs = employee_qs.filter(
            employee_work_info__job_position_id__in=job_position_ids
        )

    shift_ids = request.GET.getlist("shift_id")
    if shift_ids:
        employee_qs = employee_qs.filter(employee_work_info__shift_id__in=shift_ids)

    work_type_ids = request.GET.getlist("work_type_id")
    if work_type_ids:
        employee_qs = employee_qs.filter(
            employee_work_info__work_type_id__in=work_type_ids
        )

    employee_qs = employee_qs.distinct()
    # Employees picked by name are shown whatever their shift.
    if not emp_ids:
        employee_qs = expected_employees(employee_qs, from_date, to_date)

    view = summary_view(request)
    if view == "daily":
        return _render_daily(request, employee_qs, from_date, to_date)
    if view == "summary":
        return _render_dashboard(request, employee_qs, from_date, to_date)

    rows, total_working, summary_totals = build_monthly_summary(
        from_date, to_date, employee_qs
    )

    # Sorting — mirrors the outcome of HorillaListView's sortby() (query
    # param + toggling asc/desc, arrows reflected in the header) without its
    # session-cached Reverse()-object machinery, since `rows` here is a
    # plain list of dicts built by build_monthly_summary(), not a queryset
    # a .order_by() could apply to. "Working Days" is deliberately excluded
    # (like HorillaListView leaves some columns out of its sortby_mapping)
    # since it's the same fleet-wide value on every row — sorting by it is
    # a no-op.
    def _dept_name(row):
        work_info = getattr(row["employee"], "employee_work_info", None)
        dept = getattr(work_info, "department_id", None) if work_info else None
        return (getattr(dept, "department", "") or "").lower()

    SORT_KEYS = {
        "employee": lambda r: r["employee"].get_full_name().lower(),
        "badge_id": lambda r: (r["employee"].badge_id or "").lower(),
        "department": _dept_name,
        "present": lambda r: r["present"],
        "absent": lambda r: r["absent"],
        "paid_leave": lambda r: r["paid_leave"],
        "unpaid_leave": lambda r: r["unpaid_leave"],
        "week_off": lambda r: r["week_off"],
        "holiday": lambda r: r["holiday"],
        "conflicts": lambda r: r["conflict_days"],
        "worked": lambda r: r["worked_seconds"],
        "regular": lambda r: r["regular_seconds"],
        "overtime": lambda r: r["overtime_seconds"],
    }
    sort_key = request.GET.get("sort")
    sort_dir = request.GET.get("dir", "asc")
    if sort_key in SORT_KEYS:
        rows = sorted(rows, key=SORT_KEYS[sort_key], reverse=(sort_dir == "desc"))

    # Same convention as HorillaListView.select_all(): every pk matching the
    # current filters (not just this page) is baked into the "Select" button
    # at render time, so clicking it needs no extra request. Derived from
    # `rows` (the same list summary_totals/"Employees" is built from) rather
    # than a second, independent employee_qs.count() -- that separate call
    # can land on a different result than what actually built the rows/stats
    # below it (e.g. a queryset re-evaluated under different company-scoping
    # thread-local state), so anchoring both to one already-verified source
    # guarantees they can never disagree.
    select_all_ids = json.dumps([row["employee"].pk for row in rows])
    total_employee_count = len(rows)

    # Group By: the rows nested by up to three levels. Pagination then works on the
    # top-level groups (so a group is never split across pages) and every group row
    # carries the totals of the people inside it.
    group_keys = parse_group_fields(request.GET.getlist("nested_fields"))
    group_items = []
    if group_keys:
        top_groups, flatten = build_group_items(rows, group_keys)
        rows = paginator_qry(top_groups, request.GET.get("page"))
        group_items = flatten(list(rows))
    else:
        rows = paginator_qry(rows, request.GET.get("page"))

    context = {
        "rows": rows,
        "grouped": bool(group_keys),
        "group_options": [
            (key, label) for key, (label, _read) in SUMMARY_GROUP_FIELDS.items()
        ],
        "group_selected": [(key, SUMMARY_GROUP_FIELDS[key][0]) for key in group_keys],
        "group_selected_keys": group_keys,
        "group_items": group_items,
        "group_labels": [str(SUMMARY_GROUP_FIELDS[k][0]) for k in group_keys],
        "total_working": total_working,
        "summary_totals": summary_totals,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "period_text": f"{from_date:%d %b %Y} \u2013 {to_date:%d %b %Y}",
        "pd": request.GET.urlencode(),
        "select_all_ids": select_all_ids,
        "total_employee_count": total_employee_count,
        "sort_key": sort_key,
        "sort_dir": sort_dir,
    }
    return render(request, "attendance/monthly_summary/table_partial.html", context)


@login_required
@manager_can_enter("attendance.view_attendance")
def attendance_monthly_summary_export(request):
    """
    HR-190 — Download the current summary as an XLSX file.
    Accepts the same GET params as the table view (no pagination).
    """
    default_from, default_to = default_range(request)
    from_date = _parse_date(request.GET.get("from_date"), default_from)
    to_date = _parse_date(request.GET.get("to_date"), default_to)

    if from_date > to_date:
        from_date, to_date = to_date, from_date

    # Rows checked via the table's own selection checkboxes take priority
    # over the filter bar entirely — picking specific rows is a more
    # deliberate, specific choice than whatever broader filters happen to
    # be set, matching "export only what I selected" rather than "export
    # what I selected, further narrowed by filters I may have forgotten
    # were still applied". filtersubordinatesemployeemodel() still applies
    # so a manager can't export a subordinate outside their scope by
    # crafting the request manually.
    selected_ids = request.GET.getlist("employee_ids")
    if selected_ids:
        employee_qs = filtersubordinatesemployeemodel(
            request,
            Employee.objects.filter(pk__in=selected_ids),
            "attendance.view_attendance",
        )
    else:
        employee_filter = EmployeeFilter(request.GET)
        employee_qs = filtersubordinatesemployeemodel(
            request, employee_filter.qs, "attendance.view_attendance"
        )
        emp_id = request.GET.get("employee_id")
        if emp_id:
            employee_qs = employee_qs.filter(pk=emp_id)
        else:
            employee_qs = expected_employees(employee_qs, from_date, to_date)

    rows, total_working, _extra = build_monthly_summary(from_date, to_date, employee_qs)

    # Build DataFrame
    data = []
    for row in rows:
        emp = row["employee"]
        work_info = getattr(emp, "employee_work_info", None)
        data.append(
            {
                str(_("Employee")): emp.get_full_name(),
                str(_("Badge ID")): emp.badge_id or "",
                str(_("Department")): getattr(
                    getattr(work_info, "department_id", None), "department", ""
                )
                or "",
                str(_("Designation")): getattr(
                    getattr(work_info, "job_position_id", None), "job_position", ""
                )
                or "",
                str(_("Present Days")): row["present"],
                str(_("Absent Days")): row["absent"],
                str(_("Paid Leave Days")): row["paid_leave"],
                str(_("Unpaid Leave Days")): row["unpaid_leave"],
                str(_("Working Days")): total_working,
                str(_("Week Off")): row["week_off"],
                str(_("Holiday")): row["holiday"],
                str(_("Hours")): row.get("hours_label", "0h 00m"),
            }
        )

    columns = [
        str(_("Employee")),
        str(_("Badge ID")),
        str(_("Department")),
        str(_("Designation")),
        str(_("Present Days")),
        str(_("Absent Days")),
        str(_("Paid Leave Days")),
        str(_("Unpaid Leave Days")),
        str(_("Working Days")),
        str(_("Week Off")),
        str(_("Holiday")),
        str(_("Hours")),
    ]
    df = pd.DataFrame(data, columns=columns) if data else pd.DataFrame(columns=columns)

    company = getattr(request, "selected_company_instance", None)
    company_title = getattr(company, "company", "") if company else ""
    company_logo = getattr(company, "icon", "") if company else ""
    date_range_str = f"{from_date}  TO  {to_date}"
    report_title = str(_("Monthly Attendance Summary"))

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        df.to_excel(writer, index=False, sheet_name="Summary", startrow=6)
        workbook = writer.book
        worksheet = writer.sheets["Summary"]

        # Header formats
        company_fmt = workbook.add_format(
            {"bold": True, "font_size": 16, "align": "center", "valign": "vcenter"}
        )
        title_fmt = workbook.add_format(
            {
                "bold": True,
                "font_size": 14,
                "align": "center",
                "valign": "vcenter",
                "font_color": "#dc3545",
            }
        )
        date_fmt = workbook.add_format(
            {"italic": True, "font_size": 11, "align": "center", "valign": "vcenter"}
        )

        total_cols = len(df.columns)
        worksheet.merge_range(
            xl_range(0, 0, 0, total_cols - 1), company_title, company_fmt
        )
        worksheet.merge_range(
            xl_range(1, 0, 2, total_cols - 1), report_title, title_fmt
        )
        worksheet.merge_range(
            xl_range(3, 0, 3, total_cols - 1), date_range_str, date_fmt
        )

        if company_logo:
            try:
                import os

                worksheet.insert_image(
                    "A1",
                    str(os.path.join(settings.MEDIA_ROOT, str(company_logo))),
                    {"x_scale": 0.25, "y_scale": 0.25},
                )
            except Exception:
                pass

        # Column-level colour formats (applied to Present/Absent/Leave columns)
        present_fmt = workbook.add_format(
            {"bg_color": "#d4edda", "font_color": "#155724"}
        )
        absent_fmt = workbook.add_format(
            {"bg_color": "#f8d7da", "font_color": "#721c24"}
        )
        paid_fmt = workbook.add_format({"bg_color": "#cce5ff", "font_color": "#004085"})
        unpaid_fmt = workbook.add_format(
            {"bg_color": "#fff3cd", "font_color": "#856404"}
        )

        col_fmt_map = {
            str(_("Present Days")): present_fmt,
            str(_("Absent Days")): absent_fmt,
            str(_("Paid Leave Days")): paid_fmt,
            str(_("Unpaid Leave Days")): unpaid_fmt,
        }
        for col_idx, col_name in enumerate(df.columns):
            fmt = col_fmt_map.get(col_name)
            if fmt:
                for row_idx in range(len(df)):
                    worksheet.write(
                        row_idx + 7, col_idx, df.iloc[row_idx][col_name], fmt
                    )

        # Auto column width
        for col_idx, col in enumerate(df.columns):
            if len(df):
                max_len = max(df[col].astype(str).map(len).max(), len(col))
            else:
                max_len = len(col)
            worksheet.set_column(col_idx, col_idx, min(max_len + 2, 40))

    output.seek(0)
    filename = f"Attendance_Summary_{from_date}_{to_date}.xlsx"
    response = HttpResponse(
        output.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
@hx_request_required
def attendance_monthly_summary_detail(request):
    """
    HTMX popover detail for a single metric cell in the monthly summary table.
    Returns an HTML snippet with the underlying records for the given metric.
    """
    from leave.models import LeaveRequest

    emp_id = request.GET.get("employee_id")
    from_date = _parse_date(request.GET.get("from_date"), datetime.date.today())
    to_date = _parse_date(request.GET.get("to_date"), datetime.date.today())
    metric = request.GET.get("metric", "present")

    # Reading an employee's attendance: themselves, one of their reports, or
    # a holder of the view permission.
    if emp_id and not employees_in_scope(
        request, [emp_id], "attendance.view_attendance", include_self=True
    ):
        return handle_no_permission(request)

    try:
        emp = Employee.objects.get(pk=emp_id)
    except Employee.DoesNotExist:
        return HttpResponse(
            "<p style='padding:12px;color:#6c757d;font-size:.8rem;'>Employee not found.</p>"
        )

    context = {"metric": metric}

    # Fetch all manual overrides for this employee/period so each metric branch
    # can mark which dates were regularized via AttendanceConflictResolution.
    from attendance.models import AttendanceConflictResolution as _ACR

    _res_qs = _ACR.objects.filter(
        employee_id=emp,
        date__range=(from_date, to_date),
    ).values("date", "resolution")
    resolution_map = {r["date"]: r["resolution"] for r in _res_qs}

    if metric == "present":
        from attendance.methods.utils import strtime_seconds as _ss
        from attendance.models import GraceTime as _GT

        _grace = 0
        _dg = _GT.objects.filter(is_default=True, is_active=True).first()
        if _dg:
            _grace = _dg.allowed_time_in_secs or 0

        raw = list(
            Attendance.objects.filter(
                employee_id=emp,
                attendance_date__range=(from_date, to_date),
            )
            .order_by("attendance_date")
            .values(
                "attendance_date",
                "attendance_clock_in",
                "attendance_clock_out",
                "at_work_second",
                "minimum_hour",
                "overtime_second",
                "attendance_overtime_approve",
            )
        )
        for _r in raw:
            _worked = _r["at_work_second"] or 0
            _min_secs = _ss(_r["minimum_hour"]) if _r.get("minimum_hour") else 0
            if _min_secs > 0:
                _eff = max(0, _min_secs - _grace)
                if _worked >= _eff:
                    _r["day_type"] = "full"
                elif _worked >= _eff / 2:
                    _r["day_type"] = "half"
                else:
                    # Distinguish: no clock-out → genuinely missing out
                    #              has clock-out → worked short hours
                    if _r["attendance_clock_out"]:
                        _r["day_type"] = "short"
                    else:
                        _r["day_type"] = "mo"
            else:
                _r["day_type"] = "full"
            # human-readable worked / required / OT labels
            _wh, _wm = _worked // 3600, (_worked % 3600) // 60
            _r["at_work_label"] = f"{_wh}h {_wm:02d}m" if _worked > 0 else ""
            if _min_secs > 0:
                _mh, _mm = _min_secs // 3600, (_min_secs % 3600) // 60
                _r["worked_label"] = f"{_wh}h{_wm:02d}m / {_mh}h{_mm:02d}m"
            else:
                _r["worked_label"] = ""
            _ot_secs = _r.get("overtime_second") or 0
            if _ot_secs > 0:
                _oh, _om = _ot_secs // 3600, (_ot_secs % 3600) // 60
                _r["ot_label"] = f"{_oh}h {_om:02d}m"
                _r["ot_approved"] = bool(_r.get("attendance_overtime_approve"))
            else:
                _r["ot_label"] = ""
                _r["ot_approved"] = False
            _r["is_regularized"] = _r["attendance_date"] in resolution_map

        # Include resolution-only "present" days that have no attendance record
        # (build_monthly_summary counts these via AttendanceConflictResolution).
        _att_dates = {_r["attendance_date"] for _r in raw}
        for _d, _res in sorted(resolution_map.items()):
            if (
                _res in ("full_present", "half_present", "half_absent")
                and _d not in _att_dates
            ):
                raw.append(
                    {
                        "attendance_date": _d,
                        "attendance_clock_in": None,
                        "attendance_clock_out": None,
                        "at_work_second": 0,
                        "minimum_hour": None,
                        "day_type": "full" if _res == "full_present" else "half",
                        "worked_label": "",
                        "at_work_label": "",
                        "ot_label": "",
                        "ot_approved": False,
                        "is_regularized": True,
                    }
                )
        raw.sort(key=lambda _r: _r["attendance_date"])
        context["records"] = raw

    elif metric in ("paid_leave", "unpaid_leave"):
        payment = "paid" if metric == "paid_leave" else "unpaid"
        records = list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested", "requested"],
                leave_type_id__payment=payment,
                start_date__lte=to_date,
                end_date__isnull=False,
                end_date__gte=from_date,
            ).select_related("leave_type_id")
        ) + list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested", "requested"],
                leave_type_id__payment=payment,
                start_date__range=(from_date, to_date),
                end_date__isnull=True,
            ).select_related("leave_type_id")
        )
        # Sort: approved first, then requested; within each group by start_date
        records.sort(
            key=lambda r: (
                0 if r.status in ("approved", "cancel_requested") else 1,
                r.start_date,
            )
        )
        # Add resolution-only entries (days overridden to this leave type without a leave request)
        _res_target = "paid_leave" if metric == "paid_leave" else "unpaid_leave"
        _leave_dates = set()
        for _r in records:
            _s = _r.start_date
            _e = _r.end_date or _r.start_date
            for _d in _iter_dates(max(_s, from_date), min(_e, to_date)):
                _leave_dates.add(_d)
        _res_only_dates = sorted(
            _d
            for _d, _res in resolution_map.items()
            if _res == _res_target and _d not in _leave_dates
        )
        # Represent each as a minimal object the template can render
        context["records"] = records
        context["resolution_only_leave"] = [{"date": _d} for _d in _res_only_dates]

    elif metric == "absent":
        working_data = get_working_days(from_date, to_date)
        off_set = set(working_data["company_leave_dates"])
        working_dates = {d for d in _iter_dates(from_date, to_date) if d not in off_set}

        present_dates = set(
            Attendance.objects.filter(
                employee_id=emp,
                attendance_date__range=(from_date, to_date),
            ).values_list("attendance_date", flat=True)
        )
        _leaves = list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__lte=to_date,
                end_date__isnull=False,
                end_date__gte=from_date,
            ).select_related("leave_type_id")
        ) + list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__range=(from_date, to_date),
                end_date__isnull=True,
            ).select_related("leave_type_id")
        )
        _hol, _wo = exclusion_sets(emp, from_date, to_date)
        _part, _paid_full, _unpaid_full = partial_leave_days(
            _leaves, from_date, to_date, _hol, _wo
        )
        leave_dates = {d for d in (_paid_full | _unpaid_full) if d not in off_set}
        # Half-day leave with no attendance for the rest of the day: that half is absent.
        _half_absent_days = {
            d
            for d, p in _part.items()
            if p[0] + p[1] < 1
            and d not in off_set
            and d not in present_dates
            and d <= datetime.date.today()
        }

        # Base absent set: working days with no attendance and no approved leave
        _absent_set = working_dates - present_dates - leave_dates
        # Also include days where resolution="absent" (attendance present but overridden)
        for _d, _res in resolution_map.items():
            if _res == "absent" and _d in present_dates:
                _absent_set.add(_d)
        # Exclude days that resolution moved OUT of absent bucket
        _res_non_absent = {
            "full_present",
            "half_present",
            "half_absent",
            "partial_hours",
            "paid_leave",
            "unpaid_leave",
            "holiday",
            "week_off",
        }
        _absent_set -= {
            _d
            for _d, _res in resolution_map.items()
            if _res in _res_non_absent or parse_split(_res)
        }
        _half_absent_days -= {d for d in _half_absent_days if d in resolution_map}

        # A day worked for less than half the shift is a short-hours day, counted as absent too.
        from attendance.methods.utils import strtime_seconds as _ss_abs
        from attendance.models import GraceTime as _GT_abs

        _dg_abs = _GT_abs.objects.filter(is_default=True, is_active=True).first()
        _grace_abs = (_dg_abs.allowed_time_in_secs or 0) if _dg_abs else 0
        _holiday_abs = {
            d
            for h in Holidays.objects.filter(
                start_date__lte=to_date, end_date__gte=from_date
            )
            for d in _iter_dates(max(h.start_date, from_date), min(h.end_date, to_date))
        }
        _short_days = {}
        for _row in Attendance.objects.filter(
            employee_id=emp, attendance_date__range=(from_date, to_date)
        ).values("attendance_date", "at_work_second", "minimum_hour"):
            _d = _row["attendance_date"]
            _min = _ss_abs(_row["minimum_hour"]) if _row.get("minimum_hour") else 0
            _worked = _row["at_work_second"] or 0
            if (
                _min > 0
                and _d not in resolution_map
                and _d not in off_set
                and _d not in _holiday_abs
                and _d not in leave_dates
                and _d not in _part
                and _worked < max(0, _min - _grace_abs) / 2
            ):
                _short_days[_d] = (
                    f"{_worked // 3600}h {(_worked % 3600) // 60:02d}m / {_min // 3600}h {(_min % 3600) // 60:02d}m"
                )
        context["records"] = [
            {
                "date": d,
                "is_regularized": d in resolution_map,
                "half": d in _half_absent_days,
                "short": d in _short_days,
                "worked_label": _short_days.get(d, ""),
            }
            for d in sorted(_absent_set | _half_absent_days | set(_short_days))
        ]

    elif metric == "conflict":
        from attendance.methods.utils import strtime_seconds as _ss
        from attendance.models import GraceTime as _GT
        from employee.models import EmployeeWorkInformation as _EWI_d
        from leave.models import LeaveRequest as _LR

        _grace = 0
        _dg = _GT.objects.filter(is_default=True, is_active=True).first()
        if _dg:
            _grace = _dg.allowed_time_in_secs or 0

        att_rows = list(
            Attendance.objects.filter(
                employee_id=emp,
                attendance_date__range=(from_date, to_date),
            )
            .order_by("attendance_date")
            .values(
                "attendance_date",
                "at_work_second",
                "minimum_hour",
                "attendance_clock_in",
                "attendance_clock_out",
                "shift_id_id",
            )
        )
        att_by_date = {r["attendance_date"]: r for r in att_rows}

        # Approved leave date → (leave_type_name, payment)
        leave_date_info = {}
        _clash_leaves = list(
            _LR.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__lte=to_date,
                end_date__isnull=False,
                end_date__gte=from_date,
            ).select_related("leave_type_id")
        ) + list(
            _LR.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__range=(from_date, to_date),
                end_date__isnull=True,
            ).select_related("leave_type_id")
        )
        _hol, _wo = exclusion_sets(emp, from_date, to_date)
        for _lr in _clash_leaves:
            for _d, (_frac, _lead) in leave_day_fractions(
                _lr, from_date, to_date, leave_skip(_lr, _hol, _wo)
            ).items():
                # Half a day of leave leaves the other half free for attendance.
                if _frac >= 1:
                    leave_date_info[_d] = (
                        _lr.leave_type_id.name,
                        _lr.leave_type_id.payment,
                    )

        # A half-day leave is a clash only when the attendance is inside the leave half.
        half_leave_info = {}
        _partial, _pf, _uf = partial_leave_days(
            _clash_leaves, from_date, to_date, _hol, _wo
        )
        _wi = _EWI_d.objects.filter(employee_id=emp).values("shift_id_id").first()
        _own_shift = _wi["shift_id_id"] if _wi else None
        from base.models import EmployeeShiftSchedule as _ESS_d

        _shift_ids = {r["shift_id_id"] for r in att_rows if r["shift_id_id"]} | {
            _own_shift
        }
        _shift_times = {}  # {(shift, day): (start, end)}
        for x in _ESS_d.objects.filter(
            shift_id__in=[i for i in _shift_ids if i]
        ).values("shift_id_id", "day__day", "start_time", "end_time"):
            _shift_times[(x["shift_id_id"], x["day__day"])] = (
                x["start_time"],
                x["end_time"],
            )
        _names = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]
        for _d, _p in _partial.items():
            _r = att_by_date.get(_d)
            if _p[0] + _p[1] >= 1 or not _r:
                continue
            _t = _shift_times.get(
                (_r["shift_id_id"] or _own_shift, _names[_d.weekday()])
            )
            _why = half_leave_conflict(
                _p[2],
                _r["attendance_clock_in"],
                _r["attendance_clock_out"],
                _t,
                _r["at_work_second"] or 0,
                _ss(_r["minimum_hour"]) if _r.get("minimum_hour") else 0,
            )
            if _why:
                half_leave_info[_d] = (
                    _p[3],
                    "paid" if _p[0] >= _p[1] else "unpaid",
                    f"{half_leave_label(_p[2], _t)}. {_why}",
                )

        # Holiday date → name
        holiday_info = {}
        for _h in Holidays.objects.filter(
            start_date__lte=to_date, end_date__gte=from_date
        ):
            for _d in _iter_dates(
                max(_h.start_date, from_date), min(_h.end_date, to_date)
            ):
                holiday_info[_d] = _h.name

        # Week-off dates
        _roster = list(
            Roster.objects.filter(
                employee_id=emp, date__range=(from_date, to_date)
            ).values("date", "is_off")
        )
        week_off_set = employee_week_off_dates(
            [(e["date"], e["is_off"]) for e in _roster],
            company_week_off_dates(from_date, to_date),
            from_date,
            to_date,
        )

        # Build conflict records
        conflict_records = []
        for att_date in sorted(att_by_date):
            r = att_by_date[att_date]
            _worked = r["at_work_second"] or 0
            _min_secs = _ss(r["minimum_hour"]) if r.get("minimum_hour") else 0
            if _min_secs > 0:
                _eff = max(0, _min_secs - _grace)
                if _worked >= _eff:
                    day_type = "full"
                elif _worked >= _eff / 2:
                    day_type = "half"
                else:
                    day_type = "short" if r["attendance_clock_out"] else "mo"
            else:
                day_type = "full"

            if att_date in leave_date_info or att_date in half_leave_info:
                lt_name, lt_payment = (
                    leave_date_info.get(att_date) or half_leave_info[att_date]
                )[:2]
                conflict_type = "paid_leave" if lt_payment == "paid" else "unpaid_leave"
                conflict_label = lt_name
            elif att_date in holiday_info:
                conflict_type = "holiday"
                conflict_label = holiday_info[att_date]
            elif att_date in week_off_set:
                conflict_type = "week_off"
                conflict_label = ""
            else:
                continue

            _wh = _worked // 3600
            _wm = (_worked % 3600) // 60
            conflict_records.append(
                {
                    "date": att_date,
                    "day_type": day_type,
                    "clock_in": r["attendance_clock_in"],
                    "clock_out": r["attendance_clock_out"],
                    "worked_h": _wh,
                    "worked_m": _wm,
                    "conflict_type": conflict_type,
                    "conflict_label": conflict_label,
                    "reason": (
                        half_leave_info[att_date][2]
                        if att_date in half_leave_info
                        and att_date not in leave_date_info
                        else ""
                    ),
                }
            )

        context["records"] = conflict_records

        # Pre-compute summary counts for the template (no Counter in templates)
        _ct = {"paid_leave": 0, "unpaid_leave": 0, "holiday": 0, "week_off": 0}
        _at = {"full": 0, "half": 0, "short": 0, "mo": 0}
        for _cr in conflict_records:
            _ct[_cr["conflict_type"]] = _ct.get(_cr["conflict_type"], 0) + 1
            _at[_cr["day_type"]] = _at.get(_cr["day_type"], 0) + 1
        context["conflict_summary"] = {
            "total": len(conflict_records),
            "paid_leave": _ct["paid_leave"],
            "unpaid_leave": _ct["unpaid_leave"],
            "holiday": _ct["holiday"],
            "week_off": _ct["week_off"],
            "full": _at["full"],
            "half": _at["half"],
            "short": _at["short"],
            "mo": _at["mo"],
        }

    elif metric == "week_off":
        roster_entries = list(
            Roster.objects.filter(
                employee_id=emp,
                date__range=(from_date, to_date),
            )
            .order_by("date")
            .values("date", "is_off")
        )
        _wo_dates = employee_week_off_dates(
            [(e["date"], e["is_off"]) for e in roster_entries],
            company_week_off_dates(from_date, to_date),
            from_date,
            to_date,
        )
        context["source"] = "roster" if roster_entries else "company"

        # Include resolution="week_off" dates not already in the list
        for _d, _res in resolution_map.items():
            if _res == "week_off":
                _wo_dates.add(_d)
        context["records"] = [
            {"date": d, "is_regularized": d in resolution_map}
            for d in sorted(_wo_dates)
        ]

    elif metric == "holiday":
        holiday_objs = list(
            Holidays.objects.filter(
                start_date__lte=to_date,
                end_date__gte=from_date,
            ).order_by("start_date")
        )
        # Annotate each holiday with is_regularized if any date in its range was overridden.
        for h in holiday_objs:
            h_start = max(h.start_date, from_date)
            h_end = min(h.end_date, to_date)
            h.is_regularized = any(
                d in resolution_map for d in _iter_dates(h_start, h_end)
            )
        context["records"] = holiday_objs

    return render(request, "attendance/monthly_summary/detail_popover.html", context)


_CAL_ATTENDANCE_FIELDS = (
    "attendance_date",
    "attendance_clock_in",
    "attendance_clock_out",
    "at_work_second",
    "minimum_hour",
    "overtime_second",
    "attendance_overtime_approve",
    "shift_id_id",
)


def _preload_calendar_rows(employees, from_date, to_date):
    """
    Every employee-specific row the calendar context reads, for a whole page of employees, in
    a query per kind instead of a query per kind per employee.
    """
    from attendance.models import AttendanceConflictResolution
    from base.methods import get_date_range
    from employee.models import EmployeeWorkInformation
    from leave.models import LeaveRequest

    ids = [e.pk for e in employees]

    def grouped(rows, owner):
        table = {pk: [] for pk in ids}
        for row in rows:
            table[owner(row)].append(row)
        return table

    def by_key(name):
        return lambda row: row[name]

    preload(
        ("attendance", from_date, to_date),
        grouped(
            Attendance.objects.filter(
                employee_id__in=ids, attendance_date__range=(from_date, to_date)
            ).values(*_CAL_ATTENDANCE_FIELDS, "employee_id_id"),
            by_key("employee_id_id"),
        ),
    )
    live = ["approved", "cancel_requested"]
    preload(
        ("leave_range", from_date, to_date),
        grouped(
            LeaveRequest.objects.filter(
                employee_id__in=ids,
                status__in=live,
                start_date__lte=to_date,
                end_date__isnull=False,
                end_date__gte=from_date,
            ).select_related("leave_type_id"),
            lambda lr: lr.employee_id_id,
        ),
    )
    preload(
        ("leave_single", from_date, to_date),
        grouped(
            LeaveRequest.objects.filter(
                employee_id__in=ids,
                status__in=live,
                start_date__range=(from_date, to_date),
                end_date__isnull=True,
            ).select_related("leave_type_id"),
            lambda lr: lr.employee_id_id,
        ),
    )
    preload(
        ("roster", from_date, to_date),
        grouped(
            Roster.objects.filter(
                employee_id__in=ids, date__range=(from_date, to_date)
            ).values("date", "is_off", "employee_id"),
            by_key("employee_id"),
        ),
    )
    preload(
        ("resolutions", from_date, to_date),
        grouped(
            AttendanceConflictResolution.objects.filter(
                employee_id__in=ids, date__range=(from_date, to_date)
            ),
            lambda r: r.employee_id_id,
        ),
    )
    preload(
        ("work_info", from_date, to_date),
        grouped(
            EmployeeWorkInformation.objects.filter(employee_id__in=ids).values(
                "shift_id_id", "employee_id_id"
            ),
            by_key("employee_id_id"),
        ),
    )
    preload(
        ("daily_hours", from_date, to_date),
        grouped(
            AttendanceDailyHours.objects.filter(
                employee_id__in=ids, date__range=(from_date, to_date)
            ).values("date", "hours_second", "is_manually_edited", "employee_id_id"),
            by_key("employee_id_id"),
        ),
    )
    # A holiday reaches an employee when it is for everyone or names the employee.
    holidays = list(
        Holidays.objects.filter(
            start_date__lte=to_date, end_date__gte=from_date
        ).prefetch_related("employees")
    )
    dates_for = {pk: set() for pk in ids}
    for holiday in holidays:
        span = get_date_range(start_date=holiday.start_date, end_date=holiday.end_date)
        named = {e.pk for e in holiday.employees.all()}
        for pk in ids:
            if not holiday.is_specific or pk in named:
                dates_for[pk].update(span)
    preload(
        ("holiday_dates", from_date, to_date),
        {pk: list(dates) for pk, dates in dates_for.items()},
    )


def _build_calendar_context(emp, from_date, to_date, show_future_leave=False):
    """
    Build the full context dict for the calendar modal template.
    With show_future_leave, approved leave, holidays and week-offs dated after
    today (up to the end of the month of to_date) are drawn on the grid too;
    every other future day stays blank, so nothing reads as a false Absent.
    Shared by the calendar view and the conflict-resolve POST handler.
    Loads existing AttendanceConflictResolution records and applies them
    so that resolved days are counted in the correct bucket.
    """
    from attendance.methods.utils import strtime_seconds
    from attendance.models import AttendanceConflictResolution, GraceTime
    from leave.models import LeaveRequest

    # -- Grace time -----------------------------------------------------------
    grace_secs = 0
    default_grace = shared(
        "default_grace",
        lambda: GraceTime.objects.filter(is_default=True, is_active=True).first(),
    )
    if default_grace:
        grace_secs = default_grace.allowed_time_in_secs or 0

    # -- Attendance records {date: {...}} ------------------------------------
    att_map = {
        r["attendance_date"]: r
        for r in preloaded(
            ("attendance", from_date, to_date),
            emp,
            lambda: list(
                Attendance.objects.filter(
                    employee_id=emp,
                    attendance_date__range=(from_date, to_date),
                ).values(*_CAL_ATTENDANCE_FIELDS)
            ),
        )
    }

    # -- Leave date maps ------------------------------------------------------
    paid_map = {}
    unpaid_map = {}
    leave_to = to_date
    if show_future_leave:
        leave_to = to_date.replace(
            day=calendar.monthrange(to_date.year, to_date.month)[1]
        )
    qs_range = preloaded(
        ("leave_range", from_date, leave_to),
        emp,
        lambda: list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__lte=leave_to,
                end_date__isnull=False,
                end_date__gte=from_date,
            ).select_related("leave_type_id")
        ),
    )
    qs_single = preloaded(
        ("leave_single", from_date, leave_to),
        emp,
        lambda: list(
            LeaveRequest.objects.filter(
                employee_id=emp,
                status__in=["approved", "cancel_requested"],
                start_date__range=(from_date, leave_to),
                end_date__isnull=True,
            ).select_related("leave_type_id")
        ),
    )
    leaves = list(chain(qs_range, qs_single))
    _hol, _wo = exclusion_sets(emp, from_date, leave_to)
    part_leave, paid_full, unpaid_full = partial_leave_days(
        leaves, from_date, leave_to, _hol, _wo
    )
    for lr in leaves:
        name = lr.leave_type_id.name
        for d in leave_day_fractions(
            lr, from_date, leave_to, leave_skip(lr, _hol, _wo)
        ):
            if d in paid_full and lr.leave_type_id.payment == "paid":
                paid_map[d] = name
            elif d in unpaid_full and lr.leave_type_id.payment != "paid":
                unpaid_map[d] = name
    # The halves of a day that is part leave, filled in by day_info below.
    part_day_halves = {}
    # Future days with half-day leave: only the leave half is counted; the other half is upcoming.
    future_part = {}
    # Why a half-day-leave day is a conflict, shown on the day.
    clash_reason = {}

    # -- Holiday dates --------------------------------------------------------
    holiday_map = {}
    for h in shared(
        ("holidays", from_date, leave_to),
        lambda: list(
            Holidays.objects.filter(start_date__lte=leave_to, end_date__gte=from_date)
        ),
    ):
        for d in _iter_dates(max(h.start_date, from_date), min(h.end_date, leave_to)):
            holiday_map[d] = h.name

    # -- Week-off dates -------------------------------------------------------
    roster_entries = preloaded(
        ("roster", from_date, leave_to),
        emp,
        lambda: list(
            Roster.objects.filter(
                employee_id=emp, date__range=(from_date, leave_to)
            ).values("date", "is_off")
        ),
    )
    week_off_dates = employee_week_off_dates(
        [(e["date"], e["is_off"]) for e in roster_entries],
        company_week_off_dates(from_date, leave_to),
        from_date,
        leave_to,
    )

    # -- Existing resolutions {date: "attendance"|"leave"} -------------------
    resolutions_map = {
        r.date: r.resolution
        for r in preloaded(
            ("resolutions", from_date, to_date),
            emp,
            lambda: list(
                AttendanceConflictResolution.objects.filter(
                    employee_id=emp,
                    date__range=(from_date, to_date),
                )
            ),
        )
    }

    # -- Worked / Regular / Overtime totals for this employee over the range -
    # Overtime splits into three sources: worked beyond minimum_hour on a
    # normal working day (ot_regular), any attendance on a week-off day
    # (entirely OT), and any attendance on a holiday (entirely OT). A day
    # HR has regularized away from holiday/week-off (Full Present/Half Day)
    # is treated as a normal working day instead.
    cal_worked_seconds = 0
    cal_ot_regular_seconds = cal_ot_week_off_seconds = cal_ot_holiday_seconds = 0
    cal_ot_pending_seconds = 0
    for _d, _r in att_map.items():
        _wsec = _r["at_work_second"] or 0
        cal_worked_seconds += _wsec
        _regularized = regularizes(resolutions_map.get(_d))
        _day_ot = (
            _wsec
            if ((_d in holiday_map or _d in week_off_dates) and not _regularized)
            else real_overtime_seconds(_wsec, _r["minimum_hour"], _r["overtime_second"])
        )
        # Only overtime that is approved, or on a day HR regularized, is counted.
        if not ot_counts(_r["attendance_overtime_approve"], resolutions_map.get(_d)):
            cal_ot_pending_seconds += _day_ot
        elif _d in holiday_map and not _regularized:
            cal_ot_holiday_seconds += _day_ot
        elif _d in week_off_dates and not _regularized:
            cal_ot_week_off_seconds += _day_ot
        else:
            cal_ot_regular_seconds += _day_ot
    cal_overtime_seconds = (
        cal_ot_regular_seconds + cal_ot_week_off_seconds + cal_ot_holiday_seconds
    )
    cal_regular_seconds = (
        cal_worked_seconds - cal_overtime_seconds - cal_ot_pending_seconds
    )

    # -- Shift schedule for this employee (for regularized-day hours) ---------
    from base.models import EmployeeShiftSchedule as _ESS
    from employee.models import EmployeeWorkInformation as _EWI

    _CAL_DAY_NAMES = [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]
    _wi_row = next(
        iter(
            preloaded(
                ("work_info", from_date, to_date),
                emp,
                lambda: list(
                    _EWI.objects.filter(employee_id=emp).values("shift_id_id")[:1]
                ),
            )
        ),
        None,
    )
    _cal_shift_pk = _wi_row["shift_id_id"] if _wi_row else None
    cal_shift_secs = {}  # {day_name: seconds}
    cal_shift_times = {}  # {(shift, day_name): (start, end)}
    _cal_shift_ids = {
        r["shift_id_id"] for r in att_map.values() if r.get("shift_id_id")
    } | {_cal_shift_pk}
    _wanted_shifts = {i for i in _cal_shift_ids if i}
    for _ss in shared(
        "shift_schedules",
        lambda: list(
            _ESS.objects.values(
                "shift_id_id",
                "day__day",
                "minimum_working_hour",
                "start_time",
                "end_time",
            )
        ),
    ):
        if _ss["shift_id_id"] not in _wanted_shifts:
            continue
        if _ss["shift_id_id"] == _cal_shift_pk and _ss["minimum_working_hour"]:
            cal_shift_secs[_ss["day__day"]] = strtime_seconds(
                _ss["minimum_working_hour"]
            )
        cal_shift_times[(_ss["shift_id_id"], _ss["day__day"])] = (
            _ss["start_time"],
            _ss["end_time"],
        )

    def _times_for(d):
        """The shift hours of a day: the shift it was worked on, else the employee's own."""
        shift = (att_map.get(d) or {}).get("shift_id_id") or _cal_shift_pk
        return cal_shift_times.get((shift, _CAL_DAY_NAMES[d.weekday()]))

    # -- Per-day manual hours from calendar editor ----------------------------
    cal_daily_hours_map = {}  # {date: (hours_second, is_manually_edited)}
    for _dh in preloaded(
        ("daily_hours", from_date, to_date),
        emp,
        lambda: list(
            AttendanceDailyHours.objects.filter(
                employee_id=emp,
                date__range=(from_date, to_date),
            ).values("date", "hours_second", "is_manually_edited")
        ),
    ):
        cal_daily_hours_map[_dh["date"]] = (
            _dh["hours_second"],
            _dh["is_manually_edited"],
        )

    # -- Per-day status -------------------------------------------------------
    # Each branch returns (status, detail, conflict_with, resolution_badge, is_conflict).
    # `conflict_with` drives which badge/dot is shown; `is_conflict` drives the
    # persistent amber ring — kept separate so an approved holiday/week-off
    # overtime day can still show its HO/WO badge without being rung as a
    # conflict needing attention (mirrors the table's conflict-count rule).
    def day_info(d):
        resolution = resolutions_map.get(d)

        # A day cut in two keeps one status and is coloured by its two halves.
        if parse_split(resolution):
            return ("split", "", None, "resolved_attendance", False)

        # Direct manual override — bypasses all computed logic
        _direct = {
            "full_present": ("present", "", None, "resolved_attendance", False),
            "half_present": ("half_present", "", None, "resolved_attendance", False),
            "half_absent": ("half_absent", "", None, "resolved_attendance", False),
            "partial_hours": ("partial_hours", "", None, "resolved_attendance", False),
            "absent": ("absent", "", None, "resolved_attendance", False),
            "paid_leave": ("paid_leave", "", None, "resolved_leave", False),
            "unpaid_leave": ("unpaid_leave", "", None, "resolved_leave", False),
            "holiday": ("holiday", "", None, "resolved_leave", False),
            "week_off": ("week_off", "", None, "resolved_leave", False),
        }
        if resolution in _direct:
            return _direct[resolution]

        if d in att_map:
            r = att_map[d]
            worked = r["at_work_second"] or 0
            min_secs = (
                strtime_seconds(r["minimum_hour"]) if r.get("minimum_hour") else 0
            )
            clock_in = r["attendance_clock_in"]
            clock_out = r["attendance_clock_out"]

            if min_secs > 0:
                effective_min = max(0, min_secs - grace_secs)
                if worked >= effective_min:
                    att_status = "present"
                elif worked >= effective_min / 2:
                    att_status = "half_present"
                else:
                    att_status = "short" if clock_out else "absent"
            else:
                att_status = "present"

            detail = ""
            if clock_in:
                detail = str(clock_in)
                if clock_out:
                    detail += f" – {clock_out}"
            if att_status in ("half_present", "short", "absent") and min_secs > 0:
                worked_h = worked // 3600
                worked_m = (worked % 3600) // 60
                min_h = min_secs // 3600
                min_m = (min_secs % 3600) // 60
                detail += f" ({worked_h}h{worked_m:02d}m / {min_h}h{min_m:02d}m)"

            # Determine conflict type
            raw_conflict = None
            if d in paid_map:
                raw_conflict = "paid_leave"
            elif d in unpaid_map:
                raw_conflict = "unpaid_leave"
            elif d in holiday_map:
                raw_conflict = "holiday_ot"  # attendance on holiday → HO OT
            elif d in week_off_dates:
                raw_conflict = "week_off_ot"  # attendance on week-off → WO OT

            # Half-day leave with attendance for the rest of the day is not a clash.
            _pl = part_leave.get(d)
            if _pl and not raw_conflict and _pl[0] + _pl[1] < 1:
                _halves_pl = natural_halves(
                    _pl, att_status in ("present", "half_present")
                )
                part_day_halves[d] = _halves_pl
                # Attendance inside the half that is on leave is a clash, as on a full-day leave.
                _why = half_leave_conflict(
                    _pl[2],
                    clock_in,
                    clock_out,
                    _times_for(d),
                    worked,
                    min_secs,
                )
                if _why:
                    clash_reason[d] = (
                        f"{half_leave_label(_pl[2], _times_for(d))}. {_why}"
                    )
                    if resolution == "attendance":
                        return att_status, detail, None, "resolved_attendance", False
                    if resolution == "leave":
                        return ("split", detail, None, "resolved_leave", False)
                    _ctype = "paid_leave" if _pl[0] >= _pl[1] else "unpaid_leave"
                    return att_status, detail, _ctype, None, True
                return ("split", detail, None, None, False)

            if raw_conflict in ("holiday_ot", "week_off_ot"):
                # Attendance on a holiday/week-off is normal overtime work,
                # not a data discrepancy — counts in the holiday/week_off
                # bucket, shows its HO/WO badge, but never rings as a
                # conflict (mirrors build_monthly_summary's conflict-count
                # rule, which only flags attendance overlapping leave).
                base_status = "holiday" if raw_conflict == "holiday_ot" else "week_off"
                return base_status, detail, raw_conflict, None, False

            if raw_conflict:  # paid_leave or unpaid_leave
                if resolution == "leave":
                    if d in paid_map:
                        return "paid_leave", paid_map[d], None, "resolved_leave", False
                    if d in unpaid_map:
                        return (
                            "unpaid_leave",
                            unpaid_map[d],
                            None,
                            "resolved_leave",
                            False,
                        )
                elif resolution == "attendance":
                    return att_status, detail, None, "resolved_attendance", False
                else:
                    return att_status, detail, raw_conflict, None, True

            # Worked at least half the shift but not all of it: half present, and
            # the other half short on hours.
            if att_status == "half_present":
                part_day_halves[d] = ("P", "SH")
                return (
                    "split",
                    detail,
                    (
                        "regular_ot"
                        if real_overtime_seconds(
                            worked, r.get("minimum_hour"), r.get("overtime_second")
                        )
                        else None
                    ),
                    None,
                    False,
                )

            # Overtime worked on a normal scheduled working day (not a
            # holiday/week-off — those get the HO/WO badge above instead).
            if real_overtime_seconds(
                worked, r.get("minimum_hour"), r.get("overtime_second")
            ):
                return att_status, detail, "regular_ot", None, False

            return att_status, detail, None, None, False

        if d in paid_map:
            return "paid_leave", paid_map[d], None, None, False
        if d in unpaid_map:
            return "unpaid_leave", unpaid_map[d], None, None, False
        _pl = part_leave.get(d)
        if _pl and d not in holiday_map and d not in week_off_dates:
            if d > datetime.date.today():
                # Nothing to judge the other half by yet: show the leave, not an absence.
                future_part[d] = _pl
                return (
                    ("paid_leave" if _pl[0] else "unpaid_leave"),
                    _pl[3],
                    None,
                    None,
                    False,
                )
            part_day_halves[d] = natural_halves(_pl, False)
            return ("split", "", None, None, False)
        if d in holiday_map:
            return "holiday", holiday_map[d], None, None, False
        if d in week_off_dates:
            return "week_off", "", None, None, False
        return "absent", "", None, None, False

    # -- Build month grid structures ------------------------------------------
    months = []
    today = datetime.date.today()
    cur = from_date.replace(day=1)
    last = leave_to.replace(day=1)
    while cur <= last:
        yr, mo = cur.year, cur.month
        weeks = []
        for week in calendar.monthcalendar(yr, mo):
            cells = []
            for n in week:
                if n == 0:
                    cells.append(None)
                else:
                    d = datetime.date(yr, mo, n)
                    future_leave = (
                        show_future_leave
                        and d > to_date
                        and d > today
                        and (
                            d in paid_map
                            or d in unpaid_map
                            or d in holiday_map
                            or d in week_off_dates
                        )
                    )
                    if d < from_date or (d > to_date and not future_leave):
                        cells.append(
                            {
                                "day": n,
                                "date": d,
                                "status": "out_of_range",
                                "detail": "",
                                "conflict_with": None,
                                "resolution": None,
                                "is_conflict": False,
                            }
                        )
                    else:
                        status, detail, conflict_with, resolution_badge, is_conflict = (
                            day_info(d)
                        )
                        # A day that has not happened yet with nothing on it is not
                        # absence: it is drawn greyed out and left out of the counts.
                        # Leave, holidays and week-offs dated ahead keep their colour.
                        if status == "absent" and d > today:
                            status, detail = "future", ""

                        # Per-day hours computation
                        _halves = (
                            (
                                parse_split(resolutions_map.get(d))
                                or part_day_halves.get(d)
                            )
                            if status == "split"
                            else None
                        )
                        _show_hours = status in (
                            "present",
                            "half_present",
                            "half_absent",
                            "short",
                            "partial_hours",
                        ) or bool(_halves and "P" in _halves)
                        _cell_sec = 0
                        _cell_edited = False
                        if _show_hours:
                            _manual = cal_daily_hours_map.get(d)
                            if _manual:
                                _cell_sec, _cell_edited = _manual
                            else:
                                _res = resolutions_map.get(d)
                                if (
                                    _halves
                                    and "P" in _halves
                                    and d in part_day_halves
                                    and d in att_map
                                ):
                                    _cell_sec = att_map[d].get("at_work_second") or 0
                                elif _halves and "P" in _halves:
                                    _dn = _CAL_DAY_NAMES[d.weekday()]
                                    _full = cal_shift_secs.get(_dn, 0) or 28800
                                    _cell_sec = int(_full * 0.5 * _halves.count("P"))
                                elif _res in (
                                    "full_present",
                                    "half_present",
                                    "half_absent",
                                ):
                                    _dn = _CAL_DAY_NAMES[d.weekday()]
                                    _full = cal_shift_secs.get(_dn, 0) or 28800
                                    _cell_sec = int(
                                        _full * (1.0 if _res == "full_present" else 0.5)
                                    )
                                elif d in att_map:
                                    _cell_sec = att_map[d].get("at_work_second") or 0
                        _ch, _cm = _cell_sec // 3600, (_cell_sec % 3600) // 60
                        _hlabel = f"{_ch}h {_cm:02d}m" if _cell_sec > 0 else ""

                        # The overtime of the day, shown whether or not the day was regularized.
                        _ot_kind = None
                        _ot_pending = False
                        if d in att_map and conflict_with not in (
                            "paid_leave",
                            "unpaid_leave",
                        ):
                            _a = att_map[d]
                            _res = resolutions_map.get(d)
                            _on_off_day = (
                                d in holiday_map or d in week_off_dates
                            ) and not regularizes(_res)
                            _ot_day = (
                                (_a["at_work_second"] or 0)
                                if _on_off_day
                                else real_overtime_seconds(
                                    _a["at_work_second"],
                                    _a["minimum_hour"],
                                    _a["overtime_second"],
                                )
                            )
                            if _ot_day > 0:
                                _ot_kind = (
                                    ("holiday" if d in holiday_map else "week_off")
                                    if _on_off_day
                                    else "regular"
                                )
                                _ot_pending = not ot_counts(
                                    _a["attendance_overtime_approve"], _res
                                )
                        cells.append(
                            {
                                "day": n,
                                "date": d,
                                "status": status,
                                "detail": detail,
                                "conflict_with": conflict_with,
                                "resolution": resolution_badge,
                                "is_conflict": is_conflict,
                                "future_part": future_part.get(d),
                                "conflict_reason": clash_reason.get(d, ""),
                                "ot_kind": _ot_kind,
                                "ot_pending": _ot_pending,
                                "hours_second": _cell_sec,
                                "hours_label": _hlabel,
                                "show_hours": _show_hours,
                                "is_hours_edited": _cell_edited,
                                # The two halves' colours, so the cell shows what it is made of.
                                "split_style": (
                                    f"--h1:{SPLIT_HALVES[_halves[0]][2]};--h2:{SPLIT_HALVES[_halves[1]][2]}"
                                    if status == "split" and _halves
                                    else _future_half_style(future_part.get(d))
                                ),
                                "halves": _halves or (),
                                "groups": cell_groups(status, _halves, conflict_with),
                                "halves_data": cell_halves_data(status, _halves),
                                "split_label": (
                                    split_label(SPLIT_PREFIX + "+".join(_halves))
                                    if status == "split" and _halves
                                    else ""
                                ),
                            }
                        )
            weeks.append(cells)
        months.append({"label": cur.strftime("%B %Y"), "weeks": weeks})
        mo += 1
        if mo > 12:
            mo, yr = 1, yr + 1
        cur = datetime.date(yr, mo, 1)

    # -- Summary counts -------------------------------------------------------
    cal_summary = {
        "full_present": 0,
        "half_present": 0,
        "half_absent": 0,
        "split": 0,
        "absent": 0,
        "present": 0,
        "paid_leave": 0,
        "unpaid_leave": 0,
        "week_off": 0,
        "holiday": 0,
        "upcoming": 0,
        "conflict": 0,
        "worked_label": _secs_to_label(cal_worked_seconds),
        "regular_label": _secs_to_label(cal_regular_seconds),
        "overtime_label": _secs_to_label(cal_overtime_seconds),
        "ot_pending_seconds": cal_ot_pending_seconds,
        "ot_pending_label": _secs_to_label(cal_ot_pending_seconds),
        "ot_regular_seconds": cal_ot_regular_seconds,
        "ot_week_off_seconds": cal_ot_week_off_seconds,
        "ot_holiday_seconds": cal_ot_holiday_seconds,
        "ot_regular_label": _secs_to_label(cal_ot_regular_seconds),
        "ot_week_off_label": _secs_to_label(cal_ot_week_off_seconds),
        "ot_holiday_label": _secs_to_label(cal_ot_holiday_seconds),
    }
    for _m in months:
        for _w in _m["weeks"]:
            for _c in _w:
                # Cells past to_date are only ever the scheduled leave, holiday
                # and week-off days drawn by show_future_leave, so they count
                # in those buckets while present/absent stay limited to the range.
                if _c is None or _c["status"] == "out_of_range":
                    continue
                _s = _c["status"]
                _fp = _c.get("future_part")
                if _fp:
                    # A day ahead with half-day leave: the leave half counts as leave, the
                    # rest is upcoming until the day has happened.
                    cal_summary["paid_leave"] += _fp[0]
                    cal_summary["unpaid_leave"] += _fp[1]
                    cal_summary["upcoming"] += 1.0 - _fp[0] - _fp[1]
                    if _c.get("conflict_with") in ("paid_leave", "unpaid_leave"):
                        cal_summary["conflict"] += 1
                    continue
                if _s == "future":
                    cal_summary["upcoming"] += 1
                    continue
                if _s == "present":
                    cal_summary["full_present"] += 1
                elif _s == "half_present":
                    cal_summary["half_present"] += 1
                elif _s == "short":
                    # Short hours is a kind of absence: it is counted with Absent / Missing Out.
                    cal_summary["absent"] += 1
                elif _s in cal_summary:
                    cal_summary[_s] += 1
                if _c.get("conflict_with") in ("paid_leave", "unpaid_leave"):
                    cal_summary["conflict"] += 1
                # Half a day counts towards its own tile: a split day's halves, and
                # the unpaid half of a Half Absent.
                # Half Absent: half present, half absent. Half Day: half present, half paid leave.
                if _s == "present":
                    cal_summary["present"] += 1
                elif _s == "half_absent":
                    cal_summary["present"] += 0.5
                    cal_summary["absent"] += 0.5
                elif _s == "half_present":
                    cal_summary["present"] += 0.5
                    cal_summary["paid_leave"] += 0.5
                elif _s == "split":
                    for _code in _c.get("halves") or ():
                        _bucket = SPLIT_HALVES[_code][0]
                        if _bucket == "present":
                            cal_summary["present"] += 0.5
                        else:
                            cal_summary[_bucket] += 0.5
    # Whole numbers stay whole; half days show as .5.
    for _k in ("present", "absent", "paid_leave", "unpaid_leave", "upcoming"):
        if not cal_summary[_k] % 1:
            cal_summary[_k] = int(cal_summary[_k])

    total_days = (to_date - from_date).days + 1

    return {
        "employee": emp,
        "from_date": from_date,
        "to_date": to_date,
        "months": months,
        "cal_summary": cal_summary,
        "total_days": total_days,
    }


@login_required
@hx_request_required
def attendance_monthly_summary_calendar(request):
    """
    HTMX calendar modal — full month-by-month view of every day's status
    for a single employee over the selected date range.
    """
    emp_id = request.GET.get("employee_id")
    from_date = _parse_date(
        request.GET.get("from_date"), datetime.date.today().replace(day=1)
    )
    to_date = _parse_date(request.GET.get("to_date"), datetime.date.today())

    # Reading an employee's attendance: themselves, one of their reports, or
    # a holder of the view permission.
    if emp_id and not employees_in_scope(
        request, [emp_id], "attendance.view_attendance", include_self=True
    ):
        return handle_no_permission(request)

    try:
        emp = Employee.objects.get(pk=emp_id)
    except Employee.DoesNotExist:
        return HttpResponse("<p style='padding:20px;'>Employee not found.</p>")

    context = _build_calendar_context(emp, from_date, to_date)
    return render(request, "attendance/monthly_summary/calendar_modal.html", context)


@login_required
@manager_can_enter("attendance.change_attendance")
@hx_request_required
def attendance_monthly_summary_conflict_resolve(request):
    """
    HTMX view for resolving attendance/leave conflicts in the calendar modal.
    GET  → renders the conflict resolution panel for a specific day.
    POST → saves the HR resolution and re-renders the full calendar.
    """
    from attendance.methods.utils import strtime_seconds as _ss
    from attendance.models import (
        AttendanceConflictResolution,
        AttendanceValidationCondition,
    )
    from attendance.models import GraceTime as _GT
    from leave.models import LeaveRequest

    emp_id = request.POST.get("employee_id") or request.GET.get("employee_id")
    date_str = request.POST.get("date") or request.GET.get("date")
    from_date = _parse_date(
        request.POST.get("from_date") or request.GET.get("from_date"),
        datetime.date.today().replace(day=1),
    )
    to_date = _parse_date(
        request.POST.get("to_date") or request.GET.get("to_date"), datetime.date.today()
    )
    date = _parse_date(date_str, None)

    # manager_can_enter admits any manager of anybody; the employee named here
    # must be one of the caller's reports unless they hold the permission.
    if emp_id and not employees_in_scope(
        request, [emp_id], "attendance.change_attendance"
    ):
        return handle_no_permission(request)

    try:
        emp = Employee.objects.get(pk=emp_id)
    except Employee.DoesNotExist:
        return HttpResponse(
            "<p style='padding:12px;color:#6c757d;'>Employee not found.</p>"
        )

    if date is None:
        return HttpResponse("<p style='padding:12px;color:#6c757d;'>Invalid date.</p>")

    if request.method == "POST":
        resolution = request.POST.get("resolution")
        conflict_type = request.POST.get("conflict_type", "")
        _valid = {
            "full_present",
            "half_present",
            "half_absent",
            "partial_hours",
            "absent",
            "paid_leave",
            "unpaid_leave",
            "holiday",
            "week_off",
            "approve_ot",
            "attendance",
            "leave",  # legacy kept for existing records
        }
        if resolution in _valid or parse_split(resolution):
            AttendanceConflictResolution._base_manager.update_or_create(
                employee_id=emp,
                date=date,
                defaults={"resolution": resolution, "conflict_type": conflict_type},
            )
            if resolution == "approve_ot":
                # Holiday/week-off work isn't counted as a conflict (it's
                # normal overtime, not a data discrepancy), but HR may still
                # want to formally approve the hours for downstream use
                # (payroll, Hour Account) — set the real flag directly
                # rather than just recording an override local to this page.
                # Only overtime that meets the validation rule's minimum can be approved.
                approve_overtime_if_eligible(emp, [date])
        elif resolution == "clear":
            _obj = AttendanceConflictResolution.objects.filter(
                employee_id=emp, date=date
            ).first()
            if _obj:
                if _obj.resolution == "approve_ot":
                    Attendance.objects.filter(
                        employee_id=emp, attendance_date=date
                    ).update(attendance_overtime_approve=False)
                _obj.delete()

        # Re-render the full calendar so counts and dots update immediately
        context = _build_calendar_context(emp, from_date, to_date)
        return render(
            request, "attendance/monthly_summary/calendar_modal.html", context
        )

    # ── GET: build resolve panel context (handles all day types) ────────────
    att_row = (
        Attendance.objects.filter(employee_id=emp, attendance_date=date)
        .values(
            "attendance_clock_in",
            "attendance_clock_out",
            "at_work_second",
            "minimum_hour",
            "overtime_second",
            "attendance_overtime_approve",
            "shift_id_id",
        )
        .first()
    )
    att_ot_approved = bool(att_row and att_row.get("attendance_overtime_approve"))

    _grace = 0
    _dg = _GT.objects.filter(is_default=True, is_active=True).first()
    if _dg:
        _grace = _dg.allowed_time_in_secs or 0

    day_type = None
    worked_h = 0
    worked_m = 0
    regular_h = 0
    regular_m = 0
    overtime_h = 0
    overtime_m = 0
    clock_in = None
    clock_out = None
    _shift_min_secs = 0
    _att_ot_sec = 0

    if att_row:
        _worked = att_row["at_work_second"] or 0
        _min_secs = _ss(att_row["minimum_hour"]) if att_row.get("minimum_hour") else 0
        _shift_min_secs = _min_secs
        _att_ot_sec = att_row.get("overtime_second") or 0
        if _min_secs > 0:
            _eff = max(0, _min_secs - _grace)
            if _worked >= _eff:
                day_type = "full"
            elif _worked >= _eff / 2:
                day_type = "half"
            else:
                day_type = "short" if att_row["attendance_clock_out"] else "mo"
        else:
            day_type = "full"
        worked_h = _worked // 3600
        worked_m = (_worked % 3600) // 60
        _reg_sec = min(_worked, _min_secs) if _min_secs > 0 else _worked
        _ot_sec = max(0, _worked - _min_secs) if _min_secs > 0 else 0
        regular_h = _reg_sec // 3600
        regular_m = (_reg_sec % 3600) // 60
        overtime_h = _ot_sec // 3600
        overtime_m = (_ot_sec % 3600) // 60
        clock_in = att_row["attendance_clock_in"]
        clock_out = att_row["attendance_clock_out"]

    # Determine what else is on this day (leave, holiday, week-off)
    conflict_type = ""
    conflict_label = ""
    _day_leaves = list(
        LeaveRequest.objects.filter(
            employee_id=emp,
            status__in=["approved", "cancel_requested"],
            start_date__lte=date,
            end_date__isnull=False,
            end_date__gte=date,
        ).select_related("leave_type_id")
    ) + list(
        LeaveRequest.objects.filter(
            employee_id=emp,
            status__in=["approved", "cancel_requested"],
            start_date=date,
            end_date__isnull=True,
        ).select_related("leave_type_id")
    )
    _hol, _wo = exclusion_sets(emp, date, date)
    _part_map, _paid_full, _unpaid_full = partial_leave_days(
        _day_leaves, date, date, _hol, _wo
    )
    # Half a day of leave is not a clash: the rest of the day is judged by attendance.
    part_leave_day = _part_map.get(date)
    for _lr in _day_leaves:
        _paid = _lr.leave_type_id.payment == "paid"
        if (_paid and date in _paid_full) or (not _paid and date in _unpaid_full):
            conflict_type = "paid_leave" if _paid else "unpaid_leave"
            conflict_label = _lr.leave_type_id.name
            break
    clash_why = ""
    clash_label = ""
    clash_shift = ""
    if not conflict_type and part_leave_day and att_row:
        # Half-day leave: a clash only when the attendance reaches into the half on leave.
        from employee.models import EmployeeWorkInformation as _EWI_p

        _wi = _EWI_p.objects.filter(employee_id=emp).values("shift_id_id").first()
        _times = None
        # The shift the day was worked on; the employee's own when it was not recorded.
        _shift_pk = att_row.get("shift_id_id") or (_wi["shift_id_id"] if _wi else None)
        if _shift_pk:
            from base.models import EmployeeShiftSchedule as _ESS_p

            _row = (
                _ESS_p.objects.filter(
                    shift_id=_shift_pk,
                    day__day=[
                        "monday",
                        "tuesday",
                        "wednesday",
                        "thursday",
                        "friday",
                        "saturday",
                        "sunday",
                    ][date.weekday()],
                )
                .values("start_time", "end_time")
                .first()
            )
            _times = (_row["start_time"], _row["end_time"]) if _row else None
        clash_why = half_leave_conflict(
            part_leave_day[2],
            clock_in,
            clock_out,
            _times,
            att_row["at_work_second"] or 0,
            _shift_min_secs,
        )
        if clash_why:
            clash_label = half_leave_label(part_leave_day[2], _times)
            clash_shift = shift_hours_text(_times)
            conflict_type = (
                "paid_leave"
                if part_leave_day[0] >= part_leave_day[1]
                else "unpaid_leave"
            )
            conflict_label = part_leave_day[3]
    if not conflict_type:
        _h = Holidays.objects.filter(start_date__lte=date, end_date__gte=date).first()
        if _h:
            # attendance on holiday = OT; no attendance = just a holiday
            conflict_type = "holiday_ot" if att_row else "holiday"
            conflict_label = _h.name
    if not conflict_type:
        # The same rule as the calendar and the table: the roster rules the period it is assigned
        # for, the company's week-off days apply outside it (see employee_week_off_dates).
        _entries = list(
            Roster.objects.filter(
                employee_id=emp, date__range=(from_date, to_date)
            ).values("date", "is_off")
        )
        _is_week_off = date in employee_week_off_dates(
            [(e["date"], e["is_off"]) for e in _entries],
            company_week_off_dates(from_date, to_date),
            from_date,
            to_date,
        )
        if _is_week_off:
            conflict_type = "week_off_ot" if att_row else "week_off"

    # Overall day status for display purposes — computed independently of
    # any AttendanceConflictResolution, so it always reflects the "natural"
    # (pre-override) status. Used as the "from" side of the from → to
    # transition shown when a day has been regularized.
    natural_halves_day = None
    if part_leave_day and conflict_type not in (
        "holiday",
        "holiday_ot",
        "week_off",
        "week_off_ot",
    ):
        natural_halves_day = natural_halves(
            part_leave_day, day_type in ("full", "half")
        )
    elif day_type == "half" and conflict_type == "":
        # Half the shift or more, not all of it: half present, half short on hours.
        natural_halves_day = ("P", "SH")

    if natural_halves_day:
        day_status = "split_natural"
    elif att_row:
        day_status = day_type
    elif conflict_type in ("paid_leave", "unpaid_leave"):
        day_status = conflict_type
    elif conflict_type == "holiday":
        day_status = "holiday"
    elif conflict_type == "week_off":
        day_status = "week_off"
    elif date.weekday() >= 5:
        day_status = "weekend"
    else:
        day_status = "absent"

    _STATUS_LABELS = {
        "full": _("Full Present"),
        "full_present": _("Full Present"),
        "half": _("Half Day"),
        "half_present": _("Half Day"),
        "half_absent": _("Half Absent"),
        "short": _("Short Hours"),
        "mo": _("Missing Clock-out"),
        "paid_leave": _("Paid Leave"),
        "unpaid_leave": _("Unpaid Leave"),
        "holiday": _("Holiday"),
        "week_off": _("Week Off"),
        "weekend": _("Weekend"),
        "absent": _("Absent"),
        "partial_hours": _("Partial Hours"),
        "approve_ot": _("Overtime Approved"),
        "attendance": _("Attendance"),
        "leave": _("Leave / Holiday"),
    }
    # (background, text) pill colors — shared between the "from" (natural)
    # and "to" (override) sides of the "Changed: X → Y" banner.
    _STATUS_PILL_COLORS = {
        "full": ("#d1fae5", "#065f46"),
        "full_present": ("#d1fae5", "#065f46"),
        "half": ("#fef9c3", "#854d0e"),
        # Two-colour pills, the same halves as the calendar cell and the button.
        "half_present": ("linear-gradient(90deg,#d1fae5 50%,#dbeafe 50%)", "#1e3a8a"),
        "half_absent": ("linear-gradient(90deg,#fee2e2 50%,#d1fae5 50%)", "#7f1d1d"),
        "short": ("#fee2e2", "#991b1b"),
        "mo": ("#fee2e2", "#991b1b"),
        "absent": ("#fee2e2", "#991b1b"),
        "paid_leave": ("#dbeafe", "#1e40af"),
        "unpaid_leave": ("#ffedd5", "#9a3412"),
        "holiday": ("#ccfbf1", "#134e4a"),
        "week_off": ("#ede9fe", "#4c1d95"),
        "weekend": ("#f1f5f9", "#64748b"),
        "partial_hours": ("#ecfeff", "#0e7490"),
        "approve_ot": ("#ffedd5", "#92400e"),
        "attendance": ("#f1f5f9", "#475569"),
        "leave": ("#f1f5f9", "#475569"),
    }

    natural_status_label = _STATUS_LABELS.get(day_status, day_status)
    natural_status_bg, natural_status_fg = _STATUS_PILL_COLORS.get(
        day_status, ("#f1f5f9", "#475569")
    )
    if natural_halves_day:
        natural_status_label = split_label(SPLIT_PREFIX + "+".join(natural_halves_day))
        natural_status_bg, natural_status_fg = (
            split_pill_bg(natural_halves_day),
            "#1f2937",
        )

    existing = (
        AttendanceConflictResolution.objects.filter(employee_id=emp, date=date)
        .select_related("modified_by", "created_by")
        .first()
    )

    # -- Per-day hours for the panel ------------------------------------------
    _daily_obj = (
        AttendanceDailyHours.objects.filter(employee_id=emp, date=date)
        .select_related("modified_by")
        .first()
    )
    if _daily_obj and _daily_obj.is_manually_edited:
        panel_hours_sec = _daily_obj.hours_second
        panel_is_edited = True
    else:
        if att_row:
            panel_hours_sec = att_row.get("at_work_second") or 0
        elif existing and (
            existing.resolution in ("full_present", "half_present", "half_absent")
            or (
                parse_split(existing.resolution)
                and "P" in parse_split(existing.resolution)
            )
        ):
            from attendance.methods.utils import strtime_seconds as _ss2
            from base.models import EmployeeShiftSchedule as _ESS
            from employee.models import EmployeeWorkInformation as _EWI2

            _DAY_NAMES_P = [
                "monday",
                "tuesday",
                "wednesday",
                "thursday",
                "friday",
                "saturday",
                "sunday",
            ]
            _wi2 = _EWI2.objects.filter(employee_id=emp).values("shift_id_id").first()
            _shift2 = _wi2["shift_id_id"] if _wi2 else None
            _full2 = 28800
            if _shift2:
                _day_n = _DAY_NAMES_P[date.weekday()]
                _ss2r = (
                    _ESS.objects.filter(shift_id=_shift2, day__day=_day_n)
                    .values("minimum_working_hour")
                    .first()
                )
                if _ss2r and _ss2r["minimum_working_hour"]:
                    _full2 = _ss2(_ss2r["minimum_working_hour"])
            _halves2 = parse_split(existing.resolution)
            _val2 = (
                1.0
                if existing.resolution == "full_present"
                else 0.5 * (_halves2.count("P") if _halves2 else 1)
            )
            panel_hours_sec = int(_full2 * _val2)
        else:
            panel_hours_sec = 0
        panel_is_edited = False

    _ph, _pm = panel_hours_sec // 3600, (panel_hours_sec % 3600) // 60
    panel_hours_label = f"{_ph}h {_pm:02d}m"
    panel_hours_input = format_time(panel_hours_sec)

    resolution_value = existing.resolution if existing else None
    if resolution_value == "partial_hours":
        override_status_label = f"{_('Partial Hours')} ({panel_hours_label})"
    else:
        override_status_label = (
            split_label(resolution_value)
            if parse_split(resolution_value)
            else _STATUS_LABELS.get(resolution_value, resolution_value)
        )
    override_status_bg, override_status_fg = _STATUS_PILL_COLORS.get(
        resolution_value, ("#f1f5f9", "#475569")
    )
    if parse_split(resolution_value):
        override_status_bg, override_status_fg = (
            split_pill_bg(parse_split(resolution_value)),
            "#1f2937",
        )

    # What the status choice opens on: the saved override, otherwise what the day
    # actually is (leave, a worked day, a holiday ...), so the usual case needs no click.
    initial_halves = ("P", "A")
    if existing:
        # A Half Day / Half Absent saved before splits existed is a split too: show its halves.
        _saved_halves = parse_split(existing.resolution) or {
            "half_present": ("P", "PL"),
            "half_absent": ("P", "A"),
        }.get(existing.resolution)
        choice_initial = "split" if _saved_halves else existing.resolution
        initial_halves = _saved_halves or initial_halves
    elif natural_halves_day:
        choice_initial = "split"
        # The short half is unpaid, like an absent one, and the choice has no short option.
        initial_halves = tuple(
            "A" if code == "SH" else code for code in natural_halves_day
        )
    elif conflict_type in ("holiday", "holiday_ot"):
        choice_initial = "holiday"
    elif conflict_type in ("week_off", "week_off_ot"):
        choice_initial = "week_off"
    else:
        choice_initial = {
            "full": "full_present",
            "short": "absent",
            "mo": "absent",
            "paid_leave": "paid_leave",
            "unpaid_leave": "unpaid_leave",
            "weekend": "week_off",
            "absent": "absent",
        }.get(day_status, "")

    def _status_pill(value):
        halves = parse_split(value)
        if halves:
            return split_label(value), split_pill_bg(halves), "#1f2937"
        label = _STATUS_LABELS.get(value, value)
        bg, fg = _STATUS_PILL_COLORS.get(value, ("#f1f5f9", "#475569"))
        return label, bg, fg

    history_entries = day_history(emp, date, _status_pill)

    # OT display formula:
    #   effective_min = shift minimum, or 8h (28800s) when no shift configured
    #   Normal day  : OT = min(max(0, total − eff_min), cutoff)
    #   Holiday/WO  : all worked = OT (reg = 0), capped at eff_min + cutoff
    _cond = AttendanceValidationCondition.objects.first()
    _ot_cutoff_sec = (
        _ss(_cond.overtime_cutoff) if _cond and _cond.overtime_cutoff else 0
    )
    # The shift the minimum comes from. The attendance record carries the minimum it was
    # created with; a day without a record falls back to the employee's shift schedule for
    # that weekday, and only then to 8h.
    from base.models import EmployeeShiftSchedule as _ESS_cap
    from employee.models import EmployeeWorkInformation as _EWI_cap

    _work_info = (
        _EWI_cap.objects.filter(employee_id=emp).select_related("shift_id").first()
    )
    shift_name = (
        _work_info.shift_id.employee_shift if _work_info and _work_info.shift_id else ""
    )
    _schedule_min = 0
    if _work_info and _work_info.shift_id_id:
        _row = (
            _ESS_cap.objects.filter(
                shift_id=_work_info.shift_id_id,
                day__day=[
                    "monday",
                    "tuesday",
                    "wednesday",
                    "thursday",
                    "friday",
                    "saturday",
                    "sunday",
                ][date.weekday()],
            )
            .values("minimum_working_hour")
            .first()
        )
        if _row and _row["minimum_working_hour"]:
            _schedule_min = _ss(_row["minimum_working_hour"])
    if _shift_min_secs > 0:
        min_source = "record"
    elif _schedule_min > 0:
        min_source = "schedule"
    else:
        min_source = "default"
    _effective_min = _shift_min_secs or _schedule_min or 28800  # 8h default

    # A holiday/week-off day that HR has regularized (Full Present/Half Day)
    # is no longer treated as 100% overtime — it gets the normal
    # regular/OT split, same as build_monthly_summary and the calendar totals.
    _regularized_day = existing is not None and regularizes(existing.resolution)
    _is_ot_day = (
        conflict_type in ("holiday_ot", "week_off_ot", "holiday", "week_off")
        and not _regularized_day
    )
    worked_h = panel_hours_sec // 3600
    worked_m = (panel_hours_sec % 3600) // 60
    if _is_ot_day:
        # Week-off / holiday: 100% OT, cap = regular_threshold + cutoff
        _max_ot = (
            (_effective_min + _ot_cutoff_sec) if _ot_cutoff_sec > 0 else panel_hours_sec
        )
        _ot_sec = min(panel_hours_sec, _max_ot)
        _reg_sec = 0
    else:
        # Reg is anchored to shift min (not derived from OT) so excess renders correctly
        # when total > min + cutoff (e.g. 14h worked, 7h min, 5h cap → Reg 7 + OT 5 + ▿ 2)
        _reg_sec = min(panel_hours_sec, _effective_min)
        _potential_ot = max(0, panel_hours_sec - _effective_min)
        _ot_sec = (
            min(_potential_ot, _ot_cutoff_sec) if _ot_cutoff_sec > 0 else _potential_ot
        )
    _excess_sec = max(0, panel_hours_sec - _reg_sec - _ot_sec)
    _ot_eligible, _ot_min_approve = overtime_eligibility(_ot_sec, _cond)
    regular_h = _reg_sec // 3600
    regular_m = (_reg_sec % 3600) // 60
    overtime_h = _ot_sec // 3600
    overtime_m = (_ot_sec % 3600) // 60
    excess_h = _excess_sec // 3600
    excess_m = (_excess_sec % 3600) // 60

    context = {
        "employee": emp,
        "date": date,
        "from_date": from_date,
        "to_date": to_date,
        "att_row": att_row,
        "day_type": day_type,
        "day_status": day_status,
        "natural_status_label": natural_status_label,
        "natural_split": bool(natural_halves_day),
        "natural_status_bg": natural_status_bg,
        "natural_status_fg": natural_status_fg,
        "override_status_label": override_status_label,
        "override_status_bg": override_status_bg,
        "override_status_fg": override_status_fg,
        "worked_h": worked_h,
        "worked_m": worked_m,
        "regular_h": regular_h,
        "regular_m": regular_m,
        "overtime_h": overtime_h,
        "overtime_m": overtime_m,
        "clock_in": clock_in,
        "clock_out": clock_out,
        "conflict_type": conflict_type,
        "conflict_label": conflict_label,
        "clash_reason": clash_why,
        "clash_label": clash_label,
        "clash_shift": clash_shift,
        "clash_worked": (
            f"{clock_in:%H:%M}" + (f" \u2013 {clock_out:%H:%M}" if clock_out else "")
            if clash_why and clock_in
            else ""
        ),
        "existing_resolution": existing.resolution if existing else None,
        # A day cut in two: what each half is now, for the selects, and its name for the history.
        "split_a": initial_halves[0],
        "split_b": initial_halves[1],
        "choice_initial": choice_initial,
        "history_entries": history_entries,
        "existing_split_label": (
            split_label(existing.resolution)
            if existing and parse_split(existing.resolution)
            else ""
        ),
        "existing_obj": existing,
        "panel_hours_sec": panel_hours_sec,
        "panel_hours_label": panel_hours_label,
        "panel_hours_input": panel_hours_input,
        "panel_is_edited": panel_is_edited,
        "panel_daily_obj": _daily_obj,
        "shift_min_secs": _shift_min_secs,
        "shift_min_h": _shift_min_secs // 3600,
        "shift_min_m": (_shift_min_secs % 3600) // 60,
        "att_ot_sec": _att_ot_sec,
        "att_ot_approved": att_ot_approved,
        "ot_can_approve": bool(att_row) and not att_ot_approved and _ot_eligible,
        "ot_approve_below_min": bool(att_row)
        and not att_ot_approved
        and _ot_sec > 0
        and not _ot_eligible,
        "ot_is_approved": bool(att_row) and att_ot_approved and _ot_sec > 0,
        "ot_approve_min_label": format_time(_ot_min_approve),
        "effective_min_secs": _effective_min,
        "shift_name": shift_name,
        "min_source": min_source,
        "min_required_label": format_time(_effective_min),
        "ot_cutoff_label": format_time(_ot_cutoff_sec) if _ot_cutoff_sec else "",
        "ot_holiday_cap_label": (
            format_time(_effective_min + _ot_cutoff_sec) if _ot_cutoff_sec else ""
        ),
        "grace_label": format_time(_grace) if _grace else "",
        "ot_cutoff_sec": _ot_cutoff_sec,
        "is_ot_day": _is_ot_day,
        "excess_h": excess_h,
        "excess_m": excess_m,
        # OT rules info
        "ot_rule_reg_h": _effective_min // 3600,
        "ot_rule_reg_m": (_effective_min % 3600) // 60,
        "ot_rule_cap_h": _ot_cutoff_sec // 3600 if _ot_cutoff_sec else None,
        "ot_rule_cap_m": (_ot_cutoff_sec % 3600) // 60 if _ot_cutoff_sec else None,
        "ot_rule_min_approve_h": (
            (_ss(_cond.minimum_overtime_to_approve) // 3600)
            if _cond and _cond.minimum_overtime_to_approve
            else None
        ),
        "ot_rule_min_approve_m": (
            ((_ss(_cond.minimum_overtime_to_approve) % 3600) // 60)
            if _cond and _cond.minimum_overtime_to_approve
            else None
        ),
        "ot_rule_auto_approve": bool(_cond and _cond.auto_approve_ot),
        "ot_rule_is_ot_day": _is_ot_day,
        "ot_rule_holiday_cap_h": (
            ((_effective_min + _ot_cutoff_sec) // 3600) if _ot_cutoff_sec else None
        ),
        "ot_rule_holiday_cap_m": (
            (((_effective_min + _ot_cutoff_sec) % 3600) // 60)
            if _ot_cutoff_sec
            else None
        ),
    }
    return render(
        request, "attendance/monthly_summary/conflict_resolve_panel.html", context
    )


@login_required
@manager_can_enter("attendance.change_attendance")
@hx_request_required
def attendance_monthly_summary_conflict_bulk_resolve(request):
    """
    HTMX view for regularising a multi-day selection at once — the calendar's
    cells support Ctrl/Shift-click multi-select; once the modifier key is
    released, this backs the "mark all selected days as" popover.

    GET  → renders the bulk panel for the given `dates`.
    POST → applies the chosen resolution to every one of them and re-renders
           the full calendar, same as the single-day conflict-resolve view.
    """
    from attendance.models import AttendanceConflictResolution

    emp_id = request.POST.get("employee_id") or request.GET.get("employee_id")
    from_date = _parse_date(
        request.POST.get("from_date") or request.GET.get("from_date"),
        datetime.date.today().replace(day=1),
    )
    to_date = _parse_date(
        request.POST.get("to_date") or request.GET.get("to_date"), datetime.date.today()
    )

    # manager_can_enter admits any manager of anybody; the employee named here
    # must be one of the caller's reports unless they hold the permission.
    if emp_id and not employees_in_scope(
        request, [emp_id], "attendance.change_attendance"
    ):
        return handle_no_permission(request)

    try:
        emp = Employee.objects.get(pk=emp_id)
    except Employee.DoesNotExist:
        return HttpResponse(
            "<p style='padding:12px;color:#6c757d;'>Employee not found.</p>"
        )

    raw_dates = request.POST.getlist("dates") or request.GET.getlist("dates")
    dates = sorted(
        {d for d in (_parse_date(v, None) for v in raw_dates) if d is not None}
    )
    if not dates:
        return HttpResponse(
            "<p style='padding:12px;color:#6c757d;'>No days selected.</p>"
        )

    if request.method == "POST":
        resolution = request.POST.get("resolution")
        # Deliberately narrower than the single-day view's set: "partial_hours"
        # needs a specific target duration per day (not meaningful across a
        # heterogeneous selection), and "clear" isn't exposed as a bulk action.
        _valid = {
            "full_present",
            "half_present",
            "half_absent",
            "absent",
            "paid_leave",
            "unpaid_leave",
            "holiday",
            "week_off",
            "approve_ot",
        }
        if resolution == "approve_ot":
            # Approving overtime only flips the days' approval; it is not a status, so no
            # resolution row is made. "quiet" answers without redrawing the calendar, which
            # the panel then refreshes only when Save is pressed.
            approved = approve_overtime_if_eligible(emp, dates)
            if request.POST.get("quiet"):
                return JsonResponse({"approved": len(approved)})
        elif resolution in _valid or parse_split(resolution):
            for d in dates:
                AttendanceConflictResolution._base_manager.update_or_create(
                    employee_id=emp,
                    date=d,
                    defaults={"resolution": resolution, "conflict_type": ""},
                )

        # Re-render the full calendar so counts and dots update immediately,
        # same as the single-day path.
        context = _build_calendar_context(emp, from_date, to_date)
        return render(
            request, "attendance/monthly_summary/calendar_modal.html", context
        )

    # ── GET: render the "mark all as" panel for the selected dates ──────────
    # The Approve Overtime button is offered only when a selected day has overtime to approve.
    context = {
        "employee": emp,
        "dates": dates,
        "ot_dates": pending_overtime_dates(emp, dates),
    }
    return render(
        request, "attendance/monthly_summary/bulk_resolve_panel.html", context
    )


@login_required
@manager_can_enter("attendance.change_attendance")
def attendance_monthly_summary_bulk_override(request):
    """
    Bulk-apply an attendance override for multiple employees over a date range.
    POST only.  Accepts:
        employee_ids  — repeated POST values, one per selected employee pk
        from_date     — start of range (YYYY-MM-DD)
        to_date       — end of range   (YYYY-MM-DD)
        resolution    — one of the 7 direct-override choices
    Returns JSON {success, count, changed_pks} or {error}.
    Dates that already carry the same resolution are silently skipped.
    """
    from attendance.models import AttendanceConflictResolution

    if request.method != "POST":
        return render(request, "405.html", status=405)

    emp_ids = request.POST.getlist("employee_ids")
    from_date = _parse_date(request.POST.get("from_date"), None)
    to_date = _parse_date(request.POST.get("to_date"), None)
    resolution = request.POST.get("resolution", "")

    _valid = {
        "full_present",
        "half_present",
        "half_absent",
        "partial_hours",
        "absent",
        "paid_leave",
        "unpaid_leave",
        "holiday",
        "week_off",
    }

    if (
        not emp_ids
        or not from_date
        or not to_date
        or (resolution not in _valid and not parse_split(resolution))
    ):
        return JsonResponse({"error": "Invalid parameters"}, status=400)

    if from_date > to_date:
        from_date, to_date = to_date, from_date

    if not employees_in_scope(request, emp_ids, "attendance.change_attendance"):
        return JsonResponse({"error": "Permission denied"}, status=403)

    employees = list(Employee.objects.filter(pk__in=emp_ids))
    dates = list(_iter_dates(from_date, to_date))

    # Batch-fetch existing resolutions to skip same-value records (avoids N+1)
    existing_map = {}  # {(emp_pk, date): (pk, resolution)}
    for r in AttendanceConflictResolution.objects.filter(
        employee_id__in=employees,
        date__range=(from_date, to_date),
    ).values("pk", "employee_id_id", "date", "resolution"):
        existing_map[(r["employee_id_id"], r["date"])] = (r["pk"], r["resolution"])

    changed_pks = []
    for emp in employees:
        for d in dates:
            ex = existing_map.get((emp.pk, d))
            if ex and ex[1] == resolution:
                continue  # already the same value — skip
            obj, _ = AttendanceConflictResolution._base_manager.update_or_create(
                employee_id=emp,
                date=d,
                defaults={"resolution": resolution, "conflict_type": "bulk"},
            )
            changed_pks.append(obj.pk)

    return JsonResponse(
        {"success": True, "count": len(changed_pks), "changed_pks": changed_pks}
    )


@login_required
@manager_can_enter("attendance.change_attendance")
def attendance_monthly_summary_undo_bulk(request):
    """
    Undo a previous bulk override by deleting the specified ACR records,
    but ONLY those that were last modified (or created) by the current user.
    POST only.  Accepts:
        pks — repeated POST values, the PKs returned by bulk_override
    Returns JSON {success, count}.
    """
    from django.db.models import Q

    from attendance.models import AttendanceConflictResolution

    if request.method != "POST":
        return render(request, "405.html", status=405)

    pks = request.POST.getlist("pks")
    if not pks:
        return JsonResponse({"error": "No records specified"}, status=400)

    # Security: only touch records that the current user created or last modified
    deleted_count, _ = (
        AttendanceConflictResolution.objects.filter(
            pk__in=pks,
        )
        .filter(Q(modified_by=request.user) | Q(created_by=request.user))
        .delete()
    )

    return JsonResponse({"success": True, "count": deleted_count})


@login_required
@manager_can_enter("attendance.change_attendance")
def attendance_monthly_summary_daily_hours_edit(request):
    """
    Per-date hours editing — used both from calendar cells and the conflict panel.
    GET  — returns the edit input.
    POST — saves and returns the display cell.

    Pass `panel=1` (GET or POST) to use the larger conflict-panel template
    (crp_hours.html) instead of the compact calendar-cell template (cal_day_hours.html).
    """
    emp_id = request.POST.get("employee_id") or request.GET.get("employee_id")
    date_str = request.POST.get("date") or request.GET.get("date")
    from_date = _parse_date(
        request.POST.get("from_date") or request.GET.get("from_date"),
        datetime.date.today(),
    )
    to_date = _parse_date(
        request.POST.get("to_date") or request.GET.get("to_date"), datetime.date.today()
    )
    date = _parse_date(date_str, None)

    # manager_can_enter admits any manager of anybody; the employee named here
    # must be one of the caller's reports unless they hold the permission.
    if emp_id and not employees_in_scope(
        request, [emp_id], "attendance.change_attendance"
    ):
        return handle_no_permission(request)

    try:
        emp = Employee.objects.get(pk=emp_id)
    except Employee.DoesNotExist:
        messages.error(request, "Employee not found.")
        return redirect(reverse("view-my-attendance"))

    if date is None:
        messages.error(request, "Invalid date.")
        return redirect(reverse("view-my-attendance"))

    is_panel = bool(request.POST.get("panel") or request.GET.get("panel"))
    _tmpl = (
        "attendance/monthly_summary/crp_hours.html"
        if is_panel
        else "attendance/monthly_summary/cal_day_hours.html"
    )
    existing = (
        AttendanceDailyHours.objects.filter(employee_id=emp, date=date)
        .select_related("modified_by")
        .first()
    )

    if request.method == "POST":
        raw = request.POST.get("hours", "").strip()
        try:
            if ":" in raw:
                parts = raw.split(":")
                if int(parts[1]) >= 60:
                    raise ValueError("minutes")
                total_sec = int(parts[0]) * 3600 + int(parts[1]) * 60
            else:
                total_sec = int(float(raw) * 3600)
        except (ValueError, IndexError):
            return HttpResponse(
                _("Enter the hours as HH:MM, for example 08:30."), status=400
            )
        if total_sec < 0:
            return HttpResponse(_("Hours cannot be negative."), status=400)
        # A day only has 24 hours; the page asks for confirmation above 15.
        if total_sec > MAX_DAY_SECONDS:
            return HttpResponse(_("A day cannot have more than 24 hours."), status=400)

        if existing:
            existing.hours_second = total_sec
            existing.is_manually_edited = True
            # include modified_at so auto_now triggers even with update_fields
            existing.save(
                update_fields=["hours_second", "is_manually_edited", "modified_at"]
            )
            saved_obj = existing
        else:
            saved_obj = AttendanceDailyHours.objects.create(
                employee_id=emp,
                date=date,
                hours_second=total_sec,
                is_manually_edited=True,
            )
        # re-fetch with modifier for display
        saved_obj = (
            AttendanceDailyHours.objects.filter(pk=saved_obj.pk)
            .select_related("modified_by")
            .first()
        )

        # Sync the underlying Attendance record so My Attendances stays consistent
        from attendance.methods.utils import format_time as _fmt

        _att = Attendance.objects.filter(employee_id=emp, attendance_date=date).first()
        if _att:
            _att.attendance_worked_hour = _fmt(total_sec)
            _att.at_work_second = total_sec
            _att.update_attendance_overtime()
            _att.handle_overtime_conditions()
            _att.save(
                update_fields=[
                    "attendance_worked_hour",
                    "at_work_second",
                    "attendance_overtime",
                    "overtime_second",
                    "attendance_overtime_approve",
                ]
            )

        h, m = total_sec // 3600, (total_sec % 3600) // 60
        context = {
            "employee": emp,
            "date": date,
            "from_date": from_date,
            "to_date": to_date,
            "hours_label": f"{h}h {m:02d}m",
            "hours_second": total_sec,
            "computed_sec": total_sec,
            "panel": is_panel,
            "is_hours_edited": True,
            "edit_mode": False,
            "daily_obj": saved_obj,
        }
        return render(request, _tmpl, context)

    # GET with cancel=1 → return display mode
    computed_sec = int(request.GET.get("computed_sec") or 0)
    if request.GET.get("cancel"):
        if existing:
            display_sec = existing.hours_second
            is_edited = existing.is_manually_edited
        else:
            display_sec = computed_sec
            is_edited = False
        h, m = display_sec // 3600, (display_sec % 3600) // 60
        context = {
            "employee": emp,
            "date": date,
            "from_date": from_date,
            "to_date": to_date,
            "hours_label": f"{h}h {m:02d}m",
            "hours_second": display_sec,
            "computed_sec": computed_sec,
            "panel": is_panel,
            "is_hours_edited": is_edited,
            "edit_mode": False,
            "daily_obj": existing,
        }
        return render(request, _tmpl, context)

    # GET — show edit input, pre-filling with manual value or computed fallback
    if existing and existing.is_manually_edited:
        display_sec = existing.hours_second
    else:
        display_sec = computed_sec
    h, m = display_sec // 3600, (display_sec % 3600) // 60
    context = {
        "employee": emp,
        "date": date,
        "from_date": from_date,
        "to_date": to_date,
        "hours_input": format_time(display_sec),
        "hours_label": f"{h}h {m:02d}m",
        "hours_second": display_sec,
        "computed_sec": computed_sec,
        "panel": is_panel,
        "is_hours_edited": existing.is_manually_edited if existing else False,
        "edit_mode": True,
        "daily_obj": existing,
    }
    return render(request, _tmpl, context)
