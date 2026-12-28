"""
Approving and rejecting employee documents: one rule for the pages, the bulk actions
and the API.

A document waits (``requested``) and is approved or rejected. The decision can be
changed into the other one, as the buttons offer it; the same decision is not taken
twice. A new upload waits again.
"""

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from horilla.own_request import OWN_REQUEST, decide, may_decide
from horilla_documents.models import Document

DECISIONS = ("approved", "rejected")


class DocumentDecisionRefused(Exception):
    """The decision was not taken; ``message`` says why."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def decide_document(user, document, status, reason=None):
    """
    Store ``status`` (one of ``DECISIONS``) on the document and return it.

    The caller has checked that the user may decide on documents of this employee; here
    the own document, the file and the present status are checked on the locked row.
    """
    if status not in DECISIONS:
        raise DocumentDecisionRefused(_("Invalid status"))
    with transaction.atomic():
        # _base_manager: the company manager joins other tables, which cannot be locked.
        document = (
            Document._base_manager.select_for_update().filter(pk=document.pk).first()
        )
        if document is None:
            raise DocumentDecisionRefused(_("No Document found matching the query."))
        if not may_decide(user, document):
            raise DocumentDecisionRefused(OWN_REQUEST)
        if not document.document:
            raise DocumentDecisionRefused(_("No document uploaded"))
        if status == "rejected" and not document.document_request_id_id:
            raise DocumentDecisionRefused(_("Only document requests can be rejected"))
        if document.status == status:
            raise DocumentDecisionRefused(_("This request has already been decided."))
        decide(user, document, status)
        document.status = status
        if status == "rejected" and reason is not None:
            document.reject_reason = reason
        document.save()
    return document
