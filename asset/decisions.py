"""
Decisions on asset requests and returns, for the pages and the API alike.

A request is answered once, by somebody else than the person who asked, and an approval hands out
exactly one free unit. An asset comes back once, and the unit of that assignment changes, no other.
The person who holds an asset does not change the own assignment, and nobody gives an asset to
oneself without a request; a superuser may, and it is recorded.
Every function reads the rows again under a lock and raises ``Refused`` with the text to show.
Access to the record is checked by the caller.
"""

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from asset.events import log_event
from asset.models import (
    Asset,
    AssetAssignment,
    AssetItem,
    AssetRequest,
    AssetRequestComment,
    AssetServiceRequest,
)
from horilla.own_request import OWN_REQUEST, decide, employee_of, may_decide

ALREADY_DECIDED = _("This request has already been decided.")
ALREADY_RETURNED = _("Already Returned")
OWN_ASSIGNMENT = _("You cannot change the assignment of an asset that you hold.")
OWN_ALLOCATION = _("You cannot allocate an asset to yourself. Please send a request.")
NO_FREE_UNIT = _("This asset has no free unit.")


class Refused(Exception):
    """The decision was not saved. ``own`` is True for a decision on an own record."""

    def __init__(self, message, own=False):
        super().__init__(str(message))
        self.message = message
        self.own = own


def _locked(model, pk):
    # The plain manager: a lock does not go together with the joins of the company manager.
    row = model._base_manager.select_for_update().filter(pk=pk).first()
    if row is None:
        raise Refused(_("The record no longer exists."))
    return row


def free_unit(asset, item=None):
    """
    ``(asset, item)`` read again under a lock, with ``item`` a unit that nobody has. Call it
    inside a transaction, before the assignment is saved.
    """
    asset = _locked(Asset, asset.pk)
    given = AssetAssignment._base_manager.filter(
        asset_id=asset, return_date__isnull=True
    ).count()
    units = AssetItem._base_manager.select_for_update().filter(
        asset_id=asset, status="Available"
    )
    if item is not None:
        units = units.filter(pk=item.pk)
    unit = units.order_by("pk").first()
    if asset.asset_status != "Available" or given >= asset.quantity or unit is None:
        raise Refused(NO_FREE_UNIT)
    return asset, unit


def lock_unchanged(asset_request):
    """
    Whether the stored request has the state of ``asset_request``. Its row stays locked for the
    transaction this is called in, so an edit is not saved over a decision made in the meantime.
    """
    stored = _locked(AssetRequest, asset_request.pk)
    return stored.asset_request_status == asset_request.asset_request_status


def _waiting_request(user, asset_request, decision):
    asset_request = _locked(AssetRequest, asset_request.pk)
    if asset_request.asset_request_status != "Requested":
        raise Refused(ALREADY_DECIDED)
    if not decide(user, asset_request, decision):
        raise Refused(OWN_REQUEST, own=True)
    return asset_request


@transaction.atomic
def approve_request(user, asset_request, asset, item=None, assigned_by=None):
    """Approve a waiting request and give one unit of ``asset`` to the person who asked."""
    asset_request = _waiting_request(user, asset_request, "approved")
    if asset.asset_category_id_id != asset_request.asset_category_id_id:
        raise Refused(_("Invalid asset."))
    asset, item = free_unit(asset, item)
    given = AssetAssignment.objects.create(
        asset_id=asset,
        asset_item_id=item,
        assigned_to_employee_id=asset_request.requested_employee_id,
        assigned_by_employee_id=assigned_by or employee_of(user),
    )
    item.status = "In use"
    item.save()  # the status of the asset follows its units
    asset_request.asset_request_status = "Approved"
    asset_request.save()
    return given


@transaction.atomic
def reject_request(user, asset_request, reason=None):
    """Reject a waiting request."""
    asset_request = _waiting_request(user, asset_request, "rejected")
    asset_request.asset_request_status = "Rejected"
    asset_request.save()
    if reason:
        AssetRequestComment.objects.create(
            request_id=asset_request, employee_id=employee_of(user), comment=reason
        )
    return asset_request


@transaction.atomic
def allocate(user, assignment):
    """Save a new assignment, made without a request, with a free unit of its asset."""
    holder = assignment.assigned_to_employee_id
    if not may_decide(user, holder):
        raise Refused(OWN_ALLOCATION, own=True)
    assignment.asset_id, item = free_unit(assignment.asset_id, assignment.asset_item_id)
    assignment.asset_item_id = item
    assignment.save()
    decide(user, holder, f"asset assignment {assignment.pk}")
    item.status = "In use"
    item.save()  # the status of the asset follows its units
    return assignment


def check_change(user, assignment, new_holder=None):
    """
    Refuse a change of the own assignment, and one that gives the asset to ``user`` or gives a
    returned one to somebody else. ``new_holder`` is the submitted employee. Call it inside the
    transaction, before the change is saved; the holder is read again from the database.
    """
    stored = _locked(AssetAssignment, assignment.pk)
    holder = stored.assigned_to_employee_id
    note = f"change of asset assignment {stored.pk}"
    if not decide(user, holder, note):
        raise Refused(OWN_ASSIGNMENT, own=True)
    if new_holder is None or new_holder == holder:
        return
    if stored.return_date:
        raise Refused(ALREADY_RETURNED)
    if not decide(user, new_holder, note):
        raise Refused(OWN_ALLOCATION, own=True)


@transaction.atomic
def move_to_asset(user, assignment, asset, item=None, new_holder=None):
    """Replace the asset of an open assignment by a free unit of ``asset``."""
    assignment = _locked(AssetAssignment, assignment.pk)
    check_change(user, assignment, new_holder)
    if assignment.return_date:
        raise Refused(ALREADY_RETURNED)
    before, unit_before = assignment.asset_id, assignment.asset_item_id
    asset, unit = free_unit(asset, item)
    assignment.asset_id, assignment.asset_item_id = asset, unit
    assignment.save()
    unit.status = "In use"
    unit.save()
    if unit_before is not None and not before.is_expired:
        unit_before.status = "Available"
        unit_before.save()
    return assignment


@transaction.atomic
def return_asset(user, assignment, status, condition, on, images=()):
    """Take back the asset of ``assignment`` in the condition ``status``."""
    assignment = _locked(AssetAssignment, assignment.pk)
    if assignment.return_date:
        raise Refused(ALREADY_RETURNED)
    holder = assignment.assigned_to_employee_id
    if not decide(user, holder, f"return of asset assignment {assignment.pk}"):
        raise Refused(_("You cannot confirm your own return."), own=True)
    asset = _locked(Asset, assignment.asset_id_id)
    log_event(asset, "returned_by", employee=holder, assignment=assignment)
    AssetServiceRequest.objects.filter(
        assignment_id=assignment, status__in=["Requested", "In Progress"]
    ).update(status="Returned")

    healthy = status == "Healthy"
    assignment.return_date = on
    assignment.return_status = status
    assignment.return_condition = condition
    if healthy:
        assignment.return_request = False
    assignment.save()
    if images:
        assignment.return_images.add(*images)

    item = assignment.asset_item_id
    if item is not None and item.asset_id_id != asset.pk:
        # Reassigned to another asset since: the first unit is free again.
        item.status = "Available"
        item.save()
        item = None
    if item is None and not healthy:
        # An assignment made without naming the unit: a free one leaves the stock.
        item = asset.asset_items.filter(status="Available").first()
    if item is not None:
        item.status = {"Healthy": "Available", "Lost": "Lost"}.get(status, "Damaged")
        item.save()
    if not healthy and asset.quantity > 1:
        asset.quantity -= 1  # one serviceable unit less
    asset.save()  # the status of the asset follows its units
    return assignment


@transaction.atomic
def remove(user, assignment):
    """Delete an assignment; the unit of one that was open is free again."""
    assignment = _locked(AssetAssignment, assignment.pk)
    check_change(user, assignment)
    item = None if assignment.return_date else assignment.asset_item_id
    assignment.delete()
    if item is not None:
        item.status = "Available"
        item.save()
