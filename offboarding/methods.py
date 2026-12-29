"""
Resignation letters: the decision on a letter, and its cancellation.

Every transition re-reads the letter under a row lock and validates the current
status, so two concurrent clicks (or a double submit) apply only once.
Each function returns (letter, error_message); error_message is None on success.
"""

from django.db import transaction
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from horilla.own_request import OWN_REQUEST, decide, may_decide
from offboarding.models import OffboardingEmployee, ResignationLetter


def _locked_letter(letter_id):
    return (
        ResignationLetter._base_manager.select_for_update().filter(id=letter_id).first()
    )


def decide_resignation(user, letter_id, status, reason=None, start_exit=None):
    """
    Approve or reject a letter. A waiting letter can get both answers, an approved one
    can still be rejected. Nobody decides on the own letter (a superuser may, and it is
    recorded).

    ``start_exit(letter)`` puts the employee into the offboarding process; it runs once,
    together with the approval.
    """
    with transaction.atomic():
        letter = _locked_letter(letter_id)
        if letter is None:
            return None, _("Resignation request not found.")
        name = letter.employee_id.get_full_name()
        if letter.status == "rejected":
            return letter, _(
                "%(name)s's resignation letter is already rejected and cannot be modified."
            ) % {"name": name}
        if letter.status not in ("requested", "approved") or status not in (
            "approved",
            "rejected",
        ):
            return letter, _(
                "%(name)s's resignation letter is %(status)s and cannot be approved or rejected here."
            ) % {"name": name, "status": letter.get_status_display()}
        if letter.status == status:
            return letter, _("%(name)s's resignation letter is already %(status)s.") % {
                "name": name,
                "status": letter.get_status_display(),
            }
        if not decide(user, letter, status):
            return letter, OWN_REQUEST
        letter.status = status
        if status == "rejected" and reason:
            letter.reject_reason = reason
        letter.save()
        if status == "approved" and start_exit:
            start_exit(letter)
    return letter, None


OWN_LETTER_IN_FORCE = gettext_lazy(
    "Your approved resignation letter is not deleted. Ask for its cancellation."
)


def own_letter_in_force(user, letter):
    """The own approved letter: taking it back needs the answer of somebody else."""
    return letter.status in ("approved", "cancellation_requested") and not may_decide(
        user, letter
    )


def set_resignation_status(user, letter, status):
    """
    The status of a letter as the API sets it, by the steps the pages offer.
    """
    if letter.status == "cancellation_requested" and status in (
        "approved",
        "cancelled",
    ):
        return decide_resignation_cancellation(
            letter.pk, status == "cancelled", user=user
        )
    return decide_resignation(user, letter.pk, status)


def cancel_resignation(letter_id, reason):
    """
    Employee cancels a "requested" resignation: no manager approval needed.
    """
    with transaction.atomic():
        letter = _locked_letter(letter_id)
        if letter is None:
            return None, _("Resignation request not found.")
        if letter.status != "requested":
            return letter, _("Only a request in 'Requested' status can be cancelled.")
        letter.status = "cancelled"
        letter.cancel_reason = reason
        letter.save()
    return letter, None


def request_resignation_cancellation(letter_id, reason):
    """
    Employee asks to cancel an "approved" resignation. The resignation stays
    in force until a manager decides.
    """
    with transaction.atomic():
        letter = _locked_letter(letter_id)
        if letter is None:
            return None, _("Resignation request not found.")
        if letter.status == "cancellation_requested":
            return letter, _(
                "A cancellation request is already pending for this resignation."
            )
        if letter.status != "approved":
            return letter, _(
                "A cancellation can only be requested for an approved resignation."
            )
        letter.status = "cancellation_requested"
        letter.cancel_reason = reason
        letter.save()
    return letter, None


def decide_resignation_cancellation(letter_id, approve, user):
    """
    Manager approves ("cancelled") or rejects (back to "approved") a pending
    cancellation request.

    Approving also removes the employee from the offboarding pipeline (their
    stage, tasks and notes go with the record); rejecting leaves it as it is.
    """
    with transaction.atomic():
        letter = _locked_letter(letter_id)
        if letter is None:
            return None, _("Resignation request not found.")
        if letter.status != "cancellation_requested":
            return letter, _(
                "This resignation request has no pending cancellation request."
            )
        if not decide(
            user,
            letter,
            "cancellation approved" if approve else "cancellation rejected",
        ):
            return letter, _(
                "You cannot decide on the cancellation of your own resignation."
            )
        letter.status = "cancelled" if approve else "approved"
        if not approve:
            letter.cancel_reason = None
        letter.save()
        if approve:
            OffboardingEmployee.objects.filter(employee_id=letter.employee_id).delete()
    return letter, None
