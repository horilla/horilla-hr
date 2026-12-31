"""
The attendance day of a punch, from the shift windows of the roster around it.

Each shift owns the stretch of time from the middle of the gap before it to the middle of the gap after it, so a
punch goes to the shift it is closest to. Windows touch and never overlap. A day with no shift (a week off, a
holiday, or a working day with no times) has no window of its own: its punches keep their calendar date.
"""

from bisect import bisect_right
from datetime import datetime, timedelta

from django.utils import timezone

# A window reaches at most this far past the end of its shift, or before its start; a longer gap (a week off,
# a holiday) leaves the middle to the calendar days.
REACH = timedelta(hours=12)
# Days resolved on either side of a punch: a shift's window spans at most a day and a half either way.
MARGIN = 3


def local_naive(moment):
    """A punch time as the wall clock reads it, which is how shift times are written."""
    if timezone.is_aware(moment):
        moment = timezone.localtime(moment)
    return moment.replace(tzinfo=None)


def shift_spans(roster, employee_id, days):
    """
    The shifts the roster gives an employee on these dates.

    Returns:
        list of (attendance date, start, end) as naive datetimes, in date order. A night shift ends the next day.
    """
    spans = []
    for day in days:
        resolved = roster.day(employee_id, day)
        if (
            not (resolved.is_working and resolved.start and resolved.end)
            or resolved.start == resolved.end
        ):
            continue
        end_day = day + timedelta(days=1) if resolved.end < resolved.start else day
        spans.append(
            (
                day,
                datetime.combine(day, resolved.start),
                datetime.combine(end_day, resolved.end),
            )
        )
    return spans


def windows_from_spans(spans):
    """
    Cut the time between shifts.

    Two shifts with a gap of up to a day split it in the middle; a shorter or negative gap splits at the start of the
    later shift; a longer gap gives each shift at most REACH and leaves the rest to the calendar days.

    Returns:
        list of (first moment, moment after the last, attendance date), sorted and non-overlapping.
    """
    count = len(spans)
    lows = [start - REACH for _day, start, _end in spans]
    highs = [end + REACH for _day, _start, end in spans]
    for i in range(count - 1):
        end, start = spans[i][2], spans[i + 1][1]
        gap = start - end
        if gap <= timedelta(0):
            highs[i] = lows[i + 1] = start
        elif gap <= 2 * REACH:
            highs[i] = lows[i + 1] = end + gap / 2
        else:
            highs[i], lows[i + 1] = end + REACH, start - REACH
    windows, floor = [], None
    for (day, _start, _end), low, high in zip(spans, lows, highs):
        low = max(low, floor) if floor else low
        if high > low:
            windows.append((low, high, day))
            floor = high
    return windows


class DayIndex:
    """Finds the attendance day of the punches of one employee; the roster must cover them by MARGIN days."""

    def __init__(self, roster, employee_id, moments):
        """``moments`` are the punch times as naive wall-clock datetimes."""
        days = sorted(
            {
                moment.date() + timedelta(days=k)
                for moment in moments
                for k in range(-MARGIN, MARGIN + 1)
            }
        )
        self.windows = windows_from_spans(shift_spans(roster, employee_id, days))
        self._lows = [window[0] for window in self.windows]

    def locate(self, moment):
        """
        Returns:
            (group key, attendance date). The key tells punches of one window from the others; a punch outside every
            window is a group of its calendar day.
        """
        i = bisect_right(self._lows, moment) - 1
        if i >= 0 and moment < self.windows[i][1]:
            return ("shift", i), self.windows[i][2]
        return ("day", moment.date()), moment.date()

    def key_for_day(self, day, moment):
        """The group of attendance day ``day`` (the one of its windows nearest ``moment``, else the calendar day)."""
        best = None
        for i, (low, high, window_day) in enumerate(self.windows):
            if window_day == day:
                gap = (
                    0
                    if low <= moment < high
                    else min(
                        abs((moment - low).total_seconds()),
                        abs((moment - high).total_seconds()),
                    )
                )
                if best is None or gap < best[0]:
                    best = (gap, i)
        return ("shift", best[1]) if best else ("day", day)

    def group_end(self, key):
        """When the group of a punch closes: the end of its window, or for a day without one, the next window or midnight."""
        kind, value = key
        if kind == "shift":
            return self.windows[value][1]
        start = datetime.combine(value, datetime.min.time())
        end = start + timedelta(days=1)
        i = bisect_right(self._lows, start)
        return min(end, self._lows[i]) if i < len(self._lows) else end

    def cuts(self, first, last):
        """
        The moments between ``first`` and ``last`` where one group of punches ends and the next begins: the edges
        of the windows, and midnight wherever no window holds it.
        """
        points = {
            edge
            for low, high, _day in self.windows
            for edge in (low, high)
            if first <= edge <= last
        }
        midnight = datetime.combine(
            first.date() + timedelta(days=1), datetime.min.time()
        )
        while midnight <= last:
            if self.locate(midnight)[0][0] == "day":
                points.add(midnight)
            midnight += timedelta(days=1)
        return sorted(points)


def span_of(moments):
    """The first and last dates a roster has to load to cover these punch times."""
    first, last = min(moments).date(), max(moments).date()
    return first - timedelta(days=MARGIN), last + timedelta(days=MARGIN)


def window_cuts(employee, moments):
    """The group boundaries around these punch times (aware or naive), a day either side, for the Resolve preview."""
    from base.methods import resolve_days

    moments = [local_naive(moment) for moment in moments]
    roster = resolve_days([employee], *span_of(moments))
    index = DayIndex(roster, employee.pk, moments)
    return index.cuts(
        min(moments) - timedelta(days=1), max(moments) + timedelta(days=1)
    )


def window_layout(employee, moments):
    """
    The group boundaries around these punch times, and what each stretch between them is: the attendance day it
    belongs to and the shift in force on that day. The editor draws the stretches as shift bands and list headers.

    Returns:
        (cuts, groups): ``groups`` has one dict per stretch (one more than ``cuts``) with day, shift, start, end,
        night, kind ("working", "week_off", "holiday"...) and whether it is a shift window.
    """
    from base.methods import resolve_days

    moments = [local_naive(moment) for moment in moments]
    roster = resolve_days([employee], *span_of(moments))
    index = DayIndex(roster, employee.pk, moments)
    cuts = index.cuts(
        min(moments) - timedelta(days=1), max(moments) + timedelta(days=1)
    )
    probes = [cuts[0] - timedelta(seconds=1) if cuts else min(moments)] + [
        cut + timedelta(seconds=1) for cut in cuts
    ]
    groups = []
    for probe in probes:
        key, day = index.locate(probe)
        resolved = roster.day(employee.pk, day)
        working = resolved.kind == "working"
        groups.append(
            {
                "day": day.isoformat(),
                "shift": (
                    getattr(resolved.shift, "employee_shift", "") if working else ""
                ),
                "start": (
                    resolved.start.strftime("%H:%M")
                    if working and resolved.start
                    else ""
                ),
                "end": (
                    resolved.end.strftime("%H:%M") if working and resolved.end else ""
                ),
                "night": bool(resolved.is_night),
                "min_hours": (resolved.min_hours or "") if working else "",
                "kind": resolved.kind,
                "holiday": resolved.holiday_name or "",
                "window": key[0] == "shift",
            }
        )
    return cuts, groups


def window_anchors(employee, picks):
    """For (punch time, assigned day) pairs: a moment inside the window of that day, so the editor groups the punch there."""
    from base.methods import resolve_days

    moments = [local_naive(moment) for moment, _day in picks]
    index = DayIndex(resolve_days([employee], *span_of(moments)), employee.pk, moments)
    anchors = []
    for moment, day in zip(moments, (day for _moment, day in picks)):
        key = index.key_for_day(day, moment)
        anchors.append(
            index.windows[key[1]][0] + timedelta(seconds=1)
            if key[0] == "shift"
            else datetime.combine(day, datetime.min.time())
        )
    return anchors


def group_end(employee, moment):
    """When the window holding this punch time (aware or naive) closes, as a naive wall-clock datetime."""
    from base.methods import resolve_days

    moment = local_naive(moment)
    index = DayIndex(
        resolve_days([employee], *span_of([moment])), employee.pk, [moment]
    )
    return index.group_end(index.locate(moment)[0])


def attendance_day(employee, moment, roster=None):
    """
    The attendance date of one punch.

    Parameters:
        employee: the Employee.
        moment: the punch time, aware or naive wall-clock.
        roster: a ResolvedRoster covering the punch by MARGIN days; loaded for this punch when omitted.
    """
    from base.methods import resolve_days

    moment = local_naive(moment)
    if roster is None:
        roster = resolve_days([employee], *span_of([moment]))
    return DayIndex(roster, getattr(employee, "pk", employee), [moment]).locate(moment)[
        1
    ]


def current_attendance_day(employee, now=None):
    """The attendance date of the shift window that holds now (the calendar date when there is none or it cannot be worked out)."""
    now = now or timezone.localtime()
    try:
        return attendance_day(employee, now)
    except Exception:  # the roster must never keep the clock from showing
        return local_naive(now).date()


__all__ = [
    "DayIndex",
    "attendance_day",
    "current_attendance_day",
    "local_naive",
    "span_of",
    "group_end",
    "window_cuts",
    "window_layout",
    "window_anchors",
    "windows_from_spans",
    "shift_spans",
]
