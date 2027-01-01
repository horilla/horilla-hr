"""
Bulk Resolve: sort the days that have a conflict or an open check in into cases, suggest a fix for each from the
employee's own shift, show what the day would become, and apply the ones chosen.

A day is never changed on a guess alone: a check in that may still be running is protected, a time that is assumed
(a check out put at the shift end) leaves the day waiting for review, and every row is checked again, at the moment it
is applied, against the punches it was planned from.
"""

import contextvars
import hashlib
import json
import math
import threading
import uuid
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from attendance.methods import decisions
from attendance.methods.punch_fix_summary import (
    FORMAT,
    day_punches,
    hms,
    punches_with,
    required_hours,
    shift_from,
    shift_of,
    totals,
)
from attendance.models import (
    Attendance,
    AttendanceConflictResolution,
    PunchBulkRun,
    PunchChange,
    PunchLog,
)
from horilla.company_scope import holds_permission_on

DUPLICATE, DIRECTION, MISSED_OUT, MISSED_IN, COMPLEX, LIVE, WAITING, CLEAN = (
    "duplicate",
    "direction",
    "missed_out",
    "missed_in",
    "complex",
    "live",
    "waiting",
    "clean",
)

# the order the cases are listed in
CASES = [DUPLICATE, DIRECTION, MISSED_OUT, MISSED_IN, COMPLEX, LIVE, WAITING]

LABELS = {
    DUPLICATE: _("Double Taps"),
    DIRECTION: _("Wrong In Or Out"),
    MISSED_OUT: _("Forgot To Check Out"),
    MISSED_IN: _("Forgot To Check In"),
    COMPLEX: _("Messy Punches"),
    LIVE: _("Still Working"),
    WAITING: _("Rules Not Met"),
    CLEAN: _("Nothing To Resolve"),
}

HELP = {
    DUPLICATE: _(
        "The same punch was recorded twice within a few minutes. One of them is removed."
    ),
    DIRECTION: _(
        "One punch was recorded as In instead of Out, or the other way round. Switching it fixes the day."
    ),
    MISSED_OUT: _(
        "The person checked in, never checked out, and the shift is over. A check out time has to be assumed."
    ),
    MISSED_IN: _("The day starts with a check out. A check in time has to be assumed."),
    COMPLEX: _("Several punches are out of order and no single change fixes them."),
    LIVE: _(
        "The person may still be at work, or the shift is not over yet. These days are protected and never touched here."
    ),
    WAITING: _(
        "The punches are fine, but the day is still not validated. Each day says what it is waiting on. Validating keeps the punches as they are."
    ),
}

# what each fix does, in a sentence
STRATEGY_HELP = {
    "merge": _("Keeps the first tap and removes the repeat."),
    "flip": _("Switches the odd punch to the other direction."),
    "shift_end": _("Adds a check out at the end of that person's own shift."),
    "min_hours": _(
        "Adds a check out after the minimum working hours from the check in."
    ),
    "shift_start": _("Adds a check in at the start of that person's own shift."),
    "first_last": _(
        "Takes the first punch as the check in and the last as the check out, and removes the ones between."
    ),
    "custom": _("Removes the punches in between."),
    "edge": _("Then removes the punches in between, such as a break."),
    "skip": _("Does nothing, the day stays as it is."),
    "validate": _("Keeps the punches as they are and validates the day."),
}

CUSTOM_LABEL = _("Set The Times Yourself")
EDGE_LABEL = _("Only Keep The First In And The Last Out")

# the fixes each case offers; the first is the default
STRATEGIES = {
    DUPLICATE: [
        ("merge", _("Remove The Repeated Punch")),
        ("edge", EDGE_LABEL),
        ("custom", CUSTOM_LABEL),
    ],
    DIRECTION: [
        ("flip", _("Switch The Direction Of The Odd Punch")),
        ("edge", EDGE_LABEL),
        ("custom", CUSTOM_LABEL),
    ],
    MISSED_OUT: [
        ("shift_end", _("Check Out At The Shift End")),
        ("min_hours", _("Check Out After The Minimum Hours")),
        ("edge", EDGE_LABEL),
        ("custom", CUSTOM_LABEL),
        ("skip", _("Leave It Open")),
    ],
    MISSED_IN: [
        ("shift_start", _("Check In At The Shift Start")),
        ("edge", EDGE_LABEL),
        ("custom", CUSTOM_LABEL),
        ("skip", _("Leave It As It Is")),
    ],
    COMPLEX: [
        ("first_last", _("First Punch As In, Last Punch As Out")),
        ("custom", CUSTOM_LABEL),
        ("skip", _("Leave It As It Is")),
    ],
    WAITING: [("validate", _("Validate The Day As It Is")), ("custom", CUSTOM_LABEL)],
}

# what the day becomes in the attendance summary; "rule" works it out from the hours
STATUSES = [
    ("", _("Keep As It Is")),
    ("full_present", _("Present")),
    ("half_present", _("Half Day Present")),
    ("half_absent", _("Half Day Absent")),
    ("absent", _("Absent")),
    ("rule", _("By The Worked Hours")),
]
STATUS_LABELS = {
    "full_present": _("Present"),
    "half_present": _("Half Day Present"),
    "half_absent": _("Half Day Absent"),
    "absent": _("Absent"),
}

# the cases that can be cut down to the day's first check in and last check out as a fix of their own; a messy day already is
EDGE_CASES = (DUPLICATE, DIRECTION, MISSED_OUT, MISSED_IN)

BASES = [
    ("paired", _("Time Between Each Check In And Check Out")),
    ("span", _("First Check In To Last Check Out")),
]

# cases chosen at the start; a time that has to be assumed is never ticked for the user
DEFAULT_ON = {DUPLICATE, DIRECTION}
LONG_DAY = timedelta(hours=16)
MAX_ROWS = 500


class Options:
    """What the user chose in the steps, read from the posted values with safe defaults."""

    def __init__(self, data=None):
        data = data or {}
        self.dup_minutes = self._number(data.get("dup_minutes"), 5, 1, 60)
        self.buffer_hours = self._number(data.get("buffer_hours"), 12, 0, 72)
        self.basis = data.get("basis") if data.get("basis") in dict(BASES) else "paired"
        self.full_pct = self._number(data.get("full_pct"), 100, 1, 200)
        self.half_pct = min(
            self._number(data.get("half_pct"), 50, 1, 200), self.full_pct
        )
        fresh = (
            "use_touched" not in data
        )  # the first step posts it, so unticking every case is a choice
        self.use = {
            case: (case in DEFAULT_ON if fresh else data.get(f"use_{case}") == "1")
            for case in CASES
            if case != LIVE
        }
        self.strategy, self.status = {}, {}
        self.own = (
            {}
        )  # attendance id -> (check in, check out, break) typed for that one day in the review, set by the caller
        self.custom = {
            case: (
                self._clock(data.get(f"custom_in_{case}")),
                self._clock(data.get(f"custom_out_{case}")),
            )
            for case in STRATEGIES
        }
        self.custom_break = {
            case: data.get(f"custom_break_{case}") in ("1", "on", "true")
            for case in STRATEGIES
        }
        for case, choices in STRATEGIES.items():
            names = [name for name, _label in choices]
            given = data.get(f"strategy_{case}")
            self.strategy[case] = given if given in names else names[0]
            given = data.get(f"status_{case}")
            self.status[case] = given if given in dict(STATUSES) else ""

    @staticmethod
    def _clock(value):
        """A typed HH:MM as a time, or None when it is blank or not a time."""
        try:
            return datetime.strptime((value or "").strip()[:5], "%H:%M").time()
        except ValueError:
            return None

    @staticmethod
    def _number(value, default, low, high):
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return default

    def carry(self):
        """Every option as plain posted values, for the hidden fields of the next step."""
        out = {
            "use_touched": "1",
            "dup_minutes": self.dup_minutes,
            "buffer_hours": self.buffer_hours,
            "basis": self.basis,
            "full_pct": self.full_pct,
            "half_pct": self.half_pct,
        }
        for case, on in self.use.items():
            if on:
                out[f"use_{case}"] = "1"
        for case in STRATEGIES:
            for name, found in zip(("in", "out"), self.custom[case]):
                if found:
                    out[f"custom_{name}_{case}"] = found.strftime("%H:%M")
            if self.custom_break[case]:
                out[f"custom_break_{case}"] = "1"
            out[f"strategy_{case}"] = self.strategy[case]
            out[f"status_{case}"] = self.status[case]
        return out


class _Punch:
    """One punch as the planning sees it: local naive time, so the shift and the day compare directly."""

    __slots__ = ("pk", "code", "time")

    def __init__(self, pk, code, moment):
        self.pk, self.code, self.time = pk, code, moment

    def stamp(self):
        return self.time.strftime(FORMAT)


def _local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def _pair(rows):
    """(pairs, strays, waiting): the same pairing the editor draws, in order."""
    pairs, strays, waiting = [], [], None
    for row in rows:
        if row.code == PunchLog.IN:
            if waiting is not None:
                strays.append(waiting)
            waiting = row
        elif waiting is not None:
            pairs.append((waiting, row))
            waiting = None
        else:
            strays.append(row)
    return pairs, strays, waiting


def _flip_one(body, strays):
    """The one punch whose other direction pairs the whole day, or None."""
    for candidate in strays + [p for p in body if p not in strays]:
        flipped = [
            _Punch(p.pk, (1 - p.code) if p is candidate else p.code, p.time)
            for p in body
        ]
        _pairs, left, waiting = _pair(flipped)
        if not left and waiting is None:
            return candidate
    return None


def fingerprint(punches):
    """A short hash of the punches a plan was made from, to see at apply time that they have not moved."""
    text = "|".join(f"{p.pk}:{p.code}:{p.stamp()}" for p in punches)
    return hashlib.sha1(text.encode()).hexdigest()[:16]


_book = threading.local()


def warm(attendances):
    """Look up the shift of every day once per date, so planning hundreds of rows does not ask for each one."""
    from base.methods import resolve_days

    by_day = {}
    for attendance in attendances:
        by_day.setdefault(attendance.attendance_date, []).append(attendance.employee_id)
    book = {}
    for day, people in by_day.items():
        try:
            roster = resolve_days(people, day, day)
            for person in people:
                book[(person.pk, day)] = shift_from(roster.day(person.pk, day))
        except Exception:
            continue
    _book.data = book


def _shift(employee, day):
    found = getattr(_book, "data", {}).get((employee.pk, day))
    return found if found is not None else shift_of(employee, day)


def _waits(attendance):
    """A day with a check out and nothing wrong with its punches that is still not validated."""
    return (
        attendance.attendance_clock_out is not None
        and not attendance.attendance_validated
    )


def _why_waiting(attendance, worked, need):
    """What a clean day is waiting on, in a sentence: the auto validate rule, the minimum hours, or a fix that left it for review."""
    from attendance.models import AttendanceValidationCondition
    from attendance.views.views import NO_RULE_MAXIMUM, attendance_validate

    rule = AttendanceValidationCondition.for_shift(attendance.shift_id)
    if rule is not None and not attendance_validate(attendance):
        low = rule.minimum_at_work_to_validate or "00:00"
        return _(
            "Outside The Auto Validate Rule, Worked %(worked)s Of %(low)s To %(high)s"
        ) % {"worked": hms(worked)[:5], "low": low, "high": rule.validation_at_work}
    if rule is None and not attendance_validate(attendance):
        return _(
            "Worked %(worked)s, More Than %(high)s Without An Auto Validate Rule"
        ) % {
            "worked": hms(worked)[:5],
            "high": NO_RULE_MAXIMUM,
        }
    if need and worked < need:
        return _("Worked %(worked)s Of The %(need)s Minimum Hours") % {
            "worked": hms(worked)[:5],
            "need": hms(need)[:5],
        }
    if attendance.punch_locked:
        return _("A Fix Left This Day Waiting For Review")
    return _("Waiting To Be Validated")


def shift_name(attendance):
    """The name of the shift template the day belongs to, or "" when there is none."""
    try:
        found = (
            attendance.shift_id or attendance.employee_id.employee_work_info.shift_id
        )
        return found.employee_shift if found else ""
    except Exception:
        return ""


def _day_state(attendance, options, now):
    """The day's punches sorted into a case, with what the fix would need (shift, repeated taps, the odd punch)."""
    employee, day = attendance.employee_id, attendance.attendance_date
    punches = [
        _Punch(p.pk, p.punch_code, _local(p.punch_time))
        for p in day_punches(employee, day)
    ]  # the same punches the editor shows
    name, start, end, minimum = _shift(employee, day)
    start_at = datetime.combine(day, start) if start else None
    end_at = None
    if start and end:
        end_at = datetime.combine(day, end)
        if end_at <= start_at:
            end_at += timedelta(days=1)
    state = {
        "employee": employee,
        "day": day,
        "punches": punches,
        "shift": name,
        "start_at": start_at,
        "end_at": end_at,
        "need": required_hours(minimum, start, end, day),
        "drops": [],
        "flip": None,
        "body": [],
        "waiting": None,
        "case": CLEAN,
    }
    # a day whose shift is not over yet may still get punches: whatever is wrong with it is left alone until the shift ends
    running = now < state["end_at"] if state["end_at"] else day >= now.date()
    gap = timedelta(minutes=options.dup_minutes)
    kept = []
    for p in punches:
        if kept and kept[-1].code == p.code and p.time - kept[-1].time <= gap:
            if p.code == PunchLog.IN:
                state["drops"].append(p)  # the first of a repeated check in stands
            else:
                state["drops"].append(
                    kept.pop()
                )  # the last of a repeated check out stands
                kept.append(p)
        else:
            kept.append(p)
    body = kept
    state["kept"], state["body"] = kept, body
    _pairs, strays, waiting = _pair(body)
    state["waiting"] = waiting
    if not strays:
        if waiting is None:
            state["case"] = (
                LIVE
                if state["drops"] and running
                else (
                    DUPLICATE
                    if state["drops"]
                    else WAITING if _waits(attendance) else CLEAN
                )
            )
        else:
            later = PunchLog.objects.filter(
                employee_id=employee, punch_time__gt=timezone.make_aware(waiting.time)
            ).exists()
            base = state["end_at"] or (waiting.time + timedelta(hours=12))
            closed_for_good = later or now >= max(base, waiting.time) + timedelta(
                hours=options.buffer_hours
            )
            state["case"] = MISSED_OUT if closed_for_good and not running else LIVE
        return state
    flip = _flip_one(body, strays)
    if running:
        state["case"] = LIVE
    elif flip is not None:
        state["flip"], state["case"] = flip, DIRECTION
    elif (
        len(strays) == 1
        and strays[0] is body[0]
        and body[0].code == PunchLog.OUT
        and waiting is None
    ):
        state["case"] = MISSED_IN
    else:
        state["case"] = COMPLEX
    return state


def _edges(state, ops, assumed):
    """The edits and assumed times once only the day's first check in and last check out are kept; unchanged when there is no such pair."""
    gone = {op["id"] for op in ops if op["op"] == "delete"}
    moved = {op["id"]: op for op in ops if op["op"] == "update"}
    sim = []
    for p in state["punches"]:
        if p.pk not in gone:
            sim.append((p.pk, moved[p.pk]["code"] if p.pk in moved else p.code, p.time))
    for op in ops:
        if op["op"] == "add":
            sim.append((None, op["code"], datetime.strptime(op["time"], FORMAT)))
    ins = [s for s in sim if s[1] == PunchLog.IN]
    outs = [s for s in sim if s[1] == PunchLog.OUT]
    if not ins or not outs:
        return ops, assumed
    first, last = min(ins, key=lambda s: s[2]), max(outs, key=lambda s: s[2])
    if first[2] >= last[2]:
        return ops, assumed
    keep = (first, last)
    out = [op for op in ops if op["op"] == "delete"]
    out += [
        {"op": "delete", "id": s[0]} for s in sim if s[0] is not None and s not in keep
    ]
    for op in ops:
        if op["op"] == "update" and any(s[0] == op["id"] for s in keep):
            out.append(op)
        elif op["op"] == "add" and any(
            s[0] is None and s[1] == op["code"] and s[2].strftime(FORMAT) == op["time"]
            for s in keep
        ):
            out.append(op)
    stamps = {op["time"] for op in out if op["op"] == "add"}
    return out, [a for a in assumed if a.strftime(FORMAT) in stamps]


def _sim(state, ops):
    """The day's punches as (id, code, time) once the edits are applied, in time order; an added punch has no id."""
    gone = {op["id"] for op in ops if op["op"] == "delete"}
    moved = {op["id"]: op for op in ops if op["op"] == "update"}
    sim = [
        (p.pk, moved[p.pk]["code"] if p.pk in moved else p.code, p.time)
        for p in state["punches"]
        if p.pk not in gone
    ]
    sim += [
        (None, op["code"], datetime.strptime(op["time"], FORMAT))
        for op in ops
        if op["op"] == "add"
    ]
    return sorted(sim, key=lambda s: s[2])


def _retime(state, ops, assumed, edit):
    """The edits with punches moved to the times the reviewer dragged them to: "in" and "out" are the first check in and the last check out, a number is that place in the day's order."""
    sim = _sim(state, ops)
    ins = [s for s in sim if s[1] == PunchLog.IN]
    outs = [s for s in sim if s[1] == PunchLog.OUT]
    if not ins or not outs:
        return ops, assumed, _("No Check In Or Check Out To Move")
    ops, assumed = [dict(op) for op in ops], list(assumed)
    moved = {op["id"]: op for op in ops if op["op"] == "update"}
    targets = []
    for key, new in edit.items():
        if key == "in":
            target = min(ins, key=lambda s: s[2])
        elif key == "out":
            target = max(outs, key=lambda s: s[2])
        elif isinstance(key, int) and 0 <= key < len(sim):
            target = sim[key]
        else:
            continue
        if new is not None and new != target[2]:
            targets.append((target, new))
    for target, new in targets:
        stamp = new.strftime(FORMAT)
        if target[0] is None:  # a time that was assumed is now the reviewer's own
            for op in ops:
                if (
                    op["op"] == "add"
                    and op["code"] == target[1]
                    and op["time"] == target[2].strftime(FORMAT)
                ):
                    op["time"] = stamp
            assumed = [a for a in assumed if a != target[2]]
        elif target[0] in moved:
            moved[target[0]]["time"] = stamp
        else:
            ops.append(
                {"op": "update", "id": target[0], "code": target[1], "time": stamp}
            )
            moved[target[0]] = ops[-1]
    return ops, assumed, ""


def _ops(state, case, strategy, custom=(None, None), pause=False):
    """(ops, assumed times, why not): the editor's edits that carry out the strategy; blank ops when nothing is changed."""
    if strategy == "custom":
        return _custom_ops(state, custom, pause)
    edge = strategy == "edge"
    ops, assumed, why = _strategy_ops(
        state, case, STRATEGIES[case][0][0] if edge else strategy
    )  # the first fix, then the cut
    if edge and ops:
        ops, assumed = _edges(state, ops, assumed)
    return ops, assumed, why


NEED_TIMES = _("Type A Check In Or A Check Out Time")


def _break_of(state, at_in, at_out):
    """The break the shift allows for, in the middle of the typed day: the shift's length beyond the minimum hours, or None."""
    if not (state["need"] and state["start_at"] and state["end_at"]):
        return None
    extra = (state["end_at"] - state["start_at"]) - state["need"]
    if extra < timedelta(minutes=1) or at_out - at_in < extra + timedelta(minutes=2):
        return None
    middle = at_in + (at_out - at_in) / 2
    begin = (middle - extra / 2).replace(second=0, microsecond=0)
    return begin, begin + timedelta(seconds=round(extra.total_seconds() / 60) * 60)


def _custom_ops(state, custom, pause=False):
    """The edits that leave the day with the typed check in and check out; a blank side keeps the day's own first in or last out. With ``pause`` the shift's extra hours are a break between two sessions."""
    given_in, given_out = custom
    if not given_in and not given_out:
        return [], [], NEED_TIMES
    day = state["day"]
    body = state["punches"]
    keep_in = keep_out = None
    if given_in:
        at_in = datetime.combine(day, given_in)
    else:
        found = [p for p in body if p.code == PunchLog.IN]
        if not found:
            return [], [], _("The Day Has No Check In To Keep, Type One")
        keep_in = min(found, key=lambda p: p.time)
        at_in = keep_in.time
    if given_out:
        at_out = datetime.combine(day, given_out)
        if at_out <= at_in and state["end_at"] and state["end_at"].date() > day:
            at_out += timedelta(days=1)  # a night shift ends on the next day
    else:
        found = [p for p in body if p.code == PunchLog.OUT]
        if not found:
            return [], [], _("The Day Has No Check Out To Keep, Type One")
        keep_out = max(found, key=lambda p: p.time)
        at_out = keep_out.time
    if at_out <= at_in:
        return [], [], _("The Check Out Must Be After The Check In")
    ops = [
        {"op": "delete", "id": p.pk}
        for p in body
        if p is not keep_in and p is not keep_out
    ]
    if given_in:
        ops.append({"op": "add", "code": PunchLog.IN, "time": at_in.strftime(FORMAT)})
    if given_out:
        ops.append({"op": "add", "code": PunchLog.OUT, "time": at_out.strftime(FORMAT)})
    gap = _break_of(state, at_in, at_out) if pause else None
    if gap:
        ops += [
            {"op": "add", "code": PunchLog.OUT, "time": gap[0].strftime(FORMAT)},
            {"op": "add", "code": PunchLog.IN, "time": gap[1].strftime(FORMAT)},
        ]
    return (
        ops,
        [],
        "",
    )  # the times are the person's own choice, so the day is not held for review


def _strategy_ops(state, case, strategy):
    """The edits of the chosen fix alone."""
    ops = [{"op": "delete", "id": p.pk} for p in state["drops"]]
    assumed = []
    if strategy == "skip":
        return [], [], ""
    if case == DIRECTION:
        flip = state["flip"]
        ops.append(
            {"op": "update", "id": flip.pk, "code": 1 - flip.code, "time": flip.stamp()}
        )
    elif case == MISSED_OUT:
        last = state["waiting"]
        if strategy == "min_hours":
            if not state["need"]:
                return [], [], _("No Shift Or Minimum Hours To Close By")
            at = last.time + state["need"]
        else:
            at = state["end_at"]
            if at is None:
                return [], [], _("It Is Not A Working Day With A Shift")
            if at <= last.time:
                return [], [], _("The Check In Is After The Shift End")
        ops.append({"op": "add", "code": PunchLog.OUT, "time": at.strftime(FORMAT)})
        assumed.append(at)
    elif case == MISSED_IN:
        at = state["start_at"]
        if at is None:
            return [], [], _("It Is Not A Working Day With A Shift")
        if at >= state["body"][0].time:
            return [], [], _("The Check Out Is Before The Shift Start")
        ops.append({"op": "add", "code": PunchLog.IN, "time": at.strftime(FORMAT)})
        assumed.append(at)
    elif case == COMPLEX:
        kept = state["kept"]
        if len(kept) < 2:
            return [], [], _("Only One Punch To Work With")
        first, last = kept[0], kept[-1]
        ops = [
            {"op": "delete", "id": p.pk}
            for p in state["punches"]
            if p is not first and p is not last
        ]
        if first.code != PunchLog.IN:
            ops.append(
                {
                    "op": "update",
                    "id": first.pk,
                    "code": PunchLog.IN,
                    "time": first.stamp(),
                }
            )
        if last.code != PunchLog.OUT:
            ops.append(
                {
                    "op": "update",
                    "id": last.pk,
                    "code": PunchLog.OUT,
                    "time": last.stamp(),
                }
            )
    return ops, assumed, ""


def _times(found):
    """The day's punches as text."""
    return (
        " · ".join(
            f"{row[1]:%H:%M} {'In' if row[0] == PunchLog.IN else 'Out'}"
            for row in found
            if len(row) == 2
        )
        or "-"
    )


def judge(options, case, worked, first_in, last_out, need):
    """(status, note): the summary status the rule gives a day with these hours, or ("", why not)."""
    choice = options.status.get(case, "")
    if choice != "rule":
        return choice, ""
    counted = (
        (last_out - first_in)
        if options.basis == "span" and first_in and last_out
        else worked
    )
    if not need:
        return "", _("No Shift Hours To Judge By")
    share = counted.total_seconds() / need.total_seconds() * 100
    if share >= options.full_pct:
        return "full_present", ""
    if share >= options.half_pct:
        return "half_present", ""
    return "absent", ""


def _scale(day, sets, marks, shift):
    """The window every bar of one day shares: whole hours that fit each punch, mark and the shift, and the percent of a time in it."""
    base = datetime.combine(day, time.min)
    hour = lambda moment: (moment - base).total_seconds() / 3600  # noqa: E731
    points = [hour(m) for f in sets for a, b in f["spans"] for m in (a, b)]
    points += [hour(m) for f in sets for m in f["opens"] + f["stray"]] + [
        hour(m) for m in marks
    ]
    if shift[0]:
        points += [hour(shift[0]), hour(shift[1])]
    if not points:
        return None
    low, high = max(0, math.floor(min(points)) - 1), min(36, math.ceil(max(points)) + 1)
    if high - low < 6:
        high = min(36, low + 6)
        low = max(0, high - 6)
    width = high - low
    pct = lambda h: round(
        max(0.0, min(100.0, (h - low) / width * 100)), 2
    )  # noqa: E731
    step = 2 if width <= 12 else 3 if width <= 24 else 6
    return {
        "hour": hour,
        "pct": pct,
        "low": low,
        "width": width,
        "shift": (
            {
                "l": pct(hour(shift[0])),
                "w": round(pct(hour(shift[1])) - pct(hour(shift[0])), 2),
            }
            if shift[0]
            else None
        ),
        "ticks": [
            {"l": pct(h), "label": f"{h % 24:02d}"} for h in range(low, high + 1, step)
        ],
    }


def _length(delta):
    """A span as hours and minutes, for the hover popover."""
    minutes = int(delta.total_seconds() // 60)
    return f"{minutes // 60}h {minutes % 60:02d}m"


def _side(scale, figures, marks):
    """One version of the day as bar pieces: work spans, then a dot per open check in, stray punch and assumed time."""
    hour, pct = scale["hour"], scale["pct"]
    return {
        "spans": [
            {
                "l": pct(hour(a)),
                "w": round(pct(hour(b)) - pct(hour(a)), 2),
                "r": pct(hour(b)),
                "in": a.strftime("%H:%M"),
                "out": b.strftime("%H:%M"),
                "dur": _length(b - a),
            }
            for a, b in figures["spans"]
        ],
        "dots": [{"l": pct(hour(m)), "kind": "open"} for m in figures["opens"]]
        + [{"l": pct(hour(m)), "kind": "stray"} for m in figures["stray"]]
        + [{"l": pct(hour(m)), "kind": "added"} for m in marks],
    }


def _bars(day, before, after, shift, added):
    """Both versions of the day as bars on one scale."""
    scale = _scale(day, (before, after), added, shift)
    if scale is None:
        return None
    return {
        "before": _side(scale, before, []),
        "after": _side(scale, after, added),
        "shift": scale["shift"],
        "ticks": scale["ticks"],
        "low": scale["low"],
        "width": scale["width"],
    }


def shared_bars(rows):
    """
    The same day under each row's fix, drawn on one scale so the bars can be compared. ``rows`` are plans of one day;
    each gets its own ``bars`` with the common window, and one that cannot be applied keeps only the day as it is.
    """
    if not rows:
        return rows
    first = rows[0]["figs"]
    sets = [first["before"]] + [r["figs"]["after"] for r in rows if r["figs"]["after"]]
    marks = [m for r in rows for m in r["assumed"]]
    scale = _scale(rows[0]["day"], sets, marks, first["shift"])
    for row in rows:
        figs = row["figs"]
        row["bars"] = (
            None
            if scale is None
            else {
                "before": _side(scale, figs["before"], []),
                "after": (
                    _side(scale, figs["after"], row["assumed"])
                    if figs["after"]
                    else None
                ),
                "shift": scale["shift"],
                "ticks": scale["ticks"],
            }
        )
    return rows


def plan(attendance, options, now=None, edit=None):
    """What bulk resolve would do to one attendance: its case, the edits, the day after them and any warnings. ``edit`` moves its check ins and outs."""
    now = now or timezone.localtime().replace(tzinfo=None)
    state = _day_state(attendance, options, now)
    case = state["case"]
    found_before = punches_with(attendance.employee_id, attendance.attendance_date)
    before_figures = totals(found_before, attendance.attendance_date)
    row = {
        "id": attendance.pk,
        "employee": attendance.employee_id,
        "day": attendance.attendance_date,
        "case": case,
        "label": LABELS[case],
        "strategy": "",
        "strategy_label": "",
        "ops": [],
        "assumed": [],
        "before": _times(found_before),
        "shift_text": (
            f"{state['start_at']:%H:%M} - {state['end_at']:%H:%M}"
            if state["start_at"] and state["end_at"]
            else ""
        ),
        "bars": _bars(
            attendance.attendance_date,
            before_figures,
            before_figures,
            (state["start_at"], state["end_at"]),
            [],
        ),
        "figs": {
            "before": before_figures,
            "after": None,
            "shift": (state["start_at"], state["end_at"]),
        },
        "after": "",
        "worked": "",
        "status": "",
        "status_label": "",
        "fp": fingerprint(state["punches"]),
        "ok": False,
        "reason": "",
        "warnings": [],
        "removed": 0,
        "edge": False,
        "count": None,
        "grip": None,
        "mode": options.status.get(case, ""),
        "need": None,
        "validate": False,
        "why": "",
        "shift_name": shift_name(attendance),
    }
    if case == WAITING:
        row["why"] = _why_waiting(attendance, before_figures["worked"], state["need"])
        if not options.use.get(WAITING):
            row["reason"] = _("This Case Was Not Chosen")
            return row
        row["validate"] = (
            True  # a day waiting for validation is validated once the run has dealt with it
        )
        if options.strategy[WAITING] == "validate":
            status, note = judge(
                options,
                WAITING,
                before_figures["worked"],
                before_figures["first_in"],
                before_figures["last_out"],
                state["need"],
            )
            row.update(
                ok=True,
                strategy="validate",
                strategy_label=dict(STRATEGIES[WAITING])["validate"],
                worked=hms(before_figures["worked"]),
                after=row["before"],
                need=state["need"],
                status=status,
                status_label=STATUS_LABELS.get(status, ""),
            )
            if note:
                row["warnings"].append(note)
            row["figs"]["after"] = before_figures
            row["count"] = _count(
                status, before_figures["worked"], state["need"], False
            )
            return row
    if case in (CLEAN, LIVE):
        row["reason"] = (
            _("Nothing To Resolve")
            if case == CLEAN
            else _("The Shift Is Not Over Yet, The Day Is Left Alone Until It Ends")
        )
        return row
    if not options.use.get(case):
        row["reason"] = _("This Case Was Not Chosen")
        return row
    strategy = options.strategy[case]
    mine = options.own.get(attendance.pk)
    if mine:  # times the reviewer typed for this one day take the place of the fix
        strategy = "own"
        row["validate"] = (
            True  # the typed times are the person's own call, so the day is validated with them
        )
    row["strategy"] = strategy
    row["strategy_label"] = (
        _("Times Typed For This Day")
        if mine
        else dict(STRATEGIES[case]).get(strategy, "")
    )
    ops, assumed, why = (
        _custom_ops(state, mine[:2], mine[2])
        if mine
        else _ops(
            state, case, strategy, options.custom[case], options.custom_break[case]
        )
    )
    if why or not ops:
        row["reason"] = why or _("Left As It Is")
        return row
    if edit:
        ops, assumed, why = _retime(state, ops, assumed, edit)
        if why:
            row["reason"] = why
            return row
    found = punches_with(attendance.employee_id, attendance.attendance_date, ops)
    figures = totals(found, attendance.attendance_date)
    row.update(
        ops=ops, assumed=assumed, after=_times(found), worked=hms(figures["worked"])
    )
    row["removed"] = sum(
        1
        for op in ops
        if op["op"] == "delete" and op["id"] not in {p.pk for p in state["drops"]}
    )  # beyond the repeated taps
    row["edge"] = strategy == "edge"
    row["bars"] = _bars(
        attendance.attendance_date,
        before_figures,
        figures,
        (state["start_at"], state["end_at"]),
        assumed,
    )
    row["figs"]["after"] = figures
    row["grip"] = _grip(found, figures, row["bars"], attendance.attendance_date)
    if figures["conflicts"] or figures["open"]:
        row["reason"] = _("The Day Would Still Be In Conflict")
        return row
    status, note = judge(
        options,
        case,
        figures["worked"],
        figures["first_in"],
        figures["last_out"],
        state["need"],
    )
    row["status"], row["status_label"] = status, STATUS_LABELS.get(status, "")
    if note:
        row["warnings"].append(note)
    if figures["worked"] > LONG_DAY:
        row["warnings"].append(_("More Than 16 Hours Worked"))
    if not figures["worked"]:
        row["warnings"].append(_("No Hours Worked"))
    row["need"] = state["need"]
    row["count"] = _count(
        row["status"], figures["worked"], state["need"], bool(assumed)
    )
    row["ok"] = True
    return row


def _validate(attendance):
    """Validate a day and lock it from the devices, the way the Validate action does it."""
    from attendance.methods.utils import format_time

    found = Attendance.objects.get(pk=attendance.pk)
    found.attendance_validated = True
    found.punch_locked = True
    if (
        not found.attendance_worked_hour or found.attendance_worked_hour == "00:00"
    ):  # the hours account reads this
        seconds = found.get_at_work_from_activities()
        if seconds > 0:
            found.attendance_worked_hour = format_time(seconds)
    found.save()


def _count(status, worked, need, waits):
    """How the day will show in the day-wise summary: (kind, code); a day with an assumed time waits for review first."""
    if waits:
        return "keep", ""
    if status:
        return (
            status,
            {
                "full_present": "P",
                "half_present": "HD",
                "half_absent": "HA",
                "absent": "A",
            }[status],
        )
    if not need or worked >= need:
        return "full_present", "P"
    return ("half_absent", "HA") if worked >= need / 2 else ("absent", "A")


def _grip(found, figures, bars, day):
    """What the review needs to let the ends of every green span be dragged: their times, the window and the first and last places."""
    rows = [r for r in found if len(r) == 2]
    times = [r[1] for r in rows]
    front, back = figures["first_in"], figures["last_out"]
    if (
        not bars
        or not times
        or front is None
        or back is None
        or times[0] != front
        or times[-1] != back
        or len(times) < 2
    ):
        return None
    after = bars["after"]
    spans = after["spans"]
    alternate = len(rows) == 2 * len(spans) and all(
        r[0] == (PunchLog.IN if k % 2 == 0 else PunchLog.OUT)
        for k, r in enumerate(rows)
    )
    if (
        not spans
        or not alternate
        or any(
            (a, b) != (times[2 * k], times[2 * k + 1])
            for k, (a, b) in enumerate(figures["spans"])
        )
    ):
        return None
    nxt = next((t for t in times if t > front), back)
    prev = next((t for t in reversed(times) if t < back), front)
    return {
        "base": datetime.combine(day, time.min).strftime(FORMAT),
        "low": bars["low"],
        "width": bars["width"],
        "front": front.strftime(FORMAT),
        "back": back.strftime(FORMAT),
        "front_max": nxt.strftime(FORMAT),
        "back_min": prev.strftime(FORMAT),
        "front_at": spans[0]["l"],
        "back_at": round(spans[-1]["l"] + spans[-1]["w"], 2),
        "edges": json.dumps([t.strftime(FORMAT) for t in times]),
    }


class DecidedMeanwhile(Exception):
    """Somebody decided on the day after the run read it."""


def _hold(employee):
    """Lock the employee until the transaction ends, before the attendance, in the order pairing does."""
    list(
        type(employee)
        ._base_manager.select_for_update()
        .filter(pk=employee.pk)
        .order_by("pk")
        .values_list("pk")
    )


def _decided(employee, day):
    """What was decided on a day, to tell whether somebody decided again since."""
    found = (
        Attendance._base_manager.filter(employee_id=employee, attendance_date=day)
        .values_list(
            "attendance_validated",
            "attendance_overtime_approve",
            "punch_locked",
            "is_validate_request",
            "attendance_worked_hour",
        )
        .first()
    )
    return list(found) if found else None


def apply_row(request, attendance, row, options, token):
    """Carry out a planned row: the punch edits and pairing, review hold for assumed times, validation of a day waiting for it, and the summary status."""
    from attendance.methods.punch_pairing import pair_employee
    from attendance.views.views import _apply_punch_batch

    employee, day = attendance.employee_id, attendance.attendance_date
    was_locked = bool(attendance.punch_locked)
    with transaction.atomic():
        _hold(employee)
        now = (
            Attendance._base_manager.select_for_update()
            .filter(pk=attendance.pk)
            .order_by("pk")
            .first()
        )
        if now is None or any(
            getattr(now, name) != getattr(attendance, name)
            for name in (
                "attendance_validated",
                "attendance_overtime_approve",
                "punch_locked",
                "is_validate_request",
            )
        ):
            raise DecidedMeanwhile
        decisions.regularise(request.user, employee)
        of_run = PunchChange.objects.filter(employee_id=employee, batch=token)
        earlier = set(of_run.values_list("pk", flat=True))
        if row["ops"]:
            _apply_punch_batch(
                request,
                employee,
                row["ops"],
                trusted=True,
                batch=token,
                reopen={day},
            )
            start = timezone.make_aware(
                datetime.combine(day - timedelta(days=1), time.min)
            )
            pair_employee(
                employee,
                since=start,
                attendance=True,
                override={day} if was_locked else (),
            )  # a locked day is paired again only on purpose
        settled = Attendance.objects.filter(employee_id=employee, attendance_date=day)
        if row[
            "assumed"
        ]:  # a time nobody punched is looked at before the day is validated
            settled.update(attendance_validated=False)
        if row["validate"]:
            _validate(attendance)
        settled.update(
            punch_locked=True
        )  # a resolved day is kept from the devices, only a request or an edit changes it again
        previous = None
        if row["status"]:
            was = AttendanceConflictResolution._base_manager.filter(
                employee_id=employee, date=day
            ).first()
            previous = [was.resolution, was.conflict_type] if was else None
            AttendanceConflictResolution._base_manager.update_or_create(
                employee_id=employee,
                date=day,
                defaults={"resolution": row["status"], "conflict_type": "bulk_resolve"},
            )
        changes = [
            pk for pk in of_run.values_list("pk", flat=True) if pk not in earlier
        ]
        after = _decided(employee, day)
    return {
        "employee": employee.pk,
        "day": day.isoformat(),
        "changes": changes,
        "status": row["status"],
        "previous": previous,
        "assumed": bool(row["assumed"]),
        "locked": was_locked,
        "after": after,
        "validated": bool(
            row["validate"] and not row["ops"]
        ),  # only validated, its punches untouched
        "waited": bool(row["validate"] and row["ops"]),  # its times were set first
    }


def run(
    request, attendances, chosen, prints, options, token=None, progress=None, edits=None
):
    """
    Apply the chosen rows, each in its own transaction. ``prints`` maps an attendance id to the fingerprint its preview
    was made from. With a ``token`` the run already exists and ``progress(done, skipped, processed)`` is told after each
    row. Returns (token, done, skipped) where skipped lists (employee, day, reason).
    """
    from attendance.views.views import LockedDay

    fresh = token is None
    token = token or uuid.uuid4().hex
    done, skipped, kept, seen = [], [], [], 0
    for attendance in attendances:
        if attendance.pk not in chosen:
            continue
        seen += 1
        who, day = attendance.employee_id, attendance.attendance_date
        row = plan(attendance, options, edit=(edits or {}).get(attendance.pk))
        if row["fp"] != prints.get(attendance.pk):
            skipped.append((who, day, _("The Punches Changed Since The Preview")))
        elif not row["ok"]:
            skipped.append((who, day, row["reason"] or _("Nothing To Do")))
        elif any(op["op"] == "delete" for op in row["ops"]) and not holds_permission_on(
            request.user, "attendance.delete_punchlog", who
        ):
            skipped.append((who, day, _("You May Not Remove Punches")))
        else:
            try:
                kept.append(apply_row(request, attendance, row, options, token))
                done.append((who, day, bool(row["assumed"])))
            except DecidedMeanwhile:
                skipped.append((who, day, _("Somebody Decided On It Meanwhile")))
            except LockedDay:
                skipped.append((who, day, _("The Day Beside It Is Approved")))
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "Bulk resolve failed for attendance %s", attendance.pk
                )
                skipped.append((who, day, _("Something Went Wrong")))
        if progress:
            progress(kept, skipped, seen)
    if fresh and kept:
        PunchBulkRun.objects.create(token=token, options=options.carry(), rows=kept)
    return token, done, skipped


# the work of a big run goes on in a thread so the dialog can show its progress; tests turn this off to run inline
BACKGROUND = True


def _skipped_json(skipped):
    return [
        [str(who) if who else "", day.isoformat() if day else "", str(why)]
        for who, day, why in skipped
    ]


def _work(token, user_pk, ids, chosen, prints, options, edits=None):
    """The body of a run: apply the rows and keep the run's row up to date so the dialog can poll it."""
    from types import SimpleNamespace

    from django.contrib.auth import get_user_model
    from django.db import close_old_connections

    runs = PunchBulkRun.objects.filter(token=token)
    try:
        actor = SimpleNamespace(user=get_user_model().objects.get(pk=user_pk))
        attendances = list(
            Attendance.objects.filter(pk__in=ids)
            .select_related("employee_id")
            .order_by("attendance_date", "pk")
        )
        warm(attendances)
        runs.update(state="running")

        def progress(kept, skipped, seen):
            runs.update(rows=kept, skipped=_skipped_json(skipped), processed=seen)

        run(
            actor,
            attendances,
            chosen,
            prints,
            options,
            token=token,
            progress=progress,
            edits=edits,
        )
        runs.update(state="done")
    except Exception:
        import logging

        logging.getLogger(__name__).exception("Bulk resolve run %s failed", token)
        runs.update(state="failed")
    finally:
        if BACKGROUND:
            close_old_connections()


def start(user, ids, chosen, prints, options, edits=None):
    """Begin a run on the chosen rows and return its token; poll the run's row for how far it has got."""
    token = uuid.uuid4().hex
    PunchBulkRun.objects.create(
        token=token,
        options=options.carry(),
        state="running",
        total=len(chosen),
        created_by=user,
    )
    args = (
        token,
        user.pk,
        list(ids),
        set(chosen),
        dict(prints),
        options,
        dict(edits or {}),
    )
    if BACKGROUND:
        # with the companies of this request, which decide what a role allows
        threading.Thread(
            target=contextvars.copy_context().run, args=(_work, *args), daemon=True
        ).start()
    else:
        _work(*args)
    return token


def run_of(user, token):
    """A run of ``user`` by its token, or None; a superuser may look at every run."""
    runs = PunchBulkRun.objects.filter(token=token)
    return (runs if user.is_superuser else runs.filter(created_by=user)).first()


def undo(request, token):
    """Put a run back: its punch edits reversed, the summary statuses restored. Returns (restored, skipped)."""
    from attendance.methods.punch_pairing import pair_employee
    from attendance.views.punch_fix import can_review
    from employee.models import Employee

    run_row = run_of(request.user, token)
    # marked first, so that two clicks do not both put it back
    if (
        run_row is None
        or run_row.state == "running"
        or not PunchBulkRun.objects.filter(pk=run_row.pk, undone=False).update(
            undone=True
        )
    ):
        return 0, [(None, None, _("This Run Was Already Undone Or Is Gone"))]
    restored, skipped = 0, []
    for item in run_row.rows:
        employee = Employee.objects.filter(pk=item["employee"]).first()
        day = datetime.strptime(item["day"], "%Y-%m-%d").date()
        if employee is None:
            continue
        if not can_review(request.user, employee):
            skipped.append((employee, day, _("Not Your Team")))
            continue
        with transaction.atomic():
            _hold(employee)
            list(
                Attendance._base_manager.select_for_update()
                .filter(employee_id=employee, attendance_date=day)
                .order_by("pk")
                .values_list("pk")
            )
            if (
                PunchChange.objects.filter(
                    employee_id=employee, created_at__gt=run_row.created_at
                )
                .exclude(batch=token)
                .exists()
            ):
                skipped.append((employee, day, _("Edited Again Since The Run")))
                continue
            if item.get("after") != _decided(employee, day):
                skipped.append((employee, day, _("Decided Again Since The Run")))
                continue
            # the changes of this day only: another day of the run may have been decided on since
            changes = PunchChange.objects.filter(
                employee_id=employee, batch=token, pk__in=item.get("changes", [])
            ).order_by("-id")
            for change in changes:
                punch = (
                    PunchLog.with_archived.filter(pk=change.punch_id).first()
                    if change.punch_id
                    else None
                )
                if punch is None:
                    continue
                if change.kind == PunchChange.ADDED:
                    punch.archive(request.user)
                elif change.kind == PunchChange.REMOVED:
                    punch.restore()
                elif change.old_time is not None:
                    punch.punch_code, punch.punch_time = (
                        change.old_code,
                        change.old_time,
                    )
                    punch.save()
            if item.get("status"):
                if item.get("previous"):
                    AttendanceConflictResolution._base_manager.update_or_create(
                        employee_id=employee,
                        date=day,
                        defaults={
                            "resolution": item["previous"][0],
                            "conflict_type": item["previous"][1],
                        },
                    )
                else:
                    AttendanceConflictResolution._base_manager.filter(
                        employee_id=employee, date=day
                    ).delete()
            Attendance.objects.filter(employee_id=employee, attendance_date=day).update(
                punch_locked=False
            )  # the run locked it; the pairing below needs it open
            if not item.get(
                "validated"
            ):  # a day only validated has no punches to put back, and pairing would validate it again
                pair_employee(
                    employee,
                    since=timezone.make_aware(
                        datetime.combine(day - timedelta(days=1), time.min)
                    ),
                    attendance=True,
                )
            if item.get("validated") or item.get(
                "waited"
            ):  # it was waiting for validation before the run
                Attendance.objects.filter(
                    employee_id=employee, attendance_date=day
                ).update(attendance_validated=False)
            if item.get("locked"):  # the day was locked before the run
                Attendance.objects.filter(
                    employee_id=employee, attendance_date=day
                ).update(punch_locked=True)
        restored += 1
    return restored, skipped
