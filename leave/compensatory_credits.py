"""Per-approval expiry for compensatory leave.

AvailableLeave stays the source of the total. Only dated awards have a credit.
All writes take place with the corresponding balance row locked first.
"""

from datetime import timedelta

from django.apps import apps
from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.translation import gettext_noop


def tracked(leave_type):
    return getattr(leave_type, "is_compensatory_leave", False) and apps.is_installed(
        "attendance"
    )


def award(claim, balance):
    days = settings.HORILLA_COMP_OFF_EXPIRY_DAYS
    kind = claim.leave_type_id
    if not days or not kind.limit_leave or kind.reset or not tracked(kind):
        return
    from leave.models import CompensatoryCredit

    CompensatoryCredit.objects.create(
        claim=claim,
        balance=balance,
        expires_on=timezone.localdate() + timedelta(days=days),
        remaining=claim.requested_days,
    )


def cutoff(end_date):
    """A late decision cannot spend a credit that has already expired."""
    from leave.forecast import as_date

    today = timezone.localdate()
    return max(today, as_date(end_date) or today)


def unavailable(balance, end_date):
    """Dated days still in the total, but unusable for the requested dates."""
    if not tracked(balance.leave_type_id) or not balance.pk:
        return 0
    from leave.models import CompensatoryCredit

    due = CompensatoryCredit.objects.filter(
        balance=balance, expires_on__lte=cutoff(end_date), remaining__gt=0
    )
    return due.aggregate(days=Sum("remaining"))["days"] or 0


def consume(request, balance):
    """Spend eligible credits by expiry before using undated available days."""
    left = request.approved_available_days or 0
    if not left or not tracked(balance.leave_type_id):
        return
    from leave.models import CompensatoryCredit, CompensatoryDebit

    credits = CompensatoryCredit.objects.filter(
        balance=balance,
        remaining__gt=0,
        expires_on__gt=cutoff(request.end_date or request.start_date),
    ).order_by("expires_on", "pk")
    for credit in credits:
        days = min(left, credit.remaining)
        CompensatoryDebit.objects.create(credit=credit, request=request, days=days)
        credit.remaining -= days
        credit.save(update_fields=["remaining"])
        left -= days
        if left <= 0:
            break


def refundable(request, end_date=None, *, restore=False):
    """Preview an edit or undo a charge, without bringing back expired days."""
    days = request.approved_available_days or 0
    if not days or not tracked(request.leave_type_id) or not request.pk:
        return days
    from leave.models import CompensatoryDebit

    through = cutoff(end_date)
    debits = CompensatoryDebit.objects.filter(request=request).select_related("credit")
    for debit in debits:
        if debit.credit.expires_on <= through:
            days -= debit.days
        elif restore:
            debit.credit.remaining += debit.days
            debit.credit.save(update_fields=["remaining"])
    if restore:
        debits.delete()
    return max(0, days)


def revoke(claim, balance, days):
    """Return the amount still in the total, or None for an award in use."""
    from leave.models import CompensatoryCredit

    credit = CompensatoryCredit.objects.filter(claim=claim, balance=balance).first()
    if credit is None:
        return days
    if credit.compensatorydebit_set.exists():
        return None
    days = credit.remaining
    credit.remaining = 0
    credit.save(update_fields=["remaining"])
    return days


def expire_due(today):
    """Catch up missed runs. Recheck after locking so a retry deducts nothing."""
    if not apps.is_installed("attendance"):
        return
    from leave.models import AvailableLeave, CompensatoryCredit

    due = CompensatoryCredit.objects.filter(expires_on__lte=today, remaining__gt=0)
    for pk in due.values_list("balance_id", flat=True).distinct():
        with transaction.atomic():
            balance = (
                AvailableLeave._base_manager.select_for_update().filter(pk=pk).first()
            )
            if balance is None:
                continue
            credits = due.filter(balance=balance)
            days = credits.aggregate(days=Sum("remaining"))["days"]
            if days:
                credits.update(remaining=0)
                balance.available_days = max(0, balance.available_days - days)
                balance._change_reason = gettext_noop("Compensatory leave expired")
                balance.save()
