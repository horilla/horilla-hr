"""
What a device reports becomes attendance here, for every type of device.

A punch is saved when its time is possible: not in the future (a few minutes of
clock difference are fine), not from before the time up to which the device was
already read, and not older than BIOMETRIC_PUNCH_MAX_DAYS. A punch that is not
saved is written to the log with its device, user id and time.

A saved punch is a Punch Log row of its own; ``attendance.methods.punch_pairing``
makes the activity and the attendance of the day from them.
"""

import functools
import logging
import threading
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from attendance.methods.punch_pairing import pair_batch
from attendance.methods.shift_window import group_end, local_naive
from attendance.models import AttendanceActivity, PunchLog

logger = logging.getLogger(__name__)

# A device that was corrected, or summer time, can set a clock back.
READ_AGAIN = timedelta(days=1)
_reported: set = set()
_collected = threading.local()


def _report(device, user_id, when, reason):
    """Log a punch that is not saved, once: a device repeats its whole list."""
    key = (device.pk, str(user_id), str(when), reason)
    if key in _reported:
        return
    if len(_reported) > 10000:
        _reported.clear()
    _reported.add(key)
    logger.warning(
        "Punch not saved: device '%s', user id %r, time %s: %s",
        device.name,
        str(user_id)[:50],
        when,
        reason,
    )


def report_unknown_user(device, user_id, when):
    _report(device, user_id, when, "no employee is linked to this user id")


def report_unknown_code(device, user_id, when, code):
    _report(device, user_id, when, f"the punch code {code!r} is not known")


def latest_time():
    return timezone.now() + timedelta(minutes=settings.BIOMETRIC_PUNCH_FUTURE_MINUTES)


def read_until(device, zone=None):
    """
    The aware time up to which the device was read, or None. A mark in the
    future would hide every later punch, so it is set back to now.
    """
    if not device.last_fetch_date or not device.last_fetch_time:
        return None
    zone = zone or timezone.get_current_timezone()
    mark = timezone.make_aware(
        datetime.combine(device.last_fetch_date, device.last_fetch_time), zone
    )
    if mark > latest_time():
        mark = timezone.now().astimezone(zone)
        set_read_until(device, mark, zone)
    return mark


def set_read_until(device, when, zone=None):
    local = when.astimezone(zone or timezone.get_current_timezone())
    device.last_fetch_date = local.date()
    device.last_fetch_time = local.time()
    device.save(update_fields=["last_fetch_date", "last_fetch_time"])


def is_possible(device, user_id, when, since=None, any_age=False):
    """
    Whether a punch at ``when`` (aware) can be saved; logs it when not. ``any_age`` is
    for a fetch from a start date, where a person decided how old a punch may be.
    """
    if when > latest_time():
        reason = "the time is in the future"
    elif since is not None and when < since - READ_AGAIN:
        reason = "the device was already read up to a later time"
    elif not any_age and when < timezone.now() - timedelta(
        days=settings.BIOMETRIC_PUNCH_MAX_DAYS
    ):
        reason = "older than BIOMETRIC_PUNCH_MAX_DAYS"
    else:
        return True
    _report(device, user_id, when, reason)
    return False


def place_of(device):
    """Where the punches of a device are made."""
    return {"location": device.location or device.name or ""}


def keeps_device_punches(read):
    """
    Wraps a device fetch that hands its punches over one at a time: the employees that
    received new ones are paired once at the end, not after every punch.
    """

    @functools.wraps(read)
    def wrapper(*args, **kwargs):
        _collected.written = written = []
        try:
            return read(*args, **kwargs)
        finally:
            _collected.written = None
            if written:
                earliest = {}
                for punch in written:
                    earliest[punch.employee_id_id] = min(
                        punch.punch_time,
                        earliest.get(punch.employee_id_id, punch.punch_time),
                    )
                try:
                    pair_batch(earliest)
                except Exception:
                    logger.exception("Could not pair the device punches")

    return wrapper


def is_checked_in(employee, when):
    """
    Whether a punch of the employee at ``when`` is a check out, for a device that does
    not say it. The punch before it decides, because the punches of a fetch are paired
    only at its end. A second tap within a minute is the same punch again, and so is one
    that is read a second time. A check in whose shift window is over stays without its
    check out: the next punch starts a new day, as it does for pairing.
    """
    held = (
        PunchLog.with_archived.filter(employee_id=employee, punch_time=when)
        .order_by("pk")
        .first()
    )
    if held is not None:
        return held.punch_code == PunchLog.OUT
    last = (
        PunchLog.objects.entire()
        .filter(employee_id=employee, archived_at__isnull=True, punch_time__lt=when)
        .order_by("-punch_time", "-pk")
        .first()
    )
    if last is None:  # attendance from before there were punch logs
        activity = (
            AttendanceActivity.objects.entire()
            .filter(employee_id=employee, clock_out=None)
            .order_by("-attendance_date", "-pk")
            .first()
        )
        if activity is None:
            return False
        if not activity.clock_in_date or not activity.clock_in:
            return True
        since = datetime.combine(activity.clock_in_date, activity.clock_in)
        return local_naive(when) < group_end(employee, since)
    checked_in = last.punch_code == PunchLog.IN
    if when - last.punch_time <= timedelta(seconds=PunchLog.BOUNCE_SECONDS):
        return not checked_in
    return checked_in and local_naive(when) < group_end(employee, last.punch_time)


def save_punch(device, employee, when, check_in, record_id=""):
    """
    Keep one punch at ``when`` (aware); False when it failed. A punch already held, an
    archived one and a second tap within a minute are not written again.
    """
    code = PunchLog.IN if check_in else PunchLog.OUT
    try:
        written = PunchLog.record_batch(
            [(employee.pk, when, code, device, place_of(device), str(record_id or ""))]
        )
        collected = getattr(_collected, "written", None)
        if written and collected is not None:
            collected.extend(written)  # paired once, when the fetch ends
        elif written:
            pair_batch({employee.pk: written[0].punch_time})
    except Exception:
        logger.exception(
            "Punch not saved: device '%s', employee %s, time %s",
            device.name,
            employee.pk,
            when,
        )
        return False
    return True
