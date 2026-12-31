"""The worked time, break and conflicts a day's punches add up to, before or after a request's changes."""

from datetime import datetime, time, timedelta

from django.utils import timezone

from attendance.models import PunchLog

FORMAT = "%Y-%m-%dT%H:%M:%S"


def _local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def punches_with(employee, day, ops=None, carried=True):
    """The day's punches as (code, naive local time), with the edits (add, update, delete, assign) applied; ``carried=False`` leaves out a check in left open the day before."""
    start = datetime.combine(day, time.min)
    stop = start + timedelta(days=1)
    lo, hi = (timezone.make_aware(m) for m in (start, stop))
    rows = {
        p.pk: [p.punch_code, _local(p.punch_time)]
        for p in PunchLog.objects.filter(
            employee_id=employee, punch_time__gte=lo, punch_time__lt=hi
        )
    }
    extra = []
    for op in ops or []:
        kind, pk = op.get("op"), op.get("id")
        if kind == "add":
            extra.append([op["code"], datetime.strptime(op["time"], FORMAT)])
        elif kind == "update" and pk in rows:
            rows[pk] = [op["code"], datetime.strptime(op["time"], FORMAT)]
        elif kind in ("delete", "assign"):
            rows.pop(pk, None)
    found = sorted(list(rows.values()) + extra, key=lambda r: r[1])
    before = (
        PunchLog.objects.filter(employee_id=employee, punch_time__lt=lo)
        .order_by("-punch_time")
        .first()
    )
    if (
        carried and before is not None and before.punch_code == PunchLog.IN
    ):  # a check in left open from the day before
        found.insert(0, [PunchLog.IN, _local(before.punch_time), True])
    return found


def totals(found, day):
    """Pairs the punches in order; a check in followed by a check in, or a lone check out, is a conflict."""
    pairs, bad, waiting, stray = [], 0, None, []
    midnight = datetime.combine(day, time.min)
    for row in found:
        if row[0] == PunchLog.IN:
            if waiting is not None:
                bad += 1
                stray.append(waiting[1])
            waiting = row
        elif waiting is not None:
            pairs.append((max(waiting[1], midnight), row[1]))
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
        "opens": [max(waiting[1], midnight)] if waiting is not None else [],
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


def summarize(employee, day, ops=None):
    """The figures the Fix Requests list and the approval check use."""
    out = totals(punches_with(employee, day, ops), day)
    name, start, end, minimum = shift_of(employee, day)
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
