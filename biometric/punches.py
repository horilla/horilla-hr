"""
What a device reports becomes attendance here, for every type of device.

A punch is saved when its time is possible: not in the future (a few minutes of
clock difference are fine), not from before the time up to which the device was
already read, and not older than BIOMETRIC_PUNCH_MAX_DAYS. A punch that is not
saved is written to the log with its device, user id and time.
"""

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from attendance.methods.utils import Request
from attendance.views.clock_in_out import clock_in, clock_out

logger = logging.getLogger(__name__)

# A device that was corrected, or summer time, can set a clock back.
READ_AGAIN = timedelta(days=1)
_reported: set = set()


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


def is_possible(device, user_id, when, since=None):
    """Whether a punch at ``when`` (aware) can be saved; logs it when not."""
    if when > latest_time():
        reason = "the time is in the future"
    elif since is not None and when < since - READ_AGAIN:
        reason = "the device was already read up to a later time"
    elif when < timezone.now() - timedelta(days=settings.BIOMETRIC_PUNCH_MAX_DAYS):
        reason = "older than BIOMETRIC_PUNCH_MAX_DAYS"
    else:
        return True
    _report(device, user_id, when, reason)
    return False


def save_punch(device, employee, when, check_in):
    """Check the employee in or out at ``when`` (aware); False when it failed."""
    when = timezone.localtime(when)
    request = Request(
        user=employee.employee_user_id,
        date=when.date(),
        time=when.time(),
        datetime=when,
    )
    try:
        (clock_in if check_in else clock_out)(request)
    except Exception:
        logger.exception(
            "Punch not saved: device '%s', employee %s, time %s",
            device.name,
            employee.pk,
            when,
        )
        return False
    return True
