"""
When a payslip is closed, and what may still happen to it.

A payslip that is paid, or that belongs to an approved or paid batch, is the record of
what was approved or paid. It is not deleted, edited or made again, from whichever page.
``Payslip.delete()``, the bulk delete of its manager and ``save_payslip()`` ask here, so
a page that forgets to ask is refused as well.

It is opened again step by step: a paid payslip goes back to confirmed, a paid batch to
approved and from there to review.
"""

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _

from horilla.methods import is_choice

PAID = "paid"
# The only step back from "paid", as for a batch.
AFTER_PAID = "confirmed"


class PayslipClosed(ValidationError):
    """The payslip is paid or its batch is approved or paid."""

    def __str__(self):
        return " ".join(self.messages)


def closed_payslips():
    """The closed payslips, as a filter."""
    from payroll.models.payroll_batch import PayrollBatch

    return models.Q(status=PAID) | models.Q(
        payroll_batch__status__in=PayrollBatch.PAYSLIP_STATUS_LOCKED
    )


def why_closed(payslip):
    """The reason why ``payslip`` is not changed, or None for an open one."""
    if payslip.status_locked:
        return payslip.status_lock_message
    if payslip.status == PAID:
        return _("A paid payslip cannot be changed or deleted.")
    return None


def lock_payslip(pk):
    """
    The payslip as it is stored now, held until the end of the transaction, so a copy
    that was read before somebody else paid or approved it does not decide.
    """
    from payroll.models.models import Payslip

    return Payslip._base_manager.select_for_update().filter(pk=pk).first()


def lock_open(pk):
    """``lock_payslip`` for a change; raises ``PayslipClosed`` for a closed one."""
    payslip = lock_payslip(pk)
    if payslip is None:
        raise PayslipClosed(_("Payslip not found."))
    if reason := why_closed(payslip):
        raise PayslipClosed(reason)
    return payslip


def why_not_status(payslip, status):
    """The reason why ``payslip`` does not go to ``status``, or None."""
    if not is_choice(type(payslip), "status", status):
        return _("This is not a valid status.")
    if status == payslip.status:
        return None
    if payslip.status_locked:
        return payslip.status_lock_message
    if payslip.status == PAID and status != AFTER_PAID:
        return _("A paid payslip can only go back to confirmed.")
    return None


def set_status(pk, status):
    """Move one payslip to ``status``, or raise with the reason."""
    with transaction.atomic():
        payslip = lock_payslip(pk)
        if payslip is None:
            raise PayslipClosed(_("Payslip not found."))
        if reason := why_not_status(payslip, status):
            raise PayslipClosed(reason)
        if payslip.status != status:
            payslip.status = status
            payslip.save()
    return payslip


def that_may_move(payslips, status):
    """
    The ids of ``payslips`` that may go to ``status``, held until the end of the
    transaction: call it inside one. Those of an approved or paid batch are left out,
    also when they already have the status.
    """
    from payroll.models.models import Payslip

    ids = list(payslips.values_list("pk", flat=True))
    stored = Payslip._base_manager.select_for_update().filter(pk__in=ids)
    return [
        payslip.pk
        for payslip in stored.order_by("pk").prefetch_related("payroll_batch")
        if not payslip.status_locked and why_not_status(payslip, status) is None
    ]


class PayslipQuerySet(models.QuerySet):
    """
    Leaves the closed payslips when many are deleted at once.

    Django does not call ``Payslip.delete()`` for these. Excluded rather than refused, as
    for the standard pay items: the open ones are still deleted.
    """

    def delete(self):
        return super(PayslipQuerySet, self.exclude(closed_payslips())).delete()
