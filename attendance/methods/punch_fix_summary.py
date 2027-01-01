"""The worked time, break and conflicts a day's punches add up to, before or after a request's changes."""

from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from attendance.models import PunchLog

FORMAT = "%Y-%m-%dT%H:%M:%S"


def _local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def day_punches(employee, day):
    """
    The punches of one attendance day, as the timeline editor shows them: the ones its activity was paired from
    (its shift window), else the ones of the calendar day, with the other half of any pair that crosses midnight.
    A check in left open on an earlier day is not part of it: that day has its own conflict.
    """
    from attendance.methods.legacy_punches import adopt_legacy_activities

    adopt_legacy_activities(
        [employee]
    )  # a day recorded before punches were kept shows its punches
    start = timezone.make_aware(datetime.combine(day, time.min))
    of_day = PunchLog.objects.filter(
        employee_id=employee,
        punch_time__gte=start,
        punch_time__lt=start + timedelta(days=1),
    )
    linked = PunchLog.objects.filter(
        employee_id=employee, activity__attendance_date=day
    )
    if (
        linked.exists()
    ):  # a punch no day has claimed yet still belongs to the day it was made on
        of_day = PunchLog.objects.filter(
            Q(pk__in=linked.values("pk"))
            | Q(pk__in=of_day.filter(activity__isnull=True).values("pk"))
        )
    mates = {a for a in of_day.values_list("activity_id", flat=True) if a}
    return (
        PunchLog.objects.filter(
            Q(pk__in=of_day.values("pk"))
            | Q(employee_id=employee, activity_id__in=mates)
        )
        .distinct()
        .order_by("punch_time", "id")
    )


def punches_with(employee, day, ops=None):
    """The day's punches as (code, naive local time), with the edits (add, update, delete, assign) applied."""
    rows = {
        p.pk: [p.punch_code, _local(p.punch_time)] for p in day_punches(employee, day)
    }
    extra = []
    for op in ops or []:
        kind, pk = op.get("op"), op.get("id")
        if kind == "add":
            extra.append([op["code"], datetime.strptime(op["time"], FORMAT)])
        elif kind == "update" and pk in rows:
            rows[pk] = [op["code"], datetime.strptime(op["time"], FORMAT)]
        elif kind == "assign" and op.get("day") == day.isoformat():
            handed = PunchLog.objects.filter(employee_id=employee, pk=pk).first()
            if handed is not None:  # a punch of a day beside it comes to this day
                rows[pk] = [handed.punch_code, _local(handed.punch_time)]
        elif kind in ("delete", "assign"):
            rows.pop(pk, None)
    return sorted(list(rows.values()) + extra, key=lambda r: r[1])


def totals(found, day):
    """Pairs the punches in order; a check in followed by a check in, or a lone check out, is a conflict."""
    pairs, bad, waiting, stray = [], 0, None, []
    for row in found:
        if row[0] == PunchLog.IN:
            if waiting is not None:
                bad += 1
                stray.append(waiting[1])
            waiting = row
        elif waiting is not None:
            pairs.append((waiting[1], row[1]))
            waiting = None
        else:
            bad += 1
            stray.append(row[1])
    worked = sum((b - a for a, b in pairs), timedelta())
    away = sum(
        (
            pairs[i][0] - pairs[i - 1][1]
            for i in range(1, len(pairs))
            if pairs[i][0] > pairs[i - 1][1]
        ),
        timedelta(),
    )
    return {
        "first_in": min(
            (r[1] for r in found if r[0] == PunchLog.IN and len(r) == 2), default=None
        ),
        "last_out": pairs[-1][1] if pairs else None,
        "worked": worked,
        "away": away,
        "pairs": len(pairs),
        "spans": pairs,
        "opens": [waiting[1]] if waiting is not None else [],
        "conflicts": bad,
        "stray": stray,
        "open": waiting is not None,
    }


def canvas(employee, day):
    """The day for the detail dialog's read-only timeline: pairs, open check ins and the shift, as plain text times."""
    out = totals(punches_with(employee, day), day)
    name, start, end, _minimum = shift_of(employee, day)
    stamp = lambda m: m.strftime(FORMAT)  # noqa: E731
    shift = None
    if start and end:
        a, b = datetime.combine(day, start), datetime.combine(day, end)
        shift = {
            "start": stamp(a),
            "end": stamp(b + timedelta(days=1) if b <= a else b),
            "name": f"{name} {start:%H:%M}-{end:%H:%M}",
        }
    if not out["spans"] and not out["opens"] and not shift:
        return None
    return {
        "pairs": [[stamp(x), stamp(y)] for x, y in out["spans"]],
        "opens": [stamp(m) for m in out["opens"]],
        "shift": shift,
        "conflicts": out["conflicts"],
    }


def shift_from(resolved):
    """(shift name, start, end, minimum hours) of a resolved day; blanks when it is not a working day."""
    if resolved.kind != "working" or not resolved.start or not resolved.end:
        return "", None, None, ""
    return (
        getattr(resolved.shift, "employee_shift", ""),
        resolved.start,
        resolved.end,
        resolved.min_hours or "",
    )


def shift_of(employee, day):
    """(shift name, start, end, minimum hours) in force on the day; blanks when it is not a working day."""
    try:
        from base.methods import resolve_days

        return shift_from(resolve_days([employee], day, day).day(employee.pk, day))
    except Exception:
        return "", None, None, ""


def required_hours(minimum, start, end, day):
    """What a day asks of the employee: the minimum hours, or the whole shift when it has none (zero without either)."""
    need = timedelta()
    try:
        hours, minutes = (int(x) for x in (minimum or "0:0").split(":")[:2])
        need = timedelta(hours=hours, minutes=minutes)
    except ValueError:
        pass
    if not need and start and end:
        need = datetime.combine(day, end) - datetime.combine(day, start)
        if need <= timedelta():
            need += timedelta(days=1)
    return need


def day_cell(out, minimum, day):
    """The code the day-wise summary draws for a day with these figures: P, HD, SH or A (a day with no punch at all is absent)."""
    from attendance.methods.utils import strtime_seconds
    from attendance.models import GraceTime
    from attendance.views.summary import day_type

    if not (out["pairs"] or out["open"] or out["conflicts"]):
        return "A"
    grace = GraceTime.objects.filter(is_default=True, is_active=True).first()
    required = strtime_seconds(minimum) if minimum else 0
    closed = (
        not out["open"] or day == timezone.localdate()
    )  # today with the check in still open is a day in progress
    kind = day_type(
        int(out["worked"].total_seconds()),
        required,
        (grace.allowed_time_in_secs or 0) if grace else 0,
        closed,
    )
    return {"full": "P", "half": "HD", "short": "SH", "mo": "A"}[kind]


def summarize(employee, day, ops=None):
    """The figures the Fix Requests list and the approval check use."""
    out = totals(punches_with(employee, day, ops), day)
    name, start, end, minimum = shift_of(employee, day)
    out["cell"] = day_cell(out, minimum, day)
    need = required_hours(minimum, start, end, day)  # pending is what is left of it
    out.update(
        shift=name,
        start=start,
        end=end,
        minimum=minimum,
        pending=max(timedelta(), need - out["worked"]) if need else None,
        overtime=max(timedelta(), out["worked"] - need) if need else None,
    )
    return out


def hms(delta):
    if delta is None:
        return "-"
    seconds = int(delta.total_seconds())
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
