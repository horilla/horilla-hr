"""Bounds for date ranges that arrive in a request.

A report, calendar or roster loops day by day over the range a client sends.
Without a bound, ``from_date=0001-01-01`` is millions of iterations in one
request. Every endpoint that takes a free range goes through here.
"""

from datetime import date, timedelta

from horilla.upload_limits import limit

# A year and a day: a full year view, nothing wider.
MAX_RANGE_DAYS = 366


def range_too_wide(from_date, to_date, max_days=MAX_RANGE_DAYS):
    """True when both ends are set and the span is wider than ``max_days``."""
    if from_date is None or to_date is None:
        return False
    return (to_date - from_date).days > max_days


def clamp_date_range(from_date, to_date, max_days=MAX_RANGE_DAYS):
    """The most recent ``max_days`` of the range, for a view that must answer.

    The end is kept and the start is moved up, so "from long ago to today"
    still shows the latest stretch. Ends that are unset, or a reversed range,
    pass through for the caller to deal with.
    """
    if from_date is None or to_date is None or to_date < from_date:
        return from_date, to_date
    if range_too_wide(from_date, to_date, max_days):
        try:
            from_date = to_date - timedelta(days=max_days)
        except OverflowError:
            pass
    return from_date, to_date


def chart_period(from_date, to_date):
    """The period of a dashboard chart, which has a bucket for every month or day.

    At most HORILLA_MAX_PERIOD_DAYS (ten years), and an end that still has a
    next month, because the calendar of Python stops with the year 9999.
    """
    to_date = min(to_date, date(9999, 11, 30))
    return clamp_date_range(
        from_date, to_date, max_days=limit("HORILLA_MAX_PERIOD_DAYS")
    )
